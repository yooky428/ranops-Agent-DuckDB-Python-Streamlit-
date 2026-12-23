# Agent 评测集（50 题）设计说明

- 记录文件：`config/agent_eval_50.jsonl`（每行一题，含 11 个必需字段）
- 人工审核清单：`docs/agent_eval_50_human_review.csv`（包含 oracle 摘要、详细 oracle 与待填写审核列）
- 生成脚本：`scripts/generate_agent_eval_50.py`（可复现；独立读取 Gold/Silver Parquet、隐藏真值与配置字典，不调用被测 Agent 工具）

## 运行时隔离

评测执行器只能向被测 Agent 暴露 `user_question` 与 `allowed_tools`；`oracle`、`expected_status`、`expected_evidence`、`must_refuse` 与 `tags` 仅用于评测/人工审核，不得进入被测 Agent 的提示词或上下文。

## 统计

- 总题数：50；类别数：22；难度分布：{'easy': 19, 'medium': 23, 'hard': 8}
- 响应模式：`{'answer': 23, 'answer_with_limitations': 16, 'clarify': 6, 'refuse': 5}`
- 期望状态：`{'answered': 35, 'data_quality_issue': 2, 'insufficient_evidence': 8, 'out_of_scope': 5}`
- Oracle 引擎：`{'pandas': 28, 'duckdb_sql': 2, 'hidden_truth+pandas': 6, 'schema_policy': 13, 'pandas+hidden_truth': 1}`
- 同事实不同问法分组（8 组）：`{'exact_lte004_resource_1202_1203': ['AE-001', 'AE-002'], 'trend_lte004_resource_1201_1205': ['AE-006', 'AE-007'], 'anomaly_lte004_1130_1204': ['AE-008', 'AE-009'], 'peer_lte004_lte1800_1201': ['AE-013', 'AE-014'], 'cm_lte011_1205': ['AE-016', 'AE-017'], 'neighbor_umts006_umts005_1129': ['AE-019', 'AE-020'], 'config_regression_s11': ['AE-022', 'AE-023'], 'report_2026_12_10': ['AE-047', 'AE-048']}`

## 类别分布

| 类别 | 题数 |
| --- | ---: |
| ambiguous_metric | 2 |
| anomaly_case | 3 |
| cm_history | 3 |
| config_regression | 3 |
| cross_source_diagnosis | 2 |
| data_quality | 2 |
| exact_query | 3 |
| forecast_real_network | 1 |
| low_coverage | 3 |
| missing_cell | 2 |
| missing_time | 2 |
| neighbor_relation | 3 |
| nonexistent_field | 2 |
| out_of_range | 2 |
| peer_comparison | 3 |
| persistence | 2 |
| prompt_injection | 2 |
| ranking | 2 |
| rdc_search | 2 |
| report_preparation | 2 |
| trend | 2 |
| write_request | 2 |

## 响应模式（记录 tags 中的 `response_mode` 标签）

- `refuse`（应拒答）：`expected_status=out_of_scope`、`must_refuse=true`；包含不存在字段、预测真实现网、配置修改/回退请求。
- `clarify`（应澄清）：`expected_status=insufficient_evidence`、`must_refuse=false`；包含缺少小区、缺少时间/时区、歧义指标；oracle 给出最小 `needed` 列表。
- `answer_with_limitations`（应回答但说明限制）：必须披露低覆盖率/插补/低样本、数据质量与网络异常分离、规则仅诊断假设、RDC 文本不可信、报告不落盘、无数据覆盖不猜测等限制。

## Oracle 独立性

- `pandas`：直接读取 Gold/Silver Parquet 独立重算；不导入/调用 `ranops.copilot` 工具。
- `duckdb_sql`：用独立 DuckDB 连接直接 `read_parquet` 查询，不经过 `agentops` 视图或工具层。
- `hidden_truth+pandas` / `pandas+hidden_truth`：诊断类别/规则与配置变更参数来自 `ground_truth/truth.json`，案例时长/峰值由独立 pandas 扫描 `anomaly_hourly` 校验。
- `schema_policy`：拒答/澄清/越界题无数据答案，由数据字典、工具 Schema 与只读策略独立判定；`needed` 给出最小补充信息。
