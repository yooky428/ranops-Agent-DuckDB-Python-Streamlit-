from __future__ import annotations

import sqlite3

import pandas as pd

from ranops.pipeline import run_pipeline
from ranops.storage.lake import content_hash, read_dataset, read_partition


def _snapshot(settings) -> dict[str, tuple[int, str]]:
    tables = {
        "pm_hourly": read_dataset(settings.silver_dir, "pm_hourly"),
        "dq_issues": read_dataset(settings.gold_dir, "dq_issues"),
        "cell_hourly_1217": read_partition(settings.gold_dir, "cell_hourly", "2026-12-17"),
        "anomaly_hourly_1217": read_partition(settings.gold_dir, "anomaly_hourly", "2026-12-17"),
        "cell_daily_trend_1217": read_partition(settings.gold_dir, "cell_daily_trend", "2026-12-17"),
        "event_cases": pd.read_parquet(settings.gold_dir / "event_cases" / "part.parquet"),
        "recommendations": pd.read_parquet(settings.gold_dir / "recommendations" / "part.parquet"),
        "evidence": pd.read_parquet(settings.gold_dir / "evidence" / "part.parquet"),
    }
    return {k: (len(df), content_hash(df)) for k, df in tables.items()}


def _meta_counts(settings) -> dict[str, int]:
    con = sqlite3.connect(str(settings.metadata_db))
    try:
        out = {}
        for t in ("pipeline_runs", "etl_step_runs", "dataset_versions"):
            out[t] = int(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
        return out
    finally:
        con.close()


def test_rerun_same_date_is_idempotent_for_business_tables(env) -> None:
    settings = env.settings
    before = _snapshot(settings)
    meta_before = _meta_counts(settings)
    assert before["pm_hourly"][0] == 36000
    assert before["dq_issues"][0] == 769
    assert before["event_cases"][0] == 12

    s1 = run_pipeline(settings, mode="date", target_date="2026-12-17")
    s2 = run_pipeline(settings, mode="date", target_date="2026-12-17")
    assert s1["etl_dates"] == 1 and s2["etl_dates"] == 1
    assert s1["analytics"]["event_cases"] == 12 and s2["analytics"]["event_cases"] == 12

    after = _snapshot(settings)
    assert set(before) == set(after)
    for k in before:
        assert after[k][0] == before[k][0], f"{k} 行数变化"
        assert after[k][1] == before[k][1], f"{k} 内容哈希变化（重复执行产生了不同业务记录）"

    # 主键/业务键无重复
    pm = read_dataset(settings.silver_dir, "pm_hourly")
    assert not pm.duplicated(subset=["cell_id", "ts_utc"]).any()
    dq = read_dataset(settings.gold_dir, "dq_issues")
    assert dq["dq_id"].is_unique
    events = pd.read_parquet(settings.gold_dir / "event_cases" / "part.parquet")
    assert events["event_id"].is_unique
    recs = pd.read_parquet(settings.gold_dir / "recommendations" / "part.parquet")
    assert recs["recommendation_id"].is_unique
    ev = pd.read_parquet(settings.gold_dir / "evidence" / "part.parquet")
    assert ev["evidence_id"].is_unique

    # 元数据：运行历史追加 2 次成功运行，审计步骤追加 2×24 行，业务版本表按主键 upsert 不膨胀
    meta_after = _meta_counts(settings)
    assert meta_after["pipeline_runs"] == meta_before["pipeline_runs"] + 2
    assert meta_after["etl_step_runs"] == meta_before["etl_step_runs"] + 2 * 27
    assert meta_after["dataset_versions"] == meta_before["dataset_versions"]
    con = sqlite3.connect(str(settings.metadata_db))
    try:
        statuses = [r[0] for r in con.execute("SELECT status FROM pipeline_runs ORDER BY started_at DESC LIMIT 2").fetchall()]
        assert statuses == ["success", "success"]
        dup_versions = con.execute("SELECT COUNT(*) FROM (SELECT dataset, target_date FROM dataset_versions GROUP BY 1,2 HAVING COUNT(*) > 1)").fetchone()[0]
        assert dup_versions == 0
        # 同一天两次运行的审计步骤均存在且无重复业务记录
        n_steps_1217 = con.execute("SELECT COUNT(*) FROM etl_step_runs WHERE target_date='2026-12-17'").fetchone()[0]
        assert n_steps_1217 >= 2 * 27
    finally:
        con.close()

    # 报告可重复生成且文件存在
    assert (settings.reports_dir / "daily_report_2026-12-17.html").exists()
    assert (settings.reports_dir / "daily_report_2026-12-17.xlsx").exists()
