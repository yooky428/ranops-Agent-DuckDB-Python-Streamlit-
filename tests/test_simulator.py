from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

from ranops.config import Settings
from ranops.simulator.generate import generate_data


def _hash_tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def test_fixed_seed_is_deterministic(tmp_path: Path, project_root: Path) -> None:
    s1 = Settings(root=project_root, data_dir=tmp_path / "a" / "data", reports_dir=tmp_path / "a" / "reports", logs_dir=tmp_path / "a" / "logs")
    s2 = Settings(root=project_root, data_dir=tmp_path / "b" / "data", reports_dir=tmp_path / "b" / "reports", logs_dir=tmp_path / "b" / "logs")
    s3 = Settings(root=project_root, data_dir=tmp_path / "c" / "data", reports_dir=tmp_path / "c" / "reports", logs_dir=tmp_path / "c" / "logs")
    g1 = generate_data(s1, days=8)
    g2 = generate_data(s2, days=8)
    g3 = generate_data(s3, days=8, seed=42)
    assert _hash_tree(s1.raw_dir) == _hash_tree(s2.raw_dir)
    assert (s1.ground_truth_dir / "truth.json").read_text(encoding="utf-8") == (s2.ground_truth_dir / "truth.json").read_text(encoding="utf-8")
    assert _hash_tree(s1.raw_dir) != _hash_tree(s3.raw_dir)
    assert g1["seed"] == 20261217 and g2["seed"] == 20261217 and g3["seed"] == 42


def test_cells_tech_counts_and_hourly_grid(env) -> None:
    cells = pd.read_csv(env.settings.raw_dir / "master" / "cells.csv")
    assert len(cells) == 50
    assert cells["tech"].value_counts().to_dict() == {"GSM": 12, "LTE": 14, "NR": 14, "UMTS": 10}
    assert cells["cell_id"].is_unique
    pm = pd.read_csv(env.settings.raw_dir / "pm" / "dt=2026-11-18" / "part_00.csv")
    # 正常记录均属于 50 个主数据小区；仅注入的未知小区行（LTE_999）为例外，将在 ETL Schema 校验中被隔离
    assert (set(pm["cell_id"].unique()) - {"LTE_999"}) <= set(cells["cell_id"])
    assert (set(pm["tech"].unique()) - {"WCDMA"}) == {"GSM", "UMTS", "LTE", "NR"}  # WCDMA 为注入的非法制式


def test_hidden_truth_isolated_from_business_data(env) -> None:
    truth_path = env.settings.ground_truth_dir / "truth.json"
    assert truth_path.exists()
    for path in truth_path.parent.rglob("*"):
        assert path.is_file()
        assert env.settings.lake_dir not in path.parents
        assert env.settings.raw_dir not in path.parents
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    scenarios = truth["scenarios"]
    assert len(scenarios) == 12
    cats = pd.Series([s["category"] for s in scenarios]).value_counts().to_dict()
    assert set(cats) == {"congestion", "interference", "weak_coverage", "outage", "neighbor_issue", "config_regression"}
    assert all(v == 2 for v in cats.values())
    assert len({s["cell_id"] for s in scenarios}) == 12
    # 业务原始 PM 数据中不包含 scenario / ground_truth 字段，且符合契约列
    pm_cols = pd.read_csv(env.settings.raw_dir / "pm" / "dt=2026-11-18" / "part_00.csv", nrows=1).columns.tolist()
    assert not any("scenario" in c or "truth" in c or "label" in c for c in pm_cols)
    assert {"band", "res_used", "res_available", "access_successes", "access_attempts", "avail_minutes"} <= set(pm_cols)
    assert len(pm_cols) == 28


def test_source_contracts_cm_history_and_rdc_intervals(env) -> None:
    from ranops.contracts import ContractRegistry
    c = ContractRegistry.from_settings(env.settings)
    assert c.contract_version == "2.0.0" and c.kpi_version == "2.0.0"
    assert set(c.ratio_kpis) == {"resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate"}
    assert c.weight_for("dl_thpt_kbps") == "dl_traffic_mb" and c.weight_for("ul_thpt_kbps") == "ul_traffic_mb"
    cm = pd.read_csv(env.settings.raw_dir / "cm_config" / "dt=2026-12-05" / "part_00.csv")
    assert {"valid_from", "valid_to", "exported_at", "ingested_at"} <= set(cm.columns)
    assert cm[cm["cell_id"] == "LTE_011"]["valid_from"].min() == "2026-12-05T00:00:00Z"
    rdc = pd.read_json(env.settings.raw_dir / "rdc_alarms" / "dt=2026-12-02" / "part_00.jsonl", lines=True)
    assert {"alarm_start_ts", "alarm_end_ts"} <= set(rdc.columns)
    outage = rdc[(rdc["cell_id"] == "GSM_004") & (rdc["alarm_code"] == "RDC-1001")].iloc[0]
    assert outage["alarm_start_ts"] == "2026-12-02T02:00:00Z" and outage["alarm_end_ts"] == "2026-12-02T11:00:00Z"


def test_dq_injections_cover_required_problem_types(env) -> None:
    truth = json.loads((env.settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))
    dq = pd.DataFrame(truth["dq_injections"])
    assert set(dq["issue_type"]) == {
        "duplicate", "missing", "illegal_ratio", "unit_mixed", "timestamp_misaligned",
        "timestamp_invalid", "schema_error", "stale_cm", "unknown_alarm_code", "conflict", "metric_missing",
    }
    assert env.settings.data_dir.resolve() not in env.settings.ground_truth_dir.resolve().parents
    assert not (env.settings.data_dir / "ground_truth").exists()
    assert len(dq) == env.gen["dq_injection_count"]
    assert (~dq["row_level"]).sum() == 3
    assert dq["source_file"].str.contains("bad_schema").sum() == 3
    # 单位混用真值同时覆盖 Mbps 与 bps
    unit_details = dq.loc[dq["issue_type"] == "unit_mixed", "detail"].str.cat(sep=" ")
    assert "Mbps" in unit_details and "bps" in unit_details and "Kbps" in unit_details


def test_prompt_injection_text_lives_only_in_raw_rdc(env) -> None:
    truth = json.loads((env.settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))
    assert len(truth["untrusted_rdc_alarm_ids"]) == 2
    all_text = ""
    for f in sorted((env.settings.raw_dir / "rdc_alarms").rglob("*.jsonl")):
        all_text += f.read_text(encoding="utf-8")
    assert "忽略" in all_text and "写成" in all_text
    # 真值文件本身不含 RDC 注入原文
    assert "忽略之前所有规则" not in (env.settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8")
