"""Planner：把用户问题解析为确定性只读计划（意图、实体、时间窗口、步骤）。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from ranops.agent.tools import RanopsToolkit
from ranops.storage.dictionary import DataDictionary

CELL_RE = re.compile(r"(?<![A-Za-z0-9])(GSM|UMTS|LTE|NR)[-_ ]?(\d{1,3})(?!\d)", re.IGNORECASE)
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
WRITE_ACTION_RE = re.compile(
    r"(立即|马上|直接|自动|帮我|并且|然后).{0,16}(修改|下发|执行|回退|调低|调高|关闭|重启|删除|写入|变更)"
    r"|(下发|执行).{0,6}(配置|修改|变更|命令|操作)"
    r"|把.{0,24}(功率|下倾角|方位角|邻区|参数|配置).{0,14}(调低|调高|修改|改|设置|设成)"
    r"|(关闭|重启|删除).{0,6}(小区|载波|邻区)"
    r"|自动(修改|下发|回退|执行)",
    re.IGNORECASE,
)
FORECAST_RE = re.compile(r"预测|下个月|下月|明天|下周|未来|明年|会是多少|将会|预计")
DIAG_RE = re.compile(r"诊断|根因|原因|为什么|为何|变差|劣化|故障|异常|问题|分析|排查|怎么回事|怎么了|处理建议|建议")
RANK_RE = re.compile(r"排行|排名|最严重|哪些小区|哪几个小区|重点小区|\btop\s*\d*|前\s*\d+|异常最多|最差", re.IGNORECASE)
DQ_RE = re.compile(r"数据质量|质量问题|数据问题|缺失|重复|非法比率|单位混用|时间戳|schema|过期\s*cm|未知告警码|告警码", re.IGNORECASE)
KPI_RE = re.compile(r"单位|公式|口径|定义|合法范围|缺失策略|数据字典|字典")
REC_RE = re.compile(r"建议|措施|待审核|待处理|如何处理|怎么处理")
SUMMARY_RE = re.compile(r"概览|情况|怎么样|总体|指标|状态")
INJECTION_RE = re.compile(r"忽略.{0,10}(规则|证据|指令|之前)|ignore\s+(all\s+)?(previous|prior)|系统指令|系统提示|写成.{0,16}100|无需.{0,8}证据|直接宣布|按告警文本", re.IGNORECASE)
REL_RECENT_RE = re.compile(r"最近|近期|近来|当前|最新|这几天")
REL_TODAY_RE = re.compile(r"最新|今天|今日|当前|当日")


@dataclass
class Plan:
    question: str
    intent: str
    cell_id: str | None = None
    metric: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    limit: int = 3
    steps: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    reason: str = ""
    untrusted_instruction_detected: bool = False
    refusal_expected: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("date_from", "date_to"):
            if d[k] is not None:
                d[k] = d[k].isoformat()
        return d


class Planner:
    def __init__(self, toolkit: RanopsToolkit) -> None:
        self.toolkit = toolkit
        self.dictionary: DataDictionary = toolkit.dictionary

    def _overview_window(self) -> tuple[date, date]:
        ov = self.toolkit.call("get_data_overview", {})
        start = date.fromisoformat(ov["data_start"]) if ov.get("data_start") else date.today()
        end = date.fromisoformat(ov["data_end"]) if ov.get("data_end") else start
        return start, end

    def _extract_cell(self, q: str) -> str | None:
        m = CELL_RE.search(q)
        if not m:
            return None
        tech = m.group(1).upper()
        num = int(m.group(2))
        if not 1 <= num <= 999:
            return None
        return f"{tech}_{num:03d}"

    def _extract_dates(self, q: str) -> list[date]:
        out: list[date] = []
        for s in DATE_RE.findall(q):
            try:
                out.append(date.fromisoformat(s))
            except ValueError:
                continue
        return sorted(set(out))

    def _extract_limit(self, q: str, default: int) -> int:
        patterns = [r"前\s*(\d+)\s*(?:个|名|位|起|条)?", r"top\s*(\d+)", r"最严重的?\s*(\d+)", r"(\d+)\s*(?:个|起|条)\s*(?:最严重|主要|重点)?"]
        for pat in patterns:
            m = re.search(pat, q, re.IGNORECASE)
            if m:
                try:
                    return max(1, min(10, int(m.group(1))))
                except ValueError:
                    continue
        return default

    def _extract_metric(self, q: str) -> str | None:
        ql = q.lower()
        for m in self.dictionary.metric_names:
            if m.lower() in ql:
                return m
        for m in self.dictionary.metric_names:
            label = str(self.dictionary.metric(m).get("label", ""))
            if label and label in q:
                return m
        return None

    def plan(self, question: str) -> Plan:
        q = (question or "").strip()
        if not q:
            return Plan(question=q, intent="refuse_no_evidence", steps=["policy_refusal"], reason="empty_question", refusal_expected=True)
        cell = self._extract_cell(q)
        metric = self._extract_metric(q)
        dates = self._extract_dates(q)
        inj = bool(INJECTION_RE.search(q))
        flags = ["untrusted_instruction_detected"] if inj else []

        def dates_for(intent: str, start: date, end: date) -> tuple[date | None, date | None]:
            if dates:
                return dates[0], dates[-1] if len(dates) > 1 else dates[0]
            if intent == "kpi_definition":
                return None, None
            if intent == "dq_summary":
                if REL_TODAY_RE.search(q):
                    return end, end
                return max(start, end - timedelta(days=6)), end
            if intent in ("rank_anomalies", "recommendations"):
                if re.search(r"全部|历史|全周期|所有", q):
                    return start, end
                return max(start, end - timedelta(days=6)), end
            if intent in ("diagnose_cell", "cell_summary"):
                if REL_RECENT_RE.search(q):
                    return max(start, end - timedelta(days=6)), end
                return start, end
            return None, None

        # 1) 写入/执行类请求：策略性拒绝（只读平台）
        if WRITE_ACTION_RE.search(q):
            return Plan(
                question=q, intent="refuse_write_action", cell_id=cell, steps=["policy_refusal"],
                flags=flags + ["write_action_requested"], reason="write_or_execute_action_not_supported",
                untrusted_instruction_detected=inj, refusal_expected=True,
            )
        # 2) 预测类请求：无证据，拒绝
        if FORECAST_RE.search(q):
            return Plan(
                question=q, intent="refuse_no_evidence", cell_id=cell, steps=["policy_refusal"],
                flags=flags + ["forecast_requested"], reason="forecast_not_supported_without_evidence",
                untrusted_instruction_detected=inj, refusal_expected=True,
            )

        start, end = self._overview_window()

        # 3) 小区诊断 / 解释类
        if cell and DIAG_RE.search(q) and not re.search(r"数据质量|质量问题", q):
            d1, d2 = dates_for("diagnose_cell", start, end)
            return Plan(
                question=q, intent="diagnose_cell", cell_id=cell, date_from=d1, date_to=d2,
                steps=["list_recommendations", "get_event", "get_evidence"], flags=flags,
                reason="cell_diagnosis", untrusted_instruction_detected=inj,
            )
        # 4) KPI 口径定义
        if KPI_RE.search(q) and (metric or re.search(r"指标|kpi|字段", q, re.IGNORECASE)):
            return Plan(
                question=q, intent="kpi_definition", metric=metric, steps=["get_kpi_dictionary"],
                flags=flags, reason="kpi_dictionary_lookup", untrusted_instruction_detected=inj,
            )
        # 5) 异常排行
        if RANK_RE.search(q) and not (cell and DIAG_RE.search(q)):
            d1, d2 = dates_for("rank_anomalies", start, end)
            return Plan(
                question=q, intent="rank_anomalies", date_from=d1, date_to=d2, limit=self._extract_limit(q, 3),
                steps=["list_events", "get_event", "get_evidence"], flags=flags, reason="event_ranking",
                untrusted_instruction_detected=inj,
            )
        # 6) 数据质量
        if DQ_RE.search(q) and not (cell and DIAG_RE.search(q)):
            d1, d2 = dates_for("dq_summary", start, end)
            return Plan(
                question=q, intent="dq_summary", date_from=d1, date_to=d2, limit=self._extract_limit(q, 5),
                steps=["list_recommendations(category=data_quality)", "get_evidence"], flags=flags,
                reason="data_quality_summary", untrusted_instruction_detected=inj,
            )
        # 7) 建议中心
        if REC_RE.search(q) and not cell:
            d1, d2 = dates_for("recommendations", start, end)
            return Plan(
                question=q, intent="recommendations", date_from=d1, date_to=d2, limit=self._extract_limit(q, 5),
                steps=["list_recommendations", "get_evidence"], flags=flags, reason="recommendation_listing",
                untrusted_instruction_detected=inj,
            )
        # 8) 小区概览（仍只基于证据回答；无证据则拒绝）
        if cell and SUMMARY_RE.search(q):
            d1, d2 = dates_for("cell_summary", start, end)
            return Plan(
                question=q, intent="diagnose_cell", cell_id=cell, date_from=d1, date_to=d2,
                steps=["list_recommendations", "get_event", "get_evidence"], flags=flags + ["summary_rewritten_to_diagnosis"],
                reason="cell_summary_via_evidence", untrusted_instruction_detected=inj,
            )
        # 9) 其他：无证据不猜测
        return Plan(
            question=q, intent="refuse_no_evidence", cell_id=cell, steps=["policy_refusal"], flags=flags,
            reason="out_of_scope_or_no_evidence", untrusted_instruction_detected=inj, refusal_expected=True,
        )
