"""SQLite 元数据控制面：流水线运行、ETL 审计、字典注册、规则版本、Agent 审计与评测记录。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ranops.config import Settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    command TEXT NOT NULL,
    mode TEXT,
    target_date TEXT,
    cutoff_date TEXT,
    seed INTEGER,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms REAL,
    summary_json TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS etl_step_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    target_date TEXT NOT NULL,
    dataset TEXT NOT NULL,
    step TEXT NOT NULL,
    step_order INTEGER,
    rows_before INTEGER,
    rows_after INTEGER,
    repaired INTEGER,
    quarantined INTEGER,
    added INTEGER,
    issues_detected INTEGER,
    issue_ratio REAL,
    duration_ms REAL,
    status TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_step_runs_run ON etl_step_runs(run_id);
CREATE TABLE IF NOT EXISTS etl_step_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    target_date TEXT NOT NULL,
    dataset TEXT NOT NULL,
    step TEXT NOT NULL,
    step_order INTEGER,
    rows_before INTEGER,
    rows_after INTEGER,
    repaired INTEGER,
    quarantined INTEGER,
    conflicts INTEGER,
    added INTEGER,
    issues_detected INTEGER,
    issue_ratio REAL,
    duration_ms REAL,
    status TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_step_metrics_run ON etl_step_metrics(run_id);
CREATE TABLE IF NOT EXISTS kpi_mappings (
    kpi TEXT PRIMARY KEY,
    label TEXT,
    kind TEXT,
    canonical_unit TEXT,
    raw_unit TEXT,
    source_system TEXT,
    reported_column TEXT,
    raw_unit_column TEXT,
    numerator TEXT,
    denominator TEXT,
    weight TEXT,
    aggregation TEXT,
    formula TEXT,
    valid_min REAL,
    valid_max REAL,
    techs_json TEXT,
    missing_policy TEXT,
    version TEXT
);
CREATE TABLE IF NOT EXISTS contract_registry (
    name TEXT PRIMARY KEY,
    version TEXT,
    path TEXT,
    content_json TEXT,
    registered_at TEXT
);
CREATE TABLE IF NOT EXISTS dataset_versions (
    dataset TEXT NOT NULL,
    target_date TEXT NOT NULL,
    path TEXT,
    row_count INTEGER,
    content_hash TEXT,
    run_id TEXT,
    updated_at TEXT,
    PRIMARY KEY (dataset, target_date)
);
CREATE TABLE IF NOT EXISTS data_dictionary (
    dataset TEXT NOT NULL,
    field TEXT NOT NULL,
    raw_field TEXT,
    kind TEXT,
    label TEXT,
    source_system TEXT,
    unit TEXT,
    canonical_unit TEXT,
    allowed_units_json TEXT,
    valid_min REAL,
    valid_max REAL,
    valid_range TEXT,
    formula TEXT,
    techs_json TEXT,
    missing_policy TEXT,
    description TEXT,
    version TEXT,
    PRIMARY KEY (dataset, field)
);
CREATE TABLE IF NOT EXISTS rule_registry (
    rule_id TEXT PRIMARY KEY,
    version TEXT,
    name TEXT,
    category TEXT,
    description TEXT,
    active INTEGER,
    config_hash TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS quarantine_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset TEXT,
    target_date TEXT,
    path TEXT,
    row_count INTEGER,
    reasons_json TEXT,
    run_id TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS watermarks (
    dataset TEXT PRIMARY KEY,
    last_date TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_audit (
    audit_id TEXT PRIMARY KEY,
    asked_at TEXT NOT NULL,
    question TEXT,
    intent TEXT,
    plan_json TEXT,
    tool_calls_json TEXT,
    answer TEXT,
    cited_evidence_json TEXT,
    verifier_json TEXT,
    status TEXT,
    refused INTEGER,
    llm_used INTEGER,
    duration_ms REAL,
    workflow_json TEXT
);
CREATE TABLE IF NOT EXISTS evaluation_runs (
    eval_id TEXT PRIMARY KEY,
    run_at TEXT NOT NULL,
    metrics_json TEXT,
    report_path TEXT,
    status TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, sort_keys=True)


class MetadataStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.path = settings.metadata_db

    @contextmanager
    def connect(self, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if read_only:
            uri = f"file:{self.path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10)
        else:
            conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            if not read_only:
                conn.commit()
        except Exception:
            if not read_only:
                conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_audit)").fetchall()}
            if "workflow_json" not in cols:
                conn.execute("ALTER TABLE agent_audit ADD COLUMN workflow_json TEXT")

    def register_contracts(self, contracts: Any, kpi_rows: list[dict[str, Any]]) -> tuple[str, str]:
        """显式登记 source_contracts / kpi_definitions 版本与 KPI 映射（单位、分子分母、聚合、权重）。"""
        self.init_schema()
        with self.connect() as conn:
            for name, version, path, payload in (
                ("source_contracts", contracts.contract_version, self.settings.source_contracts_path, contracts.contracts),
                ("kpi_definitions", contracts.kpi_version, self.settings.kpi_definitions_path, contracts.kpis_raw),
            ):
                conn.execute(
                    """INSERT INTO contract_registry (name, version, path, content_json, registered_at) VALUES (?,?,?,?,?)
                       ON CONFLICT(name) DO UPDATE SET version=excluded.version, path=excluded.path,
                         content_json=excluded.content_json, registered_at=excluded.registered_at""",
                    (name, version, str(path), _json(payload), _now()),
                )
            conn.execute("DELETE FROM kpi_mappings")
            cols = [
                "kpi", "label", "kind", "canonical_unit", "raw_unit", "source_system", "reported_column", "raw_unit_column",
                "numerator", "denominator", "weight", "aggregation", "formula", "valid_min", "valid_max", "techs_json",
                "missing_policy", "version",
            ]
            conn.executemany(
                f"INSERT INTO kpi_mappings ({','.join(cols)}) VALUES ({','.join(['?'] * len(cols))})",
                [tuple(r.get(c) for c in cols) for r in kpi_rows],
            )
        return contracts.contract_version, contracts.kpi_version

    # ---------- 字典与规则注册 ----------
    def register_dictionary(self, rows: list[dict[str, Any]]) -> None:
        self.init_schema()
        cols = [
            "dataset", "field", "raw_field", "kind", "label", "source_system", "unit", "canonical_unit",
            "allowed_units_json", "valid_min", "valid_max", "valid_range", "formula", "techs_json",
            "missing_policy", "description", "version",
        ]
        with self.connect() as conn:
            conn.execute("DELETE FROM data_dictionary")
            conn.executemany(
                f"INSERT INTO data_dictionary ({','.join(cols)}) VALUES ({','.join(['?'] * len(cols))})",
                [tuple(r.get(c) for c in cols) for r in rows],
            )

    def register_rules(self, rules_cfg: dict[str, Any]) -> str:
        self.init_schema()
        version = str(rules_cfg.get("version", "0.0.0"))
        config_hash = hashlib.sha256(_json(rules_cfg).encode("utf-8")).hexdigest()[:16]
        entries: list[dict[str, Any]] = []
        for rule in rules_cfg.get("rules", []):
            entries.append(
                {
                    "rule_id": rule["id"], "name": rule["name"], "category": rule["category"],
                    "description": rule.get("description", ""),
                }
            )
        for special_key, desc in (("dq_rule", "数据质量问题规则"), ("insufficiency_rule", "证据不足规则（不输出无依据诊断）")):
            special = rules_cfg.get(special_key)
            if special:
                entries.append(
                    {"rule_id": special["id"], "name": special["name"], "category": special["category"], "description": desc}
                )
        with self.connect() as conn:
            for e in entries:
                conn.execute(
                    """INSERT INTO rule_registry (rule_id, version, name, category, description, active, config_hash, updated_at)
                       VALUES (?,?,?,?,?,1,?,?)
                       ON CONFLICT(rule_id) DO UPDATE SET
                         version=excluded.version, name=excluded.name, category=excluded.category,
                         description=excluded.description, active=1, config_hash=excluded.config_hash,
                         updated_at=excluded.updated_at""",
                    (e["rule_id"], version, e["name"], e["category"], e["description"], config_hash, _now()),
                )
        return version

    # ---------- 流水线运行 ----------
    def start_run(self, command: str, mode: str, target_date: str | None, cutoff_date: str | None, seed: int) -> str:
        self.init_schema()
        run_id = f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO pipeline_runs (run_id, command, mode, target_date, cutoff_date, seed, status, started_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (run_id, command, mode, target_date, cutoff_date, seed, "running", _now()),
            )
        return run_id

    def finish_run(
        self, run_id: str, status: str, *, duration_ms: float, summary: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """UPDATE pipeline_runs SET status=?, finished_at=?, duration_ms=?, summary_json=?, error=? WHERE run_id=?""",
                (status, _now(), round(float(duration_ms), 3), _json(summary or {}), error, run_id),
            )

    def record_step(
        self,
        run_id: str,
        target_date: str,
        dataset: str,
        step: str,
        step_order: int,
        *,
        rows_before: int,
        rows_after: int,
        repaired: int = 0,
        quarantined: int = 0,
        added: int = 0,
        issues_detected: int = 0,
        issue_ratio: float = 0.0,
        duration_ms: float = 0.0,
        status: str = "ok",
        conflicts: int = 0,
        notes: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO etl_step_runs
                   (run_id, target_date, dataset, step, step_order, rows_before, rows_after, repaired,
                    quarantined, added, issues_detected, issue_ratio, duration_ms, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, target_date, dataset, step, step_order, int(rows_before), int(rows_after),
                    int(repaired), int(quarantined), int(added), int(issues_detected), round(float(issue_ratio), 6),
                    round(float(duration_ms), 3), status, _now(),
                ),
            )
            conn.execute(
                """INSERT INTO etl_step_metrics
                   (run_id, target_date, dataset, step, step_order, rows_before, rows_after, repaired,
                    quarantined, conflicts, added, issues_detected, issue_ratio, duration_ms, status, notes, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, target_date, dataset, step, step_order, int(rows_before), int(rows_after),
                    int(repaired), int(quarantined), int(conflicts), int(added), int(issues_detected),
                    round(float(issue_ratio), 6), round(float(duration_ms), 3), status, notes, _now(),
                ),
            )

    def upsert_dataset_version(
        self, dataset: str, target_date: str, path: Path | str, row_count: int, content_hash: str, run_id: str
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO dataset_versions (dataset, target_date, path, row_count, content_hash, run_id, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(dataset, target_date) DO UPDATE SET
                     path=excluded.path, row_count=excluded.row_count, content_hash=excluded.content_hash,
                     run_id=excluded.run_id, updated_at=excluded.updated_at""",
                (dataset, target_date, str(path), int(row_count), content_hash, run_id, _now()),
            )

    def record_quarantine(
        self, dataset: str, target_date: str, path: Path | str, row_count: int, reasons: dict[str, int], run_id: str
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO quarantine_index (dataset, target_date, path, row_count, reasons_json, run_id, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (dataset, target_date, str(path), int(row_count), _json(reasons), run_id, _now()),
            )

    def set_watermark(self, dataset: str, last_date: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO watermarks (dataset, last_date, updated_at) VALUES (?,?,?)
                   ON CONFLICT(dataset) DO UPDATE SET last_date=excluded.last_date, updated_at=excluded.updated_at""",
                (dataset, last_date, _now()),
            )

    # ---------- Agent / Evaluation 审计 ----------
    def log_agent_interaction(self, record: dict[str, Any]) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO agent_audit
                   (audit_id, asked_at, question, intent, plan_json, tool_calls_json, answer, cited_evidence_json,
                    verifier_json, status, refused, llm_used, duration_ms, workflow_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.get("audit_id") or f"AGT-{uuid.uuid4().hex[:12]}",
                    record.get("asked_at") or _now(),
                    record.get("question", ""),
                    record.get("intent", ""),
                    _json(record.get("plan", {})),
                    _json(record.get("tool_calls", [])),
                    record.get("answer", ""),
                    _json(record.get("cited_evidence_ids", [])),
                    _json(record.get("verification", {})),
                    record.get("status", "ok"),
                    int(bool(record.get("refused", False))),
                    int(bool(record.get("llm_used", False))),
                    float(record.get("duration_ms", 0.0)),
                    _json(record.get("workflow", [])),
                ),
            )

    def record_evaluation(self, eval_id: str, metrics: dict[str, Any], report_path: str, status: str = "ok") -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO evaluation_runs (eval_id, run_at, metrics_json, report_path, status)
                   VALUES (?,?,?,?,?)""",
                (eval_id, _now(), _json(metrics), report_path, status),
            )


class MetadataReader:
    """只读元数据读取，供 Dashboard 与 Agent 使用。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        if not self.settings.metadata_db.exists():
            return []
        uri = f"file:{self.settings.metadata_db}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def latest_pipeline_run(self) -> dict[str, Any] | None:
        rows = self.query("SELECT * FROM pipeline_runs ORDER BY started_at DESC LIMIT 1")
        return rows[0] if rows else None

    def rule_version(self) -> str:
        rows = self.query("SELECT version FROM rule_registry ORDER BY updated_at DESC LIMIT 1")
        return rows[0]["version"] if rows else "unknown"

    def dictionary_version(self) -> str:
        rows = self.query("SELECT version FROM data_dictionary ORDER BY version DESC LIMIT 1")
        return rows[0]["version"] if rows else "unknown"

    def dataset_versions(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM dataset_versions ORDER BY dataset, target_date")
