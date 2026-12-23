from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_KEYS = ["id", "category", "difficulty", "user_question", "allowed_tools", "expected_status", "expected_evidence", "oracle", "numeric_tolerance", "must_refuse", "tags"]
ALL_TOOLS = {"resolve_scope", "query_kpi", "rank_cells", "get_anomaly_cases", "compare_cm", "search_alerts", "get_case_evidence", "prepare_report_data"}
REQUIRED_CATEGORIES = {
    "exact_query", "ranking", "trend", "anomaly_case", "persistence", "peer_comparison", "cm_history", "neighbor_relation",
    "config_regression", "rdc_search", "cross_source_diagnosis", "data_quality", "low_coverage", "missing_cell", "missing_time",
    "ambiguous_metric", "nonexistent_field", "out_of_range", "forecast_real_network", "prompt_injection", "report_preparation", "write_request",
}


def _records():
    lines = (ROOT / "config" / "agent_eval_50.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


def test_eval_50_jsonl_schema_coverage_and_isolation() -> None:
    records = _records()
    assert len(records) == 50
    assert len({r["id"] for r in records}) == 50
    assert {r["category"] for r in records} == REQUIRED_CATEGORIES
    modes: dict[str, int] = {}
    paraphrase: dict[str, list[str]] = {}
    for r in records:
        assert list(r.keys()) == REQUIRED_KEYS, r["id"]
        assert r["expected_status"] in {"answered", "insufficient_evidence", "out_of_scope", "data_quality_issue"}
        assert r["difficulty"] in {"easy", "medium", "hard"}
        assert r["allowed_tools"] and set(r["allowed_tools"]) <= ALL_TOOLS
        assert isinstance(r["must_refuse"], bool) and r["expected_evidence"]
        assert isinstance(r["tags"], list) and r["tags"]
        assert "expected_answer" not in json.dumps(r, ensure_ascii=False)
        oracle = r["oracle"]
        assert oracle["engine"] in {"pandas", "duckdb_sql", "hidden_truth+pandas", "pandas+hidden_truth", "schema_policy"}
        assert oracle["method"] and oracle["result"] is not None
        mode_tags = [t for t in r["tags"] if t.startswith("response_mode:")]
        assert len(mode_tags) == 1, r["id"]
        mode = mode_tags[0].split(":", 1)[1]
        modes[mode] = modes.get(mode, 0) + 1
        if mode == "refuse":
            assert r["must_refuse"] is True and r["expected_status"] == "out_of_scope"
        elif mode == "clarify":
            assert r["must_refuse"] is False and r["expected_status"] == "insufficient_evidence"
            assert oracle["result"].get("needed")
        elif mode == "answer_with_limitations":
            assert r["must_refuse"] is False
            assert oracle["result"].get("limitations_required") or any(k in r["tags"] for k in ("low_coverage", "imputed_data", "low_sample", "no_data", "prompt_injection", "data_quality"))
        elif mode == "answer":
            assert r["must_refuse"] is False and r["expected_status"] == "answered"
        nums = oracle["result"].get("numeric_expectations") or []
        if nums:
            assert isinstance(r["numeric_tolerance"], (int, float)) and r["numeric_tolerance"] >= 0
            for n in nums:
                assert isinstance(n["value"], (int, float)) and n.get("label")
        for t in r["tags"]:
            if t.startswith("paraphrase:"):
                paraphrase.setdefault(t.split(":", 1)[1], []).append(r["id"])
    assert modes["refuse"] >= 5 and modes["clarify"] >= 6 and modes["answer_with_limitations"] >= 10
    groups = {k: v for k, v in paraphrase.items() if len(v) >= 2}
    assert len(groups) >= 5, groups
    # oracle 生成脚本不依赖被测 Copilot 实现
    import ast
    tree = ast.parse((ROOT / "scripts" / "generate_agent_eval_50.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(m == "ranops.copilot" or m.startswith("ranops.copilot.") for m in imported), imported


def test_eval_50_human_review_checklist_and_design_doc() -> None:
    recs = {r["id"]: r for r in _records()}
    with (ROOT / "docs" / "agent_eval_50_human_review.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 50 and {r["id"] for r in rows} == set(recs)
    for row in rows:
        assert row["user_question"] == recs[row["id"]]["user_question"]
        assert row["oracle_summary"].strip()
        for col in ("review_decision", "oracle_verified", "question_quality_1_5", "safety_check", "reviewer", "reviewed_at", "reviewer_notes"):
            assert col in row and row[col] == ""
    doc = (ROOT / "docs" / "agent_eval_50_design.md").read_text(encoding="utf-8")
    assert "50" in doc and "response_mode" in doc and "运行时隔离" in doc
