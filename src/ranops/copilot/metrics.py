"""KPI 语义模型：单位、公式、聚合、适用制式与技术原生口径。

关键约束：统一语义模型可以兼容 GSM/UMTS，但技术原生术语（PRB、RSRP、SINR 等）
只在对应制式有效；跨制式请求返回明确的“不适用”，不得把 LTE 口径套用到 GSM/UMTS。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class MetricSpec:
    name: str
    label: str
    unit: str
    aggregation: str
    formula: str
    techs: tuple[str, ...]
    direction: str = "two_sided"  # high_bad | low_bad | two_sided
    kind: str = "kpi"  # kpi | counter
    numerator: str | None = None
    denominator: str | None = None
    weight: str | None = None
    valid_min: float | None = None
    valid_max: float | None = None
    description: str = ""
    z_threshold: float = 4.0
    min_rel_dev: float = 0.0
    min_abs_dev: float = 0.0
    scale_floor: float = 1e-6


# 各制式的指标显示名与口径说明：同一规范字段在不同制式下含义不同，输出时必须带制式标签。
TECH_DEFINITIONS: dict[str, dict[str, dict[str, str]]] = {
    "resource_utilization_rate": {
        "GSM": {"label": "TCH 资源占用率", "note": "GSM：占用 TCH / 可用 TCH，等价于 TCH 占用率，不是 LTE/NR 的 PRB 利用率。"},
        "UMTS": {"label": "码道/CE 资源占用率", "note": "UMTS：码道/CE 占用 / 可用，不是 LTE/NR 的 PRB 利用率。"},
        "LTE": {"label": "下行 PRB 利用率", "note": "LTE：下行 PRB 占用 / 可用 PRB。"},
        "NR": {"label": "下行 PRB 利用率", "note": "NR：下行 PRB 占用 / 可用 PRB。"},
    },
    "coverage_dbm": {
        "GSM": {"label": "RxLev 覆盖电平", "note": "GSM 使用 RxLev 折算的覆盖电平，不是 RSRP。"},
        "UMTS": {"label": "RSCP 覆盖电平", "note": "UMTS 使用 RSCP 覆盖电平，不是 RSRP。"},
        "LTE": {"label": "RSRP 覆盖电平", "note": "LTE 使用 RSRP 覆盖电平。"},
        "NR": {"label": "SS-RSRP 覆盖电平", "note": "NR 使用 SS-RSRP 覆盖电平，不使用 LTE 的 RSRP 术语。"},
    },
    "quality_db": {
        "GSM": {"label": "C/I 信号质量", "note": "GSM 使用 C/I 信号质量，不是 SINR。"},
        "UMTS": {"label": "Ec/Io 信号质量", "note": "UMTS 使用 Ec/Io 信号质量，不是 SINR。"},
        "LTE": {"label": "SINR 信号质量", "note": "LTE 使用 SINR 信号质量。"},
        "NR": {"label": "SS-SINR 信号质量", "note": "NR 使用 SS-SINR 信号质量，不使用 LTE 的 SINR 术语。"},
    },
    "interference_dbm": {
        "GSM": {"label": "上行干扰电平", "note": "上行干扰电平（dBm，越高干扰越强）。"},
        "UMTS": {"label": "上行干扰电平", "note": "上行干扰电平（dBm，越高干扰越强）。"},
        "LTE": {"label": "上行干扰电平", "note": "上行干扰电平（dBm，越高干扰越强）。"},
        "NR": {"label": "上行干扰电平", "note": "上行干扰电平（dBm，越高干扰越强）。"},
    },
    "dl_thpt_kbps": {
        "UMTS": {"label": "下行平均吞吐量", "note": "UMTS 下行平均吞吐量（流量加权，Kbps）。"},
        "LTE": {"label": "下行平均吞吐量", "note": "LTE 下行平均吞吐量（流量加权，Kbps）。"},
        "NR": {"label": "下行平均吞吐量", "note": "NR 下行平均吞吐量（流量加权，Kbps）。"},
    },
    "ul_thpt_kbps": {
        "UMTS": {"label": "上行平均吞吐量", "note": "UMTS 上行平均吞吐量（流量加权，Kbps）。"},
        "LTE": {"label": "上行平均吞吐量", "note": "LTE 上行平均吞吐量（流量加权，Kbps）。"},
        "NR": {"label": "上行平均吞吐量", "note": "NR 上行平均吞吐量（流量加权，Kbps）。"},
    },
}

# 技术原生术语 -> (规范字段, 允许制式, 说明)
NATIVE_TERMS: dict[str, dict[str, Any]] = {
    "prb": {"metric": "resource_utilization_rate", "techs": ("LTE", "NR"), "label": "PRB 利用率"},
    "prb利用率": {"metric": "resource_utilization_rate", "techs": ("LTE", "NR"), "label": "PRB 利用率"},
    "tch": {"metric": "resource_utilization_rate", "techs": ("GSM",), "label": "TCH 占用率"},
    "tch占用率": {"metric": "resource_utilization_rate", "techs": ("GSM",), "label": "TCH 占用率"},
    "码道占用率": {"metric": "resource_utilization_rate", "techs": ("UMTS",), "label": "码道/CE 占用率"},
    "ce占用率": {"metric": "resource_utilization_rate", "techs": ("UMTS",), "label": "码道/CE 占用率"},
    "rsrp": {"metric": "coverage_dbm", "techs": ("LTE",), "label": "RSRP"},
    "ss-rsrp": {"metric": "coverage_dbm", "techs": ("NR",), "label": "SS-RSRP"},
    "ssrsrp": {"metric": "coverage_dbm", "techs": ("NR",), "label": "SS-RSRP"},
    "rxlev": {"metric": "coverage_dbm", "techs": ("GSM",), "label": "RxLev"},
    "rscp": {"metric": "coverage_dbm", "techs": ("UMTS",), "label": "RSCP"},
    "sinr": {"metric": "quality_db", "techs": ("LTE",), "label": "SINR"},
    "ss-sinr": {"metric": "quality_db", "techs": ("NR",), "label": "SS-SINR"},
    "sssinr": {"metric": "quality_db", "techs": ("NR",), "label": "SS-SINR"},
    "ec/io": {"metric": "quality_db", "techs": ("UMTS",), "label": "Ec/Io"},
    "ecio": {"metric": "quality_db", "techs": ("UMTS",), "label": "Ec/Io"},
    "c/i": {"metric": "quality_db", "techs": ("GSM",), "label": "C/I"},
}

LATIN_NATIVE = {k for k in NATIVE_TERMS if k.isascii()}
TECH_ALIASES: dict[str, str] = {
    "GSM": "GSM", "2G": "GSM", "gsm": "GSM",
    "UMTS": "UMTS", "WCDMA": "UMTS", "3G": "UMTS", "umts": "UMTS",
    "LTE": "LTE", "4G": "LTE", "lte": "LTE",
    "NR": "NR", "5G": "NR", "NR SA": "NR", "SA": "NR", "nr": "NR",
}


def load_metric_registry(settings_or_paths: tuple[Path, Path] | None = None, *, root: Path | None = None) -> dict[str, MetricSpec]:
    """从 kpi_definitions.yml 与 anomaly_config.yaml 读取规范指标；追加计数器规范名。"""
    if settings_or_paths is not None:
        kpi_path, anomaly_path = settings_or_paths
    else:
        base = root or Path(__file__).resolve().parents[3]
        kpi_path, anomaly_path = base / "config" / "kpi_definitions.yml", base / "config" / "anomaly_config.yaml"
    kpis = (yaml.safe_load(kpi_path.read_text(encoding="utf-8")) or {}).get("datasets", {}).get("pm", {})
    anomaly = yaml.safe_load(anomaly_path.read_text(encoding="utf-8")) or {}
    acfg = anomaly.get("metrics", {})
    specs: dict[str, MetricSpec] = {}

    for name, d in (kpis.get("kpis") or {}).items():
        a = acfg.get(name, {})
        specs[name] = MetricSpec(
            name=name, label=str(d.get("label", name)), unit=str(d.get("canonical_unit", d.get("unit", ""))),
            aggregation=str(d.get("aggregation", "mean")), formula=str(d.get("formula", "")),
            techs=tuple(d.get("techs", ["GSM", "UMTS", "LTE", "NR"])),
            direction=str(a.get("direction", "two_sided")), kind="kpi",
            numerator=d.get("numerator"), denominator=d.get("denominator"), weight=d.get("weight"),
            valid_min=d.get("valid_min"), valid_max=d.get("valid_max"), description=str(d.get("description", "")),
            z_threshold=float(a.get("z_threshold", 4.0)), min_rel_dev=float(a.get("min_rel_dev", 0.0)),
            min_abs_dev=float(a.get("min_abs_dev", 0.0)), scale_floor=float(a.get("scale_floor", 1e-6)),
        )

    counter_alias = {
        "drop_count": ("drop_abnormal", "high_bad", "异常释放次数（掉落计数）"),
        "drop_attempt_count": ("drop_total", "two_sided", "释放总次数（掉落尝试计数）"),
        "ho_success_count": ("ho_successes", "low_bad", "切换成功次数"),
        "ho_attempt_count": ("ho_attempts", "two_sided", "切换尝试次数"),
        "access_success_count": ("access_successes", "low_bad", "接入成功次数"),
        "access_attempt_count": ("access_attempts", "two_sided", "接入尝试次数"),
    }
    counters = kpis.get("counters") or {}
    for name, (src, direction, label) in counter_alias.items():
        c = counters.get(src, {})
        specs[name] = MetricSpec(
            name=name, label=label, unit=str(c.get("unit", "count")), aggregation="sum",
            formula=f"SUM({src})（规范计数器 {src} 的别名 {name}）", techs=tuple(c.get("techs", ["GSM", "UMTS", "LTE", "NR"])),
            direction=direction, kind="counter", description=f"规范计数器 {src}，在 kpi_hourly 中暴露为 {name}。",
        )
    return specs


_REGISTRY_CACHE: dict[str, MetricSpec] | None = None


def registry() -> dict[str, MetricSpec]:
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None:
        _REGISTRY_CACHE = load_metric_registry()
    return _REGISTRY_CACHE


def known_metric_names() -> tuple[str, ...]:
    return tuple(registry().keys())


def is_known_metric(name: str) -> bool:
    return name in registry()


def spec(metric: str) -> MetricSpec:
    return registry()[metric]


def is_applicable(metric: str, tech: str | None) -> bool:
    if metric not in registry():
        return False
    if tech is None:
        return True
    return tech in registry()[metric].techs


def default_rank_direction(metric: str) -> str:
    """返回“最差/最严重”排序方向：high_bad -> desc，low_bad -> asc，two_sided -> desc。"""
    return "asc" if spec(metric).direction == "low_bad" else "desc"


def metric_definition(metric: str, tech: str | None = None) -> dict[str, Any]:
    s = spec(metric)
    tech_def = TECH_DEFINITIONS.get(metric, {}).get(tech or "", {})
    applicable = is_applicable(metric, tech)
    out: dict[str, Any] = {
        "metric": metric,
        "label": tech_def.get("label", s.label),
        "canonical_label": s.label,
        "tech": tech,
        "applicable": applicable,
        "unit": s.unit,
        "formula": s.formula,
        "aggregation": s.aggregation,
        "kind": s.kind,
        "direction": s.direction,
        "valid_min": s.valid_min,
        "valid_max": s.valid_max,
        "description": s.description,
        "definition_note": tech_def.get("note", s.description) if applicable else (
            f"{metric} 不适用于 {tech}；允许制式: {', '.join(s.techs)}"
        ),
        "allowed_techs": list(s.techs),
    }
    if s.kind == "counter":
        out["counter_alias_of"] = s.formula
    return out


def native_term_hits(text: str) -> list[dict[str, Any]]:
    """在问题中查找技术原生术语；返回按出现位置排序的命中，供制式冲突判定。"""
    low = text.lower()
    hits: list[dict[str, Any]] = []
    for term, info in NATIVE_TERMS.items():
        if term in LATIN_NATIVE:
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", re.IGNORECASE)
            m = pat.search(low)
            if m:
                hits.append({"term": term, "start": m.start(), **info})
        else:
            idx = low.find(term)
            if idx >= 0:
                hits.append({"term": term, "start": idx, **info})
    hits.sort(key=lambda h: h["start"])
    # 去掉被更长术语覆盖的重复命中（如 ss-rsrp 内的 rsrp）
    out: list[dict[str, Any]] = []
    for h in hits:
        dup = False
        for o in hits:
            if o is h:
                continue
            if o["start"] <= h["start"] and (o["start"] + len(o["term"])) >= (h["start"] + len(h["term"])) and len(o["term"]) > len(h["term"]):
                dup = True
                break
        if not dup:
            out.append(h)
    return out


def terms_mismatch(hit: dict[str, Any], tech: str | None) -> str | None:
    """原生术语与目标制式冲突时返回可读原因，否则 None。"""
    if tech is None:
        return None
    if tech not in hit["techs"]:
        allowed = "/".join(hit["techs"])
        return f"术语“{hit['term']}”（{hit['label']}）仅适用于 {allowed}，不能直接用于 {tech}；请使用 {tech} 对应口径。"
    return None
