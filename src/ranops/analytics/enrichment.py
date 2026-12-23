"""Gold 小时宽表富化：CM 配置/邻区 as-of 关联、过期 CM 标记、RDC 小时聚合关联。"""

from __future__ import annotations

import numpy as np
import pandas as pd

CM_MAX_AGE_HOURS = 48.0

RDC_COUNT_COLS = [
    "alarm_total_cnt", "alarm_critical_cnt", "alarm_major_cnt", "alarm_outage_cnt", "alarm_neighbor_cnt",
    "alarm_interference_cnt", "alarm_congestion_cnt", "alarm_transport_cnt", "alarm_hardware_cnt",
    "alarm_availability_cnt", "alarm_other_cnt",
]

CONFIG_RENAME = {
    "cm_version_id": "cm_version_id",
    "effective_from": "cm_effective_from",
    "effective_to": "cm_effective_to",
    "exported_at": "cm_exported_at",
    "last_exported_at": "cm_last_exported_at",
    "tilt_deg": "tilt_deg",
    "azimuth_deg": "azimuth_deg",
    "tx_power_dbm": "tx_power_dbm",
    "antenna_height_m": "antenna_height_m",
    "pci": "pci",
    "tac": "tac",
    "site_id": "cm_site_id",
    "config_hash": "cm_config_hash",
    "prev_config_hash": "cm_prev_config_hash",
}
CONFIG_VALUE_COLS = [
    "cm_version_id", "cm_effective_from", "cm_effective_to", "cm_exported_at", "cm_last_exported_at",
    "tilt_deg", "azimuth_deg", "tx_power_dbm", "antenna_height_m", "pci", "tac", "cm_site_id",
    "cm_config_hash", "cm_prev_config_hash",
]
NEIGHBOR_RENAME = {
    "neighbor_version_id": "neighbor_version_id",
    "effective_from": "neighbor_effective_from",
    "effective_to": "neighbor_effective_to",
    "neighbor_ids": "neighbor_ids",
    "neighbor_count": "neighbor_count",
    "neighbor_hash": "neighbor_hash",
    "added_neighbors": "neighbor_added",
    "removed_neighbors": "neighbor_removed",
    "last_exported_at": "neighbor_last_exported_at",
}
NEIGHBOR_VALUE_COLS = [
    "neighbor_version_id", "neighbor_effective_from", "neighbor_effective_to", "neighbor_ids",
    "neighbor_count", "neighbor_hash", "neighbor_added", "neighbor_removed", "neighbor_last_exported_at",
]


def _to_dt(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, utc=True, errors="coerce").dt.tz_convert("UTC").dt.tz_localize(None)


def _asof_join(
    left: pd.DataFrame, history: pd.DataFrame, rename: dict[str, str], value_cols_out: list[str]
) -> pd.DataFrame:
    """按 cell_id 分组、以 effective_from 向后 as-of 关联；effective_to 过期则置空。"""
    base = left.sort_values("ts_utc").reset_index(drop=True)
    if history is None or history.empty:
        for c in value_cols_out:
            base[c] = np.nan
        return base
    hist = history.copy()
    hist["_eff_from"] = _to_dt(hist["effective_from"])
    hist["_eff_to"] = _to_dt(hist["effective_to"]) if "effective_to" in hist.columns else pd.NaT
    cols = ["cell_id", "_eff_from", "_eff_to"] + list(rename.keys())
    hist = hist[[c for c in cols if c in hist.columns]].rename(columns=rename)
    hist = hist.sort_values("_eff_from").reset_index(drop=True)
    merged = pd.merge_asof(
        base, hist, left_on="ts_utc", right_on="_eff_from", by="cell_id", direction="backward", allow_exact_matches=True
    )
    invalid = merged["_eff_to"].notna() & (merged["ts_utc"] >= merged["_eff_to"])
    # 没有匹配到任何版本（_eff_from 为空）也视为无效
    invalid = invalid | merged["_eff_from"].isna()
    for c in value_cols_out:
        if c not in merged.columns:
            merged[c] = np.nan
        merged.loc[invalid, c] = np.nan
    merged = merged.drop(columns=["_eff_from", "_eff_to"])
    return merged


def enrich_cell_hourly(
    pm: pd.DataFrame,
    config_history: pd.DataFrame,
    neighbor_history: pd.DataFrame,
    rdc_hourly: pd.DataFrame,
    config_snapshots: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """返回 cell_hourly Gold 宽表（ts_utc 保持 datetime64[ns] 无时区 UTC）。

    过期 CM 判定以「截至当前小时最近一条新鲜快照的 exported_at」为准（严格 as-of，不使用未来导出时间）。
    """
    df = pm.copy()
    df["ts_utc"] = _to_dt(df["ts_utc"])
    df["date"] = df["ts_utc"].dt.strftime("%Y-%m-%d")

    merged = _asof_join(df, config_history, CONFIG_RENAME, CONFIG_VALUE_COLS)
    for c in ("cm_effective_from", "cm_effective_to", "cm_exported_at", "cm_last_exported_at"):
        if c not in merged.columns:
            merged[c] = pd.NaT
        merged[c] = _to_dt(merged[c])

    # 有效期历史已排除过期版本：as-of 找不到生效版本（含过期版本造成的空窗）即视为 cm_is_stale
    if config_snapshots is not None and not config_snapshots.empty and "is_stale" in config_snapshots.columns:
        fresh = config_snapshots[config_snapshots["is_stale"] == False].copy()  # noqa: E712
        fresh["_export_dt"] = _to_dt(fresh["exported_at"])
        fresh = fresh[["cell_id", "_export_dt"]].dropna().drop_duplicates().sort_values("_export_dt").reset_index(drop=True)
        merged = merged.sort_values("ts_utc").reset_index(drop=True)
        merged = pd.merge_asof(merged, fresh, left_on="ts_utc", right_on="_export_dt", by="cell_id", direction="backward")
        merged["cm_last_exported_at"] = merged["_export_dt"]
        merged = merged.drop(columns=["_export_dt"])
    last_export = merged.get("cm_exported_at")
    age_hours = (merged["ts_utc"] - last_export).dt.total_seconds() / 3600.0 if last_export is not None else np.nan
    merged["cm_age_hours"] = pd.to_numeric(age_hours, errors="coerce").round(3) if not np.isscalar(age_hours) else np.nan
    merged["cm_is_stale"] = merged["cm_version_id"].isna()

    merged = _asof_join(merged, neighbor_history, NEIGHBOR_RENAME, NEIGHBOR_VALUE_COLS)
    for c in ("neighbor_effective_from", "neighbor_effective_to", "neighbor_last_exported_at"):
        if c not in merged.columns:
            merged[c] = pd.NaT
        merged[c] = _to_dt(merged[c])
    if "neighbor_count" in merged.columns:
        merged["neighbor_count"] = merged["neighbor_count"].astype("Float64").fillna(-1).astype(int)
    else:
        merged["neighbor_count"] = -1

    # RDC 小时聚合左连接
    if rdc_hourly is not None and not rdc_hourly.empty:
        rdc = rdc_hourly.copy()
        rdc["ts_utc"] = _to_dt(rdc["ts_utc"])
        rdc_cols = ["cell_id", "ts_utc"] + [c for c in RDC_COUNT_COLS + ["alarm_codes"] if c in rdc.columns]
        merged = merged.merge(rdc[rdc_cols], on=["cell_id", "ts_utc"], how="left", suffixes=("", "_rdc"))
    for c in RDC_COUNT_COLS:
        if c not in merged.columns:
            merged[c] = 0
        merged[c] = merged[c].fillna(0).astype(int)
    if "alarm_codes" not in merged.columns:
        merged["alarm_codes"] = ""
    merged["alarm_codes"] = merged["alarm_codes"].fillna("").astype(str)

    out_cols = list(pm.columns) + [c for c in CONFIG_VALUE_COLS + ["cm_age_hours", "cm_is_stale"] if c not in pm.columns]
    out_cols += [c for c in NEIGHBOR_VALUE_COLS if c not in out_cols]
    out_cols += [c for c in RDC_COUNT_COLS + ["alarm_codes"] if c not in out_cols]
    merged = merged[[c for c in out_cols if c in merged.columns]]
    return merged.sort_values(["cell_id", "ts_utc"]).reset_index(drop=True)
