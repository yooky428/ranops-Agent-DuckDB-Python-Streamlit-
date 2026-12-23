"""受控 Agent 运行时：显式工作流 Planner → Analyst(只读工具) → JSON 编排 → Verifier；最终输出为经校验的 JSON。"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from ranops.agent.analyst import AnalysisDraft, Analyst
from ranops.agent.llm import LLMAdapter, NullLLM
from ranops.agent.planner import Planner
from ranops.agent.schema import AgentResponse, build_agent_response, refusal_response
from ranops.agent.tools import RanopsToolkit
from ranops.agent.verifier import Verifier
from ranops.config import Settings, utc_now
from ranops.storage.metadata import MetadataStore

WORKFLOW_STEPS = ["plan", "retrieve_evidence", "compose_json", "verify_json", "finalize"]


@dataclass
class AgentAnswer:
    audit_id: str
    asked_at: str
    question: str
    answer: str
    response: dict[str, Any]
    intent: str
    plan: dict[str, Any]
    workflow: list[dict[str, Any]]
    claims: list[dict[str, Any]]
    cited_evidence_ids: list[str]
    verification: dict[str, Any]
    tool_calls: list[dict[str, Any]]
    diagnosis: dict[str, Any] | None
    refused: bool
    refusal_reason: str
    status: str
    llm_used: bool
    llm_note: str = ""
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ControlledAgent:
    def __init__(self, settings: Settings, llm: LLMAdapter | None = None, toolkit: RanopsToolkit | None = None) -> None:
        self.settings = settings
        self.toolkit = toolkit or RanopsToolkit(settings)
        self.planner = Planner(self.toolkit)
        self.analyst = Analyst(self.toolkit)
        self.verifier = Verifier(self.toolkit)
        self.llm: LLMAdapter = llm or NullLLM()

    @staticmethod
    def _claims_from_response(resp: AgentResponse) -> list[dict[str, Any]]:
        claims: list[dict[str, Any]] = []
        if resp.status == "insufficient_evidence" and not resp.facts and not resp.hypotheses and not resp.evidence_ids:
            return [{"text": resp.summary, "evidence_ids": [], "kind": "refusal"}]
        if resp.evidence_ids:
            claims.append({"text": resp.summary, "evidence_ids": list(resp.evidence_ids), "kind": "evidence"})
        for f in resp.facts:
            claims.append({"text": f"{f.metric}: {f.value}; 基线: {f.baseline}", "evidence_ids": [f.evidence_id], "kind": "evidence"})
        for h in resp.hypotheses:
            claims.append({"text": h.statement, "evidence_ids": list(h.supporting), "kind": "evidence"})
        for r in resp.recommendations:
            claims.append({"text": f"{r.action}（验证：{r.validation}；风险与回滚：{r.risk}）", "evidence_ids": list(resp.evidence_ids), "kind": "evidence"})
        if not claims:
            claims.append({"text": resp.summary, "evidence_ids": list(resp.evidence_ids), "kind": "policy" if not resp.evidence_ids else "evidence"})
        return claims

    @staticmethod
    def _diagnosis_from(resp: AgentResponse, draft: AnalysisDraft) -> dict[str, Any] | None:
        summaries = [r for r in draft.evidence_records.values() if r.get("evidence_type") == "event_summary"]
        if resp.status == "confirmed_anomaly" and resp.hypotheses:
            primary = next((s for s in summaries if s.get("details", {}).get("category") not in ("insufficient_evidence", "data_quality")), None)
            d = primary.get("details", {}) if primary else {}
            return {
                "category": d.get("category"), "category_label": d.get("category_label"), "rule_id": resp.hypotheses[0].rule_id,
                "event_id": d.get("event_id"), "cell_id": d.get("cell_id"), "confidence": resp.hypotheses[0].confidence,
                "status": resp.status,
            }
        if resp.status == "insufficient_evidence":
            insuff = next((s for s in summaries if s.get("details", {}).get("category") == "insufficient_evidence"), None)
            d = insuff.get("details", {}) if insuff else {}
            return {
                "category": "insufficient_evidence", "category_label": "证据不足", "rule_id": d.get("rule_id", "R-EVID-001" if d else None),
                "event_id": d.get("event_id"), "cell_id": d.get("cell_id"), "confidence": None, "status": resp.status,
            }
        if resp.status == "data_quality_issue":
            dq = next((s for s in summaries if s.get("details", {}).get("category") == "data_quality"), None)
            d = dq.get("details", {}) if dq else {}
            return {"category": "data_quality", "category_label": "数据质量", "rule_id": d.get("rule_id", "R-DQ-001" if d else None), "event_id": d.get("event_id"), "cell_id": None, "confidence": d.get("confidence"), "status": resp.status}
        return None

    def ask(self, question: str, *, log: bool = True) -> AgentAnswer:
        t0 = time.perf_counter()
        audit_id = f"AGT-{uuid.uuid4().hex[:12]}"
        asked_at = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        plan = self.planner.plan(question)
        workflow: list[dict[str, Any]] = [
            {"step": "plan", "status": "ok", "detail": {"intent": plan.intent, "cell_id": plan.cell_id,
             "date_from": plan.date_from.isoformat() if plan.date_from else None, "date_to": plan.date_to.isoformat() if plan.date_to else None}}
        ]
        draft = self.analyst.analyze(plan)
        workflow.append({"step": "retrieve_evidence", "status": "ok" if draft.tool_calls or draft.refused else "empty",
                         "detail": {"tool_calls": [t.get("tool") for t in draft.tool_calls], "refused": draft.refused}})
        response = build_agent_response(draft, plan)
        workflow.append({"step": "compose_json", "status": "ok", "detail": {"response_status": response.status,
                         "facts": len(response.facts), "hypotheses": len(response.hypotheses), "recommendations": len(response.recommendations)}})
        verification = self.verifier.review_response(response, draft.evidence_records)
        workflow.append({"step": "verify_json", "status": "passed" if verification.passed else "failed",
                         "detail": {"issues": verification.issues, "numeric_claims_total": verification.numeric_claims_total,
                                    "numeric_claims_supported": verification.numeric_claims_supported}})
        llm_used = False
        llm_note = ""
        if not verification.passed:
            # 校验失败：安全收敛为“证据不足” JSON，不输出未经验证的结论
            response = refusal_response("Verifier 校验未通过，证据不足，无法给出有依据的结论。")
            verification = self.verifier.review_response(response, {})
            workflow.append({"step": "repair_fallback", "status": "ok", "detail": "收敛为证据不足 JSON"})

        if verification.passed and self.llm.enabled and draft.evidence_records and response.status != "insufficient_evidence":
            pack = [{"evidence_id": ev.get("evidence_id"), "evidence_type": ev.get("evidence_type"), "summary": ev.get("summary"), "details": ev.get("details", {})} for ev in draft.evidence_records.values()]
            try:
                alt = self.llm.refine(plan.question, json.dumps(response.model_dump(), ensure_ascii=False), pack, draft.policy_notes)
            except Exception:  # noqa: BLE001
                alt = None
            if alt:
                try:
                    alt_resp = AgentResponse.model_validate_json(alt)
                    alt_v = self.verifier.review_response(alt_resp, draft.evidence_records)
                    if alt_v.passed:
                        response, verification, llm_used = alt_resp, alt_v, True
                    else:
                        llm_note = "llm_output_rejected_by_verifier: " + ",".join(alt_v.issues[:3])
                except Exception as exc:  # noqa: BLE001
                    llm_note = f"llm_output_not_valid_json: {type(exc).__name__}"
            else:
                llm_note = "llm_no_output_or_disabled"

        workflow.append({"step": "finalize", "status": "ok", "detail": {"status": response.status, "llm_used": llm_used}})
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        refused = bool(draft.refused and not response.evidence_ids)
        answer_json = json.dumps(response.model_dump(), ensure_ascii=False, indent=2)
        claims = self._claims_from_response(response)
        answer = AgentAnswer(
            audit_id=audit_id, asked_at=asked_at, question=question, answer=answer_json, response=response.model_dump(),
            intent=plan.intent, plan=plan.to_dict(), workflow=workflow, claims=claims,
            cited_evidence_ids=response.evidence_ids, verification=verification.to_dict(), tool_calls=draft.tool_calls,
            diagnosis=self._diagnosis_from(response, draft), refused=refused, refusal_reason=draft.refusal_reason,
            status="refused" if refused else "ok", llm_used=llm_used, llm_note=llm_note, duration_ms=duration_ms,
        )
        if log:
            try:
                store = MetadataStore(self.settings)
                store.log_agent_interaction(
                    {
                        "audit_id": audit_id, "asked_at": asked_at, "question": question, "intent": plan.intent,
                        "plan": plan.to_dict(), "tool_calls": draft.tool_calls, "answer": answer.answer,
                        "cited_evidence_ids": answer.cited_evidence_ids, "verification": answer.verification,
                        "status": answer.status, "refused": answer.refused, "llm_used": llm_used,
                        "duration_ms": duration_ms, "workflow": workflow,
                    }
                )
            except Exception:
                pass
        return answer
