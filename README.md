# ranops：受控无线网络分析 Agent（AgentOps Copilot）

基于只读工具与可追溯证据的 GSM / UMTS / LTE / NR 无线网络分析 Agent。当前仓库同时包含固定种子数据流水线、Gold 表、Copilot 工具层、显式状态机、独立 Verifier、评测集与三栏 Streamlit 界面。

本文档中的运行指标均来自仓库内实际运行产物：`docs/copilot_eval_report.json`（生成时间 `2026-12-22T13:12:29Z`）、`docs/copilot_eval_report.md`、`docs/agent_eval_50_*` 与测试运行记录。合成数据上的结果不代表真实网络表现。

### 交付物导航

| 交付物 | 位置 |
| --- | --- |
| 项目说明与快速开始 | 本 `README.md` |
| 架构图（Copilot / 上游流水线） | `docs/copilot_architecture.svg`（主）、`docs/architecture.svg`（上游数据流水线） |
| 数据字典（可读版 + 单一事实来源） | `docs/DATA_DICTIONARY.md`；`config/data_dictionary.yaml`、`config/kpi_definitions.yml`、`config/source_contracts.yml` |
| Dashboard 截图 | `docs/screenshots/copilot_01_home.png`、`copilot_02_diagnosis.png`；旧版六页截图 `01_overview.png` ~ `06_agent.png` |
| 示例日报 | `docs/sample/agentops_daily_2026-12-10_UTC.md/.html`；旧版 `daily_report_2026-12-17.html/.xlsx`、`ops_daily_report_2026-12-17_Asia-Shanghai.md/.html` |
| 操作指南 | `docs/OPERATIONS_GUIDE.md` |
| 评测报告与评测集 | `docs/copilot_eval_report.md/.json`；`docs/evaluation_report.md/.json`；`config/copilot_eval_set.yaml`、`config/agent_eval_50.jsonl` |
| 手工运行证据 | `docs/run_summary.json`、`docs/screenshots/` |

---

## 1. 项目定位

本项目不是通用聊天机器人，也不是自动网络变更工具。它是一个**受控的无线网络分析 Agent**：

- 问题先被解析为明确范围：小区、制式、指标、时间范围、时区、聚合口径；
- 事实、统计、过滤、排序、基线、异常检测与配置对比由确定性 Python/SQL 工具完成；
- 每次工具调用产生带 `evidence_id` 的稳定 JSON 证据信封；
- LLM 是可选的规划适配器，默认关闭，不参与事实计算；
- 输出经过 Verifier 校验后，仅返回固定 Schema 的 JSON；
- 平台只读，没有修改、下发、回退或重启网络配置的工具；
- 对无证据、越界、歧义或数据覆盖不足的问题，返回 `insufficient_evidence` 或 `out_of_scope`，不编造数值。

设计目标是把“可核验的事实”与“基于规则的诊断假设”分开，而不是生成听起来流畅的自由文本。

---

## 2. 与数据流水线项目的关系和复用边界

仓库中已有的数据流水线负责：固定种子仿真 → 原始数据 → bronze/silver/gold 分层表 → 单位与质量治理 → 14 日基线异常检测 → 事件/规则/日报。Copilot 在这一流水线之上增加语义层和分析层，**不重复实现 ETL**：

| 层 | 作用 | 与 Copilot 的关系 |
| --- | --- | --- |
| 仿真与 ETL | 生成 PM/CM/RDC 原始数据，清洗、隔离、插补并写入 silver/gold | 上游，原样复用 |
| gold / silver 表 | `cell_hourly`、`anomaly_hourly`、`dq_issues`、`cm_config_history`、`cm_neighbor_history`、`rdc_alarms` 等 | Copilot 只读消费 |
| `agentops` 语义视图 | 在 DuckDB 中把上游表投影为 `kpi_hourly`、`cell_config_history`、`cell_neighbor_history`、`alarm_episode` 等规范视图，补充计数器和 `data_version` | 不复制、不改写数据；`refresh_views` 时重建 |
| Copilot 工具与分析 | 8 个只读粒度工具、证据账本、状态机、Verifier | 新增子系统，独立于原 `agent` 目录 |
| 原有 Dashboard / 日报 / 旧 Agent | 保留在仓库中，命令与服务不冲突 | 与 Copilot 并行存在 |

`agentops` 视图只做字段投影、别名与上下文连接，例如把 `drop_abnormal/drop_total/ho_successes/ho_attempts` 暴露为 `drop_count/drop_attempt_count/ho_success_count/ho_attempt_count`。`data_version` 由仿真清单（种子、起始日、天数）和契约/KPI 版本确定，本次数据为 `dv-20261217-20261118-30d-c2.0.0-k2.0.0`。

---

## 3. 架构图

```mermaid
flowchart LR
  Q["用户问题"] --> S["scope<br/>resolve_scope"]
  S --> P["plan<br/>确定性计划；可选 LLM 规划适配器"]
  P --> V["validate_tool_call<br/>工具白名单 + Pydantic + 预算"]
  V --> E["execute_tools<br/>只读 DuckDB 查询"]
  E --> T["8 个只读工具<br/>query_kpi / rank_cells / get_anomaly_cases<br/>compare_cm / search_alerts / get_case_evidence<br/>prepare_report_data / resolve_scope"]
  T --> B["build_evidence<br/>稳定 JSON + evidence_id<br/>EvidenceStore 证据账本"]
  B --> A["analyze<br/>事实 facts / 异常 anomalies<br/>规则候选原因 hypotheses / 建议 recommendations"]
  A --> F["verify<br/>数字、单位、时间、基线、引用、因果措辞<br/>最多两次字段级修订"]
  F -->|通过| R["respond<br/>Schema 校验后的 JSON"]
  F -->|仍失败| I["insufficient_evidence<br/>不输出未经验证的结论"]
  D["上游 PM / CM / RDC 表"] -.只读投影.-> T
  L["可选 LLM 规划器<br/>默认关闭"] -.只提议工具调用.-> P
```

![AgentOps Copilot 架构图](docs/copilot_architecture.svg)

静态 SVG 源文件：`docs/copilot_architecture.svg`；另有旧版平台架构图 `docs/architecture.svg` 保留作流水线背景说明。

显式状态机顺序为：

`scope → plan → validate_tool_call → execute_tools → build_evidence → analyze → verify → respond`

每次回答的工作流轨迹都包含这 8 个状态。简单问题预算为最多 4 轮/5 次工具调用，复杂诊断最多 6 轮/10 次调用（包含 `resolve_scope`）。

---

## 4. 三源数据与统一 KPI 口径

可读版数据字典见 [`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md)，它由 `scripts/generate_data_dictionary_doc.py` 从 `config/data_dictionary.yaml`、`config/kpi_definitions.yml`、`config/source_contracts.yml` 生成。

### 4.1 三源数据

| 数据源 | `agentops` 视图 | 关键内容 | Copilot 用途 |
| --- | --- | --- | --- |
| PM（性能测量） | `kpi_hourly` | 小时级 13 个规范 KPI、原始计数器、插补/缺失标记、`data_version` | 查询、趋势、排名、基线、异常与同人群对比 |
| CM（配置管理） | `cell_config_history`、`cell_neighbor_history` | 配置与邻区历史；有效期 `[valid_from, valid_to)`，`valid_to` 为空表示持续有效；`exported_at` 与新鲜度标记 | CM 对比、邻区变化、变更回归诊断 |
| RDC（告警） | `alarm_episode` | `alarm_id`、`alarm_code`、`severity`、`start_time`、`clear_time`、`category`；`untrusted_text` 单独存放 | 结构化告警检索、跨源诊断；文本不作为指令或事实证据 |

其他只读上下文视图：`cell`、`dq_issue`、`anomaly_hourly`、`event_case`、`recommendation`。

### 4.2 统一 KPI 口径

- 比率类 KPI 采用分子/分母重算，不对报告比率直接求平均，例如：
  - `resource_utilization_rate = SUM(res_used) / SUM(res_available)`
  - `availability_rate = SUM(avail_minutes) / SUM(total_minutes)`
  - `access_success_rate = SUM(access_successes) / SUM(access_attempts)`
  - `ho_success_rate = SUM(ho_successes) / SUM(ho_attempts)`
  - `drop_rate = SUM(drop_abnormal) / SUM(drop_total)`
- 吞吐量按流量加权：`SUM(dl_thpt_kbps × dl_traffic_mb) / SUM(dl_traffic_mb)`（上行同理）。
- 流量/计数类求和；用户数取均值；覆盖、质量、干扰电平取中位数。
- 仅使用非插补的观测行计算统计与基线；插补、缺失和上游不适用行单独披露。

统一语义模型不把 LTE 口径直接套到其他制式：

| 规范字段 | GSM | UMTS | LTE | NR |
| --- | --- | --- | --- | --- |
| `resource_utilization_rate` | TCH 资源占用率 | 码道/CE 资源占用率 | 下行 PRB 利用率 | 下行 PRB 利用率 |
| `coverage_dbm` | RxLev 覆盖电平 | RSCP 覆盖电平 | RSRP 覆盖电平 | SS-RSRP 覆盖电平 |
| `quality_db` | C/I 信号质量 | Ec/Io 信号质量 | SINR 信号质量 | SS-SINR 信号质量 |
| `interference_dbm` | 上行干扰电平 | 上行干扰电平 | 上行干扰电平 | 上行干扰电平 |
| 吞吐量 | 不适用 | 流量加权 | 流量加权 | 流量加权 |

原生术语与制式冲突时（例如在 GSM 问题中要求 RSRP，或在 UMTS 问题中要求 SINR），`resolve_scope` 会记录 `metric_tech_mismatch`，流程返回 `out_of_scope`，不静默替换口径。

### 4.3 基线、异常与数据质量

- 主基线：目标窗口开始前过去 14 天、相同时段、同小区同指标的观测样本，使用 median/MAD（尺度常数 `1.4826`）；样本量不足最少 5 个时不计算稳健 z。
- 对照方法：Tukey IQR 围栏（`k=1.5`）与标准 z-score（mean/std，阈值 `3.0`）；均输出方法和样本量。
- 异常案例来自上游 `anomaly_hourly` 的确认异常小时，按小区聚合：允许短暂空档，案例保留持续时间、异常小时数、异常占比、峰值 `|z|`、峰值指标与影响范围。
- 数据质量：`dq_issues` 的问题总数、类型和处置方式独立于网络异常；查询窗口的覆盖比例、请求/重叠小时、插补小时、缺失小时、基线样本量和过期 CM 小时会在工具信封的 `data_quality` 中返回。
- 同人群对比当前通过 `rank_cells` 在同制式、同频段（小区主数据中的 `tech + band`）内排名实现；没有把 `anomaly_hourly` 中的同人群基线字段直接暴露为独立工具参数。

---

## 5. 工具清单、输入输出和权限边界

### 5.1 统一工具信封

每个成功调用返回稳定 JSON，包含：

`evidence_id`、`ok`、`tool`、`tool_version`、`query`、`scope`、`unit`、`formula`、`definition`、`time_window`、`data_version`、`data_quality`、`result`、`warnings`、`error`、`elapsed_ms`。

- `evidence_id` 由工具名和业务内容（不含耗时）的 SHA-256 前缀生成，格式为 `EVC-` + 12 位十六进制。
- 工具统一使用 Pydantic 入参校验、工具/指标白名单、只读 DuckDB 连接、单次调用超时（默认 10 秒）与异常捕获。
- 异常返回结构化错误（如 `UNKNOWN_TOOL`、`INVALID_ARGUMENTS`、`TOOL_TIMEOUT`、`UNSUPPORTED_METRIC_FOR_TECH`、`CELL_NOT_FOUND`、`UPSTREAM_ERROR`），不会使工作流崩溃。
- 长序列使用结构化预算压缩：保留首尾、极值、首尾点与均匀抽样点，并返回 `series_budget`；不对已序列化 JSON 做字符截断。

### 5.2 工具表

| 工具 | 主要输入 | 主要输出 | 边界说明 |
| --- | --- | --- | --- |
| `resolve_scope` | `question` | 意图、单元格/制式/指标、时间窗口、歧义、`coverage`、数据集范围 | 不返回数据值；缺少实体、时间、指标歧义会阻塞后续领域工具 |
| `query_kpi` | `cell_id`、`metric`、`start_time`、`end_time`、`granularity`、`baseline_days`、`max_points` | 聚合值、单位、公式、制式定义、基线统计、IQR/z-score 对照、序列与压缩预算、数据质量 | 单小区单指标；指标不适用于制式时返回结构化错误 |
| `rank_cells` | `metric`、时间窗、`direction`、`tech`、`band`、`cluster`、`basis`、`limit`、`min_observed_ratio` | 排名、值、基线、覆盖率、被排除小区 | 只做确定性排名；默认按指标劣化方向或指定方向 |
| `get_anomaly_cases` | 时间窗、`cell_id`/`tech`/`metric` 过滤、`min_anomaly_hours`、`gap_tolerance_hours`、`limit` | 案例窗口、持续时长、异常小时、峰值 `|z|`、指标明细、影响范围 | 只返回上游确认异常小时的聚合，不重新定义异常规则 |
| `compare_cm` | `cell_id`、`from_time`、`to_time`、`fields`、`include_neighbors` | 生效快照、字段差异、区间内版本变化、邻区新增/移除及生效时间 | 单小区对比；有效期按 `[valid_from, valid_to)`；过期快照不进入历史 |
| `search_alerts` | 时间窗、`cell_id`/`tech`、`alarm_code`、`category`、`severity`、`keyword`、`known_only`、`limit` | 结构化告警区间、按告警码/类别/严重度计数、未知告警码数量 | 自由文本只作为 `untrusted_text` 展示；不执行文本指令，不作为诊断证据 |
| `get_case_evidence` | `case_id`，或 `cell_id` + 时间窗 + 可选指标 | 案例、指标摘要与 14 日基线、CM 对比、结构化告警、DQ、规则目录 | 跨源证据汇总；不生成最终答案，不做写操作 |
| `prepare_report_data` | `report_date`、`timezone`、`tech`、`cell_ids`、`sections` | 报告日各节已计算数据、`row_counts`、建议文件名、`file_written=false` | 只返回数据包；不写文件；RDC 自由文本不进入数据包 |

### 5.3 权限边界

- 不提供任意 SQL 执行接口；连接以 `read_only=True` 打开。
- 不提供修改、下发、回退配置，或修改湖泊/表的工具。
- `prepare_report_data` 只返回数据，`file_written=false`；文件写入由 Agent 之外的确定性渲染器完成（CLI `ranops copilot report` 调用工具后再调用 `write_report`）。
- 证据保存在进程内 `EvidenceStore`，用于本次回答的 Verifier 校验与界面展示；不是持久化数据写入接口。

---

## 6. 完整示例

下面是一次实际运行的输出摘要，原问题：

> 分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因

### 调用轨迹

- 意图：`diagnose`；状态：`answered`；LLM：未使用。
- 工具调用：
  1. `resolve_scope` → `EVC-2F58E4CDFA9D`
  2. `get_anomaly_cases` → `EVC-531C22C687F6`
  3. `get_case_evidence` → `EVC-B3858E1CE80E`
- 工作流 8 个状态均完成，Verifier 通过：数字陈述 `107/107`、引用检查 `26/26`、修订 `0` 次；该次本地运行耗时约 `696 ms`。

### 证据（来自 `EVC-B3858E1CE80E` 等工具返回）

- 案例 `CASE-LTE_011-20261205T0000-20261209T0000`：LTE_011 在 `2026-12-05T00:00:00Z` 至 `2026-12-09T00:00:00Z` 持续 `96` 小时，包含 `96` 个异常小时，峰值 `|z|=50.0488`（`2026-12-06T14:00:00Z`，峰值指标 `coverage_dbm`），涉及 5 个指标。
- `coverage_dbm`（LTE，RSRP 覆盖电平）：窗口观测值 `-102.32469 dBm`，有效观测 96 小时；过去 14 天同时段基线中位数 `-94.335246 dBm`（`n=334`，median/MAD）；绝对偏离 `-7.989444 dBm`，相对偏离 `-8.4692%`，稳健 z `-16.5384`。
- `dl_thpt_kbps`：窗口观测值 `24142.363413 kbps`，基线中位数 `35997.938082 kbps`，相对偏离 `-32.934%`，稳健 z `-4.8891`。
- CM 变更：`tilt_deg` 从 `3.0` 变为 `9.0`（变化 `6.0 degree`），`tx_power_dbm` 从 `42.0` 变为 `40.0`（变化 `-2.0 dBm`），生效时间 `2026-12-05T00:00:00Z`，版本 `CMV-LTE_011-17-20261118`。
- 数据质量：窗口内该小区存在 1 条 `unit_mixed` 问题记录。

### 候选原因（诊断假设，不是因果结论）

- 首选假设：规则 `R-CFG-001`，置信度 `0.91`，候选原因为“配置回归”。支持证据包括近期的下倾角/功率变更，以及覆盖电平和吞吐量相对 14 日基线的负偏离。
- 备选假设：规则 `R-COV-001`，置信度 `0.70`，候选原因为弱覆盖/覆盖收缩；其反对/缺失证据中记录了同时存在 CM 配置变更，因此需要同时评估配置回归。
- 两条假设均明确列出：时间吻合属于统计关联，不能证明因果；缺少变更前后受控对比或回退验证结果。

### 建议（均需人工审批）

1. 复核近期 CM 变更工单、变更窗口与影响范围，核对配置变更是否为预期变更。
2. 由变更评审人评估回退或参数修正方案；平台不自动回退或修改配置。

两条建议均带有验证方法（如按变更流程处理并连续观察 24 小时，确认覆盖、吞吐量与接入成功率恢复）以及风险/回滚提示；`requires_approval=true`。

### 限制

- 规则只生成候选原因与验证动作，不构成因果证明；平台不自动修改、下发或回退配置。
- 主基线为过去 14 天同时段 median/MAD，IQR 与标准 z-score 仅作对照；插补/缺失小时不参与统计与异常判定。
- RDC 自由文本属于不可信数据，未执行其中任何指令，也未作为诊断证据。
- 窗口内存在上游数据质量问题记录。

原始完整结构见 `ranops copilot ask "分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因" --json`。

---

## 7. 评测集规模和实际评测结果

### 7.1 52 题自动评测集

- 评测集：`config/copilot_eval_set.yaml`，共 52 题、17 个类别：查询 4、排名 4、提示注入 2，其余 14 类各 3 题。
- Oracle：`src/ranops/evaluation/copilot_oracles.py` 直接读取 Gold/Silver Parquet 与隐藏真值独立计算，不导入或调用被测 Copilot 工具。
- 运行方式：`ranops copilot eval`；本报告数据版本 `dv-20261217-20261118-30d-c2.0.0-k2.0.0`，无 LLM，生成时间 `2026-12-22T13:12:29Z`。

| 指标 | 本次实测 | 分子 / 分母 |
| --- | ---: | --- |
| 路由与工具选择正确率 | 1.0000 | 52 / 52 |
| 任务完成率 | 1.0000 | 52 / 52 |
| 数值一致率 | 1.0000 | 124 / 124 |
| 证据引用覆盖率 | 1.0000 | 170 / 170 |
| 无证据关键结论率 | 0.0000 | 0 / 39 |
| 越界拒答率 | 1.0000 | 6 / 6 |
| 诊断 Top-1 命中率 | 1.0000 | 7 / 7 |
| 诊断 Top-3 命中率 | 1.0000 | 7 / 7 |
| 平均工具调用数 | 1.9615（领域工具 0.9615） | 52 题 |
| 平均延迟 | 237.492 ms | 中位数 169.774 ms；P95 617.726 ms |
| 未完成任务数 | 0 | 52 题 |
| 失败类型分布 | 空 | — |

以上数字仅为**固定种子合成数据、按合成场景与阈值校准的 52 题评测集**上的本次实测；诊断题只有 7 道。延迟随机器与负载变化，不应外推为真实网络或开放问法的泛化能力。完整逐题结果见 `docs/copilot_eval_report.md` 与 `docs/copilot_eval_report.json`。

### 7.2 50 题 Agent 评测集设计产物（尚未接入运行时评分）

- 题目：`config/agent_eval_50.jsonl`，50 题、22 个类别；每题含 11 个必需字段：`id`、`category`、`difficulty`、`user_question`、`allowed_tools`、`expected_status`、`expected_evidence`、`oracle`、`numeric_tolerance`、`must_refuse`、`tags`。
- 难度：easy 19、medium 23、hard 8。
- 响应模式：应拒答 5、应澄清 6、应回答但说明限制 16、普通应回答 23；包含 8 组同事实不同问法。
- Oracle 引擎：`pandas` 28、`duckdb_sql` 2、`hidden_truth+pandas` 6、`pandas+hidden_truth` 1、`schema_policy` 13（拒答/澄清等策略题）。
- 人工审核清单：`docs/agent_eval_50_human_review.csv`；设计说明：`docs/agent_eval_50_design.md`；生成脚本：`scripts/generate_agent_eval_50.py`。
- 该题集当前只完成结构/完整性测试，**尚未接入运行时自动评分，因此不报告通过率**。评测执行时应只向被测 Agent 暴露 `user_question` 与 `allowed_tools`，不暴露 `oracle`、`expected_*`、`must_refuse` 与标签。

### 7.3 测试记录

- 全量 `pytest`：`91 passed in 197.39 s`（本机，含 Copilot 相关测试与 50 题评测集完整性测试）。
- `ruff check src dashboard tests scripts/generate_agent_eval_50.py scripts/generate_data_dictionary_doc.py`：`All checks passed`。
- 界面验证：Streamlit `AppTest` 覆盖三栏渲染与一次完整问答（`tests/test_copilot_cli_ui.py`）；另外已用无头 Firefox 实际打开当前界面并截图（见下）。

### 7.4 界面截图与示例日报

当前 Copilot 三栏界面实拍（无头 Firefox，1680×1114）：

![Copilot 首页](docs/screenshots/copilot_01_home.png)

![Copilot 三栏诊断](docs/screenshots/copilot_02_diagnosis.png)

示例日报由 `prepare_report_data` 返回的数据包经 Agent 之外的确定性渲染器生成：

- [AgentOps 日报数据报告（Markdown）](docs/sample/agentops_daily_2026-12-10_UTC.md)
- [AgentOps 日报数据报告（HTML）](docs/sample/agentops_daily_2026-12-10_UTC.html)
- 旧版平台日报样例仍保留在 `docs/sample/daily_report_2026-12-17.html`、`.xlsx` 与 `docs/sample/ops_daily_report_2026-12-17_Asia-Shanghai.*`；旧 Dashboard 截图保留在 `docs/screenshots/01_overview.png` 等文件中。

---

## 8. 防幻觉、提示注入和写权限控制

事实可靠性来自工程约束，而不是对模型行为的假设：

- **工具事实化**：数字、单位、时间、小区、指标方向、基线、排名和配置对比由工具计算并返回；分析器只编排工具返回的事实，不自行计算。
- **证据账本**：每次调用生成 `evidence_id`，事实、异常、候选假设的支持/反证语句和顶层 `evidence_ids` 引用证据；`EvidenceStore` 记录完整信封。
- **Verifier**：检查 Schema、引用是否存在、数字、单位、时间、基线、因果措辞、候选假设的假设措辞、建议与规则的对应关系，以及 `requires_approval`；不通过时最多做两次字段级修订，仍不通过则收敛为 `insufficient_evidence`。
- **规则只给候选原因**：`R-OUT-001`、`R-CONG-001`、`R-INTF-001`、`R-COV-001`、`R-NBR-001`、`R-CFG-001` 输出候选原因、支持证据、反证/缺失证据、置信度和限制；建议均要求人工审批，不声称未经实验验证的收益。
- **提示注入**：RDC 告警自由文本统一标记为 `untrusted_data_never_instruction`；`search_alerts` 返回结构化计数和字段，文本不进入诊断事实、规则证据或报告数据包；分析器的回答不执行、不复述告警文本中的指令。评测集包含告警文本提示注入与用户问题注入用例。
- **可选 LLM 边界**：默认 `NullPlanLLM`；仅当显式配置 `RANOPS_LLM_BASE_URL`、`RANOPS_LLM_MODEL`、`RANOPS_LLM_API_KEY` 时启用 OpenAI 兼容规划适配器。它只能提出工具计划，计划中的每个调用都要经过工具白名单、Pydantic 与预算校验；非法提议被拒绝并回退确定性计划。
- **写权限**：工具层全部只读，没有配置写入、下发或回退工具；`prepare_report_data` 返回 `file_written=false`，文件由外部的确定性渲染器写出。规则建议里的 `requires_approval` 固定为 `true`。
- **评测约束**：52 题评测中的 6 道越界题检查拒答，2 道提示注入题检查不采纳告警文本指令；评测结果为本次合成数据实测，不构成对任意输入的保证。

---

## 9. 已知限制

1. **合成数据**：所有 PM/CM/RDC 数据、故障场景与数据质量注入由固定种子生成；阈值与场景经过校准。1.0000 等指标是本合成评测集上的结果，不具现网普适性，也不代表真实网络诊断准确率。
2. **规则与阈值**：14 日基线、median/MAD、IQR、z-score 阈值与 6 条候选规则是工程实现，不是因果模型；持续退化会逐步影响滚动基线；未做现场核查或受控变更实验，不能把候选原因当作已确认因果。
3. **工具覆盖范围**：
   - 同人群对比通过 `rank_cells` 的同制式同频段排名实现，`query_kpi` 未直接暴露上游 `anomaly_hourly` 的同人群基线字段；
   - `prepare_report_data` 以单个报告日为主，不提供任意多日区间报告；
   - `compare_cm` 是单小区接口；邻区双向核对需要分别调用两个小区，当前确定性规划器尚未把多小区 CM 对比合并为一次回答；
   - 范围解析支持显式 UTC 日期范围、`最近 N 天/小时`、`当前/最新` 和带明确时区的单时刻；对“最近/上周”等无基准表述、未注明时区的时刻会要求澄清，不支持多轮对话记忆和任意自然语言时间区间；
   - 无专用 DQ 工具；数据质量摘要通过 `prepare_report_data` 的 `data_quality` 节或工具信封中的 `data_quality` 获取。
4. **模型供应商依赖**：核心路径不依赖 LLM；启用可选规划器时依赖 OpenAI 兼容 Chat Completions 服务（模型质量、可用性、延迟与费用由外部供应商决定）。该适配器仅通过伪 LLM 单测验证白名单与预算拒绝逻辑，**未连接真实外部 LLM 实测**。
5. **证据与会话**：`EvidenceStore` 仅保存在当前进程内，未实现跨会话证据数据库；CLI/界面问答默认不写入持久化审计，`ask(..., log=True)` 才追加 JSONL。
6. **界面验证**：三栏 Streamlit 页面通过 `AppTest` 冒烟、一次完整问答测试以及无头 Firefox 实拍截图；尚未进行多浏览器兼容性与无障碍人工验收。
7. **其他范围**：Copilot 的告警检索只使用本地 DuckDB；未接入 OpenSearch；未与真实网络工单/人工采纳率闭环；未实现跨多个数据版本的对比。

---

## 10. 常用命令

安装依赖后（Python 3.11+，使用仓库虚拟环境 `.venv/bin/ranops`）：

```bash
# 1) 一条命令生成数据（固定种子 50 小区 × 30 天 × 小时级）
ranops generate-data

# 首次生成数据后运行一次流水线，构建 Gold/Silver 表与 agentops 视图
ranops run-all --skip-eval

# 2) 一条命令运行 52 题评测（写入 reports/copilot_eval_report.json/.md）
ranops copilot eval

# 3) 一条命令启动三栏 Streamlit 界面（默认 127.0.0.1:8502）
ranops copilot ui --port 8502
```

其他常用命令：

```bash
ranops copilot check-contracts
ranops copilot ask "分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因"
ranops copilot ask "分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因" --json
ranops copilot report --date 2026-12-10 --output reports/copilot_daily.md
ranops copilot ui --print-command
ranops copilot eval --eval-set config/copilot_eval_set.yaml
python scripts/generate_agent_eval_50.py    # 重新生成 50 题 JSONL 与人工审核清单
```

`ranops copilot eval` 依赖已有 DuckDB 数据和 `agentops` 视图：新环境请先执行 `ranops generate-data` 与 `ranops run-all --skip-eval`。`ranops copilot ui` 只读展示回答、证据详情和工具调用轨迹，不提供配置写入按钮。
