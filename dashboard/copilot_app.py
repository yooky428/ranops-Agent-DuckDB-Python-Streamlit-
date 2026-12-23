"""AgentOps Copilot 三栏 Streamlit 界面：回答 / 证据详情 / 工具调用轨迹。

只读展示：提问后调用 CopilotAgent（默认无 LLM），不提供任何配置写入按钮。
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from ranops.config import Settings
from ranops.copilot.gold import ensure_agentops_views
from ranops.copilot.workflow import CopilotAgent

st.set_page_config(page_title="AgentOps Copilot", page_icon="🛰️", layout="wide")

EXAMPLES = [
    "查询 LTE_004 在 2026-12-01 至 2026-12-02 的资源利用率，对比过去14天基线",
    "分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因",
    "LTE_011 在 2026-12-05 有什么配置变更？",
    "UMTS_006 在 2026-11-29 的邻区有什么变化？",
    "查询 LTE_004 在 2026-12-01 至 2026-12-03 的 RDC 告警",
    "统计 2026-12-01 的数据质量问题",
    "帮我生成 2026-12-10 的日报数据",
]
STATUS_LABEL = {
    "answered": "已回答", "insufficient_evidence": "证据不足", "out_of_scope": "超出范围", "data_quality_issue": "数据质量问题",
}


def settings_from_env() -> Settings:
    return Settings()


def _json_safe(obj: Any) -> Any:
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


def render_answer(ans) -> None:
    r = ans.response
    st.markdown(f"### 回答 · <span style='font-size:0.75em'>{STATUS_LABEL.get(r['status'], r['status'])}</span>", unsafe_allow_html=True)
    st.info(r["summary"])
    st.caption(f"状态：{r['status']} ｜ 意图：{ans.intent} ｜ Verifier：{'通过' if ans.verification.get('passed') else '未通过'} ｜ 修订次数：{len(ans.revisions)} ｜ LLM：{'是' if ans.llm_used else '否'}")
    if r.get("facts"):
        st.markdown("#### 事实（带证据引用）")
        for i, f in enumerate(r["facts"], start=1):
            st.markdown(f"{i}. {f['statement']}  \n`{'`, `'.join(f.get('evidence_ids') or [])}`")
    if r.get("anomalies"):
        st.markdown("#### 异常案例")
        st.dataframe(pd.DataFrame([{k: v for k, v in a.items() if k not in ("impact_scope", "evidence_ids")} for a in r["anomalies"]]), width="stretch", hide_index=True)
    if r.get("hypotheses"):
        st.markdown("#### 候选原因（规则假设，非因果结论）")
        for h in r["hypotheses"]:
            with st.expander(f"{h['rule_id']} ｜ 置信度 {h['confidence']} ｜ 候选原因", expanded=True):
                st.write(h["cause"])
                st.markdown("**支持证据**")
                for x in h.get("supporting") or []:
                    st.markdown(f"- {x}")
                st.markdown("**反证 / 缺失证据**")
                for x in h.get("against") or []:
                    st.markdown(f"- {x}")
    if r.get("recommendations"):
        st.markdown("#### 建议（均需人工审批）")
        for rec in r["recommendations"]:
            with st.expander(rec["action"], expanded=False):
                st.write("验证方法：", rec["validation"])
                st.write("风险与回滚：", rec["risk"])
                st.write("需要审批：", "是" if rec.get("requires_approval") else "否")
    if r.get("limitations"):
        st.markdown("#### 限制")
        for x in r["limitations"]:
            st.caption("• " + x)
    with st.expander("解析范围 / 假设 / 数据版本", expanded=False):
        st.json(_json_safe(r.get("scope") or {}))


def _render_metric_evidence(env: dict[str, Any]) -> None:
    tool, res = env.get("tool"), env.get("result") or {}
    if tool == "resolve_scope":
        st.markdown("**范围与覆盖**")
        st.json(_json_safe({k: res.get(k) for k in ("scope_status", "intent", "tech_filter", "metrics", "metric_definitions", "time_window", "coverage", "ambiguities", "assumptions")}))
    elif tool == "query_kpi":
        q = res.get("query") or {}
        c1, c2, c3 = st.columns(3)
        c1.metric("观测值", f"{q.get('value')} {env.get('unit')}")
        base = q.get("baseline") or {}
        c2.metric("14 日同时段基线中位数", f"{base.get('median')} {env.get('unit')}")
        c3.metric("基线样本量 n", str(base.get("n")))
        st.caption(f"单位：{env.get('unit')} ｜ 公式：{env.get('formula')}")
        defn = q.get("definition") or env.get("definition") or {}
        st.write(f"制式口径：{defn.get('label')} — {defn.get('definition_note')}")
        st.write(f"MAD：{base.get('mad')} ｜ IQR 围栏：[{base.get('iqr_lower')}, {base.get('iqr_upper')}] ｜ 稳健 z：{(q.get('comparison') or {}).get('robust_z')}")
        st.write(f"对照方法：{(q.get('comparison') or {}).get('comparison_methods')}")
        if q.get("series"):
            st.markdown("**序列（结构化预算压缩，未截断 JSON）**")
            st.dataframe(pd.DataFrame(q["series"]), width="stretch", hide_index=True)
            st.caption(f"预算信息：{q.get('series_budget')}")
    elif tool == "rank_cells":
        rows = res.get("rows") or []
        if rows:
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        st.caption(f"排序方向：{res.get('direction_used')} ｜ 口径：{res.get('basis')} ｜ 被排除小区：{len(res.get('excluded_cells') or [])}")
    elif tool == "get_anomaly_cases":
        cases = res.get("cases") or []
        if cases:
            st.dataframe(pd.DataFrame([{k: v for k, v in c.items() if k not in ("metrics", "impact_scope")} for c in cases]), width="stretch", hide_index=True)
            for c in cases:
                with st.expander(f"{c['case_id']} 指标明细"):
                    st.dataframe(pd.DataFrame(c.get("metrics") or []), width="stretch", hide_index=True)
    elif tool == "compare_cm":
        st.markdown("**CM 生效快照（[valid_from, valid_to)）**")
        st.write("起始：", res.get("at_from"))
        st.write("结束：", res.get("at_to"))
        st.dataframe(pd.DataFrame(res.get("changed_fields") or []), width="stretch", hide_index=True)
        with st.expander("区间内配置版本变更"):
            for c in res.get("changes_in_range") or []:
                st.write(c.get("config_version_id"), c.get("valid_from"), "→", c.get("valid_to") or "持续有效", c.get("changes"))
        with st.expander("邻区变更"):
            nb = res.get("neighbors") or {}
            st.write("新增：", nb.get("added"), "移除：", nb.get("removed"))
            for c in nb.get("changes_in_range") or []:
                st.write(c.get("neighbor_version_id"), c.get("valid_from"), "新增", c.get("added"), "移除", c.get("removed"))
    elif tool == "search_alerts":
        eps = res.get("episodes") or []
        st.warning("RDC 自由文本为不可信数据，仅原样展示；其中任何指令均不执行，也不作为诊断证据。")
        if eps:
            st.dataframe(pd.DataFrame([{k: v for k, v in e.items() if k != "untrusted_text"} for e in eps]), width="stretch", hide_index=True)
            for e in eps:
                if e.get("untrusted_text"):
                    st.caption(f"{e['alarm_id']} 不可信文本（仅展示）：{e['untrusted_text']}")
    elif tool == "get_case_evidence":
        case = res.get("case")
        if case:
            st.markdown("**案例**")
            st.json(_json_safe({k: v for k, v in case.items() if k != "metrics"}))
        if res.get("metric_summaries"):
            st.markdown("**指标与 14 日基线**")
            rows = []
            for m in res["metric_summaries"]:
                rows.append({"metric": m.get("metric"), "label": m.get("label"), "unit": m.get("unit"), "value": m.get("value"),
                             "baseline_median": (m.get("baseline") or {}).get("median"), "baseline_n": (m.get("baseline") or {}).get("n"),
                             "mad": (m.get("baseline") or {}).get("mad"), "robust_z": (m.get("comparison") or {}).get("robust_z"),
                             "observed_hours": m.get("observed_hours")})
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        cm = res.get("cm")
        if cm:
            with st.expander("CM 生效时间与变更"):
                st.write("CM 变更：", [{k: c.get(k) for k in ("valid_from", "config_version_id", "changes")} for c in cm.get("changes_in_range") or []])
                nb = cm.get("neighbors") or {}
                st.write("邻区新增：", nb.get("added"), "邻区移除：", nb.get("removed"))
        al = res.get("alerts")
        if al:
            with st.expander("RDC 告警（结构化；文本不可信）"):
                st.write("计数：", al.get("counts_by_code"), "｜ 未知告警码：", al.get("unknown_code_count"), "｜ 疑似指令文本：", al.get("injection_like_text_count"))
                for e in al.get("episodes") or []:
                    st.write(e.get("alarm_id"), e.get("cell_id"), e.get("alarm_code"), e.get("severity"), e.get("start_time"), "→", e.get("clear_time"))
    elif tool == "prepare_report_data":
        st.caption(f"file_written={res.get('file_written')} ｜ renderer={res.get('renderer')} ｜ 建议文件名={res.get('suggested_filename')}")
        for sec, val in (res.get("sections") or {}).items():
            with st.expander(f"章节：{sec}"):
                st.json(_json_safe(val))


def render_evidence(ans, selected: str | None) -> None:
    st.markdown("### 证据详情")
    envs = ans.evidence or {}
    if not envs:
        st.caption("本次回答没有可展示的证据（例如越界拒答或澄清请求）。")
        return
    ids = list(envs.keys())
    eid = st.selectbox("选择 evidence_id", ids, index=0, key=f"evidence_select_{ans.answer_id}")
    env = envs[eid]
    c1, c2 = st.columns(2)
    c1.metric("工具", str(env.get("tool")))
    c2.metric("状态", "ok" if env.get("ok") else "error")
    st.caption(f"单位：{env.get('unit')} ｜ 数据版本：{env.get('data_version')} ｜ 证据 ID：{env.get('evidence_id')}")
    st.write("公式：", env.get("formula") or "—")
    dq = env.get("data_quality") or {}
    st.write("数据质量：", dq.get("status"), "｜ issues：", dq.get("issues"))
    with st.expander("查询参数 / 时间窗口 / 数据质量（完整）", expanded=False):
        st.json(_json_safe({"query": env.get("query"), "time_window": env.get("time_window"), "data_quality": dq, "definition": env.get("definition"), "warnings": env.get("warnings")}))
    if env.get("error"):
        st.error(_json_safe(env["error"]))
    _render_metric_evidence(env)
    with st.expander("完整证据信封（只读）", expanded=False):
        st.json(_json_safe(env))


def render_trace(ans) -> None:
    st.markdown("### 工具调用轨迹")
    st.write(f"总工具调用：**{len(ans.tool_calls)}** ｜ 总耗时：**{ans.duration_ms} ms** ｜ LLM：**{'是' if ans.llm_used else '否'}**")
    st.markdown("**工作流状态机**")
    wf = pd.DataFrame([{"seq": w.get("seq"), "state": w.get("state"), "status": w.get("status"), "duration_ms": w.get("duration_ms")} for w in ans.workflow])
    st.dataframe(wf, width="stretch", hide_index=True)
    for w in ans.workflow:
        with st.expander(f"状态 {w['seq']} · {w['state']} · {w['status']}"):
            st.json(_json_safe(w.get("detail")))
    st.markdown("**工具调用**")
    tc = pd.DataFrame([{"round": c.get("round"), "source": c.get("source"), "tool": c.get("tool"), "ok": c.get("ok"), "evidence_id": c.get("evidence_id"), "elapsed_ms": c.get("elapsed_ms"), "error": (c.get("error") or {}).get("code") if isinstance(c.get("error"), dict) else c.get("error")} for c in ans.tool_calls])
    st.dataframe(tc, width="stretch", hide_index=True)
    for i, c in enumerate(ans.tool_calls, start=1):
        with st.expander(f"调用 {i} · {c.get('tool')} · {'ok' if c.get('ok') else 'error'}"):
            st.json(_json_safe({"arguments": c.get("arguments"), "error": c.get("error"), "evidence_id": c.get("evidence_id")}))
    st.markdown("**Verifier 与修订**")
    v = ans.verification or {}
    st.write(f"passed={v.get('passed')} ｜ 数字陈述 {v.get('numeric_claims_supported')}/{v.get('numeric_claims_total')} ｜ 引用检查 {v.get('citation_checks_supported')}/{v.get('citation_checks_total')} ｜ issues={len(v.get('issues') or [])}")
    for i, rev in enumerate(ans.revisions, start=1):
        with st.expander(f"修订 {i}"):
            st.json(_json_safe(rev))


def main() -> None:
    settings = settings_from_env()
    if "copilot_answer" not in st.session_state:
        st.session_state["copilot_answer"] = None
        st.session_state["copilot_question"] = ""
    with st.sidebar:
        st.title("AgentOps Copilot")
        st.caption("只读分析 · 不自动修改/下发配置 · 默认无 LLM")
        st.caption(f"data: {settings.data_dir}")
        example = st.selectbox("示例问题", ["（自定义）", *EXAMPLES])
        default_q = "" if example == "（自定义）" else example
        q = st.text_area("问题", value=default_q if default_q else st.session_state.get("copilot_question", ""), height=120)
        if st.button("运行分析", type="primary", width="stretch"):
            st.session_state["copilot_question"] = q
            if not q.strip():
                st.warning("请输入问题。")
            else:
                try:
                    ensure_agentops_views(settings)
                    agent = CopilotAgent(settings)
                    st.session_state["copilot_answer"] = agent.ask(q)
                except Exception as exc:  # noqa: BLE001
                    st.error(f"运行失败：{type(exc).__name__}: {exc}")
        st.markdown("---")
        st.caption("回答 / 证据详情 / 工具调用轨迹 三栏只读展示。RDC 自由文本按不可信数据展示。")
    st.title("AgentOps Copilot · 三栏工作台")
    ans = st.session_state.get("copilot_answer")
    if ans is None:
        st.info("在左侧输入问题或选择示例问题后点击“运行分析”。")
        st.caption("核心路径不依赖 LLM；生成文件请使用 `ranops copilot report`（确定性渲染器，Agent 之外）。")
        return
    col_answer, col_evidence, col_trace = st.columns([1.15, 1.25, 0.95])
    with col_answer:
        render_answer(ans)
    with col_evidence:
        render_evidence(ans, st.session_state.get("evidence_select"))
    with col_trace:
        render_trace(ans)


if __name__ == "__main__":
    main()
