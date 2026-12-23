"""结构化 JSON 日志。"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_RESERVED = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "message",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            try:
                json.dumps(value, ensure_ascii=False)
                payload[key] = value
            except (TypeError, ValueError):
                payload[key] = repr(value)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(log_dir: Path, level: str = "INFO", *, console: bool = True) -> logging.Logger:
    """配置根 logger：JSON 文件始终写入；控制台仅输出 WARNING 以上，避免污染 CLI 输出。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ranops")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    log_file = (log_dir / "ranops.jsonl").resolve()
    has_file = any(
        isinstance(h, logging.FileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_file
        for h in logger.handlers
    )
    if not has_file:
        for h in list(logger.handlers):
            if isinstance(h, logging.FileHandler) and getattr(h, "_ranops_handler", False):
                logger.removeHandler(h)
                h.close()
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(JsonFormatter())
        fh._ranops_handler = True  # type: ignore[attr-defined]
        logger.addHandler(fh)
    if console and not any(getattr(h, "_ranops_console", False) for h in logger.handlers):
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.WARNING)
        sh.setFormatter(JsonFormatter())
        sh._ranops_console = True  # type: ignore[attr-defined]
        logger.addHandler(sh)
    return logger


def get_logger(name: str = "ranops") -> logging.Logger:
    if name == "ranops" or name.startswith("ranops."):
        return logging.getLogger(name)
    return logging.getLogger(f"ranops.{name}")


def log_event(logger: logging.Logger, message: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, message, extra=fields)
