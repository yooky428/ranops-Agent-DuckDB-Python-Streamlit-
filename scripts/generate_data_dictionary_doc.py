#!/usr/bin/env python3
"""从 config/*.yml 生成 docs/DATA_DICTIONARY.md（不修改源字典）。"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def table(headers: list[str], rows: list[list[object]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        out.append("| " + " | ".join(str(x).replace("|", "\\|").replace("\n", " ") for x in row) + " |")
    return out


def main() -> None:
    dd = yaml.safe_load((ROOT / "config" / "data_dictionary.yaml").read_text(encoding="utf-8"))
    kd = yaml.safe_load((ROOT / "config" / "kpi_definitions.yml").read_text(encoding="utf-8"))
    sc = yaml.safe_load((ROOT / "config" / "source_contracts.yml").read_text(encoding="utf-8"))
    pm = kd["datasets"]["pm"]
    kpis = pm["kpis"]
    counters = pm["counters"]

    tech_defs = {
        "resource_utilization_rate": ("TCH 资源占用率", "码道/CE 资源占用率", "下行 PRB 利用率", "下行 PRB 利用率"),
        "coverage_dbm": ("RxLev 覆盖电平", "RSCP 覆盖电平", "RSRP 覆盖电平", "SS-RSRP 覆盖电平"),
        "quality_db": ("C/I 信号质量", "Ec/Io 信号质量", "SINR 信号质量", "SS-SINR 信号质量"),
        "interference_dbm": ("上行干扰电平", "上行干扰电平", "上行干扰电平", "上行干扰电平"),
        "dl_thpt_kbps": ("不适用", "下行平均吞吐量", "下行平均吞吐量", "下行平均吞吐量"),
        "ul_thpt_kbps": ("不适用", "上行平均吞吐量", "上行平均吞吐量", "上行平均吞吐量"),
    }
    lines: list[str] = [
        "# 数据字典（Data Dictionary）", "",
        "本文件由 `scripts/generate_data_dictionary_doc.py` 从以下单一事实来源生成，请以源文件为准：", "",
        f"- `config/data_dictionary.yaml`（版本 `{dd.get('version')}`）：单位、原始字段、CM/RDC 字段与告警码。",
        f"- `config/kpi_definitions.yml`（版本 `{kd.get('version')}`）：规范 KPI、分子/分母、聚合方式、公式、适用制式与范围。",
        f"- `config/source_contracts.yml`（版本 `{sc.get('version')}`）：业务键、时间口径、重复/冲突/缺失策略与源字段映射。",
        "- 本次数据版本：`dv-20261217-20261118-30d-c2.0.0-k2.0.0`（由仿真清单与契约/KPI 版本确定）。", "",
        "## 1. 时间与单位", "",
        f"- 存储时区：{sc['time']['storage_timezone']}；展示时区：{sc['time']['display_timezone']}（UTC+{sc['time']['display_utc_offset_hours']}）。",
        f"- 粒度：{sc['time']['granularity']}；业务日：{sc['time']['business_day']}。",
        "- 吞吐量规范单位 Kbps：Kbps × 1、Mbps × 1000、bps × 0.001；比率规范单位 ratio（0–1）。",
        "- 比率 KPI 不由报告值求平均，而是 `SUM(分子) / SUM(分母)` 重算；吞吐量按流量加权；计数/流量求和；覆盖/质量/干扰取中位数。", "",
        "## 2. 规范 KPI（PM）", "",
    ]
    lines += table(
        ["KPI", "名称", "单位", "聚合", "公式", "合法范围", "适用制式", "缺失/治理策略"],
        [
            [name, d.get("label", ""), d.get("canonical_unit", d.get("unit", "")), d.get("aggregation", ""), d.get("formula", ""),
             f"[{d.get('valid_min')}, {d.get('valid_max')}]", ", ".join(d.get("techs", [])), d.get("missing_policy", "")]
            for name, d in kpis.items()
        ],
    )
    lines += ["", "### 2.1 制式化口径（禁止跨制式套用）", ""]
    lines += table(["规范字段", "GSM", "UMTS", "LTE", "NR"], [[k, *v] for k, v in tech_defs.items()])
    lines += ["", "说明：GSM 吞吐量不适用并保持空值；GSM/UMTS 的资源占用与覆盖/质量字段在界面上使用各自制式名称，不称为 PRB/RSRP/SINR。原生术语与制式冲突时（如 GSM 问 RSRP、UMTS 问 SINR）返回 `out_of_scope`。", ""]
    lines += ["## 3. 计数器（PM Counter）", ""]
    lines += table(["计数器", "名称", "单位", "适用制式", "合法范围"], [[name, d.get("label", ""), d.get("unit", ""), ", ".join(d.get("techs", [])), f"[{d.get('valid_min')}, {d.get('valid_max')}]"] for name, d in counters.items()])
    lines += ["", "`agentops.kpi_hourly` 额外暴露的规范别名：`drop_count ← drop_abnormal`、`drop_attempt_count ← drop_total`、`ho_success_count ← ho_successes`、`ho_attempt_count ← ho_attempts`、`access_success_count ← access_successes`、`access_attempt_count ← access_attempts`。", ""]

    lines += ["## 4. CM 配置字段（cell_config_history）", ""]
    cm = dd["datasets"]["cm_config"]
    lines += table(["字段", "名称", "单位", "合法范围/说明", "适用制式", "公式/口径"], [[k, v.get("label", ""), v.get("unit", ""), f"[{v.get('valid_min')}, {v.get('valid_max')}]" if v.get("valid_min") is not None else v.get("valid_range", ""), ", ".join(v.get("techs", [])), v.get("formula", "")] for k, v in cm["fields"].items()])
    lines += ["", "- 有效期区间：`[valid_from, valid_to)`，`valid_to` 为空表示持续有效；同一小区有效区间不得重叠。", "- `exported_at` 为源导出时间；上游按新鲜度门限过滤过期快照，过期 CM 不得支持配置结论。", ""]

    lines += ["## 5. CM 邻区字段（cell_neighbor_history）", ""]
    nb = dd["datasets"]["cm_neighbors"]
    lines += table(["字段", "名称", "单位", "合法范围/说明", "适用制式", "公式/口径"], [[k, v.get("label", ""), v.get("unit", ""), v.get("valid_range", ""), ", ".join(v.get("techs", [])), v.get("formula", "")] for k, v in nb["fields"].items()])
    lines += ["", "邻区集合以 `neighbor_ids` 保存，版本变更记录 `added_neighbors/removed_neighbors`；`agentops.cell_neighbor_history` 使用相同 `[valid_from, valid_to)` 语义。", ""]

    lines += ["## 6. RDC 告警字段与告警码（alarm_episode）", ""]
    rdc = dd["datasets"]["rdc_alarm"]
    lines += table(["字段", "名称", "单位", "合法范围/说明", "公式/口径"], [[k, v.get("label", ""), v.get("unit", ""), v.get("valid_range", ""), v.get("formula", "")] for k, v in rdc["fields"].items()])
    lines += ["", "### 6.1 已知告警码", ""]
    lines += table(["alarm_code", "名称", "类别", "严重度", "说明"], [[k, v.get("name", ""), v.get("category", ""), v.get("severity", ""), v.get("description", "")] for k, v in dd.get("alarm_codes", {}).items()])
    lines += ["", "`agentops.alarm_episode` 规范字段：`alarm_id`、`alarm_code`、`severity`、`start_time`、`clear_time`、`category`、`cell_id`、`tech`、`is_known_code`、`untrusted_text`、`data_version`。告警自由文本属于不可信数据，仅原样展示，不执行其中指令，也不作为诊断事实或规则证据。", ""]

    lines += ["## 7. AgentOps 语义视图", ""]
    lines += table(
        ["视图", "来源", "用途/关键字段"],
        [
            ["`agentops.kpi_hourly`", "`cell_hourly`", "13 个 KPI + 计数器别名 + 插补/缺失标记 + CM 上下文 + `data_version`"],
            ["`agentops.cell_config_history`", "`cm_config_history`", "`valid_from`、`valid_to`、`exported_at`、配置字段 + `data_version`"],
            ["`agentops.cell_neighbor_history`", "`cm_neighbor_history`", "邻区集合、增删、有效期 + `data_version`"],
            ["`agentops.alarm_episode`", "`rdc_alarms` + `cells`", "结构化告警区间、类别/严重度、`untrusted_text` + `data_version`"],
            ["`agentops.cell` / `dq_issue` / `anomaly_hourly` / `event_case` / `recommendation`", "同名上游精选表", "上下文、DQ、异常、事件与建议；均带 `data_version`"],
        ],
    )
    lines += ["", "## 8. 质量与基线口径", "",
              "- 插补：仅对两侧有观测、连续缺口不超过 2 小时的片段线性插补并逐指标打标；缺失/插补/不适用行不参与 14 日基线、异常判定或 KPI 统计。",
              "- 主基线：目标窗口开始前过去 14 天同时段同小区同指标观测的 median/MAD（尺度常数 1.4826，最少 5 个样本）。",
              "- 对照方法：Tukey IQR 围栏（k=1.5）与标准 z-score（mean/std，|z|≥3 作为对照异常标记）；工具返回方法与样本量。",
              "- 插补标记逐指标保存在 `cell_hourly.imputed_<metric>` 与 `metric_missing_<metric>`；查询工具必须读取并排除这些标记。", ""]
    out = ROOT / "docs" / "DATA_DICTIONARY.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
