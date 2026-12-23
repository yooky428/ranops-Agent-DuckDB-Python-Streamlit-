"""YAML 数据字典加载与校验。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ranops.errors import ConfigError

REQUIRED_METRIC_KEYS = (
    "label", "unit", "canonical_unit", "valid_min", "valid_max", "techs", "source_system", "formula", "missing_policy",
)


class DataDictionary:
    def __init__(self, raw: dict[str, Any], source_path: Path | None = None) -> None:
        self.raw = raw
        self.source_path = source_path
        self.version: str = str(raw.get("version", "0.0.0"))
        self.timezone: dict[str, Any] = raw.get("timezone", {})
        self.unit_factors: dict[str, float] = {
            name: float(spec["to_canonical"]) for name, spec in raw.get("units", {}).items()
        }
        self.alarm_codes: dict[str, dict[str, Any]] = raw.get("alarm_codes", {})
        self.datasets: dict[str, Any] = raw.get("datasets", {})
        pm = self.datasets.get("pm")
        if not pm:
            raise ConfigError("数据字典缺少 datasets.pm")
        self.pm_metrics: dict[str, dict[str, Any]] = pm.get("metrics", {})
        self.metric_names: list[str] = list(self.pm_metrics.keys())
        self.ratio_metrics: list[str] = [m for m, spec in self.pm_metrics.items() if spec.get("ratio")]
        self._validate()

    def _validate(self) -> None:
        missing = [m for m in self.metric_names if not all(k in self.pm_metrics[m] for k in REQUIRED_METRIC_KEYS)]
        if missing:
            raise ConfigError(f"数据字典指标缺少必需字段: {missing}")
        if not self.metric_names:
            raise ConfigError("数据字典未定义任何 PM 指标")
        for name, spec in self.pm_metrics.items():
            if float(spec["valid_min"]) > float(spec["valid_max"]):
                raise ConfigError(f"指标 {name} 的合法范围下限大于上限")
        if not self.alarm_codes:
            raise ConfigError("数据字典未定义 alarm_codes")

    @classmethod
    def load(cls, path: Path | str) -> "DataDictionary":
        path = Path(path)
        if not path.exists():
            raise ConfigError(f"数据字典不存在: {path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"数据字典 YAML 解析失败: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError("数据字典根节点必须是映射")
        return cls(raw, source_path=path)

    # ---------- 查询接口 ----------
    def metric(self, name: str) -> dict[str, Any]:
        if name not in self.pm_metrics:
            raise KeyError(name)
        return self.pm_metrics[name]

    def unit_conversion_factors(self) -> dict[str, float]:
        return dict(self.unit_factors)

    def threshold(self, name: str) -> tuple[float, float]:
        spec = self.pm_metrics[name]
        return float(spec["valid_min"]), float(spec["valid_max"])

    def techs(self, metric: str) -> list[str]:
        return list(self.pm_metrics[metric]["techs"])

    def label(self, metric: str) -> str:
        return str(self.pm_metrics[metric]["label"])

    def canonical_unit(self, metric: str) -> str:
        return str(self.pm_metrics[metric]["canonical_unit"])

    def display_unit(self, metric: str) -> str:
        unit = self.canonical_unit(metric)
        return {"ratio": "比率"}.get(unit, unit)

    def alarm(self, code: str) -> dict[str, Any] | None:
        return self.alarm_codes.get(code)

    def known_alarm_codes(self) -> list[str]:
        return sorted(self.alarm_codes.keys())

    def flatten_rows(self) -> list[dict[str, Any]]:
        """展平为 SQLite data_dictionary 表行。"""
        rows: list[dict[str, Any]] = []
        for ds_name, ds in self.datasets.items():
            source = ds.get("source_system", "")
            default_missing = ds.get("missing_policy_default", "")
            for kind, key in (("dimension", "dimensions"), ("field", "fields"), ("metric", "metrics")):
                for field, spec in (ds.get(key) or {}).items():
                    rows.append(
                        {
                            "dataset": ds_name,
                            "field": str(spec.get("canonical", field) if kind == "dimension" else field),
                            "raw_field": field,
                            "kind": kind,
                            "label": spec.get("label", field),
                            "source_system": spec.get("source_system", source),
                            "unit": spec.get("unit", ""),
                            "canonical_unit": spec.get("canonical_unit", spec.get("unit", "")),
                            "allowed_units_json": _json({"column": spec.get("source_unit_column"), "units": self.unit_factors})
                            if spec.get("source_unit_column")
                            else "",
                            "valid_min": spec.get("valid_min"),
                            "valid_max": spec.get("valid_max"),
                            "valid_range": spec.get("valid_range", ""),
                            "formula": spec.get("formula", ""),
                            "techs_json": _json(spec.get("techs", []), ascii=False),
                            "missing_policy": spec.get("missing_policy", default_missing),
                            "description": spec.get("description", ""),
                            "version": self.version,
                        }
                    )
        for code, spec in self.alarm_codes.items():
            rows.append(
                {
                    "dataset": "rdc_alarm",
                    "field": code,
                    "raw_field": code,
                    "kind": "alarm_code",
                    "label": spec.get("name", code),
                    "source_system": "RDC",
                    "unit": "enum",
                    "canonical_unit": "enum",
                    "allowed_units_json": "",
                    "valid_min": None,
                    "valid_max": None,
                    "valid_range": "alarm_codes",
                    "formula": "结构化告警码字典",
                    "techs_json": _json(["GSM", "UMTS", "LTE", "NR"]),
                    "missing_policy": "quarantine_unknown",
                    "description": f"category={spec.get('category')}; severity={spec.get('severity')}; {spec.get('description', '')}",
                    "version": self.version,
                }
            )
        return rows


def _json(obj: Any, ascii: bool = True) -> str:
    import json

    return json.dumps(obj, ensure_ascii=ascii, sort_keys=True)
