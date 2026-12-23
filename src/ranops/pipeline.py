"""端到端流水线编排：契约登记 → ETL → 分析/规则 → DuckDB 视图 → 日报；支持 --date / --backfill / --dry-run。"""

from __future__ import annotations

import time
from datetime import date
from typing import Any

import yaml

from ranops.analytics.engine import run_analytics
from ranops.config import Settings, parse_date
from ranops.contracts import ContractRegistry
from ranops.errors import ConfigError, NoDataError, RanopsError
from ranops.etl.pipeline import available_etl_dates, load_cells, raw_pm_dates, run_etl_date
from ranops.logging_utils import get_logger, log_event
from ranops.storage.dictionary import DataDictionary
from ranops.storage.duckdb_store import refresh_views
from ranops.storage.metadata import MetadataStore


def load_yaml(path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def resolve_backfill_range(spec: str) -> list[str]:
    """解析 --backfill START:END / START..END（含首尾，UTC 业务日）。"""
    text = str(spec).strip()
    sep = ":" if ":" in text else (".." if ".." in text else None)
    if sep is None:
        raise ConfigError("--backfill 需形如 START:END 或 START..END（含首尾日期）")
    start_s, end_s = [x.strip() for x in text.split(sep, 1)]
    try:
        start, end = date.fromisoformat(start_s), date.fromisoformat(end_s)
    except ValueError as exc:
        raise ConfigError(f"--backfill 日期格式非法: {spec}") from exc
    if end < start:
        raise ConfigError("--backfill 结束日期不能早于开始日期")
    if (end - start).days > 366:
        raise ConfigError("--backfill 单次范围不能超过 366 天")
    return [date.fromordinal(start.toordinal() + i).isoformat() for i in range((end - start).days + 1)]


def run_pipeline(
    settings: Settings, *, mode: str = "all", target_date: str | date | None = None,
    dates: list[str] | None = None, skip_reports: bool = False, dry_run: bool = False,
) -> dict[str, Any]:
    logger = get_logger("pipeline")
    t0 = time.perf_counter()
    dictionary = DataDictionary.load(settings.dictionary_path)
    contracts = ContractRegistry.from_settings(settings)
    anomaly_cfg = load_yaml(settings.anomaly_config_path)
    rules_cfg = load_yaml(settings.rules_path)
    manifest = settings.read_manifest()
    seed = int(manifest.get("seed", 0))

    if mode not in ("all", "date", "backfill"):
        raise ConfigError(f"未知流水线模式: {mode}")
    raw_dates = raw_pm_dates(settings)
    if not raw_dates:
        raise NoDataError("没有找到任何原始 PM 数据，请先执行 ranops generate-data")
    raw_set = set(raw_dates)
    report_date: date
    if mode == "date":
        if target_date is None:
            raise NoDataError("run --date 模式必须指定目标日期")
        td = parse_date(target_date)
        if td.isoformat() not in raw_set:
            raise NoDataError(f"目标日期 {td.isoformat()} 没有原始数据；可用日期范围 {raw_dates[0]} ~ {raw_dates[-1]}")
        etl_dates = [td.isoformat()]
        report_date = td
    elif mode == "backfill":
        if not dates:
            raise NoDataError("run --backfill 模式必须提供日期列表")
        missing = [d for d in dates if d not in raw_set]
        if missing:
            raise NoDataError(f"回填范围内以下日期缺少原始 PM 数据: {', '.join(missing[:8])}{' ...' if len(missing) > 8 else ''}")
        etl_dates = sorted(dict.fromkeys(dates))
        report_date = date.fromisoformat(etl_dates[-1])
    else:
        etl_dates = raw_dates
        report_date = date.fromisoformat(raw_dates[-1])

    if dry_run:
        plan = {
            "dry_run": True,
            "mode": mode,
            "contract_version": contracts.contract_version,
            "kpi_definition_version": contracts.kpi_version,
            "dates_to_process": etl_dates,
            "etl_date_count": len(etl_dates),
            "available_raw_dates": len(raw_dates),
            "report_date": report_date.isoformat(),
            "would_write": [] if skip_reports else [
                f"reports/daily_report_{report_date.isoformat()}.html", f"reports/daily_report_{report_date.isoformat()}.xlsx"
            ],
            "would_write_note": "dry-run 仅校验输入与计划，不写入 raw/lake/SQLite/报告，不启动运行记录",
        }
        log_event(logger, "pipeline dry-run", mode=mode, etl_dates=len(etl_dates), report_date=report_date.isoformat())
        return plan

    settings.ensure_dirs()
    store = MetadataStore(settings)
    store.init_schema()
    store.register_dictionary(dictionary.flatten_rows())
    contract_version, kpi_version = store.register_contracts(contracts, contracts.flatten_kpi_rows())
    rule_version = store.register_rules(rules_cfg)
    cells = load_cells(settings)
    command = "run-all" if mode == "all" else "run"
    run_id = store.start_run(command=command, mode=mode, target_date=etl_dates[0], cutoff_date=etl_dates[-1], seed=seed)
    started = time.perf_counter()
    summary: dict[str, Any] = {
        "run_id": run_id, "mode": mode, "seed": seed, "dictionary_version": dictionary.version,
        "contract_version": contract_version, "kpi_definition_version": kpi_version, "rule_version": rule_version,
    }
    try:
        etl_results = []
        for d_s in etl_dates:
            etl_results.append(run_etl_date(settings, dictionary, date.fromisoformat(d_s), run_id, cells=cells, store=store, contracts=contracts))
        available = available_etl_dates(settings)
        through = max(available)
        analytics_res = run_analytics(settings, dictionary, anomaly_cfg, rules_cfg, through_date=through, run_id=run_id, contracts=contracts)
        refresh_views(settings)
        report_paths: dict[str, str] = {}
        if not skip_reports:
            from ranops.reports.daily import generate_daily_reports

            report_paths = generate_daily_reports(
                settings, report_date, run_id=run_id, rule_version=rule_version, dictionary_version=dictionary.version
            )
        summary.update(
            {
                "etl_dates": len(etl_dates),
                "etl_date_from": etl_dates[0],
                "etl_date_to": etl_dates[-1],
                "etl_dq_total": sum(sum(r.dq_counts.values()) for r in etl_results),
                "etl_quarantine_records": sum(sum(r.quarantine_counts.values()) for r in etl_results),
                "etl_conflicts": sum(r.conflict_count for r in etl_results),
                "etl_lineage_rows": sum(r.lineage_count for r in etl_results),
                "through_date": through,
                "analytics": analytics_res.counts,
                "report_date": report_date.isoformat(),
                "reports": report_paths,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
        )
        store.finish_run(run_id, "success", duration_ms=(time.perf_counter() - started) * 1000.0, summary=summary)
        store.set_watermark("pipeline", through)
        log_event(logger, "pipeline success", **summary)
        return summary
    except RanopsError as exc:
        store.finish_run(run_id, "failed", duration_ms=(time.perf_counter() - started) * 1000.0, error=str(exc))
        log_event(logger, "pipeline failed", level=40, run_id=run_id, error=str(exc))
        raise
    except Exception as exc:  # noqa: BLE001
        store.finish_run(run_id, "failed", duration_ms=(time.perf_counter() - started) * 1000.0, error=f"{type(exc).__name__}: {exc}")
        log_event(logger, "pipeline crashed", level=40, run_id=run_id, error=f"{type(exc).__name__}: {exc}")
        raise
