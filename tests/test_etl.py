from __future__ import annotations

import json

import numpy as np
import pandas as pd

from raninsight.etl import AUDIT_COLUMNS, convert_to_kbps, enrich_pm_with_cm, etl_cm, etl_pm, etl_rdc


def test_convert_to_kbps_handles_mbps_kbps_and_nan():
    values = pd.Series(["100", "2.5", "300", "", "bad"])
    units = pd.Series(["kbps", "Mbps", "Kbps", "kbps", "kbps"])
    out = convert_to_kbps(values, units)
    assert out.iloc[0] == 100
    assert out.iloc[1] == 2500
    assert out.iloc[2] == 300
    assert np.isnan(out.iloc[3])
    assert np.isnan(out.iloc[4])


def test_pm_etl_cleaning_and_audit(small_raw):
    settings = small_raw
    cells = pd.read_csv(settings.raw_dir / "master" / "cells.csv")
    manifest = settings.read_manifest()
    res = etl_pm(settings, cells, manifest)
    pm, audit, dq, quarantine = res["pm"], res["audit"], res["dq"], res["quarantine"]

    # 输出为完整小时网格且业务键唯一
    assert len(pm) == 50 * 3 * 24 == 3600
    assert not pm.duplicated(["cell_id", "ts_utc"]).any()
    assert list(audit.columns) == AUDIT_COLUMNS
    expected_steps = [
        "extract", "schema_check", "deduplicate", "timestamp_align", "unit_unify",
        "range_validate", "time_axis_align", "missing_impute", "flag_suspicious_kpi",
    ]
    assert audit["step"].tolist() == expected_steps
    # 每一步都输出处理前后行数与问题占比
    for r in audit.itertuples():
        assert r.rows_before >= 0 and r.rows_after >= 0
        assert 0.0 <= r.issue_ratio <= 1.0
    assert audit.loc[audit["step"] == "extract", "rows_after"].iloc[0] == audit.loc[audit["step"] == "schema_check", "rows_before"].iloc[0]
    schema_row = audit.loc[audit["step"] == "schema_check"].iloc[0]
    assert schema_row["rows_before"] - schema_row["rows_after"] == schema_row["quarantined"] == schema_row["issues_detected"]

    # 范围合法性
    for col in ["prb_utilization", "drop_rate", "ho_success_rate"]:
        assert pm[col].between(0, 1).all()
    assert (pm["throughput_kbps"] > 0).all()
    assert pm["ts_utc"].dt.minute.eq(0).all()
    assert pm["ts_utc"].dt.date.astype(str).between(manifest["start_date"], manifest["end_date"]).all()

    # 刻意注入的问题类型均在 dq_issues 中留痕
    issue_types = set(dq["issue_type"])
    assert {"duplicate", "missing_row", "missing_value", "illegal_rate", "timestamp_shift", "schema_error", "unit_mixed"} <= issue_types
    assert (audit["quarantined"].sum() == len(quarantine)) and len(quarantine) > 0
    assert dq.loc[dq["issue_type"] == "illegal_rate", "action"].eq("quarantined").all()
    assert dq.loc[dq["issue_type"] == "duplicate", "action"].eq("deduplicated").all()

    # 与隐藏真值对齐：抽取若干注入记录验证被正确修复/隔离/标记
    truth = json.loads((settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))
    pm_truth = [t for t in truth["dq_injections"] if t["dataset"] == "PM"]
    dq_key = set(zip(dq["issue_type"], dq["cell_id"], dq["ts_utc"], strict=False))
    missing_truth = [t for t in pm_truth if t["issue_type"] == "missing_value"]
    assert missing_truth
    for t in missing_truth[:10]:
        row = pm.loc[(pm["cell_id"] == t["cell_id"]) & (pm["ts_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ") == t["ts_utc"])]
        assert len(row) == 1
        assert bool(row[f"imputed_{t['column']}"].iloc[0]) is True
        assert isinstance(row["imputed_metrics"].iloc[0], str) and t["column"] in row["imputed_metrics"].iloc[0]
        assert ("missing_value", t["cell_id"], t["ts_utc"]) in dq_key
    for t in [x for x in pm_truth if x["issue_type"] == "timestamp_shift"][:10]:
        assert ("timestamp_shift", t["cell_id"], t["ts_utc"]) in dq_key
    for t in [x for x in pm_truth if x["issue_type"] == "illegal_rate"][:10]:
        assert ("illegal_rate", t["cell_id"], t["ts_utc"]) in dq_key
    for t in [x for x in pm_truth if x["issue_type"] == "schema_error"][:10]:
        assert ("schema_error", t["cell_id"], t["ts_utc"]) in dq_key
    for t in [x for x in pm_truth if x["issue_type"] == "duplicate"][:10]:
        assert ("duplicate", t["cell_id"], t["ts_utc"]) in dq_key
    for t in [x for x in pm_truth if x["issue_type"] == "missing_row"][:10]:
        assert ("missing_row", t["cell_id"], t["ts_utc"]) in dq_key

    # 单位统一抽查：取一条未被其他注入修改的 Mbps 原始行，验证换算 ×1000
    day_s = manifest["start_date"]
    raw = pd.read_csv(settings.raw_dir / "pm" / f"dt={day_s}" / "part.csv", dtype=str, keep_default_na=False)
    mutated = {(t["cell_id"], t["ts_utc"]) for t in pm_truth if t["date"] == day_s}
    mbps = raw.loc[(raw["throughput_unit"] == "Mbps") & (raw["throughput"] != "")]
    checked = 0
    for r in mbps.itertuples():
        if (r.cell_id, r.ts) in mutated:
            continue
        match = pm.loc[(pm["cell_id"] == r.cell_id) & (pm["ts_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ") == r.ts)]
        if len(match) == 1:
            assert abs(float(match["throughput_kbps"].iloc[0]) - float(r.throughput) * 1000.0) / (float(r.throughput) * 1000.0) < 0.01
            checked += 1
            break
    assert checked == 1

    # 插补标记覆盖缺失
    assert pm["is_imputed"].any()
    assert audit.loc[audit["step"] == "missing_impute", "repaired"].iloc[0] > 0


def test_cm_rdc_etl_dedup_and_join(small_raw):
    settings = small_raw
    cells = pd.read_csv(settings.raw_dir / "master" / "cells.csv")
    cm_res = etl_cm(settings, cells)
    rdc_res = etl_rdc(settings, cells)
    cm, rdc = cm_res["cm"], rdc_res["rdc"]
    assert len(cm) == 50 * 3
    assert not cm.duplicated(["snapshot_date", "cell_id"]).any()
    assert set(cm_res["audit"]["step"]) == {"extract", "schema_check", "deduplicate"}
    assert (cm_res["dq"]["issue_type"] == "duplicate").sum() == 3
    assert not rdc.duplicated(["alarm_id"]).any()
    assert (rdc_res["dq"]["issue_type"] == "duplicate").sum() == 3
    assert set(cm["band"]).issubset({"B3", "B41", "n41", "n78", "900", "1800"})
    assert cm["tilt_deg"].between(0, 15).all()

    pm_res = etl_pm(settings, cells, settings.read_manifest())
    from raninsight.etl import AuditCollector

    join_ac = AuditCollector("PM")
    join_ac.order = len(pm_res["audit"])
    pm = enrich_pm_with_cm(pm_res["pm"], cm, join_ac)
    assert len(pm) == len(pm_res["pm"])
    assert pm["tx_power_dbm"].notna().all()
    assert join_ac.frame()["issues_detected"].iloc[0] == 0
    assert join_ac.frame()["step_order"].iloc[0] == len(pm_res["audit"]) + 1
