"""Parquet 湖泊读写工具：按 dt=YYYY-MM-DD 分区、原子覆盖写、确定性内容哈希。"""

from __future__ import annotations

import hashlib
import os
from datetime import date
from pathlib import Path
from typing import Iterable

import pandas as pd


def dt_dir(base_dir: Path, dataset: str, day: date | str) -> Path:
    d = day.isoformat() if isinstance(day, date) else str(day)
    return base_dir / dataset / f"dt={d}"


def write_parquet_atomic(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    df.to_parquet(tmp, index=False, engine="pyarrow")
    os.replace(tmp, path)


def write_partition(df: pd.DataFrame, base_dir: Path, dataset: str, day: date | str, filename: str = "part.parquet") -> Path:
    path = dt_dir(base_dir, dataset, day) / filename
    write_parquet_atomic(df.reset_index(drop=True), path)
    return path


def write_dataset(dir_path: Path, df: pd.DataFrame, filename: str = "part.parquet") -> Path:
    path = dir_path / filename
    write_parquet_atomic(df.reset_index(drop=True), path)
    return path


def list_partition_dates(base_dir: Path, dataset: str) -> list[str]:
    root = base_dir / dataset
    if not root.exists():
        return []
    dates = []
    for child in root.iterdir():
        if child.is_dir() and child.name.startswith("dt=") and any(child.glob("*.parquet")):
            dates.append(child.name[3:])
    return sorted(dates)


def read_partition(base_dir: Path, dataset: str, day: date | str) -> pd.DataFrame:
    path = dt_dir(base_dir, dataset, day) / "part.parquet"
    if not path.exists():
        return pd.DataFrame()
    return pd.read_parquet(path)


def read_table(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_parquet(path)


def read_dataset(
    base_dir: Path,
    dataset: str,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
) -> pd.DataFrame:
    dates = list_partition_dates(base_dir, dataset)
    if date_from is not None:
        lo = date_from.isoformat() if isinstance(date_from, date) else str(date_from)
        dates = [d for d in dates if d >= lo]
    if date_to is not None:
        hi = date_to.isoformat() if isinstance(date_to, date) else str(date_to)
        dates = [d for d in dates if d <= hi]
    frames: list[pd.DataFrame] = []
    for d in dates:
        path = base_dir / dataset / f"dt={d}" / "part.parquet"
        if path.exists():
            frame = pd.read_parquet(path)
            if "dt" not in frame.columns:
                frame["dt"] = d
            frames.append(frame)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def content_hash(df: pd.DataFrame) -> str:
    """对业务表内容计算确定性哈希（用于幂等校验）。"""
    if df is None or df.empty:
        return hashlib.sha256(b"empty").hexdigest()
    payload = df.to_json(orient="split", date_format="iso", force_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sql_in_list(values: Iterable[str]) -> str:
    """仅用于受控枚举值拼接（非用户输入）。"""
    return ",".join("'" + str(v).replace("'", "''") + "'" for v in values)
