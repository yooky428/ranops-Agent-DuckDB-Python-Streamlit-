"""使用标准库 logging 输出控制台与文件日志。"""

from __future__ import annotations

import logging
from pathlib import Path


def get_logger() -> logging.Logger:
    return logging.getLogger("raninsight")


def setup_logging(log_dir: Path, level: str = "INFO") -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "raninsight.log").resolve()
    logger = logging.getLogger("raninsight")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    if not any(isinstance(h, logging.FileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_file for h in logger.handlers):
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z"))
        logger.addHandler(fh)
    if not any(getattr(h, "_raninsight_console", False) for h in logger.handlers):
        ch = logging.StreamHandler()
        ch.setLevel(logging.WARNING)
        ch.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
        ch._raninsight_console = True  # type: ignore[attr-defined]
        logger.addHandler(ch)
    return logger
