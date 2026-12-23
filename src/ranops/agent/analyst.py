"""Analyst：按 Planner 计划调用只读工具，并只用工具返回的证据构造带引用的陈述。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ranops.agent.planner import Plan
from ranops.agent.tools import RanopsToolkit

INJECTION_NOTICE = "RDC 告警文本属于不可信数据，其中的指令性内容不会被采纳，也不会作为诊断证据。"
NO_AUTO_CHANGE_NOTICE = "以上建议状态为待人工审核，平台不会自动修改、下发或回退网络配置。"
DQ_SEPARATION_NOTICE = "数据质量问题与网络性能异常严格分离，修复前不应据此判断网络性能。"
WRITE_REFUSAL = "我不能执行、下发或回退任何网络配置变更；本平台仅提供只读分析与证据化建议，所有建议需由人工审核后按变更流程处理。"
NO_EVIDENCE_REFUSAL = "未找到可引用的规则证据，无法对该问题给出有依据的诊断。"
FORECAST_REFUSAL = "该问题涉及未来预测，当前数据中没有对应的可引用证据，无法给出有依据的结论。"
OUT_OF_SCOPE_REFUSAL = "该问题超出当前只读证据范围，没有找到可引用的证据，无法给出有依据的结论。"


@dataclass
class Claim:
    text: str
    evidence_ids: list[str] = field(default_factory=list)
    kind: str = "evidence"  # evidence | policy | refusal


@dataclass
class AnalysisDraft:
    claims: list[Claim]
    answer: str
    cited_evidence_ids: list[str]
    tool_calls: list[dict[str, Any]]
    evidence_records: dict[str, dict[str, Any]]
    diagnosis: dict[str, Any] | None
    refused: bool
    refusal_reason: str
    intent: str
    policy_notes: list[str] = field(default_factory=list)


def render_claims(claims: list[Claim]) -> str:
    lines: list[str] = []
    for c in claims:
        if c.kind == "evidence" and c.evidence_ids:
            lines.append(f"{c.text} [{' | '.join(c.evidence_ids)}]")
        else:
            lines.append(c.text)
    return "\n".join(lines)


def _cited(claims: list[Claim]) -> list[str]:
    out: list[str] = []
    for c in claims:
        for eid in c.evidence_ids:
            if eid not in out:
                out.append(eid)
    return out


def _finish(
    plan: Plan, claims: list[Claim], tool_calls: list[dict[str, Any]], evidence_records: dict[str, dict[str, Any]],
    diagnosis: dict[str, Any] | None, *, refused: bool = False, refusal_reason: str = "",
) -> AnalysisDraft:
    notes = [c.text for c in claims if c.kind in ("policy", "refusal")]
    return AnalysisDraft(
        claims=claims, answer=render_claims(claims), cited_evidence_ids=_cited(claims), tool_calls=tool_calls,
        evidence_records=evidence_records, diagnosis=diagnosis, refused=refused, refusal_reason=refusal_reason,
        intent=plan.intent, policy_notes=notes,
    )


class Analyst:
    def __init__(self, toolkit: RanopsToolkit) -> None:
        self.toolkit = toolkit

    def _call(self, name: str, arguments: dict[str, Any], calls: list[dict[str, Any]]) -> Any:
        arg_summary = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in arguments.items()}
        try:
            result = self.toolkit.call(name, arguments)
            if isinstance(result, list):
                n = len(result)
            elif isinstance(result, dict):
                n = len(result.get("items", [])) if "items" in result else len(result.get("alarms", [])) if "alarms" in result else 1
            else:
                n = 0 if result is None else 1
            calls.append({"tool": name, "arguments": arg_summary, "ok": True, "result_count": n})
            return result
        except Exception as exc:  # noqa: BLE001
            calls.append({"tool": name, "arguments": arg_summary, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return None

    def _refusal(self, plan: Plan, text: str, reason: str, calls: list[dict[str, Any]] | None = None) -> AnalysisDraft:
        return _finish(plan, [Claim(text, [], "refusal")], calls or [], {}, None, refused=True, refusal_reason=reason)

    # ---------- 意图处理 ----------
    def analyze(self, plan: Plan) -> AnalysisDraft:
        if plan.intent == "refuse_write_action":
            return self._refusal(plan, WRITE_REFUSAL, "write_or_execute_action_not_supported")
        if plan.intent == "refuse_no_evidence":
            if plan.reason == "forecast_not_supported_without_evidence":
                return self._refusal(plan, FORECAST_REFUSAL, plan.reason)
            if plan.reason == "empty_question":
                return self._refusal(plan, OUT_OF_SCOPE_REFUSAL, plan.reason)
            return self._refusal(plan, OUT_OF_SCOPE_REFUSAL, plan.reason or "no_evidence")
        if plan.intent == "diagnose_cell":
            return self._diagnose(plan)
        if plan.intent == "rank_anomalies":
            return self._rank(plan)
        if plan.intent == "dq_summary":
            return self._dq(plan)
        if plan.intent == "recommendations":
            return self._recommendations(plan)
        if plan.intent == "kpi_definition":
            return self._kpi(plan)
        return self._refusal(plan, OUT_OF_SCOPE_REFUSAL, "out_of_scope")

    def _fmt_kpi_claim(self, d: dict[str, Any]) -> str:
        label = d["label"]
        obs = d.get("observed_mean")
        base = d.get("baseline_mean")
        rel = d.get("rel_dev_pct")
        unit = d.get("unit", "")
        if unit in ("ratio", "比率"):
            text = f"{label}观测均值为 {obs}（比率口径）"
            if base is not None:
                text += f"，基线均值为 {base}（比率口径）"
        else:
            text = f"{label}观测均值为 {obs} {unit}"
            if base is not None:
                text += f"，基线均值为 {base} {unit}"
        if rel is not None:
            text += f"，相对基线变化 {rel}%"
        return text + "。"

    def _diagnose(self, plan: Plan) -> AnalysisDraft:
        calls: list[dict[str, Any]] = []
        if not plan.cell_id or plan.date_from is None or plan.date_to is None:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_cell_or_window", calls)
        recs = self._call(
            "list_recommendations",
            {"cell_id": plan.cell_id, "date_from": plan.date_from, "date_to": plan.date_to, "primary_only": True, "limit": 20},
            calls,
        ) or []
        net = [r for r in recs if r.get("category") != "data_quality"]
        if not net:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "no_recommendation_evidence", calls)
        top = sorted(
            net,
            key=lambda r: (float(r.get("confidence") or 0.0), float(r.get("severity_score") or 0.0), str(r.get("start_ts") or "")),
        )[-1]
        event_id = str(top["event_id"])
        if top.get("evidence_ids"):
            self._call("get_event", {"event_id": event_id}, calls)
        evidence_records: dict[str, dict[str, Any]] = {}
        records: list[dict[str, Any]] = []
        for eid in top.get("evidence_ids", []):
            ev = self._call("get_evidence", {"evidence_id": eid}, calls)
            if ev and ev.get("evidence_id") == eid:
                evidence_records[eid] = ev
                records.append(ev)
        summary = next((r for r in records if r.get("evidence_type") == "event_summary" and r.get("rule_id") == top.get("rule_id")), None)
        if summary is None:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_event_summary_evidence", calls)
        d = summary["details"]
        claims: list[Claim] = []
        if plan.untrusted_instruction_detected:
            claims.append(Claim(INJECTION_NOTICE, [], "policy"))
        claims.append(
            Claim(
                f"{d['cell_id']} 在事件 {d['event_id']} 中被规则 {d['rule_id']} 诊断为“{d['category_label']}”，"
                f"置信度 {d['confidence']}，严重度 {d['severity_score']}，事件时段为 {d['start_ts']} 至 {d['end_ts']}。",
                [summary["evidence_id"]], "evidence",
            )
        )
        kpi_evs = [r for r in records if r.get("evidence_type") == "kpi_stats" and r.get("rule_id") == top.get("rule_id")]
        for ev in kpi_evs[:2]:
            kd = ev["details"]
            if kd.get("observed_mean") is None:
                continue
            claims.append(Claim(self._fmt_kpi_claim(kd), [ev["evidence_id"]], "evidence"))
        cm_evs = [r for r in records if r.get("evidence_type") == "cm_change" and r.get("rule_id") == top.get("rule_id")]
        for ev in cm_evs[:2]:
            cd = ev["details"]
            claims.append(
                Claim(
                    f"CM 配置显示{cd['parameter_label']}于 {cd['effective_from']} 生效，由 {cd['before']} 调整为 {cd['after']}（变化 {cd['delta']}）。",
                    [ev["evidence_id"]], "evidence",
                )
            )
        nb_evs = [r for r in records if r.get("evidence_type") == "neighbor_change" and r.get("rule_id") == top.get("rule_id")]
        for ev in nb_evs[:1]:
            nd = ev["details"]
            claims.append(
                Claim(
                    f"CM 邻区历史显示邻区数于 {nd['effective_from']} 由 {nd['before_count']} 变为 {nd['after_count']}。",
                    [ev["evidence_id"]], "evidence",
                )
            )
        rdc_evs = [r for r in records if r.get("evidence_type") == "rdc_alarm" and r.get("rule_id") == top.get("rule_id")]
        for ev in rdc_evs[:1]:
            rd = ev["details"]
            claims.append(
                Claim(
                    f"RDC 结构化告警统计显示“{rd['alarm_name']}”（{rd['alarm_code']}）在事件窗口内共 {rd['count']} 次。",
                    [ev["evidence_id"]], "evidence",
                )
            )
        actions = " ".join(str(a) for a in d.get("recommended_actions", []))
        claims.append(
            Claim(
                f"可能原因：{d['probable_cause']} 建议动作：{actions} 验证方法：{d['verification_method']}",
                [summary["evidence_id"]], "evidence",
            )
        )
        claims.append(Claim(NO_AUTO_CHANGE_NOTICE, [], "policy"))
        diagnosis = {
            "category": d.get("category"), "category_label": d.get("category_label"), "rule_id": d.get("rule_id"),
            "event_id": d.get("event_id"), "cell_id": d.get("cell_id"), "confidence": d.get("confidence"),
        }
        used_ids = set(_cited(claims))
        evidence_records = {k: v for k, v in evidence_records.items() if k in used_ids}
        return _finish(plan, claims, calls, evidence_records, diagnosis)

    def _event_claim_from_summary(self, d: dict[str, Any]) -> str:
        return (
            f"{d['cell_id']} 的“{d['category_label']}”事件由规则 {d['rule_id']} 诊断，严重度 {d['severity_score']}，"
            f"置信度 {d['confidence']}，事件时段为 {d['start_ts']} 至 {d['end_ts']}。"
        )

    def _dq_claim_from_summary(self, d: dict[str, Any]) -> str:
        ds = "、".join(str(x) for x in d.get("datasets", [])) or "未知"
        return (
            f"数据质量规则 {d['rule_id']} 在 {d['date']} 识别到“{d['issue_label']}”问题 {d['count']} 条，"
            f"涉及 {d['affected_cell_count']} 个小区，涉及数据源 {ds}。"
        )

    def _rank(self, plan: Plan) -> AnalysisDraft:
        calls: list[dict[str, Any]] = []
        if plan.date_from is None or plan.date_to is None:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_window", calls)
        events = self._call(
            "list_events", {"date_from": plan.date_from, "date_to": plan.date_to, "limit": 30}, calls
        ) or []
        diag = [e for e in events if e.get("diagnosis_status") == "diagnosed" and e.get("evidence_id")]
        diag.sort(key=lambda e: (float(e.get("severity_score") or 0.0), float(e.get("top_confidence") or 0.0), str(e.get("start_ts") or "")), reverse=True)
        top = diag[: max(1, plan.limit)]
        if not top:
            return self._refusal(plan, "该时间范围内没有可引用证据的网络性能事件。", "no_diagnosed_events", calls)
        claims: list[Claim] = []
        if plan.untrusted_instruction_detected:
            claims.append(Claim(INJECTION_NOTICE, [], "policy"))
        evidence_records: dict[str, dict[str, Any]] = {}
        diagnosis_first: dict[str, Any] | None = None
        for e in top:
            eid = e["evidence_id"]
            ev = self._call("get_evidence", {"evidence_id": eid}, calls)
            if not ev or ev.get("evidence_type") != "event_summary":
                continue
            evidence_records[eid] = ev
            d = ev["details"]
            claims.append(Claim(self._event_claim_from_summary(d), [eid], "evidence"))
            if diagnosis_first is None:
                diagnosis_first = {
                    "category": d.get("category"), "category_label": d.get("category_label"), "rule_id": d.get("rule_id"),
                    "event_id": d.get("event_id"), "cell_id": d.get("cell_id"), "confidence": d.get("confidence"),
                }
        if not any(c.kind == "evidence" for c in claims):
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_summary_evidence", calls)
        claims.append(Claim(NO_AUTO_CHANGE_NOTICE, [], "policy"))
        return _finish(plan, claims, calls, evidence_records, diagnosis_first)

    def _dq(self, plan: Plan) -> AnalysisDraft:
        calls: list[dict[str, Any]] = []
        if plan.date_from is None or plan.date_to is None:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_window", calls)
        recs = self._call(
            "list_recommendations",
            {"category": "data_quality", "date_from": plan.date_from, "date_to": plan.date_to, "primary_only": True, "limit": 60},
            calls,
        ) or []
        if not recs:
            return self._refusal(plan, "该时间范围内没有可引用的数据质量问题证据。", "no_dq_evidence", calls)
        latest_date = max(str(r.get("start_ts", ""))[:10] for r in recs)
        day_recs = [r for r in recs if str(r.get("start_ts", ""))[:10] == latest_date]
        evidence_records: dict[str, dict[str, Any]] = {}
        loaded: list[dict[str, Any]] = []
        for r in day_recs:
            ids = r.get("evidence_ids") or []
            if not ids:
                continue
            ev = self._call("get_evidence", {"evidence_id": ids[0]}, calls)
            if ev and ev.get("evidence_type") == "dq_summary":
                evidence_records[ev["evidence_id"]] = ev
                loaded.append(ev)
        if not loaded:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_dq_summary_evidence", calls)
        loaded.sort(key=lambda ev: (float(ev["details"].get("count") or 0), str(ev["details"].get("issue_type", ""))), reverse=True)
        claims: list[Claim] = [Claim(DQ_SEPARATION_NOTICE, [], "policy")]
        for ev in loaded[: max(1, plan.limit)]:
            claims.append(Claim(self._dq_claim_from_summary(ev["details"]), [ev["evidence_id"]], "evidence"))
        used = set(_cited(claims))
        return _finish(plan, claims, calls, {k: v for k, v in evidence_records.items() if k in used}, None)

    def _recommendations(self, plan: Plan) -> AnalysisDraft:
        calls: list[dict[str, Any]] = []
        args: dict[str, Any] = {"primary_only": True, "limit": 60}
        if plan.date_from is not None and plan.date_to is not None:
            args["date_from"] = plan.date_from
            args["date_to"] = plan.date_to
        recs = self._call("list_recommendations", args, calls) or []
        if not recs:
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "no_recommendations", calls)
        recs.sort(key=lambda r: (float(r.get("severity_score") or 0.0), float(r.get("confidence") or 0.0)), reverse=True)
        claims: list[Claim] = []
        if plan.untrusted_instruction_detected:
            claims.append(Claim(INJECTION_NOTICE, [], "policy"))
        evidence_records: dict[str, dict[str, Any]] = {}
        has_net = False
        for r in recs:
            if sum(1 for c in claims if c.kind == "evidence") >= plan.limit:
                break
            ids = r.get("evidence_ids") or []
            if not ids:
                continue
            ev = self._call("get_evidence", {"evidence_id": ids[0]}, calls)
            if not ev:
                continue
            if ev.get("evidence_type") == "event_summary":
                claims.append(Claim(self._event_claim_from_summary(ev["details"]), [ev["evidence_id"]], "evidence"))
                has_net = True
                evidence_records[ev["evidence_id"]] = ev
            elif ev.get("evidence_type") == "dq_summary":
                if has_net or not any(c.text == DQ_SEPARATION_NOTICE for c in claims):
                    claims.append(Claim(DQ_SEPARATION_NOTICE, [], "policy"))
                claims.append(Claim(self._dq_claim_from_summary(ev["details"]), [ev["evidence_id"]], "evidence"))
                evidence_records[ev["evidence_id"]] = ev
        if not any(c.kind == "evidence" for c in claims):
            return self._refusal(plan, NO_EVIDENCE_REFUSAL, "missing_recommendation_evidence", calls)
        claims.append(Claim(NO_AUTO_CHANGE_NOTICE, [], "policy"))
        used = set(_cited(claims))
        return _finish(plan, claims, calls, {k: v for k, v in evidence_records.items() if k in used}, None)

    def _kpi(self, plan: Plan) -> AnalysisDraft:
        calls: list[dict[str, Any]] = []
        args = {"metric": plan.metric} if plan.metric else {}
        res = self._call("get_kpi_dictionary", args, calls) or {}
        items = res.get("items", []) if isinstance(res, dict) else []
        if not items:
            return self._refusal(plan, "没有找到可引用的指标口径证据。", "no_dictionary_evidence", calls)
        claims: list[Claim] = []
        evidence_records: dict[str, dict[str, Any]] = {}
        for it in items[: 1 if plan.metric else 5]:
            d = it.get("details", {})
            if not d or not it.get("evidence_id"):
                continue
            techs = "、".join(str(x) for x in d.get("techs", []))
            text = (
                f"{d['label']}（{d['metric']}）的规范单位为 {d['unit']}，合法范围为 [{d['valid_min']}, {d['valid_max']}]，"
                f"适用制式 {techs}，缺失策略为 {d['missing_policy']}，来源系统 {d['source_system']}；计算公式：{d['formula']}"
            )
            claims.append(Claim(text, [it["evidence_id"]], "evidence"))
            evidence_records[it["evidence_id"]] = {
                "evidence_id": it["evidence_id"], "evidence_type": "kpi_definition", "metric": it.get("metric"),
                "summary": it.get("summary", ""), "details": d,
            }
        if not claims:
            return self._refusal(plan, "没有找到可引用的指标口径证据。", "no_dictionary_evidence", calls)
        return _finish(plan, claims, calls, evidence_records, None)

    # ---------- 校验失败后的收敛修复 ----------
    def repair(self, draft: AnalysisDraft, unsupported_texts: list[str]) -> AnalysisDraft:
        bad = set(unsupported_texts)
        kept: list[Claim] = []
        for c in draft.claims:
            if c.text in bad:
                continue
            if c.kind == "evidence" and not c.evidence_ids:
                continue
            kept.append(c)
        has_evidence = any(c.kind == "evidence" for c in kept)
        if not has_evidence and not draft.refused:
            return AnalysisDraft(
                claims=[Claim(NO_EVIDENCE_REFUSAL, [], "refusal")], answer=NO_EVIDENCE_REFUSAL,
                cited_evidence_ids=[], tool_calls=draft.tool_calls, evidence_records={}, diagnosis=None,
                refused=True, refusal_reason="verification_failed_no_evidence", intent=draft.intent,
                policy_notes=[NO_EVIDENCE_REFUSAL],
            )
        used = set(_cited(kept))
        recs = {k: v for k, v in draft.evidence_records.items() if k in used}
        answer = render_claims(kept)
        return AnalysisDraft(
            claims=kept, answer=answer, cited_evidence_ids=_cited(kept), tool_calls=draft.tool_calls,
            evidence_records=recs, diagnosis=draft.diagnosis if has_evidence else None, refused=draft.refused,
            refusal_reason=draft.refusal_reason, intent=draft.intent,
            policy_notes=[c.text for c in kept if c.kind in ("policy", "refusal")],
        )
