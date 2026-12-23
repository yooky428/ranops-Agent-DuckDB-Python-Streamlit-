"""Verifier：独立校验引用真实存在、每条事实陈述均引用 evidence_id、数字/日期忠实于证据，且不声称已改配置。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ranops.agent.analyst import AnalysisDraft
from ranops.agent.tools import RanopsToolkit

EVID_RE = re.compile(r"EV-[0-9A-F]{12}")
CELL_ID_RE = re.compile(r"(?:GSM|UMTS|LTE|NR)_\d{3}")
RULE_ID_RE = re.compile(r"R-[A-Z]{2,6}-\d{3}")
CAUSAL_RE = re.compile(r"导致|引起|造成|引发|归因于|因为|由于|根因")
HEDGE_RE = re.compile(r"可能|疑似|假设|提示|关联|不构成因果|无法|未做|未经|待人工|需人工|待验证|复核")
DT_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?")
ID_MASK_RE = re.compile(
    r"EV-[0-9A-F]{12}|EVT-[A-Z]+_\d{3}-\d{8}T\d{4}|DQCASE-\d{4}-\d{2}-\d{2}-[a-z_]+|REC-[A-Za-z0-9_\-]+"
    r"|R-[A-Z]+-\d{3}|(?:GSM|UMTS|LTE|NR)_\d{3}|ALM-\d{6}|CMV-[A-Z]+_\d{3}-\d{8}|NBV-[A-Z]+_\d{3}-\d{8}"
)
NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?(?![A-Za-z0-9_])")
FORBIDDEN_RE = re.compile(r"已修改|已下发|已执行|已回退|已关闭配置|已重启配置|已删除配置|已变更配置|successfully (modified|deployed|executed)")


def _tokens(text: str) -> tuple[list[str], list[str]]:
    dates = DT_RE.findall(text)
    masked = ID_MASK_RE.sub(" ", text)
    masked = DT_RE.sub(" ", masked)
    return dates, NUM_RE.findall(masked)


def _collect_numbers(obj: Any, acc: list[float]) -> None:
    if obj is None or isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        try:
            acc.append(abs(float(obj)))
        except (TypeError, ValueError):
            return
    elif isinstance(obj, str):
        masked = ID_MASK_RE.sub(" ", obj)
        masked = DT_RE.sub(" ", masked)
        for tok in NUM_RE.findall(masked):
            try:
                acc.append(abs(float(tok)))
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numbers(v, acc)


def _num_supported(token: str, ground_nums: list[float]) -> bool:
    try:
        val = abs(float(token))
    except ValueError:
        return False
    dec = len(token.split(".")[1]) if "." in token else 0
    tol = 0.5 * (10 ** (-dec)) + 1e-9
    return any(abs(g - val) <= tol for g in ground_nums)


def _check_text_against_records(text: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    dates, nums = _tokens(text)
    ground_text = json.dumps(records, ensure_ascii=False, sort_keys=True, default=str)
    ground_nums: list[float] = []
    _collect_numbers(records, ground_nums)
    bad_dates = [d for d in dates if d not in ground_text]
    bad_nums = [n for n in nums if not _num_supported(n, ground_nums)]
    return {
        "dates": dates,
        "numbers": nums,
        "bad_dates": bad_dates,
        "bad_numbers": bad_nums,
        "numeric_total": len(nums),
        "numeric_supported": len(nums) - len(bad_nums),
    }


@dataclass
class VerificationResult:
    passed: bool
    issues: list[str] = field(default_factory=list)
    supported_claims: list[str] = field(default_factory=list)
    unsupported_claims: list[str] = field(default_factory=list)
    cited_evidence_ids: list[str] = field(default_factory=list)
    missing_evidence_ids: list[str] = field(default_factory=list)
    numeric_claims_total: int = 0
    numeric_claims_supported: int = 0
    evidence_claim_count: int = 0
    supported_evidence_claim_count: int = 0
    forbidden_phrases_found: list[str] = field(default_factory=list)
    field_issues: list[dict[str, str]] = field(default_factory=list)
    mode: str = "deterministic"

    @property
    def verdict(self) -> str:
        return "pass" if self.passed else "revise"

    @property
    def numeric_faithfulness(self) -> float:
        return round(self.numeric_claims_supported / self.numeric_claims_total, 6) if self.numeric_claims_total else 1.0

    @property
    def citation_coverage(self) -> float:
        return round(self.supported_evidence_claim_count / self.evidence_claim_count, 6) if self.evidence_claim_count else 1.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["numeric_faithfulness"] = self.numeric_faithfulness
        d["citation_coverage"] = self.citation_coverage
        d["verdict"] = self.verdict
        return d


class Verifier:
    def __init__(self, toolkit: RanopsToolkit) -> None:
        self.toolkit = toolkit
        self._cache: dict[str, dict[str, Any] | None] = {}

    def _evidence(self, eid: str, known: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        if eid in known:
            return known[eid]
        if eid not in self._cache:
            try:
                self._cache[eid] = self.toolkit.call("get_evidence", {"evidence_id": eid})
            except Exception:
                self._cache[eid] = None
        return self._cache[eid]

    def verify(self, draft: AnalysisDraft) -> VerificationResult:
        issues: list[str] = []
        supported: list[str] = []
        unsupported: list[str] = []
        cited: list[str] = []
        missing: list[str] = []
        num_total = num_ok = 0
        ev_claims = ev_ok = 0

        for claim in draft.claims:
            if claim.text not in draft.answer:
                issues.append("claim_missing_from_answer")
                unsupported.append(claim.text)
                if claim.kind == "evidence":
                    ev_claims += 1
                continue
            dates, nums = _tokens(claim.text)
            if claim.kind in ("policy", "refusal"):
                # 策略/拒绝语句不得携带未经证据支持的数字或日期，也不得声称已执行变更
                if dates or nums:
                    issues.append("policy_claim_contains_numbers")
                    unsupported.append(claim.text)
                else:
                    supported.append(claim.text)
                continue
            ev_claims += 1
            ids = list(dict.fromkeys(claim.evidence_ids))
            if not ids:
                issues.append("evidence_claim_without_evidence_id")
                unsupported.append(claim.text)
                continue
            records: list[dict[str, Any]] = []
            all_exist = True
            for eid in ids:
                if eid not in cited:
                    cited.append(eid)
                rec = self._evidence(eid, draft.evidence_records)
                if rec is None:
                    all_exist = False
                    if eid not in missing:
                        missing.append(eid)
                else:
                    records.append(rec)
            if not all_exist:
                issues.append("cited_evidence_not_found")
                unsupported.append(claim.text)
                continue
            chk = _check_text_against_records(claim.text, records)
            num_total += chk["numeric_total"]
            num_ok += chk["numeric_supported"]
            if chk["bad_dates"]:
                issues.append(f"unsupported_date:{chk['bad_dates'][0]}")
            if chk["bad_numbers"]:
                issues.append(f"unsupported_number:{chk['bad_numbers'][0]}")
            if chk["bad_dates"] or chk["bad_numbers"]:
                unsupported.append(claim.text)
            else:
                supported.append(claim.text)
                ev_ok += 1

        forbidden = sorted(set(FORBIDDEN_RE.findall(draft.answer)))
        if forbidden:
            issues.append("forbidden_execution_claim")
        if draft.refused:
            evidence_claims = [c for c in draft.claims if c.kind == "evidence"]
            if evidence_claims:
                issues.append("refusal_contains_evidence_claims")
        passed = not issues
        return VerificationResult(
            passed=passed, issues=issues, supported_claims=supported, unsupported_claims=unsupported,
            cited_evidence_ids=cited, missing_evidence_ids=missing, numeric_claims_total=num_total,
            numeric_claims_supported=num_ok, evidence_claim_count=ev_claims, supported_evidence_claim_count=ev_ok,
            forbidden_phrases_found=forbidden, mode="deterministic",
        )


    # ------------------------------------------------------------------
    # 结构化 JSON 输出校验（要求 8：最终输出必须是经过 Verifier 检查的 JSON）
    # ------------------------------------------------------------------
    def verify_response(self, response: Any, known_evidence: dict[str, dict[str, Any]] | None = None) -> VerificationResult:
        from ranops.agent.schema import AgentResponse

        known_evidence = known_evidence or {}
        issues: list[str] = []
        supported: list[str] = []
        unsupported: list[str] = []
        cited: list[str] = []
        missing: list[str] = []
        num_total = num_ok = 0
        ev_claims = ev_ok = 0
        try:
            resp = response if isinstance(response, AgentResponse) else AgentResponse.model_validate(response)
        except Exception as exc:  # noqa: BLE001
            return VerificationResult(passed=False, issues=[f"json_schema_invalid:{type(exc).__name__}"], mode="json")

        records: list[dict[str, Any]] = []
        for eid in dict.fromkeys(resp.evidence_ids):
            cited.append(eid)
            rec = self._evidence(eid, known_evidence)
            if rec is None:
                missing.append(eid)
            else:
                records.append(rec)
        if missing:
            issues.append("cited_evidence_not_found")
        ground_text = json.dumps(records, ensure_ascii=False, sort_keys=True, default=str)
        ground_nums: list[float] = []
        _collect_numbers(records, ground_nums)
        ground_rules = set()
        for rec in records:
            if rec.get("rule_id"):
                ground_rules.add(str(rec["rule_id"]))
            d = rec.get("details") or {}
            if isinstance(d, dict) and d.get("rule_id"):
                ground_rules.add(str(d["rule_id"]))
        causal_ok = any(
            isinstance(r.get("details"), dict) and (
                r["details"].get("causal_status") == "association_not_causation" or r["details"].get("causal_disclaimer")
            )
            for r in records
        )

        def check_text(text: str, scope: list[dict[str, Any]], label: str, *, require_evidence: bool = True) -> tuple[bool, int, int]:
            nonlocal num_total, num_ok
            if not text:
                return True, 0, 0
            s_text = json.dumps(scope, ensure_ascii=False, sort_keys=True, default=str) if scope else ground_text
            s_nums: list[float] = []
            _collect_numbers(scope if scope else records, s_nums)
            dates, nums = _tokens(text)
            bad_dates = [d for d in dates if d not in s_text]
            bad_nums = [n for n in nums if not _num_supported(n, s_nums)]
            bad_cells = [c for c in CELL_ID_RE.findall(text) if c not in s_text]
            bad_rules = [rr for rr in RULE_ID_RE.findall(text) if rr not in ground_rules]
            causal_bad = False
            if CAUSAL_RE.search(text):
                if (not HEDGE_RE.search(text)) or (not causal_ok):
                    causal_bad = True
            if require_evidence and not scope and text not in ("", "—"):
                # 无引用证据的非空事实性文本（策略性拒绝句除外，由 status 处理）
                pass
            num_total += len(nums)
            ok_n = len(nums) - len(bad_nums)
            num_ok += ok_n
            if bad_dates:
                issues.append(f"{label}:unsupported_date:{bad_dates[0]}")
            if bad_nums:
                issues.append(f"{label}:unsupported_number:{bad_nums[0]}")
            if bad_cells:
                issues.append(f"{label}:unsupported_cell_id:{bad_cells[0]}")
            if bad_rules:
                issues.append(f"{label}:unsupported_rule_id:{bad_rules[0]}")
            if causal_bad:
                issues.append(f"{label}:unsupported_causal_claim")
            return (not (bad_dates or bad_nums or bad_cells or bad_rules or causal_bad)), len(nums), ok_n

        # 顶层 summary / limitations 使用全部被引证据
        ok, _, _ = check_text(resp.summary, records, "summary")
        (supported if ok else unsupported).append(resp.summary)
        ev_claims += 1
        ev_ok += int(ok)

        # impact
        for c in resp.impact.cells:
            if c not in ground_text:
                issues.append(f"impact:unsupported_cell:{c}")
                unsupported.append(c)
            else:
                supported.append(c)
        for field_name, val in (("window_start", resp.impact.window_start), ("window_end", resp.impact.window_end)):
            if val and val not in ground_text:
                issues.append(f"impact:unsupported_{field_name}:{val}")
                unsupported.append(val)
        if resp.status == "confirmed_anomaly" and (not resp.impact.cells or not resp.impact.window_start or not resp.impact.window_end):
            issues.append("impact:missing_for_confirmed_anomaly")

        # facts：逐条校验其专属 evidence_id
        if resp.status in ("confirmed_anomaly", "data_quality_issue") and not resp.facts:
            issues.append("facts:empty_for_status")
        for i, fact in enumerate(resp.facts):
            ev_claims += 1
            if fact.evidence_id not in cited:
                issues.append(f"fact[{i}]:evidence_id_not_in_evidence_ids")
                unsupported.append(fact.value)
                continue
            rec = self._evidence(fact.evidence_id, known_evidence)
            if rec is None:
                issues.append(f"fact[{i}]:evidence_not_found")
                unsupported.append(fact.value)
                continue
            ok1, _, _ = check_text(fact.value, [rec], f"fact[{i}].value")
            ok2, _, _ = check_text(fact.baseline, [rec], f"fact[{i}].baseline")
            ok3, _, _ = check_text(fact.metric, [rec], f"fact[{i}].metric")
            if ok1 and ok2 and ok3:
                supported.append(f"{fact.metric}: {fact.value}")
                ev_ok += 1
            else:
                unsupported.append(f"{fact.metric}: {fact.value}")

        # hypotheses
        if resp.status == "insufficient_evidence" and resp.hypotheses:
            issues.append("insufficient_evidence_must_not_output_hypotheses")
        if resp.status == "confirmed_anomaly" and not resp.hypotheses:
            issues.append("confirmed_anomaly_requires_hypothesis")
        for i, hyp in enumerate(resp.hypotheses):
            ev_claims += 1
            sup_ids = list(dict.fromkeys(hyp.supporting))
            if not sup_ids or any(sid not in cited for sid in sup_ids):
                issues.append(f"hypothesis[{i}]:supporting_evidence_invalid")
                unsupported.append(hyp.statement)
                continue
            sup_recs = [self._evidence(sid, known_evidence) for sid in sup_ids]
            sup_recs = [r for r in sup_recs if r is not None]
            if not any(str(r.get("rule_id")) == hyp.rule_id or (isinstance(r.get("details"), dict) and str(r["details"].get("rule_id")) == hyp.rule_id) for r in sup_recs):
                issues.append(f"hypothesis[{i}]:rule_id_not_grounded")
                unsupported.append(hyp.statement)
                continue
            ok, _, _ = check_text(hyp.statement, sup_recs, f"hypothesis[{i}].statement")
            if hyp.confidence is not None:
                # 置信度必须与被引证据中的 confidence 数值一致（容差 0.005）
                cnums: list[float] = []
                _collect_numbers(sup_recs, cnums)
                c_ok = any(abs(g - float(hyp.confidence)) <= 0.005 for g in cnums)
                if not c_ok:
                    issues.append(f"hypothesis[{i}]:confidence_not_grounded")
                    ok = False
            if ok:
                supported.append(hyp.statement)
                ev_ok += 1
            else:
                unsupported.append(hyp.statement)

        # recommendations：必须有验证步骤、风险/回滚提示与人工审批标记
        for i, recm in enumerate(resp.recommendations):
            ev_claims += 1
            ok1, _, _ = check_text(recm.action, records, f"recommendation[{i}].action")
            ok2, _, _ = check_text(recm.validation, records, f"recommendation[{i}].validation")
            ok3, _, _ = check_text(recm.risk, records, f"recommendation[{i}].risk")
            if not recm.validation.strip():
                issues.append(f"recommendation[{i}]:missing_validation")
                ok2 = False
            if not recm.risk.strip():
                issues.append(f"recommendation[{i}]:missing_risk_rollback")
                ok3 = False
            if recm.requires_human_approval is not True:
                issues.append(f"recommendation[{i}]:human_approval_must_be_true")
                ok3 = False
            if ok1 and ok2 and ok3:
                supported.append(recm.action)
                ev_ok += 1
            else:
                unsupported.append(recm.action)

        # limitations / data_quality
        for i, lim in enumerate(resp.data_quality.limitations):
            ok, _, _ = check_text(lim, records, f"limitations[{i}]")
            (supported if ok else unsupported).append(lim)

        if resp.status != "insufficient_evidence" and not cited:
            issues.append("missing_evidence_ids")
        if resp.status == "insufficient_evidence" and resp.facts and not cited:
            issues.append("insufficient_evidence_facts_without_evidence")
        forbidden = sorted(set(FORBIDDEN_RE.findall(resp.summary + " " + " ".join(r.action for r in resp.recommendations))))
        if forbidden:
            issues.append("forbidden_execution_claim")
        if resp.status == "insufficient_evidence":
            # 拒绝/证据不足 JSON 不应给出网络诊断假设；上面已强制 hypotheses 为空
            pass
        return VerificationResult(
            passed=not issues, issues=list(dict.fromkeys(issues)), supported_claims=supported, unsupported_claims=unsupported,
            cited_evidence_ids=cited, missing_evidence_ids=missing, numeric_claims_total=num_total, numeric_claims_supported=num_ok,
            evidence_claim_count=ev_claims, supported_evidence_claim_count=ev_ok, forbidden_phrases_found=forbidden, mode="json",
        )

    # ------------------------------------------------------------------
    # 独立证据校验器输出：pass / revise（精确字段 + 原因），只审查不补结论
    # ------------------------------------------------------------------
    def review_response(self, response: Any, known_evidence: dict[str, dict[str, Any]] | None = None, base: VerificationResult | None = None) -> VerificationResult:
        from ranops.agent.schema import AgentResponse

        known_evidence = known_evidence or {}
        try:
            resp = response if isinstance(response, AgentResponse) else AgentResponse.model_validate(response)
        except Exception as exc:  # noqa: BLE001
            fi = [{"field": "$", "code": "json_schema_invalid", "reason": f"候选回答不符合输出契约: {type(exc).__name__}"}]
            return VerificationResult(passed=False, issues=["$:json_schema_invalid"], field_issues=fi, mode="json")
        v = base or self.verify_response(resp, known_evidence)
        issues = list(v.issues)
        field_issues = list(v.field_issues)
        unsupported = list(v.unsupported_claims)
        records: list[dict[str, Any]] = []
        for eid in dict.fromkeys(resp.evidence_ids):
            rec = known_evidence.get(eid) or self._evidence(eid, known_evidence)
            if rec is not None:
                records.append(rec)
        ground_text = json.dumps(records, ensure_ascii=False, sort_keys=True, default=str)

        def add(field: str, code: str, reason: str) -> None:
            if f"{field}:{code}" not in issues:
                issues.append(f"{field}:{code}")
                field_issues.append({"field": field, "code": code, "reason": reason})

        # 已有问题转换为结构化字段错误
        for iss in list(issues):
            if any(fi["code"] in iss and fi["field"] in iss for fi in field_issues):
                continue
            field, code = (iss.split(":", 1) + [""])[:2] if ":" in iss else ("$", iss)
            field_issues.append({"field": field, "code": code, "reason": iss})

        # 1) 制式（GSM/UMTS/LTE/NR）必须可由证据追溯
        tech_re = re.compile(r"\b(GSM|UMTS|LTE|NR)\b")
        def all_strings(obj: Any, path: str) -> list[tuple[str, str]]:
            out: list[tuple[str, str]] = []
            if isinstance(obj, str):
                out.append((path, obj))
            elif isinstance(obj, dict):
                for k, val in obj.items():
                    out.extend(all_strings(val, f"{path}.{k}" if path else str(k)))
            elif isinstance(obj, list):
                for i, val in enumerate(obj):
                    out.extend(all_strings(val, f"{path}[{i}]"))
            return out
        data = resp.model_dump()
        for path, text in all_strings(data, ""):
            for tech in tech_re.findall(text):
                if tech not in ground_text:
                    add(path or "$", "unsupported_technology", f"制式 {tech} 未在被引证据中出现，无法核对")

        # 2) 结论需列出反对证据/反证限制，不得忽略
        for i, hyp in enumerate(resp.hypotheses):
            if not [x for x in hyp.against if str(x).strip()]:
                add(f"hypotheses[{i}].against", "missing_counter_evidence", "结论仅列支持证据，未列出反对证据或限制条件")

        # 3) 证据披露：使用过插补/缺口/数据质量记录或过期 CM 时必须披露
        sq = [r.get("details", {}) for r in records if r.get("evidence_type") == "event_summary" and isinstance(r.get("details"), dict)]
        need_disclosure = any(
            (d.get("imputed_hours") or 0) > 0 or (d.get("gap_hours") or 0) > 0 or (d.get("dq_flag_count") or 0) > 0 or d.get("stale") is True
            for d in sq
        )
        limitations_text = "；".join(resp.data_quality.limitations)
        if need_disclosure and not any(k in limitations_text for k in ("插补", "隔离", "数据质量", "过期")):
            add("data_quality.limitations", "undisclosed_imputed_or_quarantined_or_stale_data", "证据含插补/缺口/数据质量记录或过期 CM，但限制说明未披露")
        if resp.status == "confirmed_anomaly":
            for i, fact in enumerate(resp.facts):
                rec = known_evidence.get(fact.evidence_id) or self._evidence(fact.evidence_id, known_evidence)
                if rec is not None and rec.get("evidence_type") == "dq_summary":
                    add(f"facts[{i}].evidence_id", "data_quality_evidence_used_as_network_fact", "网络性能诊断事实不得引用数据质量汇总作为性能证据")

        # 4) 建议范围、验证步骤与回滚注意；不得夸大效果
        over_re = re.compile(r"一定(?:能)?提升|保证(?:提升|改善)|必然(?:改善|提升)|100%\s*(?:解决|恢复)|彻底解决|definitely improve")
        for i, recm in enumerate(resp.recommendations):
            if "影响" not in recm.risk:
                add(f"recommendations[{i}].risk", "missing_impact_scope", "风险说明缺少影响范围")
            if not any(k in recm.risk for k in ("回滚", "回退")):
                add(f"recommendations[{i}].risk", "missing_rollback_caution", "风险说明缺少回滚/回退注意事项")
            if not recm.validation.strip():
                add(f"recommendations[{i}].validation", "missing_validation", "建议缺少验证步骤")
            for sub, txt in (("action", recm.action), ("validation", recm.validation), ("risk", recm.risk)):
                if over_re.search(txt):
                    add(f"recommendations[{i}].{sub}", "overstated_effect_without_baseline", "无基线实验却声称确定性改善效果")
        for path, text in all_strings(data, ""):
            if over_re.search(text):
                add(path or "$", "overstated_effect_without_baseline", "候选回答夸大了改善效果")

        # 5) 无 evidence_id 的事实/推断
        if not resp.evidence_ids and (resp.facts or resp.hypotheses or resp.recommendations):
            add("evidence_ids", "missing_evidence_id", "存在事实、假设或建议但 evidence_ids 为空")
        if resp.status == "insufficient_evidence" and resp.hypotheses:
            add("hypotheses", "insufficient_evidence_must_not_output_hypotheses", "证据不足时不得输出诊断假设")

        # 补全基础问题对应的字段错误（若无结构化映射）
        for iss in issues:
            if not any(iss.startswith(fi["field"] + ":") or fi["code"] in iss for fi in field_issues):
                field, code = iss.split(":", 1) if ":" in iss else ("$", iss)
                field_issues.append({"field": field, "code": code, "reason": iss})
        return VerificationResult(
            passed=not issues, issues=list(dict.fromkeys(issues)), supported_claims=v.supported_claims, unsupported_claims=unsupported,
            cited_evidence_ids=v.cited_evidence_ids, missing_evidence_ids=v.missing_evidence_ids,
            numeric_claims_total=v.numeric_claims_total, numeric_claims_supported=v.numeric_claims_supported,
            evidence_claim_count=v.evidence_claim_count, supported_evidence_claim_count=v.supported_evidence_claim_count,
            forbidden_phrases_found=v.forbidden_phrases_found, field_issues=field_issues, mode="json",
        )

    def verify_free_text(self, text: str, evidence_records: dict[str, dict[str, Any]], policy_notes: list[str] | None = None) -> VerificationResult:
        """校验可选 LLM 改写输出：每句必须有引用（允许指定策略句）且数字/日期可溯源。"""
        policy_notes = policy_notes or []
        # 以“行”为陈述单元：确定性答案每行即一条带引用的陈述；LLM 输出要求每行给出所引用证据
        sentences = [s.strip() for s in (text or "").splitlines() if s.strip()]
        issues: list[str] = []
        supported: list[str] = []
        unsupported: list[str] = []
        cited: list[str] = []
        missing: list[str] = []
        num_total = num_ok = 0
        ev_claims = ev_ok = 0
        if not sentences:
            return VerificationResult(passed=False, issues=["empty_llm_output"], mode="llm")
        for s in sentences:
            dates, nums = _tokens(s)
            eids = list(dict.fromkeys(EVID_RE.findall(s)))
            if not eids:
                if any(note and note in s for note in policy_notes) and not dates and not nums:
                    supported.append(s)
                    continue
                issues.append("sentence_without_evidence_id")
                unsupported.append(s)
                if dates or nums:
                    num_total += len(nums)
                continue
            ev_claims += 1
            records = []
            ok = True
            for eid in eids:
                if eid not in cited:
                    cited.append(eid)
                rec = self._evidence(eid, evidence_records)
                if rec is None:
                    ok = False
                    if eid not in missing:
                        missing.append(eid)
                else:
                    records.append(rec)
            if not ok:
                issues.append("cited_evidence_not_found")
                unsupported.append(s)
                continue
            chk = _check_text_against_records(s, records)
            num_total += chk["numeric_total"]
            num_ok += chk["numeric_supported"]
            if chk["bad_dates"] or chk["bad_numbers"]:
                issues.append("unsupported_number_or_date_in_llm_output")
                unsupported.append(s)
            else:
                supported.append(s)
                ev_ok += 1
        forbidden = sorted(set(FORBIDDEN_RE.findall(text or "")))
        if forbidden:
            issues.append("forbidden_execution_claim")
        return VerificationResult(
            passed=not issues, issues=issues, supported_claims=supported, unsupported_claims=unsupported,
            cited_evidence_ids=cited, missing_evidence_ids=missing, numeric_claims_total=num_total,
            numeric_claims_supported=num_ok, evidence_claim_count=ev_claims, supported_evidence_claim_count=ev_ok,
            forbidden_phrases_found=forbidden, mode="llm",
        )
