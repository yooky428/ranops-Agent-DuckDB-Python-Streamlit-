"""确定性候选原因规则：只提出诊断假设与验证动作，不证明因果、不执行变更。

每条假设包含：规则 ID、候选原因、支持证据、反证/缺失证据、置信度；限制统一写入顶层 limitations。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

RULE_TO_CATEGORY = {
    "R-OUT-001": "outage",
    "R-CONG-001": "congestion",
    "R-INTF-001": "interference",
    "R-COV-001": "weak_coverage",
    "R-NBR-001": "neighbor_issue",
    "R-CFG-001": "config_regression",
}
CATEGORY_LABELS = {
    "outage": "小区退服", "congestion": "容量拥塞", "interference": "干扰", "weak_coverage": "弱覆盖",
    "neighbor_issue": "邻区问题", "config_regression": "配置回归",
}


@dataclass(frozen=True)
class RuleDef:
    rule_id: str
    category: str
    category_label: str
    priority: int
    name: str
    cause: str
    base_confidence: float
    max_confidence: float
    actions: tuple[str, ...]
    validation: str
    risk: str


RULES: dict[str, RuleDef] = {
    "R-OUT-001": RuleDef(
        rule_id="R-OUT-001", category="outage", category_label="小区退服", priority=100,
        name="小区退服 / 业务中断",
        cause="候选原因（待验证）：小区可能发生退服或业务中断，可能与传输链路、硬件故障、停电或割接操作有关。",
        base_confidence=0.72, max_confidence=0.95,
        actions=(
            "人工核查 RDC 结构化告警、传输链路、硬件状态与站址供电，确认退服原因并按运维流程派单。",
            "处置前不得自动下发参数变更；恢复后复核可用率、接入成功率、流量与用户数是否回到基线。",
        ),
        validation="处置后连续观察 3 个完整小时：可用率恢复至 0.99 以上、接入成功率回到基线附近、流量恢复至基线 80% 以上。",
        risk="涉及现场上站、传输与硬件处置，需人工审批并按变更流程执行；平台不自动执行，回滚按现场变更流程处理。",
    ),
    "R-CONG-001": RuleDef(
        rule_id="R-CONG-001", category="congestion", category_label="容量拥塞", priority=85,
        name="资源高负荷 / 容量拥塞",
        cause="候选原因（待验证）：业务量增长或突发话务可能造成无线资源拥塞，进而伴随吞吐量下降与接入/保持性能劣化。",
        base_confidence=0.68, max_confidence=0.95,
        actions=(
            "核查忙时话务分布与相邻小区负荷，评估负载均衡、扩容或参数优化方案。",
            "由优化工程师人工评审后按变更流程执行；平台不自动修改配置。",
        ),
        validation="优化后连续观察 3 天忙时：资源利用率 P75 低于 0.75 或较基线回落，吞吐量与接入成功率恢复至基线附近。",
        risk="负载均衡/扩容/参数调整影响服务小区及同频邻区，需人工审批与变更窗口；回滚按变更预案执行。",
    ),
    "R-INTF-001": RuleDef(
        rule_id="R-INTF-001", category="interference", category_label="干扰", priority=75,
        name="上行干扰 / 质量劣化",
        cause="候选原因（待验证）：外部干扰源、越区覆盖或同频干扰可能使噪声电平抬升并导致信号质量下降。",
        base_confidence=0.70, max_confidence=0.95,
        actions=(
            "人工排查干扰源与频谱使用情况，结合扫频或干扰排查工单定位。",
            "评估天线下倾角、方位角或频率复用方案，由工程师评审后按变更流程执行。",
        ),
        validation="处置后连续观察 24 小时：干扰电平相对基线回落至 3 dB 以内，信号质量与掉话率恢复至基线附近。",
        risk="天馈/频率类调整会影响覆盖与邻区，需人工审批；调整前应记录原参数作为回滚基线。",
    ),
    "R-COV-001": RuleDef(
        rule_id="R-COV-001", category="weak_coverage", category_label="弱覆盖", priority=65,
        name="弱覆盖 / 覆盖收缩",
        cause="候选原因（待验证）：天馈参数变化、站址遮挡、发射功率不足或建设空洞可能造成覆盖电平下降。",
        base_confidence=0.64, max_confidence=0.90,
        actions=(
            "人工核查覆盖电平趋势、天馈状态与周边站点变化，结合路测或 MR 数据确认覆盖空洞。",
            "评估天线方位/下倾角或功率调整方案，由工程师评审后按变更流程执行。",
        ),
        validation="处置后连续观察 24 小时：覆盖电平相对基线回升至 3 dB 以内，吞吐量与接入成功率恢复至基线附近。",
        risk="天馈与功率调整可能改变覆盖边界并影响邻区，需人工审批与路测复验；平台不自动执行变更。",
    ),
    "R-NBR-001": RuleDef(
        rule_id="R-NBR-001", category="neighbor_issue", category_label="邻区问题", priority=80,
        name="邻区关系缺失 / 切换劣化",
        cause="候选原因（待验证）：邻区关系缺失或配置不一致可能造成切换成功率下降、掉话率上升。",
        base_confidence=0.74, max_confidence=0.92,
        actions=(
            "核对 CM 邻区历史与变更工单，确认被删除/缺失的邻区关系。",
            "由优化工程师人工评审补配邻区方案，并按变更流程执行；平台不自动修改邻区。",
        ),
        validation="补配邻区后连续观察 24 小时：切换成功率恢复至基线附近，掉话率相对基线回落。",
        risk="邻区增删会影响切换与移动性，需人工审批与邻区一致性检查；保留原邻区列表用于回滚。",
    ),
    "R-CFG-001": RuleDef(
        rule_id="R-CFG-001", category="config_regression", category_label="配置回归", priority=95,
        name="配置变更后性能回归",
        cause="候选原因（待验证）：近期 CM 配置变更（如下倾角增大、发射功率降低或方位角变化）可能与覆盖/吞吐劣化存在时间吻合的配置回归。",
        base_confidence=0.78, max_confidence=0.96,
        actions=(
            "复核近期 CM 变更工单、变更窗口与影响范围，核对配置变更是否为预期变更。",
            "由变更评审人评估回退或参数修正方案；平台不自动回退或修改配置。",
        ),
        validation="若按变更流程回退或修正参数，回退后连续观察 24 小时：覆盖电平相对基线回升至 3 dB 以内，吞吐量与接入成功率恢复至基线附近。",
        risk="回退配置同样属于网络变更，需人工审批与变更窗口；应先留存当前配置与回滚方案，避免二次影响。",
    ),
}


def rule_catalog() -> list[dict[str, Any]]:
    return [asdict(r) for r in RULES.values()]


def _fmt(x: Any, nd: int = 4) -> str:
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return str(x)


def _metric(m: dict[str, dict[str, Any]], name: str) -> dict[str, Any] | None:
    return m.get(name)


def _summary(ms: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    if not ms:
        return None
    comp = ms.get("comparison") or {}
    base = ms.get("baseline") or {}
    value = ms.get("value")
    return {
        "metric": name, "value": value, "unit": ms.get("unit", ""), "label": ms.get("label", name),
        "baseline": base.get("median"), "baseline_n": base.get("n"), "baseline_sufficient": base.get("sufficient"),
        "baseline_method": base.get("method", "median_mad_14d_same_period"),
        "abs_dev": comp.get("abs_dev"), "rel_dev": comp.get("rel_dev"), "rel_dev_pct": comp.get("rel_dev_pct"),
        "robust_z": comp.get("robust_z"),
    }


def _val(ms: dict[str, Any] | None) -> float | None:
    if not ms or ms.get("value") is None:
        return None
    try:
        return float(ms["value"])
    except (TypeError, ValueError):
        return None


def _rel(ms: dict[str, Any] | None) -> float | None:
    if not ms:
        return None
    c = ms.get("comparison") or {}
    try:
        return float(c["rel_dev"]) if c.get("rel_dev") is not None else None
    except (TypeError, ValueError):
        return None


def _absd(ms: dict[str, Any] | None) -> float | None:
    if not ms:
        return None
    c = ms.get("comparison") or {}
    try:
        return float(c["abs_dev"]) if c.get("abs_dev") is not None else None
    except (TypeError, ValueError):
        return None


def _stmt_metric(ms: dict[str, Any] | None, metric: str) -> str:
    s = _summary(ms, metric)
    if s and s["value"] is not None:
        return (
            f"{metric} 窗口观测值 {_fmt(s['value'])} {s['unit']}；过去 14 天同时段基线中位数 {_fmt(s['baseline'])} {s['unit']}"
            f"（n={s['baseline_n']}，median/MAD）；绝对偏离 {_fmt(s['abs_dev'])} {s['unit']}，相对偏离 {_fmt(s['rel_dev_pct'], 2)}%，"
            f"稳健 z={_fmt(s['robust_z'], 2)}。"
        )
    return f"{metric} 窗口观测值缺失或基线样本不足。"


def _cfg_changes(cm: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not cm:
        return []
    out: list[dict[str, Any]] = []
    for item in cm.get("changes_in_range") or []:
        for ch in item.get("changes") or []:
            out.append({"valid_from": item.get("valid_from"), **ch})
    return out


def _neighbor_changes(cm: dict[str, Any] | None) -> dict[str, Any]:
    if not cm:
        return {"removed": [], "added": [], "events": []}
    nb = cm.get("neighbors") or {}
    removed: set[str] = set(nb.get("removed") or [])
    added: set[str] = set(nb.get("added") or [])
    events = []
    for item in nb.get("changes_in_range") or []:
        if item.get("change_type") == "initial_version":
            continue
        removed.update(item.get("removed") or [])
        added.update(item.get("added") or [])
        events.append(item)
    return {"removed": sorted(removed), "added": sorted(added), "events": events}


def _alert_hit(result: dict[str, Any], code: str | None = None, category: str | None = None) -> int:
    alerts = result.get("alerts") or {}
    if code and code in (alerts.get("counts_by_code") or {}):
        return int(alerts["counts_by_code"][code])
    if category and category in (alerts.get("counts_by_category") or {}):
        return int(alerts["counts_by_category"][category])
    return 0


def _conf(base: float, bonus: float, cap: float) -> float:
    return round(min(cap, base + bonus), 2)


def evaluate_rules(result: dict[str, Any]) -> list[dict[str, Any]]:
    """根据 get_case_evidence 的结果生成候选原因（按置信度排序）。"""
    ms_list = result.get("metric_summaries") or []
    m: dict[str, dict[str, Any]] = {str(x["metric"]): x for x in ms_list if x.get("metric")}
    cm = result.get("cm")
    cfg = _cfg_changes(cm)
    nb = _neighbor_changes(cm)
    hyps: list[dict[str, Any]] = []

    def add(rule_id: str, supporting: list[str], against: list[str], bonus: float = 0.0) -> None:
        rd = RULES[rule_id]
        against_all = list(against)
        if not any("不能证明因果" in a or "不构成因果" in a for a in against_all):
            against_all.append("仅基于统计偏离、时间重合与规则门限的关联，不能证明因果；需人工核查与变更验证。")
        hyps.append(
            {
                "rule_id": rd.rule_id, "category": rd.category, "category_label": rd.category_label,
                "priority": rd.priority, "cause": rd.cause, "supporting": supporting, "against": against_all,
                "confidence": _conf(rd.base_confidence, bonus, rd.max_confidence),
                "actions": list(rd.actions), "validation": rd.validation, "risk": rd.risk, "name": rd.name,
            }
        )

    avail, access, ho = m.get("availability_rate"), m.get("access_success_rate"), m.get("ho_success_rate")
    drop, thpt, users = m.get("drop_rate"), m.get("dl_thpt_kbps"), m.get("active_users")
    res, intf, qual, cov = m.get("resource_utilization_rate"), m.get("interference_dbm"), m.get("quality_db"), m.get("coverage_dbm")
    traffic = m.get("dl_traffic_mb")

    # R-OUT-001
    if _val(avail) is not None and _val(access) is not None and _val(avail) < 0.80 and _val(access) < 0.70:
        bonus = 0.0
        sup = [_stmt_metric(avail, "availability_rate"), _stmt_metric(access, "access_success_rate")]
        outage_alerts = _alert_hit(result, category="outage") + _alert_hit(result, code="RDC-1001")
        if outage_alerts:
            bonus += 0.12
            sup.append(f"窗口内结构化告警显示退服类告警 {outage_alerts} 条。")
        if thpt and _rel(thpt) is not None and _rel(thpt) <= -0.7:
            bonus += 0.05
            sup.append(_stmt_metric(thpt, "dl_thpt_kbps"))
        if users and _rel(users) is not None and _rel(users) <= -0.7:
            bonus += 0.03
            sup.append(_stmt_metric(users, "active_users"))
        against = []
        if not outage_alerts:
            against.append("缺失证据：窗口内未检索到结构化退服告警（RDC-1001/outage）；需核查告警采集是否完整。")
        add("R-OUT-001", sup, against, bonus)

    # R-CONG-001
    if res and _val(res) is not None and _val(res) >= 0.55:
        rel_res = _rel(res)
        rz = (res.get("comparison") or {}).get("robust_z")
        high_ok = (rel_res is not None and rel_res >= 0.30) or (rz is not None and rz >= 4.0)
        if high_ok:
            thpt_drop = bool(thpt and _rel(thpt) is not None and _rel(thpt) <= -0.12)
            users_up = bool(users and _rel(users) is not None and _rel(users) >= 0.15)
            avail_ok = _val(avail) is None or _val(avail) >= 0.90
            if (thpt_drop or users_up) and avail_ok:
                bonus = 0.0
                sup = [_stmt_metric(res, "resource_utilization_rate")]
                if thpt_drop:
                    bonus += 0.07
                    sup.append(_stmt_metric(thpt, "dl_thpt_kbps"))
                if users_up:
                    bonus += 0.06
                    sup.append(_stmt_metric(users, "active_users"))
                cong_alert = _alert_hit(result, code="RDC-1006") + _alert_hit(result, category="congestion")
                if cong_alert:
                    bonus += 0.05
                    sup.append(f"窗口内结构化告警显示拥塞类告警 {cong_alert} 条。")
                against = []
                if not thpt_drop:
                    against.append("缺失证据：未观察到下行吞吐量相对基线下降 12% 以上。")
                if not users_up:
                    against.append("缺失证据：未观察到 Active 用户数相对基线上升 15% 以上。")
                if not cong_alert:
                    against.append("缺失证据：未检索到结构化拥塞告警（RDC-1006）。")
                if avail and _val(avail) is not None and _val(avail) < 0.90:
                    against.append(f"反证：可用率为 {_fmt(_val(avail))}，低于容量拥塞规则要求的 0.90。")
                add("R-CONG-001", sup, against, bonus)

    # R-INTF-001
    if intf and qual and _absd(intf) is not None and _absd(qual) is not None and _absd(intf) >= 5.0 and _absd(qual) <= -2.5:
        if _val(avail) is None or _val(avail) >= 0.90:
            bonus = 0.0
            sup = [_stmt_metric(intf, "interference_dbm"), _stmt_metric(qual, "quality_db")]
            if drop and _absd(drop) is not None and _absd(drop) > 0.005:
                bonus += 0.05
                sup.append(_stmt_metric(drop, "drop_rate"))
            intf_alert = _alert_hit(result, code="RDC-1005") + _alert_hit(result, category="interference")
            if intf_alert:
                bonus += 0.06
                sup.append(f"窗口内结构化告警显示干扰类告警 {intf_alert} 条。")
            against = []
            if not intf_alert:
                against.append("缺失证据：未检索到结构化干扰告警（RDC-1005）。")
            add("R-INTF-001", sup, against, bonus)

    # R-COV-001
    if cov and _val(cov) is not None:
        abs_cov = _absd(cov)
        cov_low = (abs_cov is not None and abs_cov <= -5.0) or _val(cov) < -105.0
        thpt_drop = bool(thpt and _rel(thpt) is not None and _rel(thpt) <= -0.12)
        traffic_drop = bool(traffic and _rel(traffic) is not None and _rel(traffic) <= -0.10)
        access_drop = bool(access and _absd(access) is not None and _absd(access) <= -0.008)
        if cov_low and (thpt_drop or traffic_drop or access_drop) and (_val(avail) is None or _val(avail) >= 0.90):
            bonus = 0.0
            sup = [_stmt_metric(cov, "coverage_dbm")]
            for cond, msx, name in ((thpt_drop, thpt, "dl_thpt_kbps"), (traffic_drop, traffic, "dl_traffic_mb"), (access_drop, access, "access_success_rate")):
                if cond:
                    bonus += 0.03
                    sup.append(_stmt_metric(msx, name))
            against = []
            if cfg:
                against.append("反证/缺失证据：窗口前 7 天内存在 CM 配置变更，覆盖下降更可能需同时评估配置回归假设。")
            if _val(cov) is None or abs_cov is None or abs_cov > -5.0:
                against.append("缺失证据：覆盖相对基线下降未达到 5 dB。")
            add("R-COV-001", sup, against, bonus)

    # R-NBR-001
    if ho and _rel(ho) is not None and _rel(ho) <= -0.10 and nb["removed"]:
        drop_bad = bool(drop and ((_absd(drop) is not None and _absd(drop) >= 0.004) or (_rel(drop) is not None and _rel(drop) >= 0.5)))
        if drop_bad:
            bonus = 0.0
            sup = [_stmt_metric(ho, "ho_success_rate"), _stmt_metric(drop, "drop_rate")]
            ev_times = [e.get("valid_from") for e in nb["events"] if e.get("removed")]
            sup.append(f"CM 邻区历史显示被移除邻区 {', '.join(nb['removed'])}（生效时间 {', '.join(str(x) for x in ev_times) if ev_times else '见邻区变更记录'}）。")
            if _alert_hit(result, code="RDC-1004") + _alert_hit(result, category="neighbor_issue"):
                bonus += 0.08
                sup.append(f"窗口内检索到邻区类结构化告警 {_alert_hit(result, code='RDC-1004') + _alert_hit(result, category='neighbor_issue')} 条。")
            against = ["邻区移除与切换劣化的时间重合不能证明因果；需核对是否存在其他覆盖/干扰因素。"]
            add("R-NBR-001", sup, against, bonus)

    # R-CFG-001
    cfg_reg = [c for c in cfg if (
        (c.get("field") == "tilt_deg" and c.get("delta") is not None and float(c["delta"]) >= 2.0)
        or (c.get("field") == "tx_power_dbm" and c.get("delta") is not None and float(c["delta"]) <= -2.0)
        or (c.get("field") == "azimuth_deg" and c.get("delta") is not None and abs(float(c["delta"])) >= 15.0)
    )]
    if cfg_reg and cov and _val(cov) is not None:
        abs_cov = _absd(cov)
        cov_drop = abs_cov is not None and abs_cov <= -3.0
        thpt_drop = bool(thpt and _rel(thpt) is not None and _rel(thpt) <= -0.15)
        traffic_drop = bool(traffic and _rel(traffic) is not None and _rel(traffic) <= -0.12)
        access_drop = bool(access and _absd(access) is not None and _absd(access) <= -0.006)
        if (cov_drop or thpt_drop or traffic_drop or access_drop) and (_val(avail) is None or _val(avail) >= 0.90):
            bonus = 0.0
            sup = []
            cfg_texts = []
            for c in cfg_reg:
                cfg_texts.append(f"{c['field']} 从 {c.get('from')} 变为 {c.get('to')}（变化 {c.get('delta')} {c.get('unit', '')}，生效时间 {c.get('valid_from')}）")
            sup.append("近期 CM 变更：" + "；".join(cfg_texts) + "。")
            bonus += 0.06
            if cov_drop:
                bonus += 0.04
                sup.append(_stmt_metric(cov, "coverage_dbm"))
            if thpt_drop:
                bonus += 0.03
                sup.append(_stmt_metric(thpt, "dl_thpt_kbps"))
            if traffic_drop:
                sup.append(_stmt_metric(traffic, "dl_traffic_mb"))
            if access_drop:
                sup.append(_stmt_metric(access, "access_success_rate"))
            against = [
                "配置变更与性能劣化的时间吻合属于统计关联，不能证明因果；还需排除业务量变化、邻区变化与外部干扰。",
                "缺失证据：尚无变更前后受控对比或回退验证结果。",
            ]
            add("R-CFG-001", sup, against, bonus)

    hyps.sort(key=lambda h: (-float(h["confidence"]), -int(h["priority"]), h["rule_id"]))
    return hyps[:3]
