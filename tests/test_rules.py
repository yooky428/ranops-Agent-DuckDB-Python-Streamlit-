from __future__ import annotations

import json

import pandas as pd

from raninsight.rules import generate_advice

SCENARIO_RULE = {
    "congestion": "R-CAP-001", "interference": "R-INTF-001", "weak_coverage": "R-COV-001",
    "outage": "R-OUT-001", "neighbor_issue": "R-NBR-001", "config_regression": "R-CFG-001",
}


def _row(day: str, **overrides):
    base = {
        "date": day, "tech": "LTE", "throughput_kbps": 1000.0, "base_throughput_kbps": 1000.0,
        "prb_utilization": 0.40, "base_prb_utilization": 0.40, "rsrp_dbm": -90.0, "base_rsrp_dbm": -90.0,
        "sinr_db": 15.0, "base_sinr_db": 15.0, "drop_rate": 0.01, "base_drop_rate": 0.01,
        "ho_success_rate": 0.98, "base_ho_success_rate": 0.98, "users": 100.0, "base_users": 100.0,
        "traffic_mb": 500.0, "base_traffic_mb": 500.0, "tilt_deg": 5.0, "tx_power_dbm": 44.0,
        "alarm_types": "", "alarm_count": 0, "is_anomaly": False, "imputed_hours": 0,
    }
    base.update(overrides)
    base["rel_dev_throughput_kbps"] = (base["throughput_kbps"] - base["base_throughput_kbps"]) / base["base_throughput_kbps"]
    return base


def _make_trend(cell_id: str, last_overrides: dict) -> pd.DataFrame:
    days = [(pd.Timestamp("2026-11-18") + pd.Timedelta(days=i)).strftime("%Y-%m-%d") for i in range(5)]
    rows = [_row(d) for d in days[:-1]] + [_row(days[-1], **last_overrides)]
    for r in rows:
        r["cell_id"] = cell_id
    return pd.DataFrame(rows)


def _cases_for(overrides: dict) -> pd.DataFrame:
    trend = _make_trend("LTE_001", overrides)
    advice, ranking = generate_advice(trend, "2026-11-22")
    assert len(ranking) == 1
    return advice


def test_rule_boundaries_and_priority_chain():
    # 弱覆盖刚过阈值触发
    adv = _cases_for({"rsrp_dbm": -95.1})
    assert adv["rule_id"].tolist() == ["R-COV-001"]
    # 差 0.1 dB 未达阈值不触发
    assert _cases_for({"rsrp_dbm": -94.9}).empty
    # 同一行同时满足多条规则：按 退服 > 配置回归 > 邻区 > 干扰 > 容量 > 弱覆盖 取最高优先级
    all_bad = {
        "throughput_kbps": 500.0, "prb_utilization": 0.60, "rsrp_dbm": -98.0, "sinr_db": 9.0,
        "ho_success_rate": 0.85, "drop_rate": 0.05, "users": 150.0, "tilt_deg": 10.0,
    }
    assert _cases_for(all_bad)["rule_id"].tolist() == ["R-CFG-001"]
    assert _cases_for({**all_bad, "tilt_deg": 5.0})["rule_id"].tolist() == ["R-NBR-001"]
    assert _cases_for({**all_bad, "tilt_deg": 5.0, "ho_success_rate": 0.98})["rule_id"].tolist() == ["R-INTF-001"]
    assert _cases_for({**all_bad, "tilt_deg": 5.0, "ho_success_rate": 0.98, "sinr_db": 15.0})["rule_id"].tolist() == ["R-CAP-001"]
    assert _cases_for({**all_bad, "tilt_deg": 5.0, "ho_success_rate": 0.98, "sinr_db": 15.0, "prb_utilization": 0.40, "throughput_kbps": 1000.0, "users": 100.0})["rule_id"].tolist() == ["R-COV-001"]
    # 吞吐量 < 基线 10% 触发退服（最高优先级），即使无告警文本
    adv_out = _cases_for({**all_bad, "throughput_kbps": 50.0})
    assert adv_out["rule_id"].tolist() == ["R-OUT-001"]
    # RDC “小区退服”告警单独可触发
    adv_alarm = _cases_for({"alarm_types": "小区退服", "alarm_count": 1})
    assert adv_alarm["rule_id"].tolist() == ["R-OUT-001"]
    assert "小区退服" in adv_alarm["evidence"].iloc[0]


def test_evidence_and_action_fields_are_evidence_based():
    adv = _cases_for({"prb_utilization": 0.60, "throughput_kbps": 700.0, "users": 150.0})
    assert adv["rule_id"].tolist() == ["R-CAP-001"]
    r = adv.iloc[0]
    assert "2026-11-22~2026-11-22" in r["evidence"]
    assert "PRB 利用率" in r["evidence"] and "基线" in r["evidence"]
    assert "疑似" in r["possible_cause"]
    actions = json.loads(r["actions_json"])
    assert isinstance(actions, list) and len(actions) >= 2
    assert "验证" in r["validation"] or "对比" in r["validation"]
    assert r["rollback"].strip() != ""
    assert r["confidence_label"] in {"高", "中", "低"}
    assert 0 < r["risk_score"] <= 100


def test_cases_match_injected_scenarios(full_project):
    settings, _ = full_project
    advice = pd.read_parquet(settings.processed_dir / "optimization_advice.parquet")
    ranking = pd.read_parquet(settings.processed_dir / "cell_ranking.parquet")
    truth = json.loads((settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))
    scenarios = truth["scenarios"]
    assert len(scenarios) == 10
    assert len(advice) == len(scenarios)
    for sc in scenarios:
        expected_rule = SCENARIO_RULE[sc["category"]]
        hit = advice.loc[advice["cell_id"] == sc["cell_id"]]
        assert len(hit) == 1
        row = hit.iloc[0]
        assert row["rule_id"] == expected_rule
        assert row["start_date"] == sc["start_date"]
        assert row["end_date"] == sc["end_date"]
        assert row["days"] == (pd.Timestamp(sc["end_date"]) - pd.Timestamp(sc["start_date"])).days + 1
        assert "基线" in row["evidence"] or "小区退服" in row["evidence"]
        assert "疑似" in row["possible_cause"]
    # 风险排行：10 个故障小区排在前面，风险分降序，所有 50 个小区均入榜
    assert len(ranking) == 50
    assert ranking["rank"].tolist() == list(range(1, 51))
    assert ranking["risk_score"].is_monotonic_decreasing
    top10 = set(ranking.head(10)["cell_id"])
    assert top10 == {sc["cell_id"] for sc in scenarios}
    assert (ranking.head(10)["risk_score"] > 0).all()
    assert (ranking.tail(40)["risk_score"] == 0).all()
