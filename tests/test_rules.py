from __future__ import annotations

import json

import pandas as pd

from ranops.analytics.rules import evaluate_condition, normalize_rule
from ranops.config import Settings
from ranops.storage.dictionary import DataDictionary


def _rule(rules_cfg: dict, rule_id: str) -> dict:
    for r in rules_cfg["rules"]:
        if r["id"] == rule_id:
            return normalize_rule(r)
    raise KeyError(rule_id)


def _m(**kw) -> dict:
    base = {
        "n_obs": 20, "mean": 0.5, "mean_base": 0.5, "delta": 0.0, "rel_delta": 0.0,
        "p75": 0.5, "p75_base": 0.5, "p10": 0.5, "frac_high": 0.0, "frac_low": 0.0, "n_eval": 20,
    }
    base.update(kw)
    return base


def _stats(metrics: dict, *, rdc: dict | None = None, config_change: dict | None = None, neighbor_change: dict | None = None) -> dict:
    return {
        "metrics": metrics,
        "rdc": rdc or {},
        "config_change": config_change or {"any": False, "changes": [], "stale": False, "blocked": False},
        "neighbor_change": neighbor_change or {"changed": False, "decreased": False, "count_drop": 0, "changes": [], "stale": False},
        "sufficient": True,
        "observed_ratio": 1.0,
        "cm_all_stale": False,
        "min_observed_hours": 3,
    }


def _required_pass(rule: dict, stats: dict) -> bool:
    return all(evaluate_condition(c, stats) for c in rule["required"])


def test_outage_rule_boundaries(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-OUT-001")
    ok = _stats({"availability_rate": _m(mean=0.799), "access_success_rate": _m(mean=0.699)})
    assert _required_pass(rule, ok)
    # 边界值不触发（严格小于）
    assert not _required_pass(rule, _stats({"availability_rate": _m(mean=0.80), "access_success_rate": _m(mean=0.60)}))
    assert not _required_pass(rule, _stats({"availability_rate": _m(mean=0.50), "access_success_rate": _m(mean=0.70)}))
    assert not _required_pass(rule, _stats({"availability_rate": _m(mean=0.79, n_obs=2), "access_success_rate": _m(mean=0.60)}))


def test_congestion_rule_boundaries(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-CONG-001")
    base = {
        "resource_utilization_rate": _m(p75=0.75, p75_base=0.60),
        "dl_thpt_kbps": _m(rel_delta=-0.12),
        "active_users": _m(rel_delta=0.15),
        "availability_rate": _m(mean=0.90),
    }
    assert _required_pass(rule, _stats(base))
    # P75 低于 0.70 不触发
    low_abs = {**base, "resource_utilization_rate": _m(p75=0.699, p75_base=0.30)}
    assert not _required_pass(rule, _stats(low_abs))
    # 相对基线抬升不足 0.15 不触发
    low_delta = {**base, "resource_utilization_rate": _m(p75=0.75, p75_base=0.61)}
    assert not _required_pass(rule, _stats(low_delta))
    # 吞吐量下降不足且用户数上升不足不触发
    no_second = {**base, "dl_thpt_kbps": _m(rel_delta=-0.119), "active_users": _m(rel_delta=0.149)}
    assert not _required_pass(rule, _stats(no_second))
    # 仅用户数上升满足 any_of 时可触发（GSM 场景）
    gsm_ok = {**base, "dl_thpt_kbps": _m(n_obs=0, mean=float("nan"), rel_delta=float("nan")), "active_users": _m(rel_delta=0.15)}
    assert _required_pass(rule, _stats(gsm_ok))
    # 可用率低于 0.90 不触发（避免退服被误判为拥塞）
    assert not _required_pass(rule, _stats({**base, "availability_rate": _m(mean=0.899)}))


def test_interference_rule_boundaries(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-INTF-001")
    base = {
        "interference_dbm": _m(delta=5.0), "quality_db": _m(delta=-2.5), "availability_rate": _m(mean=0.90),
    }
    assert _required_pass(rule, _stats(base))
    assert not _required_pass(rule, _stats({**base, "interference_dbm": _m(delta=4.99)}))
    assert not _required_pass(rule, _stats({**base, "quality_db": _m(delta=-2.49)}))
    assert not _required_pass(rule, _stats({**base, "availability_rate": _m(mean=0.899)}))


def test_weak_coverage_rule_boundaries(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-COV-001")
    base = {
        "coverage_dbm": _m(delta=-5.0, mean=-95.0), "dl_thpt_kbps": _m(rel_delta=-0.12),
        "dl_traffic_mb": _m(rel_delta=-0.05), "access_success_rate": _m(delta=-0.003),
        "availability_rate": _m(mean=0.90),
    }
    assert _required_pass(rule, _stats(base))
    # 覆盖偏离不足 5 dB 且未低于 -105 dBm 绝对门限
    assert not _required_pass(rule, _stats({**base, "coverage_dbm": _m(delta=-4.99, mean=-95.0)}))
    # 达到绝对弱覆盖门限的另一条 any_of 分支（严格小于 -105）
    assert _required_pass(rule, _stats({**base, "coverage_dbm": _m(delta=-1.0, mean=-106.0)}))
    assert not _required_pass(rule, _stats({**base, "coverage_dbm": _m(delta=-1.0, mean=-105.0)}))
    # 第二条 any_of 全部不满足
    assert not _required_pass(rule, _stats({**base, "dl_thpt_kbps": _m(rel_delta=-0.119), "access_success_rate": _m(delta=-0.0079)}))
    # 接入成功率劣化达到 -0.008 可满足第二条
    assert _required_pass(rule, _stats({**base, "dl_thpt_kbps": _m(rel_delta=-0.05), "access_success_rate": _m(delta=-0.008)}))


def test_neighbor_rule_boundaries(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-NBR-001")
    nb = {
        "changed": True, "decreased": True, "count_drop": 1,
        "changes": [{"nearest_hours": 2.0, "decreased": True, "before_count": 5, "after_count": 4}],
    }
    base = {
        "ho_success_rate": _m(rel_delta=-0.10), "drop_rate": _m(delta=0.004, rel_delta=0.0),
    }
    assert _required_pass(rule, _stats(base, neighbor_change=nb))
    # 切换成功率相对下降不足 10%
    assert not _required_pass(rule, _stats({**base, "ho_success_rate": _m(rel_delta=-0.099)}, neighbor_change=nb))
    # 没有邻区历史变更（如过期 CM 被阻断）不得判为邻区问题
    assert not _required_pass(rule, _stats(base, neighbor_change={"changed": False, "decreased": False, "count_drop": 0, "changes": []}))
    # 邻区数未减少不满足 decreased
    nb_not_dec = {**nb, "decreased": False, "changes": [{**nb["changes"][0], "decreased": False}]}
    assert not _required_pass(rule, _stats(base, neighbor_change=nb_not_dec))
    # 掉话率两条 any_of 均不满足
    assert not _required_pass(rule, _stats({**base, "drop_rate": _m(delta=0.0039, rel_delta=0.49)}, neighbor_change=nb))
    # 掉话率相对升高 >=50% 可满足
    assert _required_pass(rule, _stats({**base, "drop_rate": _m(delta=0.001, rel_delta=0.50)}, neighbor_change=nb))
    # 邻区变更在 lookback 168 小时之外不触发
    old = {**nb, "changes": [{"nearest_hours": 200.0, "decreased": True}]}
    assert not _required_pass(rule, _stats(base, neighbor_change=old))


def test_config_regression_rule_boundaries_and_stale_cm_block(rules_cfg) -> None:
    rule = _rule(rules_cfg, "R-CFG-001")
    cfg_ok = {
        "any": True, "stale": False, "blocked": False,
        "changes": [{"kinds": ["tilt_up"], "nearest_hours": 0.0, "parameter_changes": []}],
    }
    base = {
        "coverage_dbm": _m(delta=-3.0, mean=-95.0), "dl_thpt_kbps": _m(rel_delta=-0.15),
        "dl_traffic_mb": _m(rel_delta=-0.05), "access_success_rate": _m(delta=-0.003),
        "availability_rate": _m(mean=0.90),
    }
    assert _required_pass(rule, _stats(base, config_change=cfg_ok))
    # 覆盖下降不足 3 dB 且其它劣化都不达标 → 不触发
    assert not _required_pass(rule, _stats({**base, "coverage_dbm": _m(delta=-2.99), "dl_thpt_kbps": _m(rel_delta=-0.149)}, config_change=cfg_ok))
    # 配置变更方向不符（仅方位角小幅变化，不在允许 kinds 中）
    cfg_wrong = {**cfg_ok, "changes": [{"kinds": ["azimuth_small"], "nearest_hours": 0.0}]}
    assert not _required_pass(rule, _stats(base, config_change=cfg_wrong))
    # 无配置变更记录 → 不触发
    assert not _required_pass(rule, _stats(base, config_change={"any": False, "blocked": False, "stale": False, "changes": []}))
    # 过期 CM：配置证据被阻断，不得判为配置回归
    cfg_stale = {**cfg_ok, "blocked": True, "stale": True}
    assert not _required_pass(rule, _stats(base, config_change=cfg_stale))
    # lookback 之外的历史变更不触发
    cfg_old = {**cfg_ok, "changes": [{"kinds": ["tilt_up"], "nearest_hours": 200.0}]}
    assert not _required_pass(rule, _stats(base, config_change=cfg_old))
    # azimuth_change 也是允许的配置变更种类
    cfg_az = {**cfg_ok, "changes": [{"kinds": ["azimuth_change"], "nearest_hours": 3.0}]}
    assert _required_pass(rule, _stats(base, config_change=cfg_az))
    # config_change_within 48h 可选条件边界
    opt = next(o["condition"] for o in rule["optional"] if o["condition"]["type"] == "config_change_within")
    assert evaluate_condition(opt, _stats(base, config_change=cfg_az))
    assert not evaluate_condition(opt, _stats(base, config_change={**cfg_ok, "changes": [{"kinds": ["tilt_up"], "nearest_hours": 48.1}]}))


def test_rule_engine_gold_outputs_are_evidence_based_and_never_auto_apply(gold, rules_cfg) -> None:
    events = gold["events"]
    recs = gold["recommendations"]
    ev = gold["evidence"]
    assert len(events) == 12
    assert events["diagnosis_status"].eq("diagnosed").all()
    assert set(events["top_category"]) == {"outage", "congestion", "interference", "weak_coverage", "neighbor_issue", "config_regression"}
    assert events["top_category"].value_counts().to_dict() == {c: 2 for c in events["top_category"].unique()}
    net = recs[recs["category"] != "data_quality"]
    primary = net[net["is_primary"].astype(bool)]
    assert len(primary) == 12
    assert recs["status"].eq("pending_human_review").all()
    assert recs["auto_apply_allowed"].eq(False).all()
    ev_map = ev.set_index("evidence_id").to_dict(orient="index")
    for _, rec in primary.iterrows():
        ids = json.loads(rec["evidence_ids_json"])
        assert ids and all(i in ev_map for i in ids)
        types = {ev_map[i]["evidence_type"] for i in ids}
        assert "event_summary" in types and "kpi_stats" in types
        assert 0.5 <= float(rec["confidence"]) <= 0.96
        assert str(rec["probable_cause"]).strip()
        assert len(json.loads(rec["recommended_actions_json"])) >= 1
        assert str(rec["verification_method"]).strip()
        if rec["category"] == "config_regression":
            assert "cm_change" in types
        if rec["category"] == "neighbor_issue":
            assert "neighbor_change" in types
        if rec["category"] == "outage":
            assert "rdc_alarm" in types
    # 证据 ID 稳定格式且唯一
    assert ev["evidence_id"].str.match(r"^EV-[0-9A-F]{12}$").all()
    assert ev["evidence_id"].is_unique
    # 主建议与事件主诊断一致
    m = events.set_index("event_id")
    for _, rec in primary.iterrows():
        assert m.at[rec["event_id"], "top_rule_id"] == rec["rule_id"]
        assert m.at[rec["event_id"], "top_category"] == rec["category"]
    # 数据质量建议单独成类，不与网络事件混淆
    dq_recs = recs[recs["category"] == "data_quality"]
    assert len(dq_recs) > 0
    assert dq_recs["rule_id"].eq(rules_cfg["dq_rule"]["id"]).all()
    assert dq_recs["event_id"].str.startswith("DQCASE-").all()
    assert not set(dq_recs["event_id"]) & set(events["event_id"])
    # 规则注册表不含任何修改配置的规则/动作声明
    for rule in rules_cfg["rules"]:
        text = json.dumps(rule, ensure_ascii=False)
        assert "自动修改" not in text or "不自动修改" in text or "不允许" in text or "禁止" in text or "不自动" in text


def test_insufficient_evidence_does_not_emit_network_diagnosis(gold, rules_cfg, contracts) -> None:
    from ranops.analytics.rules import evaluate_event

    event = {
        "event_id": "EVT-LTE_001-20261201T0000", "cell_id": "LTE_001", "tech": "LTE", "start_ts": "2026-12-01T00:00:00Z",
        "end_ts": "2026-12-01T06:00:00Z", "duration_hours": 6, "anomaly_hours": 3, "anomaly_share": 0.5,
        "observed_hours": 1, "imputed_hours": 2, "gap_hours": 2, "dq_flag_count": 3, "severity_score": 40.0, "severity_level": "低",
    }
    win = pd.DataFrame(columns=["cell_id", "tech", "band"])
    settings = Settings()
    dictionary = DataDictionary.load(settings.dictionary_path)
    recs, evs, updates = evaluate_event(event, win, pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), dictionary, rules_cfg)
    assert len(recs) == 1 and recs[0]["category"] == "insufficient_evidence" and recs[0]["rule_id"] == rules_cfg["insufficiency_rule"]["id"]
    assert updates["diagnosis_status"] == "insufficient_evidence" and updates["top_category"] == "insufficient_evidence"
    assert pd.isna(recs[0]["confidence"]) and recs[0]["auto_apply_allowed"] is False
    assert recs[0]["status"] == "pending_human_review" and "重跑" in recs[0]["verification_method"]
    assert any("补充" in a for a in json.loads(recs[0]["recommended_actions_json"]))
    d = json.loads(evs[0]["details_json"])
    assert d["causal_status"] == "not_claimed" and d["observed_ratio"] < d["min_observed_ratio"]
    assert evs[0]["evidence_type"] == "event_summary"


def test_causal_language_is_hedged_and_association_only(gold) -> None:
    ev = gold["evidence"]
    summaries = ev[ev["evidence_type"] == "event_summary"]
    net = summaries[summaries["details_json"].str.contains('"category": "congestion"')]
    d = json.loads(net.iloc[0]["details_json"])
    assert d["causal_status"] == "association_not_causation"
    assert "不构成因果证明" in d["causal_disclaimer"]
    assert d["risk_note"] and d["rollback_note"] and d["verification_method"]
