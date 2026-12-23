"""ETL 审计与数据质量问题记录的公共结构。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import pandas as pd

from ranops.config import fmt_ts, utc_now

DQ_SEVERITY = {
    "schema_error": "high",
    "illegal_ratio": "high",
    "illegal_value": "high",
    "stale_cm": "high",
    "unknown_alarm_code": "high",
    "conflict": "high",
    "illegal_timestamp": "medium",
    "timestamp_invalid": "medium",
    "timestamp_misaligned": "medium",
    "missing": "medium",
    "duplicate": "low",
    "unit_mixed": "medium",
    "metric_missing": "medium",
}

DQ_COLUMNS = [
    "dq_id", "dataset", "date", "issue_type", "cell_id", "ts_utc", "column",
    "detail", "raw_value", "action", "source_file", "severity",
]

STEP_METRIC_COLUMNS = [
    "run_id", "target_date", "dataset", "step", "step_order", "rows_before", "rows_after", "repaired",
    "quarantined", "conflicts", "added", "issues_detected", "issue_ratio", "duration_ms", "status", "notes",
]

QUARANTINE_COLUMNS = [
    "quarantine_id", "dataset", "date", "step", "reason", "issue_type", "cell_id", "ts_utc",
    "source_file", "detail", "record_json",
]


@dataclass
class StepAudit:
    target_date: str
    dataset: str
    step: str
    step_order: int
    rows_before: int
    rows_after: int
    repaired: int = 0
    quarantined: int = 0
    conflicts: int = 0
    added: int = 0
    issues_detected: int = 0
    duration_ms: float = 0.0
    status: str = "ok"
    notes: str = ""
    run_id: str = ""
    issue_ratio: float = field(init=False)

    def __post_init__(self) -> None:
        denom = max(int(self.rows_before), 1)
        self.issue_ratio = round(float(self.issues_detected) / denom, 6)
        self.duration_ms = round(float(self.duration_ms), 3)

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d["run_id"] = self.run_id
        return d


class StepTimer:
    def __init__(self) -> None:
        self._t0 = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0


def norm_ts(value: Any) -> str:
    """统一时间戳字符串为 UTC ISO-8601（秒精度，带 Z）。"""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    try:
        ts = pd.Timestamp(s)
        if pd.isna(ts):
            return s
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        return fmt_ts(ts.to_pydatetime())
    except Exception:
        return s


def make_dq_issue(
    *,
    dataset: str,
    date: str,
    issue_type: str,
    cell_id: Any,
    ts_utc: Any,
    column: str,
    detail: str,
    raw_value: Any = "",
    action: str = "",
    source_file: str = "",
) -> dict[str, Any]:
    ts_norm = norm_ts(ts_utc) if ts_utc not in (None, "") else ""
    cell = "" if cell_id is None or (isinstance(cell_id, float) and pd.isna(cell_id)) else str(cell_id)
    raw_s = "" if raw_value is None else str(raw_value)
    if len(raw_s) > 300:
        raw_s = raw_s[:300]
    key = "|".join([dataset, date, issue_type, cell, ts_norm, column, source_file, detail, raw_s])
    dq_id = "DQ-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12].upper()
    return {
        "dq_id": dq_id,
        "dataset": dataset,
        "date": date,
        "issue_type": issue_type,
        "cell_id": cell,
        "ts_utc": ts_norm,
        "column": column,
        "detail": detail,
        "raw_value": raw_s,
        "action": action,
        "source_file": source_file,
        "severity": DQ_SEVERITY.get(issue_type, "medium"),
    }


def empty_dq_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=DQ_COLUMNS)


def empty_step_metrics_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=STEP_METRIC_COLUMNS)


def empty_quarantine_records_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=QUARANTINE_COLUMNS)


def _scalar_str(v: Any) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v)


def make_quarantine_record(
    *, dataset: str, date: str, step: str, reason: str, issue_type: str, row: dict[str, Any] | pd.Series | Any,
    cell_id: Any = None, ts_utc: Any = None, source_file: Any = None, detail: str = "",
) -> dict[str, Any]:
    """生成一条标准化隔离记录（保留原始行 JSON，显式记录步骤/原因/问题类型）。"""
    import json

    if isinstance(row, pd.Series):
        row_dict = {str(k): _scalar_str(v) for k, v in row.items()}
    elif isinstance(row, dict):
        row_dict = {str(k): _scalar_str(v) for k, v in row.items()}
    else:
        row_dict = {"value": _scalar_str(row)}
    record_json = json.dumps(row_dict, ensure_ascii=False, sort_keys=True)
    rec_cell = _scalar_str(cell_id if cell_id is not None else row_dict.get("cell_id", ""))
    rec_ts = norm_ts(ts_utc if ts_utc is not None else row_dict.get("ts_utc", row_dict.get("ts", "")))
    rec_src = _scalar_str(source_file if source_file is not None else row_dict.get("_source_file", ""))
    key = "|".join([dataset, date, step, reason, issue_type, rec_cell, rec_ts, rec_src, detail, record_json])
    qid = "QR-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12].upper()
    return {
        "quarantine_id": qid, "dataset": dataset, "date": date, "step": step, "reason": reason,
        "issue_type": issue_type, "cell_id": rec_cell, "ts_utc": rec_ts, "source_file": rec_src,
        "detail": detail, "record_json": record_json,
    }


def quarantine_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return empty_quarantine_records_frame()
    return pd.DataFrame(rows)[QUARANTINE_COLUMNS].drop_duplicates(subset=["quarantine_id"]).sort_values(
        ["date", "dataset", "step", "issue_type", "quarantine_id"]
    ).reset_index(drop=True)


def concat_quarantine(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """合并隔离记录并把所有原始列统一为字符串，避免混合类型导致 Parquet 失败。"""
    frames = [f for f in frames if f is not None and len(f) > 0]
    if not frames:
        return pd.DataFrame()
    cols: list[str] = []
    for f in frames:
        for c in f.columns:
            if c not in cols:
                cols.append(c)

    def to_str(v: Any) -> str:
        if v is None:
            return ""
        try:
            if pd.isna(v):
                return ""
        except (TypeError, ValueError):
            pass
        return str(v)

    parts = []
    for f in frames:
        data = {c: (f[c].map(to_str) if c in f.columns else "") for c in cols}
        parts.append(pd.DataFrame(data, columns=cols))
    return pd.concat(parts, ignore_index=True)


def dq_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return empty_dq_frame()
    return pd.DataFrame(rows)[DQ_COLUMNS].drop_duplicates(subset=["dq_id"]).sort_values(
        ["date", "issue_type", "cell_id", "ts_utc", "dq_id"]
    ).reset_index(drop=True)


def now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
