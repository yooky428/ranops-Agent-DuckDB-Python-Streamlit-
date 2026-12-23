# RanInsight · 多制式无线网络性能数据治理与优化建议平台

> 一个面向简历/教学展示的端到端无线网络数据分析项目：用 Python 合成 50 个小区的 LTE / NR / GSM 数据，刻意注入数据质量问题，通过 **Python + pandas ETL** 做数据校验与审计，再用 **7 日趋势、相对基线偏离、z-score / IQR 与规则引擎**生成证据化“优化建议”，最终输出 **Streamlit Dashboard、HTML / Excel 日报**，并由 **Linux cron + logging** 自动化运行。

![Dashboard 截图](docs/screenshots/dashboard.png)

## 项目亮点（可写入简历）

- **合成数据与问题注入**：固定随机种子生成 50 小区 × 3 制式（LTE 20 / NR 18 / GSM 12）× 30 天 × 小时级 PM（8 个 KPI）、日快照 CM（功率/倾角/邻区/频段）与 RDC 告警文本；刻意注入重复、缺失、非法比率（>100%）、时间戳 +8h 错位、kbps/Mbps 单位混用与 schema 错误。
- **可审计 ETL**：`schema 校验 → 去重 → 时间戳对齐 → 单位统一 → 比率/范围校验 → 时间轴补齐 → 缺失插补 → 标记可疑 KPI`，每一步输出处理前后行数、修复/隔离/补齐数量与问题占比；隔离记录与 `dq_issues` 可追溯到源文件。
- **数据字典驱动**：`config/data_dictionary.yaml` 维护 PM/CM/RDC 每个字段的来源、对应 KPI、单位、合法范围与计算公式，运行时注册进 SQLite `data_dictionary` 表并导出 [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md)。
- **统计 + 规则双引擎**：7 日滚动趋势、前 14 日稳健基线（中位数，严格排除当日及未来）、相对偏离、方向感知 z-score、IQR 围栏；6 条优先级规则把异常日聚合为案例窗口，输出证据数值、可能原因（诊断假设）、建议动作、验证步骤与回滚注意事项。
- **10 个注入故障场景全部命中**：容量/高负荷、干扰、弱覆盖、退服、邻区异常、配置回归各场景的规则与时间窗口与隐藏真值 10/10 对齐（见 [tests/test_rules.py](tests/test_rules.py)）。
- **产品化输出**：Streamlit 七个标签页 Dashboard（趋势图、异常小区排行、单小区下钻、数据质量、优化建议、数据字典）、自包含 7 段式 HTML 日报、9 Sheet Excel 日报；示例见 [docs/sample](docs/sample)。
- **工程化**：按模块拆分的 CLI、`logging` 文件日志、`flock` 防重入 cron 包装脚本、幂等重跑（Parquet 原子覆盖 + 内容哈希登记）、pytest 单元/集成/幂等测试、ruff、GitHub Actions。

## 架构

![架构图](docs/architecture.svg)

数据流：`合成数据源 → data/raw 分区文件 → pandas ETL（审计 + 隔离）→ data/processed Parquet → 聚合/趋势/异常检测/规则引擎 → Dashboard / 日报`，同时由 `data/metadata.db` 维护数据字典、ETL 审计、问题明细、流水线运行与数据集版本。

## 快速开始

环境要求：Python 3.11+（已在 Python 3.12.3 验证）。

```bash
cd /home/yyk/project2
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 1) 生成合成原始数据（默认 seed=20261217，2026-11-18 起 30 天，50 小区）
raninsight generate-data

# 2) 一条命令运行完整流水线（数据字典 → ETL → 分析 → 规则 → 日报）
raninsight run

# 3) 启动 Dashboard
raninsight dashboard
# 或：streamlit run dashboard/app.py
```

> 不想安装包时，也可以使用 `PYTHONPATH=src python -m raninsight.cli generate-data` 与 `PYTHONPATH=src python -m raninsight.cli run`（本机验证即采用这种方式）。

其他命令：

```bash
raninsight run --report-date 2026-12-17 --dry-run   # 只打印执行计划
raninsight report --report-date 2026-12-17          # 基于已有 processed 数据重生成日报
```

## 实际运行结果（2026-12-17 报告日，本机实测）

以下为在 `/home/yyk/project2` 实际运行 `raninsight generate-data` + `raninsight run` 的输出（非估算）：

| 项目 | 实测值 |
| --- | --- |
| 小区 / 制式 | 50 个：LTE 20、NR 18、GSM 12 |
| PM 原始行数 | 36,030 行（含注入重复与缺失整行） |
| PM 处理后小时网格 | **36,000 行**（50 × 30 天 × 24 小时，业务键唯一） |
| CM 原始 → 处理后 | 1,530 → 1,500 行（30 条重复快照被去重） |
| RDC 原始 → 处理后 | 124 → 94 条（30 条重复告警被去重） |
| 单指标插补 | 270 行（数据完整率 99.25%），全部带 `is_imputed` 标记 |
| 隔离记录 | 120 行（PM schema/非法比率），保存到 `data/quarantine/` |
| `dq_issues` 问题记录 | 630 条 |
| ETL 审计步骤 | 16 步（CM 3 + RDC 3 + PM 9 + join_cm 1） |
| 规则案例 | 10 个，与 10 个注入故障场景 10/10 对齐 |
| 近 14 天重点案例 | 6 个（报告日 2026-12-17） |
| 流水线耗时 | 约 4.5 秒（本机 SSD，无并行） |
| 测试 / Lint | `pytest` **17 passed**；`ruff check .` 全部通过 |

### PM ETL 步骤审计（来自 `data/processed/etl_audit.parquet`）

| 步骤 | 处理前 | 处理后 | 修复 | 隔离 | 补齐 | 问题数 | 问题占比 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| extract | 36,030 | 36,030 | 0 | 0 | 0 | 0 | 0.00% |
| schema_check | 36,030 | 35,970 | 0 | 60 | 0 | 60 | 0.17% |
| deduplicate | 35,970 | 35,880 | 90 | 0 | 0 | 90 | 0.25% |
| timestamp_align | 35,880 | 35,880 | 60 | 0 | 0 | 60 | 0.17% |
| unit_unify | 35,880 | 35,880 | 5,140 | 0 | 0 | 5,140 | 14.33% |
| range_validate | 35,880 | 35,820 | 0 | 60 | 0 | 60 | 0.17% |
| time_axis_align | 35,820 | 36,000 | 0 | 0 | 180 | 180 | 0.50% |
| missing_impute | 36,000 | 36,000 | 1,530 | 0 | 0 | 270 | 0.75% |
| flag_suspicious_kpi | 36,000 | 36,000 | 0 | 0 | 0 | 166 | 0.46% |
| join_cm | 36,000 | 36,000 | 0 | 0 | 0 | 0 | 0.00% |

> 说明：`time_axis_align` 补齐 180 行 = 注入的 60 条缺失整行 + 60 条 schema 错误隔离 + 60 条非法比率隔离；E2E 中 `missing_impute` 的修复数 1,530 = 单指标缺失 90 个值 + 补齐行 × 8 指标 1,440 个值。

### 识别出的 10 个规则案例（全量 30 天）

| 规则 | 问题类型 | 小区 | 窗口 | 天数 | 风险分 |
| --- | --- | --- | --- | ---: | ---: |
| R-OUT-001 | 退服/业务中断 | NR_010 | 2026-12-13 ~ 2026-12-13 | 1 | 100.0 |
| R-CFG-001 | 配置变更回归 | NR_006 | 2026-12-06 ~ 2026-12-10 | 5 | 100.0 |
| R-OUT-001 | 退服/业务中断 | GSM_005 | 2026-12-08 ~ 2026-12-08 | 1 | 100.0 |
| R-NBR-001 | 邻区配置/切换异常 | LTE_012 | 2026-11-29 ~ 2026-12-03 | 5 | 94.0 |
| R-INTF-001 | 干扰/质量问题 | LTE_009 | 2026-12-05 ~ 2026-12-09 | 5 | 92.0 |
| R-INTF-001 | 干扰/质量问题 | NR_003 | 2026-11-24 ~ 2026-11-28 | 5 | 92.0 |
| R-CAP-001 | 容量/高负荷 | NR_007 | 2026-11-30 ~ 2026-12-04 | 5 | 90.0 |
| R-CAP-001 | 容量/高负荷 | LTE_004 | 2026-11-28 ~ 2026-12-02 | 5 | 90.0 |
| R-COV-001 | 弱覆盖 | LTE_008 | 2026-12-03 ~ 2026-12-07 | 5 | 80.0 |
| R-COV-001 | 弱覆盖 | GSM_006 | 2026-11-26 ~ 2026-11-30 | 5 | 80.0 |

示例日报（直接打开）：[HTML 日报](docs/sample/daily_report_2026-12-17.html) · [Excel 日报](docs/sample/daily_report_2026-12-17.xlsx)。

## 数据与数据字典

- **PM 性能（小时）**：`ts, cell_id, tech, throughput, throughput_unit, prb_utilization, rsrp_dbm, sinr_db, drop_rate, ho_success_rate, users, traffic_mb`。规范单位为吞吐量 kbps、比率 0~1、RSRP dBm、SINR dB、用户数户、话务量 MB。
- **CM 配置（日快照）**：`snapshot_date, cell_id, tech, tx_power_dbm, tilt_deg, neighbors, band`。
- **RDC 日志（告警）**：`alarm_id, ts_utc, cell_id, tech, alarm_type, severity, alarm_text`（如“小区退服”“链路劣化”）。
- 字段来源、对应 KPI、合法范围、计算公式与缺失策略见 [config/data_dictionary.yaml](config/data_dictionary.yaml) 与自动生成的 [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md)；运行时同步进 SQLite `data_dictionary` 表。

### 刻意注入的问题（每 30 天约 480 条真值记录）

| 注入类型 | PM | CM | RDC | ETL 处理策略 |
| --- | ---: | ---: | ---: | --- |
| 完全重复记录 | 90 | 30 | 30 | 去重保留首条，记录 `duplicate` |
| 缺失整行 | 60 | — | — | 时间轴对齐补齐 + 插补，记录 `missing_row`（隔离记录补行也会记入，`dq_issues` 共 180 条） |
| 单指标缺失 | 90 | — | — | 按小区线性插补（最多 2 小时）+ 中位数兜底，打 `imputed_<metric>` 标记 |
| 非法比率（>100% / 负值） | 60 | — | — | 隔离到 quarantine，记录 `illegal_rate` |
| 时间戳 +8h 错位 | 60 | — | — | 按文件分区日回退 8h 修复，记录 `timestamp_shift` |
| 单位不一致（kbps / Mbps） | 5,140 行 | — | — | Mbps × 1000 统一为 kbps，记录 `unit_mixed` |
| Schema 错误（未知制式 / 非数值） | 60 | — | — | 隔离到 quarantine，记录 `schema_error` |

## 方法说明

### 聚合与趋势

- 按制式、时段（`local_hour = (UTC+8) mod 24`）和小区聚合；
- 日粒度吞吐量按话务量加权平均，话务量求和，PRB 利用率 / RSRP / SINR / 掉话率 / 切换成功率 / 用户数取小时均值（另保留用户数峰值）；
- 7 日滚动均值（`ma7_*`）；
- 基线为**前 14 日稳健中位数**（`shift(1)` 严格排除当日及未来，防止未来数据泄漏与异常污染）；不足 3 天基线不判定异常；
- 相对偏离 `(当日 - 基线) / |基线|`；z-score `(当日 - 基线) / 前 14 日标准差`；IQR 围栏来自前 14 日 Q1/Q3（1.5×IQR）；
- 方向感知：吞吐量、RSRP、SINR、切换成功率“越低越差”，PRB 利用率、掉话率“越高越差”；`|z| ≥ 3` 或越过 IQR 围栏即标记异常。

### 规则引擎（规则版本 1.0.0）

优先级：`退服 > 配置回归 > 邻区 > 干扰 > 容量 > 弱覆盖`。配置说明见 [config/rules.yaml](config/rules.yaml)。

| 规则 | 触发条件（有基线时） | 可能原因（诊断假设）与建议方向 |
| --- | --- | --- |
| `R-OUT-001` 小区退服 | RDC 含“小区退服”告警，或吞吐量/用户数 < 基线 10% | 核查供电/传输/硬件，恢复后复核邻区补盲 |
| `R-CFG-001` 配置回归 | 倾角/功率偏离小区常态 ≥3 且 RSRP/吞吐量/SINR 劣化 | 复核变更审批，评估回退倾角/功率 |
| `R-NBR-001` 邻区异常 | 切换成功率 < 基线 -5pp | 核查邻区表与切换门限/迟滞 |
| `R-INTF-001` 干扰/质量 | SINR < 基线 -4 dB | 排查干扰源，评估倾角/功率/频点，结合 PRB 评估扩容 |
| `R-CAP-001` 容量/高负荷 | PRB - 基线 ≥ 8pp 且（吞吐量 < 85% 基线 或 用户数 > 125% 基线） | 扩容/载波聚合/负荷均衡，结合倾角调整 |
| `R-COV-001` 弱覆盖 | RSRP < 基线 -5 dB | 评估增大功率、减小下倾角或补点 |

每个案例输出：证据数值（日期、指标均值 vs 基线、变化幅度、RDC 告警）、可能原因（明确为诊断假设）、建议动作列表、验证步骤、回滚注意事项、置信度与风险分。**相关性/规则命中不等同于已证实因果，不承诺优化收益。**

## 输出与文件结构

```
project2/
├── config/
│   ├── data_dictionary.yaml     # 字段契约：来源 / KPI / 公式 / 合法范围
│   └── rules.yaml               # 规则阈值与建议说明
├── src/raninsight/
│   ├── config.py                # 路径与全局常量
│   ├── simulator.py             # 合成数据 + 问题注入 + 隐藏真值
│   ├── storage.py               # Parquet / SQLite 元数据与数据字典
│   ├── etl.py                   # Python + pandas ETL（逐步审计、隔离、插补）
│   ├── analytics.py             # 聚合、7 日趋势、基线、z-score / IQR
│   ├── rules.py                 # 6 条规则、案例合并、风险排行
│   ├── reports.py               # HTML（内联 SVG）与多 Sheet Excel 日报
│   ├── pipeline.py              # 幂等端到端流水线
│   ├── logging_utils.py         # 标准库 logging
│   └── cli.py                   # generate-data / run / report / dashboard
├── dashboard/app.py             # Streamlit + Plotly（7 个标签页）
├── scripts/run_daily.sh         # cron 包装脚本（flock 防重入）
├── deploy/crontab.example       # Linux crontab 示例
├── tests/                       # pytest：字典、ETL、分析、规则、幂等、报告、CLI
├── docs/
│   ├── architecture.svg         # 架构图
│   ├── DATA_DICTIONARY.md       # 数据字典（流水线自动生成）
│   ├── sample/                  # 示例 HTML / Excel 日报
│   └── screenshots/dashboard.png
├── .github/workflows/ci.yml     # ruff + pytest + 流水线冒烟
├── pyproject.toml / requirements.txt
└── README.md
```

运行后生成（已加入 `.gitignore`，可用命令复现）：

```
data/
├── raw/{pm,cm,rdc}/dt=YYYY-MM-DD/        # 原始分区文件 + master/cells.csv + manifest.json
├── bronze/{pm,cm,rdc}_raw.parquet        # 原始字符串快照
├── processed/*.parquet                   # 12 张加工结果表
├── quarantine/{pm,cm,rdc}_quarantine.parquet
├── ground_truth/truth.json               # 注入问题与场景真值
└── metadata.db                           # data_dictionary / etl_audit / dq_issues / pipeline_runs / dataset_versions
reports/daily_report_YYYY-MM-DD.{html,xlsx}
logs/raninsight.log
```

### Dashboard 页面

- **总览**：KPI 卡片、各制式吞吐量 7 日趋势、按 UTC+8 的小时业务画像、近 14 天重点案例。
- **趋势分析**：制式级 KPI 趋势、时段画像、异常日散点分布（小区 × 日期）与明细表。
- **异常小区排行**：风险分 Top 15 条形图、排行明细、PRB vs SINR 问题分布气泡图。
- **单小区下钻**：实际值 / 7 日滚动均值 / 前 14 日基线、统计异常点、案例证据、RDC 告警、CM 配置历史。
- **数据质量**：ETL 各步骤问题占比、`dq_issues` 分布、插补统计与可筛选问题明细。
- **优化建议**：案例列表与可展开的证据化建议。
- **数据字典**：直接读取 SQLite `data_dictionary` 表。

## Linux cron 自动化

```bash
chmod +x scripts/run_daily.sh
crontab deploy/crontab.example   # 请先把示例中的 /home/yyk/project2 改为实际路径
```

- `scripts/run_daily.sh` 使用 `flock -n` 防止重入；首次运行且无 `data/raw/manifest.json` 时自动生成合成数据，之后执行 `run`；
- 应用日志由 `logging` 写入 `logs/raninsight.log`，cron 调度输出追加到 `logs/cron.log`；
- 支持 `RANINSIGHT_REGENERATE=1` 强制重新生成数据、`RANINSIGHT_REPORT_DATE=YYYY-MM-DD` 指定报告日期；
- 流水线失败返回非零退出码，并在 `pipeline_runs` 表记录 `failed` 与错误信息。

## 测试与质量

```bash
pytest                 # 17 passed
ruff check .           # All checks passed!
```

测试覆盖：数据字典字段来源/KPI/公式与 SQLite 注册、kbps/Mbps 换算、比率合法性与非法值隔离、去重、时间戳 ±8h 修复、缺失插补标记、基线不泄漏未来数据、z-score/IQR 触发、规则边界与优先级链、10 个注入场景与案例窗口对齐、流水线幂等重跑（业务数据哈希一致）、HTML/Excel 日报内容、CLI dry-run 与异常日期退出码。

CI 见 [.github/workflows/ci.yml](.github/workflows/ci.yml)：安装依赖 → ruff → pytest → `generate-data` + `run` 冒烟并上传日报 artifact。

## 局限与免责声明

- 数据全部由固定随机种子合成，不代表任何真实运营商网络；故障场景与问题注入用于演示，真实投产需按真实数据契约重新校验字段、阈值与规则。
- RDC 仅包含告警类型/级别/文本，不含工单闭环与根因字段；缺少站点地理、方位角、MR、路测/扫频与业务质量 KPI，干扰/弱覆盖/邻区结论需要现场验证。
- 规则命中与统计偏离只表示“值得排查”，是诊断假设而非已证实因果；任何参数调整前应完成现网核查、影响评估与配置备份，不承诺优化收益。
