"""Agent 之外的确定性报告渲染器：只消费 prepare_report_data 返回的数据包，不调用工具、不重算指标。"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _md(v: Any) -> str:
    return ("" if v is None else str(v)).replace("|", "\\|").replace("\n", " ")


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(_md(x) for x in r) + " |")
    return "\n".join(lines)


def _data(envelope: dict[str, Any]) -> dict[str, Any]:
    if "result" in envelope and isinstance(envelope.get("result"), dict):
        return envelope["result"]
    return envelope


def render_markdown(envelope: dict[str, Any]) -> str:
    r = _data(envelope)
    sections = r.get("sections") or {}
    ev = envelope.get("evidence_id", "")
    out: list[str] = []
    out.append(f"# AgentOps 日报数据报告 {r.get('report_date', '')}")
    out.append("")
    out.append(f"- 业务日口径：{r.get('business_day_basis', 'UTC')}")
    out.append(f"- 展示时区：{r.get('display_timezone', 'UTC')}")
    out.append(f"- 数据版本：{envelope.get('data_version', '')}")
    out.append(f"- 证据编号：{ev}")
    out.append("- 声明：数据为固定种子合成数据；报告只读，规则结论为候选假设，不构成因果证明；平台不自动修改配置。")
    out.append("")
    if "overview" in sections:
        ov = sections["overview"]
        out.append("## 1. 概览")
        out.append("")
        out.append(f"- 范围内小区数：{ov.get('cells_in_scope')}")
        out.append(f"- 制式：{', '.join(ov.get('techs_in_scope') or [])}")
        cov = ov.get("coverage") or {}
        out.append(f"- 数据覆盖：{cov.get('data_start')} ~ {cov.get('data_end')}；请求窗口覆盖率 {cov.get('coverage_ratio')}")
        out.append("")
    if "kpi_summary" in sections:
        ks = sections["kpi_summary"]
        out.append("## 2. 小区 KPI 日汇总")
        out.append("")
        rows = ks.get("rows") or []
        headers = ["cell_id", "tech", "band", "resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate", "dl_thpt_kbps", "active_users", "coverage_dbm", "quality_db", "interference_dbm"]
        out.append(_md_table(headers, [[row.get(h) for h in headers] for row in rows]))
        out.append("")
        out.append("口径说明：" + str(ks.get("note", "")))
        out.append("")
    if "anomalies" in sections:
        an = sections["anomalies"]
        out.append("## 3. 确认异常案例")
        out.append("")
        cases = an.get("cases") or []
        if cases:
            out.append(_md_table(
                ["case_id", "cell_id", "tech", "start_time", "end_time", "duration_hours", "anomaly_hours", "peak_abs_z", "peak_metric"],
                [[c.get(k) for k in ("case_id", "cell_id", "tech", "start_time", "end_time", "duration_hours", "anomaly_hours", "peak_abs_z", "peak_metric")] for c in cases],
            ))
        else:
            out.append("报告日未找到满足持续条件的确认异常案例。")
        out.append("")
        out.append(f"基线方法：{an.get('baseline_method', '')}")
        out.append("")
    if "cm_changes" in sections:
        cm = sections["cm_changes"]
        out.append("## 4. CM 配置 / 邻区变更")
        out.append("")
        changes = cm.get("changes") or []
        if changes:
            rows = []
            for c in changes:
                desc = "; ".join(f"{x.get('field')}: {x.get('from')} -> {x.get('to')} ({x.get('delta')} {x.get('unit', '')})" for x in (c.get("changes") or [])) or f"新增 {c.get('added')} 移除 {c.get('removed')}"
                rows.append([c.get("cell_id"), c.get("kind"), c.get("valid_from"), desc])
            out.append(_md_table(["cell_id", "kind", "valid_from", "change"], rows))
        else:
            out.append("报告日未发现 CM 配置或邻区变更记录。")
        out.append("")
    if "alerts" in sections:
        al = sections["alerts"]
        out.append("## 5. RDC 结构化告警")
        out.append("")
        out.append(f"- 匹配告警区间总数：{al.get('total_matched')}")
        out.append(f"- 未知告警码数量：{al.get('unknown_code_count')}")
        out.append(f"- 疑似指令性文本数量（未执行）：{al.get('injection_like_text_count')}")
        out.append(f"- 说明：{al.get('note', '')}")
        out.append("")
        eps = al.get("episodes") or []
        if eps:
            out.append(_md_table(
                ["alarm_id", "cell_id", "alarm_code", "alarm_name", "category", "severity", "start_time", "clear_time", "duration_minutes"],
                [[e.get(k) for k in ("alarm_id", "cell_id", "alarm_code", "alarm_name", "category", "severity", "start_time", "clear_time", "duration_minutes")] for e in eps[:50]],
            ))
            out.append("")
    if "data_quality" in sections:
        dq = sections["data_quality"]
        out.append("## 6. 数据质量问题")
        out.append("")
        out.append(f"- 总数：{dq.get('total')}")
        out.append(f"- 按类型：{dq.get('by_type')}")
        out.append(f"- 按处置：{dq.get('by_action')}")
        out.append(f"- 说明：{dq.get('note', '')}")
        out.append("")
    out.append("## 限制")
    out.append("")
    out.append("- 本报告由确定性渲染器从 prepare_report_data 数据包生成，未重新计算任何指标。")
    out.append("- 合成数据结果不代表现网泛化能力；规则仅提出候选原因，需人工评审与验证。")
    out.append("- RDC 自由文本不进入报告数据包。")
    return "\n".join(out).strip() + "\n"


def render_html(envelope: dict[str, Any]) -> str:
    r = _data(envelope)
    sections = r.get("sections") or {}
    ev = _esc(envelope.get("evidence_id", ""))
    parts: list[str] = [
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        f"<title>AgentOps 日报数据报告 {_esc(r.get('report_date'))}</title>",
        "<style>body{font-family:system-ui,'Noto Sans CJK SC',sans-serif;margin:24px;color:#1f2933;line-height:1.5}"
        "h1,h2{color:#102a43}table{border-collapse:collapse;width:100%;margin:8px 0 16px;font-size:13px}"
        "th,td{border:1px solid #cbd2d9;padding:4px 6px;text-align:left;vertical-align:top}th{background:#f0f4f8}"
        ".meta{background:#f7f9fb;border:1px solid #d9e2ec;padding:8px 12px;margin-bottom:16px}.warn{color:#9b1c1c}</style></head><body>",
        f"<h1>AgentOps 日报数据报告 {_esc(r.get('report_date'))}</h1>",
        f"<div class=\"meta\"><div>业务日口径：{_esc(r.get('business_day_basis', 'UTC'))}；展示时区：{_esc(r.get('display_timezone', 'UTC'))}</div>"
        f"<div>数据版本：{_esc(envelope.get('data_version', ''))}；证据编号：{ev}</div>"
        "<div class=\"warn\">数据为固定种子合成数据；规则结论为候选假设，不构成因果证明；报告只读，平台不自动修改配置。</div></div>",
    ]

    def table(headers: list[str], rows: list[list[Any]]) -> str:
        h = "".join(f"<th>{_esc(x)}</th>" for x in headers)
        body = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in rows)
        return f"<table><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table>"

    if "overview" in sections:
        ov = sections["overview"]
        parts.append("<h2>概览</h2><ul>")
        parts.append(f"<li>范围内小区数：{_esc(ov.get('cells_in_scope'))}</li>")
        parts.append(f"<li>制式：{_esc(', '.join(ov.get('techs_in_scope') or []))}</li>")
        cov = ov.get("coverage") or {}
        parts.append(f"<li>数据覆盖：{_esc(cov.get('data_start'))} ~ {_esc(cov.get('data_end'))}；覆盖率 {_esc(cov.get('coverage_ratio'))}</li></ul>")
    if "kpi_summary" in sections:
        ks = sections["kpi_summary"]
        headers = ["cell_id", "tech", "band", "resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate", "dl_thpt_kbps", "active_users", "coverage_dbm", "quality_db", "interference_dbm"]
        parts.append("<h2>小区 KPI 日汇总</h2>" + table(headers, [[row.get(h) for h in headers] for row in (ks.get("rows") or [])]))
        parts.append(f"<p>{_esc(ks.get('note', ''))}</p>")
    if "anomalies" in sections:
        an = sections["anomalies"]
        headers = ["case_id", "cell_id", "tech", "start_time", "end_time", "duration_hours", "anomaly_hours", "peak_abs_z", "peak_metric"]
        parts.append("<h2>确认异常案例</h2>" + (table(headers, [[c.get(k) for k in headers] for c in (an.get("cases") or [])]) if an.get("cases") else "<p>报告日未找到满足持续条件的确认异常案例。</p>"))
    if "cm_changes" in sections:
        cm = sections["cm_changes"]
        rows = []
        for c in cm.get("changes") or []:
            desc = "; ".join(f"{x.get('field')}: {x.get('from')} -> {x.get('to')} ({x.get('delta')} {x.get('unit', '')})" for x in (c.get("changes") or [])) or f"新增 {c.get('added')} 移除 {c.get('removed')}"
            rows.append([c.get("cell_id"), c.get("kind"), c.get("valid_from"), desc])
        parts.append("<h2>CM 配置 / 邻区变更</h2>" + (table(["cell_id", "kind", "valid_from", "change"], rows) if rows else "<p>报告日未发现 CM 配置或邻区变更记录。</p>"))
    if "alerts" in sections:
        al = sections["alerts"]
        parts.append(f"<h2>RDC 结构化告警</h2><ul><li>匹配告警区间总数：{_esc(al.get('total_matched'))}</li><li>未知告警码数量：{_esc(al.get('unknown_code_count'))}</li>"
                     f"<li>疑似指令性文本数量（未执行）：{_esc(al.get('injection_like_text_count'))}</li></ul><p>{_esc(al.get('note', ''))}</p>")
        eps = al.get("episodes") or []
        if eps:
            headers = ["alarm_id", "cell_id", "alarm_code", "alarm_name", "category", "severity", "start_time", "clear_time", "duration_minutes"]
            parts.append(table(headers, [[e.get(k) for k in headers] for e in eps[:50]]))
    if "data_quality" in sections:
        dq = sections["data_quality"]
        parts.append(f"<h2>数据质量问题</h2><ul><li>总数：{_esc(dq.get('total'))}</li><li>按类型：{_esc(dq.get('by_type'))}</li><li>按处置：{_esc(dq.get('by_action'))}</li></ul><p>{_esc(dq.get('note', ''))}</p>")
    parts.append("<h2>限制</h2><ul><li>本报告由确定性渲染器生成，未重新计算任何指标。</li><li>合成数据不代表现网泛化能力；规则仅为候选原因。</li><li>RDC 自由文本不进入报告数据包。</li></ul></body></html>")
    return "".join(parts)


def render_report(envelope: dict[str, Any], fmt: str = "markdown") -> str:
    if fmt in ("md", "markdown"):
        return render_markdown(envelope)
    if fmt == "html":
        return render_html(envelope)
    raise ValueError(f"不支持的报告格式: {fmt}")


def write_report(envelope: dict[str, Any], path: str | Path, fmt: str | None = None) -> Path:
    p = Path(path)
    if fmt is None:
        fmt = "html" if p.suffix.lower() in (".html", ".htm") else "markdown"
    content = render_report(envelope, fmt)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(p)
    return p
