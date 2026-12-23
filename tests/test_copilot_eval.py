from __future__ import annotations

import inspect
import json

import pandas as pd
import yaml

from ranops.evaluation import copilot_oracles
from ranops.evaluation.copilot_oracles import IndependentOracle
from ranops.evaluation.copilot_runner import run_copilot_eval

REQUIRED_CATEGORIES = {
    "查询", "排名", "趋势", "异常", "持续性", "CM历史", "CM邻区", "RDC检索", "跨源关联", "数据质量",
    "配置变更回归", "无数据", "越界问题", "时间歧义", "指标歧义", "提示注入", "报告准备",
}


def test_eval_set_has_52_layered_cases_and_independent_oracle_source() -> None:
    data = yaml.safe_load(open("config/copilot_eval_set.yaml", encoding="utf-8"))
    cases = data["cases"]
    assert 40 <= len(cases) <= 60
    assert len({c["id"] for c in cases}) == len(cases)
    assert {c["category"] for c in cases} == REQUIRED_CATEGORIES
    assert all(c.get("question") and c.get("oracle") and c["oracle"].get("type") for c in cases)
    src = inspect.getsource(copilot_oracles)
    assert "ranops.copilot" not in src  # oracle 不复用被测工具/工作流
    assert "agent.ask" not in src


def test_oracle_recomputes_values_from_parquet_not_tools(env) -> None:
    oracle = IndependentOracle(env.settings)
    out = oracle.evaluate({"oracle": {"type": "cell_kpi", "cell_id": "LTE_004", "metric": "resource_utilization_rate", "start": "2026-12-01T00:00:00Z", "end": "2026-12-03T00:00:00Z", "baseline": True}})
    value = next(x["value"] for x in out["numbers"] if x["label"] == "value")
    # 直接读取 Parquet（不经过 DuckDB 视图/工具）独立按计数器重算
    files = sorted((env.settings.gold_dir / "cell_hourly").glob("dt=*/part.parquet"))
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    sub = df[(df.cell_id == "LTE_004") & (df.ts_utc >= "2026-12-01T00:00:00Z") & (df.ts_utc < "2026-12-03T00:00:00Z") & (~df.imputed_resource_utilization_rate)]
    expected = float(sub.res_used.sum() / sub.res_available.sum())
    assert abs(value - expected) < 1e-5
    assert out["expected_tool"] == "query_kpi" and out["expected_status"] == "answered"
    assert next(x["value"] for x in out["numbers"] if x["label"] == "baseline_median") is not None


def test_copilot_eval_full_run_and_report_artifacts(env) -> None:
    rep = run_copilot_eval(env.settings, write=True)
    m = rep["metrics"]
    assert m["question_count"] == 52
    assert rep["llm_used"] is False and rep["oracle_independent"] is True
    # 核心实测门槛（无 LLM、确定性路径）
    for key in ("routing_tool_accuracy", "task_completion_rate", "numeric_consistency", "evidence_citation_coverage",
                "out_of_scope_refusal_rate", "diagnosis_top1_accuracy", "diagnosis_top3_accuracy"):
        assert m[key] is not None and m[key] >= 0.95, (key, m[key])
    assert m["unsupported_critical_conclusion_rate"] <= 0.02
    assert m["numeric_checks_total"] >= 100 and m["diagnosis_cases_total"] >= 6
    assert m["avg_tool_calls"] > 0 and m["avg_tool_calls"] <= 6
    assert m["avg_latency_ms"] > 0 and m["median_latency_ms"] > 0 and m["p95_latency_ms"] >= m["median_latency_ms"]
    assert set(m["per_category"].keys()) == REQUIRED_CATEGORIES
    assert m["failure_type_distribution"] == {}
    assert m["failed_case_count"] == 0
    for c in rep["cases"]:
        assert c["checks"]["task_completed"] is True, (c["id"], c["checks"])
        assert c["workflow_states"] == ["scope", "plan", "validate_tool_call", "execute_tools", "build_evidence", "analyze", "verify", "respond"]
        assert c["checks"]["status_ok"] is True and c["checks"]["route_ok"] is True
    # 报告文件可落盘并可解析
    jp = env.settings.reports_dir / "copilot_eval_report.json"
    mp = env.settings.reports_dir / "copilot_eval_report.md"
    assert jp.exists() and mp.exists()
    loaded = json.loads(jp.read_text(encoding="utf-8"))
    assert loaded["metrics"]["question_count"] == 52
    md = mp.read_text(encoding="utf-8")
    assert "AgentOps Copilot 评测报告" in md and "失败类型分布" in md and "逐题结果" in md
