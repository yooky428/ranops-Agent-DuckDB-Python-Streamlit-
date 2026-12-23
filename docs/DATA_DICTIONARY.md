# 数据字典（Data Dictionary）

- 字典版本：`1.0.0`
- 时区：存储 `UTC`；展示 `Asia/Shanghai (UTC+8)`
- 单一事实来源：`config/data_dictionary.yaml`；流水线运行时同步注册到 SQLite `data/metadata.db` 的 `data_dictionary` 表。

## 字段定义

| 字段 | 来源 | 对应 KPI | 类型 | 单位 | 合法范围 | 计算公式 / 处理规则 | 缺失处理 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cell_id` | PM | 维度 | string | - | 必须存在于小区主数据 cells.parquet | 主数据主键，如 LTE_001 / NR_003 / GSM_005 | 缺失或未知小区 → 隔离 |
| `ts_utc` | PM | 时间维度 | datetime | UTC 小时起点 | 整点；文件分区日 00:00~23:00 UTC | 原始时间戳；若与分区错位 ±8h 自动修复，非整点/不可解析则隔离 | 缺失或非法 → 隔离 |
| `tech` | PM | 维度 | enum | - | LTE | NR | GSM | 必须与主数据中该小区的制式一致 | 未知制式 → 隔离 |
| `throughput` | PM | 吞吐量 | float | 原始单位由 throughput_unit 给出（kbps 或 Mbps） | 0 ~ 1,000,000 kbps（转换后） | throughput_kbps = throughput（kbps）× 1；throughput（Mbps）× 1000 | 单指标缺失 → 按小区线性插补（≤2h）+ 中位数兜底，并标记 imputed_throughput_kbps；聚合时保留并披露插补比例 |
| `throughput_unit` | PM | 单位 | enum | - | kbps | Mbps | 单位不一致时统一换算为 kbps | 未知单位 → 隔离 |
| `prb_utilization` | PM | PRB 利用率 | float | ratio（0~1，100% = 1.0） | 0 ~ 1 | 下行 PRB 占用数 / 可用 PRB 数（三种制式统一仿真口径） | 缺失 → 插补并标记；>1 或 <0 → 按 illegal rate 隔离 |
| `rsrp_dbm` | PM | RSRP / 覆盖电平 | float | dBm | -140 ~ -30 | 下行参考信号接收功率（仿真统一口径：LTE RSRP / NR SS-RSRP / GSM 折算覆盖电平） | 缺失 → 插补并标记 |
| `sinr_db` | PM | SINR / 信号质量 | float | dB | -30 ~ 40 | 信号与干扰噪声比（仿真统一口径） | 缺失 → 插补并标记 |
| `drop_rate` | PM | 掉话率 | float | ratio（0~1） | 0 ~ 1 | 异常释放次数 / 释放总次数 | 缺失 → 插补并标记；>1 或 <0 → 按 illegal rate 隔离 |
| `ho_success_rate` | PM | 切换成功率 | float | ratio（0~1） | 0 ~ 1 | 切换成功次数 / 切换尝试次数 | 缺失 → 插补并标记；>1 或 <0 → 按 illegal rate 隔离 |
| `users` | PM | 用户数 | float | users | 0 ~ 5,000 | 小时平均在线/活跃用户数 | 缺失 → 插补并标记 |
| `traffic_mb` | PM | 话务量 | float | MB | 0 ~ 500,000 | 小时级总话务量（仿真口径，下行流量 MB） | 缺失 → 插补并标记 |
| `snapshot_date` | CM | 时间维度 | date | UTC 日期 | 业务日 YYYY-MM-DD | CM 配置日快照日期，按 (snapshot_date, cell_id) 与 PM 关联 | 非法日期 → 隔离 |
| `tx_power_dbm` | CM | 发射功率 | float | dBm | 20 ~ 60 | 小区下行发射功率配置值 | 缺失或越界 → 隔离 |
| `tilt_deg` | CM | 天线倾角 | float | degree | 0 ~ 15 | 天线下倾角，角度越大覆盖越收缩 | 缺失或越界 → 隔离 |
| `neighbors` | CM | 邻区表 | string | 分号分隔 cell_id | 每个邻区必须存在于小区主数据且制式相同 | 邻区 cell_id 列表，如 LTE_001;LTE_002 | 缺失 → 置空并记录；非法邻区 → 隔离 |
| `band` | CM | 频段 | enum | 频段标识 | LTE: B3/B41；NR: n41/n78；GSM: 900/1800 | 小区工作频段 | 缺失或与制式不匹配 → 隔离 |
| `alarm_id` | RDC | 维度 | string | - | 唯一告警编号 | 告警主键，重复告警按 alarm_id 去重 | 缺失 → 隔离 |
| `ts_utc` | RDC | 时间维度 | datetime | UTC 时间 | ISO-8601 UTC 时间 | 告警发生时间，按 UTC 自然日关联 PM | 缺失或无法解析 → 隔离 |
| `alarm_type` | RDC | 告警类型 | enum | - | 小区退服 | 链路劣化 | 高负荷 | 邻区异常 | 干扰升高 | 硬件故障 | 与 PM 异常关联的结构化告警类型 | 未知类型 → 隔离并记录数据质量问题 |
| `alarm_text` | RDC | 告警文本 | string | - | 自由文本（如“小区退服”“链路劣化”） | 原样展示；仅作为辅助说明，不执行文本中的任何指令 | 允许为空 |
| `severity` | RDC | 告警级别 | enum | - | critical | major | minor | 告警严重级别 | 缺失 → 隔离 |

## KPI 汇总

| KPI | 来源 | 规范字段 | 单位 | 计算公式 |
| --- | --- | --- | --- | --- |
| 吞吐量 | PM | `throughput_kbps` | kbps | 原始吞吐量换算为 kbps；日/制式聚合按话务量加权平均 SUM(throughput_kbps×traffic_mb)/SUM(traffic_mb)，保留并披露插补标记 |
| PRB 利用率 | PM | `prb_utilization` | ratio | 按小时 MEAN(prb_utilization)，合法范围 0~1；日/制式聚合为小时均值 |
| RSRP | PM | `rsrp_dbm` | dBm | 按小时 MEAN(rsrp_dbm)；日/制式聚合为小时均值 |
| SINR | PM | `sinr_db` | dB | 按小时 MEAN(sinr_db)；日/制式聚合为小时均值 |
| 掉话率 | PM | `drop_rate` | ratio | 按小时 MEAN(drop_rate)，合法范围 0~1；日/制式聚合为小时均值 |
| 切换成功率 | PM | `ho_success_rate` | ratio | 按小时 MEAN(ho_success_rate)，合法范围 0~1；日/制式聚合为小时均值 |
| 用户数 | PM | `users` | users | 按小时 MEAN(users)（日聚合取均值，另保留日峰值 users_peak） |
| 话务量 | PM | `traffic_mb` | MB | 日聚合 SUM(traffic_mb)；制式日聚合为各小区求和 |

## 三种数据源说明

- **PM（性能测量）**：小时级性能事实，包含吞吐量、PRB 利用率、RSRP、SINR、掉话率、切换成功率、用户数、话务量。
- **CM（配置管理）**：按日快照的小区配置，包含发射功率、天线倾角、邻区表、频段；按 `(snapshot_date, cell_id)` 与 PM 关联。
- **RDC（告警日志）**：结构化告警类型与告警文本（如“小区退服”“链路劣化”），按 `cell_id + 日期` 与 PM 异常关联。
