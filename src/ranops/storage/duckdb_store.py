"""DuckDB 查询层：把 Parquet 湖泊注册为视图，提供只读参数化查询。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import duckdb
import pandas as pd

from ranops.config import Settings
from ranops.logging_utils import get_logger, log_event

# view 名称 -> (层目录属性, 数据集目录名, 是否按 dt 分区)
VIEW_SPECS: dict[str, tuple[str, str, bool]] = {
    "pm_hourly": ("silver_dir", "pm_hourly", True),
    "cm_config_history": ("silver_dir", "cm_config_history", False),
    "cm_neighbor_history": ("silver_dir", "cm_neighbor_history", False),
    "cm_config_versions_all": ("silver_dir", "cm_config_versions_all", True),
    "cm_neighbor_versions_all": ("silver_dir", "cm_neighbor_versions_all", True),
    "rdc_alarms": ("silver_dir", "rdc_alarms", True),
    "rdc_alarm_hourly": ("silver_dir", "rdc_alarm_hourly", True),
    "cells": ("silver_dir", "cells", False),
    "cell_hourly": ("gold_dir", "cell_hourly", True),
    "anomaly_hourly": ("gold_dir", "anomaly_hourly", True),
    "cell_daily_trend": ("gold_dir", "cell_daily_trend", True),
    "sustained_anomalies": ("gold_dir", "sustained_anomalies", True),
    "dq_issues": ("gold_dir", "dq_issues", True),
    "etl_step_metrics": ("gold_dir", "etl_step_metrics", True),
    "etl_step_audit": ("gold_dir", "etl_step_audit", True),
    "quarantine_records": ("gold_dir", "quarantine_records", True),
    "mapping_lineage": ("gold_dir", "mapping_lineage", True),
    "kpi_aggregates": ("gold_dir", "kpi_aggregates", True),
    "event_cases": ("gold_dir", "event_cases", False),
    "recommendations": ("gold_dir", "recommendations", False),
    "evidence": ("gold_dir", "evidence", False),
}


def _glob_sql(settings: Settings, base_attr: str, dataset: str, partitioned: bool) -> str:
    base: Path = getattr(settings, base_attr) / dataset
    if partitioned:
        pattern = (base / "dt=*" / "part.parquet").as_posix()
        return f"read_parquet('{pattern}', hive_partitioning=true, union_by_name=true)"
    pattern = (base / "part.parquet").as_posix()
    return f"read_parquet('{pattern}', union_by_name=true)"


def refresh_views(settings: Settings) -> list[str]:
    """重建 DuckDB 只读分析视图（写入 catalog，不复制数据）。"""
    logger = get_logger("storage.duckdb")
    settings.duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    con = duckdb.connect(str(settings.duckdb_path))
    try:
        for view, (base_attr, dataset, partitioned) in VIEW_SPECS.items():
            base: Path = getattr(settings, base_attr) / dataset
            if partitioned:
                exists = base.exists() and any(base.glob("dt=*/part.parquet"))
            else:
                exists = (base / "part.parquet").exists()
            con.execute(f'DROP VIEW IF EXISTS "{view}"')
            if exists:
                con.execute(f'CREATE VIEW "{view}" AS SELECT * FROM {_glob_sql(settings, base_attr, dataset, partitioned)}')
                created.append(view)
    finally:
        con.close()
    # AgentOps Copilot 语义视图（仅投影/别名，不重复 ETL）；基础视图存在时同步重建
    try:
        from ranops.copilot.gold import ensure_agentops_views

        ensure_agentops_views(settings)
    except Exception as exc:  # noqa: BLE001 - 语义层失败不阻断既有平台视图
        log_event(logger, "agentops views not refreshed", level=30, error=f"{type(exc).__name__}: {exc}")
    log_event(logger, "duckdb views refreshed", views=created)
    return created


class DuckDBReader:
    """只读 DuckDB 连接封装。每次查询短暂打开连接，避免与流水线写入争用。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        if not self.settings.duckdb_path.exists():
            raise FileNotFoundError(f"DuckDB 数据库不存在: {self.settings.duckdb_path}，请先运行流水线")
        con = duckdb.connect(str(self.settings.duckdb_path), read_only=True)
        try:
            yield con
        finally:
            con.close()

    def views(self) -> list[str]:
        if not self.settings.duckdb_path.exists():
            return []
        with self.connect() as con:
            rows = con.execute("SELECT view_name FROM duckdb_views() WHERE NOT internal ORDER BY view_name").fetchall()
        return [r[0] for r in rows]

    def query(self, sql: str, params: list[Any] | tuple[Any, ...] | None = None) -> pd.DataFrame:
        with self.connect() as con:
            cur = con.execute(sql, list(params) if params is not None else None)
            df = cur.fetchdf()
            cur.close()
            return df

    def scalar(self, sql: str, params: list[Any] | tuple[Any, ...] | None = None) -> Any:
        with self.connect() as con:
            row = con.execute(sql, list(params) if params is not None else None).fetchone()
            return row[0] if row else None
