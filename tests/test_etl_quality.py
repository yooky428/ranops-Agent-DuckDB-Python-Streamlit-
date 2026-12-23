from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest


def _truth(env) -> dict:
    return json.loads((env.settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))


def test_pm_silver_grid_counters_ratios_and_band(env, gold, contracts) -> None:
    pm = gold["pm_silver"]
    assert len(pm) == 50 * 30 * 24
    assert pm["date"].nunique() == 30 and not pm.duplicated(subset=["cell_id", "ts_utc"]).any()
    assert pm.groupby(["date", "cell_id"]).size().eq(24).all()
    assert sorted(pm["tech"].unique().tolist()) == ["GSM", "LTE", "NR", "UMTS"]
    assert pm["band"].nunique() >= 8
    assert set(contracts.counter_names()) <= set(pm.columns)
    # 比率必须等于分子/分母重算（而非原始报告率）
    row = pm.dropna(subset=["res_used", "res_available"]).iloc[0]
    assert row["resource_utilization_rate"] == pytest.approx(row["res_used"] / row["res_available"], abs=1e-9)
    row2 = pm.dropna(subset=["access_successes", "access_attempts"]).iloc[0]
    assert row2["access_success_rate"] == pytest.approx(row2["access_successes"] / row2["access_attempts"], abs=1e-9)
    for m in ("resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate"):
        vals = pm[m].dropna()
        assert vals.between(0, 1).all(), m
    gsm = pm[pm["tech"] == "GSM"]
    assert gsm["dl_thpt_kbps"].isna().all() and gsm["ul_thpt_kbps"].isna().all()
    non_gsm = pm[pm["tech"] != "GSM"]
    assert non_gsm.loc[~non_gsm["has_unfilled_gap"].astype(bool) & ~non_gsm["has_unfilled_metric"].astype(bool), "dl_thpt_kbps"].notna().all()


def test_unit_mixed_rows_are_converted_to_kbps_with_lineage(env, gold) -> None:
    truth = _truth(env)
    units = [d for d in truth["dq_injections"] if d["issue_type"] == "unit_mixed"]
    assert len(units) == 90
    factors = {"Kbps": 1.0, "Mbps": 1000.0, "bps": 0.001}
    silver = gold["pm_silver"].copy()
    silver["ts_key"] = pd.to_datetime(silver["ts_utc"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    for d in units[:10]:
        bronze = pd.read_parquet(env.settings.bronze_dir / "pm_raw" / f"dt={d['date']}" / "part.parquet")
        raw = bronze[(bronze["cell_id"] == d["cell_id"]) & (bronze["ts"] == d["ts_utc"])]
        assert len(raw) == 1
        unit = raw["thpt_unit"].iloc[0]
        assert unit in ("Mbps", "bps")
        srow = silver[(silver["cell_id"] == d["cell_id"]) & (silver["ts_key"] == d["ts_utc"])]
        assert len(srow) == 1
        assert srow["dl_thpt_kbps"].iloc[0] == pytest.approx(float(raw["dl_thpt"].iloc[0]) * factors[unit], rel=1e-5)
        assert srow["ul_thpt_kbps"].iloc[0] == pytest.approx(float(raw["ul_thpt"].iloc[0]) * factors[unit], rel=1e-5)
        assert srow["dl_thpt_kbps"].iloc[0] < 400000
    lin = gold["lineage"]
    uc = lin[(lin["mapping_type"] == "unit_conversion") & (lin["source_value"] == "all")]
    assert set(uc["source_unit"]) == {"Kbps", "Mbps", "bps"}
    mb = uc[uc["source_unit"] == "Mbps"]
    row = mb.iloc[0]
    assert row["canonical_unit"] == "Kbps" and int(mb["records_affected"].sum()) >= 30 and "conversions" in row["formula"]
    assert any("1000" in d for d in uc["detail"])


def test_exact_duplicates_deleted_and_conflicts_quarantined_not_silently_resolved(env, gold) -> None:
    truth = _truth(env)
    dq = gold["dq"]
    qr = gold["quarantine_records"]
    assert len(dq[dq["issue_type"] == "duplicate"]) == 90
    assert set(dq.loc[dq["issue_type"] == "duplicate", "action"]) == {"deduplicated"}
    conflict_truth = [d for d in truth["dq_injections"] if d["issue_type"] == "conflict"]
    assert len(conflict_truth) == 30
    c_dq = dq[dq["issue_type"] == "conflict"]
    assert len(c_dq) == 30 and set(c_dq["action"]) == {"quarantined_conflict"}
    # 冲突组的两条记录（原记录 + 冲突副本）全部隔离，未静默择一
    pm_q = qr[(qr["dataset"] == "pm") & (qr["reason"] == "business_key_conflict")]
    assert len(pm_q) == 60
    for d in conflict_truth[:5]:
        hit = c_dq[(c_dq["cell_id"] == d["cell_id"]) & (c_dq["ts_utc"] == d["ts_utc"])]
        assert len(hit) == 1 and "quarantine_all_and_record_conflict" in hit["detail"].iloc[0]
        assert len(pm_q[(pm_q["cell_id"] == d["cell_id"]) & (pm_q["ts_utc"] == d["ts_utc"])]) == 2
        # 冲突小时在 Silver 中为补齐网格行，不得携带任一冲突值充当观测
        s = gold["pm_silver"]
        ts_str = pd.to_datetime(s["ts_utc"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        srow = s[(s["cell_id"] == d["cell_id"]) & (ts_str == d["ts_utc"])]
        assert len(srow) == 1 and bool(srow["is_added_row"].iloc[0])


def test_single_metric_missing_keeps_row_and_flags(env, gold) -> None:
    truth = _truth(env)
    mm = [d for d in truth["dq_injections"] if d["issue_type"] == "metric_missing"]
    assert len(mm) == 60
    dq = gold["dq"][gold["dq"]["issue_type"] == "metric_missing"]
    assert len(dq) == 60 and set(dq["action"]) <= {"imputed_flagged", "left_null"}
    assert (dq["action"] == "imputed_flagged").any() and (dq["action"] == "left_null").any()
    pm = gold["pm_silver"].copy()
    pm["ts_key"] = pd.to_datetime(pm["ts_utc"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    flagged_rows = 0
    for d in mm[:25]:
        srow = pm[(pm["cell_id"] == d["cell_id"]) & (pm["ts_key"] == d["ts_utc"])]
        assert len(srow) == 1
        r = srow.iloc[0]
        assert bool(r["is_added_row"]) is False  # 原行保留
        kpi = {"dl_thpt": "dl_thpt_kbps"}.get(d["column"], d["column"])
        assert bool(r[f"metric_missing_{kpi}"]) is True
        if bool(r[f"imputed_{kpi}"]):
            assert pd.notna(r[kpi])  # 插补后已打标
        flagged_rows += 1
    assert flagged_rows == 25
    # 全表不存在“未打标却被插补”的缺失值：is_added_row=False 且单元格为空的非适用场景只能是未填充(metric_missing=True)
    added = pm[pm["is_added_row"].astype(bool)]
    assert len(added) > 0 and added["is_imputed_any"].astype(bool).any() and added["has_unfilled_gap"].astype(bool).any()
    missing_total_truth = [d for d in truth["dq_injections"] if d["issue_type"] == "missing" and d["dataset"] == "pm"]
    assert len(gold["dq"][gold["dq"]["issue_type"] == "missing"]) == len(missing_total_truth) == 180


def test_row_missing_imputation_and_real_missing_truth(env, gold) -> None:
    dq = gold["dq"][gold["dq"]["issue_type"] == "missing"]
    assert set(dq["action"]) == {"imputed_flagged", "left_null"}
    pm = gold["pm_silver"]
    # 每个 imputed_<metric> 标记都对应真实补齐值；未标记的补齐行不得含插补值
    for k in gold_pm_kpis(gold):
        flagged = pm[pm[f"imputed_{k}"].astype(bool)]
        assert flagged[k].notna().all(), k
        if k in ("dl_thpt_kbps", "ul_thpt_kbps"):
            assert not flagged["tech"].eq("GSM").any()
    assert not (pm["is_imputed_any"].astype(bool) & (pm[gold_pm_imputed_cols(pm)].sum(axis=1) == 0)).any()


def gold_pm_kpis(gold) -> list[str]:
    cols = [c for c in gold["pm_silver"].columns if c.startswith("imputed_") and c != "imputed_any"]
    return [c.replace("imputed_", "") for c in cols]


def gold_pm_imputed_cols(pm) -> list[str]:
    return [c for c in pm.columns if c.startswith("imputed_") and c != "imputed_any"]


def test_dq_detection_matches_truth_keys(env, gold) -> None:
    truth = _truth(env)
    dq = gold["dq"]
    tr = pd.DataFrame(truth["dq_injections"])
    assert len(tr) == 769 and len(dq) == 769
    row_tr = tr[tr["row_level"]]
    file_det = dq[(dq["issue_type"] == "schema_error") & (dq["cell_id"] == "") & (dq["ts_utc"] == "")]
    row_det = dq.drop(index=file_det.index)
    tr_keys = set(zip(row_tr["issue_type"], row_tr["cell_id"].astype(str), row_tr["ts_utc"].astype(str)))
    det_keys = set(zip(row_det["issue_type"], row_det["cell_id"].astype(str), row_det["ts_utc"].astype(str)))
    assert tr_keys == det_keys
    assert dq["dq_id"].is_unique
    file_tr = tr[~tr["row_level"]]
    assert len(file_tr) == 3 and set(file_tr["source_file"]) == set(file_det["source_file"].unique())
    # 所有隔离行均进入 quarantine_records（含原因、步骤与原始 JSON）
    qr = gold["quarantine_records"]
    assert len(qr) >= 280 and qr["quarantine_id"].is_unique
    assert {"dataset", "step", "reason", "issue_type", "record_json", "cell_id", "ts_utc"} <= set(qr.columns)
    assert set(qr["dataset"]) == {"pm", "cm_config", "cm_neighbors", "rdc"}
    for r in qr["record_json"].head(20):
        assert isinstance(json.loads(r), dict)


def test_stale_cm_quarantined_and_asof_stale_gap(env, gold) -> None:
    dq = gold["dq"]
    assert len(dq[dq["issue_type"] == "stale_cm"]) == 15
    all_cfg = pd.read_parquet(env.settings.silver_dir / "cm_config_versions_all")
    stale = all_cfg[all_cfg["is_stale"].astype(bool)]
    assert len(stale) == 3 and set(stale["cell_id"]) == {"LTE_013", "NR_012", "GSM_010"}
    qr = gold["quarantine_records"]
    assert len(qr[(qr["dataset"] == "cm_config") & (qr["reason"] == "stale_cm")]) == 3
    hist = gold["cm_history"]
    lte13 = hist[hist["cell_id"] == "LTE_013"].sort_values("valid_from")
    assert len(lte13) == 2  # 过期版本不进入可信历史，留下有效区间空窗
    assert lte13["valid_to"].iloc[0] == "2026-11-22T00:00:00Z" and lte13["valid_from"].iloc[1] == "2026-11-27T00:00:00Z"
    ch_1124 = pd.read_parquet(env.settings.gold_dir / "cell_hourly" / "dt=2026-11-24" / "part.parquet")
    row = ch_1124[(ch_1124["cell_id"] == "LTE_013") & (ch_1124["ts_utc"] == "2026-11-24T12:00:00Z")]
    assert len(row) == 1 and bool(row["cm_is_stale"].iloc[0]) is True
    normal = ch_1124[(ch_1124["cell_id"] == "LTE_004") & (ch_1124["ts_utc"] == "2026-11-24T12:00:00Z")]
    assert bool(normal["cm_is_stale"].iloc[0]) is False
    ch_1201 = pd.read_parquet(env.settings.gold_dir / "cell_hourly" / "dt=2026-12-01" / "part.parquet")
    after = ch_1201[(ch_1201["cell_id"] == "LTE_013") & (ch_1201["ts_utc"] == "2026-12-01T12:00:00Z")]
    assert bool(after["cm_is_stale"].iloc[0]) is False


def test_validity_history_config_and_neighbor_changes(gold) -> None:
    hist = gold["cm_history"]
    lte11 = hist[hist["cell_id"] == "LTE_011"].sort_values("valid_from")
    assert len(lte11) == 2 and list(lte11["tilt_deg"].round(2)) == [3.0, 9.0] and list(lte11["tx_power_dbm"].round(2)) == [42.0, 40.0]
    assert lte11["valid_from"].iloc[1] == "2026-12-05T00:00:00Z" and lte11["valid_to"].iloc[0] == "2026-12-05T00:00:00Z"
    nr5 = hist[hist["cell_id"] == "NR_005"].sort_values("valid_from")
    assert len(nr5) == 2 and nr5["valid_from"].iloc[1] == "2026-11-27T00:00:00Z"
    assert len(hist[hist["cell_id"] == "LTE_001"]) == 1
    nb = gold["nb_history"]
    gsm9 = nb[nb["cell_id"] == "GSM_009"].sort_values("valid_from")
    assert len(gsm9) == 2 and gsm9["removed_neighbors"].iloc[1] != "" and gsm9["neighbor_count"].iloc[0] == 5 and gsm9["neighbor_count"].iloc[1] == 4
    assert len(nb[nb["cell_id"] == "LTE_001"]) == 1


def test_rdc_intervals_unknown_quarantined_and_active_hour_counts(env, gold) -> None:
    rdc = gold["rdc_alarms"]
    hourly = gold["rdc_hourly"]
    assert int((~rdc["is_known_code"].astype(bool)).sum()) == 61
    assert len(gold["dq"][gold["dq"]["issue_type"] == "unknown_alarm_code"]) == 61
    assert int(hourly["alarm_total_cnt"].sum()) > int(rdc["is_known_code"].astype(bool).sum())  # 区间跨小时持续计数
    codes = ",".join(hourly["alarm_codes"].astype(str).tolist())
    for bad in ("RDC-9999", "RDC-8888", "RDC-7777", "RDC-9001"):
        assert bad not in codes
    # 退服告警区间 02:00~11:00 在 02..10 共 9 个小时均为活动告警，仅 02 时 started=1
    g = hourly[(hourly["cell_id"] == "GSM_004") & (hourly["date"] == "2026-12-02") & hourly["alarm_outage_cnt"].gt(0)].sort_values("ts_utc")
    assert len(g) == 9
    assert g["ts_utc"].iloc[0] == "2026-12-02T02:00:00Z" and g["ts_utc"].iloc[-1] == "2026-12-02T10:00:00Z"
    assert int(g["alarm_started_cnt"].iloc[0]) >= 1 and int(g["alarm_total_cnt"].iloc[0]) >= 1  # 同时段可能叠加其他背景告警
    alarm = rdc[(rdc["cell_id"] == "GSM_004") & (rdc["alarm_code"] == "RDC-1001")].iloc[0]
    assert alarm["start_ts_utc"] == "2026-12-02T02:00:00Z" and alarm["end_ts_utc"] == "2026-12-02T11:00:00Z" and bool(alarm["is_open"]) is False
    n8 = hourly[(hourly["cell_id"] == "NR_008") & (hourly["date"] == "2026-12-16") & hourly["alarm_outage_cnt"].gt(0)]
    assert len(n8) == 9


def test_etl_step_metrics_quarantine_records_and_lineage(gold) -> None:
    sm = gold["step_metrics"]
    qr = gold["quarantine_records"]
    lin = gold["lineage"]
    need = {"dataset", "step", "rows_before", "rows_after", "repaired", "quarantined", "conflicts", "added", "issues_detected", "issue_ratio", "duration_ms", "notes"}
    assert need <= set(sm.columns) and len(sm) == 30 * 27
    expected_steps = {
        "pm": ["bronze_load", "schema_validation", "timestamp_alignment", "exact_deduplicate", "conflict_resolution", "unit_normalization", "range_validation", "time_axis_alignment", "metric_missing_handling"],
        "cm_config": ["bronze_load", "schema_validation", "exact_deduplicate", "conflict_resolution", "staleness_check", "history_build"],
        "cm_neighbors": ["bronze_load", "schema_validation", "exact_deduplicate", "conflict_resolution", "staleness_check", "history_build"],
        "rdc": ["bronze_load", "schema_validation", "exact_deduplicate", "conflict_resolution", "code_validation", "hourly_interval_aggregation"],
    }
    for ds, steps in expected_steps.items():
        got = sm[sm["dataset"] == ds].sort_values("step_order")["step"].drop_duplicates().tolist()
        assert got == steps, ds
    assert int(sm["conflicts"].sum()) == 30
    assert np.allclose((sm["issues_detected"] / sm["rows_before"].clip(lower=1)).round(6), sm["issue_ratio"].round(6))
    assert (sm["duration_ms"] >= 0).all()
    assert len(qr) == 280 and set(qr["reason"]) >= {"business_key_conflict", "stale_cm", "unknown_alarm_code", "critical_dimension_or_schema_invalid"}
    types = set(lin["mapping_type"])
    assert {"unit_conversion", "time_alignment", "kpi_formula", "time_validity", "freshness", "missing_policy", "alarm_interval", "dimension_enrichment"} <= types
    assert lin["lineage_id"].is_unique
