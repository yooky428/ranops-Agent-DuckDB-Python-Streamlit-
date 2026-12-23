"""数据源契约与 KPI 定义加载器：ETL、分析、仿真与注册表共用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ranops.config import Settings
from ranops.errors import ConfigError


class ContractRegistry:
    def __init__(self, contracts: dict[str, Any], kpis: dict[str, Any]) -> None:
        self.contracts = contracts
        self.kpis_raw = kpis
        self.contract_version = str(contracts.get("version", "0.0.0"))
        self.kpi_version = str(kpis.get("version", "0.0.0"))
        self.sources: dict[str, Any] = contracts.get("sources", {})
        pm_kpis: dict[str, Any] = kpis.get("datasets", {}).get("pm", {})
        self._kpis: dict[str, dict[str, Any]] = pm_kpis.get("kpis", {})
        self._counters: dict[str, dict[str, Any]] = pm_kpis.get("counters", {})
        self._counter_checks: list[dict[str, Any]] = pm_kpis.get("counter_checks", [])
        self._validate()

    def _validate(self) -> None:
        need_sources = {"pm", "cm_config", "cm_neighbors", "rdc"}
        missing = need_sources - set(self.sources)
        if missing:
            raise ConfigError(f"source_contracts.yml 缺少数据源: {sorted(missing)}")
        if not self._kpis:
            raise ConfigError("kpi_definitions.yml 未定义 datasets.pm.kpis")
        for name, spec in self._kpis.items():
            if "aggregation" not in spec or "canonical_unit" not in spec:
                raise ConfigError(f"KPI {name} 缺少 aggregation/canonical_unit")
            if spec["aggregation"] == "ratio_recomputed":
                num, den = spec.get("numerator"), spec.get("denominator")
                if not num or not den or num not in self._counters or den not in self._counters:
                    raise ConfigError(f"比率 KPI {name} 的分子/分母未在 counters 中定义")
            if spec["aggregation"] == "traffic_weighted_mean" and not spec.get("weight"):
                raise ConfigError(f"吞吐量 KPI {name} 缺少流量权重 weight")
        if self.sources["pm"].get("conflict_policy") not in ("quarantine_all_and_record_conflict",):
            raise ConfigError("pm.conflict_policy 必须显式配置为 quarantine_all_and_record_conflict")
        throughput = self.contracts.get("units", {}).get("throughput", {})
        if "Kbps" not in throughput.get("conversions", {}):
            raise ConfigError("units.throughput.conversions 必须包含规范单位 Kbps")

    @classmethod
    def load(cls, contracts_path: Path | str, kpi_path: Path | str) -> "ContractRegistry":
        contracts_path, kpi_path = Path(contracts_path), Path(kpi_path)
        for p in (contracts_path, kpi_path):
            if not p.exists():
                raise ConfigError(f"契约配置文件不存在: {p}")
        try:
            contracts = yaml.safe_load(contracts_path.read_text(encoding="utf-8"))
            kpis = yaml.safe_load(kpi_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"契约 YAML 解析失败: {exc}") from exc
        if not isinstance(contracts, dict) or not isinstance(kpis, dict):
            raise ConfigError("契约文件根节点必须为映射")
        return cls(contracts, kpis)

    @classmethod
    def from_settings(cls, settings: Settings) -> "ContractRegistry":
        return cls.load(settings.source_contracts_path, settings.kpi_definitions_path)

    # ---------- 契约查询 ----------
    def source(self, name: str) -> dict[str, Any]:
        return self.sources[name]

    def raw_columns(self, source: str) -> list[str]:
        return list(self.sources[source]["raw_columns"])

    def business_key(self, source: str) -> list[str]:
        return list(self.sources[source]["business_key"])

    def conflict_policy(self, source: str) -> str:
        return str(self.sources[source]["conflict_policy"])

    def exact_duplicate_policy(self, source: str) -> str:
        return str(self.sources[source]["exact_duplicate_policy"])

    def critical_dimensions(self, source: str) -> list[str]:
        return list(self.sources[source].get("critical_dimensions", []))

    def throughput_config(self) -> dict[str, Any]:
        return dict(self.contracts["units"]["throughput"])

    def throughput_factors(self) -> dict[str, float]:
        return {str(k): float(v) for k, v in self.throughput_config()["conversions"].items()}

    def time_config(self) -> dict[str, Any]:
        return dict(self.contracts["time"])

    # ---------- KPI 查询 ----------
    @property
    def kpi_names(self) -> list[str]:
        return list(self._kpis.keys())

    def kpi(self, name: str) -> dict[str, Any]:
        return self._kpis[name]

    def kpis(self) -> dict[str, dict[str, Any]]:
        return self._kpis

    def counters(self) -> dict[str, dict[str, Any]]:
        return self._counters

    def counter_names(self) -> list[str]:
        return list(self._counters.keys())

    def counter_checks(self) -> list[dict[str, Any]]:
        return self._counter_checks

    @property
    def ratio_kpis(self) -> list[str]:
        return [k for k, v in self._kpis.items() if v["aggregation"] == "ratio_recomputed"]

    def derived_kpis(self) -> list[str]:
        return [k for k, v in self._kpis.items() if v["aggregation"] == "ratio_recomputed"]

    def weight_for(self, kpi: str) -> str | None:
        return self._kpis[kpi].get("weight")

    def flatten_kpi_rows(self) -> list[dict[str, Any]]:
        """注册到 SQLite kpi_mappings 表。"""
        rows: list[dict[str, Any]] = []
        for name, spec in self._kpis.items():
            rows.append(
                {
                    "kpi": name,
                    "label": spec.get("label", name),
                    "kind": spec.get("kind", ""),
                    "canonical_unit": spec.get("canonical_unit", spec.get("unit", "")),
                    "raw_unit": spec.get("unit", ""),
                    "source_system": spec.get("source_system", ""),
                    "reported_column": spec.get("reported_column", spec.get("raw_column", "")),
                    "raw_unit_column": spec.get("raw_unit_column", ""),
                    "numerator": spec.get("numerator", ""),
                    "denominator": spec.get("denominator", ""),
                    "weight": spec.get("weight") or "",
                    "aggregation": spec.get("aggregation", ""),
                    "formula": spec.get("formula", ""),
                    "valid_min": spec.get("valid_min"),
                    "valid_max": spec.get("valid_max"),
                    "techs_json": _json(spec.get("techs", [])),
                    "missing_policy": spec.get("missing_policy", ""),
                    "version": self.kpi_version,
                }
            )
        for name, spec in self._counters.items():
            rows.append(
                {
                    "kpi": f"counter:{name}",
                    "label": spec.get("label", name),
                    "kind": "counter",
                    "canonical_unit": spec.get("unit", ""),
                    "raw_unit": spec.get("unit", ""),
                    "source_system": self.sources["pm"].get("source_system", "OSS-PM"),
                    "reported_column": name,
                    "raw_unit_column": "",
                    "numerator": "",
                    "denominator": "",
                    "weight": "",
                    "aggregation": "sum",
                    "formula": f"SUM({name})",
                    "valid_min": spec.get("valid_min"),
                    "valid_max": spec.get("valid_max"),
                    "techs_json": _json(spec.get("techs", [])),
                    "missing_policy": "counter_from_raw",
                    "version": self.kpi_version,
                }
            )
        return rows


def _json(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
