"""证据化规则引擎：事件统计 → 规则匹配 → 证据与建议（只读，不自动修改网络配置）。"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

import numpy as np
import pandas as pd

from ranops.storage.dictionary import DataDictionary

EVIDENCE_COLUMNS = [
    "evidence_id", "event_id", "rule_id", "cell_id", "tech", "ts_utc", "evidence_type", "metric",
    "summary", "details_json",
]
RECOMMENDATION_COLUMNS = [
    "recommendation_id", "event_id", "rule_id", "rule_version", "is_primary", "category", "category_label",
    "name", "cell_id", "tech", "start_ts", "end_ts", "duration_hours", "severity_score", "severity_level",
    "probable_cause", "recommended_actions_json", "verification_method", "confidence", "evidence_ids_json",
    "status", "auto_apply_allowed",
]

DQ_LABELS = {
    "duplicate": "重复记录",
    "missing": "缺失小时记录",
    "illegal_ratio": "非法比率",
    "illegal_value": "非法指标值",
    "unit_mixed": "吞吐量单位混用",
    "timestamp_misaligned": "时间戳错位",
    "timestamp_invalid": "非法时间戳",
    "schema_error": "Schema 错误",
    "stale_cm": "过期 CM 快照",
    "unknown_alarm_code": "未知告警码",
}
PARAM_LABELS = {
    "tilt_deg": "天线下倾角",
    "tx_power_dbm": "发射功率",
    "azimuth_deg": "天线方位角",
    "antenna_height_m": "天线挂高",
}
DEFAULT_CONFIG_THRESHOLDS = {
    "tilt_up_deg": 2.0,
    "power_down_db": 2.0,
    "azimuth_change_deg": 15.0,
}
RDC_EVIDENCE_MAP = {
    "outage": ("alarm_outage_cnt", "RDC-1001"),
    "congestion": ("alarm_congestion_cnt", "RDC-1006"),
    "interference": ("alarm_interference_cnt", "RDC-1005"),
    "neighbor_issue": ("alarm_neighbor_cnt", "RDC-1004"),
}


def _clean(obj: Any) -> Any:
    """递归转换为 JSON 安全类型。"""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return None if math.isnan(v) or math.isinf(v) else v
    if obj is pd.NA or obj is pd.NaT:
        return None
    return obj


def _f(x: Any, nd: int = 4) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


def _stats_id(event_id: str, rule_id: str, ev_type: str, metric: str, details: dict[str, Any]) -> str:
    key = "|".join(
        [event_id, rule_id, ev_type, metric, json.dumps(_clean(details), ensure_ascii=False, sort_keys=True)]
    )
    return "EV-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12].upper()


def _make_evidence(
    event_id: str, rule_id: str, cell_id: str, tech: str, ts_utc: str, ev_type: str, metric: str,
    summary: str, details: dict[str, Any],
) -> dict[str, Any]:
    clean_details = _clean(details)
    ev_id = _stats_id(event_id, rule_id, ev_type, metric, clean_details)
    return {
        "evidence_id": ev_id,
        "event_id": event_id,
        "rule_id": rule_id,
        "cell_id": cell_id,
        "tech": tech,
        "ts_utc": ts_utc,
        "evidence_type": ev_type,
        "metric": metric,
        "summary": summary,
        "details_json": json.dumps(clean_details, ensure_ascii=False, sort_keys=True),
    }


def _to_ts(value: Any) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts


def _naive_dt(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, utc=True).dt.tz_convert("UTC").dt.tz_localize(None)


def _nonempty(series: pd.Series) -> bool:
    return bool(series.fillna("").astype(str).str.len().gt(0).any())


# ---------------------------------------------------------------------------
# 事件窗口统计
# ---------------------------------------------------------------------------
def build_event_stats(
    event: pd.Series | dict[str, Any],
    window: pd.DataFrame,
    anom_window: pd.DataFrame,
    config_history: pd.DataFrame,
    neighbor_history: pd.DataFrame,
    dictionary: DataDictionary,
    rules_cfg: dict[str, Any],
) -> dict[str, Any]:
    event = dict(event)
    min_obs = int(rules_cfg.get("min_observed_hours", 3))
    lookback = int(rules_cfg.get("lookback_hours", 168))
    event_start = _to_ts(event["start_ts"])
    event_end = _to_ts(event["end_ts"])  # exclusive

    metrics_stats: dict[str, dict[str, Any]] = {}
    for m in dictionary.metric_names:
        if m not in window.columns:
            continue
        imputed = window[f"imputed_{m}"].astype(bool).to_numpy() if f"imputed_{m}" in window.columns else np.zeros(len(window), dtype=bool)
        applicable = window["tech"].isin(dictionary.techs(m)).to_numpy()
        values = pd.to_numeric(window[m], errors="coerce").to_numpy(dtype=float)
        obs_vals = values[(~imputed) & (~np.isnan(values)) & applicable]
        n_obs = int(obs_vals.size)
        mean_obs = float(np.mean(obs_vals)) if n_obs else float("nan")
        p75_obs = float(np.quantile(obs_vals, 0.75)) if n_obs else float("nan")
        p10_obs = float(np.quantile(obs_vals, 0.10)) if n_obs else float("nan")

        sub_an = anom_window[anom_window["metric"] == m] if not anom_window.empty else pd.DataFrame()
        if not sub_an.empty:
            obs_an = sub_an[sub_an["is_observed"].astype(bool)]
            base_vals = obs_an["baseline_median"].dropna().to_numpy(dtype=float)
            mean_base = float(np.mean(base_vals)) if base_vals.size else float("nan")
            p75_base = float(np.quantile(base_vals, 0.75)) if base_vals.size else float("nan")
            eval_an = sub_an[sub_an["exclusion_reason"] == "ok"]
            n_eval = int(len(eval_an))
            frac_high = float((eval_an["is_anomaly"].astype(bool) & (eval_an["direction"] == "high")).sum()) / n_eval if n_eval else 0.0
            frac_low = float((eval_an["is_anomaly"].astype(bool) & (eval_an["direction"] == "low")).sum()) / n_eval if n_eval else 0.0
            if "peer_baseline" in obs_an.columns:
                peer_arr = pd.to_numeric(obs_an["peer_baseline"], errors="coerce").dropna().to_numpy(dtype=float)
            else:
                peer_arr = np.array([], dtype=float)
            peer_mean = float(np.mean(peer_arr)) if peer_arr.size else float("nan")
            peer_n = int(peer_arr.size)
        else:
            mean_base = p75_base = float("nan")
            n_eval = 0
            frac_high = frac_low = 0.0
            peer_mean = float("nan")
            peer_n = 0
        if n_obs and not math.isnan(mean_base):
            delta = mean_obs - mean_base
            rel_delta = delta / abs(mean_base) if abs(mean_base) > 1e-12 else float("nan")
        else:
            delta = rel_delta = float("nan")
        if n_obs and not math.isnan(peer_mean):
            peer_delta = mean_obs - peer_mean
            peer_rel_delta = peer_delta / abs(peer_mean) if abs(peer_mean) > 1e-12 else float("nan")
        else:
            peer_delta = peer_rel_delta = float("nan")
        metrics_stats[m] = {
            "n_obs": n_obs, "mean": mean_obs, "mean_base": mean_base, "delta": delta, "rel_delta": rel_delta,
            "p75": p75_obs, "p75_base": p75_base, "p10": p10_obs, "frac_high": frac_high, "frac_low": frac_low,
            "n_eval": n_eval, "peer_mean": peer_mean, "peer_n": peer_n, "peer_delta": peer_delta, "peer_rel_delta": peer_rel_delta,
        }

    rdc_stats = {
        c: int(window[c].fillna(0).sum()) if c in window.columns else 0
        for c in (
            "alarm_total_cnt", "alarm_critical_cnt", "alarm_major_cnt", "alarm_outage_cnt", "alarm_neighbor_cnt",
            "alarm_interference_cnt", "alarm_congestion_cnt", "alarm_transport_cnt", "alarm_hardware_cnt",
            "alarm_availability_cnt",
        )
    }

    duration = float(event.get("duration_hours", max(len(window), 1)))
    observed_ratio = float(event.get("observed_hours", 0)) / duration if duration else 0.0
    sufficient = observed_ratio >= float(rules_cfg.get("min_observed_ratio", 0.5)) and float(event.get("observed_hours", 0)) >= min_obs

    # ---------- 配置变更（as-of 历史 + 新鲜度门限） ----------
    cm_all_stale = True
    if "cm_is_stale" in window.columns and len(window):
        cm_all_stale = bool(window["cm_is_stale"].fillna(True).astype(bool).all())
    config_change: dict[str, Any] = {"any": False, "changes": [], "stale": cm_all_stale, "blocked": cm_all_stale}
    if not cm_all_stale and config_history is not None and not config_history.empty:
        hist = config_history[config_history["cell_id"] == event["cell_id"]].copy()
        if not hist.empty:
            hist["_eff"] = _naive_dt(hist["effective_from"])
            hist["_eff_to"] = _naive_dt(hist["effective_to"])
            hist = hist.sort_values("_eff").reset_index(drop=True)
            by_hash = {str(r["config_hash"]): r for _, r in hist.iterrows()}
            thresholds = {**DEFAULT_CONFIG_THRESHOLDS, **rules_cfg.get("config_change_thresholds", {})}
            changes: list[dict[str, Any]] = []
            for _, cur in hist.iterrows():
                prev_hash = str(cur.get("prev_config_hash") or "")
                if not prev_hash or prev_hash not in by_hash:
                    continue
                eff = pd.Timestamp(cur["_eff"])
                if eff < event_start - pd.Timedelta(hours=lookback) or eff > event_end:
                    continue
                prev = by_hash[prev_hash]
                param_changes: list[dict[str, Any]] = []
                kinds: list[str] = []
                d_tilt = float(cur["tilt_deg"]) - float(prev["tilt_deg"])
                if d_tilt >= float(thresholds["tilt_up_deg"]):
                    kinds.append("tilt_up")
                    param_changes.append(
                        {"parameter": "tilt_deg", "parameter_label": PARAM_LABELS["tilt_deg"],
                         "before": float(prev["tilt_deg"]), "after": float(cur["tilt_deg"]), "delta": round(d_tilt, 3), "kind": "tilt_up"}
                    )
                d_power = float(cur["tx_power_dbm"]) - float(prev["tx_power_dbm"])
                if d_power <= -float(thresholds["power_down_db"]):
                    kinds.append("power_down")
                    param_changes.append(
                        {"parameter": "tx_power_dbm", "parameter_label": PARAM_LABELS["tx_power_dbm"],
                         "before": float(prev["tx_power_dbm"]), "after": float(cur["tx_power_dbm"]), "delta": round(d_power, 3), "kind": "power_down"}
                    )
                d_az = abs(float(cur["azimuth_deg"]) - float(prev["azimuth_deg"]))
                d_az = min(d_az, 360.0 - d_az)
                if d_az >= float(thresholds["azimuth_change_deg"]):
                    kinds.append("azimuth_change")
                    param_changes.append(
                        {"parameter": "azimuth_deg", "parameter_label": PARAM_LABELS["azimuth_deg"],
                         "before": float(prev["azimuth_deg"]), "after": float(cur["azimuth_deg"]), "delta": round(d_az, 3), "kind": "azimuth_change"}
                    )
                if not kinds:
                    continue
                changes.append(
                    {
                        "version_from": str(prev.get("cm_version_id", "")),
                        "version_to": str(cur.get("cm_version_id", "")),
                        "effective_from": str(cur["effective_from"]),
                        "exported_at": str(cur.get("exported_at", "")),
                        "kinds": kinds,
                        "parameter_changes": param_changes,
                        "nearest_hours": round((event_start - eff).total_seconds() / 3600.0, 3),
                    }
                )
            changes.sort(key=lambda c: abs(c["nearest_hours"]))
            config_change = {"any": len(changes) > 0, "changes": changes, "stale": False, "blocked": False}

    # ---------- 邻区变更 ----------
    neighbor_change: dict[str, Any] = {"changed": False, "decreased": False, "count_drop": 0, "changes": [], "stale": cm_all_stale}
    if not cm_all_stale and neighbor_history is not None and not neighbor_history.empty:
        nh = neighbor_history[neighbor_history["cell_id"] == event["cell_id"]].copy()
        if not nh.empty:
            nh["_eff"] = _naive_dt(nh["effective_from"])
            nh = nh.sort_values("_eff").reset_index(drop=True)
            n_changes: list[dict[str, Any]] = []
            for idx, cur in nh.iterrows():
                eff = pd.Timestamp(cur["_eff"])
                if eff < event_start - pd.Timedelta(hours=lookback) or eff > event_end:
                    continue
                removed = [x for x in str(cur.get("removed_neighbors") or "").split(",") if x]
                added = [x for x in str(cur.get("added_neighbors") or "").split(",") if x]
                if not removed and not added:
                    continue
                prev = nh.iloc[idx - 1] if idx > 0 else None
                after_count = int(cur["neighbor_count"])
                if prev is not None:
                    before_count = int(prev["neighbor_count"])
                    version_from = str(prev.get("neighbor_version_id", ""))
                else:
                    before_count = after_count + len(removed) - len(added)
                    version_from = ""
                n_changes.append(
                    {
                        "version_from": version_from,
                        "version_to": str(cur.get("neighbor_version_id", "")),
                        "effective_from": str(cur["effective_from"]),
                        "before_count": before_count,
                        "after_count": after_count,
                        "removed_neighbors": removed,
                        "added_neighbors": added,
                        "decreased": after_count < before_count,
                        "nearest_hours": round((event_start - eff).total_seconds() / 3600.0, 3),
                    }
                )
            n_changes.sort(key=lambda c: abs(c["nearest_hours"]))
            neighbor_change = {
                "changed": len(n_changes) > 0,
                "decreased": any(c["decreased"] for c in n_changes),
                "count_drop": max((c["before_count"] - c["after_count"] for c in n_changes), default=0),
                "changes": n_changes,
                "stale": False,
            }

    return {
        "metrics": metrics_stats,
        "rdc": rdc_stats,
        "config_change": config_change,
        "neighbor_change": neighbor_change,
        "sufficient": sufficient,
        "observed_ratio": observed_ratio,
        "cm_all_stale": cm_all_stale,
        "min_observed_hours": min_obs,
    }


# ---------------------------------------------------------------------------
# 条件求值
# ---------------------------------------------------------------------------
def _metric_ready(stats: dict[str, Any], metric: str) -> dict[str, Any] | None:
    m = stats["metrics"].get(metric)
    if not m or m["n_obs"] < stats.get("min_observed_hours", 3):
        return None
    if m["mean"] is None or math.isnan(m["mean"]):
        return None
    return m


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def evaluate_condition(cond: dict[str, Any], stats: dict[str, Any]) -> bool:
    ctype = cond["type"]
    if ctype == "any_of":
        return any(evaluate_condition(c, stats) for c in cond["conditions"])
    if ctype == "all_of":
        return all(evaluate_condition(c, stats) for c in cond["conditions"])
    if ctype == "rdc_ge":
        return float(stats["rdc"].get(cond["column"], 0)) >= float(cond["value"])
    if ctype == "neighbor_change":
        nc = stats["neighbor_change"]
        if not nc.get("changed"):
            return False
        if cond.get("decreased") and not nc.get("decreased"):
            return False
        lookback = float(cond.get("lookback_hours", 168))
        return any(abs(c["nearest_hours"]) <= lookback for c in nc["changes"])
    if ctype == "neighbor_count_drop":
        return float(stats["neighbor_change"].get("count_drop", 0)) >= float(cond["value"])
    if ctype == "config_change":
        cc = stats["config_change"]
        if cc.get("blocked") or not cc.get("any"):
            return False
        allowed = set(cond.get("kinds", []))
        lookback = float(cond.get("lookback_hours", 168))
        for change in cc["changes"]:
            if abs(change["nearest_hours"]) > lookback:
                continue
            if not allowed or (allowed & set(change["kinds"])):
                return True
        return False
    if ctype == "config_change_within":
        cc = stats["config_change"]
        if cc.get("blocked") or not cc.get("any"):
            return False
        return any(abs(c["nearest_hours"]) <= float(cond["hours"]) for c in cc["changes"])

    m = _metric_ready(stats, cond["metric"])
    if m is None:
        return False
    if ctype == "peer_delta_ge":
        v = _num(m.get("peer_delta"))
        return v is not None and v >= float(cond["value"])
    if ctype == "peer_delta_le":
        v = _num(m.get("peer_delta"))
        return v is not None and v <= float(cond["value"])
    if ctype == "peer_rel_le":
        v = _num(m.get("peer_rel_delta"))
        return v is not None and v <= float(cond["value"])
    if ctype == "peer_rel_ge":
        v = _num(m.get("peer_rel_delta"))
        return v is not None and v >= float(cond["value"])
    if ctype == "mean_lt":
        return m["mean"] < float(cond["value"])
    if ctype == "mean_ge":
        return m["mean"] >= float(cond["value"])
    if ctype == "mean_le_rel":
        rel = _num(m["rel_delta"])
        return rel is not None and rel <= float(cond["value"])
    if ctype == "mean_ge_rel":
        rel = _num(m["rel_delta"])
        return rel is not None and rel >= float(cond["value"])
    if ctype == "delta_ge":
        d = _num(m["delta"])
        return d is not None and d >= float(cond["value"])
    if ctype == "delta_le":
        d = _num(m["delta"])
        return d is not None and d <= float(cond["value"])
    if ctype == "p75_ge_abs_and_delta":
        p75 = _num(m["p75"])
        p75_base = _num(m["p75_base"])
        return (
            p75 is not None and p75_base is not None
            and p75 >= float(cond["abs_value"]) and (p75 - p75_base) >= float(cond["delta_value"])
        )
    if ctype == "anomaly_frac_ge":
        direction = cond.get("direction", "high")
        if m["n_eval"] < stats.get("min_observed_hours", 3):
            return False
        frac = m["frac_high"] if direction == "high" else m["frac_low"]
        return frac >= float(cond["value"])
    raise ValueError(f"未知规则条件类型: {ctype}")


def normalize_condition(cond: dict[str, Any]) -> dict[str, Any]:
    """把 YAML 中的 any_of/all_of 简写规范为带 type 的条件字典。"""
    if "type" not in cond:
        if "any_of" in cond:
            return {"type": "any_of", "conditions": [normalize_condition(c) for c in cond["any_of"]]}
        if "all_of" in cond:
            return {"type": "all_of", "conditions": [normalize_condition(c) for c in cond["all_of"]]}
    if cond.get("type") in ("any_of", "all_of"):
        return {**cond, "conditions": [normalize_condition(c) for c in cond["conditions"]]}
    return cond


def normalize_rule(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        **rule,
        "required": [normalize_condition(c) for c in rule.get("required", [])],
        "optional": [
            {**opt, "condition": normalize_condition(opt["condition"])} for opt in rule.get("optional", [])
        ],
    }


def _collect_metrics(conds: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for c in conds:
        if c["type"] in ("any_of", "all_of"):
            for m in _collect_metrics(c["conditions"]):
                if m not in out:
                    out.append(m)
        elif "metric" in c and c["metric"] not in out:
            out.append(c["metric"])
    return out


# ---------------------------------------------------------------------------
# 单事件规则匹配 + 证据 + 建议
# ---------------------------------------------------------------------------
def _insufficient_output(event: dict[str, Any], stats: dict[str, Any], rules_cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """证据不足：不输出网络诊断，而是输出 R-EVID-001 证据与“补充数据后重评”的草稿建议。"""
    rule = rules_cfg.get("insufficiency_rule") or {
        "id": "R-EVID-001", "category": "insufficient_evidence", "category_label": "证据不足", "name": "证据不足，不输出网络诊断",
        "probable_cause": "现有观测证据不足，不做无依据推断。", "recommended_actions": ["补充采集后重跑。"],
        "verification_method": "重跑后事件不再为 insufficient_evidence 且诊断有充分证据支持。",
    }
    rule_id = rule["id"]
    event_id = event["event_id"]
    cell_id = event["cell_id"]
    tech = event.get("tech", "")
    start_ts = event["start_ts"]
    min_ratio = float(rules_cfg.get("min_observed_ratio", 0.5))
    min_hours = int(rules_cfg.get("min_observed_hours", 3))
    observed_hours = int(event.get("observed_hours", 0))
    observed_ratio = _f(stats.get("observed_ratio"), 4)
    actions = list(rule.get("recommended_actions", []))
    gap_reasons = []
    if observed_ratio is None or observed_ratio < min_ratio:
        gap_reasons.append(f"事件窗口观测覆盖率 {observed_ratio} 低于门限 {min_ratio}")
    if observed_hours < min_hours:
        gap_reasons.append(f"观测小时数 {observed_hours} 低于门限 {min_hours}")
    if event.get("imputed_hours", 0):
        gap_reasons.append(f"事件窗口含 {int(event.get('imputed_hours', 0))} 个插补小时（不参与异常判定）")
    if event.get("gap_hours", 0):
        gap_reasons.append(f"事件窗口含 {int(event.get('gap_hours', 0))} 个未插补缺口小时")
    if event.get("dq_flag_count", 0):
        gap_reasons.append(f"事件窗口关联 {int(event.get('dq_flag_count', 0))} 条数据质量问题记录")
    details = {
        "event_id": event_id, "cell_id": cell_id, "tech": tech, "rule_id": rule_id,
        "rule_version": str(rules_cfg.get("version", "0.0.0")), "category": "insufficient_evidence", "category_label": "证据不足",
        "confidence": None, "is_primary": True, "start_ts": start_ts, "end_ts": event["end_ts"],
        "duration_hours": int(event["duration_hours"]), "anomaly_hours": int(event["anomaly_hours"]),
        "severity_score": float(event["severity_score"]), "severity_level": event["severity_level"],
        "observed_hours": observed_hours, "observed_ratio": observed_ratio, "min_observed_ratio": min_ratio, "min_observed_hours": min_hours,
        "imputed_hours": int(event.get("imputed_hours", 0)), "gap_hours": int(event.get("gap_hours", 0)), "dq_flag_count": int(event.get("dq_flag_count", 0)),
        "gap_reasons": gap_reasons, "probable_cause": rule["probable_cause"], "recommended_actions": actions,
        "verification_method": rule["verification_method"], "status": "pending_human_review", "auto_apply_allowed": False,
        "causal_status": "not_claimed", "causal_disclaimer": "证据不足，不输出因果或相关性结论。",
    }
    summary_text = f"{cell_id} 事件 {event_id} 证据不足：观测覆盖率为 {observed_ratio}，观测 {observed_hours} 小时；不输出网络诊断。"
    ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "event_summary", "", summary_text, details)
    rec = {
        "recommendation_id": f"REC-{event_id}-{rule_id}", "event_id": event_id, "rule_id": rule_id,
        "rule_version": str(rules_cfg.get("version", "0.0.0")), "is_primary": True,
        "category": "insufficient_evidence", "category_label": "证据不足", "name": rule["name"], "cell_id": cell_id, "tech": tech,
        "start_ts": start_ts, "end_ts": event["end_ts"], "duration_hours": int(event["duration_hours"]),
        "severity_score": float(event["severity_score"]), "severity_level": event["severity_level"],
        "probable_cause": rule["probable_cause"], "recommended_actions_json": json.dumps(actions, ensure_ascii=False),
        "verification_method": rule["verification_method"], "confidence": np.nan, "evidence_ids_json": json.dumps([ev["evidence_id"]], ensure_ascii=False),
        "status": "pending_human_review", "auto_apply_allowed": False,
    }
    updates = {
        "top_category": "insufficient_evidence", "top_rule_id": rule_id, "top_confidence": np.nan,
        "probable_cause": rule["probable_cause"], "diagnosis_status": "insufficient_evidence",
        "evidence_id": ev["evidence_id"], "recommendation_id": rec["recommendation_id"],
    }
    return [rec], [ev], updates


def evaluate_event(
    event: pd.Series | dict[str, Any],
    window: pd.DataFrame,
    anom_window: pd.DataFrame,
    config_history: pd.DataFrame,
    neighbor_history: pd.DataFrame,
    dictionary: DataDictionary,
    rules_cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """返回 (recommendations, evidence, event_updates)。"""
    event = dict(event)
    stats = build_event_stats(event, window, anom_window, config_history, neighbor_history, dictionary, rules_cfg)
    if not stats["sufficient"]:
        return _insufficient_output(event, stats, rules_cfg)

    matches: list[dict[str, Any]] = []
    for raw_rule in rules_cfg.get("rules", []):
        rule = normalize_rule(raw_rule)
        required = rule.get("required", [])
        if not all(evaluate_condition(c, stats) for c in required):
            continue
        conf = float(rule.get("base_confidence", 0.55))
        for opt in rule.get("optional", []):
            if evaluate_condition(opt["condition"], stats):
                conf += float(opt.get("weight", 0.0))
        conf += 0.04 * float(event.get("anomaly_share", 0.0))
        conf = round(max(0.0, min(float(rule.get("max_confidence", 0.95)), conf)), 2)
        matches.append({"rule": rule, "confidence": conf})
    if not matches:
        return [], [], {"diagnosis_status": "unclassified"}
    matches.sort(key=lambda m: (-m["confidence"], -int(m["rule"].get("priority", 0)), m["rule"]["id"]))

    recs: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    event_id = event["event_id"]
    cell_id = event["cell_id"]
    tech = event.get("tech", "")
    start_ts = event["start_ts"]
    rule_version = str(rules_cfg.get("version", "0.0.0"))

    for rank, match in enumerate(matches):
        rule = match["rule"]
        rule_id = rule["id"]
        confidence = match["confidence"]
        is_primary = rank == 0
        action_list = list(rule.get("recommended_actions", []))
        ev_ids: list[str] = []

        summary_details = {
            "event_id": event_id,
            "cell_id": cell_id,
            "tech": tech,
            "rule_id": rule_id,
            "rule_version": rule_version,
            "category": rule["category"],
            "category_label": rule["category_label"],
            "confidence": confidence,
            "is_primary": is_primary,
            "start_ts": start_ts,
            "end_ts": event["end_ts"],
            "duration_hours": int(event["duration_hours"]),
            "anomaly_hours": int(event["anomaly_hours"]),
            "severity_score": float(event["severity_score"]),
            "severity_level": event["severity_level"],
            "probable_cause": rule["probable_cause"],
            "recommended_actions": action_list,
            "verification_method": rule["verification_method"],
            "status": "pending_human_review",
            "auto_apply_allowed": False,
            "causal_status": "association_not_causation",
            "causal_disclaimer": "以上为基于统计关联与时间吻合的诊断假设，不构成因果证明；需人工变更验证。",
            "risk_note": "建议动作仅写入草稿，需人工评审；任何配置变更均需评估影响范围、维护窗口与回退方案后再执行。",
            "rollback_note": "执行前保存现网配置基线；若验证指标未改善或恶化，按变更流程回退至变更前版本并复测。",
        }
        summary_text = (
            f"{cell_id} 在 {start_ts} 至 {event['end_ts']} 的事件 {event_id} 由规则 {rule_id} 诊断为"
            f"“{rule['category_label']}”，置信度 {confidence}，严重度 {event['severity_score']}。"
        )
        ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "event_summary", "", summary_text, summary_details)
        evidence.append(ev)
        ev_ids.append(ev["evidence_id"])

        # ---- KPI 统计证据（按规则引用顺序，最多 4 个指标） ----
        ref_metrics = _collect_metrics(rule.get("required", []) + [o["condition"] for o in rule.get("optional", [])])
        added_metrics = 0
        for m in ref_metrics:
            ms = stats["metrics"].get(m)
            if not ms or ms["n_obs"] == 0 or ms["mean"] is None or math.isnan(ms["mean"]):
                continue
            if added_metrics >= 4:
                break
            label = dictionary.label(m)
            unit = dictionary.display_unit(m)
            obs_mean = _f(ms["mean"], 4)
            base_mean = _f(ms["mean_base"], 4)
            delta = _f(ms["delta"], 4)
            rel_pct = _f(ms["rel_delta"] * 100.0, 1) if _num(ms["rel_delta"]) is not None else None
            details = {
                "event_id": event_id,
                "rule_id": rule_id,
                "metric": m,
                "label": label,
                "unit": unit,
                "observed_mean": obs_mean,
                "baseline_mean": base_mean,
                "delta": delta,
                "rel_dev_pct": rel_pct,
                "observed_hours": int(ms["n_obs"]),
                "anomaly_hours_metric": int(round((ms["frac_high"] if ms["frac_high"] >= ms["frac_low"] else ms["frac_low"]) * ms["n_eval"])),
                "baseline_window_days": 14,
                "peer_baseline_mean": _f(ms.get("peer_mean"), 4),
                "peer_delta": _f(ms.get("peer_delta"), 4),
                "peer_rel_pct": _f((ms.get("peer_rel_delta") or float("nan")) * 100.0, 1) if _num(ms.get("peer_rel_delta")) is not None else None,
                "peer_baseline_n": int(ms.get("peer_n", 0)),
            }
            if rel_pct is not None:
                summary = (
                    f"{label} 在事件窗口内观测均值 {obs_mean} {unit}，7 日同小时基线均值 {base_mean} {unit}，"
                    f"相对基线 {rel_pct}%（观测 {int(ms['n_obs'])} 小时）。"
                )
            else:
                summary = f"{label} 在事件窗口内观测均值 {obs_mean} {unit}（观测 {int(ms['n_obs'])} 小时）。"
            ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "kpi_stats", m, summary, details)
            evidence.append(ev)
            ev_ids.append(ev["evidence_id"])
            added_metrics += 1

        # ---- CM 配置变更证据 ----
        cc = stats["config_change"]
        if not cc.get("blocked") and cc.get("any"):
            allowed_kinds = set()
            for c in rule.get("required", []):
                if c["type"] == "config_change":
                    allowed_kinds.update(c.get("kinds", []))
            emitted = 0
            for change in cc["changes"]:
                if allowed_kinds and not (allowed_kinds & set(change["kinds"])):
                    continue
                for pc in change["parameter_changes"]:
                    if allowed_kinds and pc["kind"] not in allowed_kinds:
                        continue
                    if emitted >= 2:
                        break
                    details = {
                        "event_id": event_id,
                        "rule_id": rule_id,
                        "parameter": pc["parameter"],
                        "parameter_label": pc["parameter_label"],
                        "before": pc["before"],
                        "after": pc["after"],
                        "delta": pc["delta"],
                        "kind": pc["kind"],
                        "effective_from": change["effective_from"],
                        "version_from": change["version_from"],
                        "version_to": change["version_to"],
                        "exported_at": change["exported_at"],
                        "note": "CM 配置历史 as-of 关联结果；已通过新鲜度校验",
                    }
                    summary = (
                        f"CM 配置 {pc['parameter_label']} 于 {change['effective_from']} 生效："
                        f"{pc['before']} → {pc['after']}（变化 {pc['delta']}）。"
                    )
                    ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "cm_change", pc["parameter"], summary, details)
                    evidence.append(ev)
                    ev_ids.append(ev["evidence_id"])
                    emitted += 1

        # ---- 邻区变更证据 ----
        nc = stats["neighbor_change"]
        if nc.get("changed"):
            for change in nc["changes"][:1]:
                details = {
                    "event_id": event_id,
                    "rule_id": rule_id,
                    "before_count": change["before_count"],
                    "after_count": change["after_count"],
                    "removed_neighbors": change["removed_neighbors"],
                    "added_neighbors": change["added_neighbors"],
                    "effective_from": change["effective_from"],
                    "version_from": change["version_from"],
                    "version_to": change["version_to"],
                }
                summary = (
                    f"CM 邻区关系于 {change['effective_from']} 变更：邻区数 {change['before_count']} → {change['after_count']}，"
                    f"减少 {','.join(change['removed_neighbors']) or '无'}。"
                )
                ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "neighbor_change", "neighbor_count", summary, details)
                evidence.append(ev)
                ev_ids.append(ev["evidence_id"])

        # ---- RDC 结构化告警证据 ----
        cat = rule["category"]
        if cat in RDC_EVIDENCE_MAP:
            col, code = RDC_EVIDENCE_MAP[cat]
            cnt = stats["rdc"].get(col, 0)
            if cnt > 0:
                meta = dictionary.alarm(code) or {}
                details = {
                    "event_id": event_id,
                    "rule_id": rule_id,
                    "alarm_code": code,
                    "alarm_name": meta.get("name", code),
                    "count": int(cnt),
                    "category": meta.get("category", cat),
                    "source": "RDC",
                    "note": "仅使用结构化告警码统计；RDC 告警文本为不可信数据，不作为指令或诊断依据",
                }
                summary = f"RDC 结构化告警统计：{meta.get('name', code)}（{code}）在事件窗口内共 {int(cnt)} 次。"
                ev = _make_evidence(event_id, rule_id, cell_id, tech, start_ts, "rdc_alarm", "alarm_code", summary, details)
                evidence.append(ev)
                ev_ids.append(ev["evidence_id"])

        rec = {
            "recommendation_id": f"REC-{event_id}-{rule_id}",
            "event_id": event_id,
            "rule_id": rule_id,
            "rule_version": rule_version,
            "is_primary": is_primary,
            "category": rule["category"],
            "category_label": rule["category_label"],
            "name": rule["name"],
            "cell_id": cell_id,
            "tech": tech,
            "start_ts": start_ts,
            "end_ts": event["end_ts"],
            "duration_hours": int(event["duration_hours"]),
            "severity_score": float(event["severity_score"]),
            "severity_level": event["severity_level"],
            "probable_cause": rule["probable_cause"],
            "recommended_actions_json": json.dumps(action_list, ensure_ascii=False),
            "verification_method": rule["verification_method"],
            "confidence": confidence,
            "evidence_ids_json": json.dumps(ev_ids, ensure_ascii=False),
            "status": "pending_human_review",
            "auto_apply_allowed": False,
        }
        recs.append(rec)
        if is_primary:
            event_updates = {
                "top_category": rule["category"],
                "top_rule_id": rule_id,
                "top_confidence": confidence,
                "probable_cause": rule["probable_cause"],
                "diagnosis_status": "diagnosed",
                "evidence_id": ev_ids[0],
                "recommendation_id": rec["recommendation_id"],
            }
    return recs, evidence, event_updates


# ---------------------------------------------------------------------------
# 数据质量建议（与网络性能异常分离）
# ---------------------------------------------------------------------------
def build_dq_recommendations(
    dq_issues: pd.DataFrame, rules_cfg: dict[str, Any], data_through: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    dq_rule = rules_cfg.get("dq_rule")
    if not dq_rule or dq_issues is None or dq_issues.empty:
        return [], []
    recs: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    actions = list(dq_rule.get("recommended_actions", []))
    for (day, issue_type), grp in dq_issues.groupby(["date", "issue_type"], sort=True):
        count = int(len(grp))
        cells = sorted({c for c in grp["cell_id"].astype(str).unique() if c})
        datasets = sorted(grp["dataset"].dropna().astype(str).unique().tolist()) if "dataset" in grp else []
        action_counts = grp["action"].value_counts().to_dict() if "action" in grp else {}
        ev_details = {
            "event_id": f"DQCASE-{day}-{issue_type}",
            "rule_id": dq_rule["id"],
            "date": day,
            "issue_type": issue_type,
            "issue_label": DQ_LABELS.get(issue_type, issue_type),
            "count": count,
            "affected_cell_count": len(cells),
            "affected_cells": cells[:8],
            "datasets": datasets,
            "actions": action_counts,
            "probable_cause": dq_rule.get("probable_cause", ""),
            "recommended_actions": actions,
            "verification_method": dq_rule.get("verification_method", ""),
            "causal_status": "not_claimed",
            "risk_note": "数据质量修复仅涉及采集/解析链路与字典，不涉及网络配置变更；需在测试环境验证后重跑。",
            "rollback_note": "修复前保留原始分片与隔离区记录，若修复引入新问题可恢复采集配置并重新运行幂等分区。",
            "note": "数据质量问题与网络性能异常严格分离；被隔离/插补记录不得无标记用于网络性能判定",
        }
        summary_text = (
            f"{day} 识别数据质量问题“{DQ_LABELS.get(issue_type, issue_type)}”共 {count} 条，"
            f"涉及 {len(cells)} 个小区，数据源 {','.join(datasets) or '未知'}。"
        )
        ev = _make_evidence(
            f"DQCASE-{day}-{issue_type}", dq_rule["id"], "*", "", f"{day}T00:00:00Z",
            "dq_summary", issue_type, summary_text, ev_details,
        )
        evidence.append(ev)
        recs.append(
            {
                "recommendation_id": f"REC-DQCASE-{day}-{issue_type}",
                "event_id": f"DQCASE-{day}-{issue_type}",
                "rule_id": dq_rule["id"],
                "rule_version": str(rules_cfg.get("version", "0.0.0")),
                "is_primary": True,
                "category": dq_rule["category"],
                "category_label": dq_rule["category_label"],
                "name": dq_rule["name"],
                "cell_id": "*",
                "tech": "",
                "start_ts": f"{day}T00:00:00Z",
                "end_ts": f"{(pd.Timestamp(day) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')}T00:00:00Z",
                "duration_hours": 24,
                "severity_score": 70.0 if grp["severity"].isin(["high"]).any() else 45.0 if "severity" in grp else 50.0,
                "severity_level": "高" if grp["severity"].isin(["high"]).any() else "中" if "severity" in grp else "中",
                "probable_cause": dq_rule["probable_cause"],
                "recommended_actions_json": json.dumps(actions, ensure_ascii=False),
                "verification_method": dq_rule["verification_method"],
                "confidence": float(dq_rule.get("confidence", 0.95)),
                "evidence_ids_json": json.dumps([ev["evidence_id"]], ensure_ascii=False),
                "status": "pending_human_review",
                "auto_apply_allowed": False,
            }
        )
    return recs, evidence


def build_dictionary_evidence(dictionary: DataDictionary, contracts: Any = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for m in dictionary.metric_names:
        spec = dictionary.metric(m)
        details = {
            "metric": m,
            "label": spec["label"],
            "unit": spec["canonical_unit"],
            "display_unit": dictionary.display_unit(m),
            "source_system": spec["source_system"],
            "formula": spec["formula"],
            "valid_min": float(spec["valid_min"]),
            "valid_max": float(spec["valid_max"]),
            "techs": list(spec["techs"]),
            "missing_policy": spec["missing_policy"],
            "dictionary_version": dictionary.version,
        }
        if contracts is not None:
            kspec = contracts.kpi(m)
            details.update(
                {
                    "aggregation": kspec.get("aggregation"),
                    "numerator": kspec.get("numerator"),
                    "denominator": kspec.get("denominator"),
                    "weight": kspec.get("weight"),
                    "reported_column": kspec.get("reported_column", kspec.get("raw_column")),
                    "baseline": "过去 14 个自然日同时段（同小区同本地小时）稳健基线 + 同制式同频段同人群基线",
                    "kpi_definition_version": contracts.kpi_version,
                }
            )
        summary = (
            f"{spec['label']}（{m}）规范单位 {spec['canonical_unit']}，合法范围 "
            f"[{spec['valid_min']}, {spec['valid_max']}]，公式：{spec['formula']}"
        )
        rows.append(_make_evidence("", "DICTIONARY", "", "", "", "kpi_definition", m, summary, details))
    return rows
