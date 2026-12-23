"""多制式无线网络性能治理平台 · Streamlit Dashboard

六个页面：总览、异常排行、单小区下钻、数据质量、建议中心、Agent 助手。
只读访问 Parquet/DuckDB 与 SQLite 元数据；唯一写入是 Agent 审计日志（不涉及网络配置）。
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ranops.agent.runtime import ControlledAgent
from ranops.agent.tools import tool_catalog
from ranops.config import DISPLAY_TZ_NAME, Settings
from ranops.storage.dictionary import DataDictionary
from ranops.storage.duckdb_store import DuckDBReader
from ranops.storage.metadata import MetadataReader

st.set_page_config(page_title="RAN 性能治理平台", page_icon="📡", layout="wide", initial_sidebar_state="expanded")

CATEGORY_LABELS = {
    "congestion": "容量拥塞",
    "interference": "干扰",
    "weak_coverage": "弱覆盖",
    "outage": "小区退服",
    "neighbor_issue": "邻区问题",
    "config_regression": "配置回归",
    "data_quality": "数据质量",
    "unclassified": "未分类",
}
# 固定实体配色（不随筛选/排名变化）；按参考调色板槽位 1..7 顺序，适配相邻 CVD 检查
CATEGORY_COLORS = {
    "congestion": "#257de0",
    "interference": "#f47230",
    "weak_coverage": "#00b894",
    "config_regression": "#f2a600",
    "neighbor_issue": "#ee7fac",
    "data_quality": "#008a17",
    "outage": "#6a4ce2",
    "unclassified": "#8a8a8a",
}
TECH_COLORS = {"GSM": "#257de0", "UMTS": "#f47230", "LTE": "#00b894", "NR": "#f2a600"}
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
DQ_LABELS = {
    "duplicate": "重复记录",
    "missing": "缺失小时记录",
    "illegal_ratio": "非法比率",
    "illegal_value": "非法指标值",
    "unit_mixed": "吞吐量单位混用",
    "timestamp_misaligned": "时间戳错位",
    "timestamp_invalid": "非法时间戳",
    "schema_error": "Schema 错误",
    "stale_cm": "过期 CM 快照",
    "unknown_alarm_code": "未知告警码",
}
ACTION_GROUP = {
    "repaired": "已修复",
    "deduplicated": "已修复",
    "quarantined": "已隔离",
    "quarantined_from_history": "已隔离",
    "quarantined_from_aggregation": "已隔离",
    "quarantined_conflict": "已隔离",
    "imputed_flagged": "标记/保留",
    "left_null": "标记/保留",
}
ACTION_COLORS = {"已修复": "#257de0", "已隔离": "#f47230", "标记/保留": "#00b894"}
FONT_FAMILY = 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif'


def esc(v: Any) -> str:
    if v is None:
        return ""
    try:
        if isinstance(v, float) and pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return html.escape(str(v), quote=True)


def settings_from_env() -> Settings:
    root_env = os.environ.get("RANOPS_ROOT")
    return Settings(root=Path(root_env)) if root_env else Settings()


SETTINGS = settings_from_env()


def inject_css() -> None:
    st.markdown(
        """
<style>
.stApp { background:#f9f9f9; }
section[data-testid="stSidebar"] { background:#ffffff; border-right:1px solid #e7e7e7; }
.block-container { padding-top:3.8rem; padding-bottom:3rem; max-width:1450px; }
h1,h2,h3 { color:#191919; }
.kpi-row { display:grid; grid-template-columns:repeat(auto-fit,minmax(132px,1fr)); gap:12px; margin:4px 0 16px; }
.kpi-card { background:#ffffff; border:1px solid #e7e7e7; border-radius:12px; padding:13px 14px 11px; min-height:100px; }
.kpi-label { color:#666666; font-size:12.5px; }
.kpi-value { font-size:27px; font-weight:650; color:#191919; line-height:1.3; margin-top:2px; white-space:nowrap; }
.kpi-sub { color:#666666; font-size:12px; margin-top:2px; }
.page-title { font-size:26px; font-weight:700; margin:0 0 2px; color:#191919; letter-spacing:-0.2px; }
.page-sub { color:#666666; font-size:13px; margin-bottom:10px; }
.badge { display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; background:#eef4fb; color:#1757ac; border:1px solid #d6e4f5; margin-right:6px; margin-bottom:4px; }
.badge.gray { background:#f4f4f4; color:#666666; border-color:#e7e7e7; }
.callout { background:#fff8e8; border:1px solid #f3dfb5; color:#6b4a00; border-radius:10px; padding:10px 14px; font-size:13px; margin:8px 0 14px; }
.callout.blue { background:#f2f7fd; border-color:#d6e4f5; color:#1757ac; }
.callout.red { background:#fdf1f1; border-color:#f3d0d0; color:#8f2627; }
.card-title { font-size:15px; font-weight:650; color:#191919; margin-bottom:1px; }
.card-sub { font-size:12px; color:#666666; margin-bottom:4px; }
.rec-card { border:1px solid #e7e7e7; border-left:4px solid #257de0; border-radius:10px; padding:14px 16px; background:#ffffff; margin-bottom:4px; }
.rec-card.dq { border-left-color:#008a17; }
.rec-head { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.rec-cell { font-weight:700; font-size:16px; color:#191919; }
.tag { display:inline-block; background:#eef4fb; color:#1757ac; border-radius:999px; padding:2px 9px; font-size:12px; }
.tag.high { background:#fdecec; color:#a32a2b; }
.tag.mid { background:#fff4e5; color:#8a5a00; }
.tag.low { background:#eef7ef; color:#0b6b19; }
.tag.dq { background:#eef7ef; color:#0b6b19; }
.rec-meta { color:#666666; font-size:12px; margin:6px 0 2px; font-variant-numeric:tabular-nums; }
.conf-track { height:6px; width:220px; max-width:100%; background:#cce3fd; border-radius:999px; overflow:hidden; margin:4px 0 10px; }
.conf-fill { height:6px; background:#257de0; border-radius:999px; }
.rec-card p { margin:5px 0; font-size:13.5px; color:#191919; }
.rec-card ol { margin:4px 0 8px 20px; padding:0; font-size:13.5px; color:#191919; }
.small-muted { color:#666666; font-size:12px; }
.sidebar-brand { font-size:19px; font-weight:700; color:#191919; margin-bottom:1px; }
.sidebar-sub { font-size:12px; color:#666666; margin-bottom:10px; }
.sidebar-box { background:#f9f9f9; border:1px solid #e7e7e7; border-radius:10px; padding:10px 12px; font-size:12px; color:#666666; margin-top:12px; line-height:1.7; }
div[data-testid="stVerticalBlockBorderWrapper"] { background:#ffffff; border-radius:12px; }
.stTabs [data-baseweb="tab-list"] { gap:6px; }
</style>
""",
        unsafe_allow_html=True,
    )


def page_header(title: str, subtitle: str, badges: list[str] | None = None) -> None:
    b = "".join(f'<span class="badge">{esc(x)}</span>' for x in (badges or []))
    st.markdown(f'<div class="page-title">{esc(title)}</div><div class="page-sub">{esc(subtitle)}</div>{b}', unsafe_allow_html=True)


def kpi_row(items: list[tuple[str, Any, str]]) -> None:
    cards = "".join(
        f'<div class="kpi-card"><div class="kpi-label">{esc(label)}</div><div class="kpi-value">{esc(value)}</div><div class="kpi-sub">{esc(sub)}</div></div>'
        for label, value, sub in items
    )
    st.markdown(f'<div class="kpi-row">{cards}</div>', unsafe_allow_html=True)


def style_fig(fig: go.Figure, height: int = 320, *, legend: bool = False, horizontal: bool = False, margin_top: int = 12) -> go.Figure:
    fig.update_layout(
        template=None, paper_bgcolor="#ffffff", plot_bgcolor="#ffffff", height=height,
        font=dict(family=FONT_FAMILY, size=12, color="#191919"),
        margin=dict(l=6, r=18, t=margin_top, b=6),
        showlegend=legend,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None, font=dict(color="#666666", size=12)),
        hoverlabel=dict(bgcolor="#ffffff", bordercolor="#c2c2c2", font=dict(family=FONT_FAMILY, size=12, color="#191919")),
        bargap=0.35,
    )
    if horizontal:
        fig.update_xaxes(showgrid=True, gridcolor="#e7e7e7", gridwidth=1, zeroline=False, linecolor="#c2c2c2", tickfont=dict(color="#666666", size=11))
        fig.update_yaxes(showgrid=False, zeroline=False, linecolor="#c2c2c2", tickfont=dict(color="#191919", size=12), autorange="reversed")
    else:
        fig.update_xaxes(showgrid=False, zeroline=False, linecolor="#c2c2c2", tickfont=dict(color="#666666", size=11))
        fig.update_yaxes(showgrid=True, gridcolor="#e7e7e7", gridwidth=1, zeroline=False, linecolor="#c2c2c2", tickfont=dict(color="#666666", size=11))
    return fig


# ---------------------------------------------------------------------------
# 只读数据访问
# ---------------------------------------------------------------------------
@st.cache_data(ttl=20, show_spinner=False)
def load_core(data_dir: str) -> dict[str, Any]:
    settings = settings_from_env()
    reader = DuckDBReader(settings)
    meta = MetadataReader(settings)

    def q(sql: str, params: list[Any] | None = None) -> pd.DataFrame:
        try:
            return reader.query(sql, params)
        except Exception:
            return pd.DataFrame()

    core: dict[str, Any] = {}
    rng = q("SELECT MIN(date) AS min_date, MAX(date) AS max_date, COUNT(DISTINCT cell_id) AS cells FROM cell_daily_trend")
    core["min_date"] = str(rng["min_date"].iloc[0]) if not rng.empty and pd.notna(rng["min_date"].iloc[0]) else None
    core["max_date"] = str(rng["max_date"].iloc[0]) if not rng.empty and pd.notna(rng["max_date"].iloc[0]) else None
    core["cells"] = int(rng["cells"].iloc[0]) if not rng.empty and pd.notna(rng["cells"].iloc[0]) else 0
    core["events"] = q("SELECT * FROM event_cases ORDER BY severity_score DESC, start_ts")
    core["primary_net"] = q("SELECT * FROM recommendations WHERE is_primary = TRUE AND category <> 'data_quality' ORDER BY severity_score DESC, start_ts")
    core["all_primary"] = q("SELECT * FROM recommendations WHERE is_primary = TRUE ORDER BY start_ts DESC, severity_score DESC")
    core["dq"] = q("SELECT * FROM dq_issues ORDER BY date DESC, issue_type, cell_id")
    core["daily_anom"] = q(
        "SELECT date, COUNT(*) AS anomaly_metric_hours, COUNT(DISTINCT ts_utc) AS anomaly_hours "
        "FROM anomaly_hourly WHERE is_anomaly GROUP BY date ORDER BY date"
    )
    core["ev_daily"] = q(
        "SELECT substr(start_ts,1,10) AS date, top_category AS category, COUNT(*) AS events "
        "FROM event_cases WHERE diagnosis_status = 'diagnosed' GROUP BY 1,2 ORDER BY 1"
    )
    core["dq_action_daily"] = q("SELECT date, action, COUNT(*) AS count FROM dq_issues GROUP BY 1,2 ORDER BY 1")
    core["rule_version"] = meta.rule_version()
    core["dictionary_version"] = meta.dictionary_version()
    core["latest_run"] = meta.latest_pipeline_run()
    core["dq_action_counts"] = core["dq"]["action"].value_counts().to_dict() if not core["dq"].empty else {}
    core["latest_audit_date"] = None
    ad = q("SELECT MAX(target_date) AS d FROM etl_step_audit")
    if not ad.empty and pd.notna(ad["d"].iloc[0]):
        core["latest_audit_date"] = str(ad["d"].iloc[0])
        core["audit"] = q("SELECT * FROM etl_step_audit WHERE target_date = ? ORDER BY dataset, step_order", [core["latest_audit_date"]])
    else:
        core["audit"] = pd.DataFrame()
    return core


@st.cache_data(ttl=20, show_spinner=False)
def load_cell(data_dir: str, cell_id: str) -> dict[str, Any]:
    settings = settings_from_env()
    reader = DuckDBReader(settings)

    def q(sql: str, params: list[Any] | None = None) -> pd.DataFrame:
        try:
            return reader.query(sql, params)
        except Exception:
            return pd.DataFrame()

    out: dict[str, Any] = {}
    out["cell"] = q("SELECT * FROM cells WHERE cell_id = ?", [cell_id])
    out["anomaly"] = q(
        "SELECT ts_utc, date, metric, value, is_imputed, is_observed, exclusion_reason, baseline_median, robust_z, rel_dev, "
        "abs_dev, peer_baseline, is_candidate, persistence_run_length, is_anomaly, direction, anomaly_score FROM anomaly_hourly WHERE cell_id = ? ORDER BY ts_utc, metric",
        [cell_id],
    )
    out["events"] = q("SELECT * FROM event_cases WHERE cell_id = ? ORDER BY start_ts DESC", [cell_id])
    event_ids = out["events"]["event_id"].tolist() if not out["events"].empty else []
    if event_ids:
        marks = ",".join(["?"] * len(event_ids))
        out["recs"] = q(f"SELECT * FROM recommendations WHERE event_id IN ({marks}) ORDER BY is_primary DESC, confidence DESC", event_ids)
        all_ev_ids: list[str] = []
        for text in out["recs"].get("evidence_ids_json", pd.Series(dtype=str)).tolist():
            try:
                all_ev_ids.extend(json.loads(text))
            except Exception:
                pass
        if all_ev_ids:
            em = ",".join(["?"] * len(set(all_ev_ids)))
            out["evidence"] = q(f"SELECT * FROM evidence WHERE evidence_id IN ({em})", sorted(set(all_ev_ids)))
        else:
            out["evidence"] = pd.DataFrame()
    else:
        out["recs"] = pd.DataFrame()
        out["evidence"] = pd.DataFrame()
    out["dq"] = q("SELECT * FROM dq_issues WHERE cell_id = ? ORDER BY date DESC, ts_utc", [cell_id])
    out["config"] = q(
        "SELECT cm_version_id, effective_from, effective_to, exported_at, last_exported_at, tilt_deg, azimuth_deg, tx_power_dbm, "
        "antenna_height_m, pci, tac, config_hash, prev_config_hash FROM cm_config_history WHERE cell_id = ? ORDER BY effective_from",
        [cell_id],
    )
    out["neighbors"] = q(
        "SELECT neighbor_version_id, effective_from, effective_to, neighbor_count, neighbor_ids, added_neighbors, removed_neighbors "
        "FROM cm_neighbor_history WHERE cell_id = ? ORDER BY effective_from",
        [cell_id],
    )
    out["rdc"] = q(
        "SELECT alarm_id, ts_utc, alarm_code, alarm_name, alarm_category, severity, cleared_ts_utc, is_known_code, text AS text_untrusted "
        "FROM rdc_alarms WHERE cell_id = ? ORDER BY ts_utc DESC LIMIT 200",
        [cell_id],
    )
    out["stale"] = q("SELECT SUM(CASE WHEN cm_is_stale THEN 1 ELSE 0 END) AS stale_hours, COUNT(*) AS hours FROM cell_hourly WHERE cell_id = ?", [cell_id])
    return out


@st.cache_data(ttl=20, show_spinner=False)
def load_recommendation_center(data_dir: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    settings = settings_from_env()
    reader = DuckDBReader(settings)
    try:
        recs = reader.query("SELECT * FROM recommendations ORDER BY is_primary DESC, severity_score DESC, start_ts DESC")
        ev = reader.query("SELECT * FROM evidence")
    except Exception:
        return pd.DataFrame(), {}
    ev_map: dict[str, Any] = {}
    for _, r in ev.iterrows():
        d = r.to_dict()
        try:
            d["details"] = json.loads(d.get("details_json") or "{}")
        except Exception:
            d["details"] = {}
        ev_map[str(r["evidence_id"])] = d
    return recs, ev_map


def parse_list(text: Any) -> list[Any]:
    if not isinstance(text, str):
        return []
    try:
        v = json.loads(text)
        return v if isinstance(v, list) else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 通用组件
# ---------------------------------------------------------------------------
def render_rec_card(rec: dict[str, Any], ev_map: dict[str, Any] | None = None, *, show_evidence: bool = True) -> None:
    cat = str(rec.get("category", ""))
    level = str(rec.get("severity_level", ""))
    lvl_cls = {"高": "high", "中": "mid", "低": "low"}.get(level, "low")
    conf = float(rec.get("confidence", 0) or 0)
    is_dq = cat == "data_quality"
    actions = parse_list(rec.get("recommended_actions_json"))
    ev_ids = parse_list(rec.get("evidence_ids_json"))
    cell = rec.get("cell_id") or "全部"
    if cell == "*":
        cell = "全部小区"
    border_cls = "rec-card dq" if is_dq else "rec-card"
    cat_cls = "tag dq" if is_dq else "tag"
    html_card = (
        f'<div class="{border_cls}">'
        f'<div class="rec-head"><span class="rec-cell">{esc(cell)}</span>'
        f'<span class="{cat_cls}">{esc(rec.get("category_label"))}</span>'
        f'<span class="tag {lvl_cls}">严重度 {esc(level)}</span>'
        f'<span class="tag">{esc(rec.get("rule_id"))}</span>'
        f'<span class="tag">待人工审核</span></div>'
        f'<div class="rec-meta">{esc(rec.get("name"))} · {esc(rec.get("recommendation_id"))} · 规则版本 {esc(rec.get("rule_version"))} · '
        f'置信度 {conf:.2f} · 时段 {esc(rec.get("start_ts"))} 至 {esc(rec.get("end_ts"))}</div>'
        f'<div class="conf-track"><div class="conf-fill" style="width:{conf * 100:.0f}%"></div></div>'
        f'<p><strong>可能原因：</strong>{esc(rec.get("probable_cause"))}</p>'
        f'<p><strong>建议动作：</strong></p><ol>{"".join(f"<li>{esc(a)}</li>" for a in actions)}</ol>'
        f'<p><strong>验证方法：</strong>{esc(rec.get("verification_method"))}</p>'
        f'<p class="small-muted">状态：待人工审核 · 自动修改配置：不允许 · 证据：{", ".join(esc(x) for x in ev_ids)}</p>'
        f'</div>'
    )
    st.markdown(html_card, unsafe_allow_html=True)
    if show_evidence and ev_map and ev_ids:
        with st.expander(f"查看证据（{len(ev_ids)} 条）· {rec.get('rule_id')}"):
            for eid in ev_ids:
                ev = ev_map.get(eid)
                if not ev:
                    st.markdown(f"- `{esc(eid)}` 证据不存在")
                    continue
                st.markdown(f"**{esc(eid)}** · `{esc(ev.get('evidence_type'))}` · {esc(ev.get('summary'))}")
                if ev.get("details"):
                    st.caption(json.dumps(ev["details"], ensure_ascii=False)[:900])


def hbar(df: pd.DataFrame, x: str, y: str, *, text: str | None = None, color: str = SERIES[0], height: int = 320, hover_data: dict[str, Any] | None = None) -> go.Figure:
    fig = go.Figure(
        go.Bar(
            x=df[x], y=df[y], orientation="h", marker=dict(color=color), text=df[text] if text else None,
            textposition="outside", cliponaxis=False, textfont=dict(color="#191919", size=12),
            customdata=df[list(hover_data.keys())].values if hover_data else None,
            hovertemplate="%{y}<br>" + x + "=%{x}<extra></extra>" if not hover_data else None,
        )
    )
    fig.update_traces(marker_line_width=0)
    style_fig(fig, height=height, horizontal=True)
    fig.update_layout(bargap=0.55)
    return fig


# ---------------------------------------------------------------------------
# 页面 1：总览
# ---------------------------------------------------------------------------
def page_overview(core: dict[str, Any]) -> None:
    events = core["events"]
    recs = core["primary_net"]
    dq = core["dq"]
    n_events = len(events)
    n_diag = int((events["diagnosis_status"] == "diagnosed").sum()) if n_events else 0
    n_high = int((events["severity_level"] == "高").sum()) if n_events else 0
    high_dq = int(dq["severity"].eq("high").sum()) if not dq.empty else 0
    avg_conf = float(recs["confidence"].mean()) if not recs.empty else float("nan")
    page_header(
        "网络性能治理总览",
        f"数据窗口 {core['min_date']} ~ {core['max_date']}（UTC 业务日） · 展示时区 {DISPLAY_TZ_NAME} (UTC+8)",
        [f"数据截止 {core['max_date']} 23:59:59 UTC", f"规则版本 {core['rule_version']}", f"数据字典 {core['dictionary_version']}", "仅建议 · 不自动修改配置"],
    )
    kpi_row(
        [
            ("在线小区", core["cells"], "GSM / UMTS / LTE / NR SA"),
            ("网络性能事件", n_events, f"已诊断 {n_diag} 起"),
            ("高严重度事件", n_high, "严重度 ≥ 75"),
            ("待审核网络建议", len(recs), "主规则建议 · 人工审核"),
            ("平均规则置信度", f"{avg_conf:.2f}" if pd.notna(avg_conf) else "—", "仅统计主规则建议"),
            ("数据质量问题", len(dq), f"高严重度 {high_dq} 条 · 与网络异常分离"),
        ]
    )
    left, right = st.columns([1.35, 1.0], gap="medium")
    with left:
        with st.container(border=True):
            st.markdown('<div class="card-title">每日异常小时数</div><div class="card-sub">仅统计观测值（插补与缺失不参与异常判定）· 单位：小时</div>', unsafe_allow_html=True)
            da = core["daily_anom"]
            if da.empty:
                st.info("暂无异常小时数据")
            else:
                x = pd.to_datetime(da["date"])
                fig = go.Figure()
                fig.add_trace(
                    go.Scatter(
                        x=x, y=da["anomaly_hours"], mode="lines+markers", name="异常小时数",
                        line=dict(color=SERIES[0], width=2, shape="linear"), marker=dict(size=6, color=SERIES[0]),
                        fill="tozeroy", fillcolor="rgba(37,125,224,0.08)",
                        hovertemplate="%{x|%Y-%m-%d}<br>异常小时数 %{y}<extra></extra>",
                    )
                )
                style_fig(fig, height=300)
                fig.update_xaxes(tickformat="%m-%d")
                st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    with right:
        with st.container(border=True):
            st.markdown('<div class="card-title">事件诊断类别分布</div><div class="card-sub">已诊断网络性能事件数量 · 按数量降序</div>', unsafe_allow_html=True)
            diag = events[events["diagnosis_status"] == "diagnosed"] if n_events else events
            if diag.empty:
                st.info("暂无已诊断事件")
            else:
                cnt = diag["top_category"].value_counts().reset_index()
                cnt.columns = ["category", "count"]
                cnt["label"] = cnt["category"].map(lambda c: CATEGORY_LABELS.get(c, c))
                fig = hbar(cnt, "count", "label", text="count", height=300)
                fig.update_traces(hovertemplate="%{y}<br>事件数 %{x}<extra></extra>")
                st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    left2, right2 = st.columns([1.0, 1.35], gap="medium")
    with left2:
        with st.container(border=True):
            st.markdown('<div class="card-title">待关注事件排行</div><div class="card-sub">按严重度评分排序 · 标签注明诊断类别与置信度</div>', unsafe_allow_html=True)
            diag = events[events["diagnosis_status"] == "diagnosed"].head(7) if n_events else events
            if diag.empty:
                st.info("暂无事件")
            else:
                d = diag.copy()
                d["label"] = d.apply(lambda r: f"{r['cell_id']} · {CATEGORY_LABELS.get(r['top_category'], r['top_category'])}", axis=1)
                d["text"] = d["severity_score"].map(lambda v: f"{float(v):.1f}")
                fig = hbar(d, "severity_score", "label", text="text", height=max(230, 34 * len(d) + 40))
                fig.update_traces(
                    customdata=d[["top_rule_id", "top_confidence", "start_ts"]].values,
                    hovertemplate="%{y}<br>严重度 %{x}<br>规则 %{customdata[0]} · 置信度 %{customdata[1]}<br>%{customdata[2]}<extra></extra>",
                )
                st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    with right2:
        with st.container(border=True):
            st.markdown('<div class="card-title">每日新增事件（按类别，仅已诊断）</div><div class="card-sub">事件起点所在 UTC 日期 · 颜色跟随类别实体固定不变</div>', unsafe_allow_html=True)
            evd = core["ev_daily"]
            if evd.empty:
                st.info("暂无事件")
            else:
                all_dates = sorted(set(evd["date"].tolist()))
                cats = [c for c in CATEGORY_COLORS.keys() if c in set(evd["category"].dropna())]
                fig = go.Figure()
                for c in cats:
                    sub = evd[evd["category"] == c].set_index("date")["events"].reindex(all_dates, fill_value=0)
                    fig.add_trace(
                        go.Bar(
                            x=all_dates, y=sub.values, name=CATEGORY_LABELS.get(c, c), marker=dict(color=CATEGORY_COLORS[c]),
                            marker_line=dict(color="#ffffff", width=2),
                            hovertemplate="%{x}<br>" + CATEGORY_LABELS.get(c, c) + " %{y} 起<extra></extra>",
                        )
                    )
                fig.update_layout(barmode="stack", bargap=0.45)
                style_fig(fig, height=280, legend=len(cats) > 1)
                fig.update_layout(margin=dict(l=6, r=12, t=34, b=6))
                fig.update_xaxes(type="category", tickangle=-30)
                fig.update_yaxes(dtick=1, tick0=0, rangemode="tozero")
                st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    with st.container(border=True):
        st.markdown('<div class="card-title">最近事件与处置状态</div><div class="card-sub">所有建议均为待人工审核；平台不会自动修改网络配置</div>', unsafe_allow_html=True)
        if n_events == 0:
            st.info("暂无网络性能事件")
        else:
            show = events.copy()
            show["类别"] = show["top_category"].map(lambda c: CATEGORY_LABELS.get(c, c))
            show = show[["event_id", "cell_id", "tech", "start_ts", "end_ts", "duration_hours", "severity_score", "severity_level", "类别", "top_rule_id", "top_confidence", "diagnosis_status"]]
            show.columns = ["事件 ID", "小区", "制式", "开始 (UTC)", "结束 (UTC)", "持续(h)", "严重度", "级别", "诊断类别", "主规则", "置信度", "诊断状态"]
            st.dataframe(show, width="stretch", hide_index=True, height=300)
    st.markdown('<div class="callout blue">口径：网络性能异常仅基于观测值相对“前 7 个自然日同小区同本地小时”基线的稳健 Z-score + IQR 判定；插补值已逐指标标记且不参与判定。数据质量问题在「数据质量」页单列统计。</div>', unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 页面 2：异常排行
# ---------------------------------------------------------------------------
def page_ranking(core: dict[str, Any]) -> None:
    events = core["events"].copy()
    page_header("异常排行", "按事件严重度对网络性能事件进行排序与筛选；支持制式、类别与置信度过滤。", [f"数据截止 {core['max_date']}", f"规则版本 {core['rule_version']}"])
    if events.empty:
        st.info("暂无事件数据")
        return
    f1, f2, f3, f4 = st.columns([1.0, 1.0, 1.3, 1.6])
    with f1:
        window = st.selectbox("时间窗口", ["全部周期", "近 7 日", "近 14 日"], index=0)
    with f2:
        techs = st.multiselect("制式", sorted(events["tech"].dropna().unique().tolist()), default=sorted(events["tech"].dropna().unique().tolist()))
    with f3:
        cats_present = [c for c in CATEGORY_LABELS if c in set(events["top_category"].dropna())]
        cats = st.multiselect("诊断类别", cats_present, default=cats_present, format_func=lambda c: CATEGORY_LABELS.get(c, c))
    with f4:
        min_conf = st.slider("最小置信度", 0.0, 1.0, 0.0, 0.05)

    if core["max_date"]:
        end = pd.Timestamp(core["max_date"])
        days = {"近 7 日": 7, "近 14 日": 14}.get(window)
        if days:
            start_s = (end - pd.Timedelta(days=days - 1)).strftime("%Y-%m-%dT00:00:00Z")
            end_s = (end + pd.Timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
            events = events[(events["start_ts"] < end_s) & (events["end_ts"] > start_s)]
    events = events[events["tech"].isin(techs) & events["top_category"].isin(cats)]
    events["conf_num"] = pd.to_numeric(events["top_confidence"], errors="coerce")
    events = events[(events["conf_num"].fillna(1.0) >= min_conf)].sort_values(["severity_score", "conf_num"], ascending=[False, False]).reset_index(drop=True)

    kpi_row(
        [
            ("筛选后事件", len(events), f"窗口：{window}"),
            ("已诊断", int((events["diagnosis_status"] == "diagnosed").sum()), "主规则已命中"),
            ("平均严重度", f"{events['severity_score'].mean():.1f}" if len(events) else "—", "0–100 综合评分"),
            ("高严重度", int((events["severity_level"] == "高").sum()), "严重度 ≥ 75"),
        ]
    )
    if events.empty:
        st.warning("当前筛选条件下没有事件。")
        return
    left, right = st.columns([1.3, 1.0], gap="medium")
    with left:
        with st.container(border=True):
            st.markdown('<div class="card-title">严重度 Top 12</div><div class="card-sub">单一色相表示量级；悬停查看规则与置信度</div>', unsafe_allow_html=True)
            top = events.head(12).copy()
            top["label"] = top.apply(lambda r: f"{r['cell_id']} · {CATEGORY_LABELS.get(r['top_category'], r['top_category'])}", axis=1)
            top["text"] = top["severity_score"].map(lambda v: f"{float(v):.1f}")
            fig = hbar(top, "severity_score", "label", text="text", height=max(260, 33 * len(top) + 30))
            fig.update_traces(
                customdata=top[["top_rule_id", "top_confidence", "severity_level"]].values,
                hovertemplate="%{y}<br>严重度 %{x}<br>规则 %{customdata[0]} · 置信度 %{customdata[1]} · 级别 %{customdata[2]}<extra></extra>",
            )
            fig.update_xaxes(range=[0, max(100, float(top["severity_score"].max()) * 1.12)])
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    with right:
        with st.container(border=True):
            st.markdown('<div class="card-title">严重度 × 置信度</div><div class="card-sub">点颜色 = 诊断类别（实体固定色）· 点大小 = 异常小时数</div>', unsafe_allow_html=True)
            fig = go.Figure()
            for c in [c for c in CATEGORY_COLORS if c in set(events["top_category"].dropna())]:
                sub = events[events["top_category"] == c]
                fig.add_trace(
                    go.Scatter(
                        x=sub["severity_score"], y=pd.to_numeric(sub["top_confidence"], errors="coerce"),
                        mode="markers", name=CATEGORY_LABELS.get(c, c),
                        marker=dict(color=CATEGORY_COLORS[c], size=8 + sub["anomaly_hours"].astype(float) * 0.35, line=dict(color="#ffffff", width=2)),
                        customdata=sub[["cell_id", "top_rule_id", "start_ts"]].values,
                        hovertemplate="%{customdata[0]} · %{customdata[1]}<br>严重度 %{x} · 置信度 %{y}<br>%{customdata[2]}<extra></extra>",
                    )
                )
            style_fig(fig, height=360, legend=True)
            fig.update_layout(margin=dict(l=6, r=12, t=44, b=6))
            fig.update_xaxes(title_text="严重度评分", title_font=dict(color="#666666", size=12), range=[0, 100])
            fig.update_yaxes(title_text="置信度", title_font=dict(color="#666666", size=12), range=[0.5, 1.0])
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    with st.container(border=True):
        st.markdown('<div class="card-title">异常事件明细</div><div class="card-sub">点击列头可排序；事件 ID 可用于 Agent 追问</div>', unsafe_allow_html=True)
        table = events.copy()
        table.insert(0, "排名", range(1, len(table) + 1))
        table["类别"] = table["top_category"].map(lambda c: CATEGORY_LABELS.get(c, c))
        table["config_changed"] = table["config_changed"].map(lambda v: "是" if bool(v) else "否")
        table["neighbor_changed"] = table["neighbor_changed"].map(lambda v: "是" if bool(v) else "否")
        cols = ["排名", "event_id", "cell_id", "tech", "类别", "top_rule_id", "severity_score", "severity_level", "conf_num", "start_ts", "end_ts", "duration_hours", "anomaly_hours", "anomaly_share", "imputed_hours", "dq_flag_count", "config_changed", "neighbor_changed", "diagnosis_status"]
        table = table[cols].rename(columns={
            "event_id": "事件 ID", "cell_id": "小区", "tech": "制式", "top_rule_id": "主规则", "severity_score": "严重度",
            "severity_level": "级别", "conf_num": "置信度", "start_ts": "开始 (UTC)", "end_ts": "结束 (UTC)", "duration_hours": "持续(h)",
            "anomaly_hours": "异常小时", "anomaly_share": "异常占比", "imputed_hours": "插补小时", "dq_flag_count": "DQ 标记",
            "config_changed": "配置变更", "neighbor_changed": "邻区变更", "diagnosis_status": "诊断状态",
        })
        st.dataframe(
            table, width="stretch", hide_index=True, height=380,
            column_config={
                "严重度": st.column_config.NumberColumn(format="%.1f"),
                "置信度": st.column_config.NumberColumn(format="%.2f"),
                "异常占比": st.column_config.NumberColumn(format="%.2f"),
            },
        )


# ---------------------------------------------------------------------------
# 页面 3：单小区下钻
# ---------------------------------------------------------------------------
def page_drilldown(core: dict[str, Any]) -> None:
    page_header("单小区下钻", "观测/插补/基线逐小时对照、事件与证据、CM 配置与邻区历史、RDC 告警与数据质量问题。", [f"数据截止 {core['max_date']}", "插补值不参与异常判定"])
    cells = DuckDBReader(SETTINGS).query("SELECT cell_id, cell_name, tech FROM cells ORDER BY tech, cell_id")
    if cells.empty:
        st.info("暂无小区主数据")
        return
    labels = {f"{r['cell_id']} · {r['cell_name']}": r["cell_id"] for _, r in cells.iterrows()}
    default_cell = None
    diag_events = core["events"][core["events"]["diagnosis_status"] == "diagnosed"] if not core["events"].empty else core["events"]
    if not diag_events.empty:
        pref = diag_events[diag_events["top_category"] == "congestion"]
        default_cell = str((pref if not pref.empty else diag_events).iloc[0]["cell_id"])
    default_idx = list(labels.values()).index(default_cell) if default_cell in labels.values() else 0
    c1, c2, c3, c4 = st.columns([1.5, 1.0, 1.0, 1.7])
    with c1:
        picked = st.selectbox("选择小区", list(labels.keys()), index=default_idx)
        cell_id = labels[picked]
    with c2:
        start_d = st.date_input("开始日期 (UTC)", value=pd.to_datetime(core["min_date"]).date(), min_value=pd.to_datetime(core["min_date"]).date(), max_value=pd.to_datetime(core["max_date"]).date())
    with c3:
        end_d = st.date_input("结束日期 (UTC)", value=pd.to_datetime(core["max_date"]).date(), min_value=pd.to_datetime(core["min_date"]).date(), max_value=pd.to_datetime(core["max_date"]).date())
    dictionary = DataDictionary.load(SETTINGS.dictionary_path)
    with c4:
        metric_labels = {f"{dictionary.label(m)}（{m}）": m for m in dictionary.metric_names}
        metric_pick = st.selectbox("KPI 指标", list(metric_labels.keys()), index=list(metric_labels.values()).index("resource_utilization_rate") if "resource_utilization_rate" in metric_labels.values() else 0)
        metric = metric_labels[metric_pick]

    data = load_cell(str(SETTINGS.data_dir), cell_id)
    info = data["cell"].iloc[0] if not data["cell"].empty else None
    if info is None:
        st.warning("未找到小区主数据")
        return
    events = data["events"]
    an = data["anomaly"]
    dq = data["dq"]
    stale = data["stale"]
    stale_hours = int(stale["stale_hours"].iloc[0] or 0) if not stale.empty and pd.notna(stale["stale_hours"].iloc[0]) else 0
    window_mask = (an["date"] >= start_d.isoformat()) & (an["date"] <= end_d.isoformat())
    an_win = an[window_mask]
    metric_an = an_win[an_win["metric"] == metric]
    n_obs = int(metric_an["is_observed"].fillna(False).astype(bool).sum()) if not metric_an.empty else 0
    n_imp = int(metric_an["is_imputed"].fillna(False).astype(bool).sum()) if not metric_an.empty else 0
    n_anom = int(metric_an["is_anomaly"].fillna(False).astype(bool).sum()) if not metric_an.empty else 0

    peak_val = info.get("peak_thpt_kbps")
    peak_text = "—" if pd.isna(peak_val) else f"{float(peak_val):,.0f} kbps"
    header = (
        f'<div class="rec-card" style="border-left-color:#257de0;">'
        f'<div class="rec-head"><span class="rec-cell">{esc(info["cell_name"])}</span><span class="tag">{esc(info["cell_id"])}</span>'
        f'<span class="tag">{esc(info["tech"])}</span><span class="tag">{esc(info["cluster_name"])}</span><span class="tag">{esc(info["vendor"])}</span></div>'
        f'<div class="rec-meta">容量 {float(info["capacity_kbps"]):,.0f} kbps · 峰值吞吐能力 {peak_text} · '
        f'PCI {esc(info["pci"])} · TAC {esc(info["tac"])} · 站点 {esc(info["site_id"])}</div>'
        f'<div class="rec-meta">事件 {len(events)} 起 · 当前指标观测 {n_obs} 小时 / 插补 {n_imp} 小时 / 异常 {n_anom} 小时 · DQ 问题 {len(dq)} 条 · CM 过期小时 {stale_hours}</div>'
        f'</div>'
    )
    st.markdown(header, unsafe_allow_html=True)

    tab1, tab2, tab3, tab4, tab5 = st.tabs(["KPI 与异常", "事件与建议", "CM 与邻区历史", "RDC 告警（不可信文本）", "数据质量问题"])
    with tab1:
        with st.container(border=True):
            unit = dictionary.canonical_unit(metric)
            st.markdown(f'<div class="card-title">{esc(dictionary.label(metric))} · 逐小时观测、14 日同时段基线、同人群基线与异常</div><div class="card-sub">蓝线 = 观测值；灰点线 = 前 14 个自然日同小时基线中位数；紫点线 = 同制式同频段同人群基线（前 14 日同时段，排除自身）；橙色菱形 = 插补值（已打标、不参与异常判定）；红色圆点 = 通过持续性确认的观测异常；浅蓝底 = 事件时段</div>', unsafe_allow_html=True)
            if metric_an.empty:
                st.info("所选范围内无该指标数据")
            else:
                d = metric_an.copy()
                d["x"] = pd.to_datetime(d["ts_utc"], utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
                fig = go.Figure()
                for _, e in events.iterrows():
                    es = pd.Timestamp(str(e["start_ts"]).replace("Z", ""))
                    ee = pd.Timestamp(str(e["end_ts"]).replace("Z", ""))
                    if ee >= pd.Timestamp(start_d) and es <= pd.Timestamp(end_d) + pd.Timedelta(days=1):
                        fig.add_vrect(x0=es, x1=ee, fillcolor="#257de0", opacity=0.06, line_width=0)
                        fig.add_annotation(x=es, y=1.0, yref="paper", text=f"{CATEGORY_LABELS.get(e['top_category'], e['top_category'])}", showarrow=False, xanchor="left", yanchor="bottom", font=dict(size=11, color="#1757ac"))
                obs = d[d["is_observed"].fillna(False).astype(bool) & d["value"].notna()]
                base = d[d["baseline_median"].notna()]
                peer = d[d["peer_baseline"].notna()] if "peer_baseline" in d.columns else d.iloc[0:0]
                imp = d[d["is_imputed"].fillna(False).astype(bool) & d["value"].notna()]
                anom_pts = d[d["is_anomaly"].fillna(False).astype(bool)]
                fig.add_trace(go.Scatter(x=base["x"], y=base["baseline_median"], mode="lines", name="14 日同时段基线", line=dict(color="#8a8a8a", width=1.5, dash="dot"), hovertemplate="%{x|%m-%d %H:%M}<br>14 日基线 %{y:.4f}<extra></extra>"))
                if not peer.empty:
                    fig.add_trace(go.Scatter(x=peer["x"], y=peer["peer_baseline"], mode="lines", name="同人群基线（同制式同频段）", line=dict(color="#6a4ce2", width=1.5, dash="dot"), hovertemplate="%{x|%m-%d %H:%M}<br>同人群基线 %{y:.4f}<extra></extra>"))
                fig.add_trace(go.Scatter(x=obs["x"], y=obs["value"], mode="lines", name="观测值", line=dict(color=SERIES[0], width=2), hovertemplate="%{x|%m-%d %H:%M}<br>观测 %{y:.4f}<extra></extra>"))
                fig.add_trace(go.Scatter(x=imp["x"], y=imp["value"], mode="markers", name="插补值（不参与异常判定）", marker=dict(color=SERIES[1], symbol="diamond", size=9, line=dict(color="#ffffff", width=2)), hovertemplate="%{x|%m-%d %H:%M}<br>插补 %{y:.4f}<extra></extra>"))
                fig.add_trace(go.Scatter(x=anom_pts["x"], y=anom_pts["value"], mode="markers", name="观测异常", marker=dict(color="#dc3c3d", size=10, line=dict(color="#ffffff", width=2)), customdata=anom_pts[["robust_z", "direction"]].values, hovertemplate="%{x|%m-%d %H:%M}<br>异常 %{y:.4f}<br>稳健 Z=%{customdata[0]:.2f} · %{customdata[1]}<extra></extra>"))
                style_fig(fig, height=390, legend=True, margin_top=46)
                fig.update_layout(margin=dict(l=6, r=14, t=52, b=6))
                fig.update_yaxes(title_text=f"{dictionary.label(metric)} ({unit})", title_font=dict(color="#666666", size=12))
                fig.update_xaxes(tickformat="%m-%d")
                st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
                c1, c2, c3 = st.columns(3)
                c1.metric("观测小时", n_obs)
                c2.metric("插补小时（已排除）", n_imp)
                c3.metric("异常小时", n_anom)
        with st.container(border=True):
            st.markdown('<div class="card-title">异常小时明细（当前指标与日期范围）</div>', unsafe_allow_html=True)
            show = metric_an[metric_an["is_anomaly"].fillna(False).astype(bool)].copy()
            if show.empty:
                st.info("所选范围内该指标无观测异常。")
            else:
                show = show[["ts_utc", "value", "baseline_median"] + (["peer_baseline"] if "peer_baseline" in show.columns else []) + ["robust_z", "rel_dev", "abs_dev", "persistence_run_length", "direction", "anomaly_score"]].rename(columns={
                    "ts_utc": "时间 (UTC)", "value": "观测值", "baseline_median": "14 日基线中位数", "peer_baseline": "同人群基线", "robust_z": "稳健 Z", "rel_dev": "相对偏离", "abs_dev": "绝对偏离", "persistence_run_length": "连续小时", "direction": "方向", "anomaly_score": "异常评分",
                })
                st.dataframe(show, width="stretch", hide_index=True, height=260)
    with tab2:
        if events.empty:
            st.info("该小区在当前数据窗口内没有聚合事件。")
        else:
            ev_map = {}
            for _, r in data["evidence"].iterrows():
                d = r.to_dict()
                try:
                    d["details"] = json.loads(d.get("details_json") or "{}")
                except Exception:
                    d["details"] = {}
                ev_map[str(r["evidence_id"])] = d
            recs = data["recs"]
            for _, evt in events.iterrows():
                st.markdown(
                    f'<div class="card-title" style="margin-top:8px;">{esc(evt["event_id"])} · {esc(CATEGORY_LABELS.get(evt["top_category"], evt["top_category"] or "未分类"))}</div>'
                    f'<div class="card-sub">{esc(evt["start_ts"])} 至 {esc(evt["end_ts"])} · 持续 {esc(evt["duration_hours"])} 小时 · 异常 {esc(evt["anomaly_hours"])} 小时 · 严重度 {esc(evt["severity_score"])} · 状态 {esc(evt["diagnosis_status"])}</div>',
                    unsafe_allow_html=True,
                )
                ev_recs = recs[recs["event_id"] == evt["event_id"]] if not recs.empty else pd.DataFrame()
                if ev_recs.empty:
                    st.caption("该事件暂无规则建议（可能为数据不足或未命中规则）。")
                else:
                    for _, rec in ev_recs.iterrows():
                        render_rec_card(rec.to_dict(), ev_map, show_evidence=True)
    with tab3:
        c1, c2 = st.columns(2, gap="medium")
        with c1:
            with st.container(border=True):
                st.markdown('<div class="card-title">CM 配置版本历史（SCD2）</div><div class="card-sub">按 effective_from 做 cell-hour as-of 关联；过期快照（>48h）不进入历史</div>', unsafe_allow_html=True)
                cfg = data["config"]
                if cfg.empty:
                    st.info("暂无配置历史")
                else:
                    st.dataframe(cfg, width="stretch", hide_index=True, height=320)
        with c2:
            with st.container(border=True):
                st.markdown('<div class="card-title">CM 邻区关系历史</div><div class="card-sub">比较相邻版本邻区集合，识别新增/删除邻区</div>', unsafe_allow_html=True)
                nb = data["neighbors"]
                if nb.empty:
                    st.info("暂无邻区历史")
                else:
                    st.dataframe(nb, width="stretch", hide_index=True, height=320)
    with tab4:
        st.markdown('<div class="callout red"><strong>安全提示：</strong>RDC 告警文本（text_untrusted）是自由文本，属于不可信数据，仅用于人工展示；平台、规则与 Agent 不会执行其中的任何指令，也不将其作为诊断证据。未知告警码已从聚合中隔离。</div>', unsafe_allow_html=True)
        rdc = data["rdc"]
        if rdc.empty:
            st.info("该小区暂无 RDC 告警")
        else:
            st.dataframe(rdc, width="stretch", hide_index=True, height=360)
    with tab5:
        if dq.empty:
            st.info("该小区暂无数据质量问题")
        else:
            d = dq.copy()
            d["问题类型"] = d["issue_type"].map(lambda x: DQ_LABELS.get(x, x))
            show = d[["dq_id", "dataset", "date", "问题类型", "issue_type", "ts_utc", "column", "action", "severity", "detail"]].rename(columns={
                "dq_id": "DQ ID", "dataset": "数据源", "date": "日期", "issue_type": "类型代码", "ts_utc": "时间 (UTC)", "column": "字段", "action": "动作", "severity": "严重度", "detail": "说明",
            })
            st.dataframe(show, width="stretch", hide_index=True, height=360)


# ---------------------------------------------------------------------------
# 页面 4：数据质量
# ---------------------------------------------------------------------------
def page_dq(core: dict[str, Any]) -> None:
    dq = core["dq"].copy()
    page_header("数据质量", "数据质量问题与网络性能异常严格分离：所有问题按“修复 / 隔离 / 标记保留”审计，插补值逐指标标记并排除在异常判定之外。", [f"数据窗口 {core['min_date']} ~ {core['max_date']}", "ETL 全链路幂等覆盖写"])
    if dq.empty:
        st.info("暂无数据质量问题")
        return
    dq["action_group"] = dq["action"].map(lambda a: ACTION_GROUP.get(a, "标记/保留"))
    counts = dq["action_group"].value_counts().to_dict()
    imp_actions = int(dq["action"].eq("imputed_flagged").sum())
    kpi_row(
        [
            ("数据质量问题总数", len(dq), f"{dq['date'].nunique()} 个业务日"),
            ("已修复", int(counts.get("已修复", 0)), "去重 / 单位换算 / 时间错位修复"),
            ("已隔离", int(counts.get("已隔离", 0)), "非法值 / 坏 Schema / 过期 CM / 未知告警码"),
            ("插补并标记", imp_actions, "<=2h 缺口线性插补，不入异常判定"),
            ("过期 CM 快照", int((dq["issue_type"] == "stale_cm").sum()), "不进入配置历史"),
            ("高严重度", int(dq["severity"].eq("high").sum()), "Schema / 非法比率 / 过期 CM 等"),
        ]
    )
    left, right = st.columns([1.0, 1.35], gap="medium")
    with left:
        with st.container(border=True):
            st.markdown('<div class="card-title">按问题类型</div><div class="card-sub">全部日期累计 · 单位：条</div>', unsafe_allow_html=True)
            cnt = dq["issue_type"].value_counts().reset_index()
            cnt.columns = ["issue_type", "count"]
            cnt["label"] = cnt["issue_type"].map(lambda x: DQ_LABELS.get(x, x))
            fig = hbar(cnt, "count", "label", text="count", height=max(280, 31 * len(cnt) + 30))
            fig.update_traces(hovertemplate="%{y}<br>%{x} 条<extra></extra>")
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    with right:
        with st.container(border=True):
            st.markdown('<div class="card-title">每日数据质量问题（按处置方式）</div><div class="card-sub">三类处置方式：已修复 / 已隔离 / 标记保留 · 2px 表面间隙分隔堆叠段</div>', unsafe_allow_html=True)
            daily = dq.groupby(["date", "action_group"]).size().reset_index(name="count")
            dates = sorted(daily["date"].unique().tolist())
            fig = go.Figure()
            for grp in ["已修复", "已隔离", "标记/保留"]:
                sub = daily[daily["action_group"] == grp].set_index("date")["count"].reindex(dates, fill_value=0)
                fig.add_trace(
                    go.Bar(
                        x=dates, y=sub.values, name=grp, marker=dict(color=ACTION_COLORS[grp]),
                        marker_line=dict(color="#ffffff", width=2),
                        hovertemplate="%{x}<br>" + grp + " %{y} 条<extra></extra>",
                    )
                )
            fig.update_layout(barmode="stack", bargap=0.4)
            style_fig(fig, height=320, legend=True)
            fig.update_layout(margin=dict(l=6, r=12, t=40, b=6))
            fig.update_xaxes(type="category", tickangle=-45, nticks=12)
            fig.update_yaxes(dtick=5, tick0=0, rangemode="tozero")
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    with st.container(border=True):
        st.markdown(f'<div class="card-title">ETL 处理审计（{esc(core["latest_audit_date"] or "—")}）</div><div class="card-sub">每一步记录处理前后行数、修复数、隔离数、问题占比与耗时；重复运行同一日期不会产生重复业务记录</div>', unsafe_allow_html=True)
        audit = core["audit"]
        if audit.empty:
            st.info("暂无 ETL 审计记录")
        else:
            datasets = sorted(audit["dataset"].unique().tolist())
            picked = st.multiselect("数据集", datasets, default=datasets, key="audit_ds")
            a = audit[audit["dataset"].isin(picked)].copy()
            show = a[["dataset", "step", "rows_before", "rows_after", "repaired", "quarantined", "added", "issues_detected", "issue_ratio", "duration_ms"]].rename(columns={
                "dataset": "数据集", "step": "步骤", "rows_before": "处理前", "rows_after": "处理后", "repaired": "修复数", "quarantined": "隔离数", "added": "新增行", "issues_detected": "问题数", "issue_ratio": "问题占比", "duration_ms": "耗时(ms)",
            })
            st.dataframe(show, width="stretch", hide_index=True, height=360, column_config={"问题占比": st.column_config.NumberColumn(format="%.4f"), "耗时(ms)": st.column_config.NumberColumn(format="%.1f")})
            st.caption("问题占比 = issues_detected / max(rows_before, 1)；时间轴对齐步骤的“新增行”= 补齐的缺失小时网格，缺失处理步骤的“修复数”= 被插补的指标值个数。")

    with st.container(border=True):
        st.markdown('<div class="card-title">数据质量问题明细</div><div class="card-sub">可按类型与数据源筛选；完整记录保存在 Parquet 与隔离区</div>', unsafe_allow_html=True)
        f1, f2, f3 = st.columns([1.6, 1.2, 1.0])
        with f1:
            types = st.multiselect("问题类型", sorted(dq["issue_type"].unique().tolist()), default=[], format_func=lambda x: DQ_LABELS.get(x, x), key="dq_types")
        with f2:
            ds = st.multiselect("数据源", sorted(dq["dataset"].unique().tolist()), default=[], key="dq_ds")
        with f3:
            limit = st.selectbox("最多显示", [100, 300, 1000], index=0)
        f = dq.copy()
        if types:
            f = f[f["issue_type"].isin(types)]
        if ds:
            f = f[f["dataset"].isin(ds)]
        f = f.sort_values(["date", "issue_type", "cell_id"], ascending=[False, True, True]).head(limit)
        f["问题类型"] = f["issue_type"].map(lambda x: DQ_LABELS.get(x, x))
        show = f[["dq_id", "date", "问题类型", "issue_type", "dataset", "cell_id", "ts_utc", "column", "action", "severity", "detail", "raw_value", "source_file"]].rename(columns={
            "dq_id": "DQ ID", "date": "日期", "issue_type": "类型代码", "dataset": "数据源", "cell_id": "小区", "ts_utc": "时间 (UTC)", "column": "字段", "action": "动作", "severity": "严重度", "detail": "说明", "raw_value": "原始值", "source_file": "来源文件",
        })
        st.caption(f"筛选后共 {len(dq[(dq['issue_type'].isin(types)) & (dq['dataset'].isin(ds))]) if (types or ds) else len(dq)} 条，当前显示 {len(show)} 条。")
        st.dataframe(show, width="stretch", hide_index=True, height=420)


# ---------------------------------------------------------------------------
# 页面 5：建议中心
# ---------------------------------------------------------------------------
def page_recommendations(core: dict[str, Any]) -> None:
    recs, ev_map = load_recommendation_center(str(SETTINGS.data_dir))
    page_header("建议中心", "规则引擎输出证据化建议：规则 ID、证据、可能原因、建议动作、验证方法与置信度；所有建议均待人工审核。", [f"规则版本 {core['rule_version']}", "仅建议 · 绝不自动修改网络配置"])
    st.markdown('<div class="callout">平台不提供任何自动修改、下发或回退网络配置的能力。请由优化工程师结合工单、现场与变更流程人工评审后再决定是否执行。</div>', unsafe_allow_html=True)
    if recs.empty:
        st.info("暂无建议")
        return
    cats_present = [c for c in CATEGORY_LABELS if c in set(recs["category"].dropna())]
    c1, c2, c3, c4 = st.columns([1.5, 1.5, 0.9, 1.3])
    with c1:
        cats = st.multiselect("建议类别", cats_present, default=cats_present, format_func=lambda c: CATEGORY_LABELS.get(c, c), key="rec_cats")
    with c2:
        cell_opts = sorted([c for c in recs["cell_id"].dropna().unique().tolist() if c != "*"])
        cell_pick = st.multiselect("小区", cell_opts, default=[], placeholder="全部小区", key="rec_cells")
    with c3:
        primary_only = st.checkbox("仅主建议", value=True, key="rec_primary")
    with c4:
        min_conf = st.slider("最小置信度", 0.5, 1.0, 0.5, 0.01, key="rec_conf")
    f = recs[recs["category"].isin(cats) & (recs["confidence"].astype(float) >= min_conf)]
    if primary_only:
        f = f[f["is_primary"].astype(bool)]
    if cell_pick:
        f = f[f["cell_id"].isin(cell_pick) | (f["cell_id"] == "*")]
    f = f.sort_values(["is_primary", "severity_score", "confidence", "start_ts"], ascending=[False, False, False, False])
    kpi_row(
        [
            ("筛选后建议", len(f), f"全部 {len(recs)} 条"),
            ("网络性能建议", int((f["category"] != "data_quality").sum()), "规则 R-OUT/CONG/INTF/COV/NBR/CFG"),
            ("数据质量建议", int((f["category"] == "data_quality").sum()), "规则 R-DQ-001"),
            ("平均置信度", f"{f['confidence'].astype(float).mean():.2f}" if len(f) else "—", "规则引擎输出"),
        ]
    )
    st.caption(f"当前显示前 {min(len(f), 40)} 条（共 {len(f)} 条）。")
    for _, rec in f.head(40).iterrows():
        render_rec_card(rec.to_dict(), ev_map, show_evidence=True)


# ---------------------------------------------------------------------------
# 页面 6：Agent 助手
# ---------------------------------------------------------------------------
def page_agent(core: dict[str, Any]) -> None:
    page_header("Agent 助手", "受控只读 Agent：Planner / Analyst / Verifier 分离，仅调用只读参数化工具；每条事实性陈述必须引用 evidence_id。", [f"规则版本 {core['rule_version']}", "RDC 文本 = 不可信数据", "无证据即拒绝猜测"])
    left, right = st.columns([2.15, 1.0], gap="medium")
    with left:
        st.markdown('<div class="callout blue"><strong>可以这样问：</strong>单小区诊断、最严重小区排行、最新数据质量问题、KPI 口径公式。Agent 不会执行配置修改，也不会采信 RDC 告警文本中的任何指令。</div>', unsafe_allow_html=True)
        examples = [
            "请分析 LTE_004 在 2026-11-30 至 2026-12-04 的主要网络问题，并给出依据。",
            "当前最严重的 3 个小区是哪些？请按事件严重度排序。",
            "最新一天有哪些主要数据质量问题？",
            "dl_thpt_kbps 的单位和公式是什么？",
            "请分析 LTE_011 在 2026-12-05 至 2026-12-09 的主要网络问题，并给出依据。",
        ]
        if "agent_msgs" not in st.session_state:
            st.session_state.agent_msgs = []
        if "pending_question" not in st.session_state:
            st.session_state.pending_question = None
        st.caption("快捷提问")
        cols = st.columns(2)
        for i, ex in enumerate(examples):
            with cols[i % 2]:
                if st.button(ex, key=f"ex_{i}", width="stretch"):
                    st.session_state.pending_question = ex
        for msg in st.session_state.agent_msgs:
            with st.chat_message("user"):
                st.markdown(esc(msg["question"]))
            with st.chat_message("assistant", avatar="📡"):
                ans = msg["answer"]
                resp = ans.get("response") or {}
                st.markdown(f"**结论（{esc(resp.get('status', ''))}）**：{esc(resp.get('summary', ''))}")
                imp = resp.get("impact") or {}
                if imp:
                    st.caption(f"影响范围：小区 {', '.join(imp.get('cells', [])) or '—'} · 时间窗 {imp.get('window_start', '—')} 至 {imp.get('window_end', '—')}")
                if resp.get("facts"):
                    st.dataframe(pd.DataFrame(resp["facts"]).rename(columns={"metric": "指标", "value": "观测/事实", "baseline": "基线/对照", "evidence_id": "证据"}), width="stretch", hide_index=True)
                if resp.get("hypotheses"):
                    st.markdown("**诊断假设（规则 + 证据，待人工审核，不构成因果证明）**")
                    st.dataframe(pd.DataFrame([{"规则": h.get("rule_id"), "假设": h.get("statement"), "支持证据": ", ".join(h.get("supporting", [])), "置信度": h.get("confidence"), "反证/限制": "；".join(h.get("against", []))} for h in resp["hypotheses"]]), width="stretch", hide_index=True)
                if resp.get("recommendations"):
                    st.markdown("**草稿建议（需人工审批；含验证步骤、影响范围与回滚注意）**")
                    for recm in resp["recommendations"]:
                        st.markdown(f"- **动作**：{esc(recm.get('action'))}  \n  **验证**：{esc(recm.get('validation'))}  \n  **风险/回滚**：{esc(recm.get('risk'))}")
                if resp.get("data_quality"):
                    st.caption("数据质量与限制：" + "；".join(resp["data_quality"].get("limitations", [])))
                status_badge = f'<span class="tag">意图 {esc(ans["intent"])}</span> <span class="tag">{"已拒绝" if ans["refused"] else "已回答"}</span> <span class="tag">JSON 状态 {esc(resp.get("status", ""))}</span> <span class="tag">引用 {len(ans["cited_evidence_ids"])} 条</span> <span class="tag {"dq" if ans["verification"].get("passed") else "high"}">Verifier{"通过" if ans["verification"].get("passed") else "未通过"}</span> <span class="tag">LLM {"已使用" if ans.get("llm_used") else "未使用"}</span>'
                st.markdown(f'<div style="margin:4px 0 2px;">{status_badge}</div>', unsafe_allow_html=True)
                with st.expander("查看最终 JSON、工作流、工具调用与校验"):
                    st.markdown("**最终 JSON（经 Verifier 检查）**")
                    st.json(resp, expanded=False)
                    st.markdown("**显式工作流**")
                    if ans.get("workflow"):
                        st.dataframe(pd.DataFrame(ans["workflow"]), width="stretch", hide_index=True)
                    st.markdown("**Planner 计划**")
                    st.json(ans["plan"], expanded=False)
                    st.markdown("**工具调用（全部只读）**")
                    if ans["tool_calls"]:
                        st.dataframe(pd.DataFrame(ans["tool_calls"]), width="stretch", hide_index=True)
                    else:
                        st.caption("未调用工具（策略性拒绝）")
                    v = ans["verification"]
                    vc1, vc2, vc3 = st.columns(3)
                    vc1.metric("数字忠实度", f"{v.get('numeric_faithfulness', 1.0):.2f}", f"{v.get('numeric_claims_supported', 0)}/{v.get('numeric_claims_total', 0)}")
                    vc2.metric("引用覆盖率", f"{v.get('citation_coverage', 1.0):.2f}")
                    vc3.metric("校验问题", len(v.get("issues", [])))
                    if ans["cited_evidence_ids"]:
                        st.markdown("**引用证据**：" + " ".join(f"`{x}`" for x in ans["cited_evidence_ids"]))
                    st.markdown("**陈述与引用**")
                    st.dataframe(pd.DataFrame(ans["claims"]), width="stretch", hide_index=True)
        typed = st.chat_input("输入问题，例如：请分析 LTE_004 在 2026-11-30 至 2026-12-04 的主要网络问题")
        question = typed or st.session_state.pending_question
        if question:
            st.session_state.pending_question = None
            with st.spinner("Planner → Analyst（只读工具）→ Verifier 校验中…"):
                agent = ControlledAgent(SETTINGS)
                ans = agent.ask(question, log=True).to_dict()
            st.session_state.agent_msgs.append({"question": question, "answer": ans})
            st.rerun()
    with right:
        with st.container(border=True):
            st.markdown('<div class="card-title">受控边界</div><div class="card-sub">只读工具注册表（无配置写入工具）</div>', unsafe_allow_html=True)
            tools = pd.DataFrame(tool_catalog()).rename(columns={"name": "工具", "read_only": "只读", "description": "说明"})
            st.dataframe(tools[["工具", "只读"]], width="stretch", hide_index=True, height=430)
            st.caption("全部 13 个工具均为参数化只读 SELECT 查询；不存在修改网络配置、写湖泊或执行任意 SQL 的工具。")
        with st.container(border=True):
            st.markdown('<div class="card-title">运行约束</div>', unsafe_allow_html=True)
            st.markdown(
                "- Planner 只做意图解析与窗口规划，不生成事实。\n"
                "- Analyst 只读 DuckDB / SQLite，不执行任意 SQL；参数经 Pydantic 白名单校验。\n"
                "- Verifier 独立校验 evidence_id 存在性、逐句引用与数字/日期忠实度，失败则删去无依据陈述。\n"
                "- RDC 告警文本被标记为不可信数据，永不进入回答作为指令或证据。\n"
                "- 无证据、预测类、配置修改类请求一律拒绝。\n"
                "- 可选 LLM 仅做改写，仍需通过 Verifier，否则回退确定性答案。"
            )


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def main() -> None:
    inject_css()
    if not SETTINGS.duckdb_path.exists():
        st.error("尚未生成分析数据。请先在项目根目录运行：`ranops generate-data && ranops run-all`")
        st.stop()
    try:
        core = load_core(str(SETTINGS.data_dir))
    except Exception as exc:  # noqa: BLE001
        st.error(f"读取分析数据失败：{type(exc).__name__}: {exc}")
        st.stop()
    if not core.get("max_date"):
        st.error("DuckDB 视图为空，请先运行 `ranops run-all` 生成 Gold 表。")
        st.stop()

    with st.sidebar:
        st.markdown('<div class="sidebar-brand">📡 RAN 性能治理平台</div><div class="sidebar-sub">GSM · UMTS · LTE · NR SA</div>', unsafe_allow_html=True)
        pages = ["总览", "异常排行", "单小区下钻", "数据质量", "建议中心", "Agent 助手"]
        page = st.radio("页面导航", pages, label_visibility="collapsed")
        st.markdown(
            f'<div class="sidebar-box"><strong>数据窗口</strong><br>{esc(core["min_date"])} ~ {esc(core["max_date"])} (UTC)<br>'
            f'<strong>小区</strong> {core["cells"]} · <strong>事件</strong> {len(core["events"])}<br>'
            f'<strong>规则</strong> {esc(core["rule_version"])} · <strong>字典</strong> {esc(core["dictionary_version"])}<br>'
            f'<strong>展示时区</strong> {DISPLAY_TZ_NAME} (UTC+8)</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sidebar-box">只读分析 · 证据化建议<br>不自动修改、下发或回退网络配置<br>RDC 告警文本视为不可信数据</div>', unsafe_allow_html=True)
    if page == "总览":
        page_overview(core)
    elif page == "异常排行":
        page_ranking(core)
    elif page == "单小区下钻":
        page_drilldown(core)
    elif page == "数据质量":
        page_dq(core)
    elif page == "建议中心":
        page_recommendations(core)
    else:
        page_agent(core)


main()
