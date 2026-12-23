"""趋势分析、14 日同时段基线、同人群（同制式+频段）基线、异常判定与持续异常聚合。

异常判定 = 稳健 Z-score + IQR 围栏 + 方向性相对/绝对阈值 + 持续性确认（同方向连续候选小时）。
基线只使用历史观测值，插补/缺失标记不可评估且不参与异常判定。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ranops.contracts import ContractRegistry
from ranops.storage.dictionary import DataDictionary

ANOMALY_COLUMNS = [
    "ts_utc", "date", "local_hour", "cell_id", "tech", "band", "metric", "value", "is_imputed", "is_observed",
    "data_quality_ok", "exclusion_reason", "baseline_median", "baseline_q1", "baseline_q3", "baseline_mad",
    "baseline_n", "iqr_lower", "iqr_upper", "robust_z", "rel_dev", "abs_dev", "peer_baseline", "peer_baseline_n",
    "peer_rel_dev", "peer_abs_dev", "peer_method", "is_candidate", "persistence_run_length", "is_anomaly",
    "direction", "anomaly_score",
]


def _mad_nan(arr: np.ndarray) -> float:
    a = np.asarray(arr, dtype=float)
    a = a[~np.isnan(a)]
    if a.size == 0:
        return np.nan
    med = np.median(a)
    return float(np.median(np.abs(a - med)))


def _default_contracts() -> ContractRegistry:
    import os
    from pathlib import Path

    root = Path(os.environ.get("RANOPS_ROOT", Path(__file__).resolve().parents[3]))
    return ContractRegistry.load(root / "config" / "source_contracts.yml", root / "config" / "kpi_definitions.yml")


def _peer_baseline_vector(
    df: pd.DataFrame, metric: str, spec: dict[str, Any], contracts: ContractRegistry, observed: np.ndarray,
    value: np.ndarray, window_days: int, min_samples: int, offset: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """计算每个 cell-hour 的同人群（同 tech+band，排除自身）前 N 日同时段基线。"""
    n = len(df)
    peer = np.full(n, np.nan)
    peer_n = np.zeros(n, dtype=int)
    method = "none"
    agg = spec["aggregation"]
    ts = pd.to_datetime(df["ts_utc"]).dt.tz_localize(None) if pd.to_datetime(df["ts_utc"]).dt.tz is not None else pd.to_datetime(df["ts_utc"])
    dates = ts.dt.strftime("%Y-%m-%d").to_numpy()
    local_hours = ((ts.dt.hour.to_numpy() + offset) % 24).astype(int)
    cell_ids = df["cell_id"].astype(str).to_numpy()
    techs = df["tech"].astype(str).to_numpy()
    bands = df["band"].astype(str).to_numpy() if "band" in df.columns else np.array(["ALL"] * n)
    if "band" not in df.columns:
        bands = np.array(["ALL"] * n)
    all_dates = sorted(set(dates.tolist()))
    pos_lookup: dict[tuple[str, int, str], int] = {}
    for i in range(n):
        pos_lookup[(dates[i], local_hours[i], cell_ids[i])] = i

    num_mat_vals: np.ndarray | None = None
    den_mat_vals: np.ndarray | None = None
    weight_vals: np.ndarray | None = None
    if agg == "ratio_recomputed":
        num_mat_vals = pd.to_numeric(df[spec["numerator"]], errors="coerce").to_numpy(dtype=float)
        den_mat_vals = pd.to_numeric(df[spec["denominator"]], errors="coerce").to_numpy(dtype=float)
        method = "ratio_recomputed_peers_14d_same_hour"
    elif agg == "traffic_weighted_mean":
        weight_vals = pd.to_numeric(df[spec["weight"]], errors="coerce").to_numpy(dtype=float)
        method = "traffic_weighted_peers_14d_same_hour"
    else:
        method = "median_peers_14d_same_hour"

    observed_value = np.where(observed, value, np.nan)
    df_meta = pd.DataFrame(
        {
            "date": dates, "local_hour": local_hours, "cell": cell_ids, "tech": techs, "band": bands,
            "val": observed_value,
            "num": num_mat_vals if num_mat_vals is not None else 0.0,
            "den": den_mat_vals if den_mat_vals is not None else 0.0,
            "w": weight_vals if weight_vals is not None else 0.0,
        }
    )
    for (_tech, _band, lh), grp in df_meta.groupby(["tech", "band", "local_hour"], sort=False):
        if grp["cell"].nunique() < 2:
            continue
        pv = grp.pivot_table(index="date", columns="cell", values="val", aggfunc="first").reindex(all_dates)
        cells_g = list(pv.columns)
        cells_g = [c for c in cells_g if pd.notna(c)]
        val_m = pv[cells_g].to_numpy(dtype=float)
        if agg == "ratio_recomputed":
            num_m = grp.pivot_table(index="date", columns="cell", values="num", aggfunc="first").reindex(index=all_dates, columns=cells_g).to_numpy(dtype=float)
            den_m = grp.pivot_table(index="date", columns="cell", values="den", aggfunc="first").reindex(index=all_dates, columns=cells_g).to_numpy(dtype=float)
        elif agg == "traffic_weighted_mean":
            w_m = grp.pivot_table(index="date", columns="cell", values="w", aggfunc="first").reindex(index=all_dates, columns=cells_g).to_numpy(dtype=float)
        else:
            w_m = None
        n_dates, n_cells_g = val_m.shape
        for ci, cid in enumerate(cells_g):
            others = [j for j in range(n_cells_g) if j != ci]
            if not others:
                continue
            for ti in range(n_dates):
                if np.all(np.isnan(val_m[ti, ci])):
                    # 当日该小时观测缺失也仍可为后续行提供基线；仅当 lookup 无该行时跳过计算
                    pass
                i = pos_lookup.get((all_dates[ti], int(lh), str(cid)))
                if i is None:
                    continue
                lo = max(0, ti - window_days)
                hi = ti
                if hi <= lo:
                    continue
                if agg == "ratio_recomputed":
                    nm = num_m[lo:hi][:, others]
                    dm = den_m[lo:hi][:, others]
                    cnt = int(np.sum(~np.isnan(val_m[lo:hi][:, others])))
                    sden = float(np.nansum(dm))
                    if cnt >= min_samples and sden > 0:
                        peer[i] = float(np.nansum(nm)) / sden
                        peer_n[i] = cnt
                elif agg == "traffic_weighted_mean":
                    vv = val_m[lo:hi][:, others]
                    ww = w_m[lo:hi][:, others]
                    mask = ~np.isnan(vv) & ~np.isnan(ww) & (ww > 0)
                    cnt = int(mask.sum())
                    if cnt >= min_samples and float(ww[mask].sum()) > 0:
                        peer[i] = float((vv[mask] * ww[mask]).sum() / ww[mask].sum())
                        peer_n[i] = cnt
                else:
                    vv = val_m[lo:hi][:, others]
                    valid = vv[~np.isnan(vv)]
                    if valid.size >= min_samples:
                        peer[i] = float(np.median(valid))
                        peer_n[i] = int(valid.size)
    return peer, peer_n, np.array([method] * n, dtype=object)


def compute_anomaly_hourly(
    pm: pd.DataFrame, dictionary: DataDictionary, cfg: dict[str, Any], contracts: ContractRegistry | None = None
) -> pd.DataFrame:
    """输出 cell-hour-metric 长表，包含基线、同人群基线、候选/确认异常与排除原因（可审计）。"""
    if pm.empty:
        return pd.DataFrame(columns=ANOMALY_COLUMNS)
    contracts = contracts or _default_contracts()
    base_cfg = cfg["baseline"]
    window_days = int(base_cfg.get("window_days", 14))
    min_samples = int(base_cfg.get("min_samples", 5))
    peer_min = int(base_cfg.get("peer_min_samples", 10))
    iqr_k = float(base_cfg.get("iqr_k", 1.5))
    offset = int(base_cfg.get("local_timezone_offset_hours", 8))
    min_consec = int(cfg.get("sustained", {}).get("min_consecutive_hours", 2))

    data = pm.sort_values(["cell_id", "ts_utc"]).reset_index(drop=True)
    ts = pd.to_datetime(data["ts_utc"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    ts_iso = ts.dt.strftime("%Y-%m-%dT%H:%M:%SZ").to_numpy()
    dates = ts.dt.strftime("%Y-%m-%d").to_numpy()
    cell_ids = data["cell_id"].astype(str).to_numpy()
    techs = data["tech"].astype(str).to_numpy()
    bands = data["band"].astype(str).to_numpy() if "band" in data.columns else np.array(["ALL"] * len(data))
    cell_positions = [np.where(cell_ids == c)[0] for c in sorted(set(cell_ids.tolist()))]

    parts: list[pd.DataFrame] = []
    for metric in contracts.kpi_names:
        mcfg = cfg.get("metrics", {}).get(metric)
        if not mcfg:
            continue
        spec = contracts.kpi(metric)
        direction = str(mcfg["direction"])
        z_th = float(mcfg["z_threshold"])
        min_rel = float(mcfg.get("min_rel_dev", 0.0))
        min_abs = float(mcfg.get("min_abs_dev", 0.0))
        scale_floor = float(mcfg.get("scale_floor", 1e-4))

        value = pd.to_numeric(data[metric], errors="coerce").to_numpy(dtype=float)
        imputed = data[f"imputed_{metric}"].astype(bool).to_numpy()
        applicable = data["tech"].isin(dictionary.techs(metric)).to_numpy() if metric in dictionary.pm_metrics else np.ones(len(data), dtype=bool)
        observed = (~imputed) & (~np.isnan(value)) & applicable
        obs_value = np.where(observed, value, np.nan)

        tmp = pd.DataFrame({"ts": ts.to_numpy(), "cell_id": cell_ids, "_v": obs_value})
        wide = tmp.pivot(index="ts", columns="cell_id", values="_v").sort_index()
        times = wide.index
        cells_order = wide.columns.to_numpy()
        n_t, n_c = wide.shape
        local_arrays = ((times.hour.to_numpy() + offset) % 24).astype(int)

        stats: dict[str, np.ndarray] = {
            "median": np.full((n_t, n_c), np.nan), "q1": np.full((n_t, n_c), np.nan),
            "q3": np.full((n_t, n_c), np.nan), "mad": np.full((n_t, n_c), np.nan), "n": np.zeros((n_t, n_c), dtype=float),
        }
        for h in range(24):
            row_pos = np.where(local_arrays == h)[0]
            if row_pos.size == 0:
                continue
            sub = wide.iloc[row_pos]
            prev = sub.shift(1)
            roll = prev.rolling(window=window_days, min_periods=min_samples)
            stats["median"][row_pos] = roll.median().to_numpy()
            stats["q1"][row_pos] = roll.quantile(0.25).to_numpy()
            stats["q3"][row_pos] = roll.quantile(0.75).to_numpy()
            stats["n"][row_pos] = prev.notna().rolling(window=window_days, min_periods=1).sum().to_numpy()
            mad_arr = np.full((len(row_pos), n_c), np.nan)
            for j in range(n_c):
                mad_arr[:, j] = prev.iloc[:, j].rolling(window=window_days, min_periods=min_samples).apply(_mad_nan, raw=True).to_numpy()
            stats["mad"][row_pos] = mad_arr

        tpos = times.get_indexer(ts)
        cpos = pd.Index(cells_order).get_indexer(cell_ids)
        med, q1, q3, mad, bn = (stats[k][tpos, cpos] for k in ("median", "q1", "q3", "mad", "n"))
        iqr = q3 - q1
        iqr_lower, iqr_upper = q1 - iqr_k * iqr, q3 + iqr_k * iqr
        fallback_scale = np.maximum(scale_floor, 0.01 * np.abs(med))
        scale = np.where(mad > 0, 1.4826 * mad, fallback_scale)
        scale = np.where(scale > 0, scale, scale_floor)
        with np.errstate(invalid="ignore", divide="ignore"):
            z = (value - med) / scale
            rel = np.where(np.abs(med) > 1e-12, (value - med) / np.abs(med), np.nan)
        abs_dev = value - med
        baseline_ok = (bn >= min_samples) & (~np.isnan(med))
        reason = np.select([~applicable, imputed, np.isnan(value), ~baseline_ok], ["not_applicable", "imputed", "missing", "baseline_insufficient"], default="ok")
        evaluable = reason == "ok"
        with np.errstate(invalid="ignore"):
            z_ok = np.abs(z) >= z_th
            if min_abs > 0:
                abs_ok = (-abs_dev >= min_abs) if direction == "low_bad" else (abs_dev >= min_abs) if direction == "high_bad" else (np.abs(abs_dev) >= min_abs)
            else:
                abs_ok = np.ones_like(value, dtype=bool)
            rel_ok = (np.abs(rel) >= min_rel) if min_rel > 0 else np.ones_like(value, dtype=bool)
            if direction == "high_bad":
                side_ok, fence_ok = value > med, value > iqr_upper
            elif direction == "low_bad":
                side_ok, fence_ok = value < med, value < iqr_lower
            else:
                side_ok, fence_ok = value != med, (value < iqr_lower) | (value > iqr_upper)
        z_ok = np.where(np.isnan(z_ok), False, z_ok).astype(bool)
        abs_ok = np.where(np.isnan(abs_ok), False, abs_ok).astype(bool)
        rel_ok = np.where(np.isnan(rel_ok), False, rel_ok).astype(bool)
        side_ok = np.where(np.isnan(side_ok), False, side_ok).astype(bool)
        fence_ok = np.where(np.isnan(fence_ok), False, fence_ok).astype(bool)
        candidate = evaluable & observed & side_ok & z_ok & abs_ok & rel_ok & fence_ok
        cand_dir = np.where(candidate, np.where(value > med, "high", "low"), "")

        # 持续性确认：同小区同指标同方向连续候选小时数（跨 UTC 连续整点）
        run_len = np.zeros(len(data), dtype=int)
        is_anom = np.zeros(len(data), dtype=bool)
        ts_np = ts.to_numpy()
        for pos in cell_positions:
            c = candidate[pos]
            d = cand_dir[pos]
            t = ts_np[pos]
            i = 0
            while i < len(pos):
                if not c[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < len(pos) and c[j + 1] and d[j + 1] == d[i] and (t[j + 1] - t[j]) == np.timedelta64(1, "h"):
                    j += 1
                ln = j - i + 1
                run_len[pos[i:j + 1]] = ln
                if ln >= min_consec:
                    is_anom[pos[i:j + 1]] = True
                i = j + 1
        direction_arr = np.where(is_anom, cand_dir, "")
        score = np.where(is_anom, np.abs(z), 0.0)

        # 同人群基线（同 tech + band、前 14 日同时段、排除自身）
        peer, peer_n, peer_method = _peer_baseline_vector(data, metric, spec, contracts, observed, value, window_days, peer_min, offset)
        with np.errstate(invalid="ignore", divide="ignore"):
            peer_rel = np.where((~np.isnan(peer)) & (np.abs(peer) > 1e-12), (value - peer) / np.abs(peer), np.nan)
        peer_abs = value - peer

        parts.append(
            pd.DataFrame(
                {
                    "ts_utc": ts_iso, "date": dates, "local_hour": ((ts.dt.hour.to_numpy() + offset) % 24).astype(int),
                    "cell_id": cell_ids, "tech": techs, "band": bands, "metric": metric,
                    "value": np.round(value, 6), "is_imputed": imputed.astype(bool), "is_observed": observed.astype(bool),
                    "data_quality_ok": observed.astype(bool), "exclusion_reason": reason,
                    "baseline_median": np.round(med, 6), "baseline_q1": np.round(q1, 6), "baseline_q3": np.round(q3, 6),
                    "baseline_mad": np.round(mad, 6), "baseline_n": bn.astype(int), "iqr_lower": np.round(iqr_lower, 6),
                    "iqr_upper": np.round(iqr_upper, 6), "robust_z": np.round(z, 4), "rel_dev": np.round(rel, 6),
                    "abs_dev": np.round(abs_dev, 6), "peer_baseline": np.round(peer, 6), "peer_baseline_n": peer_n.astype(int),
                    "peer_rel_dev": np.round(peer_rel, 6), "peer_abs_dev": np.round(peer_abs, 6), "peer_method": peer_method,
                    "is_candidate": candidate.astype(bool), "persistence_run_length": run_len.astype(int),
                    "is_anomaly": is_anom.astype(bool), "direction": direction_arr, "anomaly_score": np.round(score, 4),
                }
            )
        )
    out = pd.concat(parts, ignore_index=True)
    out = out[ANOMALY_COLUMNS].sort_values(["date", "cell_id", "ts_utc", "metric"]).reset_index(drop=True)
    return out


def compute_daily_trend(pm: pd.DataFrame, dictionary: DataDictionary, cfg: dict[str, Any], contracts: ContractRegistry | None = None) -> pd.DataFrame:
    """7 日滚动趋势与相对基线偏离（基线仅用前 14 个自然日，ma7 含当日）。"""
    contracts = contracts or _default_contracts()
    base_cfg = cfg["baseline"]
    window = int(base_cfg.get("trend_window_days", 7))
    trend_min = int(base_cfg.get("trend_min_periods", 3))
    base_window = int(base_cfg.get("window_days", 14))
    parts: list[pd.DataFrame] = []
    for metric in contracts.kpi_names:
        if metric not in pm.columns:
            continue
        value = pd.to_numeric(pm[metric], errors="coerce").astype(float)
        imputed = pm[f"imputed_{metric}"].astype(bool)
        techs = dictionary.techs(metric) if metric in dictionary.pm_metrics else list(pm["tech"].unique())
        applicable = pm["tech"].isin(techs)
        observed_value = value.where((~imputed) & value.notna() & applicable, np.nan)
        work = pd.DataFrame({"date": pm["date"].astype(str), "cell_id": pm["cell_id"].astype(str), "tech": pm["tech"].astype(str), "_obs": observed_value, "_imp": imputed.astype(int), "_app": applicable.astype(int)})
        daily = work.groupby(["date", "cell_id", "tech"], as_index=False).agg(
            observed_hours=("_obs", lambda s: int(s.notna().sum())), imputed_hours=("_imp", "sum"),
            applicable_hours=("_app", "sum"), daily_mean=("_obs", "mean"),
        )
        daily = daily.sort_values(["cell_id", "date"]).reset_index(drop=True)
        g = daily.groupby("cell_id", sort=False)["daily_mean"]
        daily["baseline_median_7d"] = g.transform(lambda s: s.shift(1).rolling(base_window, min_periods=int(base_cfg.get("min_samples", 5))).median())
        daily["ma7"] = g.transform(lambda s: s.rolling(window, min_periods=trend_min).mean())
        daily["ma7_prev"] = g.transform(lambda s: s.shift(1).rolling(window, min_periods=trend_min).mean())
        daily["ma7_delta"] = daily["ma7"] - daily["ma7_prev"]
        daily["ma7_pct_change"] = daily["ma7_delta"] / daily["ma7_prev"].abs()
        daily["rel_dev_vs_baseline"] = (daily["daily_mean"] - daily["baseline_median_7d"]) / daily["baseline_median_7d"].abs()
        daily["metric"] = metric
        for c in ("daily_mean", "baseline_median_7d", "ma7", "ma7_prev", "ma7_delta", "ma7_pct_change", "rel_dev_vs_baseline"):
            daily[c] = pd.to_numeric(daily[c], errors="coerce").round(6)
        parts.append(daily[["date", "cell_id", "tech", "metric", "observed_hours", "imputed_hours", "applicable_hours", "daily_mean", "baseline_median_7d", "rel_dev_vs_baseline", "ma7", "ma7_prev", "ma7_delta", "ma7_pct_change"]])
    out = pd.concat(parts, ignore_index=True)
    return out.sort_values(["date", "cell_id", "metric"]).reset_index(drop=True)


def _max_run(flags: pd.Series) -> int:
    best = cur = 0
    for v in flags:
        if bool(v):
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def compute_sustained_anomalies(anomaly_df: pd.DataFrame, cfg: dict[str, Any]) -> pd.DataFrame:
    cols = ["date", "cell_id", "tech", "band", "metric", "observed_hours", "candidate_hours", "anomaly_hours", "anomaly_ratio", "longest_streak", "dominant_direction", "is_sustained"]
    if anomaly_df.empty:
        return pd.DataFrame(columns=cols)
    sus = cfg["sustained"]
    min_hours = int(sus["min_anomaly_hours"])
    min_streak = int(sus["min_consecutive_hours"])
    rows: list[dict[str, Any]] = []
    work = anomaly_df.sort_values(["cell_id", "metric", "ts_utc"]).reset_index(drop=True)
    for (d, cid, tech, band, metric), grp in work.groupby(["date", "cell_id", "tech", "band", "metric"], sort=True):
        obs = int(grp["is_observed"].sum())
        cand = int(grp.get("is_candidate", grp["is_anomaly"]).sum())
        anom = int(grp["is_anomaly"].sum())
        streak = _max_run(grp["is_anomaly"]) if anom else 0
        dir_counts = grp.loc[grp["is_anomaly"], "direction"].value_counts()
        rows.append(
            {
                "date": d, "cell_id": cid, "tech": tech, "band": band, "metric": metric, "observed_hours": obs,
                "candidate_hours": cand, "anomaly_hours": anom, "anomaly_ratio": round(anom / obs, 6) if obs else 0.0,
                "longest_streak": streak, "dominant_direction": str(dir_counts.index[0]) if len(dir_counts) else "",
                "is_sustained": bool(anom >= min_hours and streak >= min_streak),
            }
        )
    return pd.DataFrame(rows, columns=cols)
