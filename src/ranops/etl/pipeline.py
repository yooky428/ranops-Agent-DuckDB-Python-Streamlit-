"""单日 ETL 编排：Bronze → Silver → Gold(etl_step_metrics / dq_issues / quarantine_records / mapping_lineage) 与元数据登记。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from ranops.config import Settings
from ranops.contracts import ContractRegistry
from ranops.errors import NoDataError
from ranops.etl.audit import dq_frame, quarantine_frame
from ranops.etl.cm import transform_cm
from ranops.etl.pm import _write_bronze, extract_pm_bronze, transform_pm
from ranops.etl.rdc import _write_bronze as _write_rdc_bronze
from ranops.etl.rdc import extract_rdc_bronze, transform_rdc
from ranops.logging_utils import get_logger, log_event
from ranops.storage.dictionary import DataDictionary
from ranops.storage.lake import content_hash, list_partition_dates, write_partition
from ranops.storage.metadata import MetadataStore


@dataclass
class ETLResult:
    target_date: str
    silver_counts: dict[str, int] = field(default_factory=dict)
    dq_counts: dict[str, int] = field(default_factory=dict)
    quarantine_counts: dict[str, int] = field(default_factory=dict)
    conflict_count: int = 0
    lineage_count: int = 0
    step_count: int = 0
    hashes: dict[str, str] = field(default_factory=dict)
    total_steps_duration_ms: float = 0.0


def load_cells(settings: Settings) -> pd.DataFrame:
    """加载小区主数据（含 band/freq_mhz）并写入 Silver。"""
    master_raw = settings.raw_dir / "master" / "cells.csv"
    silver_path = settings.silver_dir / "cells" / "part.parquet"
    if master_raw.exists():
        cells = pd.read_csv(master_raw)
    elif silver_path.exists():
        cells = pd.read_parquet(silver_path)
    else:
        raise NoDataError(f"小区主数据不存在: {master_raw}，请先运行 ranops generate-data")
    cells = cells.sort_values("cell_id").reset_index(drop=True)
    silver_path.parent.mkdir(parents=True, exist_ok=True)
    cells.to_parquet(silver_path, index=False, engine="pyarrow")
    return cells


def raw_pm_dates(settings: Settings) -> list[str]:
    root = settings.raw_dir / "pm"
    if not root.exists():
        return []
    return sorted(p.name[3:] for p in root.iterdir() if p.is_dir() and p.name.startswith("dt=") and any(p.glob("*.csv")))


def _register_version(store: MetadataStore, dataset: str, day_s: str, df: pd.DataFrame, path: Path, run_id: str) -> str:
    h = content_hash(df)
    store.upsert_dataset_version(dataset, day_s, path, len(df), h, run_id)
    return h


def _lineage_id(*parts: str) -> str:
    return "LN-" + hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12].upper()


def run_etl_date(
    settings: Settings, dictionary: DataDictionary, target_date: date, run_id: str, *,
    cells: pd.DataFrame | None = None, store: MetadataStore | None = None, contracts: ContractRegistry | None = None,
    record_metadata: bool = True,
) -> ETLResult:
    logger = get_logger("etl")
    day_s = target_date.isoformat()
    pm_dir = settings.raw_dir / "pm" / f"dt={day_s}"
    if not (pm_dir.exists() and any(pm_dir.glob("*.csv"))):
        raise NoDataError(f"目标日期 {day_s} 没有原始 PM 数据（{pm_dir}）")
    settings.ensure_dirs()
    contracts = contracts or ContractRegistry.from_settings(settings)
    if cells is None:
        cells = load_cells(settings)
    if store is None and record_metadata:
        store = MetadataStore(settings)
        store.init_schema()
    result = ETLResult(target_date=day_s)

    # ---------- PM ----------
    bronze_pm, raw_rows, _file_count = extract_pm_bronze(settings, target_date, contracts.raw_columns("pm"))
    _write_bronze(settings, target_date, bronze_pm)
    pm_res = transform_pm(settings, dictionary, target_date, cells=cells, contracts=contracts, bronze=bronze_pm, raw_rows=raw_rows)
    pm_path = write_partition(pm_res.silver, settings.silver_dir, "pm_hourly", day_s)
    if not pm_res.quarantine.empty:
        qpath = write_partition(pm_res.quarantine, settings.quarantine_dir, "pm", day_s)
        if store is not None:
            reasons = pm_res.quarantine["_quarantine_reason"].value_counts().to_dict() if "_quarantine_reason" in pm_res.quarantine else {}
            store.record_quarantine("pm", day_s, qpath, len(pm_res.quarantine), reasons, run_id)
    result.silver_counts["pm_hourly"] = len(pm_res.silver)

    # ---------- CM 配置与邻区有效期历史 ----------
    cm_res = transform_cm(settings, dictionary, target_date, cells, contracts)
    if not cm_res.quarantine.empty:
        write_partition(cm_res.quarantine, settings.quarantine_dir, "cm", day_s)
    result.silver_counts["cm_config_versions"] = len(cm_res.config_versions_today)
    result.silver_counts["cm_neighbor_versions"] = len(cm_res.neighbor_versions_today)
    result.silver_counts["cm_config_history"] = len(cm_res.config_history)
    result.silver_counts["cm_neighbor_history"] = len(cm_res.neighbor_history)

    # ---------- RDC 告警区间 ----------
    bronze_rdc, _lines = extract_rdc_bronze(settings, target_date, contracts.raw_columns("rdc"))
    _write_rdc_bronze(settings, day_s, bronze_rdc)
    rdc_res = transform_rdc(settings, dictionary, target_date, cells=cells, contracts=contracts, bronze=bronze_rdc)
    rdc_alarm_path = write_partition(rdc_res.alarms, settings.silver_dir, "rdc_alarms", day_s)
    rdc_hour_path = write_partition(rdc_res.hourly, settings.silver_dir, "rdc_alarm_hourly", day_s)
    if not rdc_res.quarantine.empty:
        write_partition(rdc_res.quarantine, settings.quarantine_dir, "rdc", day_s)
    result.silver_counts["rdc_alarms"] = len(rdc_res.alarms)
    result.silver_counts["rdc_alarm_hourly"] = len(rdc_res.hourly)

    # ---------- Gold: DQ issues / quarantine_records / etl_step_metrics / mapping_lineage ----------
    all_dq = dq_frame(pm_res.dq_issues + cm_res.dq_issues + rdc_res.dq_issues)
    dq_path = write_partition(all_dq, settings.gold_dir, "dq_issues", day_s)
    result.dq_counts = all_dq["issue_type"].value_counts().sort_index().to_dict() if not all_dq.empty else {}

    qrec_rows = pm_res.quarantine_records + cm_res.quarantine_records + rdc_res.quarantine_records
    qrec_df = quarantine_frame(qrec_rows)
    qrec_path = write_partition(qrec_df, settings.gold_dir, "quarantine_records", day_s)
    result.quarantine_counts = qrec_df["dataset"].value_counts().sort_index().to_dict() if not qrec_df.empty else {}

    rdc_lineage = [
        {
            "lineage_id": _lineage_id(day_s, "rdc", "time_interval"), "date": day_s, "dataset": "rdc", "mapping_type": "alarm_interval",
            "raw_field": "alarm_start_ts,alarm_end_ts", "canonical_field": "start_ts_utc,end_ts_utc", "source_system": "RDC",
            "source_value": "ISO-8601", "target_value": "[start,end)", "source_unit": "timestamp", "canonical_unit": "UTC timestamp",
            "time_zone": "UTC", "formula": "active_in_hour = start < hour_end and (end is null or end > hour_start)",
            "detail": f"入库告警 {len(rdc_res.alarms)} 条；小时聚合行 {len(rdc_res.hourly)} 条；文本字段为不可信数据", "records_affected": len(rdc_res.alarms),
        }
    ]
    lineage_rows = pm_res.lineage + cm_res.lineage + rdc_lineage
    lineage_df = pd.DataFrame(lineage_rows) if lineage_rows else pd.DataFrame(columns=["lineage_id", "date"])
    lineage_path = write_partition(lineage_df, settings.gold_dir, "mapping_lineage", day_s)
    result.lineage_count = len(lineage_df)

    audits = pm_res.audits + cm_res.audits + rdc_res.audits
    for a in audits:
        a.run_id = run_id
    audit_rows = [a.to_row() for a in audits]
    metric_cols = ["run_id", "target_date", "dataset", "step", "step_order", "rows_before", "rows_after", "repaired", "quarantined", "conflicts", "added", "issues_detected", "issue_ratio", "duration_ms", "status", "notes"]
    metrics_df = pd.DataFrame(audit_rows)[metric_cols] if audit_rows else pd.DataFrame(columns=metric_cols)
    metrics_path = write_partition(metrics_df, settings.gold_dir, "etl_step_metrics", day_s)
    # 兼容旧视图名称
    write_partition(metrics_df, settings.gold_dir, "etl_step_audit", day_s)
    result.step_count = len(audits)
    result.conflict_count = int(sum(a.conflicts for a in audits))
    result.total_steps_duration_ms = float(metrics_df["duration_ms"].sum()) if not metrics_df.empty else 0.0

    result.hashes["pm_hourly"] = content_hash(pm_res.silver)
    result.hashes["dq_issues"] = content_hash(all_dq)
    result.hashes["quarantine_records"] = content_hash(qrec_df)
    result.hashes["mapping_lineage"] = content_hash(lineage_df)
    if store is not None:
        if record_metadata:
            for a in audits:
                store.record_step(
                    run_id, a.target_date, a.dataset, a.step, a.step_order, rows_before=a.rows_before, rows_after=a.rows_after,
                    repaired=a.repaired, quarantined=a.quarantined, added=a.added, issues_detected=a.issues_detected,
                    issue_ratio=a.issue_ratio, duration_ms=a.duration_ms, status=a.status, conflicts=a.conflicts, notes=a.notes,
                )
        _register_version(store, "pm_hourly", day_s, pm_res.silver, pm_path, run_id)
        _register_version(store, "dq_issues", day_s, all_dq, dq_path, run_id)
        _register_version(store, "quarantine_records", day_s, qrec_df, qrec_path, run_id)
        _register_version(store, "etl_step_metrics", day_s, metrics_df, metrics_path, run_id)
        _register_version(store, "mapping_lineage", day_s, lineage_df, lineage_path, run_id)
        _register_version(store, "rdc_alarms", day_s, rdc_res.alarms, rdc_alarm_path, run_id)
        _register_version(store, "rdc_alarm_hourly", day_s, rdc_res.hourly, rdc_hour_path, run_id)
        _register_version(store, "cm_config_history", day_s, cm_res.config_history, settings.silver_dir / "cm_config_history" / "part.parquet", run_id)
        _register_version(store, "cm_neighbor_history", day_s, cm_res.neighbor_history, settings.silver_dir / "cm_neighbor_history" / "part.parquet", run_id)
        _register_version(store, "cm_config_versions_all", day_s, cm_res.config_versions_today, settings.silver_dir / "cm_config_versions_all" / f"dt={day_s}" / "part.parquet", run_id)
        _register_version(store, "cm_neighbor_versions_all", day_s, cm_res.neighbor_versions_today, settings.silver_dir / "cm_neighbor_versions_all" / f"dt={day_s}" / "part.parquet", run_id)
        store.set_watermark("pm_hourly", day_s)
        store.set_watermark("dq_issues", day_s)

    log_event(
        logger, "etl date done", target_date=day_s, run_id=run_id, silver=result.silver_counts, dq=result.dq_counts,
        quarantine=result.quarantine_counts, conflicts=result.conflict_count, lineage=result.lineage_count,
        steps=result.step_count, duration_ms=round(result.total_steps_duration_ms, 1),
    )
    return result


def available_etl_dates(settings: Settings) -> list[str]:
    return list_partition_dates(settings.silver_dir, "pm_hourly")
