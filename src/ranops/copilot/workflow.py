"""受控工作流：显式状态机 scope → plan → validate_tool_call → execute_tools → build_evidence → analyze → verify → respond。"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import ValidationError

from ranops.config import Settings, utc_now
from ranops.copilot.analyzer import analyze
from ranops.copilot.evidence import EvidenceStore, error_envelope, round_floats
from ranops.copilot.gold import data_version
from ranops.copilot.llm import NullPlanLLM, PlanLLMAdapter
from ranops.copilot.schema import CopilotResponse
from ranops.copilot.tools import CopilotToolkit, tool_catalog
from ranops.copilot.verifier import Verifier, fallback_response

STATES = ["scope", "plan", "validate_tool_call", "execute_tools", "build_evidence", "analyze", "verify", "respond"]
CLUSTERS = ("天河", "越秀", "海珠", "白云", "番禺")
CLUSTER_RE = re.compile("|".join(CLUSTERS))
BAND_RE = re.compile(r"\b(GSM900|GSM1800|UMTS900|UMTS2100|LTE1800|LTE2100|LTE2600|NR700|NR2600|NR3500)\b", re.IGNORECASE)
ALARM_CODE_RE = re.compile(r"RDC-\d{4}")


@dataclass
class CopilotAnswer:
    answer_id: str
    asked_at: str
    question: str
    response: dict[str, Any]
    status: str
    intent: str
    scope: dict[str, Any]
    plan: dict[str, Any]
    workflow: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    verification: dict[str, Any]
    revisions: list[dict[str, Any]]
    evidence: dict[str, Any] = field(default_factory=dict)
    llm_used: bool = False
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeterministicPlanner:
    """把已解析 scope 映射为工具计划；不生成事实，不访问隐藏真值。"""

    @staticmethod
    def _limit(q: str, default: int = 5, maximum: int = 50) -> int:
        for pat in (r"前\s*(\d+)", r"top\s*(\d+)", r"最严重的?\s*(\d+)", r"(\d+)\s*个(?:最|小区|案例|告警|异常)?"):
            m = re.search(pat, q, re.IGNORECASE)
            if m:
                try:
                    return max(1, min(maximum, int(m.group(1))))
                except ValueError:
                    continue
        return default

    @staticmethod
    def _rank_direction(q: str, metric: str) -> str | None:
        if re.search(r"最差|最严重|劣化最大|问题最大|下降最多|降幅最大|跌幅最大", q):
            return None
        if re.search(r"最低|最小|最少", q):
            return "asc"
        if re.search(r"最高|最大|最多|\btop\b|前\s*\d+", q, re.IGNORECASE):
            return "desc"
        return None

    @staticmethod
    def _rank_basis(q: str) -> str:
        return "degradation" if re.search(r"劣化|恶化|相对基线|较基线|偏离最大|降幅|跌幅|变化最大|回归", q) else "value"

    @staticmethod
    def _single_tech(scope: dict[str, Any]) -> str | None:
        tf = scope.get("tech_filter") or []
        return tf[0] if len(tf) == 1 else None

    @staticmethod
    def _empty_plan(intent: str, *, terminal: str | None = None, reason: str = "") -> dict[str, Any]:
        return {
            "intent": intent, "complexity": "simple", "terminal": terminal, "reason": reason,
            "rounds": [], "expected_tools": [], "max_rounds": 4, "max_tool_calls": 5,
        }

    def make_plan(self, question: str, scope: dict[str, Any]) -> dict[str, Any]:
        q = question
        intent = scope.get("intent", "unsupported")
        if scope.get("scope_status") == "out_of_scope":
            return self._empty_plan(intent, terminal="out_of_scope", reason="scope_out_of_scope")
        if intent in ("refuse_write", "refuse_forecast", "out_of_scope"):
            return self._empty_plan(intent, terminal="out_of_scope", reason=f"policy_{intent}")
        if scope.get("scope_status") == "needs_clarification":
            return self._empty_plan(intent, terminal="clarify", reason="scope_ambiguity")
        if intent == "unsupported":
            return self._empty_plan(intent, terminal="out_of_scope", reason="intent_unsupported")
        tw = scope.get("time_window") or {}
        start, end = tw.get("start"), tw.get("end")
        if not start or not end:
            return self._empty_plan(intent, terminal="clarify", reason="time_window_missing")
        cells = [c.get("cell_id") for c in (scope.get("cells") or []) if c.get("cell_id")]
        cell = cells[0] if cells else None
        metrics = list(scope.get("metrics") or [])
        metric = metrics[0] if metrics else None
        tech = self._single_tech(scope)
        cluster_m = CLUSTER_RE.search(q)
        band_m = BAND_RE.search(q)
        limit = self._limit(q, 5)

        if intent == "query_kpi":
            if not cell or not metric:
                return self._empty_plan(intent, terminal="clarify", reason="cell_or_metric_missing")
            args = {"cell_id": cell, "metric": metric, "start_time": start, "end_time": end, "granularity": "window", "baseline_days": 14, "max_points": 24, "include_series": True}
            return {"intent": intent, "metric": metric, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "query_kpi", "arguments": args}]],
                    "expected_tools": ["query_kpi"], "max_rounds": 4, "max_tool_calls": 5, "cell_id": cell, "time_window": tw}

        if intent == "trend":
            if not cell or not metric:
                return self._empty_plan(intent, terminal="clarify", reason="cell_or_metric_missing")
            args = {"cell_id": cell, "metric": metric, "start_time": start, "end_time": end, "granularity": "daily", "baseline_days": 14, "max_points": 32, "include_series": True}
            return {"intent": intent, "metric": metric, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "query_kpi", "arguments": args}]],
                    "expected_tools": ["query_kpi"], "max_rounds": 4, "max_tool_calls": 5, "cell_id": cell, "time_window": tw}

        if intent == "rank_cells":
            if not metric:
                return self._empty_plan(intent, terminal="clarify", reason="metric_missing")
            args = {
                "metric": metric, "start_time": start, "end_time": end, "direction": self._rank_direction(q, metric),
                "basis": self._rank_basis(q), "limit": limit, "min_observed_ratio": 0.5,
            }
            if tech:
                args["tech"] = tech
            if cluster_m:
                args["cluster"] = cluster_m.group(0)
            if band_m:
                args["band"] = band_m.group(1).upper()
            return {"intent": intent, "metric": metric, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "rank_cells", "arguments": args}]],
                    "expected_tools": ["rank_cells"], "max_rounds": 4, "max_tool_calls": 5, "time_window": tw}

        if intent == "anomaly_cases":
            args = {"start_time": start, "end_time": end, "min_anomaly_hours": 2, "gap_tolerance_hours": 2, "limit": max(limit, 10) if limit > 10 else 10}
            if cell:
                args["cell_id"] = cell
            if tech:
                args["tech"] = tech
            if metric:
                args["metric"] = metric
            return {"intent": intent, "metric": metric, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "get_anomaly_cases", "arguments": args}]],
                    "expected_tools": ["get_anomaly_cases"], "max_rounds": 4, "max_tool_calls": 5, "time_window": tw}

        if intent == "search_alerts":
            args = {"start_time": start, "end_time": end, "limit": 20}
            if cell:
                args["cell_id"] = cell
            if tech:
                args["tech"] = tech
            code_m = ALARM_CODE_RE.search(q)
            if code_m:
                args["alarm_code"] = code_m.group(0).upper()
            cat_map = {"退服": "outage", "干扰": "interference", "拥塞": "congestion", "传输": "transport", "硬件": "hardware", "邻区": "neighbor_issue"}
            for kw, cat in cat_map.items():
                if kw in q:
                    args["category"] = cat
                    break
            if "未知告警码" in q:
                args["known_only"] = False
            return {"intent": intent, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "search_alerts", "arguments": args}]],
                    "expected_tools": ["search_alerts"], "max_rounds": 4, "max_tool_calls": 5, "time_window": tw}

        if intent == "compare_cm":
            if not cell:
                return self._empty_plan(intent, terminal="clarify", reason="cell_missing")
            args = {"cell_id": cell, "from_time": start, "to_time": end, "include_neighbors": True}
            return {"intent": intent, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "compare_cm", "arguments": args}]],
                    "expected_tools": ["compare_cm"], "max_rounds": 4, "max_tool_calls": 5, "cell_id": cell, "time_window": tw}

        if intent in ("report_prepare", "dq"):
            report_date = str(start)[:10]
            sections = ["overview", "data_quality"] if intent == "dq" else ["overview", "kpi_summary", "anomalies", "cm_changes", "alerts", "data_quality"]
            args = {"report_date": report_date, "timezone": "Asia/Shanghai" if re.search(r"本地|北京|Asia/Shanghai|东八区", q) else "UTC", "sections": sections}
            if tech:
                args["tech"] = tech
            if cells:
                args["cell_ids"] = cells
            return {"intent": intent, "complexity": "simple", "terminal": None, "rounds": [[{"tool": "prepare_report_data", "arguments": args}]],
                    "expected_tools": ["prepare_report_data"], "max_rounds": 4, "max_tool_calls": 5, "report_date": report_date, "time_window": tw}

        if intent == "diagnose":
            case_args: dict[str, Any] = {"start_time": start, "end_time": end, "min_anomaly_hours": 2, "gap_tolerance_hours": 2, "limit": 5}
            if cell:
                case_args["cell_id"] = cell
            if tech:
                case_args["tech"] = tech
            fallback: dict[str, Any] = {}
            if cell:
                fallback.update({"cell_id": cell, "start_time": start, "end_time": end})
                if metrics:
                    fallback["metrics"] = metrics[:6]
            evidence_args = {"include_cm": True, "include_alerts": True, "include_dq": True, "max_points": 8}
            step2 = {"tool": "get_case_evidence", "arguments": evidence_args, "_use_top_case": True}
            if fallback:
                step2["_fallback"] = fallback
            return {
                "intent": intent, "metric": metric, "complexity": "complex", "terminal": None,
                "rounds": [[{"tool": "get_anomaly_cases", "arguments": case_args}], [step2]],
                "expected_tools": ["get_anomaly_cases", "get_case_evidence"], "max_rounds": 6, "max_tool_calls": 10,
                "cell_id": cell, "time_window": tw, "metrics": metrics,
            }

        return self._empty_plan(intent, terminal="out_of_scope", reason="no_plan_matched")


class CopilotAgent:
    """AgentOps Copilot 运行时。核心路径默认不使用任何 LLM。"""

    def __init__(self, settings: Settings, toolkit: CopilotToolkit | None = None, store: EvidenceStore | None = None,
                 llm_planner: PlanLLMAdapter | None = None) -> None:
        self.settings = settings
        self.store = store if store is not None else (toolkit.store if toolkit is not None else EvidenceStore())
        self.toolkit = toolkit or CopilotToolkit(settings, self.store)
        self.verifier = Verifier(self.store)
        self.planner = DeterministicPlanner()
        self.llm_planner: PlanLLMAdapter = llm_planner if llm_planner is not None else NullPlanLLM()
        self.dv = data_version(settings)

    # ---------- helpers ----------
    @staticmethod
    def _tool_call_record(env: dict[str, Any], *, source: str, round_no: int | None = None, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "round": round_no, "source": source, "tool": env.get("tool"), "arguments": round_floats(arguments if arguments is not None else env.get("query")),
            "ok": bool(env.get("ok")), "evidence_id": env.get("evidence_id"), "error": env.get("error"),
            "elapsed_ms": env.get("elapsed_ms"), "data_version": env.get("data_version"),
        }

    @staticmethod
    def _is_empty(env: dict[str, Any]) -> bool:
        if not env.get("ok"):
            return False
        tool, res = env.get("tool"), env.get("result") or {}
        if tool == "query_kpi":
            return (res.get("query") or {}).get("value") is None
        if tool == "rank_cells":
            return not (res.get("rows") or [])
        if tool == "get_anomaly_cases":
            return not (res.get("cases") or [])
        if tool == "search_alerts":
            return res.get("total_matched", 0) == 0
        if tool == "get_case_evidence":
            return (not res.get("has_anomalies")) and not (res.get("metric_summaries") or [])
        if tool == "prepare_report_data":
            return not (res.get("sections") or {})
        return False

    def _resolve_round_call(self, call: dict[str, Any], executed_envs: list[dict[str, Any]], question: str) -> tuple[str, dict[str, Any]] | tuple[None, dict[str, Any]]:
        name = call.get("tool")
        args = dict(call.get("arguments") or {})
        if call.get("_use_top_case"):
            case = None
            for env in reversed(executed_envs):
                if env.get("tool") == "get_anomaly_cases" and env.get("ok"):
                    cases = (env.get("result") or {}).get("cases") or []
                    if cases:
                        case = cases[0]
                    break
            if case is not None:
                args = {"case_id": case["case_id"], **args}
            elif call.get("_fallback"):
                args = {**args, **call["_fallback"]}
            else:
                return None, {"code": "NO_CASE_FOR_EVIDENCE", "message": "上一轮未找到异常案例，且没有可回退的小区时间范围。"}
        return name, args

    def _sanitize_llm_plan(self, proposal: dict[str, Any], base_plan: dict[str, Any]) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]], bool]:
        """白名单 + Pydantic + 预算校验 LLM 提议；返回 (rounds, errors, accepted)。"""
        errors: list[dict[str, Any]] = []
        rounds_in: list[Any] = []
        if isinstance(proposal.get("rounds"), list):
            rounds_in = proposal["rounds"]
        elif isinstance(proposal.get("tool_calls"), list):
            rounds_in = [proposal["tool_calls"]]
        max_rounds = int(base_plan.get("max_rounds", 4))
        max_calls = int(base_plan.get("max_tool_calls", 5))
        used = 1  # resolve_scope 已调用
        out: list[list[dict[str, Any]]] = []
        for r_idx, rnd in enumerate(rounds_in[: max_rounds + 2]):
            calls = rnd if isinstance(rnd, list) else ([rnd] if isinstance(rnd, dict) else [])
            if r_idx >= max_rounds:
                errors.append({"code": "BUDGET_EXCEEDED", "message": f"LLM 计划超出最大轮次（{max_rounds}），该轮被拒绝。", "round": r_idx + 1})
                continue
            valid_round: list[dict[str, Any]] = []
            for item in calls:
                if not isinstance(item, dict):
                    errors.append({"code": "INVALID_TOOL_CALL", "message": "工具调用不是对象。", "round": r_idx + 1})
                    continue
                name = item.get("tool") or item.get("name")
                args = item.get("arguments") if "arguments" in item else item.get("args")
                if used >= max_calls:
                    errors.append({"code": "BUDGET_EXCEEDED", "tool": name, "message": f"LLM 计划超出总工具调用预算（{max_calls}），已拒绝。", "round": r_idx + 1})
                    continue
                ok, norm, err = self.toolkit.validate_call(str(name), args or {})
                if not ok:
                    errors.append({"code": (err or {}).get("code", "INVALID_TOOL_CALL"), "tool": name, "message": (err or {}).get("message", "非法工具调用"), "details": (err or {}).get("details"), "round": r_idx + 1})
                    continue
                valid_round.append({"tool": str(name), "arguments": norm or {}})
                used += 1
            if valid_round:
                out.append(valid_round)
        return out, errors, bool(out)

    # ---------- main ----------
    def ask(self, question: str, *, log: bool = False) -> CopilotAnswer:
        started = time.perf_counter()
        q = (question or "").strip()
        workflow: list[dict[str, Any]] = []
        tool_trace: list[dict[str, Any]] = []
        revisions: list[dict[str, Any]] = []
        verification_dict: dict[str, Any] = {}
        plan: dict[str, Any] = {}
        scope_env: dict[str, Any] = {}
        response: dict[str, Any] = {}
        llm_used = False
        calls_used = 0

        def trace(state: str, status: str, detail: Any, dur_ms: float) -> None:
            workflow.append({"seq": len(workflow) + 1, "state": state, "status": status, "detail": detail, "duration_ms": round(dur_ms, 3)})

        try:
            # 1) scope
            t = time.perf_counter()
            scope_env = self.toolkit.call("resolve_scope", {"question": q})
            calls_used += 1
            tool_trace.append(self._tool_call_record(scope_env, source="scope", arguments={"question": q}))
            scope_res = (scope_env.get("result") or {}) if scope_env.get("ok") else {}
            trace("scope", "ok" if scope_env.get("ok") else "error", {
                "scope_status": scope_res.get("scope_status"), "intent": scope_res.get("intent"),
                "cells": [c.get("cell_id") for c in scope_res.get("cells") or []], "metrics": scope_res.get("metrics") or [],
                "time_window": scope_res.get("time_window"), "blocking_issues": [a.get("type") for a in scope_res.get("blocking_issues") or []],
                "out_of_scope_reasons": scope_res.get("out_of_scope_reasons") or [],
            }, (time.perf_counter() - t) * 1000)

            # 2) plan
            t = time.perf_counter()
            if not scope_env.get("ok"):
                plan = self.planner._empty_plan("unsupported", terminal="out_of_scope", reason="scope_tool_failed")
            else:
                plan = self.planner.make_plan(q, scope_res)
            llm_errors: list[dict[str, Any]] = []
            if self.llm_planner.enabled and not plan.get("terminal"):
                proposal = None
                try:
                    proposal = self.llm_planner.propose_plan(q, scope_res, plan, tool_catalog())
                except Exception as exc:  # noqa: BLE001
                    llm_errors.append({"code": "LLM_PLAN_ERROR", "message": f"LLM 规划适配器异常: {type(exc).__name__}"})
                if proposal:
                    rounds_llm, errs_llm, accepted = self._sanitize_llm_plan(proposal, plan)
                    llm_errors.extend(errs_llm)
                    if accepted:
                        plan = dict(plan)
                        plan["rounds"] = rounds_llm
                        plan["expected_tools"] = sorted({c["tool"] for r in rounds_llm for c in r})
                        plan["llm_proposed"] = True
                        plan["llm_errors"] = llm_errors
                        llm_used = True
                    else:
                        plan = dict(plan)
                        plan["llm_errors"] = llm_errors
                        plan["llm_note"] = "llm_plan_rejected_fallback_deterministic"
                else:
                    llm_errors.append({"code": "LLM_NO_PROPOSAL", "message": "LLM 未返回可用计划，使用确定性计划。"})
            plan_trace = {
                "intent": plan.get("intent"), "complexity": plan.get("complexity"), "terminal": plan.get("terminal"),
                "reason": plan.get("reason"), "rounds": len(plan.get("rounds") or []), "tools": [[c["tool"] for c in r] for r in plan.get("rounds") or []],
                "max_rounds": plan.get("max_rounds"), "max_tool_calls": plan.get("max_tool_calls"),
                "llm_used": llm_used, "llm_errors": llm_errors,
            }
            trace("plan", "ok" if not plan.get("terminal") or plan.get("terminal") in ("clarify", "out_of_scope") else "error", plan_trace, (time.perf_counter() - t) * 1000)

            # 3-5) validate → execute → build_evidence rounds
            domain_envs: list[dict[str, Any]] = []
            validate_rounds: list[dict[str, Any]] = []
            execute_rounds: list[dict[str, Any]] = []
            build_rounds: list[dict[str, Any]] = []
            t_validate = t_exec = t_build = 0.0
            max_rounds = int(plan.get("max_rounds", 4))
            max_calls = int(plan.get("max_tool_calls", 5))
            for r_idx, round_calls in enumerate(plan.get("rounds") or []):
                if r_idx >= max_rounds:
                    validate_rounds.append({"round": r_idx + 1, "status": "error", "errors": [{"code": "BUDGET_EXCEEDED", "message": f"超出最大工具轮次 {max_rounds}，未执行该轮。"}]})
                    break
                t0 = time.perf_counter()
                valid_calls: list[tuple[str, dict[str, Any], str]] = []
                val_errors: list[dict[str, Any]] = []
                for call in round_calls:
                    source = "llm" if plan.get("llm_proposed") else "deterministic"
                    name, args = self._resolve_round_call(call, domain_envs, q)
                    if name is None:
                        env = error_envelope(tool=str(call.get("tool")), query=args, code="NO_CASE_FOR_EVIDENCE", message=args.get("message", "无法解析案例证据参数"), data_version=self.dv)
                        domain_envs.append(env)
                        tool_trace.append(self._tool_call_record(env, source=source, round_no=r_idx + 1, arguments=args))
                        val_errors.append({"code": "NO_CASE_FOR_EVIDENCE", "tool": call.get("tool"), "message": args.get("message")})
                        continue
                    if calls_used >= max_calls:
                        val_errors.append({"code": "BUDGET_EXCEEDED", "tool": name, "message": f"总工具调用数超过预算 {max_calls}，已拒绝 {name}。"})
                        continue
                    ok, norm, err = self.toolkit.validate_call(name, args)
                    if not ok:
                        err = err or {"code": "INVALID_TOOL_CALL", "message": "非法工具调用"}
                        env = error_envelope(tool=str(name), query=args, code=err.get("code", "INVALID_TOOL_CALL"), message=err.get("message", "参数校验失败"), data_version=self.dv, details=err.get("details"))
                        domain_envs.append(env)
                        tool_trace.append(self._tool_call_record(env, source=source, round_no=r_idx + 1, arguments=args))
                        val_errors.append({"code": err.get("code", "INVALID_TOOL_CALL"), "tool": name, "message": err.get("message"), "details": err.get("details")})
                        continue
                    valid_calls.append((name, norm or {}, source))
                t_validate += (time.perf_counter() - t0) * 1000
                validate_rounds.append({"round": r_idx + 1, "status": "ok" if not val_errors else ("partial" if valid_calls else "error"), "validated": [c[0] for c in valid_calls], "errors": val_errors})
                # execute
                t0 = time.perf_counter()
                executed: list[dict[str, Any]] = []
                for name, norm, source in valid_calls:
                    calls_used += 1
                    env = self.toolkit.call(name, norm)
                    domain_envs.append(env)
                    executed.append(env)
                    tool_trace.append(self._tool_call_record(env, source=source, round_no=r_idx + 1, arguments=norm))
                t_exec += (time.perf_counter() - t0) * 1000
                execute_rounds.append({"round": r_idx + 1, "status": "ok" if any(e.get("ok") for e in executed) else ("skipped" if not executed else "error"),
                                       "calls": [{"tool": e.get("tool"), "ok": e.get("ok"), "evidence_id": e.get("evidence_id"), "error": e.get("error")} for e in executed]})
                # build evidence + empty-result coverage check
                t0 = time.perf_counter()
                empty_checks: list[dict[str, Any]] = []
                for env in executed:
                    if self._is_empty(env):
                        cov = (env.get("data_quality") or {}).get("coverage")
                        if cov is None:
                            # 空结果且缺少覆盖信息时，调用 resolve_scope 检查时间范围与数据覆盖
                            check = self.toolkit.call("resolve_scope", {"question": q})
                            calls_used += 1
                            tool_trace.append(self._tool_call_record(check, source="empty_result_coverage_check", round_no=r_idx + 1, arguments={"question": q}))
                            cov = ((check.get("result") or {}).get("coverage")) if check.get("ok") else None
                        outside = bool((cov or {}).get("outside_coverage")) if cov else None
                        empty_checks.append({
                            "tool": env.get("tool"), "evidence_id": env.get("evidence_id"), "empty": True, "coverage": cov,
                            "decision": ("out_of_coverage" if outside else ("no_matching_records_within_coverage" if cov else "coverage_unavailable")),
                        })
                if not executed and not val_errors:
                    empty_checks.append({"round": r_idx + 1, "note": "该轮没有可执行调用。"})
                t_build += (time.perf_counter() - t0) * 1000
                build_rounds.append({"round": r_idx + 1, "status": "ok" if executed else "skipped", "evidence_ids": [e.get("evidence_id") for e in executed if e.get("evidence_id")], "empty_result_checks": empty_checks})
                if not executed:
                    break
            if plan.get("terminal"):
                trace("validate_tool_call", "skipped", {"reason": f"terminal={plan.get('terminal')}"}, 0.0)
                trace("execute_tools", "skipped", {"reason": "no_domain_tool_planned"}, 0.0)
                trace("build_evidence", "skipped", {"reason": "no_domain_evidence_requested"}, 0.0)
            else:
                trace("validate_tool_call", "ok" if all(r.get("status") == "ok" for r in validate_rounds) else "partial_error",
                      {"rounds": validate_rounds, "total_calls_used": calls_used, "budget": max_calls}, t_validate)
                trace("execute_tools", "ok" if any(r.get("status") == "ok" for r in execute_rounds) else "no_success",
                      {"rounds": execute_rounds, "calls_used": calls_used, "max_tool_calls": max_calls}, t_exec)
                trace("build_evidence", "ok" if any(r.get("evidence_ids") for r in build_rounds) else "empty",
                      {"rounds": build_rounds, "evidence_count": len([e for e in domain_envs if e.get("evidence_id")])}, t_build)

            # 6) analyze
            t = time.perf_counter()
            response = analyze(scope_env, plan, domain_envs, self.dv)
            trace("analyze", "ok", {"status": response.get("status"), "facts": len(response.get("facts") or []), "anomalies": len(response.get("anomalies") or []),
                                    "hypotheses": len(response.get("hypotheses") or []), "recommendations": len(response.get("recommendations") or [])}, (time.perf_counter() - t) * 1000)

            # 7) verify (+ at most 2 revisions)
            t = time.perf_counter()
            verification = self.verifier.verify(response)
            while not verification.passed and len(revisions) < 2:
                before = verification
                revised = self.verifier.revise(response, before)
                new_v = self.verifier.verify(revised)
                revisions.append({
                    "attempt": len(revisions) + 1, "before_passed": before.passed, "after_passed": new_v.passed,
                    "before_issue_codes": sorted({i["code"] for i in before.issues}), "after_issue_codes": sorted({i["code"] for i in new_v.issues}),
                    "before_issue_count": len(before.issues), "after_issue_count": len(new_v.issues),
                })
                response, verification = revised, new_v
            if not verification.passed:
                response = fallback_response(response.get("scope") or {}, "Verifier 两次修订后仍未通过，收敛为证据不足，不输出未经验证的结论。", [])
                new_v = self.verifier.verify(response)
                revisions.append({"attempt": "fallback", "before_passed": False, "after_passed": new_v.passed,
                                  "before_issue_codes": sorted({i["code"] for i in verification.issues}), "after_issue_codes": sorted({i["code"] for i in new_v.issues}),
                                  "before_issue_count": len(verification.issues), "after_issue_count": len(new_v.issues)})
                verification = new_v
            verification_dict = verification.to_dict()
            trace("verify", "passed" if verification.passed else "failed", {
                "passed": verification.passed, "revisions": revisions, "issue_count": len(verification.issues),
                "issue_codes": sorted({i["code"] for i in verification.issues}), "numeric_claims_total": verification.numeric_total,
                "numeric_claims_supported": verification.numeric_supported, "citation_checks_total": verification.citation_checks,
                "citation_checks_supported": verification.citation_supported,
            }, (time.perf_counter() - t) * 1000)

            # 8) respond: 最终 Schema 强校验
            t = time.perf_counter()
            try:
                response = CopilotResponse.model_validate(response).model_dump()
            except ValidationError as exc:
                response = fallback_response({}, f"最终输出不符合 Schema，已收敛为证据不足: {exc.errors()[:2]}", [])
            trace("respond", "ok", {"status": response.get("status"), "evidence_ids": len(response.get("evidence_ids") or [])}, (time.perf_counter() - t) * 1000)
        except Exception as exc:  # noqa: BLE001 - 工作流边界：未知异常也转结构化响应
            response = fallback_response({}, f"工作流内部错误已捕获: {type(exc).__name__}: {exc}", [])
            verification_dict = self.verifier.verify(response).to_dict()
            for st in STATES:
                if not any(w["state"] == st for w in workflow):
                    trace(st, "error", {"error": f"{type(exc).__name__}"}, 0.0)

        # 保证 8 个状态按顺序完整出现
        present = {w["state"] for w in workflow}
        for st in STATES:
            if st not in present:
                trace(st, "skipped", {"reason": "not_reached"}, 0.0)
        order = {s: i for i, s in enumerate(STATES)}
        workflow.sort(key=lambda w: (order.get(w["state"], 99), w["seq"]))
        for i, w in enumerate(workflow, start=1):
            w["seq"] = i
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        answer = CopilotAnswer(
            answer_id=f"COP-{uuid.uuid4().hex[:12]}", asked_at=utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"), question=q,
            response=response, status=response.get("status", "insufficient_evidence"),
            intent=(plan.get("intent") if plan else None) or "unknown", scope=response.get("scope") or {},
            plan=plan, workflow=workflow, tool_calls=tool_trace, verification=verification_dict, revisions=revisions,
            evidence={eid: self.store.get(eid) for eid in (response.get("evidence_ids") or []) if self.store.get(eid) is not None},
            llm_used=llm_used, duration_ms=duration_ms,
        )
        if log:
            try:
                path = self.settings.logs_dir / "copilot_audit.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(answer.to_dict(), ensure_ascii=False) + "\n")
            except Exception:  # noqa: BLE001
                pass
        return answer
