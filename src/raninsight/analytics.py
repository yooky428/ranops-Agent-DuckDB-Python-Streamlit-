"""聚合、7 日趋势、相对基线偏离、z-score 与 IQR 异常检测。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from raninsight.config import PM_METRICS

BASELINE_WINDOW = 14
MIN_BASELINE_DAYS = 3
Z_THRESHOLD = 3.0
IQR_MULTIPLIER = 1.5

# 指标劣化方向：-1 越低越差，+1 越高越差，0 不做方向性异常判定
METRIC_DIRECTION = {
    "throughput_kbps": -1, "prb_utilization": 1, "rsrp_dbm": -1, "sinr_db": -1,
    "drop_rate": 1, "ho_success_rate": -1, "users": 0, "traffic_mb": 0,
}
ANOMALY_METRICS = [m for m, d in METRIC_DIRECTION.items() if d != 0]


def build_daily_cell_kpi(pm_hourly: pd.DataFrame, rdc: pd.DataFrame | None = None) -> pd.DataFrame:
    """按日 × 小区聚合：吞吐量按话务量加权，话务量求和，其余指标取小时均值。"""
    pm = pm_hourly.copy()
    pm["_w_thpt"] = pm["throughput_kbps"] * pm["traffic_mb"]
    grouped = pm.groupby(["date", "cell_id", "tech"], as_index=False)
    daily = grouped.agg(
        n_hours=("ts_utc", "count"),
        _w_thpt=("_w_thpt", "sum"),
        traffic_mb=("traffic_mb", "sum"),
        prb_utilization=("prb_utilization", "mean"),
        rsrp_dbm=("rsrp_dbm", "mean"),
        sinr_db=("sinr_db", "mean"),
        drop_rate=("drop_rate", "mean"),
        ho_success_rate=("ho_success_rate", "mean"),
        users=("users", "mean"),
        users_peak=("users", "max"),
        imputed_hours=("is_imputed", "sum"),
        suspicious_hours=("suspicious_flag", "sum"),
        tx_power_dbm=("tx_power_dbm", "first"),
        tilt_deg=("tilt_deg", "first"),
        neighbors=("neighbors", "first"),
        band=("band", "first"),
    )
    daily["throughput_kbps"] = np.where(daily["traffic_mb"] > 0, daily["_w_thpt"] / daily["traffic_mb"], np.nan)
    daily = daily.drop(columns=["_w_thpt"])
    daily["imputed_hours"] = daily["imputed_hours"].astype(int)
    daily["suspicious_hours"] = daily["suspicious_hours"].astype(int)

    if rdc is not None and not rdc.empty:
        alarms = (
            rdc.groupby(["date", "cell_id"], as_index=False)
            .agg(
                alarm_count=("alarm_id", "count"),
                alarm_types=("alarm_type", lambda s: ";".join(sorted(set(s)))),
                critical_alarms=("severity", lambda s: int((s == "critical").sum())),
            )
        )
        daily = daily.merge(alarms, on=["date", "cell_id"], how="left")
    else:
        daily["alarm_count"] = 0
        daily["alarm_types"] = ""
        daily["critical_alarms"] = 0
    daily["alarm_count"] = daily["alarm_count"].fillna(0).astype(int)
    daily["alarm_types"] = daily["alarm_types"].fillna("")
    daily["critical_alarms"] = daily["critical_alarms"].fillna(0).astype(int)
    cols = [
        "date", "cell_id", "tech", "n_hours", "throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db",
        "drop_rate", "ho_success_rate", "users", "users_peak", "traffic_mb", "imputed_hours", "suspicious_hours",
        "alarm_count", "alarm_types", "critical_alarms", "tx_power_dbm", "tilt_deg", "band", "neighbors",
    ]
    return daily[cols].sort_values(["date", "cell_id"]).reset_index(drop=True)


def build_tech_daily_kpi(daily_cell: pd.DataFrame) -> pd.DataFrame:
    df = daily_cell.copy()
    df["_w_thpt"] = df["throughput_kbps"] * df["traffic_mb"]
    g = df.groupby(["date", "tech"], as_index=False).agg(
        cells=("cell_id", "nunique"),
        _w_thpt=("_w_thpt", "sum"),
        traffic_mb=("traffic_mb", "sum"),
        prb_utilization=("prb_utilization", "mean"),
        rsrp_dbm=("rsrp_dbm", "mean"),
        sinr_db=("sinr_db", "mean"),
        drop_rate=("drop_rate", "mean"),
        ho_success_rate=("ho_success_rate", "mean"),
        users=("users", "sum"),
        imputed_hours=("imputed_hours", "sum"),
        suspicious_hours=("suspicious_hours", "sum"),
        alarm_count=("alarm_count", "sum"),
    )
    g["throughput_kbps"] = np.where(g["traffic_mb"] > 0, g["_w_thpt"] / g["traffic_mb"], np.nan)
    g = g.drop(columns=["_w_thpt"])
    cols = [
        "date", "tech", "cells", "throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate",
        "ho_success_rate", "users", "traffic_mb", "imputed_hours", "suspicious_hours", "alarm_count",
    ]
    return g[cols].sort_values(["date", "tech"]).reset_index(drop=True)


def build_tech_hour_profile(pm_hourly: pd.DataFrame) -> pd.DataFrame:
    pm = pm_hourly.copy()
    pm["_w_thpt"] = pm["throughput_kbps"] * pm["traffic_mb"]
    g = pm.groupby(["tech", "local_hour"], as_index=False).agg(
        observations=("ts_utc", "count"),
        _w_thpt=("_w_thpt", "sum"),
        _w_sum=("traffic_mb", "sum"),
        prb_utilization=("prb_utilization", "mean"),
        rsrp_dbm=("rsrp_dbm", "mean"),
        sinr_db=("sinr_db", "mean"),
        drop_rate=("drop_rate", "mean"),
        ho_success_rate=("ho_success_rate", "mean"),
        users=("users", "mean"),
        traffic_mb=("traffic_mb", "mean"),
    )
    g["throughput_kbps"] = np.where(g["_w_sum"] > 0, g["_w_thpt"] / g["_w_sum"], np.nan)
    g = g.drop(columns=["_w_thpt", "_w_sum"])
    cols = [
        "tech", "local_hour", "observations", "throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db",
        "drop_rate", "ho_success_rate", "users", "traffic_mb",
    ]
    return g[cols].sort_values(["tech", "local_hour"]).reset_index(drop=True)


def build_cell_daily_trend(daily_cell: pd.DataFrame) -> pd.DataFrame:
    """按小区计算 7 日滚动均值与“前 14 日稳健基线”（shift(1) 严格剔除当日及未来，中位数抗异常污染），
    并计算相对偏离、z-score、IQR 围栏。"""
    df = daily_cell.sort_values(["cell_id", "date"]).reset_index(drop=True)
    anomaly_cols: list[str] = []
    z_cols: list[str] = []
    for m in PM_METRICS:
        grp = df.groupby("cell_id", sort=False)[m]
        df[f"ma7_{m}"] = grp.transform(lambda s: s.rolling(7, min_periods=1).mean())
        df[f"base_{m}"] = grp.transform(lambda s: s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).median())
        df[f"z_{m}"] = grp.transform(
            lambda s: (s - s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).median())
            / s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).std(ddof=0).replace(0, np.nan)
        )
        df[f"iqr_upper_{m}"] = grp.transform(
            lambda s: s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.75)
            + IQR_MULTIPLIER * (s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.75)
                                 - s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.25))
        )
        df[f"iqr_lower_{m}"] = grp.transform(
            lambda s: s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.25)
            - IQR_MULTIPLIER * (s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.75)
                                 - s.shift(1).rolling(BASELINE_WINDOW, min_periods=MIN_BASELINE_DAYS).quantile(0.25))
        )
        df[f"rel_dev_{m}"] = (df[m] - df[f"base_{m}"]) / df[f"base_{m}"].abs().replace(0, np.nan)
        direction = METRIC_DIRECTION[m]
        if direction != 0:
            z_bad = pd.Series(df[f"z_{m}"] * direction >= Z_THRESHOLD, index=df.index)
            iqr_bad = (
                ((df[m] > df[f"iqr_upper_{m}"]) & (direction == 1)) | ((df[m] < df[f"iqr_lower_{m}"]) & (direction == -1))
            )
            df[f"anomaly_{m}"] = (z_bad | iqr_bad).fillna(False)
            z_cols.append(f"z_{m}")
            anomaly_cols.append(f"anomaly_{m}")
        else:
            df[f"anomaly_{m}"] = False

    flags = df[anomaly_cols].to_numpy(dtype=bool)
    names = np.array(ANOMALY_METRICS)
    df["anomaly_metrics"] = [";".join(names[row]) for row in flags]
    df["is_anomaly"] = flags.any(axis=1)
    z_mat = df[z_cols].to_numpy(dtype=float)
    dirs = np.array([METRIC_DIRECTION[m] for m in ANOMALY_METRICS], dtype=float)
    bad_z = np.nan_to_num(z_mat * dirs[None, :], nan=0.0, posinf=0.0, neginf=0.0)
    df["anomaly_score"] = np.clip(bad_z, 0.0, None).sum(axis=1).round(3)
    return df


def recent_window(trend: pd.DataFrame, end_date: str, days: int = 7) -> pd.DataFrame:
    """取截至 end_date（含）的最近 days 天，用于 Dashboard/日报窗口。"""
    end = pd.Timestamp(end_date)
    start = end - pd.Timedelta(days=days - 1)
    dates = pd.to_datetime(trend["date"])
    return trend.loc[(dates >= start) & (dates <= end)].copy()
