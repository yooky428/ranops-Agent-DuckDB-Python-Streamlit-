"""分析引擎：富化 → 异常/趋势/持续异常 → 事件 → 规则/证据/建议 → 写出 Gold。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from ranops.analytics.aggregation import compute_kpi_aggregates
from ranops.analytics.detector import compute_anomaly_hourly, compute_daily_trend, compute_sustained_anomalies
from ranops.analytics.enrichment import enrich_cell_hourly
from ranops.analytics.events import build_event_cases
from ranops.analytics.rules import (
    EVIDENCE_COLUMNS,
    RECOMMENDATION_COLUMNS,
    build_dictionary_evidence,
    build_dq_recommendations,
    evaluate_event,
)
from ranops.config import TS_FMT, Settings
from ranops.contracts import ContractRegistry
from ranops.logging_utils import get_logger, log_event
from ranops.storage.dictionary import DataDictionary
from ranops.storage.lake import (
    content_hash,
    read_dataset,
    write_dataset,
    write_partition,
)
from ranops.storage.metadata import MetadataStore

TS_COLS_CELL_HOURLY = [
    "ts_utc", "cm_effective_from", "cm_effective_to", "cm_exported_at", "cm_last_exported_at",
    "neighbor_effective_from", "neighbor_effective_to", "neighbor_last_exported_at",
]


@dataclass
class AnalyticsResult:
    dates: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    duration_ms: float = 0.0
    event_count: int = 0
    diagnosed_event_count: int = 0


def _iso(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.strftime(TS_FMT)


def _write_clean_partitions(df: pd.DataFrame, base_dir: Path, dataset: str, dates: list[str]) -> None:
    """按日期重写分区；清理不再存在的旧分区，保证全量重算幂等。"""
    root = base_dir / dataset
    date_set = set(dates)
    if root.exists():
        for child in root.iterdir():
            if child.is_dir() and child.name.startswith("dt=") and child.name[3:] not in date_set:
                for f in child.glob("*"):
                    f.unlink()
                child.rmdir()
    for d in dates:
        part = df[df["date"] == d] if "date" in df.columns else pd.DataFrame()
        write_partition(part, base_dir, dataset, d)


def run_analytics(
    settings: Settings,
    dictionary: DataDictionary,
    anomaly_cfg: dict[str, Any],
    rules_cfg: dict[str, Any],
    *,
    through_date: str | None = None,
    run_id: str | None = None,
    contracts: ContractRegistry | None = None,
) -> AnalyticsResult:
    logger = get_logger("analytics")
    t0 = time.perf_counter()
    contracts = contracts or ContractRegistry.from_settings(settings)
    pm = read_dataset(settings.silver_dir, "pm_hourly")
    if pm.empty:
        raise RuntimeError("Silver PM 数据为空，无法运行分析")
    if through_date:
        pm = pm[pm["dt"].astype(str) <= through_date] if "dt" in pm.columns else pm
        pm = pm.reset_index(drop=True)
    pm["ts_utc"] = pd.to_datetime(pm["ts_utc"]).dt.tz_localize(None) if pd.to_datetime(pm["ts_utc"]).dt.tz is not None else pd.to_datetime(pm["ts_utc"])
    dates = sorted(pm["date"].astype(str).unique().tolist()) if "date" in pm.columns else sorted(pm["dt"].astype(str).unique().tolist())
    dates = [d for d in dates if d <= through_date] if through_date else dates

    cfg_path = settings.silver_dir / "cm_config_history" / "part.parquet"
    nb_path = settings.silver_dir / "cm_neighbor_history" / "part.parquet"
    cm_history = pd.read_parquet(cfg_path) if cfg_path.exists() else pd.DataFrame()
    nb_history = pd.read_parquet(nb_path) if nb_path.exists() else pd.DataFrame()
    rdc_hourly = read_dataset(settings.silver_dir, "rdc_alarm_hourly")
    dq_issues = read_dataset(settings.gold_dir, "dq_issues")
    if not dq_issues.empty:
        dq_issues = dq_issues[dq_issues["date"].astype(str) <= dates[-1]].reset_index(drop=True)

    # 1. 富化宽表
    cell_hourly = enrich_cell_hourly(pm, cm_history, nb_history, rdc_hourly)

    # 2. 异常检测 / 趋势 / 持续异常 / 多维聚合
    anomaly = compute_anomaly_hourly(pm, dictionary, anomaly_cfg, contracts=contracts)
    if through_date:
        anomaly = anomaly[anomaly["date"] <= through_date].reset_index(drop=True)
    trend = compute_daily_trend(pm, dictionary, anomaly_cfg, contracts=contracts)
    if through_date:
        trend = trend[trend["date"] <= through_date].reset_index(drop=True)
    sustained = compute_sustained_anomalies(anomaly, anomaly_cfg)
    if "date" not in sustained.columns:
        sustained = pd.DataFrame(columns=[
            "date", "cell_id", "tech", "band", "metric", "observed_hours", "candidate_hours", "anomaly_hours", "anomaly_ratio",
            "longest_streak", "dominant_direction", "is_sustained",
        ])

    # 3. 小时异常 → 事件案例
    events = build_event_cases(cell_hourly, anomaly, dq_issues, anomaly_cfg)
    if events.empty:
        events = pd.DataFrame(columns=[
            "event_id", "cell_id", "tech", "start_ts", "end_ts", "duration_hours", "anomaly_hours",
            "anomaly_share", "anomaly_metrics", "anomaly_metric_count", "max_abs_z", "observed_hours",
            "imputed_hours", "gap_hours", "dq_flag_count", "config_changed", "neighbor_changed",
            "rdc_alarm_count", "severity_score", "severity_level", "top_category", "top_rule_id",
            "top_confidence", "probable_cause", "diagnosis_status", "evidence_id", "recommendation_id",
        ])

    # 4. 规则引擎：准备按小区切片
    ch_work = cell_hourly.copy()
    ch_work["_ts_dt"] = pd.to_datetime(ch_work["ts_utc"])
    cell_groups = {cid: grp.sort_values("_ts_dt") for cid, grp in ch_work.groupby("cell_id", sort=False)}
    an_work = anomaly.copy()
    an_work["_ts_dt"] = pd.to_datetime(an_work["ts_utc"], utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
    an_groups = {cid: grp for cid, grp in an_work.groupby("cell_id", sort=False)}

    all_recs: list[dict[str, Any]] = []
    all_evidence: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []
    for _, event in events.iterrows():
        ev = event.to_dict()
        cid = ev["cell_id"]
        s = pd.Timestamp(ev["start_ts"])
        e = pd.Timestamp(ev["end_ts"])
        if s.tzinfo is not None:
            s = s.tz_convert("UTC").tz_localize(None)
        if e.tzinfo is not None:
            e = e.tz_convert("UTC").tz_localize(None)
        w = cell_groups[cid]
        win = w[(w["_ts_dt"] >= s) & (w["_ts_dt"] < e)]
        a = an_groups.get(cid, an_work.iloc[0:0])
        awin = a[(a["_ts_dt"] >= s) & (a["_ts_dt"] < e)]
        recs, evs, updates = evaluate_event(ev, win, awin, cm_history, nb_history, dictionary, rules_cfg)
        ev.update(updates)
        all_recs.extend(recs)
        all_evidence.extend(evs)
        event_rows.append(ev)
    events_out = pd.DataFrame(event_rows) if event_rows else events

    # 5. DQ 建议与字典证据（DQ 与网络性能异常分离）
    data_through = dates[-1] if dates else ""
    dq_recs, dq_ev = build_dq_recommendations(dq_issues, rules_cfg, data_through)
    all_recs.extend(dq_recs)
    all_evidence.extend(dq_ev)
    all_evidence.extend(build_dictionary_evidence(dictionary, contracts=contracts))

    recs_df = pd.DataFrame(all_recs) if all_recs else pd.DataFrame(columns=RECOMMENDATION_COLUMNS)
    if not recs_df.empty:
        recs_df = recs_df[[c for c in RECOMMENDATION_COLUMNS if c in recs_df.columns]].drop_duplicates(subset=["recommendation_id"])
        recs_df = recs_df.sort_values(["is_primary", "start_ts", "confidence"], ascending=[False, True, False]).reset_index(drop=True)
    ev_df = pd.DataFrame(all_evidence) if all_evidence else pd.DataFrame(columns=EVIDENCE_COLUMNS)
    if not ev_df.empty:
        ev_df = ev_df[EVIDENCE_COLUMNS].drop_duplicates(subset=["evidence_id"]).reset_index(drop=True)

    # 6. 写出 Gold
    ch_out = cell_hourly.copy()
    for c in TS_COLS_CELL_HOURLY:
        if c in ch_out.columns:
            ch_out[c] = _iso(ch_out[c])
    _write_clean_partitions(ch_out, settings.gold_dir, "cell_hourly", dates)
    _write_clean_partitions(anomaly, settings.gold_dir, "anomaly_hourly", dates)
    _write_clean_partitions(trend, settings.gold_dir, "cell_daily_trend", dates)
    _write_clean_partitions(sustained, settings.gold_dir, "sustained_anomalies", dates)
    aggregates = compute_kpi_aggregates(pm, contracts)
    _write_clean_partitions(aggregates, settings.gold_dir, "kpi_aggregates", dates)
    write_dataset(settings.gold_dir / "event_cases", events_out)
    write_dataset(settings.gold_dir / "recommendations", recs_df)
    write_dataset(settings.gold_dir / "evidence", ev_df)

    duration_ms = (time.perf_counter() - t0) * 1000.0
    result = AnalyticsResult(
        dates=dates,
        counts={
            "cell_hourly": len(ch_out),
            "anomaly_hourly": len(anomaly),
            "anomaly_hourly_true": int(anomaly["is_anomaly"].sum()) if not anomaly.empty else 0,
            "cell_daily_trend": len(trend),
            "sustained_anomalies": int(sustained["is_sustained"].sum()) if not sustained.empty and "is_sustained" in sustained else 0,
            "kpi_aggregates": len(aggregates),
            "event_cases": len(events_out),
            "diagnosed_events": int((events_out["diagnosis_status"] == "diagnosed").sum()) if not events_out.empty else 0,
            "recommendations": len(recs_df),
            "primary_recommendations": int(recs_df["is_primary"].sum()) if not recs_df.empty else 0,
            "evidence": len(ev_df),
        },
        event_count=int(len(events_out)),
        diagnosed_event_count=int((events_out["diagnosis_status"] == "diagnosed").sum()) if not events_out.empty else 0,
        duration_ms=round(duration_ms, 1),
    )
    result.hashes = {
        "cell_hourly": content_hash(ch_out),
        "anomaly_hourly": content_hash(anomaly),
        "cell_daily_trend": content_hash(trend),
        "kpi_aggregates": content_hash(aggregates),
        "event_cases": content_hash(events_out),
        "recommendations": content_hash(recs_df),
        "evidence": content_hash(ev_df),
    }

    if run_id:
        store = MetadataStore(settings)
        store.init_schema()
        for name, df, subdir in (
            ("cell_hourly", ch_out, "cell_hourly"),
            ("anomaly_hourly", anomaly, "anomaly_hourly"),
            ("cell_daily_trend", trend, "cell_daily_trend"),
            ("event_cases", events_out, "event_cases"),
            ("recommendations", recs_df, "recommendations"),
            ("evidence", ev_df, "evidence"),
        ):
            target = dates[-1] if dates else ""
            path = settings.gold_dir / subdir / ("part.parquet" if subdir in ("event_cases", "recommendations", "evidence") else f"dt={target}/part.parquet")
            store.upsert_dataset_version(name, target, path, len(df), result.hashes.get(name, ""), run_id)
    log_event(
        logger, "analytics done", through_date=dates[-1] if dates else None, run_id=run_id,
        duration_ms=round(duration_ms, 1), **result.counts,
    )
    return result
