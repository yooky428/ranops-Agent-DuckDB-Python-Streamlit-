"""确定性统计核心：聚合、14 日同时段 median/MAD 基线、IQR/z-score 对照、结构化序列压缩。"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

from ranops.copilot import metrics as M
from ranops.storage.duckdb_store import DuckDBReader

MAD_SCALE = 1.4826
IQR_K = 1.5
Z_SCORE_OUTLIER = 3.0
MIN_BASELINE_SAMPLES = 5

KPI_COLUMNS = [
    "ts_utc", "date", "local_hour", "cell_id", "tech", "band",
    "resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate",
    "dl_thpt_kbps", "ul_thpt_kbps", "dl_traffic_mb", "ul_traffic_mb", "active_users",
    "coverage_dbm", "quality_db", "interference_dbm",
    "res_used", "res_available", "avail_minutes", "total_minutes", "access_successes", "access_attempts",
    "ho_successes", "ho_attempts", "drop_abnormal", "drop_total",
    "ho_success_count", "ho_attempt_count", "drop_count", "drop_attempt_count",
    "access_success_count", "access_attempt_count",
    "metric_missing_resource_utilization_rate", "metric_missing_availability_rate", "metric_missing_access_success_rate",
    "metric_missing_ho_success_rate", "metric_missing_drop_rate", "metric_missing_dl_thpt_kbps", "metric_missing_ul_thpt_kbps",
    "metric_missing_dl_traffic_mb", "metric_missing_ul_traffic_mb", "metric_missing_active_users", "metric_missing_coverage_dbm",
    "metric_missing_quality_db", "metric_missing_interference_dbm",
    "imputed_resource_utilization_rate", "imputed_availability_rate", "imputed_access_success_rate", "imputed_ho_success_rate",
    "imputed_drop_rate", "imputed_dl_thpt_kbps", "imputed_ul_thpt_kbps", "imputed_dl_traffic_mb", "imputed_ul_traffic_mb",
    "imputed_active_users", "imputed_coverage_dbm", "imputed_quality_db", "imputed_interference_dbm",
    "is_added_row", "is_imputed_any", "has_unfilled_gap", "has_unfilled_metric", "cm_is_stale",
]


def iso_utc(dt: datetime | str) -> str:
    if isinstance(dt, str):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _imputed_col(metric: str) -> str | None:
    return f"imputed_{metric}" if metric in M.registry() and M.spec(metric).kind == "kpi" else None


def dataset_range(reader: DuckDBReader) -> dict[str, Any]:
    df = reader.query("SELECT MIN(ts_utc) AS min_ts, MAX(ts_utc) AS max_ts, COUNT(DISTINCT cell_id) AS cells FROM agentops.kpi_hourly")
    if df.empty:
        return {"data_start": None, "data_end": None, "cells": 0}
    return {
        "data_start": str(df["min_ts"].iloc[0]) if pd.notna(df["min_ts"].iloc[0]) else None,
        "data_end": str(df["max_ts"].iloc[0]) if pd.notna(df["max_ts"].iloc[0]) else None,
        "cells": int(df["cells"].iloc[0]) if pd.notna(df["cells"].iloc[0]) else 0,
    }


def coverage_info(
    reader: DuckDBReader, start: datetime, end: datetime
) -> dict[str, Any]:
    rng = dataset_range(reader)
    cov_start = parse_utc(rng["data_start"]) if rng.get("data_start") else None
    cov_end = parse_utc(rng["data_end"]) + timedelta(hours=1) if rng.get("data_end") else None
    requested_hours = max(0, int((end - start).total_seconds() // 3600))
    overlap_start = max(start, cov_start) if cov_start else None
    overlap_end = min(end, cov_end) if cov_end else None
    overlap_hours = 0
    if overlap_start and overlap_end and overlap_end > overlap_start:
        overlap_hours = int((overlap_end - overlap_start).total_seconds() // 3600)
    return {
        "data_start": iso_utc(cov_start) if cov_start else None,
        "data_end": iso_utc(cov_end - timedelta(seconds=1)) if cov_end else None,
        "requested_start": iso_utc(start),
        "requested_end": iso_utc(end),
        "requested_hours": requested_hours,
        "overlap_start": iso_utc(overlap_start) if overlap_start else None,
        "overlap_end": iso_utc(overlap_end) if overlap_end else None,
        "overlap_hours": overlap_hours,
        "coverage_ratio": round(overlap_hours / requested_hours, 4) if requested_hours else 0.0,
        "outside_coverage": overlap_hours == 0,
        "partially_outside_coverage": 0 < overlap_hours < requested_hours,
    }


def fetch_kpi_rows(
    reader: DuckDBReader,
    cell_ids: list[str],
    start: datetime,
    end: datetime,
    *,
    techs: list[str] | None = None,
) -> pd.DataFrame:
    if not cell_ids:
        return pd.DataFrame(columns=KPI_COLUMNS)
    placeholders = ",".join(["?"] * len(cell_ids))
    params: list[Any] = [iso_utc(start), iso_utc(end), *cell_ids]
    sql = (
        f"SELECT {', '.join(KPI_COLUMNS)} FROM agentops.kpi_hourly "
        f"WHERE ts_utc >= ? AND ts_utc < ? AND cell_id IN ({placeholders})"
    )
    if techs:
        sql += f" AND tech IN ({','.join(['?'] * len(techs))})"
        params.extend(techs)
    sql += " ORDER BY cell_id, ts_utc"
    df = reader.query(sql, params)
    if not df.empty:
        df = df.copy()
        df["ts_dt"] = pd.to_datetime(df["ts_utc"], utc=True)
        df["date"] = df["date"].astype(str)
    return df


def prepare_rows(df: pd.DataFrame, metric: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    """根据指标语义标记观测行并计算逐小时可评估值；插补/缺失/不适用不参与统计与基线。"""
    s = M.spec(metric)
    meta: dict[str, Any] = {"metric": metric, "unit": s.unit, "formula": s.formula, "aggregation": s.aggregation}
    if df is None or df.empty:
        return pd.DataFrame(), meta
    out = df.copy()
    out["ts_dt"] = pd.to_datetime(out["ts_utc"], utc=True)
    out["date"] = out["date"].astype(str)
    out["_applicable"] = out["tech"].isin(s.techs)
    missing_col = f"metric_missing_{metric}" if s.kind == "kpi" else None
    if missing_col and missing_col in out.columns:
        out["_missing_flag"] = out[missing_col].fillna(False).astype(bool)
    else:
        out["_missing_flag"] = False
    imp_col = _imputed_col(metric)
    if imp_col and imp_col in out.columns:
        out["_imputed"] = out[imp_col].fillna(False).astype(bool)
    else:
        out["_imputed"] = False
    for c in (s.numerator, s.denominator, s.weight):
        if c and c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    if s.name in out.columns:
        out[s.name] = pd.to_numeric(out[s.name], errors="coerce")

    if s.aggregation == "ratio_recomputed":
        num, den = out[s.numerator], out[s.denominator]
        valid = num.notna() & den.notna() & (den > 0) & (num >= 0)
        out["_value"] = np.where(valid, num / den.replace(0, np.nan), np.nan)
        out["_observed"] = out["_applicable"] & (~out["_imputed"]) & valid
    elif s.aggregation == "traffic_weighted_mean":
        val = out[s.name]
        w = out[s.weight] if s.weight in out.columns else pd.Series(np.nan, index=out.index)
        valid = val.notna() & w.notna() & (w > 0)
        out["_value"] = val
        out["_observed"] = out["_applicable"] & (~out["_imputed"]) & valid
    else:
        val = out[s.name] if s.name in out.columns else pd.Series(np.nan, index=out.index)
        out["_value"] = val
        out["_observed"] = out["_applicable"] & (~out["_imputed"]) & val.notna()
    out["_observed"] = out["_observed"].fillna(False).astype(bool)
    out["_value"] = pd.to_numeric(out["_value"], errors="coerce")
    out["_missing"] = (~out["_observed"]) & (~out["_imputed"]) & (~out["_missing_flag"]) & (~out["_applicable"])
    out["_imputed"] = out["_imputed"].fillna(False).astype(bool)
    return out, meta


def aggregate_observed(rows: pd.DataFrame, s: M.MetricSpec) -> float | None:
    """按指标语义聚合（仅传入观测行）。"""
    if rows is None or rows.empty:
        return None
    if s.aggregation == "ratio_recomputed":
        num = pd.to_numeric(rows[s.numerator], errors="coerce")
        den = pd.to_numeric(rows[s.denominator], errors="coerce")
        valid = num.notna() & den.notna() & (den > 0)
        if not valid.any():
            return None
        return float(num[valid].sum() / den[valid].sum())
    if s.aggregation == "traffic_weighted_mean":
        val = pd.to_numeric(rows["_value"], errors="coerce")
        w = pd.to_numeric(rows[s.weight], errors="coerce")
        mask = val.notna() & w.notna() & (w > 0)
        if not mask.any() or float(w[mask].sum()) <= 0:
            return None
        return float((val[mask] * w[mask]).sum() / w[mask].sum())
    vals = pd.to_numeric(rows["_value"], errors="coerce").dropna()
    if vals.empty:
        return None
    if s.aggregation == "sum":
        return float(vals.sum())
    if s.aggregation == "median":
        return float(vals.median())
    return float(vals.mean())


def _agg_frame(frame: pd.DataFrame, s: M.MetricSpec, by: str) -> list[tuple[str, float | None, int]]:
    out: list[tuple[str, float | None, int]] = []
    for key, grp in frame.groupby(by, sort=True):
        obs = grp[grp["_observed"]]
        out.append((str(key), aggregate_observed(obs, s), int(len(obs))))
    return out


def distribution_stats(values: list[float] | np.ndarray, s: M.MetricSpec) -> dict[str, Any]:
    arr = np.asarray([float(v) for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(arr.size)
    base = {
        "method": "median_mad_14d_same_period",
        "center_statistic": "median",
        "scale_constant": MAD_SCALE,
        "baseline_days": 14,
        "n": n,
        "sufficient": n >= MIN_BASELINE_SAMPLES,
        "min_samples": MIN_BASELINE_SAMPLES,
        "median": None, "mad": None, "q1": None, "q3": None, "mean": None, "std": None,
        "min": None, "max": None, "iqr_lower": None, "iqr_upper": None,
    }
    if n == 0:
        return base
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    q1, q3 = [float(x) for x in np.percentile(arr, [25, 75])]
    iqr = q3 - q1
    base.update(
        {
            "median": round(med, 6), "mad": round(mad, 6), "q1": round(q1, 6), "q3": round(q3, 6),
            "mean": round(float(arr.mean()), 6), "std": round(float(arr.std(ddof=1)), 6) if n > 1 else None,
            "min": round(float(arr.min()), 6), "max": round(float(arr.max()), 6),
            "iqr_lower": round(q1 - IQR_K * iqr, 6), "iqr_upper": round(q3 + IQR_K * iqr, 6),
        }
    )
    base["iqr_k"] = IQR_K
    return base


def compare_to_baseline(value: float | None, baseline: dict[str, Any], s: M.MetricSpec) -> dict[str, Any]:
    """主方法 robust z（median/MAD），对照方法 IQR 围栏与标准 z-score。"""
    out: dict[str, Any] = {
        "primary_method": "robust_z_median_mad",
        "robust_z": None,
        "scale": None,
        "scale_method": None,
        "abs_dev": None,
        "rel_dev": None,
        "rel_dev_pct": None,
        "deviation_direction": None,
        "is_degraded": None,
        "comparison_methods": {
            "iqr": {"method": "iqr_fence_tukey", "k": IQR_K, "n": baseline.get("n"), "lower": baseline.get("iqr_lower"),
                    "upper": baseline.get("iqr_upper"), "score": None, "outlier": None},
            "zscore": {"method": "standard_zscore_mean_std", "n": baseline.get("n"), "mean": baseline.get("mean"),
                       "std": baseline.get("std"), "score": None, "outlier": None, "threshold": Z_SCORE_OUTLIER},
        },
    }
    med = baseline.get("median")
    if value is None or med is None or not baseline.get("sufficient"):
        return out
    dev = float(value) - float(med)
    out["abs_dev"] = round(dev, 6)
    out["rel_dev"] = round(dev / abs(float(med)), 6) if abs(float(med)) > 1e-12 else None
    out["rel_dev_pct"] = round(dev / abs(float(med)) * 100.0, 4) if abs(float(med)) > 1e-12 else None
    direction = "high" if dev > 0 else ("low" if dev < 0 else "none")
    out["deviation_direction"] = direction
    if s.direction == "high_bad":
        out["is_degraded"] = dev > 0
    elif s.direction == "low_bad":
        out["is_degraded"] = dev < 0
    elif s.direction == "two_sided":
        out["is_degraded"] = dev != 0
    mad = baseline.get("mad") or 0.0
    scale = MAD_SCALE * float(mad)
    if scale <= 0:
        scale = max(s.scale_floor, 0.01 * abs(float(med)), 1e-9)
        out["scale_method"] = "fallback_max(scale_floor,1%_of_median)"
    else:
        out["scale_method"] = "1.4826*mad"
    out["scale"] = round(scale, 6)
    out["robust_z"] = round(dev / scale, 4)
    iqr = out["comparison_methods"]["iqr"]
    if baseline.get("iqr_lower") is not None and baseline.get("iqr_upper") is not None:
        iqr["score"] = round(dev, 6)
        iqr["outlier"] = bool(value < baseline["iqr_lower"] or value > baseline["iqr_upper"])
    z = out["comparison_methods"]["zscore"]
    if baseline.get("std") not in (None, 0) and baseline.get("mean") is not None:
        zs = (float(value) - float(baseline["mean"])) / float(baseline["std"])
        z["score"] = round(zs, 4)
        z["outlier"] = bool(abs(zs) >= Z_SCORE_OUTLIER)
    return out


def compress_series(points: list[dict[str, Any]], max_points: int = 24, value_key: str = "value") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """结构化预算压缩：保留首尾、极值和均匀抽样点；返回原始点对象，禁止对 JSON 字符串截断。"""
    n = len(points)
    max_points = max(4, int(max_points))
    info: dict[str, Any] = {
        "total_points": n, "max_points": max_points, "returned_points": n, "omitted_points": 0,
        "strategy": "structured_extremes_first_last_uniform", "kept_extremes": False,
    }
    if n <= max_points:
        info["strategy"] = "all_points_within_budget"
        return list(points), info
    chosen: set[int] = {0, n - 1}
    valid = [(i, float(p[value_key])) for i, p in enumerate(points) if isinstance(p.get(value_key), (int, float)) and not isinstance(p.get(value_key), bool)]
    if valid:
        imax = max(valid, key=lambda x: (x[1], -x[0]))[0]
        imin = min(valid, key=lambda x: (x[1], x[0]))[0]
        chosen.update({imax, imin})
        info["kept_extremes"] = True
    slots = max_points - len(chosen)
    if slots > 0:
        for j in range(1, slots + 1):
            pos = int(round(j * (n - 1) / (slots + 1)))
            chosen.add(pos)
    # 去重后若仍不足预算，从中间向两侧补足均匀间隔点
    if len(chosen) < max_points:
        for pos in range(1, n - 1):
            if pos not in chosen:
                chosen.add(pos)
            if len(chosen) >= max_points:
                break
    idx = sorted(chosen)[:max_points]
    out = [points[i] for i in idx]
    info.update({"returned_points": len(out), "omitted_points": n - len(out)})
    return out, info


def _hour_rows(rows: pd.DataFrame) -> list[dict[str, Any]]:
    pts: list[dict[str, Any]] = []
    for _, r in rows.sort_values("ts_utc").iterrows():
        imp = bool(r["_imputed"])
        obs = bool(r["_observed"])
        val = float(r["_value"]) if obs and pd.notna(r["_value"]) else None
        pts.append(
            {
                "ts": str(r["ts_utc"]), "local_hour": int(r["local_hour"]) if pd.notna(r.get("local_hour")) else None,
                "value": val, "is_observed": obs, "is_imputed": imp,
                "is_missing": bool((not obs) and (not imp)),
                "cm_is_stale": bool(r.get("cm_is_stale")) if pd.notna(r.get("cm_is_stale")) else False,
            }
        )
    return pts


def summarize_kpi(
    rows: pd.DataFrame, metric: str, start: datetime, end: datetime, *,
    granularity: str = "window", baseline_days: int = 14, max_points: int = 24,
) -> dict[str, Any]:
    """对单小区查询结果做统计与基线比较。

    rows 必须覆盖 [start - baseline_days, end)，由调用方按 cell 获取。
    主基线锚定目标窗口开始前 14 天，避免把窗口内异常吸收进基线。
    """
    s = M.spec(metric)
    prep, meta = prepare_rows(rows, metric)
    start_date = start.date()
    base_start_date = start_date - timedelta(days=baseline_days)
    base_end_date = start_date - timedelta(days=1)
    result: dict[str, Any] = {
        "metric": metric,
        "definition": M.metric_definition(metric, str(prep["tech"].iloc[0]) if not prep.empty else None),
        "granularity": granularity,
        "baseline_requested_days": baseline_days,
        "value": None,
        "observed_count": 0,
        "observed_hours": 0,
        "imputed_hours": 0,
        "missing_hours": 0,
        "baseline": distribution_stats([], s),
        "comparison": compare_to_baseline(None, distribution_stats([], s), s),
        "series": [],
        "series_budget": {},
        "daily": [],
        "aggregate_definition": "",
    }
    if prep.empty:
        result["aggregate_definition"] = "no_rows"
        return result

    in_target = prep[(prep["ts_dt"] >= pd.Timestamp(start)) & (prep["ts_dt"] < pd.Timestamp(end))]
    in_base_period = prep[
        (prep["date"] >= base_start_date.isoformat()) & (prep["date"] <= base_end_date.isoformat())
    ]
    target_obs = in_target[in_target["_observed"]]
    result.update(
        {
            "observed_count": int(len(target_obs)),
            "observed_hours": int(len(target_obs)),
            "imputed_hours": int(in_target["_imputed"].sum()) if not in_target.empty else 0,
            "missing_hours": int(max(0, len(in_target) - len(target_obs) - int(in_target["_imputed"].sum()))) if not in_target.empty else 0,
        }
    )
    local_hours = sorted({int(h) for h in in_target["local_hour"].dropna().tolist()}) if not in_target.empty else []
    base_same = in_base_period[in_base_period["_observed"] & in_base_period["local_hour"].isin(local_hours)]

    if granularity == "daily":
        target_daily = [(d, v, n) for d, v, n in _agg_frame(in_target, s, "date") if v is not None]
        base_daily = [(d, v, n) for d, v, n in _agg_frame(in_base_period, s, "date") if v is not None]
        # 每个目标日给出此前 14 天的日聚合基线（仅用于趋势上下文，不参与窗口主比较）
        target_dates = sorted(in_target["date"].unique().tolist())
        per_day_base_map: dict[str, list[float]] = {}
        for d in target_dates:
            dd = pd.Timestamp(d).date()
            lo, hi = (dd - timedelta(days=baseline_days)).isoformat(), (dd - timedelta(days=1)).isoformat()
            vals = [v for dt_s, v, _ in _agg_frame(in_base_period[(in_base_period["date"] >= lo) & (in_base_period["date"] <= hi)], s, "date") if v is not None]
            per_day_base_map[d] = vals
        daily_points = []
        for d, v, n in target_daily:
            day_rows = in_target[in_target["date"] == d]
            vals = per_day_base_map.get(d, [])
            bstats = distribution_stats(vals, s) if vals else distribution_stats([], s)
            daily_points.append(
                {
                    "date": d, "value": round(v, 6), "observed_hours": n,
                    "imputed_hours": int(day_rows["_imputed"].sum()), "missing_hours": int(max(0, len(day_rows) - n - int(day_rows["_imputed"].sum()))),
                    "baseline_median": bstats["median"], "baseline_n": bstats["n"], "baseline_sufficient": bstats["sufficient"],
                }
            )
        series, budget = compress_series(daily_points, max_points)
        vals_for_value = [v for _, v, _ in target_daily]
        value = float(np.mean(vals_for_value)) if vals_for_value else None
        result.update(
            {
                "value": round(value, 6) if value is not None else None,
                "aggregate_definition": "mean_of_daily_aggregates",
                "daily": daily_points,
                "series": series,
                "series_budget": budget,
                "observed_count": int(sum(n for _, _, n in target_daily)),
                "observed_hours": int(len(target_obs)),
                "baseline": distribution_stats([v for _, v, _ in base_daily], s),
            }
        )
    else:
        value = aggregate_observed(target_obs, s)
        result.update(
            {
                "value": round(value, 6) if value is not None else None,
                "aggregate_definition": ("ratio_of_sums_over_window" if s.aggregation == "ratio_recomputed" else
                                         "traffic_weighted_mean_over_window" if s.aggregation == "traffic_weighted_mean" else
                                         f"{s.aggregation}_over_window"),
                "baseline": distribution_stats(base_same["_value"].dropna().tolist(), s),
            }
        )
        pts = _hour_rows(in_target)
        series, budget = compress_series(pts, max_points)
        result.update({"series": series, "series_budget": budget})

    result["comparison"] = compare_to_baseline(result["value"], result["baseline"], s)
    return result


def target_and_lookback(reader: DuckDBReader, cell_id: str, start: datetime, end: datetime, baseline_days: int) -> pd.DataFrame:
    lookback_start = start - timedelta(days=baseline_days)
    return fetch_kpi_rows(reader, [cell_id], lookback_start, end)


def date_list_between(start: str, end_inclusive: str) -> list[str]:
    a, b = pd.Timestamp(start).date(), pd.Timestamp(end_inclusive).date()
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def extract_numbers(obj: Any) -> list[float]:
    """从任意可 JSON 化对象（包括字符串中的数字）提取全部数值，用于评测对照。"""
    text = str(obj)
    out: list[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?", text):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out
