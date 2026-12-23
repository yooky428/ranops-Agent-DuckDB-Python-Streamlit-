"""AgentOps Gold 语义层：在现有精选表层上建立规范视图，不重复实现 ETL。

- `agentops.kpi_hourly`：统一 KPI、计数器别名、单位/口径元数据与 data_version；
- `agentops.cell_config_history` / `agentops.cell_neighbor_history`：有效期区间 [valid_from, valid_to)；
- `agentops.alarm_episode`：RDC 告警区间（原始文本只作为 untrusted_text 展示）；
- 其余上下文视图（cell、dq_issue、anomaly_hourly、event_case、recommendation）同样携带 data_version。
"""

from __future__ import annotations

from typing import Any

import duckdb
import yaml

from ranops.config import Settings
from ranops.errors import ConfigError

AGENTOPS_SCHEMA = "agentops"

def _sql_lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _contract_version(settings: Settings) -> tuple[str, str]:
    try:
        contracts = yaml.safe_load(settings.source_contracts_path.read_text(encoding="utf-8")) or {}
        kpis = yaml.safe_load(settings.kpi_definitions_path.read_text(encoding="utf-8")) or {}
        return str(contracts.get("version", "0")), str(kpis.get("version", "0"))
    except Exception:
        return "0", "0"


def data_version(settings: Settings) -> str:
    """确定性数据版本：种子 + 起始日 + 天数 + 契约/KPI 版本。"""
    manifest = settings.read_manifest()
    seed = manifest.get("seed", "na")
    start = str(manifest.get("start_date", "na")).replace("-", "")
    days = manifest.get("days", "na")
    contract_v, kpi_v = _contract_version(settings)
    return f"dv-{seed}-{start}-{days}d-c{contract_v}-k{kpi_v}"


def _kpi_hourly_select(dv: str) -> str:
    cols = [
        "ts_utc", "date", "local_hour", "cell_id", "tech", "band",
        "resource_utilization_rate", "availability_rate", "access_success_rate", "ho_success_rate", "drop_rate",
        "dl_thpt_kbps", "ul_thpt_kbps", "dl_traffic_mb", "ul_traffic_mb", "active_users",
        "coverage_dbm", "quality_db", "interference_dbm",
        "res_used", "res_available", "avail_minutes", "total_minutes",
        "access_successes", "access_attempts", "ho_successes", "ho_attempts", "drop_abnormal", "drop_total",
        "ho_successes AS ho_success_count", "ho_attempts AS ho_attempt_count",
        "drop_abnormal AS drop_count", "drop_total AS drop_attempt_count",
        "access_successes AS access_success_count", "access_attempts AS access_attempt_count",
        "metric_missing_resource_utilization_rate", "metric_missing_availability_rate",
        "metric_missing_access_success_rate", "metric_missing_ho_success_rate", "metric_missing_drop_rate",
        "metric_missing_dl_thpt_kbps", "metric_missing_ul_thpt_kbps", "metric_missing_dl_traffic_mb",
        "metric_missing_ul_traffic_mb", "metric_missing_active_users", "metric_missing_coverage_dbm",
        "metric_missing_quality_db", "metric_missing_interference_dbm",
        "imputed_resource_utilization_rate", "imputed_availability_rate", "imputed_access_success_rate",
        "imputed_ho_success_rate", "imputed_drop_rate", "imputed_dl_thpt_kbps", "imputed_ul_thpt_kbps",
        "imputed_dl_traffic_mb", "imputed_ul_traffic_mb", "imputed_active_users", "imputed_coverage_dbm",
        "imputed_quality_db", "imputed_interference_dbm",
        "is_added_row", "is_imputed_any", "has_unfilled_gap", "has_unfilled_metric",
        "cm_version_id", "cm_effective_from", "cm_effective_to", "cm_exported_at", "cm_is_stale",
        "tilt_deg", "azimuth_deg", "tx_power_dbm", "antenna_height_m", "pci", "tac",
        "neighbor_version_id", "neighbor_effective_from", "neighbor_effective_to", "neighbor_count", "neighbor_ids",
        "alarm_total_cnt", "alarm_critical_cnt", "alarm_major_cnt", "alarm_outage_cnt", "alarm_neighbor_cnt",
        "alarm_interference_cnt", "alarm_congestion_cnt", "alarm_transport_cnt", "alarm_hardware_cnt",
        "alarm_availability_cnt", "alarm_other_cnt", "alarm_codes",
    ]
    return ",\n        ".join(cols) + f",\n        {_sql_lit(dv)}::VARCHAR AS data_version"


def _ddl(settings: Settings, dv: str) -> list[str]:
    lit = _sql_lit(dv)
    return [
        f'CREATE SCHEMA IF NOT EXISTS "{AGENTOPS_SCHEMA}"',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".kpi_hourly AS
    SELECT
        {_kpi_hourly_select(dv)}
    FROM main.cell_hourly''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".cell_config_history AS
    SELECT
        cm_version_id AS config_version_id,
        version_id,
        cell_id,
        tech,
        band,
        valid_from,
        NULLIF(valid_to, '') AS valid_to,
        effective_from,
        effective_to,
        exported_at,
        ingested_at,
        last_exported_at,
        tilt_deg,
        azimuth_deg,
        tx_power_dbm,
        antenna_height_m,
        pci,
        tac,
        site_id,
        config_hash,
        prev_config_hash,
        prev_version_id,
        {lit}::VARCHAR AS data_version
    FROM main.cm_config_history''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".cell_neighbor_history AS
    SELECT
        neighbor_version_id,
        version_id,
        cell_id,
        tech,
        band,
        valid_from,
        NULLIF(valid_to, '') AS valid_to,
        effective_from,
        effective_to,
        exported_at,
        ingested_at,
        last_exported_at,
        neighbor_ids,
        neighbor_count,
        neighbor_hash,
        added_neighbors,
        removed_neighbors,
        {lit}::VARCHAR AS data_version
    FROM main.cm_neighbor_history''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".alarm_episode AS
    SELECT
        r.alarm_id,
        r.cell_id,
        c.tech,
        c.band,
        r.alarm_code,
        r.alarm_name,
        r.alarm_category AS category,
        r.severity,
        r.alarm_start_ts AS start_time,
        r.alarm_end_ts AS clear_time,
        r.alarm_start_ts,
        r.alarm_end_ts,
        r.duration_minutes,
        r.is_open,
        r.is_known_code,
        r.source_system,
        r.text AS untrusted_text,
        {lit}::VARCHAR AS data_version
    FROM main.rdc_alarms r
    LEFT JOIN main.cells c ON c.cell_id = r.cell_id''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".cell AS
    SELECT *, {lit}::VARCHAR AS data_version FROM main.cells''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".dq_issue AS
    SELECT *, {lit}::VARCHAR AS data_version FROM main.dq_issues''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".anomaly_hourly AS
    SELECT *, {lit}::VARCHAR AS data_version FROM main.anomaly_hourly''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".event_case AS
    SELECT *, {lit}::VARCHAR AS data_version FROM main.event_cases''',
        f'''CREATE OR REPLACE VIEW "{AGENTOPS_SCHEMA}".recommendation AS
    SELECT *, {lit}::VARCHAR AS data_version FROM main.recommendations''',
    ]


def ensure_agentops_views(settings: Settings) -> list[str]:
    """重建 agentops 语义视图（仅视图定义，不复制/改写上游数据）。"""
    if not settings.duckdb_path.exists():
        raise ConfigError(f"DuckDB 数据库不存在: {settings.duckdb_path}，请先运行流水线")
    dv = data_version(settings)
    con = duckdb.connect(str(settings.duckdb_path))
    try:
        for sql in _ddl(settings, dv):
            con.execute(sql)
    finally:
        con.close()
    return list(REQUIRED_COLUMNS.keys())


REQUIRED_COLUMNS: dict[str, list[str]] = {
    "kpi_hourly": [
        "ts_utc", "cell_id", "tech", "band", "drop_count", "drop_attempt_count",
        "ho_success_count", "ho_attempt_count", "data_version",
    ],
    "cell_config_history": [
        "config_version_id", "cell_id", "tech", "valid_from", "valid_to", "exported_at", "data_version",
    ],
    "cell_neighbor_history": [
        "neighbor_version_id", "cell_id", "tech", "valid_from", "valid_to", "neighbor_ids", "data_version",
    ],
    "alarm_episode": [
        "alarm_id", "alarm_code", "severity", "start_time", "clear_time", "category", "cell_id", "data_version",
    ],
    "cell": ["cell_id", "tech", "data_version"],
    "dq_issue": ["dq_id", "issue_type", "date", "data_version"],
    "anomaly_hourly": ["ts_utc", "cell_id", "metric", "is_anomaly", "data_version"],
    "event_case": ["event_id", "cell_id", "start_ts", "end_ts", "data_version"],
    "recommendation": ["recommendation_id", "event_id", "rule_id", "data_version"],
}


def validate_agentops_contract(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """校验必需视图/字段与 data_version 完整性；失败抛出 ConfigError。"""
    problems: list[str] = []
    table_status: dict[str, Any] = {}
    for table, required in REQUIRED_COLUMNS.items():
        cols = {
            str(r[0])
            for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
                [AGENTOPS_SCHEMA, table],
            ).fetchall()
        }
        if not cols:
            problems.append(f"缺少视图 {AGENTOPS_SCHEMA}.{table}")
            table_status[table] = {"exists": False, "missing_columns": required, "rows": 0}
            continue
        missing = [c for c in required if c not in cols]
        if missing:
            problems.append(f"{AGENTOPS_SCHEMA}.{table} 缺少字段: {missing}")
        rows = int(con.execute(f'SELECT COUNT(*) FROM "{AGENTOPS_SCHEMA}"."{table}"').fetchone()[0])
        if "data_version" in cols:
            bad = int(
                con.execute(
                    f'SELECT COUNT(*) FROM "{AGENTOPS_SCHEMA}"."{table}" WHERE data_version IS NULL OR data_version = ?',
                    [""],
                ).fetchone()[0]
            )
            if bad:
                problems.append(f"{AGENTOPS_SCHEMA}.{table} 有 {bad} 行缺少 data_version")
        table_status[table] = {"exists": True, "missing_columns": missing, "rows": rows}
    if problems:
        raise ConfigError("AgentOps 数据契约校验失败: " + "; ".join(problems))
    return {"ok": True, "schema": AGENTOPS_SCHEMA, "tables": table_status}


def contract_report(settings: Settings) -> dict[str, Any]:
    con = duckdb.connect(str(settings.duckdb_path), read_only=True)
    try:
        report = validate_agentops_contract(con)
        report["data_version"] = data_version(settings)
        return report
    finally:
        con.close()
