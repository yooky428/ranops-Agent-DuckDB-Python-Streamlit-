"""RanInsight Streamlit Dashboard：总览 / 7 日趋势 / 异常小区排行 / 单小区下钻 / 数据质量 / 优化建议 / 数据字典。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from raninsight.config import PM_METRICS, RULE_VERSION, Settings  # noqa: E402

SETTINGS = Settings(root=ROOT)
PROCESSED = SETTINGS.processed_dir
TECH_COLORS = {"LTE": "#2563eb", "NR": "#7c3aed", "GSM": "#059669"}
TECH_BG = {"LTE": "#eff6ff", "NR": "#f5f3ff", "GSM": "#ecfdf5"}
METRIC_LABELS = {
    "throughput_kbps": "吞吐量 (kbps)", "prb_utilization": "PRB 利用率", "rsrp_dbm": "RSRP (dBm)",
    "sinr_db": "SINR (dB)", "drop_rate": "掉话率", "ho_success_rate": "切换成功率",
    "users": "用户数 (户)", "traffic_mb": "话务量 (MB)",
}
RULE_LABELS = {
    "R-OUT-001": "退服/中断", "R-CFG-001": "配置回归", "R-NBR-001": "邻区异常",
    "R-INTF-001": "干扰/质量", "R-CAP-001": "容量/高负荷", "R-COV-001": "弱覆盖",
}

st.set_page_config(page_title="RanInsight · 无线网络性能分析", page_icon="📡", layout="wide")

st.markdown(
    """
<style>
.block-container{padding-top:1.6rem;padding-bottom:2rem;max-width:1380px}
.hero{background:linear-gradient(115deg,#0f172a 0%,#134e4a 100%);color:#fff;border-radius:16px;padding:20px 24px;margin-bottom:16px}
.hero h1{margin:0 0 4px;font-size:25px;letter-spacing:.2px}
.hero p{margin:0;color:#cbd5e1;font-size:13px}
.kpi-grid{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin:6px 0 14px}
.kpi{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:12px 15px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
.kpi .label{font-size:12px;color:#64748b}.kpi .value{font-size:24px;font-weight:700;color:#0f172a;line-height:1.3}
.kpi .sub{font-size:11.5px;color:#94a3b8}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600;margin-right:4px}
.pill.high{background:#fee2e2;color:#991b1b}.pill.mid{background:#ffedd5;color:#9a3412}.pill.low{background:#dcfce7;color:#166534}.pill.info{background:#e0f2fe;color:#075985}
.case-card{border:1px solid #e2e8f0;border-left:4px solid #0f766e;border-radius:10px;padding:12px 15px;margin-bottom:10px;background:#fff}
.case-card h4{margin:0 0 6px;font-size:15px}.case-card .meta{color:#64748b;font-size:12px;margin-bottom:6px}
.case-card .row{font-size:13px;margin:3px 0}.case-card .row b{color:#334155}
[data-testid="stMetricValue"]{font-size:22px}
</style>
""",
    unsafe_allow_html=True,
)


@st.cache_data(show_spinner=False)
def load_data(root: str) -> dict[str, pd.DataFrame]:
    p = Path(root) / "data" / "processed"

    def rp(name: str) -> pd.DataFrame:
        path = p / f"{name}.parquet"
        return pd.read_parquet(path) if path.exists() else pd.DataFrame()

    names = ["cells", "pm_hourly", "cm_config", "rdc_alarms", "etl_audit", "dq_issues", "daily_cell_kpi", "tech_daily_kpi", "tech_hour_profile", "cell_daily_trend", "optimization_advice", "cell_ranking"]
    return {n: rp(n) for n in names}


@st.cache_data(show_spinner=False)
def load_dictionary(db_path: str) -> pd.DataFrame:
    if not Path(db_path).exists():
        return pd.DataFrame()
    with sqlite3.connect(db_path) as conn:
        try:
            return pd.read_sql_query("SELECT field, dataset, kpi, data_type, unit, canonical_field, canonical_unit, valid_range, formula, missing_policy, description, version FROM data_dictionary", conn)
        except Exception:
            return pd.DataFrame()


def style_fig(fig: go.Figure, height: int = 340, legend: bool = True) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=10, r=10, t=40, b=10), paper_bgcolor="white", plot_bgcolor="white",
        font=dict(family="Noto Sans SC, PingFang SC, Microsoft YaHei, sans-serif", size=12, color="#334155"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title=None) if legend else dict(),
        hoverlabel=dict(bgcolor="white", font_size=12),
    )
    fig.update_xaxes(showgrid=False, linecolor="#e2e8f0")
    fig.update_yaxes(gridcolor="#eef2f7", zeroline=False, linecolor="#e2e8f0")
    return fig


def pct(x: float, nd: int = 2) -> str:
    if x is None or pd.isna(x):
        return "N/A"
    return f"{float(x) * 100:.{nd}f}%"


def kpi_cards(items: list[tuple[str, str, str]]) -> None:
    html = "<div class='kpi-grid'>" + "".join(
        f"<div class='kpi'><div class='label'>{label}</div><div class='value'>{value}</div><div class='sub'>{sub}</div></div>"
        for label, value, sub in items
    ) + "</div>"
    st.markdown(html, unsafe_allow_html=True)


data = load_data(str(ROOT))
missing = [k for k, v in data.items() if v.empty]
if missing:
    st.error(f"缺少分析结果：{', '.join(missing)}。请先在项目根目录执行：`python -m raninsight.cli generate-data && python -m raninsight.cli run`")
    st.stop()

cells, pm = data["cells"], data["pm_hourly"]
daily, tech_daily = data["daily_cell_kpi"], data["tech_daily_kpi"]
profile, trend = data["tech_hour_profile"], data["cell_daily_trend"]
advice, ranking = data["optimization_advice"], data["cell_ranking"]
audit, dq, rdc, cm = data["etl_audit"], data["dq_issues"], data["rdc_alarms"], data["cm_config"]
manifest = SETTINGS.read_manifest()
report_date = manifest.get("report_date", daily["date"].max())

st.markdown(
    f"""
<div class="hero">
  <h1>RanInsight · 多制式无线网络性能分析</h1>
  <p>合成数据：{len(cells)} 个小区（LTE {int((cells['tech'] == 'LTE').sum())} / NR {int((cells['tech'] == 'NR').sum())} / GSM {int((cells['tech'] == 'GSM').sum())}） ·
  30 天 × 小时粒度 PM / 日快照 CM / RDC 告警 · 规则版本 {RULE_VERSION} · 报告日期 {report_date}</p>
</div>
""",
    unsafe_allow_html=True,
)

# ---------------- Sidebar ----------------
with st.sidebar:
    st.markdown("### 筛选条件")
    techs = st.multiselect("制式", ["LTE", "NR", "GSM"], default=["LTE", "NR", "GSM"])
    all_dates = sorted(daily["date"].unique().tolist())
    min_d, max_d = all_dates[0], all_dates[-1]
    default_start = (pd.Timestamp(max_d) - pd.Timedelta(days=13)).strftime("%Y-%m-%d")
    date_range = st.date_input("日期范围（趋势/下钻）", value=(pd.Timestamp(default_start).date(), pd.Timestamp(max_d).date()), min_value=pd.Timestamp(min_d).date(), max_value=pd.Timestamp(max_d).date())
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_s, end_s = date_range[0].isoformat(), date_range[1].isoformat()
    else:
        start_s, end_s = min_d, max_d
    st.caption(f"数据区间 {min_d} ~ {max_d}；排行与案例基于全量 30 天识别。")
    st.markdown("---")
    st.markdown("**规则版本** `1.0.0`  \n**基线** 前 14 日稳健中位数  \n**阈值** |z| ≥ 3 或 1.5×IQR")

tech_mask = sorted(techs) if techs else ["LTE", "NR", "GSM"]
daily_f = daily.loc[(daily["tech"].isin(tech_mask)) & (daily["date"] >= start_s) & (daily["date"] <= end_s)]
tech_daily_f = tech_daily.loc[(tech_daily["tech"].isin(tech_mask)) & (tech_daily["date"] >= start_s) & (tech_daily["date"] <= end_s)]
trend_f = trend.loc[(trend["tech"].isin(tech_mask)) & (trend["date"] >= start_s) & (trend["date"] <= end_s)]

tab_overview, tab_trend, tab_rank, tab_cell, tab_quality, tab_advice, tab_dict = st.tabs(
    ["总览", "趋势分析", "异常小区排行", "单小区下钻", "数据质量", "优化建议", "数据字典"]
)

# ---------------- Overview ----------------
with tab_overview:
    imputed_rows = int(pm["is_imputed"].sum())
    completeness = (1 - imputed_rows / max(len(pm), 1)) * 100
    high_risk = int((ranking["risk_score"] >= 85).sum())
    recent_cases = advice.loc[advice["end_date"] >= (pd.Timestamp(report_date) - pd.Timedelta(days=13)).strftime("%Y-%m-%d")]
    kpi_cards([
        ("覆盖小区", f"{len(cells)}", "LTE 20 · NR 18 · GSM 12"),
        ("数据完整率", f"{completeness:.2f}%", f"插补 {imputed_rows} 行 / {len(pm):,} 行"),
        ("异常案例", f"{len(advice)}", f"近 14 天 {len(recent_cases)} 个"),
        ("高风险小区", f"{high_risk}", "风险分 ≥ 85"),
        ("平均风险分 Top10", f"{ranking.head(10)['risk_score'].mean():.1f}", f"Top1 {ranking.iloc[0]['cell_id']} · {float(ranking.iloc[0]['risk_score']):.0f} 分"),
    ])
    c1, c2 = st.columns([1.55, 1])
    with c1:
        st.markdown("#### 各制式日吞吐量趋势（7 日滚动均值）")
        tt = tech_daily_f.copy()
        if not tt.empty:
            tt["throughput_ma7"] = tt.groupby("tech")["throughput_kbps"].transform(lambda s: s.rolling(7, min_periods=1).mean())
            fig = px.line(tt, x="date", y="throughput_ma7", color="tech", markers=True, color_discrete_map=TECH_COLORS, labels={"throughput_ma7": "吞吐量 (kbps)", "date": "日期", "tech": "制式"})
            st.plotly_chart(style_fig(fig, 330), use_container_width=True, config={"displayModeBar": False})
        else:
            st.info("当前筛选无数据")
        st.markdown("#### 各制式小时业务画像（按 Asia/Shanghai 小时）")
        hp = profile.loc[profile["tech"].isin(tech_mask)]
        fig_h = px.line(hp, x="local_hour", y="prb_utilization", color="tech", color_discrete_map=TECH_COLORS, markers=True, labels={"local_hour": "本地小时 (UTC+8)", "prb_utilization": "平均 PRB 利用率", "tech": "制式"})
        fig_h.update_yaxes(tickformat=".0%")
        st.plotly_chart(style_fig(fig_h, 300), use_container_width=True, config={"displayModeBar": False})
    with c2:
        st.markdown("#### 近 14 天重点异常案例")
        for r in recent_cases.sort_values("risk_score", ascending=False).head(6).itertuples():
            lvl = "high" if r.risk_score >= 85 else ("mid" if r.risk_score >= 75 else "low")
            st.markdown(
                f"""<div class="case-card" style="border-left-color:{'#b91c1c' if lvl == 'high' else ('#b45309' if lvl == 'mid' else '#15803d')}">
                <h4>{r.cell_id} · {r.rule_name} <span class="pill {lvl}">{r.severity}</span></h4>
                <div class="meta">{r.start_date} ~ {r.end_date}（{int(r.days)} 天） · {r.tech} · {r.rule_id} · 风险分 {float(r.risk_score):.1f}</div>
                <div class="row"><b>证据：</b>{r.evidence}</div>
                <div class="row"><b>建议：</b>{r.advice}</div>
                </div>""",
                unsafe_allow_html=True,
            )
        st.markdown("#### 制式 KPI 快照（最新日期）")
        latest = daily_f.loc[daily_f["date"] == daily_f["date"].max()].groupby("tech").agg(
            小区数=("cell_id", "nunique"), 吞吐量均值=("throughput_kbps", "mean"), PRB均值=("prb_utilization", "mean"),
            SINR均值=("sinr_db", "mean"), 掉话率均值=("drop_rate", "mean"),
        ).reset_index()
        latest["吞吐量均值"] = latest["吞吐量均值"].round(0)
        latest["PRB均值"] = latest["PRB均值"].round(3)
        latest["SINR均值"] = latest["SINR均值"].round(2)
        latest["掉话率均值"] = latest["掉话率均值"].round(4)
        st.dataframe(latest, hide_index=True, use_container_width=True)

# ---------------- Trend ----------------
with tab_trend:
    st.markdown("#### 制式级 KPI 趋势与相对基线偏离")
    metric = st.selectbox("选择 KPI", PM_METRICS, index=0, format_func=lambda m: METRIC_LABELS[m], key="trend_metric")
    c1, c2 = st.columns([1.6, 1])
    with c1:
        tt = tech_daily_f.copy()
        if not tt.empty:
            fig = px.line(tt, x="date", y=metric, color="tech", markers=True, color_discrete_map=TECH_COLORS, labels={metric: METRIC_LABELS[metric], "date": "日期", "tech": "制式"})
            if metric in {"prb_utilization", "drop_rate", "ho_success_rate"}:
                fig.update_yaxes(tickformat=".0%")
            st.plotly_chart(style_fig(fig, 360), use_container_width=True, config={"displayModeBar": False})
    with c2:
        st.markdown("##### 时段画像")
        hp = profile.loc[profile["tech"].isin(tech_mask)]
        fig_h = px.line(hp, x="local_hour", y=metric, color="tech", color_discrete_map=TECH_COLORS, markers=True, labels={"local_hour": "本地小时 (UTC+8)", metric: METRIC_LABELS[metric], "tech": "制式"})
        if metric in {"prb_utilization", "drop_rate", "ho_success_rate"}:
            fig_h.update_yaxes(tickformat=".0%")
        st.plotly_chart(style_fig(fig_h, 360), use_container_width=True, config={"displayModeBar": False})
    st.markdown("#### 异常日分布（小区 × 日期，基于 z-score / IQR）")
    if not trend_f.empty:
        anom = trend_f.loc[trend_f["is_anomaly"]].copy()
        anom["issue"] = anom["anomaly_metrics"].str.split(";").str[0].map(lambda m: METRIC_LABELS.get(m, m))
        if not anom.empty:
            top_cells = anom["cell_id"].value_counts().head(20).index.tolist()
            sub = anom.loc[anom["cell_id"].isin(top_cells)]
            fig_a = px.scatter(sub, x="date", y="cell_id", color="tech", symbol="issue", color_discrete_map=TECH_COLORS, labels={"date": "日期", "cell_id": "小区", "tech": "制式", "issue": "异常指标"}, height=440)
            fig_a.update_traces(marker=dict(size=9, line=dict(width=0.5, color="white")))
            st.plotly_chart(style_fig(fig_a, 440), use_container_width=True, config={"displayModeBar": False})
        else:
            st.info("所选窗口无统计异常")
    st.markdown("#### 制式日趋势明细")
    show_df = tech_daily_f.copy()
    if not show_df.empty:
        cols = ["date", "tech", "cells", "throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb", "alarm_count"]
        st.dataframe(show_df[cols].sort_values(["date", "tech"], ascending=[False, True]).reset_index(drop=True), hide_index=True, use_container_width=True)

# ---------------- Ranking ----------------
with tab_rank:
    st.markdown("#### 异常小区风险排行（全量 30 天，按最高风险案例得分）")
    rk = ranking.loc[ranking["tech"].isin(tech_mask)].copy()
    c1, c2 = st.columns([1.1, 1])
    with c1:
        top = rk.head(15).iloc[::-1]
        fig_r = px.bar(top, x="risk_score", y="cell_id", color="tech", orientation="h", color_discrete_map=TECH_COLORS,
                       hover_data={"top_issue": True, "severity_level": True, "latest_case_date": True, "risk_score": ":.1f"},
                       labels={"risk_score": "风险分", "cell_id": "小区", "tech": "制式"})
        fig_r.update_layout(yaxis=dict(categoryorder="total ascending"))
        st.plotly_chart(style_fig(fig_r, 460), use_container_width=True, config={"displayModeBar": False})
    with c2:
        st.markdown("##### 排行明细")
        show_rk = rk[["rank", "cell_id", "tech", "risk_score", "severity_level", "top_issue", "latest_case_date", "anomaly_days_7d", "imputed_hours_7d", "latest_throughput_kbps", "latest_prb_utilization", "latest_sinr_db"]].copy()
        show_rk["latest_prb_utilization"] = (show_rk["latest_prb_utilization"] * 100).round(1)
        show_rk.columns = ["排名", "小区", "制式", "风险分", "等级", "主要问题", "最近案例日", "近7日异常天", "近7日插补小时", "最新吞吐 kbps", "最新PRB %", "最新SINR dB"]
        st.dataframe(show_rk, hide_index=True, use_container_width=True, height=400)
    st.markdown("#### 近 14 天存在异常事件的小区")
    active_cells = rk.loc[rk["risk_score"] > 0].copy()
    fig_s = px.scatter(active_cells, x="latest_prb_utilization", y="latest_sinr_db", size="risk_score", color="top_issue", hover_name="cell_id", labels={"latest_prb_utilization": "最新 PRB 利用率", "latest_sinr_db": "最新 SINR (dB)", "top_issue": "主要问题", "risk_score": "风险分"}, height=380)
    fig_s.update_xaxes(tickformat=".0%")
    st.plotly_chart(style_fig(fig_s, 380), use_container_width=True, config={"displayModeBar": False})

# ---------------- Cell drilldown ----------------
with tab_cell:
    st.markdown("#### 单小区下钻：指标 vs 基线、告警、配置变更与优化建议")
    cell_options = ranking["cell_id"].tolist()
    cell_choice = st.selectbox("选择小区（默认按风险排行排序）", cell_options, index=0)
    cinfo = cells.loc[cells["cell_id"] == cell_choice].iloc[0]
    cell_trend_all = trend.loc[trend["cell_id"] == cell_choice].sort_values("date")
    cell_trend = cell_trend_all.loc[(cell_trend_all["date"] >= start_s) & (cell_trend_all["date"] <= end_s)]
    cell_cases = advice.loc[advice["cell_id"] == cell_choice]
    cell_cm = cm.loc[cm["cell_id"] == cell_choice].sort_values("snapshot_date")
    cell_rdc = rdc.loc[rdc["cell_id"] == cell_choice].sort_values("ts_utc", ascending=False)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("制式", cinfo["tech"])
    c2.metric("频段", cinfo["band"])
    c3.metric("区域", cinfo["region"])
    c4.metric("最新倾角", f"{float(cell_cm['tilt_deg'].iloc[-1]):.1f}°")
    c5.metric("最新发射功率", f"{float(cell_cm['tx_power_dbm'].iloc[-1]):.1f} dBm")
    st.caption(f"邻区表：{cinfo['neighbors']}")
    if not cell_cases.empty:
        for r in cell_cases.itertuples():
            lvl = "high" if r.risk_score >= 85 else ("mid" if r.risk_score >= 75 else "low")
            actions = json.loads(r.actions_json)
            st.markdown(
                f"""<div class="case-card" style="border-left-color:{'#b91c1c' if lvl == 'high' else ('#b45309' if lvl == 'mid' else '#15803d')}">
                <h4>{r.rule_name} <span class="pill {lvl}">{r.severity}</span> <span class="pill info">{r.rule_id}</span></h4>
                <div class="meta">{r.start_date} ~ {r.end_date}（{int(r.days)} 天） · 置信度 {r.confidence_label} ({float(r.confidence):.2f}) · 风险分 {float(r.risk_score):.1f}</div>
                <div class="row"><b>证据：</b>{r.evidence}</div>
                <div class="row"><b>可能原因（诊断假设）：</b>{r.possible_cause}</div>
                <div class="row"><b>建议：</b>{'；'.join(actions)}</div>
                <div class="row"><b>验证：</b>{r.validation}</div>
                <div class="row"><b>回滚：</b>{r.rollback}</div>
                </div>""",
                unsafe_allow_html=True,
            )
    else:
        st.success("该小区在 30 天内未触发规则异常案例。")
    metric_cell = st.selectbox("下钻指标", PM_METRICS, index=0, format_func=lambda m: METRIC_LABELS[m], key="cell_metric")
    if not cell_trend.empty and metric_cell in cell_trend.columns:
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=cell_trend["date"], y=cell_trend[f"ma7_{metric_cell}"], mode="lines", name="7 日滚动均值", line=dict(color="#94a3b8", width=1.6, dash="dot")))
        fig.add_trace(go.Scatter(x=cell_trend["date"], y=cell_trend[f"base_{metric_cell}"], mode="lines", name="前 14 日基线（中位数）", line=dict(color="#f59e0b", width=1.8, dash="dash")))
        fig.add_trace(go.Scatter(x=cell_trend["date"], y=cell_trend[metric_cell], mode="lines+markers", name="当日值", line=dict(color=TECH_COLORS.get(cinfo["tech"], "#0f766e"), width=2.3), marker=dict(size=4)))
        anom_pts = cell_trend.loc[cell_trend["is_anomaly"]]
        if not anom_pts.empty:
            fig.add_trace(go.Scatter(x=anom_pts["date"], y=anom_pts[metric_cell], mode="markers", name="统计异常", marker=dict(color="#dc2626", size=10, symbol="x", line=dict(width=2))))
        if metric_cell in {"prb_utilization", "drop_rate", "ho_success_rate"}:
            fig.update_yaxes(tickformat=".0%")
        fig.update_layout(xaxis_title="日期", yaxis_title=METRIC_LABELS[metric_cell])
        st.plotly_chart(style_fig(fig, 360), use_container_width=True, config={"displayModeBar": False})
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("##### 每日明细（含异常原因）")
        if not cell_trend.empty:
            show_c = cell_trend[["date", metric_cell, f"base_{metric_cell}", f"rel_dev_{metric_cell}", f"z_{metric_cell}", "is_anomaly", "anomaly_metrics", "imputed_hours", "alarm_count"]].copy()
            show_c[f"rel_dev_{metric_cell}"] = show_c[f"rel_dev_{metric_cell}"].round(3)
            show_c[f"z_{metric_cell}"] = show_c[f"z_{metric_cell}"].round(2)
            show_c.columns = ["日期", METRIC_LABELS[metric_cell], "基线", "相对偏离", "z-score", "异常", "异常指标", "插补小时", "告警数"]
            st.dataframe(show_c.sort_values("日期", ascending=False), hide_index=True, use_container_width=True, height=280)
    with c2:
        st.markdown("##### 该小区 RDC 告警")
        if not cell_rdc.empty:
            show_a = cell_rdc[["ts_utc", "alarm_type", "severity", "alarm_text"]].head(30)
            show_a.columns = ["时间 UTC", "类型", "级别", "告警文本"]
            st.dataframe(show_a, hide_index=True, use_container_width=True, height=280)
        else:
            st.info("该小区无 RDC 告警")
    st.markdown("##### CM 配置历史（发射功率 / 天线倾角）")
    if not cell_cm.empty:
        fig_cm = go.Figure()
        fig_cm.add_trace(go.Scatter(x=cell_cm["snapshot_date"], y=cell_cm["tilt_deg"], mode="lines+markers", name="天线倾角 (°)", line=dict(color="#2563eb")))
        fig_cm.add_trace(go.Scatter(x=cell_cm["snapshot_date"], y=cell_cm["tx_power_dbm"], mode="lines+markers", name="发射功率 (dBm)", line=dict(color="#059669"), yaxis="y2"))
        fig_cm.update_layout(yaxis=dict(title="倾角 (°)"), yaxis2=dict(title="功率 (dBm)", overlaying="y", side="right"))
        st.plotly_chart(style_fig(fig_cm, 280), use_container_width=True, config={"displayModeBar": False})

# ---------------- Data quality ----------------
with tab_quality:
    st.markdown("#### 数据质量与 ETL 审计")
    imputed_cols = [c for c in pm.columns if c.startswith("imputed_") and c != "imputed_metrics"]
    imp = pd.DataFrame({"指标": [c.replace("imputed_", "") for c in imputed_cols], "插补值个数": [int(pm[c].sum()) for c in imputed_cols]})
    c1, c2 = st.columns([1.25, 1])
    with c1:
        st.markdown("##### 各 ETL 步骤问题占比")
        a = audit.copy()
        a["issue_pct"] = a["issue_ratio"] * 100
        fig_a = px.bar(a, x="issue_pct", y="step", color="dataset", orientation="h", hover_data={"rows_before": True, "rows_after": True, "repaired": True, "quarantined": True, "added": True, "issues_detected": True}, labels={"issue_pct": "问题占比 (%)", "step": "步骤", "dataset": "数据集"}, color_discrete_sequence=["#0f766e", "#7c3aed", "#2563eb"])
        fig_a.update_layout(yaxis=dict(categoryorder="total ascending"))
        st.plotly_chart(style_fig(fig_a, 470), use_container_width=True, config={"displayModeBar": False})
    with c2:
        st.markdown("##### 数据质量问题类型（dq_issues）")
        dqc = dq.groupby(["issue_type", "dataset"]).size().reset_index(name="count").sort_values("count", ascending=False)
        fig_d = px.bar(dqc, x="count", y="issue_type", color="dataset", orientation="h", labels={"count": "记录数", "issue_type": "问题类型", "dataset": "数据集"}, color_discrete_sequence=["#0f766e", "#7c3aed", "#2563eb"])
        fig_d.update_layout(yaxis=dict(categoryorder="total ascending"))
        st.plotly_chart(style_fig(fig_d, 330), use_container_width=True, config={"displayModeBar": False})
        st.markdown("##### 单指标插补次数")
        fig_i = px.bar(imp, x="指标", y="插补值个数", color="指标", color_discrete_sequence=["#0f766e"])
        fig_i.update_layout(showlegend=False)
        st.plotly_chart(style_fig(fig_i, 250, legend=False), use_container_width=True, config={"displayModeBar": False})
    st.markdown("##### ETL 步骤审计明细")
    show_audit = audit[["dataset", "step", "step_order", "rows_before", "rows_after", "repaired", "quarantined", "added", "issues_detected", "issue_ratio", "duration_ms"]].copy()
    show_audit["issue_ratio"] = (show_audit["issue_ratio"] * 100).round(2)
    show_audit["duration_ms"] = show_audit["duration_ms"].round(1)
    show_audit.columns = ["数据集", "步骤", "序号", "处理前", "处理后", "修复", "隔离", "补齐", "问题数", "问题占比 %", "耗时 ms"]
    st.dataframe(show_audit, hide_index=True, use_container_width=True)
    st.markdown("##### 问题记录明细（可按数据集 / 类型 / 小区筛选）")
    f1, f2, f3 = st.columns(3)
    ds_sel = f1.multiselect("数据集", sorted(dq["dataset"].unique().tolist()), default=sorted(dq["dataset"].unique().tolist()), key="dq_ds")
    it_sel = f2.multiselect("问题类型", sorted(dq["issue_type"].unique().tolist()), default=sorted(dq["issue_type"].unique().tolist()), key="dq_it")
    cell_sel = f3.text_input("小区包含（可选）", value="", key="dq_cell")
    dq_show = dq.loc[dq["dataset"].isin(ds_sel) & dq["issue_type"].isin(it_sel)]
    if cell_sel.strip():
        dq_show = dq_show.loc[dq_show["cell_id"].str.contains(cell_sel.strip(), case=False, na=False)]
    show_dq = dq_show[["date", "dataset", "issue_type", "cell_id", "ts_utc", "column", "detail", "action", "source_file"]].head(500)
    show_dq.columns = ["日期", "数据集", "问题类型", "小区", "时间 UTC", "字段", "详情", "处理", "源文件"]
    st.dataframe(show_dq, hide_index=True, use_container_width=True, height=300)
    st.caption(f"共 {len(dq_show):,} 条问题记录（最多展示前 500 条）；隔离数据保存在 data/quarantine/，可追溯至源文件。")

# ---------------- Advice ----------------
with tab_advice:
    st.markdown("#### 规则优化建议（证据 → 可能原因 → 建议 → 验证/回滚）")
    c1, c2 = st.columns([1, 2])
    rule_sel = c1.multiselect("规则", sorted(advice["rule_id"].unique().tolist()), default=sorted(advice["rule_id"].unique().tolist()), format_func=lambda r: f"{r} · {RULE_LABELS.get(r, r)}")
    advice_show = advice.loc[advice["rule_id"].isin(rule_sel)].copy()
    with c2:
        st.caption("每个案例由日级规则命中后合并为连续时间窗；置信度综合持续天数与 RDC 告警佐证。所有原因均为待验证的诊断假设。")
    show_adv = advice_show[["case_id", "cell_id", "tech", "rule_id", "rule_name", "start_date", "end_date", "days", "risk_score", "severity", "confidence_label", "evidence"]].copy()
    show_adv.columns = ["案例 ID", "小区", "制式", "规则", "问题类型", "开始", "结束", "天数", "风险分", "等级", "置信度", "证据"]
    st.dataframe(show_adv, hide_index=True, use_container_width=True)
    for r in advice_show.itertuples():
        lvl = "high" if r.risk_score >= 85 else ("mid" if r.risk_score >= 75 else "low")
        with st.expander(f"{r.cell_id} · {r.rule_name} · {r.start_date} ~ {r.end_date} · 风险分 {float(r.risk_score):.1f}"):
            actions = json.loads(r.actions_json)
            st.markdown(f"<span class='pill {lvl}'>{r.severity}风险</span> <span class='pill info'>{r.rule_id}</span> <span class='pill low'>v{r.rule_version}</span>", unsafe_allow_html=True)
            st.markdown(f"**证据**：{r.evidence}")
            st.markdown(f"**可能原因（诊断假设）**：{r.possible_cause}")
            st.markdown("**建议动作**：\n" + "\n".join(f"- {a}" for a in actions))
            st.markdown(f"**验证步骤**：{r.validation}")
            st.markdown(f"**回滚注意事项**：{r.rollback}")
            st.caption(f"案例 ID：{r.case_id} · 置信度：{r.confidence_label}（{float(r.confidence):.2f}）")

# ---------------- Dictionary ----------------
with tab_dict:
    st.markdown("#### 数据字典（SQLite `data_dictionary` 表，来源 `config/data_dictionary.yaml`）")
    ddict = load_dictionary(str(SETTINGS.metadata_db))
    if ddict.empty:
        st.info("尚未注册数据字典，请运行流水线。")
    else:
        ddict_show = ddict[["field", "dataset", "kpi", "data_type", "unit", "canonical_field", "canonical_unit", "valid_range", "formula", "missing_policy", "description"]].copy()
        ddict_show.columns = ["字段", "来源", "对应 KPI", "类型", "单位", "规范字段", "规范单位", "合法范围", "计算公式 / 处理规则", "缺失处理", "说明"]
        st.dataframe(ddict_show, hide_index=True, use_container_width=True)
        st.caption(f"字典版本：{ddict['version'].iloc[0]} · 字段数：{len(ddict)}")
