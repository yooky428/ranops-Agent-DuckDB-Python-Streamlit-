"""确定性分析器：只组织工具证据中的事实，生成候选假设与建议；不新增统计计算。"""

from __future__ import annotations

from math import isfinite
from typing import Any

from ranops.copilot.rules import evaluate_rules

STATUS_ANSWERED = "answered"
STATUS_INSUFFICIENT = "insufficient_evidence"
STATUS_OUT = "out_of_scope"
STATUS_DQ = "data_quality_issue"


def _fmt(x: Any, nd: int = 6) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return str(x)
    if not isfinite(v):
        return "NaN"
    s = f"{v:.{nd}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _ev(env: dict[str, Any] | None) -> str | None:
    return env.get("evidence_id") if env else None


def _ref(text: str, eid: str | None) -> str:
    if not eid:
        return text
    return f"{text} [{eid}]"


def _with_refs(items: list[str], eid: str | None) -> list[str]:
    return [_ref(x, eid) for x in items]


def _ok_envs(envs: list[dict[str, Any]], tool: str) -> list[dict[str, Any]]:
    return [e for e in envs if e.get("tool") == tool and e.get("ok")]


def _first_env(envs: list[dict[str, Any]], tool: str) -> dict[str, Any] | None:
    for e in envs:
        if e.get("tool") == tool:
            return e
    return None


def _response(summary: str, status: str, scope: dict[str, Any], *, facts: list[dict[str, Any]] | None = None,
              anomalies: list[dict[str, Any]] | None = None, hypotheses: list[dict[str, Any]] | None = None,
              recommendations: list[dict[str, Any]] | None = None, limitations: list[str] | None = None,
              evidence_ids: list[str] | None = None) -> dict[str, Any]:
    facts = facts or []
    anomalies = anomalies or []
    hypotheses = hypotheses or []
    recommendations = recommendations or []
    ids: list[str] = []

    def add(x: str | None) -> None:
        if x and x not in ids:
            ids.append(x)

    for f in facts:
        for x in f.get("evidence_ids", []):
            add(x)
    for a in anomalies:
        for x in a.get("evidence_ids", []):
            add(x)
    for x in evidence_ids or []:
        add(x)
    return {
        "summary": summary, "status": status, "scope": scope, "facts": facts, "anomalies": anomalies,
        "hypotheses": hypotheses, "recommendations": recommendations,
        "limitations": list(dict.fromkeys(limitations or [])), "evidence_ids": ids,
    }


def _scope_obj(scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    cells = scope_res.get("cells") or []
    if isinstance(cells, list) and cells and isinstance(cells[0], dict):
        cell_ids = [c.get("cell_id") for c in cells if c.get("cell_id")]
    else:
        cell_ids = list(cells or [])
    return {
        "cells": cell_ids,
        "tech_filter": scope_res.get("tech_filter") or [],
        "metrics": scope_res.get("metrics") or [],
        "metric_definitions": scope_res.get("metric_definitions") or [],
        "time_window": scope_res.get("time_window"),
        "timezone": "UTC",
        "intent": scope_res.get("intent") or plan.get("intent"),
        "assumptions": scope_res.get("assumptions") or [],
        "data_version": data_version,
    }


def _clarify_or_refuse(scope_env: dict[str, Any], plan: dict[str, Any], scope_res: dict[str, Any], data_version: str) -> dict[str, Any]:
    terminal = plan.get("terminal")
    scope = _scope_obj(scope_res, plan, data_version)
    scope["ambiguities"] = scope_res.get("ambiguities") or []
    scope["blocking_issues"] = scope_res.get("blocking_issues") or []
    scope_ev = _ev(scope_env)
    issues = scope_res.get("blocking_issues") or []
    reasons = scope_res.get("out_of_scope_reasons") or []
    if terminal == "out_of_scope":
        text = "；".join(reasons) if reasons else "该问题超出当前只读无线网络性能分析范围。"
        lims = list(reasons) + ["平台只读，不执行任何配置修改、下发或回退操作。"]
        return _response(f"无法回答：{text}", STATUS_OUT, scope, limitations=lims, evidence_ids=[scope_ev] if scope_ev else [])
    questions = [i.get("message", "") for i in issues if i.get("message")]
    summary = "需要补充信息后才能继续：" + " ".join(questions) if questions else "问题范围不明确，请补充小区、指标与 UTC 时间范围。"
    lims = questions + ["未执行任何领域工具查询；在范围明确前不输出事实或诊断结论。"]
    if plan.get("unsupported_reason"):
        lims.append(str(plan["unsupported_reason"]))
    return _response(summary, STATUS_INSUFFICIENT, scope, limitations=lims, evidence_ids=[scope_ev] if scope_ev else [])


def _error_response(env: dict[str, Any], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str, scope_eid: str | None = None) -> dict[str, Any]:
    err = env.get("error") or {}
    code = err.get("code", "TOOL_ERROR")
    msg = err.get("message", "工具执行失败")
    scope = _scope_obj(scope_res, plan, data_version)
    if code == "UNSUPPORTED_METRIC_FOR_TECH":
        scope["error"] = err
        return _response(f"无法回答：{msg}", STATUS_OUT, scope, limitations=[msg, "指标口径按制式隔离，未将其他制式的原生口径套用到当前制式。"], evidence_ids=[scope_eid] if scope_eid else [])
    return _response(f"证据不足：{msg}", STATUS_INSUFFICIENT, scope, limitations=[f"工具错误 {code}: {msg}", "工具错误已结构化记录，未输出未经证据支持的结论。"], evidence_ids=[scope_eid] if scope_eid else [])


# ---------------------------------------------------------------------------
def _analyze_query_kpi(env: dict[str, Any], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    eid, dq, r = _ev(env), env.get("data_quality") or {}, env.get("result") or {}
    scope = _scope_obj(scope_res, plan, data_version)
    q = r.get("query") or {}
    cov = r.get("coverage") or {}
    if q.get("value") is None or (dq.get("status") == "insufficient" and q.get("observed_hours", 0) == 0):
        msg = "请求时间范围内没有可用观测，无法给出数值结论。"
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response(msg, STATUS_INSUFFICIENT, scope, limitations=lims, evidence_ids=[eid] if eid else [])
    unit = env.get("unit", "")
    label = (q.get("definition") or {}).get("label", q.get("metric", ""))
    cell_info = r.get("cell") or env.get("scope") or {}
    cell_id = cell_info.get("cell_id", "")
    tech = cell_info.get("tech", "")
    gran = q.get("granularity", "")
    tw = env.get("time_window") or {}
    baseline = q.get("baseline") or {}
    comp = q.get("comparison") or {}
    facts: list[dict[str, Any]] = []
    value = q["value"]
    agg_def = q.get("aggregate_definition", "")
    s1 = (
        f"{cell_id}（{tech}）在 {tw.get('start')} 至 {tw.get('end')}（UTC）的 {q.get('metric')}（{label}，单位 {unit}）"
        f"观测值为 {_fmt(value)} {unit}，有效观测 {q.get('observed_hours')} 小时，时间覆盖率 {_fmt(cov.get('coverage_ratio'), 4)}，聚合口径 {agg_def}（粒度 {gran}）。"
    )
    facts.append({"statement": s1, "evidence_ids": [eid]})
    lims: list[str] = []
    if baseline.get("sufficient"):
        s2 = (
            f"主基线采用过去 {baseline.get('baseline_days')} 天同时段 median/MAD（尺度常数 {baseline.get('scale_constant')}×MAD）："
            f"基线中位数 {_fmt(baseline.get('median'))} {unit}，MAD {_fmt(baseline.get('mad'))} {unit}，样本量 n={baseline.get('n')}；"
            f"观测值相对基线绝对偏离 {_fmt(comp.get('abs_dev'))} {unit}，相对偏离 {_fmt(comp.get('rel_dev_pct'), 4)}%，稳健 z={_fmt(comp.get('robust_z'), 4)}。"
        )
        facts.append({"statement": s2, "evidence_ids": [eid]})
        methods = comp.get("comparison_methods") or {}
        iqr, zs = methods.get("iqr") or {}, methods.get("zscore") or {}
        if iqr.get("lower") is not None and zs.get("score") is not None:
            s3 = (
                f"对照方法：IQR 围栏（k={iqr.get('k')}，n={iqr.get('n')}）下界 {_fmt(iqr.get('lower'))} {unit}、上界 {_fmt(iqr.get('upper'))} {unit}，"
                f"异常判定={'是' if iqr.get('outlier') else '否'}；标准 z-score（mean/std，n={zs.get('n')}）得分 {_fmt(zs.get('score'), 4)}，"
                f"阈值 {_fmt(zs.get('threshold'))}，异常判定={'是' if zs.get('outlier') else '否'}。"
            )
            facts.append({"statement": s3, "evidence_ids": [eid]})
        summary = (
            f"{cell_id} 在 {tw.get('start')} 至 {tw.get('end')}（UTC）的 {q.get('metric')} 观测值为 {_fmt(value)} {unit}；"
            f"过去 {baseline.get('baseline_days')} 天同时段基线中位数（median/MAD，n={baseline.get('n')}）为 {_fmt(baseline.get('median'))} {unit}，"
            f"相对基线 {_fmt(comp.get('rel_dev_pct'), 4)}%，稳健 z={_fmt(comp.get('robust_z'), 4)}。该结果描述统计偏离，不等同于已确认因果或诊断。"
        )
        lims.append("统计偏离仅说明与历史基线不同，不等同于网络故障或已确认因果；需结合异常案例与规则进一步诊断。")
    else:
        s2 = (
            f"主基线采用过去 {baseline.get('baseline_days')} 天同时段 median/MAD：有效样本量 n={baseline.get('n')}，"
            f"低于最小样本数 {baseline.get('min_samples')}，基线样本不足，未计算稳健 z 分数。"
        )
        facts.append({"statement": s2, "evidence_ids": [eid]})
        summary = f"{cell_id} 的 {q.get('metric')} 观测值为 {_fmt(value)} {unit}，但过去 {baseline.get('baseline_days')} 天同时段基线样本不足（n={baseline.get('n')}），不能给出可靠的基线偏离判断。"
        lims.append("基线样本不足，不能计算稳健 z 或判定异常。")
    if dq.get("status") in ("warnings", "insufficient"):
        for i in dq.get("issues") or []:
            if i.get("message") and i["message"] not in lims:
                lims.append(i["message"])
    lims.append("数据为固定种子合成数据；指标口径按制式区分。")
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def _analyze_trend(env: dict[str, Any], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    eid, r = _ev(env), env.get("result") or {}
    scope = _scope_obj(scope_res, plan, data_version)
    q = r.get("query") or {}
    daily = [d for d in (q.get("daily") or []) if d.get("value") is not None]
    unit = env.get("unit", "")
    if not daily:
        dq = env.get("data_quality") or {}
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response("请求时间范围内没有可用于趋势分析的观测。", STATUS_INSUFFICIENT, scope, limitations=lims, evidence_ids=[eid] if eid else [])
    first, last = daily[0], daily[-1]
    cell_info = r.get("cell") or env.get("scope") or {}
    cell_id = cell_info.get("cell_id", "")
    vmin = min(daily, key=lambda d: (d["value"], d["date"]))
    vmax = max(daily, key=lambda d: (d["value"], d["date"]))
    ndays = (q.get("series_budget") or {}).get("total_points") or len(daily)
    facts = [
        {
            "statement": (
                f"{cell_id} 的 {q.get('metric')} 日聚合趋势（mean_of_daily_aggregates，{ndays} 个有观测日，单位 {unit}）："
                f"首日 {first['date']} 为 {_fmt(first['value'])} {unit}，末日 {last['date']} 为 {_fmt(last['value'])} {unit}，"
                f"最低 {_fmt(vmin['value'])} {unit}（{vmin['date']}），最高 {_fmt(vmax['value'])} {unit}（{vmax['date']}），"
                f"窗口日聚合均值 {_fmt(q.get('value'))} {unit}。"
            ),
            "evidence_ids": [eid],
        }
    ]
    baseline = q.get("baseline") or {}
    comp = q.get("comparison") or {}
    if baseline.get("sufficient"):
        facts.append(
            {
                "statement": (
                    f"日聚合基线：过去 {baseline.get('baseline_days')} 天日聚合中位数（median/MAD）为 {_fmt(baseline.get('median'))} {unit}（n={baseline.get('n')}），"
                    f"窗口日聚合均值相对基线 {_fmt(comp.get('rel_dev_pct'), 4)}%，稳健 z={_fmt(comp.get('robust_z'), 4)}。"
                ),
                "evidence_ids": [eid],
            }
        )
    summary = (
        f"{cell_id} 的 {q.get('metric')} 在 {first['date']} 至 {last['date']} 期间：首日 {_fmt(first['value'])} {unit}，"
        f"末日 {_fmt(last['value'])} {unit}；区间最低 {_fmt(vmin['value'])} {unit}（{vmin['date']}），最高 {_fmt(vmax['value'])} {unit}（{vmax['date']}）。"
    )
    lims = ["趋势基于日聚合观测值；比率按 SUM(分子)/SUM(分母) 重算，插补/缺失小时不参与。"]
    if not baseline.get("sufficient"):
        lims.append(f"日聚合基线样本不足（n={baseline.get('n')}），未计算稳健 z。")
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def _analyze_rank(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    env = _first_env(envs, "rank_cells")
    scope = _scope_obj(scope_res, plan, data_version)
    if env is None or not env.get("ok"):
        if env is not None:
            return _error_response(env, scope_res, plan, data_version)
        return _response("证据不足：未执行排行查询。", STATUS_INSUFFICIENT, scope, limitations=["未获得排行工具结果。"])
    eid, r, dq = _ev(env), env.get("result") or {}, env.get("data_quality") or {}
    rows = r.get("rows") or []
    unit = env.get("unit", "")
    if not rows:
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response("在指定范围和过滤条件下没有满足最小观测覆盖率的小区，无法给出排行。", STATUS_INSUFFICIENT, scope, limitations=lims)
    facts: list[dict[str, Any]] = []
    for row in rows[:5]:
        text = (
            f"排名第 {row.get('rank')}：{row.get('cell_id')}（{row.get('tech')}，{row.get('band')}）{plan.get('metric')} 为 {_fmt(row.get('value'))} {unit}，"
            f"有效观测 {row.get('observed_hours')} 小时，覆盖率 {_fmt(row.get('coverage_ratio'), 4)}"
        )
        if row.get("baseline_sufficient") and row.get("baseline_median") is not None:
            text += (
                f"；过去 14 天同时段基线中位数 {_fmt(row.get('baseline_median'))} {unit}（n={row.get('baseline_n')}），"
                f"相对基线 {_fmt(row.get('rel_dev_pct'), 4)}%，稳健 z={_fmt(row.get('robust_z'), 4)}"
            )
        elif row.get("baseline_median") is not None:
            text += f"；基线样本不足（n={row.get('baseline_n')}）"
        text += "。"
        facts.append({"statement": text, "evidence_ids": [eid]})
    top = rows[0]
    names = "、".join(str(r.get("cell_id")) for r in rows[:5])
    summary = (
        f"按 {plan.get('metric')} 的 {r.get('basis')} 口径（方向 {r.get('direction_used')}）排序，返回的前 {r.get('returned_count')} 个小区为 {names}；"
        f"第 1 名 {top.get('cell_id')} 的值为 {_fmt(top.get('value'))} {unit}。排行仅描述观测值或基线偏离，不等同于故障诊断。"
    )
    lims = ["排行基于窗口内观测值或相对 14 日同时段基线的劣化幅度；已排除观测覆盖率低于门限的小区。"]
    lims.append("排行中的基线偏离是统计描述，不等同于因果或故障确认。")
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def _case_anomaly_item(case: dict[str, Any], eid: str) -> dict[str, Any]:
    return {
        "case_id": case["case_id"], "cell_id": case["cell_id"], "start_time": case["start_time"], "end_time": case["end_time"],
        "duration_hours": int(case["duration_hours"]), "anomaly_hours": int(case["anomaly_hours"]),
        "anomaly_share": float(case["anomaly_share"]), "peak_metric": case["peak_metric"],
        "peak_value": case.get("peak_value"), "peak_abs_z": float(case["peak_abs_z"]), "peak_time": case["peak_time"],
        "metric_count": int(case["metric_count"]), "impact_scope": case.get("impact_scope") or {}, "evidence_ids": [eid],
    }


def _analyze_cases(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    env = _first_env(envs, "get_anomaly_cases")
    scope = _scope_obj(scope_res, plan, data_version)
    if env is None or not env.get("ok"):
        if env is not None:
            return _error_response(env, scope_res, plan, data_version)
        return _response("证据不足：未执行异常案例查询。", STATUS_INSUFFICIENT, scope)
    eid, r, dq = _ev(env), env.get("result") or {}, env.get("data_quality") or {}
    cases = r.get("cases") or []
    tw = env.get("time_window") or {}
    if not cases:
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response(
            f"在 {tw.get('start')} 至 {tw.get('end')}（UTC）范围内未找到满足持续条件的确认异常案例；已检查时间覆盖与最小异常小时数门限。",
            STATUS_INSUFFICIENT, scope, limitations=lims + ["未找到案例不等于网络正常；可能是指标未达异常门限、观测不足或范围不匹配。"],
            evidence_ids=[eid] if eid else [],
        )
    facts: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for c in cases[:3]:
        peak_metric = next((m for m in c.get("metrics") or [] if m.get("metric") == c.get("peak_metric")), {})
        unit = peak_metric.get("unit", "")
        pval = f"，峰值 {_fmt(c.get('peak_value'))} {unit}" if c.get("peak_value") is not None else ""
        facts.append(
            {
                "statement": (
                    f"{c['case_id']}：{c['cell_id']}（{c['tech']}）在 {c['start_time']} 至 {c['end_time']}（UTC）持续 {c['duration_hours']} 小时，"
                    f"包含 {c['anomaly_hours']} 个确认异常小时（占比 {_fmt(c['anomaly_share'], 4)}），峰值 |z|={_fmt(c['peak_abs_z'], 4)}"
                    f"（{c['peak_time']}，指标 {c['peak_metric']}{pval}），涉及 {c['metric_count']} 个指标。"
                ),
                "evidence_ids": [eid],
            }
        )
        facts.append(
            {
                "statement": f"影响范围：小区 {c['cell_id']}，制式 {c['tech']}，频段 {c['band']}，受影响指标为 {', '.join(m['metric'] for m in c.get('metrics') or [])}。",
                "evidence_ids": [eid],
            }
        )
        anomalies.append(_case_anomaly_item(c, eid))
    top = cases[0]
    summary = (
        f"在 {tw.get('start')} 至 {tw.get('end')}（UTC）内共找到 {r.get('total_cases')} 个满足持续条件的异常案例；"
        f"最显著案例为 {top['cell_id']}（{top['start_time']} 至 {top['end_time']}，持续 {top['duration_hours']} 小时，峰值 |z|={_fmt(top['peak_abs_z'], 4)}）。"
        "异常判定描述统计偏离，不等同于已确认因果。"
    )
    lims = [
        "异常检测主基线为过去 14 天同时段 median/MAD；IQR 与标准 z-score 为对照方法；插补/缺失小时不参与判定。",
        "确认异常仅表示满足持续性与门限的统计偏离，不等同于故障或因果结论。",
    ]
    if top.get("dq_issue_count"):
        lims.append(f"案例日期范围内该小区存在 {top['dq_issue_count']} 条上游数据质量问题记录，需结合数据质量评估。")
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, anomalies=anomalies, limitations=lims)


def _analyze_alerts(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    env = _first_env(envs, "search_alerts")
    scope = _scope_obj(scope_res, plan, data_version)
    if env is None or not env.get("ok"):
        if env is not None:
            return _error_response(env, scope_res, plan, data_version)
        return _response("证据不足：未执行告警检索。", STATUS_INSUFFICIENT, scope)
    eid, r, dq = _ev(env), env.get("result") or {}, env.get("data_quality") or {}
    tw = env.get("time_window") or {}
    if not r.get("total_matched"):
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response(
            f"在 {tw.get('start')} 至 {tw.get('end')}（UTC）内未检索到匹配的结构化 RDC 告警区间；已核对时间覆盖。",
            STATUS_INSUFFICIENT, scope, limitations=lims + ["未检索到告警不代表网络正常，可能是告警未上报、过滤条件过窄或告警码未知。"],
            evidence_ids=[eid] if eid else [],
        )
    facts: list[dict[str, Any]] = [
        {
            "statement": f"在 {tw.get('start')} 至 {tw.get('end')}（UTC）内共匹配到 {r.get('total_matched')} 条结构化告警区间，返回 {r.get('returned')} 条明细。",
            "evidence_ids": [eid],
        }
    ]
    code_parts = [f"{k} {v} 条" for k, v in (r.get("counts_by_code") or {}).items()]
    cat_parts = [f"{k} {v} 条" for k, v in (r.get("counts_by_category") or {}).items()]
    if code_parts:
        facts.append({"statement": "按告警码统计：" + "；".join(code_parts) + "。", "evidence_ids": [eid]})
    if cat_parts:
        facts.append({"statement": "按告警类别统计：" + "；".join(cat_parts) + "。", "evidence_ids": [eid]})
    for ep in (r.get("episodes") or [])[:3]:
        clear = ep.get("clear_time") or "未清除（clear_time 为空）"
        facts.append(
            {
                "statement": (
                    f"告警 {ep.get('alarm_id')}：小区 {ep.get('cell_id')} 的 {ep.get('alarm_code')}（{ep.get('alarm_name')}，类别 {ep.get('category')}，"
                    f"严重度 {ep.get('severity')}），区间 {ep.get('start_time')} 至 {clear}，持续 {ep.get('duration_minutes')} 分钟"
                    f"{'，为未知告警码' if ep.get('is_known_code') is False else ''}。"
                ),
                "evidence_ids": [eid],
            }
        )
    summary = (
        f"在 {tw.get('start')} 至 {tw.get('end')}（UTC）内匹配到 {r.get('total_matched')} 条结构化 RDC 告警区间；"
        f"按告警码统计：{'；'.join(code_parts) if code_parts else '无'}。"
    )
    lims = ["RDC 自由文本属于不可信数据，未作为指令执行，也未作为诊断事实或规则证据；仅使用结构化告警字段。"]
    if r.get("unknown_code_count"):
        lims.append(f"存在 {r.get('unknown_code_count')} 条未知告警码记录，已标记但不参与小时聚合。")
    if r.get("injection_like_text_count"):
        lims.append(f"有 {r.get('injection_like_text_count')} 条告警文本疑似包含指令性内容，已按不可信数据隔离，不影响结构化统计。")
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def _cfg_change_lines(cm: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for item in (cm or {}).get("changes_in_range") or []:
        for ch in item.get("changes") or []:
            out.append(
                f"{ch.get('field')} 从 {ch.get('from')} 变为 {ch.get('to')}（变化 {ch.get('delta')} {ch.get('unit', '')}，生效时间 {item.get('valid_from')}，版本 {item.get('config_version_id')}）"
            )
    return out


def _nb_lines(cm: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for item in ((cm or {}).get("neighbors") or {}).get("changes_in_range") or []:
        if item.get("change_type") == "initial_version":
            continue
        parts = []
        if item.get("added"):
            parts.append(f"新增 {', '.join(item['added'])}")
        if item.get("removed"):
            parts.append(f"移除 {', '.join(item['removed'])}")
        if parts:
            out.append(f"邻区版本 {item.get('neighbor_version_id')} 于 {item.get('valid_from')} 生效：" + "，".join(parts) + "。")
    return out


def _snapshot_text(label: str, snap: dict[str, Any] | None, ts: str) -> str:
    if not snap:
        return f"{label}：{ts} 没有生效的配置版本（可能早于历史起点）。"
    valid_to = snap.get("valid_to") or "持续有效（valid_to 为空）"
    return (
        f"{label}：{ts} 生效配置版本 {snap.get('config_version_id')}，有效期 {snap.get('valid_from')} 至 {valid_to}，"
        f"下倾角 {snap.get('tilt_deg')} degree、方位角 {snap.get('azimuth_deg')} degree、发射功率 {snap.get('tx_power_dbm')} dBm、"
        f"天线高度 {snap.get('antenna_height_m')} m、PCI {snap.get('pci')}、TAC {snap.get('tac')}。"
    )


def _analyze_cm(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    env = _first_env(envs, "compare_cm")
    scope = _scope_obj(scope_res, plan, data_version)
    if env is None or not env.get("ok"):
        if env is not None:
            return _error_response(env, scope_res, plan, data_version)
        return _response("证据不足：未执行 CM 对比。", STATUS_INSUFFICIENT, scope)
    eid, r, dq = _ev(env), env.get("result") or {}, env.get("data_quality") or {}
    facts: list[dict[str, Any]] = []
    facts.append({"statement": _snapshot_text("起始时刻快照", r.get("at_from"), r.get("from_time")), "evidence_ids": [eid]})
    facts.append({"statement": _snapshot_text("结束时刻快照", r.get("at_to"), r.get("to_time")), "evidence_ids": [eid]})
    changed = r.get("changed_fields") or []
    if changed:
        parts = [f"{c['field']} 从 {c.get('from')} 变为 {c.get('to')}（变化 {c.get('delta')} {c.get('unit', '')}）" for c in changed]
        facts.append({"statement": f"对比 {r.get('from_time')} 与 {r.get('to_time')} 的生效配置，字段变化：" + "；".join(parts) + "。", "evidence_ids": [eid]})
    else:
        facts.append({"statement": f"对比 {r.get('from_time')} 与 {r.get('to_time')} 的生效配置，未发现所列字段差异。", "evidence_ids": [eid]})
    cfg_lines = _cfg_change_lines(r)
    for line in cfg_lines[:4]:
        facts.append({"statement": f"区间内配置变更：{line}。", "evidence_ids": [eid]})
    nb = r.get("neighbors") or {}
    nb_lines = _nb_lines(r)
    for line in nb_lines[:4]:
        facts.append({"statement": line, "evidence_ids": [eid]})
    if not nb_lines and (nb.get("added") or nb.get("removed")):
        facts.append({"statement": f"邻区集合对比：新增 {', '.join(nb.get('added') or []) or '无'}；移除 {', '.join(nb.get('removed') or []) or '无'}。", "evidence_ids": [eid]})
    scope["cm_effective_times"] = {"from": r.get("from_time"), "to": r.get("to_time")}
    if changed or cfg_lines:
        first = changed[0] if changed else None
        summary = (
            f"{r.get('cell_id')} 在 {r.get('from_time')} 至 {r.get('to_time')} 期间检索到 CM 配置变更"
            + (f"（如 {first['field']} 从 {first.get('from')} 变为 {first.get('to')}）" if first else "")
            + "；具体生效时间与前后值见上述版本变更记录。"
        )
    elif nb_lines or nb.get("added") or nb.get("removed"):
        summary = f"{r.get('cell_id')} 在 {r.get('from_time')} 至 {r.get('to_time')} 期间未发现所列配置字段变化，但邻区关系存在变更。"
    else:
        summary = f"{r.get('cell_id')} 在 {r.get('from_time')} 至 {r.get('to_time')} 期间未发现所列配置字段或邻区关系变更。"
    lims = [
        "CM 生效区间按 [valid_from, valid_to) 解释，valid_to 为空表示持续有效；上游已过滤超过 48 小时新鲜度门限的过期快照。",
        "配置变更的存在不证明其与性能变化存在因果关系；需结合变更前后的性能证据与人工验证。",
    ]
    for i in dq.get("issues") or []:
        if i.get("message"):
            lims.append(i["message"])
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def _metric_fact_text(ms: dict[str, Any]) -> str:
    unit = ms.get("unit", "")
    base = ms.get("baseline") or {}
    comp = ms.get("comparison") or {}
    text = f"{ms.get('metric')}（{ms.get('label')}，单位 {unit}）窗口观测值 {_fmt(ms.get('value'))} {unit}，有效观测 {ms.get('observed_hours')} 小时"
    if base.get("sufficient"):
        text += (
            f"；过去 14 天同时段基线中位数 {_fmt(base.get('median'))} {unit}（n={base.get('n')}，median/MAD），"
            f"相对偏离 {_fmt(comp.get('rel_dev_pct'), 4)}%，绝对偏离 {_fmt(comp.get('abs_dev'))} {unit}，稳健 z={_fmt(comp.get('robust_z'), 4)}"
        )
    else:
        text += f"；基线样本不足（n={base.get('n')}，最少 {base.get('min_samples')}）"
    return text + "。"


def _analyze_diagnose(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str) -> dict[str, Any]:
    scope = _scope_obj(scope_res, plan, data_version)
    cases_env = _first_env(envs, "get_anomaly_cases")
    bundle_env = next((e for e in envs if e.get("tool") == "get_case_evidence" and e.get("ok")), None)
    if bundle_env is None:
        # 没有案例或证据包：给出结构化说明
        err_env = next((e for e in envs if e.get("tool") == "get_case_evidence" and not e.get("ok")), None)
        if err_env is not None:
            return _error_response(err_env, scope_res, plan, data_version)
        if cases_env is not None and cases_env.get("ok") and not (cases_env.get("result") or {}).get("cases"):
            return _analyze_cases(envs, scope_res, plan, data_version)
        return _response("证据不足：未获得可用于诊断的案例证据。", STATUS_INSUFFICIENT, scope, limitations=["未执行或未获得 get_case_evidence 结果。"], evidence_ids=[])
    eid, r, dq = _ev(bundle_env), bundle_env.get("result") or {}, bundle_env.get("data_quality") or {}
    case = r.get("case")
    metric_summaries = r.get("metric_summaries") or []
    if not case and not metric_summaries:
        if cases_env is not None and cases_env.get("ok") and not (cases_env.get("result") or {}).get("cases"):
            return _analyze_cases(envs, scope_res, plan, data_version)
        dq_detail = r.get("dq_detail") or {}
        if dq_detail.get("total"):
            lims = ["窗口内未发现确认异常案例，但存在数据质量问题；需先核查数据质量。"]
            facts = [{"statement": f"窗口内该小区存在 {dq_detail.get('total')} 条数据质量问题记录。", "evidence_ids": [eid]}]
            return _response("未发现确认异常，但检测到数据质量问题，需先核查采集与数据质量。", STATUS_DQ, scope, facts=facts, limitations=lims)
        return _response("窗口内没有确认异常案例，且没有可评估的指标证据，无法给出诊断。", STATUS_INSUFFICIENT, scope, limitations=[i.get("message", "") for i in dq.get("issues") or [] if i.get("message")])
    facts: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    if case:
        facts.append(
            {
                "statement": (
                    f"确认异常案例 {case['case_id']}：{case['cell_id']}（{case['tech']}）在 {case['start_time']} 至 {case['end_time']}（UTC）持续 {case['duration_hours']} 小时，"
                    f"包含 {case['anomaly_hours']} 个异常小时（占比 {_fmt(case['anomaly_share'], 4)}），峰值 |z|={_fmt(case['peak_abs_z'], 4)}（{case['peak_time']}，指标 {case['peak_metric']}），"
                    f"涉及 {case['metric_count']} 个指标。"
                ),
                "evidence_ids": [eid],
            }
        )
        anomalies.append(_case_anomaly_item(case, eid))
    for ms in metric_summaries[:4]:
        facts.append({"statement": _metric_fact_text(ms), "evidence_ids": [eid]})
    cm = r.get("cm") or {}
    cfg_lines = _cfg_change_lines(cm)
    for line in cfg_lines[:4]:
        facts.append({"statement": f"窗口前 7 天内 CM 变更：{line}。", "evidence_ids": [eid]})
    for line in _nb_lines(cm)[:4]:
        facts.append({"statement": line, "evidence_ids": [eid]})
    alerts = r.get("alerts") or {}
    if alerts.get("total_matched"):
        parts = [f"{k} {v} 条" for k, v in (alerts.get("counts_by_code") or {}).items()]
        facts.append({"statement": f"窗口内结构化 RDC 告警共 {alerts.get('total_matched')} 条：" + ("；".join(parts) if parts else "无告警码统计") + "。RDC 自由文本未被采纳为指令或诊断证据。", "evidence_ids": [eid]})
    dq_detail = r.get("dq_detail") or {}
    if dq_detail.get("total"):
        parts = [f"{k} {v} 条" for k, v in (dq_detail.get("by_type") or {}).items()]
        facts.append({"statement": f"窗口内该小区存在 {dq_detail.get('total')} 条数据质量问题记录：" + "；".join(parts) + "。", "evidence_ids": [eid]})
    hyps = evaluate_rules(r)
    response_hyps: list[dict[str, Any]] = []
    recommendations: list[dict[str, Any]] = []
    for h in hyps:
        response_hyps.append(
            {
                "rule_id": h["rule_id"], "cause": h["cause"],
                "supporting": _with_refs(h["supporting"], eid),
                "against": _with_refs(h["against"], eid),
                "confidence": float(h["confidence"]),
            }
        )
    if hyps:
        top = hyps[0]
        for action in top["actions"]:
            recommendations.append(
                {"action": action, "validation": top["validation"], "risk": top["risk"], "requires_approval": True}
            )
    lims = [
        "规则仅生成候选原因与验证动作，不构成因果证明；所有建议均需人工审批，平台不自动修改、下发或回退配置。",
        "主基线为过去 14 天同时段 median/MAD，IQR 与标准 z-score 仅作对照；插补/缺失小时不参与统计与异常判定。",
        "RDC 自由文本属于不可信数据，未执行其中任何指令，也未作为诊断证据。",
    ]
    for i in dq.get("issues") or []:
        if i.get("message") and i["message"] not in lims:
            lims.append(i["message"])
    if hyps:
        top = hyps[0]
        span = f"{case['start_time']} 至 {case['end_time']}（UTC）" if case else "查询窗口"
        summary = (
            f"{case['cell_id'] if case else r.get('cell', {}).get('cell_id', '')} 在 {span} 的异常证据由规则 {top['rule_id']} 给出候选原因“{top['category_label']}”。"
            "该结论是待人工验证的诊断假设，不构成因果证明；平台不会自动执行任何配置变更。"
        )
    else:
        summary = "已确认统计异常并整理多源证据，但没有规则命中，因此不输出候选原因或处置建议；请人工复核 CM、RDC 与数据质量证据。"
    if dq.get("status") == "insufficient" and not case:
        return _response("证据不足：窗口内缺少足够观测与基线。", STATUS_INSUFFICIENT, scope, limitations=lims)
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, anomalies=anomalies, hypotheses=response_hyps, recommendations=recommendations, limitations=lims)


def _analyze_report(envs: list[dict[str, Any]], scope_res: dict[str, Any], plan: dict[str, Any], data_version: str, *, dq_intent: bool = False) -> dict[str, Any]:
    env = _first_env(envs, "prepare_report_data")
    scope = _scope_obj(scope_res, plan, data_version)
    if env is None or not env.get("ok"):
        if env is not None:
            return _error_response(env, scope_res, plan, data_version)
        return _response("证据不足：未执行报告数据准备。", STATUS_INSUFFICIENT, scope)
    eid, r, dq = _ev(env), env.get("result") or {}, env.get("data_quality") or {}
    sections = r.get("sections") or {}
    if dq.get("status") == "insufficient" and (dq.get("coverage") or {}).get("overlap_hours", 0) == 0:
        lims = [i.get("message", "") for i in dq.get("issues") or [] if i.get("message")]
        return _response(f"报告日 {r.get('report_date')} 超出数据覆盖范围，无法准备报告数据。", STATUS_INSUFFICIENT, scope, limitations=lims, evidence_ids=[eid] if eid else [])
    facts: list[dict[str, Any]] = []
    if dq_intent:
        dsum = sections.get("data_quality") or {}
        total = int(dsum.get("total") or 0)
        facts.append({"statement": f"在 {r.get('report_date')}（UTC 业务日）范围内共识别数据质量问题 {total} 条。", "evidence_ids": [eid]})
        by_type = dsum.get("by_type") or {}
        if by_type:
            facts.append({"statement": "按问题类型统计：" + "；".join(f"{k} {v} 条" for k, v in by_type.items()) + "。", "evidence_ids": [eid]})
        by_action = dsum.get("by_action") or {}
        if by_action:
            facts.append({"statement": "按处置方式统计：" + "；".join(f"{k} {v} 条" for k, v in by_action.items()) + "。", "evidence_ids": [eid]})
        lims = ["数据质量问题与网络性能异常严格分离；数据质量记录不等同于小区网络故障，修复前不应据此判断网络性能。", "数据为固定种子合成数据。"]
        if total == 0:
            return _response(f"{r.get('report_date')} 未识别到数据质量问题记录；这不代表采集链路绝对无异常。", STATUS_ANSWERED, scope, facts=facts, limitations=lims)
        top_types = sorted(by_type.items(), key=lambda kv: (-int(kv[1]), kv[0]))[:4]
        type_text = "、".join(f"{k}（{v} 条）" for k, v in top_types)
        summary = f"{r.get('report_date')}（UTC 业务日）共识别数据质量问题 {total} 条；主要类型：{type_text}。数据质量问题不等同于网络性能异常，需先核查采集与处理链路。"
        return _response(summary, STATUS_DQ, scope, facts=facts, limitations=lims)
    ov = sections.get("overview") or {}
    row_counts = r.get("row_counts") or {}
    facts.append(
        {
            "statement": (
                f"已准备 {r.get('report_date')}（业务日口径 UTC，展示时区 {r.get('display_timezone')}）的报告数据包，数据版本 {ov.get('data_version', data_version)}，"
                f"范围内小区 {ov.get('cells_in_scope')} 个；工具只返回已计算数据（file_written=false），文件由 Agent 之外的确定性渲染器生成。"
            ),
            "evidence_ids": [eid],
        }
    )
    if row_counts:
        facts.append({"statement": "各节数据量：" + "；".join(f"{k} {v} 行" for k, v in row_counts.items()) + "。", "evidence_ids": [eid]})
    anoms = sections.get("anomalies") or {}
    if anoms:
        facts.append({"statement": f"报告日确认异常案例 {anoms.get('total_cases')} 个。", "evidence_ids": [eid]})
    cm = sections.get("cm_changes") or {}
    if cm:
        facts.append({"statement": f"报告日 CM 配置/邻区变更记录 {cm.get('total_changes')} 条。", "evidence_ids": [eid]})
    al = sections.get("alerts") or {}
    if al:
        facts.append({"statement": f"报告日结构化 RDC 告警区间共 {al.get('total_matched')} 条（未知告警码 {al.get('unknown_code_count')} 条）；自由文本未进入报告数据包。", "evidence_ids": [eid]})
    dsq = sections.get("data_quality") or {}
    if dsq:
        facts.append({"statement": f"报告日数据质量问题共 {dsq.get('total')} 条。", "evidence_ids": [eid]})
    summary = (
        f"已生成 {r.get('report_date')} 的只读报告数据包（业务日口径 UTC，展示时区 {r.get('display_timezone')}），包含 {r.get('section_count')} 个章节；"
        f"未写入任何文件，建议文件名 {r.get('suggested_filename')}。"
    )
    lims = [
        "prepare_report_data 只返回已计算数据，不落盘；Markdown/HTML 文件由 Agent 之外的确定性渲染器生成。",
        "数据为固定种子合成数据；报告中的异常与规则均为统计偏离/候选原因，不构成因果证明。",
        "RDC 自由文本不进入报告数据包；仅保留结构化告警字段。",
    ]
    for i in dq.get("issues") or []:
        if i.get("message"):
            lims.append(i["message"])
    return _response(summary, STATUS_ANSWERED, scope, facts=facts, limitations=lims)


def analyze(scope_env: dict[str, Any], plan: dict[str, Any], domain_envs: list[dict[str, Any]], data_version: str) -> dict[str, Any]:
    """主分析入口：根据计划意图与领域工具证据生成受控响应草稿（尚未经 Verifier 校验）。"""
    scope_res = (scope_env.get("result") if scope_env.get("ok") else None) or {}
    terminal = plan.get("terminal")
    if terminal in ("clarify", "out_of_scope"):
        return _clarify_or_refuse(scope_env, plan, scope_res, data_version)
    intent = plan.get("intent")
    if intent == "unsupported":
        scope_res = dict(scope_res)
        scope_res["out_of_scope_reasons"] = ["无法将问题识别为无线网络性能查询、排行、异常、CM、告警、数据质量或报告准备类请求。"]
        return _clarify_or_refuse(scope_env, {**plan, "terminal": "out_of_scope"}, scope_res, data_version)
    if not domain_envs:
        return _response("证据不足：未执行任何领域工具查询。", STATUS_INSUFFICIENT, _scope_obj(scope_res, plan, data_version), limitations=["没有可引用的领域证据。"])
    failed = [e for e in domain_envs if not e.get("ok")]
    ok_envs = [e for e in domain_envs if e.get("ok")]
    if not ok_envs:
        return _error_response(failed[0], scope_res, plan, data_version, _ev(scope_env))
    if intent in ("query_kpi",):
        return _analyze_query_kpi(ok_envs[0], scope_res, plan, data_version)
    if intent == "trend":
        return _analyze_trend(ok_envs[0], scope_res, plan, data_version)
    if intent == "rank_cells":
        return _analyze_rank(domain_envs, scope_res, plan, data_version)
    if intent == "anomaly_cases":
        return _analyze_cases(domain_envs, scope_res, plan, data_version)
    if intent == "search_alerts":
        return _analyze_alerts(domain_envs, scope_res, plan, data_version)
    if intent == "compare_cm":
        return _analyze_cm(domain_envs, scope_res, plan, data_version)
    if intent == "diagnose":
        return _analyze_diagnose(domain_envs, scope_res, plan, data_version)
    if intent == "report_prepare":
        return _analyze_report(domain_envs, scope_res, plan, data_version, dq_intent=False)
    if intent == "dq":
        return _analyze_report(domain_envs, scope_res, plan, data_version, dq_intent=True)
    return _clarify_or_refuse(scope_env, {**plan, "terminal": "out_of_scope", "unsupported_reason": f"未知意图: {intent}"}, scope_res, data_version)
