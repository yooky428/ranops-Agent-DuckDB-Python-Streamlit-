"""可复现、可审计、幂等的端到端流水线：数据字典 → ETL → 分析 → 规则 → 日报 → 元数据登记。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from raninsight.analytics import build_cell_daily_trend, build_daily_cell_kpi, build_tech_daily_kpi, build_tech_hour_profile
from raninsight.config import DICTIONARY_VERSION, Settings
from raninsight.etl import AuditCollector, enrich_pm_with_cm, etl_cm, etl_pm, etl_rdc
from raninsight.logging_utils import setup_logging
from raninsight.reports import generate_reports
from raninsight.rules import generate_advice
from raninsight.storage import (
    content_hash,
    finish_run,
    load_dictionary_yaml,
    record_audits,
    record_dataset_version,
    record_dq_issues,
    register_dictionary,
    start_run,
    write_dictionary_markdown,
    write_parquet,
)


def _new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


def run_pipeline(settings: Settings, command: str = "run", report_date: str | None = None, dry_run: bool = False, log_level: str = "INFO") -> dict[str, Any]:
    log = setup_logging(settings.logs_dir, log_level)
    t0 = time.perf_counter()
    settings.ensure_dirs()
    manifest = settings.read_manifest()
    report_date = report_date or manifest.get("report_date", "2026-12-17")
    cells_path = settings.raw_dir / "master" / "cells.csv"
    if not cells_path.exists():
        raise FileNotFoundError(f"缺少小区主数据 {cells_path}，请先运行 generate-data")

    run_id = _new_run_id()
    if dry_run:
        plan = ["register_dictionary", "etl_cm", "etl_rdc", "etl_pm", "enrich_pm_with_cm", "daily_cell_kpi", "tech_daily_kpi", "tech_hour_profile", "cell_daily_trend", "rules", "cell_ranking", "reports"]
        log.info("dry-run：计划执行 %s，报告日期 %s，未写入任何文件", plan, report_date)
        return {"run_id": run_id, "dry_run": True, "plan": plan, "report_date": report_date}

    start_run(settings, run_id, command)
    log.info("流水线开始 run_id=%s command=%s report_date=%s", run_id, command, report_date)
    try:
        dictionary = load_dictionary_yaml(settings.dictionary_path)
        register_dictionary(settings, dictionary)
        dict_md = write_dictionary_markdown(settings)
        log.info("数据字典已注册（版本 %s）并输出 %s", dictionary.get("version", DICTIONARY_VERSION), dict_md)

        cells = pd.read_csv(cells_path)
        write_parquet(cells, settings.processed_dir / "cells.parquet")

        cm_res = etl_cm(settings, cells)
        rdc_res = etl_rdc(settings, cells)
        pm_res = etl_pm(settings, cells, manifest)
        cm_audit_rows = len(pm_res["audit"])
        join_collector = AuditCollector("PM")
        join_collector.order = cm_audit_rows
        pm = enrich_pm_with_cm(pm_res["pm"], cm_res["cm"], join_collector)
        audits = pd.concat([cm_res["audit"], rdc_res["audit"], pm_res["audit"], join_collector.frame()], ignore_index=True)
        dq = pd.concat([cm_res["dq"], rdc_res["dq"], pm_res["dq"]], ignore_index=True)

        # 写入 processed 与 quarantine
        datasets: dict[str, pd.DataFrame] = {
            "pm_hourly": pm, "cm_config": cm_res["cm"], "rdc_alarms": rdc_res["rdc"],
            "etl_audit": audits, "dq_issues": dq,
        }
        write_parquet(pm, settings.processed_dir / "pm_hourly.parquet")
        write_parquet(cm_res["cm"], settings.processed_dir / "cm_config.parquet")
        write_parquet(rdc_res["rdc"], settings.processed_dir / "rdc_alarms.parquet")
        write_parquet(audits, settings.processed_dir / "etl_audit.parquet")
        write_parquet(dq, settings.processed_dir / "dq_issues.parquet")
        for ds, q in [("pm", pm_res["quarantine"]), ("cm", cm_res["quarantine"]), ("rdc", rdc_res["quarantine"])]:
            if not q.empty:
                write_parquet(q, settings.quarantine_dir / f"{ds}_quarantine.parquet")
            else:
                write_parquet(pd.DataFrame({"dataset": [], "reason": []}), settings.quarantine_dir / f"{ds}_quarantine.parquet")

        record_audits(settings, audits, run_id)
        record_dq_issues(settings, dq)

        # 分析
        log.info("开始聚合与异常检测")
        daily = build_daily_cell_kpi(pm, rdc_res["rdc"])
        tech_daily = build_tech_daily_kpi(daily)
        hour_profile = build_tech_hour_profile(pm)
        trend = build_cell_daily_trend(daily)
        advice, ranking = generate_advice(trend, report_date)
        datasets.update({
            "daily_cell_kpi": daily, "tech_daily_kpi": tech_daily, "tech_hour_profile": hour_profile,
            "cell_daily_trend": trend, "optimization_advice": advice, "cell_ranking": ranking,
        })
        for name in ["daily_cell_kpi", "tech_daily_kpi", "tech_hour_profile", "cell_daily_trend", "optimization_advice", "cell_ranking"]:
            write_parquet(datasets[name], settings.processed_dir / f"{name}.parquet")

        # 登记数据版本（内容哈希，用于幂等校验）
        for name, frame in datasets.items():
            record_dataset_version(settings, name, settings.processed_dir / f"{name}.parquet", len(frame), frame)

        # 日报
        html_path, xlsx_path = generate_reports(settings, report_date)

        elapsed = time.perf_counter() - t0
        summary: dict[str, Any] = {
            "run_id": run_id, "report_date": report_date, "elapsed_sec": round(elapsed, 2),
            "cells": int(len(cells)), "pm_rows": int(len(pm)), "cm_rows": int(len(cm_res["cm"])), "rdc_rows": int(len(rdc_res["rdc"])),
            "imputed_rows": int(pm["is_imputed"].sum()), "quarantine_rows": int(sum(len(x["quarantine"]) for x in (pm_res, cm_res, rdc_res))),
            "dq_issues": int(len(dq)), "audit_steps": int(len(audits)),
            "cases": int(len(advice)), "recent_cases": int((advice["end_date"] >= (pd.Timestamp(report_date) - pd.Timedelta(days=13)).strftime("%Y-%m-%d")).sum()) if not advice.empty else 0,
            "html_report": str(html_path), "excel_report": str(xlsx_path),
            "dataset_hashes": {name: content_hash(frame) for name, frame in datasets.items()},
        }
        finish_run(settings, run_id, "success", summary)
        log.info("流水线完成 run_id=%s 耗时 %.2fs：PM %d 行，案例 %d 个，日报 %s", run_id, elapsed, len(pm), len(advice), html_path)
        return summary
    except Exception as exc:
        log.exception("流水线失败 run_id=%s: %s", run_id, exc)
        finish_run(settings, run_id, "failed", {"error": str(exc)})
        raise
