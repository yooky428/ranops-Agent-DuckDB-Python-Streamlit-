from __future__ import annotations

from datetime import date

import duckdb

from ranops.copilot import metrics as M
from ranops.copilot.gold import contract_report
from ranops.copilot.scope import parse_question


def test_agentops_gold_contract_views_and_required_columns(env) -> None:
    rep = contract_report(env.settings)
    assert rep["ok"] is True
    assert rep["tables"]["kpi_hourly"]["rows"] > 0
    assert rep["tables"]["cell_config_history"]["rows"] > 0
    assert rep["tables"]["cell_neighbor_history"]["rows"] > 0
    assert rep["tables"]["alarm_episode"]["rows"] > 0
    for t, st in rep["tables"].items():
        assert st["missing_columns"] == [], t
        assert st["rows"] > 0, t
    con = duckdb.connect(str(env.settings.duckdb_path), read_only=True)
    try:
        cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='agentops' AND table_name='kpi_hourly'").fetchall()}
        for c in ("drop_count", "drop_attempt_count", "ho_success_count", "ho_attempt_count", "data_version"):
            assert c in cols
        # 计数器别名与上游计数器逐行一致
        mismatch = con.execute(
            "SELECT COUNT(*) FROM agentops.kpi_hourly WHERE drop_count IS DISTINCT FROM drop_abnormal "
            "OR drop_attempt_count IS DISTINCT FROM drop_total OR ho_success_count IS DISTINCT FROM ho_successes "
            "OR ho_attempt_count IS DISTINCT FROM ho_attempts"
        ).fetchone()[0]
        assert mismatch == 0
        cm_cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='agentops' AND table_name='cell_config_history'").fetchall()}
        assert {"valid_from", "valid_to", "data_version"} <= cm_cols
        nb_cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='agentops' AND table_name='cell_neighbor_history'").fetchall()}
        assert {"valid_from", "valid_to", "data_version"} <= nb_cols
        al_cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='agentops' AND table_name='alarm_episode'").fetchall()}
        assert {"alarm_id", "alarm_code", "severity", "start_time", "clear_time", "category", "data_version"} <= al_cols
        bad_dv = 0
        for t in ("kpi_hourly", "cell_config_history", "cell_neighbor_history", "alarm_episode"):
            bad_dv += con.execute(f"SELECT COUNT(*) FROM agentops.{t} WHERE data_version IS NULL OR data_version = ''").fetchone()[0]
        assert bad_dv == 0
    finally:
        con.close()


def test_metric_semantics_are_tech_specific_not_lte_leakage() -> None:
    assert M.metric_definition("coverage_dbm", "LTE")["label"] == "RSRP 覆盖电平"
    assert M.metric_definition("coverage_dbm", "GSM")["label"] == "RxLev 覆盖电平"
    assert M.metric_definition("coverage_dbm", "UMTS")["label"] == "RSCP 覆盖电平"
    assert M.metric_definition("coverage_dbm", "NR")["label"] == "SS-RSRP 覆盖电平"
    assert M.metric_definition("quality_db", "UMTS")["label"] == "Ec/Io 信号质量"
    assert M.metric_definition("resource_utilization_rate", "GSM")["label"].startswith("TCH")
    assert M.metric_definition("dl_thpt_kbps", "GSM")["applicable"] is False
    # 原生术语跨制式冲突
    hits = M.native_term_hits("看下 GSM_001 的 RSRP 和 SINR")
    reasons = [M.terms_mismatch(h, "GSM") for h in hits]
    assert all(r and "仅适用于" in r for r in reasons)
    assert M.terms_mismatch(M.native_term_hits("LTE_004 的 PRB 利用率")[0], "LTE") is None
    assert M.terms_mismatch(M.native_term_hits("NR_005 的 RSRP")[0], "NR") is not None  # NR 使用 SS-RSRP
    assert M.terms_mismatch(M.native_term_hits("GSM_001 的 TCH 占用率")[0], "GSM") is None


def test_scope_parser_flags_ambiguity_and_metric_mismatch() -> None:
    kw = {"data_start": date(2026, 11, 18), "data_end": date(2026, 12, 17)}
    s = parse_question("看下 GSM_001 的 RSRP", **kw)
    assert s["scope_status"] == "out_of_scope"
    assert any(a["type"] == "metric_tech_mismatch" for a in s["ambiguities"])
    s = parse_question("LTE_004 在 2026-12-01 20:00 的掉话率", **kw)
    assert s["scope_status"] == "needs_clarification"
    assert any(a["type"] == "timezone_ambiguous" for a in s["ambiguities"])
    s = parse_question("LTE_004 在 2026-12-01 至 2026-12-02 的资源利用率", **kw)
    assert s["scope_status"] == "ok"
    assert s["metrics"] == ["resource_utilization_rate"]
    assert s["time_window"]["start"] == "2026-12-01T00:00:00Z"
    assert s["time_window"]["end"] == "2026-12-03T00:00:00Z"
