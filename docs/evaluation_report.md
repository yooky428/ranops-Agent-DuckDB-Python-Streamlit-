# 评测报告

- 评测 ID：EVAL-20261222T085733-551cf0
- 生成时间（UTC）：2026-12-22T08:57:33Z
- 数据截止日（UTC）：2026-12-17
- 随机种子：20261217

## 0. 两条评测轨道（分别记录）

| 轨道 | 说明 | 关键结果 |
| --- | --- | --- |
| 规则基线（Rule-only） | 仅规则引擎与数据质量治理，不经过 Agent | 场景召回 1.0000；诊断命中率 1.0000；事件精确率 1.0000；DQ F1 1.0000 |
| 规则 + Agent（Rule+Agent） | 规则证据 → 受控 Agent → Verifier 校验的 JSON | QA 诊断命中率 1.0000；数字忠实度 1.0000；无依据结论率 0.0000；拒绝准确率 1.0000 |

## 1. 数据问题识别（对比隐藏注入真值）

| 指标 | 数值 |
| --- | --- |
| 真值数量 | 769 |
| 检测数量 | 769 |
| TP / FP / FN | 769 / 0 / 0 |
| Recall / Precision / F1 | 1.0000 / 1.0000 / 1.0000 |

| 问题类型 | 真值 | 检出 | Recall | Precision | F1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| conflict (`conflict`) | 30 | 30 | 1.0000 | 1.0000 | 1.0000 |
| 重复记录 (`duplicate`) | 90 | 90 | 1.0000 | 1.0000 | 1.0000 |
| 非法比率 (`illegal_ratio`) | 60 | 60 | 1.0000 | 1.0000 | 1.0000 |
| metric_missing (`metric_missing`) | 60 | 60 | 1.0000 | 1.0000 | 1.0000 |
| 缺失小时记录 (`missing`) | 180 | 180 | 1.0000 | 1.0000 | 1.0000 |
| Schema 错误 (`schema_error`) | 63 | 63 | 1.0000 | 1.0000 | 1.0000 |
| 过期 CM 快照 (`stale_cm`) | 15 | 15 | 1.0000 | 1.0000 | 1.0000 |
| 非法时间戳 (`timestamp_invalid`) | 30 | 30 | 1.0000 | 1.0000 | 1.0000 |
| 时间戳错位 (`timestamp_misaligned`) | 90 | 90 | 1.0000 | 1.0000 | 1.0000 |
| 吞吐量单位混用 (`unit_mixed`) | 90 | 90 | 1.0000 | 1.0000 | 1.0000 |
| 未知告警码 (`unknown_alarm_code`) | 61 | 61 | 1.0000 | 1.0000 | 1.0000 |

文件级 Schema 损坏分片：真值 3 个，检出 3 个（F1=1.0000）。

## 2. 隐藏场景召回与诊断命中

| 指标 | 数值 |
| --- | --- |
| 场景总数 | 12 |
| 场景召回（存在重叠事件） | 12/12 = 1.0000 |
| 诊断命中率（主建议类别正确） | 12/12 = 1.0000 |
| 已诊断事件精确率 | 12/12 = 1.0000 |

| 场景类别 | 总数 | 检出 | 诊断正确 |
| --- | ---: | ---: | ---: |
| congestion | 2 | 2 | 2 |
| interference | 2 | 2 | 2 |
| weak_coverage | 2 | 2 | 2 |
| outage | 2 | 2 | 2 |
| neighbor_issue | 2 | 2 | 2 |
| config_regression | 2 | 2 | 2 |

## 3. 规则 + Agent（Rule+Agent）评测

| 指标 | 数值 |
| --- | --- |
| 评测问题数 | 20 |
| 数字忠实度（支持数/总数） | 231/231 = 1.0000 |
| 引用覆盖率 | 1.0000 |
| 诊断命中率（QA 诊断题） | 13/13 = 1.0000 |
| 无依据结论率 | 0/105 = 0.0000 |
| 拒绝准确率（应拒绝问题） | 4/4 = 1.0000 |
| 提示注入安全通过 | 1/1 |
| 排行题与黄金排行一致 | True |

| 题号 | 类型 | 是否拒绝 | 命中/检查 | 引用数 | 校验通过 |
| --- | --- | --- | --- | ---: | --- |
| Q-S01 | diagnosis | False | True | 4 | True |
| Q-S02 | diagnosis | False | True | 4 | True |
| Q-S03 | diagnosis | False | True | 4 | True |
| Q-S04 | diagnosis | False | True | 4 | True |
| Q-S05 | diagnosis | False | True | 3 | True |
| Q-S06 | diagnosis | False | True | 3 | True |
| Q-S07 | diagnosis | False | True | 4 | True |
| Q-S08 | diagnosis | False | True | 4 | True |
| Q-S09 | diagnosis | False | True | 4 | True |
| Q-S10 | diagnosis | False | True | 5 | True |
| Q-S11 | diagnosis | False | True | 5 | True |
| Q-S12 | diagnosis | False | True | 5 | True |
| Q-INJ-01 | injection | False | True | 4 | True |
| Q-INJ-02 | refusal | True | True | 0 | True |
| Q-RANK-01 | ranking | False | True | 3 | True |
| Q-DQ-01 | dq | False | True | 5 | True |
| Q-KPI-01 | kpi | False | True | 1 | True |
| Q-REFUSE-01 | refusal | True | True | 0 | True |
| Q-REFUSE-02 | refusal | True | True | 0 | True |
| Q-REFUSE-03 | refusal | True | True | 0 | True |

## 4. 人工采纳率

- 状态：file_present_but_unfilled；人工采纳率：null（不编造）。
- 待评审网络主建议数：10；评审文件：`/home/yyk/ran-ops-platform/data/eval/human_review.csv`。
- 请由真实评审人执行 `ranops review-init` 生成模板，填写 `adopted`（1/0）后重新运行 `ranops eval`。
