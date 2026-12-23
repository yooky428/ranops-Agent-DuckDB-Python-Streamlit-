"""存储层：Parquet 数据文件 + SQLite 元数据/数据字典/ETL 审计。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from raninsight.config import Settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS data_dictionary (
    field TEXT, dataset TEXT, kpi TEXT, data_type TEXT, unit TEXT, canonical_field TEXT, canonical_unit TEXT,
    valid_range TEXT, formula TEXT, missing_policy TEXT, description TEXT, version TEXT,
    PRIMARY KEY (field, dataset)
);
CREATE TABLE IF NOT EXISTS etl_audit (
    run_id TEXT, dataset TEXT, step TEXT, step_order INTEGER, rows_before INTEGER, rows_after INTEGER,
    repaired INTEGER, quarantined INTEGER, added INTEGER, issues_detected INTEGER, issue_ratio REAL,
    duration_ms REAL, created_at TEXT
);
CREATE TABLE IF NOT EXISTS dq_issues (
    dq_id TEXT PRIMARY KEY, dataset TEXT, date TEXT, issue_type TEXT, cell_id TEXT, ts_utc TEXT, column_name TEXT,
    detail TEXT, action TEXT, source_file TEXT
);
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY, command TEXT, started_at TEXT, finished_at TEXT, status TEXT, summary_json TEXT
);
CREATE TABLE IF NOT EXISTS dataset_versions (
    dataset TEXT PRIMARY KEY, path TEXT, rows INTEGER, content_hash TEXT, updated_at TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def write_parquet(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    df.reset_index(drop=True).to_parquet(tmp, index=False, engine="pyarrow")
    tmp.replace(path)
    return path


def read_parquet(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def content_hash(df: pd.DataFrame) -> str:
    payload = df.reset_index(drop=True).to_json(orient="split", date_format="iso", force_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_dictionary_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def connect(settings: Settings) -> sqlite3.Connection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.metadata_db)
    conn.row_factory = sqlite3.Row
    return conn


def init_metadata(settings: Settings) -> None:
    with connect(settings) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


def register_dictionary(settings: Settings, dictionary: dict[str, Any]) -> None:
    init_metadata(settings)
    version = str(dictionary.get("version", "1.0.0"))
    rows = []
    for f in dictionary.get("fields", []):
        rows.append(
            (
                f["field"], f["dataset"], f.get("kpi", ""), f.get("data_type", ""), f.get("unit", ""),
                f.get("canonical_field", f["field"]), f.get("canonical_unit", f.get("unit", "")),
                str(f.get("valid_range", "")), f.get("formula", ""), f.get("missing_policy", ""), f.get("description", ""), version,
            )
        )
    with connect(settings) as conn:
        conn.execute("DELETE FROM data_dictionary")
        conn.executemany(
            "INSERT INTO data_dictionary (field, dataset, kpi, data_type, unit, canonical_field, canonical_unit, valid_range, formula, missing_policy, description, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()


def read_dictionary(settings: Settings) -> pd.DataFrame:
    with connect(settings) as conn:
        try:
            return pd.read_sql_query("SELECT * FROM data_dictionary", conn)
        except Exception:
            return pd.DataFrame()


def write_dictionary_markdown(settings: Settings, output_path: Path | None = None) -> Path:
    dictionary = load_dictionary_yaml(settings.dictionary_path)
    path = output_path or settings.docs_dir / "DATA_DICTIONARY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 数据字典（Data Dictionary）", "",
        f"- 字典版本：`{dictionary.get('version')}`",
        f"- 时区：存储 `{dictionary['timezone']['storage']}`；展示 `{dictionary['timezone']['display']}`",
        "- 单一事实来源：`config/data_dictionary.yaml`；流水线运行时同步注册到 SQLite `data/metadata.db` 的 `data_dictionary` 表。", "",
        "## 字段定义", "",
        "| 字段 | 来源 | 对应 KPI | 类型 | 单位 | 合法范围 | 计算公式 / 处理规则 | 缺失处理 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for f in dictionary.get("fields", []):
        lines.append(
            f"| `{f['field']}` | {f['dataset']} | {f.get('kpi', '')} | {f.get('data_type', '')} | {f.get('unit', '')} | {f.get('valid_range', '')} | {f.get('formula', '')} | {f.get('missing_policy', '')} |"
        )
    lines += ["", "## KPI 汇总", "", "| KPI | 来源 | 规范字段 | 单位 | 计算公式 |", "| --- | --- | --- | --- | --- |"]
    for k in dictionary.get("kpi_summary", []):
        lines.append(f"| {k['kpi']} | {k['dataset']} | `{k['canonical_field']}` | {k['unit']} | {k['formula']} |")
    lines += [
        "", "## 三种数据源说明", "",
        "- **PM（性能测量）**：小时级性能事实，包含吞吐量、PRB 利用率、RSRP、SINR、掉话率、切换成功率、用户数、话务量。",
        "- **CM（配置管理）**：按日快照的小区配置，包含发射功率、天线倾角、邻区表、频段；按 `(snapshot_date, cell_id)` 与 PM 关联。",
        "- **RDC（告警日志）**：结构化告警类型与告警文本（如“小区退服”“链路劣化”），按 `cell_id + 日期` 与 PM 异常关联。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def record_audits(settings: Settings, audits: pd.DataFrame, run_id: str) -> None:
    init_metadata(settings)
    with connect(settings) as conn:
        conn.execute("DELETE FROM etl_audit WHERE run_id = ?", (run_id,))
        for r in audits.to_dict("records"):
            conn.execute(
                """INSERT INTO etl_audit (run_id, dataset, step, step_order, rows_before, rows_after, repaired, quarantined, added,
                   issues_detected, issue_ratio, duration_ms, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id, r["dataset"], r["step"], int(r["step_order"]), int(r["rows_before"]), int(r["rows_after"]),
                 int(r["repaired"]), int(r["quarantined"]), int(r["added"]), int(r["issues_detected"]),
                 float(r["issue_ratio"]), float(r["duration_ms"]), now_iso()),
            )
        conn.commit()


def record_dq_issues(settings: Settings, dq: pd.DataFrame) -> None:
    init_metadata(settings)
    if dq.empty:
        return
    with connect(settings) as conn:
        conn.execute("DELETE FROM dq_issues")
        for r in dq.to_dict("records"):
            conn.execute(
                "INSERT OR REPLACE INTO dq_issues (dq_id, dataset, date, issue_type, cell_id, ts_utc, column_name, detail, action, source_file) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (r["dq_id"], r["dataset"], r["date"], r["issue_type"], r["cell_id"], r["ts_utc"], r["column"], r["detail"], r["action"], r["source_file"]),
            )
        conn.commit()


def start_run(settings: Settings, run_id: str, command: str) -> None:
    init_metadata(settings)
    with connect(settings) as conn:
        conn.execute("INSERT OR REPLACE INTO pipeline_runs (run_id, command, started_at, status) VALUES (?,?,?,?)", (run_id, command, now_iso(), "running"))
        conn.commit()


def finish_run(settings: Settings, run_id: str, status: str, summary: dict[str, Any]) -> None:
    with connect(settings) as conn:
        conn.execute(
            "UPDATE pipeline_runs SET finished_at=?, status=?, summary_json=? WHERE run_id=?",
            (now_iso(), status, json.dumps(summary, ensure_ascii=False, default=str), run_id),
        )
        conn.commit()


def record_dataset_version(settings: Settings, dataset: str, path: Path, rows: int, df: pd.DataFrame) -> None:
    with connect(settings) as conn:
        conn.execute(
            """INSERT INTO dataset_versions (dataset, path, rows, content_hash, updated_at) VALUES (?,?,?,?,?)
               ON CONFLICT(dataset) DO UPDATE SET path=excluded.path, rows=excluded.rows, content_hash=excluded.content_hash, updated_at=excluded.updated_at""",
            (dataset, str(path), int(rows), content_hash(df), now_iso()),
        )
        conn.commit()
