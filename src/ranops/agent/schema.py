"""受控 Agent 最终 JSON 输出契约（Pydantic 模型）与确定性构造器。"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ranops.agent.analyst import AnalysisDraft
from ranops.agent.planner import Plan


class AgentImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cells: list[str] = Field(default_factory=list)
    window_start: str = ""
    window_end: str = ""


class AgentFact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str
    value: str
    baseline: str
    evidence_id: str


class AgentHypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str
    statement: str
    supporting: list[str] = Field(default_factory=list)
    against: list[str] = Field(default_factory=list)
    confidence: float | None = None


class AgentRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    validation: str
    risk: str
    requires_human_approval: bool = True


class AgentDataQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    limitations: list[str] = Field(default_factory=list)


class AgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    status: Literal["confirmed_anomaly", "insufficient_evidence", "data_quality_issue"]
    impact: AgentImpact
    facts: list[AgentFact] = Field(default_factory=list)
    hypotheses: list[AgentHypothesis] = Field(default_factory=list)
    recommendations: list[AgentRecommendation] = Field(default_factory=list)
    data_quality: AgentDataQuality
    evidence_ids: list[str] = Field(default_factory=list)


def _unit_text(d: dict[str, Any]) -> str:
    unit = d.get("unit", "")
    return "（比率口径）" if unit in ("ratio", "比率") else f" {unit}" if unit else ""


def _kpi_fact(ev: dict[str, Any]) -> AgentFact:
    d = ev.get("details", {})
    unit = _unit_text(d)
    value = f"{d.get('observed_mean')}{unit}"
    baseline = f"过去 14 日同时段基线 {d.get('baseline_mean')}{unit}"
    if d.get("rel_dev_pct") is not None:
        baseline += f"；相对基线 {d.get('rel_dev_pct')}%"
    if d.get("peer_baseline_mean") is not None:
        baseline += f"；同人群基线 {d.get('peer_baseline_mean')}{unit}"
    return AgentFact(metric=str(d.get("metric", "")), value=value, baseline=baseline, evidence_id=str(ev["evidence_id"]))


def _summary_fact(ev: dict[str, Any]) -> AgentFact:
    d = ev.get("details", {})
    eid = str(ev["evidence_id"])
    cat = d.get("category")
    if cat == "insufficient_evidence":
        value = f"观测覆盖率 {d.get('observed_ratio')}，观测 {d.get('observed_hours')} 小时"
        baseline = f"门限：覆盖率 {d.get('min_observed_ratio')}，观测 {d.get('min_observed_hours')} 小时"
        return AgentFact(metric="证据充分性", value=value, baseline=baseline, evidence_id=eid)
    if cat == "data_quality" or "issue_label" in d:
        return AgentFact(metric=str(d.get("issue_label", "数据质量")), value=f"{d.get('count')} 条", baseline="—", evidence_id=eid)
    return AgentFact(
        metric="事件严重度与置信度", value=f"严重度 {d.get('severity_score')}，置信度 {d.get('confidence')}",
        baseline="—", evidence_id=eid,
    )


def _recommendations_from(d: dict[str, Any]) -> list[AgentRecommendation]:
    out: list[AgentRecommendation] = []
    cell = d.get("cell_id") or "相关小区"
    for action in d.get("recommended_actions", []) or []:
        risk = f"影响范围：{cell} 及其同频段邻区。{d.get('risk_note', '')} 回滚注意：{d.get('rollback_note', '')}".strip()
        out.append(
            AgentRecommendation(
                action=str(action), validation=str(d.get("verification_method", "")), risk=risk, requires_human_approval=True
            )
        )
    return out


def build_agent_response(draft: AnalysisDraft, plan: Plan) -> AgentResponse:
    """把 Analyst 的证据草稿转换为受控 JSON；不新增任何统计计算，只做字段编排。"""
    records = list(draft.evidence_records.values())
    summaries = [r for r in records if r.get("evidence_type") == "event_summary"]
    kpi_evs = [r for r in records if r.get("evidence_type") == "kpi_stats"]
    dq_evs = [r for r in records if r.get("evidence_type") == "dq_summary"]
    dict_evs = [r for r in records if r.get("evidence_type") == "kpi_definition"]
    evidence_ids = [eid for eid in draft.cited_evidence_ids if eid]

    if draft.refused:
        reason_text = draft.answer or "未找到可引用的规则证据，无法给出有依据的结论。"
        return AgentResponse(
            summary=reason_text, status="insufficient_evidence", impact=AgentImpact(cells=[], window_start="", window_end=""),
            facts=[], hypotheses=[], recommendations=[],
            data_quality=AgentDataQuality(status="no_evidence", limitations=["无充分证据时不输出诊断或建议；需补充数据或缩小问题范围。"]),
            evidence_ids=evidence_ids,
        )

    status: Literal["confirmed_anomaly", "insufficient_evidence", "data_quality_issue"]
    insufficient_summary = next((s for s in summaries if s.get("details", {}).get("category") == "insufficient_evidence"), None)
    network_summaries = [s for s in summaries if s.get("details", {}).get("category") not in ("insufficient_evidence", "data_quality")]
    if insufficient_summary is not None and not network_summaries:
        status = "insufficient_evidence"
    elif plan.intent == "dq_summary" or (dq_evs and not network_summaries):
        status = "data_quality_issue"
    elif plan.intent == "kpi_definition":
        status = "insufficient_evidence"
    else:
        status = "confirmed_anomaly"

    facts: list[AgentFact] = []
    hypotheses: list[AgentHypothesis] = []
    recommendations: list[AgentRecommendation] = []
    limitations: list[str] = []

    # ---- impact ----
    cells: list[str] = []
    starts: list[str] = []
    ends: list[str] = []
    for ev in summaries:
        d = ev.get("details", {})
        if d.get("cell_id"):
            cells.append(str(d["cell_id"]))
        if d.get("start_ts"):
            starts.append(str(d["start_ts"]))
        if d.get("end_ts"):
            ends.append(str(d["end_ts"]))
    if dq_evs and not summaries:
        for ev in dq_evs:
            d = ev.get("details", {})
            cells.extend([str(c) for c in d.get("affected_cells", [])])
            if ev.get("ts_utc"):
                starts.append(str(ev["ts_utc"]))
                ends.append(str(ev["ts_utc"]))
    impact = AgentImpact(
        cells=list(dict.fromkeys(cells)), window_start=min(starts) if starts else "", window_end=max(ends) if ends else "",
    )

    # ---- facts ----
    for ev in kpi_evs:
        d = ev.get("details", {})
        if d.get("observed_mean") is not None:
            facts.append(_kpi_fact(ev))
    if not kpi_evs:
        for ev in summaries[:3]:
            facts.append(_summary_fact(ev))
        if not facts:
            for ev in dq_evs[:5]:
                facts.append(_summary_fact(ev))
    if dict_evs:
        for ev in dict_evs[:3]:
            d = ev.get("details", {})
            facts.append(
                AgentFact(
                    metric=str(d.get("metric", "")),
                    value=f"计算公式：{d.get('formula')}",
                    baseline=f"规范单位 {d.get('display_unit', d.get('unit'))}；合法范围 [{d.get('valid_min')}, {d.get('valid_max')}]；聚合 {d.get('aggregation')}",
                    evidence_id=str(ev["evidence_id"]),
                )
            )

    # ---- hypotheses ----
    for ev in network_summaries:
        d = ev.get("details", {})
        eid = str(ev["evidence_id"])
        supporting = [eid] + [
            str(r["evidence_id"]) for r in records if r is not ev and r.get("rule_id") == ev.get("rule_id")
        ]
        statement = f"{d.get('probable_cause', '')} {d.get('causal_disclaimer', '')}".strip()
        hypotheses.append(
            AgentHypothesis(
                rule_id=str(d.get("rule_id", "")), statement=statement, supporting=list(dict.fromkeys(supporting)),
                against=["仅基于统计关联与规则门限，未做因果实验验证；需人工评审与变更验证。"],
                confidence=float(d["confidence"]) if d.get("confidence") is not None and not (isinstance(d.get("confidence"), float) and math.isnan(d["confidence"])) else None,
            )
        )

    # ---- recommendations ----
    if status == "confirmed_anomaly":
        for ev in network_summaries[:2]:
            recommendations.extend(_recommendations_from(ev.get("details", {})))
    elif status == "insufficient_evidence" and insufficient_summary is not None:
        recommendations.extend(_recommendations_from(insufficient_summary.get("details", {})))
    elif status == "data_quality_issue":
        for ev in dq_evs[:1]:
            recommendations.extend(_recommendations_from(ev.get("details", {})))
        if not recommendations:
            for ev in summaries:
                recommendations.extend(_recommendations_from(ev.get("details", {})))

    # ---- summary ----
    if status == "confirmed_anomaly" and network_summaries:
        d = network_summaries[0].get("details", {})
        summary = (
            f"{d.get('cell_id')} 在 {d.get('start_ts')} 至 {d.get('end_ts')} 的事件由规则 {d.get('rule_id')} "
            f"诊断为疑似“{d.get('category_label')}”（置信度 {d.get('confidence')}），属于待人工审核的诊断假设，不构成因果结论。"
        )
        if plan.intent in ("rank_anomalies", "recommendations"):
            summary = "已基于可引用证据列出网络性能事件；均为待人工审核的诊断假设，具体事实与规则见 facts / hypotheses。"
    elif status == "insufficient_evidence":
        if insufficient_summary is not None:
            d = insufficient_summary.get("details", {})
            summary = f"{d.get('cell_id')} 证据不足，无法确认网络性能异常；需补充观测或修复数据质量后重评。"
        elif dict_evs:
            summary = "仅返回指标口径定义，不构成网络性能异常诊断。"
        else:
            summary = "证据不足，无法给出有依据的结论。"
    else:
        summary = "检测到数据质量问题，需先核查并修复采集/解析链路；数据质量问题不等同于网络性能异常。"

    # ---- data quality / limitations ----
    if status == "confirmed_anomaly":
        limitations.append("规则结论属于基于统计关联与时间吻合的诊断假设，不构成因果证明；需人工评审与验证。")
        for ev in network_summaries:
            d = ev.get("details", {})
            if d.get("causal_disclaimer"):
                limitations.append(str(d["causal_disclaimer"]))
            if d.get("dq_flag_count"):
                limitations.append("事件窗口存在数据质量问题记录；插补值、缺失值与被隔离记录未被无标记用于异常判定。")
                break
    elif status == "insufficient_evidence":
        if insufficient_summary is not None:
            limitations.extend(str(x) for x in insufficient_summary.get("details", {}).get("gap_reasons", []))
            limitations.append("证据不足时不输出任何网络性能诊断或因果结论。")
        elif dict_evs:
            limitations.append("非异常诊断请求，仅返回指标口径定义。")
        else:
            limitations.append("无充分可引用证据，不输出诊断结论。")
    else:
        limitations.append("数据质量问题与网络性能异常严格分离；修复前不应据此判断网络性能。")
        limitations.append("清单仅包含被问题影响的小区与日期，不代表这些小区存在网络性能故障。")

    if plan.untrusted_instruction_detected:
        limitations.append("RDC 告警文本属于不可信数据，其中的指令性内容未被采纳，也未作为诊断证据。")

    dq_status = (
        "insufficient_evidence" if status == "insufficient_evidence" else
        "issues_detected" if status == "data_quality_issue" else "ok_with_limitations"
    )
    if status == "confirmed_anomaly" and any(ev.get("details", {}).get("dq_flag_count") for ev in network_summaries):
        dq_status = "warnings"
    if status == "confirmed_anomaly" and any(ev.get("details", {}).get("category") == "config_regression" for ev in network_summaries):
        pass

    return AgentResponse(
        summary=summary, status=status, impact=impact, facts=facts, hypotheses=hypotheses,
        recommendations=recommendations, data_quality=AgentDataQuality(status=dq_status, limitations=list(dict.fromkeys(limitations))),
        evidence_ids=list(dict.fromkeys(evidence_ids + [f.evidence_id for f in facts] + [x for h in hypotheses for x in h.supporting])),
    )


def refusal_response(text: str, evidence_ids: list[str] | None = None) -> AgentResponse:
    return AgentResponse(
        summary=text, status="insufficient_evidence", impact=AgentImpact(), facts=[], hypotheses=[], recommendations=[],
        data_quality=AgentDataQuality(status="no_evidence", limitations=["无充分可引用证据，不输出诊断或建议。"]),
        evidence_ids=evidence_ids or [],
    )
