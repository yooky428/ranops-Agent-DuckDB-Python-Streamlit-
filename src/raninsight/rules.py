"""规则引擎：从异常证据生成“问题类型 + 可能原因 + 优化建议 + 验证/回滚”，并按风险对小区排行。"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from raninsight.config import RULE_VERSION

RULE_CATALOG: dict[str, dict[str, Any]] = {
    "R-OUT-001": {
        "name": "小区退服/业务中断", "priority": 1, "weight": 96, "issue_type": "outage",
        "possible_cause": "疑似小区退服或传输/供电/硬件故障（吞吐量接近零并伴随“小区退服”告警）",
        "advice": "立即核查站点供电、传输链路与基站硬件状态，确认退服原因并恢复业务；恢复后复核邻区覆盖补盲需求。",
        "actions": [
            "查看站点供电、传输与基站硬件告警，确认退服范围与开始时间",
            "恢复业务后检查小区状态、邻区关系与切换指标是否正常",
            "若退服期间覆盖空洞明显，评估临时补盲或参数补偿方案",
        ],
        "validation": "恢复后连续 3 天对比该小区吞吐量、用户数、掉话率与告警数量，确认恢复到退服前 7 日基线水平。",
        "rollback": "若临时参数补偿影响邻区，回退至变更前配置并恢复原邻区关系。",
    },
    "R-CFG-001": {
        "name": "配置变更回归", "priority": 2, "weight": 86, "issue_type": "config_regression",
        "possible_cause": "疑似发射功率或天线倾角变更后覆盖/质量回归（配置偏离常态且伴随 RSRP、SINR、吞吐量下降）",
        "advice": "复核变更审批与工参记录，评估将发射功率/天线倾角回退至变更前基线，或重新优化覆盖与干扰平衡。",
        "actions": [
            "核对近期发射功率、天线倾角工参变更记录与生效时间",
            "在低话务时段小范围回退倾角/功率，观察 RSRP、SINR 与吞吐量",
            "若为覆盖优化目标，重新计算倾角并评估邻区干扰",
        ],
        "validation": "调整后连续 3 天同时段对比 RSRP、SINR、吞吐量与切换成功率，确认回到变更前 7 日基线区间。",
        "rollback": "变更前备份现网工参；若指标未改善或邻区干扰升高，立即恢复原倾角与发射功率。",
    },
    "R-NBR-001": {
        "name": "邻区配置/切换异常", "priority": 3, "weight": 80, "issue_type": "neighbor_issue",
        "possible_cause": "疑似邻区漏配、错配或切换参数异常导致切换成功率下降、掉话率升高",
        "advice": "核查邻区表与切换参数，补充或删除异常邻区，必要时优化切换门限与迟滞；同步复核 RDC “邻区异常”告警。",
        "actions": [
            "比对现场邻区表与 CM 邻区配置，排查漏配、错配及越区覆盖",
            "检查切换门限、迟滞与时间触发参数",
            "调整后观察切换成功率与掉话率",
        ],
        "validation": "调整后连续 3 天对比切换成功率、掉话率与该小区话务量，确认切换成功率恢复至前 7 日基线附近。",
        "rollback": "邻区与切换参数调整前导出配置备份；若出现切换失败或掉话升高，回退至原配置。",
    },
    "R-INTF-001": {
        "name": "干扰/质量问题", "priority": 4, "weight": 78, "issue_type": "interference",
        "possible_cause": "疑似干扰或无线质量问题（SINR 相对基线显著下降，伴随 PRB 偏高/吞吐量下降）",
        "advice": "排查同频/邻频干扰源与上行干扰，必要时调整天线倾角/方位角、功率或频点，并结合 PRB 情况评估是否需要扩容。",
        "actions": [
            "核查干扰升高告警、邻区重叠覆盖与外部干扰源",
            "评估调整天线倾角/方位角或发射功率以降低干扰",
            "若 PRB 同时偏高，评估载波扩容或负载均衡",
        ],
        "validation": "调整后连续 3 天同时段对比 SINR、PRB 利用率与吞吐量，确认 SINR 回升且吞吐量改善。",
        "rollback": "天馈/功率调整前保留原参数；若干扰未改善或覆盖下降，回退至原配置。",
    },
    "R-CAP-001": {
        "name": "容量/高负荷问题", "priority": 5, "weight": 76, "issue_type": "congestion",
        "possible_cause": "疑似容量瓶颈（PRB 利用率相对基线升高、吞吐量下降、用户数/话务量升高）",
        "advice": "评估载波扩容、载波聚合或负荷均衡，并在低话务时段结合覆盖需求调整天线倾角/功率以缓解高负荷。",
        "actions": [
            "核查高负荷告警与小时级 PRB 峰值，确认容量受限时段",
            "评估扩容/新增载波、开启载波聚合或相邻小区负荷均衡",
            "必要时调整倾角/功率做覆盖收缩或话务分担，并观察邻区影响",
        ],
        "validation": "扩容或调整后连续 3 天同时段对比 PRB 利用率、吞吐量、用户数与掉话率，确认 PRB 回落且吞吐量恢复。",
        "rollback": "参数调整前备份配置；若邻区负荷升高或覆盖下降，回退倾角/功率并重新做负荷均衡。",
    },
    "R-COV-001": {
        "name": "弱覆盖问题", "priority": 6, "weight": 70, "issue_type": "weak_coverage",
        "possible_cause": "疑似弱覆盖或覆盖收缩（RSRP 相对基线显著下降，吞吐量与用户数下降）",
        "advice": "核查弱覆盖区域与站点工参，评估增大发射功率、减小下倾角或补充覆盖站点，并复核邻区覆盖衔接。",
        "actions": [
            "核查该小区 RSRP 地图/告警与站点天馈工参",
            "评估适当减小下倾角或提高发射功率以增强覆盖",
            "若站点覆盖能力不足，评估新增站点或室分补盲",
        ],
        "validation": "调整后连续 3 天同时段对比 RSRP、SINR、吞吐量与用户数，确认 RSRP 恢复至前 7 日基线附近。",
        "rollback": "调整前记录原倾角/功率；若引入越区干扰或邻区切换异常，回退至原工参。",
    },
}
RULE_PRIORITY = sorted(RULE_CATALOG, key=lambda rid: RULE_CATALOG[rid]["priority"])
RULE_IDS = RULE_PRIORITY


def _fmt_num(x: float, nd: int = 1) -> str:
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "N/A"
    return f"{x:,.{nd}f}"


def _pct(cur: float, base: float, nd: int = 1) -> str:
    if base is None or np.isnan(base) or base == 0 or np.isnan(cur):
        return "N/A"
    return f"{((cur - base) / abs(base)) * 100:+.{nd}f}%"


def _mean(rows: pd.DataFrame, col: str) -> float:
    v = rows[col].astype(float).mean()
    return float(v) if pd.notna(v) else float("nan")


def _evaluate_daily_conditions(trend: pd.DataFrame) -> pd.DataFrame:
    """输入按 cell_id/date 排序的小区日趋势，输出每行命中的最高优先级规则。"""
    df = trend.sort_values(["cell_id", "date"]).reset_index(drop=True).copy()
    has_base = df["base_throughput_kbps"].notna() & df["base_rsrp_dbm"].notna() & df["base_sinr_db"].notna() & df["base_ho_success_rate"].notna() & df["base_prb_utilization"].notna()
    thpt = df["throughput_kbps"]
    base_thpt = df["base_throughput_kbps"]
    prb = df["prb_utilization"]
    base_prb = df["base_prb_utilization"]
    rsrp = df["rsrp_dbm"]
    base_rsrp = df["base_rsrp_dbm"]
    sinr = df["sinr_db"]
    base_sinr = df["base_sinr_db"]
    ho = df["ho_success_rate"]
    base_ho = df["base_ho_success_rate"]
    users = df["users"]
    base_users = df["base_users"]
    alarms = df["alarm_types"].fillna("")

    # 小区常态工参（中位数）用于识别持续数日的配置偏离
    med_tilt = df.groupby("cell_id")["tilt_deg"].transform("median")
    med_power = df.groupby("cell_id")["tx_power_dbm"].transform("median")
    cfg_changed = ((df["tilt_deg"] - med_tilt).abs() >= 3.0) | ((df["tx_power_dbm"] - med_power) <= -3.0) | ((df["tx_power_dbm"] - med_power).abs() >= 3.0)
    cfg_degraded = (rsrp < base_rsrp - 4.0) | (thpt < 0.85 * base_thpt) | (sinr < base_sinr - 1.5)

    conds: dict[str, pd.Series] = {
        "R-OUT-001": alarms.str.contains("小区退服", regex=False) | (has_base & ((thpt < 0.10 * base_thpt) | (users < 0.10 * base_users))),
        "R-CFG-001": has_base & cfg_changed & cfg_degraded,
        "R-NBR-001": has_base & (ho < base_ho - 0.05),
        "R-INTF-001": has_base & (sinr < base_sinr - 4.0),
        "R-CAP-001": has_base & ((prb - base_prb >= 0.08) & ((thpt < 0.85 * base_thpt) | (users > 1.25 * base_users))),
        "R-COV-001": has_base & (rsrp < base_rsrp - 5.0),
    }
    labels: list[str] = []
    matched = {rid: conds[rid].fillna(False).to_numpy(dtype=bool) for rid in RULE_PRIORITY}
    for i in range(len(df)):
        hit = ""
        for rid in RULE_PRIORITY:
            if matched[rid][i]:
                hit = rid
                break
        labels.append(hit)
    df["_rule_id"] = labels
    return df


def _build_evidence(rule_id: str, ep: pd.DataFrame, med_tilt: float, med_power: float) -> tuple[str, str, bool]:
    days = len(ep)
    start, end = ep["date"].iloc[0], ep["date"].iloc[-1]
    parts: list[str] = [f"{start}~{end} 共 {days} 天"]
    alarm_types: list[str] = []
    for s in ep["alarm_types"].fillna(""):
        alarm_types.extend([x for x in str(s).split(";") if x])
    alarm_set = sorted(set(alarm_types))
    alarm_count = int(ep["alarm_count"].sum())
    corroborated = False

    if rule_id == "R-OUT-001":
        thpt, bthpt = _mean(ep, "throughput_kbps"), _mean(ep, "base_throughput_kbps")
        users, busers = _mean(ep, "users"), _mean(ep, "base_users")
        parts.append(f"日均吞吐量 {_fmt_num(thpt)} kbps（基线 {_fmt_num(bthpt)} kbps，{_pct(thpt, bthpt)}）")
        parts.append(f"日均用户数 {_fmt_num(users)}（基线 {_fmt_num(busers)}，{_pct(users, busers)}）")
        corroborated = "小区退服" in alarm_set
    elif rule_id == "R-CFG-001":
        tilt, power = float(ep["tilt_deg"].median()), float(ep["tx_power_dbm"].median())
        rsrp, brsrp = _mean(ep, "rsrp_dbm"), _mean(ep, "base_rsrp_dbm")
        thpt, bthpt = _mean(ep, "throughput_kbps"), _mean(ep, "base_throughput_kbps")
        sinr, bsinr = _mean(ep, "sinr_db"), _mean(ep, "base_sinr_db")
        parts.append(f"天线倾角 {tilt:.1f}°（常态 {med_tilt:.1f}°），发射功率 {power:.1f} dBm（常态 {med_power:.1f} dBm）")
        parts.append(f"日均 RSRP {_fmt_num(rsrp)} dBm（基线 {_fmt_num(brsrp)} dBm，{_pct(rsrp, brsrp)}）")
        parts.append(f"日均 SINR {_fmt_num(sinr)} dB（基线 {_fmt_num(bsinr)} dB），吞吐量 {_fmt_num(thpt)} kbps（基线 {_fmt_num(bthpt)} kbps，{_pct(thpt, bthpt)}）")
        corroborated = "链路劣化" in alarm_set
    elif rule_id == "R-NBR-001":
        ho, bho = _mean(ep, "ho_success_rate"), _mean(ep, "base_ho_success_rate")
        drop, bdrop = _mean(ep, "drop_rate"), _mean(ep, "base_drop_rate")
        parts.append(f"日均切换成功率 {ho * 100:.2f}%（基线 {bho * 100:.2f}%，{_pct(ho, bho)}）")
        parts.append(f"日均掉话率 {drop * 100:.2f}%（基线 {bdrop * 100:.2f}%）")
        corroborated = "邻区异常" in alarm_set
    elif rule_id == "R-INTF-001":
        sinr, bsinr = _mean(ep, "sinr_db"), _mean(ep, "base_sinr_db")
        prb, bprb = _mean(ep, "prb_utilization"), _mean(ep, "base_prb_utilization")
        thpt, bthpt = _mean(ep, "throughput_kbps"), _mean(ep, "base_throughput_kbps")
        parts.append(f"日均 SINR {_fmt_num(sinr)} dB（基线 {_fmt_num(bsinr)} dB，{sinr - bsinr:+.1f} dB）")
        parts.append(f"日均 PRB 利用率 {prb * 100:.1f}%（基线 {bprb * 100:.1f}%）")
        parts.append(f"日均吞吐量 {_fmt_num(thpt)} kbps（基线 {_fmt_num(bthpt)} kbps，{_pct(thpt, bthpt)}）")
        corroborated = "干扰升高" in alarm_set
    elif rule_id == "R-CAP-001":
        prb, bprb = _mean(ep, "prb_utilization"), _mean(ep, "base_prb_utilization")
        thpt, bthpt = _mean(ep, "throughput_kbps"), _mean(ep, "base_throughput_kbps")
        users, busers = _mean(ep, "users"), _mean(ep, "base_users")
        traffic, btraffic = _mean(ep, "traffic_mb"), _mean(ep, "base_traffic_mb")
        parts.append(f"日均 PRB 利用率 {prb * 100:.1f}%（基线 {bprb * 100:.1f}%，{((prb - bprb) * 100):+.1f}pp）")
        parts.append(f"日均吞吐量 {_fmt_num(thpt)} kbps（基线 {_fmt_num(bthpt)} kbps，{_pct(thpt, bthpt)}）")
        parts.append(f"日均用户数 {_fmt_num(users)}（基线 {_fmt_num(busers)}，{_pct(users, busers)}），话务量 {_fmt_num(traffic)} MB（{_pct(traffic, btraffic)}）")
        corroborated = "高负荷" in alarm_set
    elif rule_id == "R-COV-001":
        rsrp, brsrp = _mean(ep, "rsrp_dbm"), _mean(ep, "base_rsrp_dbm")
        thpt, bthpt = _mean(ep, "throughput_kbps"), _mean(ep, "base_throughput_kbps")
        sinr, bsinr = _mean(ep, "sinr_db"), _mean(ep, "base_sinr_db")
        parts.append(f"日均 RSRP {_fmt_num(rsrp)} dBm（基线 {_fmt_num(brsrp)} dBm，{rsrp - brsrp:+.1f} dB）")
        parts.append(f"日均 SINR {_fmt_num(sinr)} dB（基线 {_fmt_num(bsinr)} dB）")
        parts.append(f"日均吞吐量 {_fmt_num(thpt)} kbps（基线 {_fmt_num(bthpt)} kbps，{_pct(thpt, bthpt)}）")
    if alarm_count > 0:
        parts.append(f"RDC 告警 {alarm_count} 条（{('、'.join(alarm_set)) if alarm_set else '无类型'}）")
    return "；".join(parts), "、".join(alarm_set), corroborated


def generate_advice(trend: pd.DataFrame, report_date: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    df = _evaluate_daily_conditions(trend)
    med_tilt = df.groupby("cell_id")["tilt_deg"].transform("median")
    med_power = df.groupby("cell_id")["tx_power_dbm"].transform("median")
    df["_med_tilt"] = med_tilt
    df["_med_power"] = med_power
    report_ts = pd.Timestamp(report_date)
    cases: list[dict[str, Any]] = []

    for cell_id, grp in df.groupby("cell_id", sort=True):
        grp = grp.reset_index(drop=True)
        labels = grp["_rule_id"].tolist()
        i = 0
        while i < len(grp):
            rid = labels[i]
            if not rid:
                i += 1
                continue
            j = i
            while j + 1 < len(grp) and labels[j + 1] == rid:
                j += 1
            ep = grp.iloc[i : j + 1]
            days = len(ep)
            start, end = str(ep["date"].iloc[0]), str(ep["date"].iloc[-1])
            cat = RULE_CATALOG[rid]
            ev, alarm_str, corroborated = _build_evidence(
                rid, ep, float(ep["_med_tilt"].iloc[0]), float(ep["_med_power"].iloc[0])
            )
            score = min(100.0, float(cat["weight"]) + 2.0 * min(days, 7) + (4.0 if corroborated else 0.0))
            severity = "高" if score >= 85 else ("中" if score >= 75 else "低")
            conf = 0.55 + 0.08 * min(days, 4) + (0.12 if corroborated else 0.0) + (0.05 if days >= 3 else 0.0)
            conf = round(min(0.95, conf), 2)
            conf_label = "高" if conf >= 0.8 else ("中" if conf >= 0.65 else "低")
            case_id = f"{rid}-{cell_id}-{start.replace('-', '')}"
            case = {
                "case_id": case_id, "cell_id": cell_id, "tech": str(ep["tech"].iloc[0]), "rule_id": rid,
                "rule_name": cat["name"], "issue_type": cat["issue_type"], "start_date": start, "end_date": end,
                "days": int(days), "is_active": bool(pd.Timestamp(end) >= report_ts - pd.Timedelta(days=6)),
                "avg_throughput_kbps": round(_mean(ep, "throughput_kbps"), 1),
                "base_throughput_kbps": round(_mean(ep, "base_throughput_kbps"), 1),
                "avg_prb_utilization": round(_mean(ep, "prb_utilization"), 4),
                "avg_sinr_db": round(_mean(ep, "sinr_db"), 2),
                "avg_rsrp_dbm": round(_mean(ep, "rsrp_dbm"), 2),
                "avg_drop_rate": round(_mean(ep, "drop_rate"), 5),
                "avg_ho_success_rate": round(_mean(ep, "ho_success_rate"), 5),
                "alarm_count": int(ep["alarm_count"].sum()), "alarm_types": alarm_str,
                "evidence": ev, "possible_cause": cat["possible_cause"], "advice": cat["advice"],
                "actions_json": json.dumps(cat["actions"], ensure_ascii=False),
                "validation": cat["validation"], "rollback": cat["rollback"],
                "severity": severity, "confidence": conf, "confidence_label": conf_label, "risk_score": round(score, 1),
                "rule_version": RULE_VERSION,
            }
            cases.append(case)
            i = j + 1

    case_cols = [
        "case_id", "cell_id", "tech", "rule_id", "rule_name", "issue_type", "start_date", "end_date", "days", "is_active",
        "avg_throughput_kbps", "base_throughput_kbps", "avg_prb_utilization", "avg_sinr_db", "avg_rsrp_dbm",
        "avg_drop_rate", "avg_ho_success_rate", "alarm_count", "alarm_types", "evidence", "possible_cause", "advice",
        "actions_json", "validation", "rollback", "severity", "confidence", "confidence_label", "risk_score", "rule_version",
    ]
    advice = pd.DataFrame(cases, columns=case_cols)
    if not advice.empty:
        advice = advice.sort_values(["risk_score", "end_date", "cell_id"], ascending=[False, False, True]).reset_index(drop=True)

    # 小区风险排行
    recent_start = report_ts - pd.Timedelta(days=6)
    recent_end = report_ts
    trend_dates = pd.to_datetime(df["date"])
    rows: list[dict[str, Any]] = []
    for cell_id, grp in df.groupby("cell_id", sort=True):
        grp = grp.sort_values("date")
        cell_cases = advice.loc[advice["cell_id"] == cell_id] if not advice.empty else advice
        latest = grp.iloc[-1]
        rec = grp.loc[(trend_dates[grp.index] >= recent_start) & (trend_dates[grp.index] <= recent_end)]
        if cell_cases.empty:
            risk, top_rule, top_issue, latest_case_date, case_count = 0.0, "", "", "", 0
        else:
            top = cell_cases.sort_values(["risk_score", "end_date"], ascending=[False, False]).iloc[0]
            risk = float(top["risk_score"])
            top_rule, top_issue, latest_case_date = top["rule_id"], top["issue_type"], top["end_date"]
            case_count = int(len(cell_cases))
        rows.append(
            {
                "cell_id": cell_id, "tech": str(latest["tech"]), "risk_score": round(risk, 1),
                "severity_level": "高" if risk >= 85 else ("中" if risk >= 75 else ("低" if risk > 0 else "无")),
                "top_issue": top_issue, "top_rule_id": top_rule, "case_count": case_count,
                "latest_case_date": latest_case_date,
                "anomaly_days_7d": int(rec["is_anomaly"].sum()) if len(rec) else 0,
                "imputed_hours_7d": int(rec["imputed_hours"].sum()) if len(rec) else 0,
                "alarm_count_7d": int(rec["alarm_count"].sum()) if len(rec) else 0,
                "latest_date": str(latest["date"]),
                "latest_throughput_kbps": round(float(latest["throughput_kbps"]), 1),
                "base_throughput_kbps": None if pd.isna(latest["base_throughput_kbps"]) else round(float(latest["base_throughput_kbps"]), 1),
                "throughput_dev_pct": None if pd.isna(latest["rel_dev_throughput_kbps"]) else round(float(latest["rel_dev_throughput_kbps"]) * 100, 1),
                "latest_prb_utilization": round(float(latest["prb_utilization"]), 4),
                "latest_sinr_db": round(float(latest["sinr_db"]), 2),
                "latest_rsrp_dbm": round(float(latest["rsrp_dbm"]), 2),
                "latest_drop_rate": round(float(latest["drop_rate"]), 5),
                "latest_ho_success_rate": round(float(latest["ho_success_rate"]), 5),
                "latest_users": round(float(latest["users"]), 1),
            }
        )
    ranking = pd.DataFrame(rows)
    ranking = ranking.sort_values(["risk_score", "latest_case_date", "cell_id"], ascending=[False, False, True]).reset_index(drop=True)
    ranking.insert(0, "rank", range(1, len(ranking) + 1))
    rank_cols = [
        "rank", "cell_id", "tech", "risk_score", "severity_level", "top_issue", "top_rule_id", "case_count",
        "latest_case_date", "anomaly_days_7d", "imputed_hours_7d", "alarm_count_7d", "latest_date",
        "latest_throughput_kbps", "base_throughput_kbps", "throughput_dev_pct", "latest_prb_utilization",
        "latest_sinr_db", "latest_rsrp_dbm", "latest_drop_rate", "latest_ho_success_rate", "latest_users",
    ]
    return advice, ranking[rank_cols]
