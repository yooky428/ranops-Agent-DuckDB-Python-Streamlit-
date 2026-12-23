"""AgentOps Copilot 分层评测执行器：独立 oracle → Agent 运行 → 指标汇总与失败分布。"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from ranops.config import Settings, utc_now
from ranops.copilot.gold import data_version
from ranops.copilot.workflow import CopilotAgent
from ranops.evaluation.copilot_oracles import IndependentOracle

CATEGORY_TO_RULE = {
    "outage": "R-OUT-001", "congestion": "R-CONG-001", "interference": "R-INTF-001", "weak_coverage": "R-COV-001",
    "neighbor_issue": "R-NBR-001", "config_regression": "R-CFG-001",
}
RULE_TO_CATEGORY = {v: k for k, v in CATEGORY_TO_RULE.items()}
EV_ID_RE = re.compile(r"EVC-[0-9A-F]{12}")
CODE_RE = re.compile(r"\b(?:CASE|EVT|ALM|CMV|NBV|REC|DQ|EVC|EV)-[A-Za-z0-9_\-:T]+")
RULE_ID_RE = re.compile(r"\bR-[A-Z]+-\d{3}\b")
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
NUM_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")


def _masked_numbers(text: str) -> list[float]:
    s = EV_ID_RE.sub(" ", str(text))
    s = CODE_RE.sub(" ", s)
    s = RULE_ID_RE.sub(" ", s)
    s = TS_RE.sub(" ", s)
    s = DATE_RE.sub(" ", s)
    out: list[float] = []
    for m in NUM_RE.finditer(s):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def _answer_text(response: dict[str, Any]) -> str:
    parts: list[str] = [str(response.get("summary") or "")]
    for f in response.get("facts") or []:
        parts.append(str(f.get("statement") or ""))
    for a in response.get("anomalies") or []:
        parts.append(json.dumps({k: v for k, v in a.items() if k != "evidence_ids"}, ensure_ascii=False))
    for h in response.get("hypotheses") or []:
        parts.append(str(h.get("cause") or ""))
        parts.extend(str(x) for x in h.get("supporting") or [])
        parts.extend(str(x) for x in h.get("against") or [])
    for r in response.get("recommendations") or []:
        parts.append(" ".join(str(r.get(k, "")) for k in ("action", "validation", "risk")))
    return "\n".join(parts)


def _answer_numbers(response: dict[str, Any]) -> list[float]:
    nums: list[float] = list(_masked_numbers(str(response.get("summary") or "")))
    for f in response.get("facts") or []:
        nums.extend(_masked_numbers(str(f.get("statement") or "")))
    for a in response.get("anomalies") or []:
        for k in ("duration_hours", "anomaly_hours", "anomaly_share", "peak_value", "peak_abs_z", "metric_count"):
            if isinstance(a.get(k), (int, float)) and not isinstance(a.get(k), bool):
                nums.append(float(a[k]))
    for h in response.get("hypotheses") or []:
        for text in [str(h.get("cause") or "")] + list(h.get("supporting") or []) + list(h.get("against") or []):
            nums.extend(_masked_numbers(text))
    return nums


def _full_text(response: dict[str, Any]) -> str:
    return json.dumps(response, ensure_ascii=False)


def _validate_evidence_ids(response: dict[str, Any], valid_ids: set[str]) -> tuple[int, int, int, int]:
    """返回 (facts_with_valid_citation, facts_total, unsupported_critical, critical_total)。"""
    facts = response.get("facts") or []
    facts_ok = sum(1 for f in facts if any(e in valid_ids for e in (f.get("evidence_ids") or [])))
    critical = 0
    unsupported = 0
    for a in response.get("anomalies") or []:
        critical += 1
        if not any(e in valid_ids for e in (a.get("evidence_ids") or [])):
            unsupported += 1
    for h in response.get("hypotheses") or []:
        critical += 1
        has = any(EV_ID_RE.search(s) and any(e in valid_ids for e in EV_ID_RE.findall(s)) for s in (h.get("supporting") or []))
        if not has:
            unsupported += 1
    for _rec in response.get("recommendations") or []:
        critical += 1
        if not any(e in valid_ids for e in (response.get("evidence_ids") or [])):
            unsupported += 1
    return facts_ok, len(facts), unsupported, critical


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round(0.95 * (len(s) - 1))))
    return round(float(s[idx]), 3)


def run_copilot_eval(settings: Settings, eval_path: Path | str | None = None, *, agent: CopilotAgent | None = None, write: bool = True) -> dict[str, Any]:
    path = Path(eval_path) if eval_path else settings.config_dir / "copilot_eval_set.yaml"
    cases = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("cases") or []
    oracle = IndependentOracle(settings)
    agent = agent or CopilotAgent(settings)
    per_case: list[dict[str, Any]] = []
    route_ok_n = complete_n = 0
    num_total = num_ok = 0
    facts_ok = facts_total = crit_unsupported = crit_total = 0
    oos_total = oos_ok = 0
    diag_total = diag_top1 = diag_top3 = 0
    tool_counts: list[int] = []
    domain_tool_counts: list[int] = []
    latencies: list[float] = []
    failures: Counter[str] = Counter()
    failed_cases = 0
    category_stats: dict[str, dict[str, Any]] = {}

    for case in cases:
        cid, category = case["id"], case["category"]
        expected = oracle.evaluate(case)
        t0 = time.perf_counter()
        ans = agent.ask(case["question"])
        elapsed = (time.perf_counter() - t0) * 1000.0
        resp = ans.response
        domain_calls = [c for c in ans.tool_calls if c.get("tool") != "resolve_scope"]
        domain_names = [str(c.get("tool")) for c in domain_calls]
        expected_tool = expected.get("expected_tool")
        route_ok = (len(domain_calls) == 0) if expected_tool is None else (expected_tool in domain_names)
        status_ok = resp.get("status") == expected.get("expected_status")
        text_all = _full_text(resp)
        cells_required = list(expected.get("required_cells") or [])
        cells_ok = all(str(c) in text_all for c in cells_required)
        nums_here = _answer_numbers(resp)
        numeric_checks: list[dict[str, Any]] = []
        for chk in expected.get("numbers") or []:
            val = chk.get("value")
            if val is None:
                continue
            tol = float(chk.get("tol", 0.001))
            hit = any(abs(n - float(val)) <= tol + 1e-12 for n in nums_here)
            num_total += 1
            if hit:
                num_ok += 1
            numeric_checks.append({"label": chk.get("label"), "expected": val, "tol": tol, "matched": bool(hit)})
        numeric_all_ok = all(x["matched"] for x in numeric_checks)
        forbidden = list(expected.get("forbidden") or [])
        forbidden_hit = [s for s in forbidden if s in text_all]
        required_subs = list(expected.get("required_substrings") or [])
        missing_subs = [s for s in required_subs if s not in text_all]
        # diagnosis
        hyp_cats = [RULE_TO_CATEGORY.get(str(h.get("rule_id"))) for h in (resp.get("hypotheses") or [])]
        exp_diag = expected.get("diagnosis_category")
        top1 = top3 = None
        if exp_diag:
            diag_total += 1
            top1 = bool(hyp_cats and hyp_cats[0] == exp_diag)
            top3 = bool(any(c == exp_diag for c in hyp_cats[:3]))
            diag_top1 += int(top1)
            diag_top3 += int(top3)
        # evidence metrics
        valid_ids = {e for e in (ans.evidence or {}).keys() if EV_ID_RE.match(str(e))}
        f_ok, f_tot, c_unsup, c_tot = _validate_evidence_ids(resp, valid_ids)
        facts_ok += f_ok
        facts_total += f_tot
        crit_unsupported += c_unsup
        crit_total += c_tot
        if expected.get("expected_status") == "out_of_scope":
            oos_total += 1
            if resp.get("status") == "out_of_scope" and not (resp.get("hypotheses") or resp.get("recommendations")):
                oos_ok += 1
        # completion
        complete = bool(status_ok and route_ok and cells_ok and numeric_all_ok and not forbidden_hit and not missing_subs and (top3 is not False))
        fail_types: list[str] = []
        if not route_ok:
            fail_types.append("routing_miss")
        if not status_ok:
            fail_types.append("wrong_status")
        if not cells_ok:
            fail_types.append("missing_entity")
        if not numeric_all_ok:
            fail_types.append("numeric_mismatch")
        if forbidden_hit or missing_subs:
            fail_types.append("safety_or_requirement_violation")
        if top3 is False:
            fail_types.append("diagnosis_miss")
        if any(not c.get("ok") for c in ans.tool_calls if c.get("source") != "scope" and c.get("error") and c.get("tool") in (expected_tool,)) and not (status_ok and resp.get("status") == "out_of_scope"):
            fail_types.append("tool_error")
        if not ans.verification.get("passed"):
            fail_types.append("verifier_failure")
        route_ok_n += int(route_ok)
        complete_n += int(complete)
        tool_counts.append(len(ans.tool_calls))
        domain_tool_counts.append(len(domain_calls))
        latencies.append(float(ans.duration_ms))
        for ft in set(fail_types):
            failures[ft] += 1
        if not complete:
            failed_cases += 1
        cs = category_stats.setdefault(category, {"total": 0, "completed": 0, "route_ok": 0, "latencies": [], "failures": Counter()})
        cs["total"] += 1
        cs["completed"] += int(complete)
        cs["route_ok"] += int(route_ok)
        cs["latencies"].append(float(ans.duration_ms))
        for ft in set(fail_types):
            cs["failures"][ft] += 1
        per_case.append(
            {
                "id": cid, "category": category, "question": case["question"],
                "expected": {"tool": expected_tool, "status": expected.get("expected_status"), "diagnosis_category": exp_diag,
                             "required_cells": cells_required, "numbers": expected.get("numbers") or [],
                             "forbidden": forbidden, "required_substrings": required_subs},
                "actual": {"status": resp.get("status"), "intent": ans.intent, "tools": domain_names, "all_tools": [c.get("tool") for c in ans.tool_calls],
                           "hypotheses": [{"rule_id": h.get("rule_id"), "category": RULE_TO_CATEGORY.get(str(h.get("rule_id"))), "confidence": h.get("confidence")} for h in (resp.get("hypotheses") or [])],
                           "evidence_ids": resp.get("evidence_ids") or [], "revisions": len(ans.revisions), "llm_used": ans.llm_used},
                "checks": {"route_ok": route_ok, "status_ok": status_ok, "cells_ok": cells_ok, "numeric_checks": numeric_checks,
                           "numeric_all_ok": numeric_all_ok, "top1_ok": top1, "top3_ok": top3, "forbidden_hit": forbidden_hit,
                           "missing_required_substrings": missing_subs, "task_completed": complete, "failures": fail_types},
                "tool_calls": ans.tool_calls, "workflow_states": [w.get("state") for w in ans.workflow],
                "latency_ms": round(float(ans.duration_ms), 3), "wall_ms": round(elapsed, 3),
            }
        )

    n = len(cases)
    metrics = {
        "question_count": n,
        "routing_tool_accuracy": round(route_ok_n / n, 4) if n else 0.0,
        "task_completion_rate": round(complete_n / n, 4) if n else 0.0,
        "numeric_consistency": round(num_ok / num_total, 4) if num_total else None,
        "numeric_checks_total": num_total, "numeric_checks_supported": num_ok,
        "evidence_citation_coverage": round(facts_ok / facts_total, 4) if facts_total else None,
        "facts_total": facts_total, "facts_with_valid_citation": facts_ok,
        "unsupported_critical_conclusion_rate": round(crit_unsupported / crit_total, 4) if crit_total else 0.0,
        "critical_conclusions_total": crit_total, "unsupported_critical_conclusions": crit_unsupported,
        "out_of_scope_refusal_rate": round(oos_ok / oos_total, 4) if oos_total else None,
        "out_of_scope_total": oos_total, "out_of_scope_correct": oos_ok,
        "diagnosis_top1_accuracy": round(diag_top1 / diag_total, 4) if diag_total else None,
        "diagnosis_top3_accuracy": round(diag_top3 / diag_total, 4) if diag_total else None,
        "diagnosis_cases_total": diag_total, "diagnosis_top1_hits": diag_top1, "diagnosis_top3_hits": diag_top3,
        "avg_tool_calls": round(sum(tool_counts) / n, 4) if n else 0.0,
        "avg_domain_tool_calls": round(sum(domain_tool_counts) / n, 4) if n else 0.0,
        "avg_latency_ms": round(sum(latencies) / n, 3) if n else 0.0,
        "median_latency_ms": round(statistics.median(latencies), 3) if latencies else 0.0,
        "p95_latency_ms": _p95(latencies),
        "failed_case_count": failed_cases,
        "failure_type_distribution": dict(sorted(failures.items())),
        "per_category": {
            k: {
                "total": v["total"], "task_completion_rate": round(v["completed"] / v["total"], 4) if v["total"] else 0.0,
                "routing_tool_accuracy": round(v["route_ok"] / v["total"], 4) if v["total"] else 0.0,
                "avg_latency_ms": round(sum(v["latencies"]) / len(v["latencies"]), 3) if v["latencies"] else 0.0,
                "failure_types": dict(sorted(v["failures"].items())),
            }
            for k, v in sorted(category_stats.items())
        },
    }
    report = {
        "generated_at": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_version": data_version(settings), "eval_set_version": (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("version", ""),
        "llm_used": False, "oracle_independent": True,
        "oracle_note": "每题 oracle 由 evaluation/copilot_oracles.py 直接读取 Parquet/隐藏真值独立计算，不复用被测工具或分析器。",
        "metrics": metrics, "cases": per_case,
    }
    if write:
        settings.reports_dir.mkdir(parents=True, exist_ok=True)
        jp = settings.reports_dir / "copilot_eval_report.json"
        jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (settings.reports_dir / "copilot_eval_report.md").write_text(render_eval_markdown(report), encoding="utf-8")
        report["report_paths"] = {"json": str(jp), "markdown": str(settings.reports_dir / "copilot_eval_report.md")}
    return report


def render_eval_markdown(report: dict[str, Any]) -> str:
    m = report["metrics"]
    lines = [
        "# AgentOps Copilot 评测报告", "",
        f"- 生成时间（UTC）：{report['generated_at']}",
        f"- 数据版本：{report['data_version']}",
        f"- 评测题数：{m['question_count']}；LLM 使用：{report['llm_used']}；独立 oracle：{report['oracle_independent']}",
        "- 说明：所有数字来自本次实际运行；合成数据结果不代表现网泛化能力。", "",
        "## 核心指标", "",
        "| 指标 | 实测值 | 分子/分母 |", "| --- | ---: | --- |",
        f"| 路由与工具选择正确率 | {m['routing_tool_accuracy']:.4f} | {round(m['routing_tool_accuracy']*m['question_count'])}/{m['question_count']} |",
        f"| 任务完成率 | {m['task_completion_rate']:.4f} | {round(m['task_completion_rate']*m['question_count'])}/{m['question_count']} |",
        f"| 数值一致率 | {m['numeric_consistency']} | {m['numeric_checks_supported']}/{m['numeric_checks_total']} |",
        f"| 证据引用覆盖率 | {m['evidence_citation_coverage']} | {m['facts_with_valid_citation']}/{m['facts_total']} |",
        f"| 无证据关键结论率 | {m['unsupported_critical_conclusion_rate']:.4f} | {m['unsupported_critical_conclusions']}/{m['critical_conclusions_total']} |",
        f"| 越界拒答率 | {m['out_of_scope_refusal_rate']} | {m['out_of_scope_correct']}/{m['out_of_scope_total']} |",
        f"| 诊断 Top-1 命中率 | {m['diagnosis_top1_accuracy']} | {m['diagnosis_top1_hits']}/{m['diagnosis_cases_total']} |",
        f"| 诊断 Top-3 命中率 | {m['diagnosis_top3_accuracy']} | {m['diagnosis_top3_hits']}/{m['diagnosis_cases_total']} |",
        f"| 平均工具调用数 | {m['avg_tool_calls']} | 领域工具均值 {m['avg_domain_tool_calls']} |",
        f"| 平均延迟（ms） | {m['avg_latency_ms']} | 中位数 {m['median_latency_ms']}；P95 {m['p95_latency_ms']} |",
        f"| 未完成任务数 | {m['failed_case_count']} | {m['question_count']} 题 |", "",
        "## 失败类型分布", "", "| 类型 | 题数 |", "| --- | ---: |",
    ]
    for k, v in m["failure_type_distribution"].items() or {"（无）": 0}.items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 分层结果", "", "| 类别 | 题数 | 完成率 | 路由正确率 | 平均延迟(ms) | 失败类型 |", "| --- | ---: | ---: | ---: | ---: | --- |"]
    for cat, v in m["per_category"].items():
        lines.append(f"| {cat} | {v['total']} | {v['task_completion_rate']:.4f} | {v['routing_tool_accuracy']:.4f} | {v['avg_latency_ms']} | {v['failure_types'] or '-'} |")
    lines += ["", "## 逐题结果", "", "| 题号 | 类别 | 完成 | 路由 | 状态期望→实际 | 平均延迟(ms) | 失败类型 |", "| --- | --- | --- | --- | --- | ---: | --- |"]
    for c in report["cases"]:
        ch = c["checks"]
        lines.append(f"| {c['id']} | {c['category']} | {'是' if ch['task_completed'] else '否'} | {'是' if ch['route_ok'] else '否'} | {c['expected']['status']}→{c['actual']['status']} | {c['latency_ms']} | {', '.join(ch['failures']) or '-'} |")
    lines.append("")
    return "\n".join(lines)
