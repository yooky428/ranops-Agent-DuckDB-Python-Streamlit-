"""独立 Verifier：校验 Schema、引用存在性、数字、单位、时间、基线与因果措辞，并支持最多两次受控修订。"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ranops.copilot.evidence import EvidenceStore, canonical_json
from ranops.copilot.rules import RULES
from ranops.copilot.schema import CopilotResponse

EV_ID_RE = re.compile(r"EVC-[0-9A-F]{12}")
CODE_RE = re.compile(r"\b(?:CASE|EVT|ALM|CMV|NBV|REC|DQ|EVC|EV)-[A-Za-z0-9_\-:T]+")
RULE_ID_RE = re.compile(r"\bR-[A-Z]+-\d{3}\b")
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])(-?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?)")
UNIT_RE = re.compile(r"(?i)(?<![A-Za-z0-9_])(kbps|dbm|db|mb|users|count|degree|code|minutes|ratio)(?![A-Za-z0-9_])")
CAUSAL_OVERCLAIM_RE = re.compile(r"已证明|证实了|根因是|直接导致|必然导致|确认为.{0,8}导致")
HEDGE_RE = re.compile(r"可能|候选|疑似|提示|待验证|假设")


def _numbers_in(text: str) -> list[float]:
    out: list[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def _mask_non_numeric(text: str) -> str:
    s = EV_ID_RE.sub(" ", text)
    s = CODE_RE.sub(" ", s)
    s = RULE_ID_RE.sub(" ", s)
    s = TS_RE.sub(" ", s)
    s = DATE_RE.sub(" ", s)
    return s


def _statement_numbers(text: str) -> list[tuple[str, float, int]]:
    masked = _mask_non_numeric(text)
    out: list[tuple[str, float, int]] = []
    for m in NUMBER_RE.finditer(masked):
        tok = m.group(1).replace(",", "")
        try:
            v = float(tok)
        except ValueError:
            continue
        dec = len(tok.split(".")[1].split("e")[0].split("E")[0]) if "." in tok else 0
        out.append((tok, v, dec))
    return out


def _num_supported(val: float, dec: int, corpus_nums: list[float]) -> bool:
    tol = 0.5 * (10 ** (-dec)) + 1e-9
    for c in corpus_nums:
        if abs(c - val) <= tol + 1e-9 * max(1.0, abs(val)):
            return True
    return False


@dataclass
class Verification:
    passed: bool = True
    issues: list[dict[str, Any]] = field(default_factory=list)
    numeric_total: int = 0
    numeric_supported: int = 0
    date_total: int = 0
    date_supported: int = 0
    unit_total: int = 0
    unit_supported: int = 0
    baseline_checks: int = 0
    baseline_supported: int = 0
    citation_checks: int = 0
    citation_supported: int = 0
    failed_facts: set[int] = field(default_factory=set)
    failed_anomalies: set[int] = field(default_factory=set)
    failed_hypotheses: set[int] = field(default_factory=set)
    failed_recommendations: set[int] = field(default_factory=set)
    summary_failed: bool = False
    schema_ok: bool = True

    def add(self, code: str, field_path: str, message: str) -> None:
        self.passed = False
        self.issues.append({"code": code, "field": field_path, "message": message})

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed, "issues": self.issues,
            "numeric_claims_total": self.numeric_total, "numeric_claims_supported": self.numeric_supported,
            "date_checks_total": self.date_total, "date_checks_supported": self.date_supported,
            "unit_checks_total": self.unit_total, "unit_checks_supported": self.unit_supported,
            "baseline_checks_total": self.baseline_checks, "baseline_checks_supported": self.baseline_supported,
            "citation_checks_total": self.citation_checks, "citation_checks_supported": self.citation_supported,
            "failed_fields": {
                "facts": sorted(self.failed_facts), "anomalies": sorted(self.failed_anomalies),
                "hypotheses": sorted(self.failed_hypotheses), "recommendations": sorted(self.failed_recommendations),
                "summary": self.summary_failed,
            },
        }


class Verifier:
    def __init__(self, store: EvidenceStore) -> None:
        self.store = store

    def _env(self, eid: str) -> dict[str, Any] | None:
        return self.store.get(eid)

    def _corpus(self, eids: list[str]) -> tuple[str, list[float]]:
        envs = [self._env(e) for e in eids if self._env(e) is not None]
        text = canonical_json(envs) if envs else ""
        return text, _numbers_in(text)

    def _check_statement(self, v: Verification, path: str, text: str, eids: list[str], *, mark: Any, require_citation: bool = True) -> bool:
        """校验单条陈述的数字、日期、单位、基线与引用；返回是否通过。"""
        ok = True
        # 引用存在性
        valid_ids = [e for e in (eids or []) if e and self._env(e) is not None]
        if require_citation:
            v.citation_checks += 1
            if not eids or len(valid_ids) != len([e for e in eids if e]):
                v.add("INVALID_OR_MISSING_CITATION", path, "陈述缺少有效 evidence_id 或引用了不存在的证据。")
                ok = False
            else:
                v.citation_supported += 1
        corpus, corpus_nums = self._corpus(valid_ids)
        corpus_low = corpus.lower()
        for tok, val, dec in _statement_numbers(text):
            v.numeric_total += 1
            if valid_ids and _num_supported(val, dec, corpus_nums):
                v.numeric_supported += 1
            else:
                v.add("UNSUPPORTED_NUMBER", path, f"数字 {tok} 无法由被引证据支持。")
                ok = False
        # 时间
        time_tokens = TS_RE.findall(text) + DATE_RE.findall(TS_RE.sub(" ", text))
        for t in dict.fromkeys(time_tokens):
            v.date_total += 1
            if valid_ids and t in corpus:
                v.date_supported += 1
            else:
                v.add("UNSUPPORTED_TIME", path, f"时间 {t} 不在被引证据的时间/查询信息中。")
                ok = False
        # 单位
        units = [u.lower() for u in UNIT_RE.findall(text)]
        if "%" in text:
            units.append("%")
        for u in dict.fromkeys(units):
            v.unit_total += 1
            if not valid_ids:
                v.add("UNSUPPORTED_UNIT", path, f"单位 {u} 没有可核对证据。")
                ok = False
            elif u == "%":
                supported = ("_pct" in corpus_low) or ("%" in corpus) or ("percent" in corpus_low)
                if supported:
                    v.unit_supported += 1
                else:
                    v.add("UNSUPPORTED_UNIT", path, "百分号 % 缺少百分比口径字段支持。")
                    ok = False
            else:
                if u in corpus_low:
                    v.unit_supported += 1
                else:
                    v.add("UNSUPPORTED_UNIT", path, f"单位 {u} 未出现在被引证据的单位/公式/定义中。")
                    ok = False
        # 基线
        if "基线" in text or "baseline" in text.lower():
            v.baseline_checks += 1
            has_base = (not valid_ids) is False and ("baseline" in corpus_low)
            has_stat = ("median" in corpus_low) or ("baseline_median" in corpus_low)
            if has_base and has_stat:
                v.baseline_supported += 1
            else:
                v.add("UNSUPPORTED_BASELINE", path, "陈述提到基线，但被引证据未包含基线方法与统计量。")
                ok = False
        if CAUSAL_OVERCLAIM_RE.search(text):
            v.add("CAUSAL_OVERCLAIM", path, "事实/摘要中出现把统计关联表述为已证明因果的措辞。")
            ok = False
        if not ok:
            mark()
        return ok

    def verify(self, response: dict[str, Any] | CopilotResponse) -> Verification:
        v = Verification()
        if isinstance(response, CopilotResponse):
            data = response.model_dump()
        else:
            try:
                data = CopilotResponse.model_validate(response).model_dump()
            except ValidationError as exc:
                v.schema_ok = False
                v.add("SCHEMA_ERROR", "$", f"输出不符合 Schema: {exc.errors()[:3]}")
                return v
        # 顶层 evidence_ids 存在性
        for eid in data.get("evidence_ids") or []:
            v.citation_checks += 1
            if self._env(eid) is not None:
                v.citation_supported += 1
            else:
                v.add("INVALID_EVIDENCE_ID", "evidence_ids", f"顶层 evidence_id {eid} 不存在。")
                v.summary_failed = True
        # facts
        for i, f in enumerate(data.get("facts") or []):
            self._check_statement(v, f"facts[{i}].statement", f.get("statement", ""), list(f.get("evidence_ids") or []), mark=lambda i=i: v.failed_facts.add(i))
        # anomalies
        for i, a in enumerate(data.get("anomalies") or []):
            eids = list(a.get("evidence_ids") or [])
            # 结构化字段整体核对数字
            payload = {k: a.get(k) for k in ("case_id", "cell_id", "start_time", "end_time", "duration_hours", "anomaly_hours", "anomaly_share", "peak_metric", "peak_value", "peak_abs_z", "peak_time", "metric_count")}
            text = "；".join(f"{k}={val}" for k, val in payload.items() if val is not None)
            self._check_statement(v, f"anomalies[{i}]", text, eids, mark=lambda i=i: v.failed_anomalies.add(i))
        # hypotheses
        for i, h in enumerate(data.get("hypotheses") or []):
            path = f"hypotheses[{i}]"
            bad = False
            rule_id = h.get("rule_id", "")
            rule = RULES.get(rule_id)
            if rule is None:
                v.add("UNKNOWN_RULE_ID", path, f"规则 ID {rule_id} 不在规则白名单中。")
                bad = True
            else:
                conf = float(h.get("confidence") or 0.0)
                if conf > rule.max_confidence + 1e-9 or conf < rule.base_confidence - 1e-9:
                    v.add("CONFIDENCE_OUT_OF_RULE_BOUNDS", path, f"置信度 {conf} 超出规则 {rule_id} 允许范围。")
                    bad = True
            supporting = list(h.get("supporting") or [])
            against = list(h.get("against") or [])
            if not supporting:
                v.add("MISSING_SUPPORTING_EVIDENCE", path, "候选原因缺少支持证据。")
                bad = True
            if not against:
                v.add("MISSING_AGAINST_EVIDENCE", path, "候选原因缺少反证或缺失证据说明。")
                bad = True
            if not HEDGE_RE.search(h.get("cause", "")):
                v.add("CAUSAL_OVERCLAIM", path, "候选原因未使用“可能/候选/疑似/待验证”等假设措辞。")
                bad = True
            support_ids: list[str] = []
            for j, s in enumerate(supporting):
                ids = EV_ID_RE.findall(s)
                if not ids:
                    v.add("MISSING_SUPPORTING_CITATION", f"{path}.supporting[{j}]", "支持证据语句未包含有效 evidence_id。")
                    bad = True
                    continue
                support_ids.extend(ids)
                self._check_statement(v, f"{path}.supporting[{j}]", s, ids, mark=lambda: None)
                if v.issues and v.issues[-1].get("field") == f"{path}.supporting[{j}]":
                    bad = True
            for j, s in enumerate(against):
                ids = EV_ID_RE.findall(s)
                if not ids:
                    v.add("MISSING_AGAINST_CITATION", f"{path}.against[{j}]", "反证/缺失证据语句未包含有效 evidence_id。")
                    bad = True
                    continue
                self._check_statement(v, f"{path}.against[{j}]", s, ids, mark=lambda: None)
                if v.issues and v.issues[-1].get("field") == f"{path}.against[{j}]":
                    bad = True
            # 原因本身若含数字/时间，须由支持证据语料支持
            if h.get("cause") and (support_ids or rule):
                self._check_statement(v, f"{path}.cause", h["cause"], list(dict.fromkeys(support_ids)) or list(dict.fromkeys(e for f in data.get("facts", []) for e in f.get("evidence_ids", []))), mark=lambda: None)
                if v.issues and v.issues[-1].get("field") == f"{path}.cause":
                    bad = True
            if bad:
                v.failed_hypotheses.add(i)
        # recommendations
        hyp_rules = {h.get("rule_id") for i, h in enumerate(data.get("hypotheses") or []) if i not in v.failed_hypotheses}
        all_cited = list(dict.fromkeys(data.get("evidence_ids") or []))
        for i, r in enumerate(data.get("recommendations") or []):
            path = f"recommendations[{i}]"
            bad = False
            action = r.get("action", "")
            matched_rule = None
            for rid in hyp_rules:
                rd = RULES.get(rid or "")
                if rd and action in rd.actions and r.get("validation") == rd.validation and r.get("risk") == rd.risk:
                    matched_rule = rid
                    break
            if matched_rule is None:
                v.add("RECOMMENDATION_WITHOUT_RULE", path, "建议必须来源于候选假设的规则 ID，且动作/验证/风险与规则目录一致。")
                bad = True
            if r.get("requires_approval") is not True:
                v.add("APPROVAL_FLAG_MISSING", path, "网络相关建议必须标记 requires_approval=true。")
                bad = True
            text = "；".join(str(r.get(k, "")) for k in ("action", "validation", "risk"))
            # 建议中的数字/单位/时间/基线由全部被引证据（含 rule_catalog）支持
            self._check_statement(v, path, text, all_cited, mark=lambda: None)
            if v.issues and v.issues[-1].get("field") == path:
                bad = True
            if bad:
                v.failed_recommendations.add(i)
        # status 一致性
        status = data.get("status")
        if status in ("out_of_scope", "insufficient_evidence") and (data.get("hypotheses") or data.get("recommendations")):
            v.add("STATUS_CONFLICT", "status", f"status={status} 时不得输出候选原因或建议。")
            v.summary_failed = True
        if status in ("answered", "data_quality_issue") and not data.get("summary"):
            v.add("EMPTY_SUMMARY", "summary", "回答状态缺少 summary。")
            v.summary_failed = True
        # limitations 同样校验数字/时间/单位/基线（不强制每条限制都带引用；策略说明可无数字）
        for i, lim in enumerate(data.get("limitations") or []):
            self._check_statement(v, f"limitations[{i}]", str(lim), all_cited, mark=lambda: None, require_citation=False)
        # summary（使用全部顶层引用证据）；纯拒答/澄清说明且不含数字/时间/单位/基线时无需引用
        if data.get("summary"):
            summary_text = str(data["summary"])
            has_conclusions = bool(data.get("facts") or data.get("anomalies") or data.get("hypotheses") or data.get("recommendations"))
            has_checked_tokens = bool(_statement_numbers(summary_text)) or bool(TS_RE.search(summary_text)) or bool(DATE_RE.search(summary_text))
            has_units = bool(UNIT_RE.search(summary_text)) or "%" in summary_text or "基线" in summary_text
            allow_uncited = (status in ("insufficient_evidence", "out_of_scope")) and not has_conclusions and not has_checked_tokens and not has_units
            self._check_statement(v, "summary", summary_text, all_cited, mark=lambda: setattr(v, "summary_failed", True), require_citation=not allow_uncited)
        return v

    def revise(self, response: dict[str, Any], verification: Verification) -> dict[str, Any]:
        """按字段级问题移除未通过校验的陈述；不新造事实。最多由工作流调用两次。"""
        out = copy.deepcopy(response)
        if not verification.schema_ok:
            return out
        out["facts"] = [f for i, f in enumerate(out.get("facts") or []) if i not in verification.failed_facts]
        out["anomalies"] = [a for i, a in enumerate(out.get("anomalies") or []) if i not in verification.failed_anomalies]
        out["hypotheses"] = [h for i, h in enumerate(out.get("hypotheses") or []) if i not in verification.failed_hypotheses]
        remaining_rules = {h.get("rule_id") for h in out["hypotheses"]}
        out["recommendations"] = [
            r for i, r in enumerate(out.get("recommendations") or [])
            if i not in verification.failed_recommendations
            and any(rid in RULES and r.get("action") in RULES[rid].actions for rid in remaining_rules)
        ]
        lims = list(out.get("limitations") or [])
        lims.append("Verifier 移除了未通过数值、单位、时间、基线或引用校验的陈述。")
        if verification.summary_failed:
            if out.get("facts") or out.get("hypotheses") or out.get("anomalies"):
                out["summary"] = "部分结论未通过校验，已移除无法追溯到证据的陈述；请查看保留的事实与候选假设。"
            else:
                out["summary"] = "证据未通过校验，无法给出有依据的结论。"
                out["status"] = "insufficient_evidence"
                out["hypotheses"] = []
                out["recommendations"] = []
        if not (out.get("facts") or out.get("anomalies") or out.get("hypotheses")):
            if out.get("status") in ("answered", "data_quality_issue"):
                out["status"] = "insufficient_evidence"
                out["summary"] = "证据未通过校验，无法给出有依据的结论。"
                out["recommendations"] = []
        out["limitations"] = list(dict.fromkeys(lims))
        # 顶层 evidence_ids 仅保留仍然被引用或原始范围证据
        cited: list[str] = []
        for x in out.get("evidence_ids") or []:
            cited.append(x)
        out["evidence_ids"] = list(dict.fromkeys(cited))
        return out


def fallback_response(scope: dict[str, Any], reason: str, evidence_ids: list[str] | None = None) -> dict[str, Any]:
    return {
        "summary": "证据未通过校验，无法给出有依据的结论。", "status": "insufficient_evidence",
        "scope": scope or {}, "facts": [], "anomalies": [], "hypotheses": [], "recommendations": [],
        "limitations": [reason], "evidence_ids": list(evidence_ids or []),
    }
