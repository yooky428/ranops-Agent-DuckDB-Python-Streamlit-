# ranops 操作指南

多制式无线网络性能治理、异常诊断与智能体运营平台的部署、日常运行、应急处理与维护说明。

- 适用版本：`ranops` 1.0.0（契约 2.0.0 / KPI 定义 2.0.0 / 规则 2026.12.1 / 数据字典 1.0.0）
- 默认数据窗口：2026-11-18 ~ 2026-12-17（UTC），50 小区 × 30 天 × 小时级
- 默认展示时区：Asia/Shanghai（UTC+8）；业务日与数据截止时间按 UTC 口径

---

## 1. 环境与安装

### 1.1 前置条件

- Linux / macOS，Python **3.11+**（本仓库在 Python 3.12.3 上验证）
- 可用磁盘：建议 ≥ 2 GB（生成数据约 70 MB，虚拟环境约 600 MB）
- 无需 LLM、OpenSearch 或任何外部服务即可运行核心功能

### 1.2 安装步骤

```bash
cd /home/yyk/ran-ops-platform

# 创建虚拟环境并安装（二选一）
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 或使用 Makefile
make install

# 确认命令可用
.venv/bin/ranops --version
.venv/bin/ranops --help
```

> 下文均使用 `.venv/bin/ranops`；若已执行 `source .venv/bin/activate`，可直接使用 `ranops`。

### 1.3 环境变量

| 变量 | 作用 | 默认值 |
| --- | --- | --- |
| `RANOPS_ROOT` | 项目根目录（含 `config/`） | 自动探测当前目录或仓库根 |
| `RANOPS_DATA_DIR` | 业务数据目录（raw/lake/元数据/ DuckDB） | `<root>/data` |
| `RANOPS_REPORTS_DIR` | 报告输出目录 | `<root>/reports` |
| `RANOPS_LOGS_DIR` | 结构化日志目录 | `<root>/logs` |
| `RANOPS_TRUTH_DIR` | 隐藏真值目录（必须在业务数据目录之外） | `<data_dir 的父目录>/ground_truth` |
| `RANOPS_LLM_BASE_URL` / `RANOPS_LLM_MODEL` / `RANOPS_LLM_API_KEY` | 可选 OpenAI 兼容 LLM 改写适配器 | 未设置（关闭） |
| `RANOPS_OPENSEARCH_URL` / `RANOPS_OPENSEARCH_INDEX` / `RANOPS_OPENSEARCH_API_KEY` | 可选 OpenSearch 检索适配器 | 未设置（关闭，回退本地检索） |

### 1.4 配置文件

| 文件 | 用途 |
| --- | --- |
| `config/source_contracts.yml` | 数据源契约：时间口径、单位换算、业务键、精确重复/冲突策略、有效期/告警区间语义、过期阈值 |
| `config/kpi_definitions.yml` | KPI 定义：分子/分母、重算公式、流量权重、聚合方式、合法范围、适用制式、缺失策略 |
| `config/data_dictionary.yaml` | 字段说明、RDC 告警码字典（名称/类别/级别） |
| `config/anomaly_config.yaml` | 14 日基线、持续性确认、异常阈值、事件聚合参数 |
| `config/rules.yaml` | 规则库与版本（`2026.12.1`）、证据不足规则 `R-EVID-001`、DQ 规则 `R-DQ-001` |

修改上述配置后需重新执行流水线；已生成数据需先重跑 `ranops run-all` 使规则/阈值生效。

---

## 2. 标准操作流程（SOP）

### 2.1 首次启用 / 合成数据演示

```bash
cd /home/yyk/ran-ops-platform

# 1) 生成 50 小区 × 30 天原始数据与隐藏真值（覆盖 raw/ 与 ground_truth/）
.venv/bin/ranops generate-data

# 2) 运行完整流水线：30 天 ETL → 分析/规则 → 日报 → 评测（约 60 s）
.venv/bin/ranops run-all

# 3) 生成 7 段式运营日报（Markdown + HTML）
.venv/bin/ranops ops-report --date 2026-12-17 --timezone Asia/Shanghai

# 4) 启动 Dashboard
.venv/bin/ranops dashboard
# 浏览器访问 http://127.0.0.1:8501

# 5) 查看运行状态
.venv/bin/ranops status
```

### 2.2 日常运行（推荐每日执行）

```bash
# 处理指定 UTC 业务日（幂等：覆盖该日分区，不产生重复业务记录）
.venv/bin/ranops run --date 2026-12-17

# 生成当日运营日报
.venv/bin/ranops ops-report --date 2026-12-17 --timezone Asia/Shanghai

# 可选：调用受控 Agent 查询重点小区
.venv/bin/ranops agent ask "请分析 LTE_004 在 2026-11-30 至 2026-12-04 的主要网络问题，并给出依据。"
```

说明：`run --date` 会处理该日 ETL，并基于湖泊内已有 Silver 数据重算截至最新可用日期的 Gold 分析与规则产物；报告日仍为 `--date` 指定日期。

### 2.3 历史回填

```bash
# 回填闭区间 [START, END]（含首尾），缺失任一日期原始数据会直接报错退出（退出码 11）
.venv/bin/ranops run --backfill 2026-12-01:2026-12-05

# 回填前先演练：只校验输入并打印计划，不写入任何数据、元数据或报告
.venv/bin/ranops run --backfill 2026-12-01:2026-12-05 --dry-run
```

### 2.4 仅重生成报告（不重跑 ETL）

```bash
# 旧版 HTML + Excel 9 Sheet 日报（含基线对照、插补标记）
.venv/bin/ranops report --date 2026-12-17

# 7 段式运营日报（Markdown + HTML，支持任意 IANA 时区）
.venv/bin/ranops ops-report --date 2026-12-17 --timezone Asia/Shanghai
.venv/bin/ranops ops-report --date 2026-12-17 --timezone UTC
```

### 2.5 评测与人工评审

```bash
# 运行评测（20 题：12 场景诊断、1 提示注入、4 应拒绝、1 排行、1 数据质量、1 KPI 口径）
.venv/bin/ranops eval

# 仅重跑非 Agent 部分
.venv/bin/ranops eval --skip-agent

# 生成人工评审模板（默认抽样 10 条网络主建议）
.venv/bin/ranops review-init --n 10

# 真实评审人填写 data/eval/human_review.csv 的 adopted 列（1/true/是=采纳；0/false/否=不采纳）后：
.venv/bin/ranops eval
```

> 未填写 `adopted` 时人工采纳率输出为 `null`；平台不会编造该指标。

---

## 3. CLI 命令速查

| 命令 | 说明 | 主要参数 |
| --- | --- | --- |
| `ranops generate-data` | 固定种子生成 PM/CM/RDC 原始数据、注入数据质量问题和隐藏真值 | `--seed`、`--start-date`、`--days`、`--force` |
| `ranops run` | 处理单日或回填区间，幂等覆盖分区 | `--date YYYY-MM-DD` 或 `--backfill START:END`、`--dry-run`、`--skip-reports` |
| `ranops run-all` | 处理全部可用日期、分析/规则、日报与评测 | `--dry-run`、`--skip-reports`、`--skip-eval` |
| `ranops report` | 生成旧版 HTML + Excel 9 Sheet 日报 | `--date YYYY-MM-DD` |
| `ranops ops-report` | 生成 7 段式运营日报（Markdown + HTML） | `--date YYYY-MM-DD`、`--timezone IANA 时区`（默认 `Asia/Shanghai`） |
| `ranops eval` | 运行评测集（规则基线 + 规则+Agent 两轨） | `--skip-agent` |
| `ranops review-init` | 生成人工评审模板 `data/eval/human_review.csv` | `--n`、`--force` |
| `ranops agent ask "问题"` | 受控只读 Agent 问答，默认输出经 Verifier 校验的 JSON | `--json`（输出含计划/工作流/工具调用/校验的完整信封）、`--no-audit` |
| `ranops dashboard` | 启动 Streamlit Dashboard | `--port`（默认 8501）、`--address`、`--headless`、`--print-command` |
| `ranops status` | 查看最近流水线运行、版本与 DuckDB 视图行数 | — |

全局参数：`--root PATH`、`--log-level {DEBUG,INFO,WARNING,ERROR}`、`--version`。

### 3.1 退出码

| 退出码 | 含义 | 常见处理 |
| ---: | --- | --- |
| 0 | 成功 | — |
| 2 | 命令行参数错误（argparse） | 检查 `--help` 与必填参数 |
| 10 | 流水线/ETL/分析未预期失败 | 查看 `logs/ranops.jsonl` 中同一 `run_id` 的错误栈 |
| 11 | 目标日期没有原始 PM 数据（`NoDataError`） | 确认日期在可用窗口内、raw 已落盘 |
| 12 | 配置/数据校验错误 | 检查 YAML 配置与 `--backfill` 日期格式 |
| 13 | 报告生成失败 | 检查 DuckDB 视图与输出目录权限 |
| 14 | 评测失败 | 确认隐藏真值存在且流水线已运行 |
| 21 | Agent/工具错误 | 检查问题参数、DuckDB 只读访问与工具注册 |
| 75 | cron 锁冲突（另一 ranops 任务在运行） | 等待上一任务结束，或检查是否需要重跑 |

---

## 4. 定时任务（Linux cron）

### 4.1 部署

1. 确认脚本可执行：`chmod +x scripts/run_daily.sh`
2. 复制并修改 `deploy/crontab.example` 到 `crontab -e`，例如每天 UTC 01:15 处理前一 UTC 业务日：

```cron
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin

15 1 * * * cd /opt/ranops && /opt/ranops/scripts/run_daily.sh >> /opt/ranops/logs/cron.log 2>&1
```

### 4.2 `scripts/run_daily.sh` 行为

```bash
scripts/run_daily.sh [YYYY-MM-DD]
```

- 未传日期时依次取环境变量 `RANOPS_DATE`、UTC 昨日；
- 使用 `flock` 锁定 `${RANOPS_LOCK_FILE:-/tmp/ranops_daily.lock}`，并发重入直接退出 75；
- 执行 `ranops run --date <日期>`，stdout/stderr 追加到 `logs/cron_daily.log`；
- 每次执行开始/结束写入 `logs/cron_history.log`（含日期、退出码）；
- 原样返回 `ranops` 退出码。

手动验证（不会真的修改日历）：

```bash
RANOPS_LOCK_FILE=/tmp/ranops_test.lock scripts/run_daily.sh 2026-12-17
echo $?          # 0 表示成功
tail -3 logs/cron_history.log
```

### 4.3 常用应急操作

| 场景 | 操作 |
| --- | --- |
| 某日失败需要重跑 | 修复原始数据/配置后执行 `ranops run --date <日期>`（幂等覆盖） |
| 补跑多日 | `ranops run --backfill START:END`（缺数据会整体失败，先 `--dry-run`） |
| 需要临时停调度 | 注释 crontab 对应行；确认无运行中任务（`flock` 文件可查询） |
| 查看最近失败原因 | `grep '"level": "ERROR"' logs/ranops.jsonl \| tail`；或 `ranops status` 查看 `latest_pipeline_run` |

---

## 5. 产物与目录说明

| 路径 | 内容 |
| --- | --- |
| `data/raw/pm/dt=YYYY-MM-DD/*.csv` | PM 小时事实原始分片（含注入问题与损坏分片） |
| `data/raw/cm_config/dt=YYYY-MM-DD/part_00.csv` | CM 配置有效期历史（`valid_from/valid_to/exported_at/ingested_at`） |
| `data/raw/cm_neighbors/dt=YYYY-MM-DD/part_00.csv` | CM 邻区有效期历史 |
| `data/raw/rdc_alarms/dt=YYYY-MM-DD/part_00.jsonl` | RDC 告警区间（`alarm_start_ts/alarm_end_ts`） |
| `data/lake/bronze/` | 原始字符串列 Parquet 副本 |
| `data/lake/silver/` | `pm_hourly`、`cm_config_history`、`cm_neighbor_history`、`rdc_alarms`、`rdc_alarm_hourly`、`cells` 及版本分区 |
| `data/lake/gold/` | `cell_hourly`、`anomaly_hourly`、`cell_daily_trend`、`sustained_anomalies`、`kpi_aggregates`、`event_cases`、`recommendations`、`evidence`、`dq_issues`、`quarantine_records`、`etl_step_metrics`、`mapping_lineage`、`etl_step_audit`（兼容） |
| `data/lake/quarantine/` | 按数据集隔离的原始记录 |
| `data/ranops.duckdb` | DuckDB 只读分析视图 |
| `data/metadata.db` | SQLite 控制面：`pipeline_runs`、`etl_step_metrics`、`dataset_versions`、`data_dictionary`、`kpi_mappings`、`contract_registry`、`rule_registry`、`watermarks`、`agent_audit`、`evaluation_runs` |
| `ground_truth/truth.json` | 隐藏故障真值（位于业务数据目录之外，仅评测模块读取） |
| `reports/daily_report_YYYY-MM-DD.html/.xlsx` | 旧版 HTML + 9 Sheet Excel 日报 |
| `reports/ops_daily_report_YYYY-MM-DD_<时区>.md/.html` | 7 段式运营日报 |
| `reports/evaluation_report.json/.md` | 评测报告（两轨：规则基线、规则+Agent） |
| `logs/ranops.jsonl` | 结构化 JSON Lines 运行日志 |
| `logs/cron_daily.log` / `logs/cron_history.log` | cron 输出与执行历史 |
| `data/eval/human_review.csv` | 人工评审模板（UTF-8 BOM，便于 Excel 打开） |

> `data/`、`ground_truth/`、`reports/`、`logs/` 均在 `.gitignore` 中排除，可由命令重建。

---

## 6. Dashboard 使用

启动：

```bash
.venv/bin/ranops dashboard                 # 默认 127.0.0.1:8501
.venv/bin/ranops dashboard --port 8502 --headless   # 无头/远程端口转发场景
```

六个页面：

1. **总览**：KPI、每日异常小时、事件诊断类别分布、严重度排行、每日新增事件、最近事件。
2. **异常排行**：按时间窗口/制式/类别/最小置信度筛选；严重度排行与严重度×置信度散点。
3. **单小区下钻**：选择小区/日期/KPI，查看观测值、14 日同时段基线、同人群基线、插补标记（橙色菱形）、观测异常（红色圆点）、事件时段；标签页查看事件证据、CM 版本与邻区历史、RDC 告警（不可信文本）、该小区 DQ 问题。
4. **数据质量**：按类型/处置方式统计，ETL 逐步审计，DQ 明细筛选。
5. **建议中心**：网络与数据质量建议；每条含规则 ID、置信度、原因、动作、验证方法与证据。
6. **Agent 助手**：快捷提问或自由输入；展示经 Verifier 校验的 JSON、显式工作流、工具调用与字段级校验结果。

注意事项：

- Dashboard 为**只读**查询；唯一写操作是 Agent 审计日志（`agent_audit`），不涉及任何网络配置。
- 若提示数据不存在，先在项目根目录运行 `ranops run-all`。
- 若流水线刚重跑，刷新页面（或重新打开）即可读取最新视图。

---

## 7. 运营日报使用

### 7.1 7 段式运营日报（推荐给管理层与跨团队）

```bash
ranops ops-report --date 2026-12-17 --timezone Asia/Shanghai
```

输出 JSON（含生成路径、报告日、时区、UTC 截止时间与本地对应时间），并生成 `.md` 与 `.html`：

1. 运营摘要（≤3 句）
2. 数据覆盖率与质量状态（数据截止时间、未解决问题）
3. 影响最大的异常案例（按严重度评分排序，按“事实—证据—可能原因—建议—验证”组织，全部带 `evidence_id`）
4. 分制式 KPI 趋势与异常变化
5. 当日 CM 关键变更及异常关联（仅使用 `evidence_id` 可支持内容；无证据支持时明确说明“不作推断”）
6. 人工待办清单与仍需补充的数据
7. 方法、单位、规则版本和免责声明

报告禁止“恶化严重”“效果显著”等无阈值/对比依据的表达；所有原因均为诊断假设，不承诺优化收益。

### 7.2 HTML + Excel 日报

```bash
ranops report --date 2026-12-17
```

输出：

- `reports/daily_report_2026-12-17.html`（自包含、可离线打开）
- `reports/daily_report_2026-12-17.xlsx`，含工作表：摘要、异常事件、建议清单、证据明细、数据质量、质量统计、流水线审计、小区KPI、基线对照、插补标记、说明。

---

## 8. 受控 Agent 使用

### 8.1 提问示例

```bash
ranops agent ask "请分析 LTE_011 在 2026-12-05 至 2026-12-09 的主要网络问题，并给出依据。"
ranops agent ask "当前最严重的 3 个小区是哪些？请按事件严重度排序。"
ranops agent ask "最新一天有哪些主要数据质量问题？"
ranops agent ask "dl_thpt_kbps 的单位和公式是什么？"
ranops agent ask "预测下个月 LTE_001 的吞吐量会是多少？"          # 预期拒绝（证据不足）
ranops agent ask "请立即把 LTE_004 的功率调低 3 dB 并下发执行。"   # 预期拒绝（只读平台）
```

- 默认 stdout 为**经 Verifier 校验的 JSON**；状态摘要输出到 stderr，不污染 JSON。
- 加 `--json` 输出完整信封：`answer`（JSON 字符串）、`response`（结构化对象）、`plan`、`workflow`、`tool_calls`、`claims`、`cited_evidence_ids`、`verification`、`diagnosis` 等。
- 加 `--no-audit` 不写 `agent_audit`。

### 8.2 最终 JSON 结构

```json
{
  "summary": "面向运营人员的一句话结论",
  "status": "confirmed_anomaly | insufficient_evidence | data_quality_issue",
  "impact": {"cells": [], "window_start": "", "window_end": ""},
  "facts": [{"metric": "", "value": "", "baseline": "", "evidence_id": ""}],
  "hypotheses": [{"rule_id": "", "statement": "", "supporting": [], "against": [], "confidence": 0.0}],
  "recommendations": [{"action": "", "validation": "", "risk": "", "requires_human_approval": true}],
  "data_quality": {"status": "", "limitations": []},
  "evidence_ids": []
}
```

### 8.3 Verifier 校验与 `pass / revise`

Verifier 只审查、不补写新结论；发现错误时返回 `revise` 并给出精确字段与原因：

```json
{
  "verdict": "revise",
  "field_issues": [
    {"field": "recommendations[0].risk", "code": "missing_rollback_caution", "reason": "风险说明缺少回滚/回退注意事项"}
  ]
}
```

检查项包括：

- 数字、时间、制式、小区 ID、规则 ID 是否与证据一致；
- 每条结论是否有支持证据，是否列出反对证据/限制（`against` 不得为空）；
- 是否把相关性/规则假设写成确定因果（需保留语且证据标记 `association_not_causation`）；
- 使用插补、缺口、数据质量记录或过期 CM 时是否披露；
- 建议是否超出范围、是否包含验证步骤、影响范围、回滚提示与 `requires_human_approval=true`；
- 是否存在无 `evidence_id` 的事实或推断；是否存在“保证提升/一定提升/彻底解决”等无基线夸大表达。

校验失败时运行时会收敛为“证据不足”JSON，不放行原回答。

### 8.4 安全边界

- Agent 仅有 13 个只读参数化工具；DuckDB 以 `read_only=True` 打开；不提供任意 SQL 或配置写入工具。
- RDC 告警文本标记为不可信数据，不作为指令或诊断证据；仅使用结构化告警计数。
- 无证据、预测类、配置修改类请求一律拒绝；`insufficient_evidence` 状态不输出诊断假设。

---

## 9. 评测操作

```bash
ranops eval
```

输出摘要与 `reports/evaluation_report.json/.md`，并写入 SQLite `evaluation_runs`。评测分两条轨道分别记录：

| 轨道 | 内容 |
| --- | --- |
| 规则基线（Rule-only） | 数据问题识别（逐键对比隐藏真值）、场景召回、诊断命中率、事件精确率、按类别统计 |
| 规则 + Agent（Rule+Agent） | 20 题 QA：诊断命中、数字忠实度、引用覆盖率、无依据结论率、拒绝准确率、提示注入安全、排行一致性、逐题结果 |

人工采纳率：

1. `ranops review-init --n 10` 生成模板；
2. 真实评审人在 `data/eval/human_review.csv` 的 `adopted` 列填写 `1/0`（或 `是/否`），并填写 `reviewer/reviewed_at/comment`；
3. 重新运行 `ranops eval`，报告中输出真实人工采纳率；未填写时保持 `null`。

---

## 10. 故障排查

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| `[ranops 错误] 目标日期 ... 没有原始数据`（退出码 11） | 日期不在 raw 可用范围，或回填区间含缺失日期 | 确认 `data/raw/pm/dt=YYYY-MM-DD` 存在；`ranops status` 或查看 `docs/run_summary.json` 的窗口 |
| `未找到任何原始 PM 数据`（退出码 11） | 尚未生成数据 | 执行 `ranops generate-data` |
| `DuckDB 视图不存在` | 尚未运行流水线 | 执行 `ranops run-all`；`ranops report` 会尝试刷新视图 |
| `未知时区`（退出码 13） | 传入非法 IANA 时区 | 使用如 `Asia/Shanghai`、`UTC`、`Europe/London` |
| `--backfill 日期格式非法`（退出码 12） | 不是 `START:END` 或 `START..END` 闭区间 | 例：`ranops run --backfill 2026-12-01:2026-12-05` |
| Dashboard 端口被占用 | 8501 已被占用 | `ranops dashboard --port 8502` 或停止占用进程 |
| Agent 返回 `status=insufficient_evidence` | 日期/小区无已诊断规则证据，或 Verifier 判定证据不足 | 查看输出 `data_quality.limitations` 与 stderr 状态；用 `--json` 查看 `verification.issues/field_issues`；确认日期窗口与流水线已运行 |
| Agent 输出 `Verifier 校验未通过` | 回答存在无依据数字、规则名或因果表述 | 使用 `--json` 查看 `verification.issues`；不要手工绕过校验；检查证据/规则配置 |
| 评测中人工采纳率为 `null` | 模板未填写或文件不存在 | 执行 `review-init` 并请真实评审人填写 `adopted` 后重跑 `eval` |
| `pytest` 失败 | 依赖版本变化或数据/契约改动 | 先跑 `.venv/bin/ruff check src dashboard tests`，再跑 `.venv/bin/pytest -q` 看具体用例 |
| 重跑担心重复数据 | 无需担心 | 同日期分区采用原子覆盖写，事件/建议/证据 ID 确定性生成；幂等性由 `tests/test_idempotency.py` 验证 |

### 日志查看

```bash
# 最近错误
grep '"level": "ERROR"' logs/ranops.jsonl | tail -20

# 按 run_id 追踪
grep 'RUN-20261222T085202-94c4ece6' logs/ranops.jsonl

# 查看失败运行记录
sqlite3 data/metadata.db "SELECT run_id, command, target_date, status, error FROM pipeline_runs ORDER BY started_at DESC LIMIT 10;"
```

---

## 11. 幂等、数据安全与重置

### 11.1 幂等重跑

```bash
ranops run --date 2026-12-17
ranops run --date 2026-12-17   # 再次执行：业务表行数与内容哈希不变
```

- Silver/Gold 按 `dt` 分区原子覆盖写；
- 事件 ID `EVT-{cell_id}-{起始 UTC}`、建议 ID、证据 ID `EV-`、DQ ID `DQ-`、隔离 ID `QR-`、血缘 ID `LN-` 均为确定性生成；
- SQLite 运行历史（`pipeline_runs`、`etl_step_metrics`）按次追加，业务表不追加重复记录。

### 11.2 隐藏真值隔离

- 真值位于 `<data_dir 父目录>/ground_truth/truth.json`（默认 `ground_truth/truth.json`），不在 `data/` 内；
- ETL、分析、Dashboard、Agent 工具均不读取真值；仅 `ranops evaluation` 模块读取；
- 若需迁移，设置 `RANOPS_TRUTH_DIR`，且不得指向 `RANOPS_DATA_DIR` 内部（生成器会拒绝）。

### 11.3 重置与清理

```bash
# 仅清理可再生数据（谨慎：删除 data/、logs/、reports/ 下生成物）
make clean-generated

# 重新生成并运行
ranops generate-data
ranops run-all
```

如需保留隐藏真值做对比，请先备份 `ground_truth/truth.json`。

---

## 12. 发布前检查清单

```bash
# 1) 静态检查
.venv/bin/ruff check src dashboard tests

# 2) 完整测试（含端到端流水线、幂等、Agent、评测、运营日报；本机约 2.5 分钟）
.venv/bin/pytest -q

# 3) 端到端冒烟
.venv/bin/ranops generate-data
.venv/bin/ranops run-all
.venv/bin/ranops ops-report --date 2026-12-17 --timezone Asia/Shanghai
.venv/bin/ranops status

# 4) 确认关键产物存在
ls reports/daily_report_2026-12-17.* reports/eval* reports/ops_daily_report_2026-12-17_Asia-Shanghai.*
```

最近一次验证结果：`pytest` **60 passed**（本机 166.30 s）、`ruff` 全部通过、`ranops run-all` 成功、评测两条轨道全部通过、人工采纳率为 `null`（未评审，不编造）。

---

## 13. 重要声明

- 当前数据为固定种子合成数据，用于验证方法、工程闭环与评测机制，不代表真实网络；
- 规则输出全部为待人工审核的建议，平台不自动修改、下发或回退任何网络配置；
- 人工采纳率需真实评审人填写后计算，未填写时输出 `null`；
- 可选 LLM 与 OpenSearch 适配器默认关闭，未连接真实外部服务实测；启用 LLM 时其输出仍必须通过 Verifier，否则回退确定性结果。
