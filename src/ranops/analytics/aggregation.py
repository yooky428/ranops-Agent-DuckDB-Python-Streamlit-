"""按制式、小时、小区、频段聚合：比率使用分子/分母重算，吞吐量使用流量加权。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ranops.contracts import ContractRegistry

KEY_COLS = ["agg_level", "date", "tech", "band", "local_hour", "cell_id"]


def compute_kpi_aggregates(pm: pd.DataFrame, contracts: ContractRegistry) -> pd.DataFrame:
    if pm.empty:
        return pd.DataFrame(columns=KEY_COLS)
    df = pm.copy()
    for c in ("date", "tech", "band", "cell_id"):
        df[c] = df[c].astype(str)
    df["local_hour"] = df["local_hour"].astype(int)
    kpis = contracts.kpi_names
    work = df[["date", "tech", "band", "local_hour", "cell_id", "is_added_row", "is_imputed_any"]].copy()
    agg_spec: dict[str, Any] = {
        "rows": ("cell_id", "size"),
        "cell_count": ("cell_id", "nunique"),
        "imputed_rows": ("is_imputed_any", lambda s: int(s.fillna(False).astype(bool).sum())),
    }
    post_ratio: dict[str, tuple[str, str]] = {}
    post_weighted: dict[str, tuple[str, str]] = {}
    for k in kpis:
        spec = contracts.kpi(k)
        value = pd.to_numeric(df[k], errors="coerce")
        imp = df[f"imputed_{k}"].fillna(False).astype(bool) if f"imputed_{k}" in df.columns else pd.Series(False, index=df.index)
        obs = value.notna() & (~imp) & (~df["tech"].isin([]))
        # 制式适用性：GSM 吞吐量无观测值
        agg_type = spec["aggregation"]
        work[f"obs__{k}"] = obs.astype(int)
        if agg_type == "ratio_recomputed":
            num = pd.to_numeric(df[spec["numerator"]], errors="coerce")
            den = pd.to_numeric(df[spec["denominator"]], errors="coerce")
            work[f"num__{k}"] = num.where(num.notna() & den.notna(), 0.0).fillna(0.0)
            work[f"den__{k}"] = den.where(num.notna() & den.notna(), 0.0).fillna(0.0)
            work[f"obs__{k}"] = (num.notna() & den.notna()).astype(int)
            agg_spec[f"num__{k}"] = (f"num__{k}", "sum")
            agg_spec[f"den__{k}"] = (f"den__{k}", "sum")
            agg_spec[f"obs__{k}"] = (f"obs__{k}", "sum")
            post_ratio[k] = (f"num__{k}", f"den__{k}")
        elif agg_type == "traffic_weighted_mean":
            wcol = spec["weight"]
            weight = pd.to_numeric(df[wcol], errors="coerce")
            wimp = df[f"imputed_{wcol}"].fillna(False).astype(bool) if f"imputed_{wcol}" in df.columns else pd.Series(False, index=df.index)
            valid = value.notna() & weight.notna() & (~imp) & (~wimp) & (weight > 0)
            work[f"vw__{k}"] = (value * weight).where(valid, 0.0).fillna(0.0)
            work[f"w__{k}"] = weight.where(valid, 0.0).fillna(0.0)
            work[f"obs__{k}"] = valid.astype(int)
            agg_spec[f"vw__{k}"] = (f"vw__{k}", "sum")
            agg_spec[f"w__{k}"] = (f"w__{k}", "sum")
            agg_spec[f"obs__{k}"] = (f"obs__{k}", "sum")
            post_weighted[k] = (f"vw__{k}", f"w__{k}")
        elif agg_type == "sum":
            work[f"val__{k}"] = value.where(obs, np.nan)
            agg_spec[f"val__{k}"] = (f"val__{k}", "sum")
            agg_spec[f"obs__{k}"] = (f"obs__{k}", "sum")
        elif agg_type == "mean":
            work[f"val__{k}"] = value.where(obs, np.nan)
            agg_spec[f"val__{k}"] = (f"val__{k}", "mean")
            agg_spec[f"obs__{k}"] = (f"obs__{k}", "sum")
        else:  # median / 其他稳健统计
            work[f"val__{k}"] = value.where(obs, np.nan)
            agg_spec[f"val__{k}"] = (f"val__{k}", "median")
            agg_spec[f"obs__{k}"] = (f"obs__{k}", "sum")

    levels = [
        ("cell_hour", ["date", "tech", "band", "local_hour", "cell_id"]),
        ("tech_hour", ["date", "tech", "local_hour"]),
        ("band_hour", ["date", "band", "local_hour"]),
    ]
    parts: list[pd.DataFrame] = []
    for level, keys in levels:
        grouped = work.groupby(keys, sort=True).agg(**agg_spec).reset_index()
        grouped["agg_level"] = level
        if "cell_id" not in grouped.columns:
            grouped["cell_id"] = "ALL"
        if level == "tech_hour":
            grouped["band"] = "ALL"
        if level == "band_hour":
            grouped["tech"] = "ALL"
        # cell_count 在非 cell 级别按独立小区数统计
        for k in kpis:
            spec = contracts.kpi(k)
            agg_type = spec["aggregation"]
            if agg_type == "ratio_recomputed":
                den, _ = post_ratio[k][1], post_ratio[k][0]
                d = grouped[den].to_numpy(dtype=float)
                n = grouped[post_ratio[k][0]].to_numpy(dtype=float)
                res_v = np.full(len(grouped), np.nan, dtype=float)
                np.divide(n, d, out=res_v, where=d > 0)
                grouped[k] = res_v
            elif agg_type == "traffic_weighted_mean":
                vw, w = grouped[post_weighted[k][0]].to_numpy(dtype=float), grouped[post_weighted[k][1]].to_numpy(dtype=float)
                res_v = np.full(len(grouped), np.nan, dtype=float)
                np.divide(vw, w, out=res_v, where=w > 0)
                grouped[k] = res_v
            else:
                grouped[k] = pd.to_numeric(grouped[f"val__{k}"], errors="coerce")
            grouped[f"observed_hours__{k}"] = grouped[f"obs__{k}"].astype(int)
        value_cols = kpis + [f"observed_hours__{k}" for k in kpis]
        keep = ["agg_level", "date", "tech", "band", "local_hour", "cell_id", "cell_count", "rows", "imputed_rows"] + value_cols
        out = grouped[keep].copy()
        for k in kpis:
            out[k] = pd.to_numeric(out[k], errors="coerce").round(6)
        parts.append(out)
    res = pd.concat(parts, ignore_index=True)
    return res.sort_values(["date", "agg_level", "tech", "band", "local_hour", "cell_id"]).reset_index(drop=True)
