"""证据信封、稳定 JSON、确定性 evidence_id 与内存证据存储。"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

TOOL_VERSION = "copilot-1.0.0"
EVIDENCE_PREFIX = "EVC-"


def _jsonable(v: Any, ndigits: int = 6) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, str, int)):
        return v
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        r = round(f, ndigits)
        return 0.0 if r == 0 else r
    if isinstance(v, (pd.Timestamp, datetime, date)):
        if isinstance(v, pd.Timestamp):
            v = v.to_pydatetime()
        if isinstance(v, datetime):
            if v.tzinfo is not None:
                from datetime import timezone

                v = v.astimezone(timezone.utc)
                return v.strftime("%Y-%m-%dT%H:%M:%SZ")
            return v.isoformat(timespec="seconds")
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(val, ndigits) for k, val in v.items()}
    if isinstance(v, (list, tuple, set)):
        items = sorted(v, key=str) if isinstance(v, set) else v
        return [_jsonable(x, ndigits) for x in items]
    if isinstance(v, np.ndarray):
        return [_jsonable(x, ndigits) for x in v.tolist()]
    if hasattr(v, "item"):
        try:
            return _jsonable(v.item(), ndigits)
        except Exception:  # noqa: BLE001
            pass
    return str(v)


def round_floats(obj: Any, ndigits: int = 6) -> Any:
    return _jsonable(obj, ndigits)


def canonical_json(obj: Any) -> str:
    return json.dumps(round_floats(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _evidence_id(tool: str, content: dict[str, Any]) -> str:
    payload = canonical_json({"tool": tool, "content": content})
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12].upper()
    return f"{EVIDENCE_PREFIX}{digest}"


def build_envelope(
    *,
    tool: str,
    query: dict[str, Any],
    scope: dict[str, Any] | None = None,
    unit: str,
    time_window: dict[str, Any] | None = None,
    data_version: str,
    data_quality: dict[str, Any] | None = None,
    result: Any,
    warnings: list[str] | None = None,
    formula: str = "",
    definition: dict[str, Any] | None = None,
    elapsed_ms: float = 0.0,
    ok: bool = True,
) -> dict[str, Any]:
    """构造稳定证据信封；evidence_id 只由业务内容哈希得到，不含耗时。"""
    dq = dict(data_quality or {})
    dq.setdefault("status", "ok")
    dq.setdefault("issues", [])
    content = {
        "ok": bool(ok),
        "tool": tool,
        "tool_version": TOOL_VERSION,
        "query": round_floats(query),
        "scope": round_floats(scope or {}),
        "unit": unit,
        "formula": formula,
        "definition": round_floats(definition or {}),
        "time_window": round_floats(time_window or {}),
        "data_version": data_version,
        "data_quality": round_floats(dq),
        "result": round_floats(result),
        "warnings": list(warnings or []),
        "error": None,
    }
    eid = _evidence_id(tool, {k: v for k, v in content.items() if k not in ("tool_version",)})
    return {
        "evidence_id": eid,
        **content,
        "elapsed_ms": round(float(elapsed_ms), 3),
    }


def error_envelope(
    *,
    tool: str,
    query: dict[str, Any] | None,
    code: str,
    message: str,
    data_version: str,
    elapsed_ms: float = 0.0,
    details: Any = None,
) -> dict[str, Any]:
    """结构化错误信封：未知工具、非法参数、超时、上游错误都转成此结构，不抛出到工作流外。"""
    return {
        "evidence_id": None,
        "ok": False,
        "tool": str(tool),
        "tool_version": TOOL_VERSION,
        "query": round_floats(query or {}),
        "scope": {},
        "unit": "",
        "formula": "",
        "definition": {},
        "time_window": {},
        "data_version": data_version,
        "data_quality": {"status": "error", "issues": [{"code": code, "message": message}]},
        "result": None,
        "warnings": [],
        "error": {"code": code, "message": message, "details": round_floats(details) if details is not None else None},
        "elapsed_ms": round(float(elapsed_ms), 3),
    }


class EvidenceStore:
    """进程内证据表；线程安全。工具只读，证据仅保存在内存，供 Verifier 与界面追溯。"""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._lock = threading.RLock()

    def add(self, envelope: dict[str, Any]) -> dict[str, Any]:
        eid = envelope.get("evidence_id")
        if not eid:
            return envelope
        with self._lock:
            self._items[str(eid)] = envelope
            if eid not in self._order:
                self._order.append(str(eid))
        return envelope

    def get(self, evidence_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._items.get(evidence_id)

    def ids(self) -> list[str]:
        with self._lock:
            return list(self._order)

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._items[eid] for eid in self._order if eid in self._items]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def __contains__(self, evidence_id: str) -> bool:
        return self.get(evidence_id) is not None
