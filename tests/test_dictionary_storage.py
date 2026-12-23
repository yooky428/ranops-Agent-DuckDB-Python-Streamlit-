from __future__ import annotations

import sqlite3
from pathlib import Path

from raninsight.config import Settings
from raninsight.storage import connect, init_metadata, load_dictionary_yaml, read_dictionary, register_dictionary, write_dictionary_markdown

REPO_ROOT = Path(__file__).resolve().parents[1]


def copy_config(root: Path) -> None:
    (root / "config").mkdir(parents=True, exist_ok=True)
    for name in ("data_dictionary.yaml", "rules.yaml"):
        (root / "config" / name).write_bytes((REPO_ROOT / "config" / name).read_bytes())


def test_data_dictionary_contract_covers_pm_cm_rdc():
    dictionary = load_dictionary_yaml(REPO_ROOT / "config" / "data_dictionary.yaml")
    assert dictionary["version"] == "1.0.0"
    datasets = {f["dataset"] for f in dictionary["fields"]}
    assert {"PM", "CM", "RDC"} <= datasets
    pm_kpis = " ".join(f["kpi"] for f in dictionary["fields"] if f["dataset"] == "PM")
    for kpi in ["吞吐量", "PRB", "RSRP", "SINR", "掉话率", "切换成功率", "用户数", "话务量"]:
        assert kpi in pm_kpis
    cm_kpis = {f["kpi"] for f in dictionary["fields"] if f["dataset"] == "CM"}
    for kpi in ["发射功率", "天线倾角", "邻区表", "频段"]:
        assert kpi in cm_kpis
    rdc_kpis = {f["kpi"] for f in dictionary["fields"] if f["dataset"] == "RDC"}
    assert any("告警" in k for k in rdc_kpis)
    # 每个字段都有来源、对应 KPI 与处理公式/规则说明
    assert all(f.get("kpi") and f.get("formula") for f in dictionary["fields"])
    summary_fields = {k["canonical_field"] for k in dictionary["kpi_summary"]}
    assert {"throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb"} <= summary_fields


def test_register_dictionary_to_sqlite_and_markdown(tmp_path: Path):
    copy_config(tmp_path)
    settings = Settings(root=tmp_path)
    dictionary = load_dictionary_yaml(settings.dictionary_path)
    init_metadata(settings)
    register_dictionary(settings, dictionary)
    df = read_dictionary(settings)
    assert len(df) == len(dictionary["fields"])
    assert set(df["dataset"]) == {"PM", "CM", "RDC"}
    assert df["formula"].str.len().min() > 0
    with connect(settings) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"data_dictionary", "etl_audit", "dq_issues", "pipeline_runs", "dataset_versions"} <= tables
    md = write_dictionary_markdown(settings)
    text = md.read_text(encoding="utf-8")
    assert "数据字典" in text and "throughput_kbps" in text and "kbps" in text
    # 幂等：重复注册不产生重复记录
    register_dictionary(settings, dictionary)
    assert len(read_dictionary(settings)) == len(dictionary["fields"])


def test_dictionary_tables_registered_after_pipeline(full_project):
    settings, _ = full_project
    dictionary = load_dictionary_yaml(settings.dictionary_path)
    df = read_dictionary(settings)
    assert len(df) == len(dictionary["fields"])
    with sqlite3.connect(settings.metadata_db) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM etl_audit").fetchone()[0]
    assert cnt >= 15
