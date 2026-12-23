"""生成 HTML 与多 Sheet Excel 运营日报（读取 data/processed 下的 Parquet）。"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from raninsight.config import RULE_VERSION, Settings
from raninsight.logging_utils import get_logger
from raninsight.storage import read_parquet

TECH_COLORS = {"LTE": "#2563eb", "NR": "#7c3aed", "GSM": "#059669"}


def _e(value: Any) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return ""
    return html.escape(str(value))


def _pct(x: float, nd: int = 2) -> str:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "N/A"
    return f"{x * 100:.{nd}f}%"


def _num(x: Any, nd: int = 1) -> str:
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "N/A"
    return f"{float(x):,.{nd}f}"


def _chg(v: float) -> str:
    if v is None or pd.isna(v):
        return "N/A"
    cls = "ok" if abs(v) < 0.5 else ("muted" if abs(v) < 3 else "warn")
    return f'<span class="{cls}">{v:+.1f}%</span>'


def _load_context(settings: Settings, report_date: str) -> dict[str, Any]:
    p = settings.processed_dir
    files = {
        "cells": "cells.parquet", "pm": "pm_hourly.parquet", "cm": "cm_config.parquet", "rdc": "rdc_alarms.parquet",
        "audit": "etl_audit.parquet", "dq": "dq_issues.parquet", "daily": "daily_cell_kpi.parquet",
        "tech_daily": "tech_daily_kpi.parquet", "hour_profile": "tech_hour_profile.parquet",
        "trend": "cell_daily_trend.parquet", "advice": "optimization_advice.parquet", "ranking": "cell_ranking.parquet",
    }
    ctx: dict[str, Any] = {}
    for k, name in files.items():
        path = p / name
        if not path.exists():
            raise FileNotFoundError(f"缺少分析结果 {path}，请先运行完整流水线")
        ctx[k] = read_parquet(path)
    manifest = settings.read_manifest()
    ctx["manifest"] = manifest
    ctx["report_date"] = report_date
    available_dates = set(ctx["daily"]["date"].astype(str).tolist())
    if report_date not in available_dates:
        raise ValueError(
            f"报告日期 {report_date} 不在数据日期范围内（{min(available_dates)} ~ {max(available_dates)}）"
        )

    # 近 14 天重点案例
    report_ts = pd.Timestamp(report_date)
    start_window = (report_ts - pd.Timedelta(days=13)).strftime("%Y-%m-%d")
    adv = ctx["advice"]
    if not adv.empty:
        d = pd.to_datetime(adv["date_end"] if "date_end" in adv.columns else adv["end_date"])
        recent = adv.loc[(d >= pd.Timestamp(start_window)) & (d <= report_ts)].copy()
        ctx["recent_cases"] = recent.sort_values(["risk_score", "end_date"], ascending=[False, False]).reset_index(drop=True)
        ctx["window_start"] = start_window
    else:
        ctx["recent_cases"] = adv.copy()
        ctx["window_start"] = start_window
    return ctx


def _cm_changes(cm: pd.DataFrame, advice: pd.DataFrame, report_date: str) -> pd.DataFrame:
    if cm.empty:
        return pd.DataFrame(columns=["snapshot_date", "cell_id", "tech", "change", "related_case", "evidence"])
    report_ts = pd.Timestamp(report_date)
    start = (report_ts - pd.Timedelta(days=13)).strftime("%Y-%m-%d")
    cm = cm.sort_values(["cell_id", "snapshot_date"]).reset_index(drop=True)
    changes: list[dict[str, Any]] = []
    for cell_id, grp in cm.groupby("cell_id", sort=True):
        grp = grp.reset_index(drop=True)
        for i in range(1, len(grp)):
            cur, prev = grp.iloc[i], grp.iloc[i - 1]
            if cur["snapshot_date"] < start or cur["snapshot_date"] > report_date:
                continue
            diffs: list[str] = []
            if abs(float(cur["tilt_deg"]) - float(prev["tilt_deg"])) > 1e-6:
                diffs.append(f"天线倾角 {prev['tilt_deg']:.1f}° → {cur['tilt_deg']:.1f}°")
            if abs(float(cur["tx_power_dbm"]) - float(prev["tx_power_dbm"])) > 1e-6:
                diffs.append(f"发射功率 {prev['tx_power_dbm']:.1f} → {cur['tx_power_dbm']:.1f} dBm")
            if str(cur["neighbors"]) != str(prev["neighbors"]):
                diffs.append("邻区表发生变化")
            if str(cur["band"]) != str(prev["band"]):
                diffs.append(f"频段 {prev['band']} → {cur['band']}")
            if not diffs:
                continue
            related, evidence = "", ""
            if not advice.empty:
                hit = advice.loc[(advice["cell_id"] == cell_id) & (advice["start_date"] <= cur["snapshot_date"]) & (advice["end_date"] >= cur["snapshot_date"])]
                if not hit.empty:
                    h = hit.iloc[0]
                    related = f"{h['case_id']}（{h['rule_id']}）"
                    evidence = f"{h['start_date']}~{h['end_date']}：{h['evidence']}"
            changes.append({
                "snapshot_date": cur["snapshot_date"], "cell_id": cell_id, "tech": cur["tech"],
                "change": "；".join(diffs), "related_case": related, "evidence": evidence,
            })
    return pd.DataFrame(changes, columns=["snapshot_date", "cell_id", "tech", "change", "related_case", "evidence"])


def _tech_kpi_table(tech_daily: pd.DataFrame, report_date: str) -> pd.DataFrame:
    """每个制式对比最近 7 天与前 7 天均值，给出 KPI 变化。"""
    td = tech_daily.copy()
    td["_dt"] = pd.to_datetime(td["date"])
    end = pd.Timestamp(report_date)
    cur = td.loc[(td["_dt"] > end - pd.Timedelta(days=7)) & (td["_dt"] <= end)]
    prev = td.loc[(td["_dt"] > end - pd.Timedelta(days=14)) & (td["_dt"] <= end - pd.Timedelta(days=7))]
    rows = []
    metrics = ["throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb"]
    for tech in ["LTE", "NR", "GSM"]:
        c = cur.loc[cur["tech"] == tech]
        p = prev.loc[prev["tech"] == tech]
        if c.empty:
            continue
        row: dict[str, Any] = {"tech": tech, "cells": int(c["cells"].max()), "days": int(c["date"].nunique())}
        for m in metrics:
            cv = float(c[m].mean())
            pv = float(p[m].mean()) if not p.empty else float("nan")
            row[f"{m}_7d"] = cv
            row[f"{m}_prev"] = pv
            row[f"{m}_chg_pct"] = (cv - pv) / abs(pv) * 100 if pd.notna(pv) and pv != 0 else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def _line_chart_svg(tech_daily: pd.DataFrame, metric: str, report_date: str, days: int = 14, normalize: bool = False, unit: str = "") -> str:
    td = tech_daily.copy()
    td["_dt"] = pd.to_datetime(td["date"])
    end = pd.Timestamp(report_date)
    start = end - pd.Timedelta(days=days - 1)
    td = td.loc[(td["_dt"] >= start) & (td["_dt"] <= end)]
    if td.empty:
        return ""
    dates = sorted(td["date"].unique().tolist())
    W, H, L, R, T, B = 780, 230, 58, 18, 16, 34
    plot_w, plot_h = W - L - R, H - T - B
    series: dict[str, list[float]] = {}
    for tech in ["LTE", "NR", "GSM"]:
        sub = td.loc[td["tech"] == tech].set_index("date").reindex(dates)
        vals = sub[metric].astype(float).tolist()
        if normalize:
            first = next((v for v in vals if pd.notna(v) and v != 0), None)
            vals = [v / first * 100 if (pd.notna(v) and first) else float("nan") for v in vals]
        series[tech] = vals
    all_vals = [v for vals in series.values() for v in vals if pd.notna(v)]
    if not all_vals:
        return ""
    ymin, ymax = min(all_vals), max(all_vals)
    pad = max((ymax - ymin) * 0.12, 1e-6)
    ymin, ymax = ymin - pad, ymax + pad
    x = lambda i: L + (plot_w * i / max(len(dates) - 1, 1))  # noqa: E731
    y = lambda v: T + plot_h - ((v - ymin) / (ymax - ymin)) * plot_h  # noqa: E731
    parts = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="{_e(metric)} 趋势">']
    for k in range(5):
        yv = ymin + (ymax - ymin) * k / 4
        yy = y(yv)
        parts.append(f'<line x1="{L}" y1="{yy:.1f}" x2="{W - R}" y2="{yy:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{yv:,.1f}</text>')
    step = max(1, len(dates) // 7)
    for i, d in enumerate(dates):
        if i % step == 0 or i == len(dates) - 1:
            parts.append(f'<text x="{x(i):.1f}" y="{H - 10}" text-anchor="middle" font-size="10" fill="#64748b">{d[5:]}</text>')
    for tech in ["LTE", "NR", "GSM"]:
        vals = series[tech]
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals) if pd.notna(v))
        parts.append(f'<polyline fill="none" stroke="{TECH_COLORS[tech]}" stroke-width="2.2" points="{pts}"/>')
        for i, v in enumerate(vals):
            if pd.notna(v):
                parts.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="2.6" fill="{TECH_COLORS[tech]}"/>')
    parts.append("</svg>")
    legend = " ".join(
        f'<span class="legend-item"><i style="background:{TECH_COLORS[t]}"></i>{t}</span>' for t in ["LTE", "NR", "GSM"]
    )
    suffix = "（窗口首日=100）" if normalize else (f"（{unit}）" if unit else "")
    return f'<div class="chart-wrap"><div class="chart-title">{_e(metric)} 趋势{suffix}</div><div class="legend">{legend}</div>' + "".join(parts) + "</div>"


def _summary_lines(ctx: dict[str, Any]) -> list[str]:
    pm, ranking, recent = ctx["pm"], ctx["ranking"], ctx["recent_cases"]
    report_date = ctx["report_date"]
    cells = ctx["cells"]
    tech_counts = cells["tech"].value_counts().to_dict()
    imputed_rows = int(pm["is_imputed"].sum())
    total_rows = len(pm)
    n_recent = len(recent)
    top_case_txt = "无近期异常案例"
    if not recent.empty:
        t = recent.iloc[0]
        top_case_txt = f"风险最高案例为 {t['cell_id']} 的“{t['rule_name']}”（{t['start_date']}~{t['end_date']}，{t['rule_id']}）"
    high_risk = int((ranking["risk_score"] >= 85).sum()) if not ranking.empty else 0
    lines = [
        f"截至 {report_date}，平台覆盖 {len(cells)} 个小区（LTE {tech_counts.get('LTE', 0)} / NR {tech_counts.get('NR', 0)} / GSM {tech_counts.get('GSM', 0)}），PM 小时记录 {total_rows:,} 条，单指标插补 {imputed_rows} 行（{imputed_rows / max(total_rows, 1) * 100:.2f}%）。",
        f"近 14 天共识别 {n_recent} 个规则异常案例，其中高风险小区 {high_risk} 个；{top_case_txt}。",
        "异常判断基于前 14 日稳健基线的相对偏离与 z-score/IQR；建议均为待验证的诊断假设，实施前需现场核查并保留回滚配置。",
    ]
    return lines[:3]


def build_html(ctx: dict[str, Any]) -> str:
    report_date = ctx["report_date"]
    cells, pm, rdc, cm = ctx["cells"], ctx["pm"], ctx["rdc"], ctx["cm"]
    audit, dq, ranking, tech_daily = ctx["audit"], ctx["dq"], ctx["ranking"], ctx["tech_daily"]
    recent, advice = ctx["recent_cases"], ctx["advice"]
    manifest = ctx["manifest"]
    tech_counts = cells["tech"].value_counts().to_dict()
    last_ts = pd.to_datetime(pm["ts_utc"]).max()
    cutoff_local = last_ts + pd.Timedelta(hours=8)
    imputed_rows = int(pm["is_imputed"].sum())
    total_rows = len(pm)
    completeness = (1 - imputed_rows / max(total_rows, 1)) * 100
    quarantine_rows = int(audit["quarantined"].sum()) if not audit.empty else 0
    high_risk = int((ranking["risk_score"] >= 85).sum())
    tech_tbl = _tech_kpi_table(tech_daily, report_date)
    cm_changes = _cm_changes(cm, advice, report_date)

    css = """
:root{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--bg:#f1f5f9;--card:#fff;--brand:#0f766e;--brand2:#115e59;--warn:#b45309;--danger:#b91c1c;--ok:#15803d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:"Noto Sans SC","PingFang SC","Microsoft YaHei",system-ui,-apple-system,sans-serif;line-height:1.65;font-size:14px}
.wrap{max-width:1120px;margin:0 auto;padding:24px 18px 48px}
.hero{background:linear-gradient(120deg,#0f172a,#134e4a);color:#fff;border-radius:16px;padding:26px 30px;margin-bottom:18px}
.hero h1{margin:0 0 6px;font-size:24px;letter-spacing:.3px}.hero .meta{color:#cbd5e1;font-size:12.5px;display:flex;gap:18px;flex-wrap:wrap}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:600;background:#e2e8f0;color:#334155}
.badge.high{background:#fee2e2;color:#991b1b}.badge.mid{background:#ffedd5;color:#9a3412}.badge.low{background:#dcfce7;color:#166534}.badge.blue{background:#dbeafe;color:#1e40af}
.cards{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin:0 0 18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
.card .k{font-size:12px;color:var(--muted)}.card .v{font-size:23px;font-weight:700;margin-top:2px}.card .s{font-size:11.5px;color:var(--muted);margin-top:2px}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin-bottom:16px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
h2{font-size:17px;margin:0 0 12px;padding-left:10px;border-left:4px solid var(--brand)}
h3{font-size:14px;margin:16px 0 8px;color:#334155}
.summary-list{margin:0;padding-left:20px}.summary-list li{margin:6px 0}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
table{width:100%;border-collapse:collapse;margin:8px 0 4px;font-size:12.5px}
th{background:#f8fafc;color:#475569;text-align:left;font-weight:600;padding:8px 9px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:7px 9px;border-bottom:1px solid #f1f5f9;vertical-align:top}
tr:last-child td{border-bottom:none}.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.case{border:1px solid var(--line);border-left:4px solid var(--danger);border-radius:10px;padding:14px 16px;margin:12px 0;background:#fff}
.case.mid{border-left-color:var(--warn)}.case.low{border-left-color:var(--ok)}
.case-head{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
.case-title{font-weight:700;font-size:14.5px}.case-id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;color:var(--muted)}
.kv{display:grid;grid-template-columns:96px 1fr;gap:4px 10px;font-size:12.8px}.kv .k{color:var(--muted);font-weight:600}
ul.tight{margin:4px 0;padding-left:18px}ul.tight li{margin:2px 0}
.chart-wrap{border:1px solid var(--line);border-radius:12px;padding:12px 14px 6px;background:#fff;margin:10px 0}
.chart-title{font-size:13px;font-weight:700;color:#334155}.legend{display:flex;gap:14px;font-size:11.5px;color:#475569;margin:2px 0 4px}.legend-item i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:middle}
svg.chart{width:100%;height:auto;display:block}
.muted{color:var(--muted)}.small{font-size:12px}.note{background:#f8fafc;border:1px dashed #cbd5e1;border-radius:10px;padding:10px 13px;font-size:12.5px;color:#475569}
.ok{color:var(--ok);font-weight:600}.warn{color:var(--warn);font-weight:600}.danger{color:var(--danger);font-weight:600}
.footer{color:#64748b;font-size:11.5px;text-align:center;margin-top:20px}
@media(max-width:860px){.cards{grid-template-columns:repeat(2,1fr)}.grid2{grid-template-columns:1fr}}
@media print{body{background:#fff}.wrap{max-width:none;padding:0}section,.card{box-shadow:none;break-inside:avoid}.hero{border-radius:0}}
"""

    # KPI cards
    cards = [
        ("覆盖小区", f"{len(cells)}", f"LTE {tech_counts.get('LTE', 0)} · NR {tech_counts.get('NR', 0)} · GSM {tech_counts.get('GSM', 0)}"),
        ("数据完整率", f"{completeness:.2f}%", f"插补 {imputed_rows} 行 / 总 {total_rows:,} 行"),
        ("近 14 天异常案例", f"{len(recent)}", f"全量案例 {len(advice)} 个"),
        ("高风险小区", f"{high_risk}", "风险分 ≥ 85"),
        ("RDC 告警（30 天）", f"{len(rdc)}", f"报告日告警 {int((rdc['date'] == report_date).sum()) if not rdc.empty else 0} 条"),
    ]
    cards_html = "".join(f'<div class="card"><div class="k">{_e(k)}</div><div class="v">{_e(v)}</div><div class="s">{_e(s)}</div></div>' for k, v, s in cards)

    # 1. 摘要
    summary_html = "<ol class='summary-list'>" + "".join(f"<li>{_e(x)}</li>" for x in _summary_lines(ctx)) + "</ol>"

    # 2. 数据质量
    dq_counts = dq.groupby(["dataset", "issue_type"]).size().reset_index(name="count") if not dq.empty else pd.DataFrame(columns=["dataset", "issue_type", "count"])
    dq_counts = dq_counts.sort_values(["dataset", "count"], ascending=[True, False])
    dq_rows_html = "".join(
        f"<tr><td>{_e(r.dataset)}</td><td>{_e(r.issue_type)}</td><td class='num'>{int(r.count):,}</td></tr>" for r in dq_counts.itertuples()
    )
    audit_html = "".join(
        f"<tr><td>{_e(r.dataset)}</td><td><code>{_e(r.step)}</code></td><td class='num'>{int(r.rows_before):,}</td><td class='num'>{int(r.rows_after):,}</td>"
        f"<td class='num'>{int(r.repaired):,}</td><td class='num'>{int(r.quarantined):,}</td><td class='num'>{int(r.added):,}</td>"
        f"<td class='num'>{int(r.issues_detected):,}</td><td class='num'>{float(r.issue_ratio) * 100:.2f}%</td></tr>"
        for r in audit.itertuples()
    )
    data_quality_html = f"""
<div class="note">数据截止：最新 PM 小时记录 <b>{last_ts.strftime('%Y-%m-%d %H:%M')} UTC</b>（Asia/Shanghai {cutoff_local.strftime('%Y-%m-%d %H:%M')}）。统计口径：UTC 自然日；展示时段按 UTC+8 换算。未解决问题：隔离记录 {quarantine_rows} 行待人工复核；缺失/异常值由插补与规则标记处理，不静默删除。</div>
<h3>ETL 步骤审计（处理前后行数与问题占比）</h3>
<div style="overflow-x:auto"><table><thead><tr><th>数据集</th><th>步骤</th><th>处理前行数</th><th>处理后行数</th><th>修复</th><th>隔离</th><th>补齐</th><th>问题数</th><th>问题占比</th></tr></thead><tbody>{audit_html}</tbody></table></div>
<div class="grid2"><div><h3>数据质量问题分布（dq_issues）</h3><div style="overflow-x:auto"><table><thead><tr><th>数据集</th><th>问题类型</th><th>数量</th></tr></thead><tbody>{dq_rows_html}</tbody></table></div></div>
<div><h3>ETL 结论</h3><ul class="tight"><li>PM 原始 经过 schema 校验、去重、时间戳 ±8h 对齐、Mbps→kbps 统一、非法比率隔离、时间轴补齐与插补，最终得到 {total_rows:,} 行完整小时网格。</li><li>共隔离 schema 错误与非法比率记录 {quarantine_rows} 行，全部保存在 <code>data/quarantine/</code> 与 <code>dq_issues</code> 表，可追溯至源文件。</li><li>单指标缺失采用按小区线性插补（最多 2 小时）+ 中位数兜底，并写入 <code>is_imputed</code>/<code>imputed_metrics</code> 标记；因缺失补齐导致的可疑小时记录 {int(pm['suspicious_flag'].sum())} 条，仅作标记不直接丢弃。</li></ul></div></div>
"""

    # 3. 异常案例
    case_blocks: list[str] = []
    for r in recent.itertuples():
        lvl = "high" if r.risk_score >= 85 else ("mid" if r.risk_score >= 75 else "low")
        case_cls = "high" if lvl == "high" else ("mid" if lvl == "mid" else "low")
        actions = json.loads(r.actions_json) if isinstance(r.actions_json, str) else []
        actions_html = "<ul class='tight'>" + "".join(f"<li>{_e(a)}</li>" for a in actions) + "</ul>" if actions else _e(r.advice)
        case_blocks.append(f"""
<div class="case {case_cls}">
  <div class="case-head"><div class="case-title">{_e(r.cell_id)} · {_e(r.rule_name)} <span class="badge {'high' if lvl == 'high' else ('mid' if lvl == 'mid' else 'low')}">{_e(r.severity)}</span></div>
  <div><span class="badge blue">{_e(r.rule_id)}</span> <span class="case-id">{_e(r.case_id)}</span></div></div>
  <div class="kv">
    <div class="k">事实</div><div>{_e(r.start_date)} ~ {_e(r.end_date)}（{int(r.days)} 天），{_e(r.tech)} 制式；规则 {_e(r.rule_id)} 命中，置信度 {_e(r.confidence_label)}（{float(r.confidence):.2f}）。</div>
    <div class="k">证据</div><div>{_e(r.evidence)}</div>
    <div class="k">可能原因</div><div>{_e(r.possible_cause)}</div>
    <div class="k">建议</div><div>{_e(r.advice)}{actions_html}</div>
    <div class="k">验证</div><div>{_e(r.validation)}</div>
    <div class="k">回滚</div><div>{_e(r.rollback)}</div>
  </div>
</div>""")
    if not case_blocks:
        case_blocks.append('<div class="note">近 14 天未识别到规则异常案例。</div>')
    cases_html = "".join(case_blocks)

    # 4. 制式趋势
    tech_rows_html = ""
    for r in tech_tbl.itertuples():
        tech_rows_html += (
            f"<tr><td><b>{_e(r.tech)}</b></td><td class='num'>{int(r.cells)}</td><td class='num'>{_num(r.throughput_kbps_7d, 0)}</td><td class='num'>{_chg(r.throughput_kbps_chg_pct)}</td>"
            f"<td class='num'>{_pct(r.prb_utilization_7d, 1)}</td><td class='num'>{_chg(r.prb_utilization_chg_pct)}</td>"
            f"<td class='num'>{_num(r.sinr_db_7d, 1)}</td><td class='num'>{r.sinr_db_7d - r.sinr_db_prev:+.1f} dB</td>"
            f"<td class='num'>{_num(r.rsrp_dbm_7d, 1)}</td><td class='num'>{r.rsrp_dbm_7d - r.rsrp_dbm_prev:+.1f} dB</td>"
            f"<td class='num'>{_pct(r.drop_rate_7d, 2)}</td><td class='num'>{r.drop_rate_7d * 100 - r.drop_rate_prev * 100:+.2f}pp</td>"
            f"<td class='num'>{_pct(r.ho_success_rate_7d, 1)}</td><td class='num'>{r.ho_success_rate_7d * 100 - r.ho_success_rate_prev * 100:+.2f}pp</td></tr>"
        )
    charts_html = _line_chart_svg(tech_daily, "throughput_kbps", report_date, days=14, normalize=True) + _line_chart_svg(tech_daily, "sinr_db", report_date, days=14, unit="dB") + _line_chart_svg(tech_daily, "rsrp_dbm", report_date, days=14, unit="dBm")
    trend_html = f"""
<p class="small muted">最近 7 天均值 vs 前 7 天均值；吞吐量为话务量加权均值，RSRP/SINR 越高越好，PRB 利用率/掉话率越低越好。趋势图展示近 14 天全量小区均值。</p>
<div style="overflow-x:auto"><table><thead><tr><th>制式</th><th>小区</th><th>吞吐量 kbps</th><th>变化</th><th>PRB</th><th>变化</th><th>SINR dB</th><th>变化</th><th>RSRP dBm</th><th>变化</th><th>掉话率</th><th>变化</th><th>切换成功率</th><th>变化</th></tr></thead><tbody>{tech_rows_html}</tbody></table></div>
{charts_html}
"""

    # 5. CM 关键变更
    cm_rows = ""
    for r in cm_changes.itertuples():
        cm_rows += f"<tr><td>{_e(r.snapshot_date)}</td><td><b>{_e(r.cell_id)}</b>（{_e(r.tech)}）</td><td>{_e(r.change)}</td><td>{_e(r.related_case) if r.related_case else '—'}</td><td class='small'>{_e(r.evidence) if r.evidence else '仅记录配置变更，暂无规则异常关联'}</td></tr>"
    if not cm_rows:
        cm_rows = "<tr><td colspan='5' class='muted'>近 14 天无 CM 关键配置变更。</td></tr>"
    cm_html = f"<p class='small muted'>对比相邻日 CM 快照（发射功率、天线倾角、邻区表、频段），仅展示近 14 天变化；异常关联仅引用规则案例中可支持的内容。</p><div style='overflow-x:auto'><table><thead><tr><th>日期</th><th>小区</th><th>变更内容</th><th>关联案例</th><th>证据</th></tr></thead><tbody>{cm_rows}</tbody></table></div>"

    # 6. 排行 + 告警 + 待办
    rank_rows = ""
    for r in ranking.head(10).itertuples():
        lvl = "high" if r.risk_score >= 85 else ("mid" if r.risk_score >= 75 else ("low" if r.risk_score > 0 else ""))
        rank_rows += (
            f"<tr><td class='num'>{int(r.rank)}</td><td><b>{_e(r.cell_id)}</b></td><td>{_e(r.tech)}</td><td class='num'>{float(r.risk_score):.1f}</td>"
            f"<td><span class='badge {lvl}'>{_e(r.severity_level)}</span></td><td>{_e(r.top_issue) or '—'}</td><td class='num'>{float(r.latest_throughput_kbps):,.0f}</td>"
            f"<td class='num'>{_pct(r.latest_prb_utilization, 1)}</td><td class='num'>{float(r.latest_sinr_db):.1f}</td><td class='num'>{float(r.latest_rsrp_dbm):.1f}</td><td class='num'>{_pct(r.latest_drop_rate, 2)}</td></tr>"
        )
    alarm_day = rdc.loc[rdc["date"] == report_date].copy() if not rdc.empty else pd.DataFrame()
    alarm_html_rows = "".join(
        f"<tr><td>{_e(r.ts_utc)}</td><td><b>{_e(r.cell_id)}</b>（{_e(r.tech)}）</td><td>{_e(r.alarm_type)}</td><td>{_e(r.severity)}</td><td>{_e(r.alarm_text)}</td></tr>"
        for r in alarm_day.head(20).itertuples()
    ) or "<tr><td colspan='5' class='muted'>报告日无 RDC 告警。</td></tr>"
    todos: list[str] = []
    for r in recent.head(6).itertuples():
        actions = json.loads(r.actions_json) if isinstance(r.actions_json, str) else []
        first = actions[0] if actions else r.advice
        todos.append(f"【{r.cell_id} · {r.rule_name}】{first}（验证：{r.validation}）")
    todos.append("数据治理：抽检 data/quarantine 中隔离记录与源文件一致性，确认 schema 错误/非法比率成因。")
    todos.append("配置管理：核对 NR_006 等变更小区在变更窗口的工单审批与回滚记录。")
    todo_html = "<ul class='tight'>" + "".join(f"<li>{_e(t)}</li>" for t in todos) + "</ul>"
    supplement = [
        "RDC 告警仅包含类型/严重级别/文本，未接入工单闭环状态与根因字段，无法验证故障恢复时长。",
        "缺少站点地理信息、方位角、邻区测量报告（MR）与外部干扰源数据，干扰与弱覆盖结论需结合路测/扫频验证。",
        "本报告基于固定随机种子合成数据，不代表任何真实运营商网络；投产前需按真实数据契约重新校验字段与阈值。",
        "缺少数传比、容量利用率与用户体验类 KPI（如视频卡顿率、时延），扩容收益评估需补充业务质量数据。",
    ]
    supp_html = "<ul class='tight'>" + "".join(f"<li>{_e(t)}</li>" for t in supplement) + "</ul>"
    rank_html = f"""
<h3>异常小区风险排行（Top 10）</h3>
<div style="overflow-x:auto"><table><thead><tr><th>排名</th><th>小区</th><th>制式</th><th>风险分</th><th>等级</th><th>主要问题</th><th>最新吞吐 kbps</th><th>PRB</th><th>SINR</th><th>RSRP</th><th>掉话率</th></tr></thead><tbody>{rank_rows}</tbody></table></div>
<div class="grid2"><div><h3>报告日 RDC 告警</h3><div style="overflow-x:auto"><table><thead><tr><th>时间 UTC</th><th>小区</th><th>类型</th><th>级别</th><th>文本</th></tr></thead><tbody>{alarm_html_rows}</tbody></table></div></div>
<div><h3>人工待办清单</h3>{todo_html}</div></div>
<h3>仍需补充的数据</h3>{supp_html}
"""

    # 7. 方法
    method_html = f"""
<ul class="tight">
<li><b>数据范围</b>：合成数据（seed {manifest.get('seed')}），{manifest.get('start_date')} 至 {manifest.get('end_date')}，共 {manifest.get('days')} 天 × 24 小时 × {manifest.get('cells')} 个小区；时区：存储 UTC，展示 Asia/Shanghai（local_hour = (UTC+8) mod 24）。</li>
<li><b>聚合规则</b>：吞吐量按话务量加权平均；话务量日聚合为小时求和；PRB 利用率、RSRP、SINR、掉话率、切换成功率、用户数取小时均值（另保留用户数峰值）。</li>
<li><b>趋势与基线</b>：7 日滚动均值；基线为前 14 日稳健基线（中位数），使用 <code>shift(1)</code> 严格排除当日及未来数据。</li>
<li><b>异常检测</b>：方向感知的 z-score（|z| ≥ {3.0}）与 IQR 围栏（Q1/Q3 来自前 14 日窗口，倍数 1.5）；掉话率/PRB 高值为劣化，吞吐量/RSRP/SINR/切换成功率低值为劣化。</li>
<li><b>规则与建议</b>：规则版本 {RULE_VERSION}，优先级 退服 &gt; 配置回归 &gt; 邻区 &gt; 干扰 &gt; 容量 &gt; 弱覆盖；每个案例均给出证据数值、可能原因（诊断假设）、建议、验证步骤与回滚注意事项。</li>
<li><b>单位</b>：吞吐量 kbps（Mbps × 1000）；PRB 利用率/掉话率/切换成功率以百分比展示，存储为 0~1 比率；RSRP dBm；SINR dB；用户数 户；话务量 MB。</li>
<li><b>数据质量</b>：PM 共注入重复、缺失、非法比率、时间戳错位、单位不一致与 schema 错误；ETL 每步输出处理前后行数、修复/隔离/补齐数量与问题占比。详细字段见 <code>docs/DATA_DICTIONARY.md</code>。</li>
</ul>
<div class="note"><b>免责声明</b>：本报告中的异常判定与优化建议基于统计规则与合成数据，属于诊断假设而非已证实因果；任何参数调整前应完成现网核查、影响评估与配置备份，不承诺优化收益。</div>
"""

    body = f"""
<div class="wrap">
  <div class="hero">
    <h1>无线网络性能运营日报</h1>
    <div class="meta"><span>报告日期：{_e(report_date)}</span><span>时区：Asia/Shanghai（UTC+8）展示 / UTC 存储</span><span>规则版本：{RULE_VERSION}</span><span>数据源：PM / CM / RDC</span></div>
  </div>
  <div class="cards">{cards_html}</div>
  <section id="summary"><h2>1. 运营摘要</h2>{summary_html}</section>
  <section id="quality"><h2>2. 数据覆盖率与质量状态</h2>{data_quality_html}</section>
  <section id="cases"><h2>3. 近 14 天重点异常案例（{_e(ctx['window_start'])} ~ {_e(report_date)}）</h2>{cases_html}</section>
  <section id="trend"><h2>4. 制式 KPI 趋势与变化</h2>{trend_html}</section>
  <section id="cm"><h2>5. CM 关键变更及异常关联</h2>{cm_html}</section>
  <section id="todos"><h2>6. 小区排行、人工待办与补充数据</h2>{rank_html}</section>
  <section id="method"><h2>7. 方法、单位、规则版本与免责声明</h2>{method_html}</section>
  <div class="footer">RanInsight · 自动生成于流水线 · 数据为合成演示数据 · 报告文件：reports/daily_report_{_e(report_date)}.html</div>
</div>
"""
    return f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>无线网络性能运营日报 {_e(report_date)}</title><style>{css}</style></head><body>{body}</body></html>"


def write_html_report(ctx: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_html(ctx), encoding="utf-8")
    return path


def write_excel_report(ctx: dict[str, Any], path: Path) -> Path:
    report_date = ctx["report_date"]
    path.parent.mkdir(parents=True, exist_ok=True)
    recent = ctx["recent_cases"]
    ranking = ctx["ranking"]
    tech_tbl = _tech_kpi_table(ctx["tech_daily"], report_date)
    cm_changes = _cm_changes(ctx["cm"], ctx["advice"], report_date)
    summary_rows = [
        ("报告日期", report_date), ("种子", ctx["manifest"].get("seed")), ("数据范围", f"{ctx['manifest'].get('start_date')} ~ {ctx['manifest'].get('end_date')}"),
        ("小区数", len(ctx["cells"])), ("PM 小时记录", len(ctx["pm"])), ("插补小时记录", int(ctx["pm"]["is_imputed"].sum())),
        ("数据完整率", f"{(1 - int(ctx['pm']['is_imputed'].sum()) / max(len(ctx['pm']), 1)) * 100:.2f}%"),
        ("规则版本", RULE_VERSION), ("全量异常案例", len(ctx["advice"])), ("近 14 天异常案例", len(recent)),
    ]
    overview = pd.DataFrame([
        {"指标": k, "值": v} for k, v in summary_rows
    ] + [{"指标": f"摘要{i + 1}", "值": line} for i, line in enumerate(_summary_lines(ctx))])

    audit = ctx["audit"].copy()
    if not audit.empty:
        audit["issue_ratio_pct"] = (audit["issue_ratio"] * 100).round(2)
    cases_out = recent.copy()
    case_cols = ["case_id", "cell_id", "tech", "rule_id", "rule_name", "severity", "risk_score", "start_date", "end_date", "days", "confidence_label", "confidence", "evidence", "possible_cause", "advice", "validation", "rollback"]
    cases_out = cases_out[[c for c in case_cols if c in cases_out.columns]]
    tech_out = tech_tbl.copy()
    rank_cols = ["rank", "cell_id", "tech", "risk_score", "severity_level", "top_issue", "latest_case_date", "anomaly_days_7d", "latest_throughput_kbps", "throughput_dev_pct", "latest_prb_utilization", "latest_sinr_db", "latest_rsrp_dbm", "latest_drop_rate", "latest_ho_success_rate", "latest_users"]
    rank_out = ranking[[c for c in rank_cols if c in ranking.columns]].head(20)
    dq_summary = ctx["dq"].groupby(["dataset", "issue_type"]).size().reset_index(name="count") if not ctx["dq"].empty else pd.DataFrame(columns=["dataset", "issue_type", "count"])
    trend_sub = ctx["trend"][["date", "cell_id", "tech", "throughput_kbps", "base_throughput_kbps", "rel_dev_throughput_kbps", "z_throughput_kbps", "prb_utilization", "base_prb_utilization", "sinr_db", "base_sinr_db", "rsrp_dbm", "base_rsrp_dbm", "drop_rate", "base_drop_rate", "ho_success_rate", "base_ho_success_rate", "is_anomaly", "anomaly_metrics"]].copy()
    alarms_out = ctx["rdc"].sort_values("ts_utc", ascending=False).head(200)

    sheets: list[tuple[str, pd.DataFrame]] = [
        ("概览", overview), ("ETL审计", audit), ("数据质量问题", dq_summary), ("重点异常案例", cases_out),
        ("小区风险排行", rank_out), ("制式KPI趋势", tech_out), ("CM配置变更", cm_changes),
        ("小区日趋势", trend_sub), ("告警记录", alarms_out),
    ]
    with pd.ExcelWriter(path, engine="xlsxwriter") as writer:
        workbook = writer.book
        header_fmt = workbook.add_format({"bold": True, "bg_color": "#0f766e", "font_color": "#ffffff", "border": 1, "border_color": "#cbd5e1", "text_wrap": True, "valign": "vcenter"})
        wrap_fmt = workbook.add_format({"text_wrap": True, "valign": "top"})
        for name, df in sheets:
            # 第一行直接作为表头，方便 Excel 阅读与 pd.read_excel 直接读取
            df.to_excel(writer, sheet_name=name, startrow=0, index=False)
            ws = writer.sheets[name]
            ws.freeze_panes(1, 0)
            for ci, col in enumerate(df.columns):
                width = min(50, max(10, int(max([len(str(col))] + [len(str(x)) for x in df[col].head(80).tolist()]) * 1.35) + 2))
                if col in {"evidence", "possible_cause", "advice", "validation", "rollback", "change", "值", "detail"}:
                    width = 60
                ws.set_column(ci, ci, width, wrap_fmt if col in {"evidence", "possible_cause", "advice", "validation", "rollback", "change"} else None)
                ws.write(0, ci, str(col), header_fmt)
            if not df.empty:
                ws.autofilter(0, 0, len(df), len(df.columns) - 1)
    return path


def generate_reports(settings: Settings, report_date: str | None = None) -> tuple[Path, Path]:
    if not report_date:
        report_date = settings.read_manifest().get("report_date", "2026-12-17")
    log = get_logger()
    ctx = _load_context(settings, report_date)
    html_path = settings.reports_dir / f"daily_report_{report_date}.html"
    xlsx_path = settings.reports_dir / f"daily_report_{report_date}.xlsx"
    write_html_report(ctx, html_path)
    write_excel_report(ctx, xlsx_path)
    log.info("日报已生成：%s, %s", html_path, xlsx_path)
    return html_path, xlsx_path
