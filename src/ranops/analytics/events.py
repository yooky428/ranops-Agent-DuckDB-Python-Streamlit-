"""小时异常聚合为事件案例：同小区相邻异常小时（允许 <= gap_tolerance 小时空档）合并为一个事件。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

EVENT_COLUMNS = [
    "event_id", "cell_id", "tech", "start_ts", "end_ts", "duration_hours", "anomaly_hours", "anomaly_share",
    "anomaly_metrics", "anomaly_metric_count", "max_abs_z", "observed_hours", "imputed_hours", "gap_hours",
    "dq_flag_count", "config_changed", "neighbor_changed", "rdc_alarm_count", "severity_score", "severity_level",
    "top_category", "top_rule_id", "top_confidence", "probable_cause", "diagnosis_status", "evidence_id",
    "recommendation_id",
]
CRITICAL_METRICS = {"availability_rate", "access_success_rate", "ho_success_rate"}


def _iso(ts: pd.Timestamp) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _nonempty(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.len() > 0


def build_event_cases(
    cell_hourly: pd.DataFrame, anomaly_hourly: pd.DataFrame, dq_issues: pd.DataFrame, cfg: dict[str, Any]
) -> pd.DataFrame:
    if anomaly_hourly is None or anomaly_hourly.empty or not anomaly_hourly["is_anomaly"].any():
        return pd.DataFrame(columns=EVENT_COLUMNS)
    ev_cfg = cfg["events"]
    gap = int(ev_cfg.get("gap_tolerance_hours", 2))
    min_anom = int(ev_cfg.get("min_anomaly_hours", 2))
    min_metrics = int(ev_cfg.get("min_distinct_metrics", 1))

    an = anomaly_hourly.loc[anomaly_hourly["is_anomaly"]].copy()
    an["ts_dt"] = pd.to_datetime(an["ts_utc"], utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
    per_hour = (
        an.groupby(["cell_id", "ts_dt"], sort=True)
        .agg(
            anomaly_metrics=("metric", lambda s: ",".join(sorted(set(s)))),
            anomaly_metric_count=("metric", "nunique"),
            max_abs_z=("anomaly_score", "max"),
        )
        .reset_index()
        .sort_values(["cell_id", "ts_dt"])
        .reset_index(drop=True)
    )

    ch = cell_hourly.copy()
    if "ts_utc" in ch.columns:
        ch["ts_dt"] = pd.to_datetime(ch["ts_utc"], utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
    ch_by_cell = {cid: grp.sort_values("ts_dt") for cid, grp in ch.groupby("cell_id", sort=False)}
    dq = dq_issues.copy() if dq_issues is not None and not dq_issues.empty else pd.DataFrame()
    if not dq.empty:
        dq_by_cell = {cid: grp for cid, grp in dq.groupby("cell_id", sort=False)}
    else:
        dq_by_cell = {}

    rows: list[dict[str, Any]] = []
    max_gap = pd.Timedelta(hours=gap + 1)
    for cid, grp in per_hour.groupby("cell_id", sort=True):
        times = grp["ts_dt"].tolist()
        episodes: list[list[int]] = []
        cur = [0]
        for k in range(1, len(times)):
            if times[k] - times[cur[-1]] <= max_gap:
                cur.append(k)
            else:
                episodes.append(cur)
                cur = [k]
        episodes.append(cur)

        cell_win_src = ch_by_cell.get(cid)
        for ep in episodes:
            sub = grp.iloc[ep]
            n_anom = len(sub)
            metric_count = int(sub["anomaly_metric_count"].iloc[0]) if n_anom == 1 else int(an.loc[
                (an["cell_id"] == cid) & (an["ts_dt"].isin(sub["ts_dt"])), "metric"
            ].nunique())
            if n_anom < min_anom or metric_count < min_metrics:
                continue
            start = pd.Timestamp(times[ep[0]])
            last = pd.Timestamp(times[ep[-1]])
            end_excl = last + pd.Timedelta(hours=1)
            duration = int((last - start).total_seconds() // 3600) + 1
            metrics_set: set[str] = set()
            for m in sub["anomaly_metrics"]:
                metrics_set.update(str(m).split(","))
            metrics_sorted = sorted(m for m in metrics_set if m)
            tech = str(sub["cell_id"].iloc[0])
            tech_series = an.loc[(an["cell_id"] == cid) & (an["ts_dt"] == start), "tech"]
            tech = str(tech_series.iloc[0]) if len(tech_series) else ""

            observed_hours = duration
            imputed_hours = 0
            gap_hours = 0
            config_changed = False
            neighbor_changed = False
            rdc_count = 0
            if cell_win_src is not None and not cell_win_src.empty:
                win = cell_win_src[(cell_win_src["ts_dt"] >= start) & (cell_win_src["ts_dt"] < end_excl)]
                imputed_hours = int(win["is_imputed_any"].fillna(False).astype(bool).sum()) if "is_imputed_any" in win else 0
                gap_hours = int(win["has_unfilled_gap"].fillna(False).astype(bool).sum()) if "has_unfilled_gap" in win else 0
                observed_hours = max(duration - imputed_hours - gap_hours, 0)
                if "cm_prev_config_hash" in win.columns and "cm_config_hash" in win.columns:
                    config_changed = bool(
                        (_nonempty(win["cm_prev_config_hash"]) & (win["cm_prev_config_hash"].fillna("") != win["cm_config_hash"].fillna(""))).any()
                    )
                if "neighbor_removed" in win.columns and "neighbor_added" in win.columns:
                    neighbor_changed = bool((_nonempty(win["neighbor_removed"]) | _nonempty(win["neighbor_added"])).any())
                if "alarm_total_cnt" in win.columns:
                    rdc_count = int(win["alarm_total_cnt"].fillna(0).sum())

            start_date = start.strftime("%Y-%m-%d")
            last_date = last.strftime("%Y-%m-%d")
            dq_count = 0
            if cid in dq_by_cell:
                dgc = dq_by_cell[cid]
                dq_count = int(((dgc["date"] >= start_date) & (dgc["date"] <= last_date)).sum())

            anomaly_share = round(n_anom / duration, 4)
            max_z = float(sub["max_abs_z"].max())
            critical = bool(CRITICAL_METRICS & metrics_set)
            severity = 6.0 * math.log2(1 + n_anom) + 25.0 * anomaly_share + 2.0 * min(max_z, 10.0) + (10.0 if critical else 0.0)
            severity = round(min(100.0, severity), 1)
            level = "高" if severity >= 75 else ("中" if severity >= 50 else "低")
            event_id = f"EVT-{cid}-{start.strftime('%Y%m%dT%H%M')}"
            rows.append(
                {
                    "event_id": event_id,
                    "cell_id": cid,
                    "tech": tech,
                    "start_ts": _iso(start),
                    "end_ts": _iso(end_excl),
                    "duration_hours": duration,
                    "anomaly_hours": n_anom,
                    "anomaly_share": anomaly_share,
                    "anomaly_metrics": ",".join(metrics_sorted),
                    "anomaly_metric_count": len(metrics_sorted),
                    "max_abs_z": round(max_z, 4),
                    "observed_hours": observed_hours,
                    "imputed_hours": imputed_hours,
                    "gap_hours": gap_hours,
                    "dq_flag_count": dq_count,
                    "config_changed": config_changed,
                    "neighbor_changed": neighbor_changed,
                    "rdc_alarm_count": rdc_count,
                    "severity_score": severity,
                    "severity_level": level,
                    "top_category": "",
                    "top_rule_id": "",
                    "top_confidence": np.nan,
                    "probable_cause": "",
                    "diagnosis_status": "unclassified",
                    "evidence_id": "",
                    "recommendation_id": "",
                }
            )
    if not rows:
        return pd.DataFrame(columns=EVENT_COLUMNS)
    out = pd.DataFrame(rows)[EVENT_COLUMNS]
    return out.sort_values(["start_ts", "cell_id", "event_id"]).reset_index(drop=True)
