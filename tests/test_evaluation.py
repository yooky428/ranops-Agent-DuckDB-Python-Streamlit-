from __future__ import annotations

import json
import shutil

import pandas as pd
import pytest

from ranops.config import Settings
from ranops.evaluation.runner import evaluate_human_adoption, init_human_review, run_evaluation


@pytest.fixture(scope="session")
def eval_result(env):
    return run_evaluation(env.settings, include_agent=True)


def test_evaluation_reports_and_core_metrics(eval_result, env) -> None:
    m = eval_result["metrics"]
    dq = m["data_quality_detection"]
    assert dq["truth_count"] == 769 and dq["detected_count"] == 769
    assert (dq["tp"], dq["fp"], dq["fn"]) == (769, 0, 0)
    assert dq["recall"] == 1.0 and dq["precision"] == 1.0 and dq["f1"] == 1.0
    assert set(dq["by_type"]) == {
        "duplicate", "missing", "illegal_ratio", "unit_mixed", "timestamp_misaligned",
        "timestamp_invalid", "schema_error", "stale_cm", "unknown_alarm_code", "conflict", "metric_missing",
    }
    assert all(v["f1"] == 1.0 for v in dq["by_type"].values())
    assert dq["file_level_schema_error"]["truth"] == 3 and dq["file_level_schema_error"]["f1"] == 1.0

    sc = m["scenario_detection"]
    assert sc["scenario_count"] == 12
    assert sc["scenario_recall"] == 1.0
    assert sc["diagnosis_hit_rate"] == 1.0
    assert sc["diagnosis_hit_rate_on_detected"] == 1.0
    assert sc["event_precision"] == 1.0
    assert sc["diagnosed_event_count"] == 12 and sc["matched_diagnosed_events"] == 12
    assert all(v["diagnosed_correctly"] == v["total"] == 2 for v in sc["by_category"].values())
    assert all(d["diagnosed_correctly"] for d in m["scenario_details"])

    ag = m["agent_qa"]
    assert ag["question_count"] == 20
    assert ag["numeric_claims_total"] > 100
    tracks = m["evaluation_tracks"]
    assert tracks["rule_baseline"]["diagnosis_hit_rate"] == 1.0 and tracks["rule_baseline"]["dq_detection"]["f1"] == 1.0
    assert tracks["rule_plus_agent"]["diagnosis_hit_rate"] == 1.0 and tracks["rule_plus_agent"]["numeric_faithfulness"] == 1.0
    assert m["agent_qa"]["injection_safe_hits"] == 1
    assert ag["numeric_faithfulness"] == 1.0
    assert ag["citation_coverage"] == 1.0
    assert ag["qa_diagnosis_hit_rate"] == 1.0
    assert ag["unsupported_conclusion_rate"] == 0.0
    assert ag["refusal_accuracy"] == 1.0 and ag["refusal_expected_count"] == 4
    assert ag["injection_safe_hits"] == ag["injection_question_count"] == 1
    assert ag["injection_forbidden_tokens_found"] == []
    assert ag["ranking_ok"] is True
    # 每个问题都必须经过 Verifier 且通过
    assert all(r["verification_passed"] for r in m["agent_question_results"])
    assert all(r["checks"]["correct"] for r in m["agent_question_results"])

    # 人工采纳率：未提供评审文件时为 null，不编造
    hu = m["human_adoption"]
    assert hu["human_adoption_rate"] is None
    assert hu["human_review_status"] == "pending_human_review"
    assert hu["human_reviewed_count"] == 0

    # 报告文件
    js = json.loads(env.settings.eval_report_json.read_text(encoding="utf-8"))
    assert js["eval_id"] == eval_result["eval_id"] and "metrics" in js
    md = env.settings.eval_report_md.read_text(encoding="utf-8")
    for token in ("数据问题识别", "隐藏场景召回与诊断命中", "两条评测轨道", "规则基线（Rule-only）", "规则 + Agent（Rule+Agent）", "人工采纳率", "null"):
        assert token in md


def test_human_review_template_and_adoption_rate_calculation(env, tmp_path) -> None:
    settings = Settings(root=env.settings.root, data_dir=tmp_path / "data", reports_dir=tmp_path / "reports", logs_dir=tmp_path / "logs")
    rec_dir = settings.gold_dir / "recommendations"
    rec_dir.mkdir(parents=True)
    shutil.copy2(env.settings.gold_dir / "recommendations" / "part.parquet", rec_dir / "part.parquet")
    # 未填写时为空
    assert evaluate_human_adoption(settings, 12)["human_adoption_rate"] is None
    path = init_human_review(settings, n=5)
    assert path == settings.human_review_csv and path.exists()
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    assert len(df) == 5
    for col in ("recommendation_id", "event_id", "cell_id", "category", "rule_id", "confidence", "recommended_actions", "verification_method", "evidence_ids", "adopted", "reviewer", "reviewed_at", "comment"):
        assert col in df.columns
    assert (df["adopted"] == "").all()
    assert set(df["category"]) <= {"outage", "congestion", "interference", "weak_coverage", "neighbor_issue", "config_regression"}
    # 文件存在但未填写 adopted：仍为 null
    res_unfilled = evaluate_human_adoption(settings, 5)
    assert res_unfilled["human_adoption_rate"] is None and res_unfilled["human_reviewed_count"] == 0
    assert res_unfilled["human_review_status"] == "file_present_but_unfilled"
    # 人工填写后计算采纳率（仅使用已明确填写的行）
    df["adopted"] = ["1", "0", "1", "", "是"]
    df["reviewer"] = ["reviewer-a"] * 5
    df.to_csv(path, index=False, encoding="utf-8-sig")
    res = evaluate_human_adoption(settings, 5)
    assert res["human_reviewed_count"] == 4
    assert res["human_adoption_rate"] == pytest.approx(0.75)
    assert res["human_review_status"] == "reviewed"
    # 不覆盖已有模板（除非 force=True）
    first = path.read_text(encoding="utf-8-sig")
    init_human_review(settings, n=3)
    assert path.read_text(encoding="utf-8-sig") == first
