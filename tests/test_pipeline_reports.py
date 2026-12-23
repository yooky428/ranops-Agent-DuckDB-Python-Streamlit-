from __future__ import annotations

import json
import sqlite3

import pandas as pd

from raninsight import cli
from raninsight.pipeline import run_pipeline
from raninsight.storage import connect


def test_pipeline_outputs_and_metadata(full_project):
    settings, summary = full_project
    processed = settings.processed_dir
    expected_files = [
        "cells", "pm_hourly", "cm_config", "rdc_alarms", "dq_issues", "etl_audit", "daily_cell_kpi",
        "tech_daily_kpi", "tech_hour_profile", "cell_daily_trend", "optimization_advice", "cell_ranking",
    ]
    for name in expected_files:
        path = processed / f"{name}.parquet"
        assert path.exists() and path.stat().st_size > 0
    assert summary["pm_rows"] == 36000
    assert summary["cells"] == 50
    assert summary["cases"] == 10
    assert summary["recent_cases"] == 6
    assert summary["imputed_rows"] == 270
    assert summary["quarantine_rows"] == 120
    assert (settings.quarantine_dir / "pm_quarantine.parquet").exists()
    audit = pd.read_parquet(processed / "etl_audit.parquet")
    assert set(audit["dataset"]) == {"PM", "CM", "RDC"}
    assert set(audit.loc[audit["dataset"] == "PM", "step"]) >= {"schema_check", "deduplicate", "timestamp_align", "unit_unify", "range_validate", "time_axis_align", "missing_impute", "flag_suspicious_kpi", "join_cm"}
    assert ((audit["rows_before"] >= 0) & (audit["rows_after"] >= 0)).all()
    assert audit["issue_ratio"].between(0, 1).all()
    assert settings.metadata_db.exists()
    assert (settings.logs_dir / "raninsight.log").read_text(encoding="utf-8").strip() != ""
    with sqlite3.connect(settings.metadata_db) as conn:
        run = conn.execute("SELECT status, summary_json FROM pipeline_runs ORDER BY started_at DESC LIMIT 1").fetchone()
        assert run[0] == "success"
        assert json.loads(run[1])["pm_rows"] == 36000
        assert conn.execute("SELECT COUNT(*) FROM dq_issues").fetchone()[0] == len(pd.read_parquet(processed / "dq_issues.parquet"))
        assert conn.execute("SELECT COUNT(*) FROM data_dictionary").fetchone()[0] >= 20
        versions = dict(conn.execute("SELECT dataset, content_hash FROM dataset_versions").fetchall())
    for k, h in summary["dataset_hashes"].items():
        assert versions[k] == h
    # 处理结果中已包含 CM 关联与 RDC 汇总指标
    pm = pd.read_parquet(processed / "pm_hourly.parquet")
    assert pm["tx_power_dbm"].notna().all()
    daily = pd.read_parquet(processed / "daily_cell_kpi.parquet")
    assert daily["alarm_count"].sum() == len(pd.read_parquet(processed / "rdc_alarms.parquet"))


def test_pipeline_idempotent_rerun(full_project):
    settings, first = full_project
    second = run_pipeline(settings)
    def stable(h):  # etl_audit 含运行耗时 duration_ms，非业务数据
        return {k: v for k, v in h.items() if k != "etl_audit"}
    assert stable(second["dataset_hashes"]) == stable(first["dataset_hashes"])
    assert second["pm_rows"] == first["pm_rows"]
    assert second["cases"] == first["cases"]
    with connect(settings) as conn:
        dq_count = conn.execute("SELECT COUNT(*) FROM dq_issues").fetchone()[0]
        versions = dict(conn.execute("SELECT dataset, content_hash FROM dataset_versions").fetchall())
    assert dq_count == first["dq_issues"]
    for name, h in second["dataset_hashes"].items():
        assert versions[name] == h
    pm = pd.read_parquet(settings.processed_dir / "pm_hourly.parquet")
    assert len(pm) == 36000 and not pm.duplicated(["cell_id", "ts_utc"]).any()
    adv = pd.read_parquet(settings.processed_dir / "optimization_advice.parquet")
    assert not adv.duplicated(["case_id"]).any()


def test_html_and_excel_reports(full_project):
    settings, _ = full_project
    report_date = settings.read_manifest()["report_date"]
    html_path = settings.reports_dir / f"daily_report_{report_date}.html"
    xlsx_path = settings.reports_dir / f"daily_report_{report_date}.xlsx"
    assert html_path.exists() and xlsx_path.exists()
    html = html_path.read_text(encoding="utf-8")
    for section in ["运营摘要", "数据覆盖率与质量状态", "重点异常案例", "制式 KPI 趋势", "CM 关键变更", "人工待办", "方法、单位、规则版本与免责声明", "免责声明"]:
        assert section in html
    assert "NR_010" in html and "R-OUT-001" in html
    assert "2026-12-17" in html and "Asia/Shanghai" in html
    for banned in ["恶化严重", "效果显著"]:
        assert banned not in html
    assert "<svg" in html and "<table" in html
    # Excel 多 Sheet 与数值内容
    excel = pd.ExcelFile(xlsx_path)
    for sheet in ["概览", "ETL审计", "数据质量问题", "重点异常案例", "小区风险排行", "制式KPI趋势", "CM配置变更", "告警记录"]:
        assert sheet in excel.sheet_names
    cases = pd.read_excel(xlsx_path, sheet_name="重点异常案例")
    assert {"case_id", "cell_id", "rule_id", "evidence", "possible_cause", "advice", "validation", "rollback"} <= set(cases.columns)
    assert len(cases) == 6
    assert "NR_010" in set(cases["cell_id"])
    audit = pd.read_excel(xlsx_path, sheet_name="ETL审计")
    assert {"rows_before", "rows_after", "issue_ratio_pct", "quarantined"} <= set(audit.columns)
    cm = pd.read_excel(xlsx_path, sheet_name="CM配置变更")
    assert "NR_006" in set(cm["cell_id"])
    assert cm["related_case"].astype(str).str.contains("R-CFG-001").any()
    rank = pd.read_excel(xlsx_path, sheet_name="小区风险排行")
    assert rank["cell_id"].iloc[0] in {"NR_010", "NR_006", "GSM_005"}
    overview = pd.read_excel(xlsx_path, sheet_name="概览")
    assert len(overview) >= 10


def test_advice_contains_structured_actions(full_project):
    settings, _ = full_project
    advice = pd.read_parquet(settings.processed_dir / "optimization_advice.parquet")
    rank = pd.read_parquet(settings.processed_dir / "cell_ranking.parquet")
    assert advice["rule_id"].nunique() == 6
    for r in advice.itertuples():
        acts = json.loads(r.actions_json)
        assert isinstance(acts, list) and len(acts) >= 2
        assert r.validation and r.rollback and r.evidence
        assert "疑似" in r.possible_cause
        assert r.confidence_label in {"高", "中", "低"}
    assert len(rank) == 50
    assert (rank.head(10)["risk_score"] >= 80).all()


def test_cli_dry_run_and_report(full_project, monkeypatch, capsys):
    settings, _ = full_project
    report_date = settings.read_manifest()["report_date"]
    monkeypatch.chdir(settings.root)
    assert cli.main(["run", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert '"dry_run": true' in out and "cell_daily_trend" in out
    assert cli.main(["report", "--report-date", report_date]) == 0
    out = capsys.readouterr().out
    assert f"daily_report_{report_date}.html" in out
    assert (settings.reports_dir / f"daily_report_{report_date}.html").exists()
    assert cli.main(["report", "--report-date", "2099-01-01"]) != 0
