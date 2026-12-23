"""项目路径、时间与常量配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_SEED = 20261217
DEFAULT_START_DATE = "2026-11-18"
DEFAULT_DAYS = 30
DISPLAY_TZ_NAME = "Asia/Shanghai"
DISPLAY_TZ = ZoneInfo(DISPLAY_TZ_NAME)
UTC = timezone.utc

DATE_FMT = "%Y-%m-%d"
TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _find_root() -> Path:
    env = os.environ.get("RANOPS_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "config" / "data_dictionary.yaml").exists():
        return cwd
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "config" / "data_dictionary.yaml").exists():
        return pkg_root
    return cwd


@dataclass
class Settings:
    """运行配置。测试可通过 root / data_dir / reports_dir 注入临时目录。"""

    root: Path = field(default_factory=_find_root)
    data_dir: Path | None = None
    reports_dir: Path | None = None
    logs_dir: Path | None = None
    config_dir: Path | None = None
    truth_dir: Path | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()
        env_data = os.environ.get("RANOPS_DATA_DIR")
        env_reports = os.environ.get("RANOPS_REPORTS_DIR")
        env_logs = os.environ.get("RANOPS_LOGS_DIR")
        self.data_dir = Path(self.data_dir) if self.data_dir else (Path(env_data) if env_data else self.root / "data")
        self.reports_dir = Path(self.reports_dir) if self.reports_dir else (Path(env_reports) if env_reports else self.root / "reports")
        self.logs_dir = Path(self.logs_dir) if self.logs_dir else (Path(env_logs) if env_logs else self.root / "logs")
        self.config_dir = Path(self.config_dir) if self.config_dir else self.root / "config"
        env_truth = os.environ.get("RANOPS_TRUTH_DIR")
        # 隐藏真值默认位于业务数据目录之外（data_dir 的同级目录），ETL 业务目录不可达
        self.truth_dir = (
            Path(self.truth_dir) if self.truth_dir else (Path(env_truth) if env_truth else self.data_dir.parent / "ground_truth")
        ).resolve()

    # ---------- 目录 ----------
    @property
    def lake_dir(self) -> Path:
        return self.data_dir / "lake"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def bronze_dir(self) -> Path:
        return self.lake_dir / "bronze"

    @property
    def silver_dir(self) -> Path:
        return self.lake_dir / "silver"

    @property
    def gold_dir(self) -> Path:
        return self.lake_dir / "gold"

    @property
    def quarantine_dir(self) -> Path:
        return self.lake_dir / "quarantine"

    @property
    def metadata_db(self) -> Path:
        return self.data_dir / "metadata.db"

    @property
    def duckdb_path(self) -> Path:
        return self.data_dir / "ranops.duckdb"

    @property
    def ground_truth_dir(self) -> Path:
        """隐藏故障真值目录：始终位于 data_dir 之外。"""
        assert self.truth_dir is not None
        return self.truth_dir

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"

    @property
    def eval_report_json(self) -> Path:
        return self.reports_dir / "evaluation_report.json"

    @property
    def eval_report_md(self) -> Path:
        return self.reports_dir / "evaluation_report.md"

    @property
    def human_review_csv(self) -> Path:
        return self.eval_dir / "human_review.csv"

    @property
    def dictionary_path(self) -> Path:
        return self.config_dir / "data_dictionary.yaml"

    @property
    def anomaly_config_path(self) -> Path:
        return self.config_dir / "anomaly_config.yaml"

    @property
    def source_contracts_path(self) -> Path:
        return self.config_dir / "source_contracts.yml"

    @property
    def kpi_definitions_path(self) -> Path:
        return self.config_dir / "kpi_definitions.yml"

    @property
    def rules_path(self) -> Path:
        return self.config_dir / "rules.yaml"

    @property
    def dashboard_app(self) -> Path:
        return self.root / "dashboard" / "app.py"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.raw_dir,
            self.lake_dir,
            self.bronze_dir,
            self.silver_dir,
            self.gold_dir,
            self.quarantine_dir,
            self.ground_truth_dir,
            self.eval_dir,
            self.reports_dir,
            self.logs_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    # ---------- 仿真清单（业务可见，不含隐藏真值） ----------
    @property
    def sim_manifest_path(self) -> Path:
        return self.data_dir / "sim_manifest.json"

    def read_manifest(self) -> dict:
        import json

        if not self.sim_manifest_path.exists():
            return {
                "seed": DEFAULT_SEED,
                "start_date": DEFAULT_START_DATE,
                "days": DEFAULT_DAYS,
            }
        return json.loads(self.sim_manifest_path.read_text(encoding="utf-8"))

    @property
    def sim_start(self) -> date:
        return date.fromisoformat(self.read_manifest().get("start_date", DEFAULT_START_DATE))

    @property
    def sim_days(self) -> int:
        return int(self.read_manifest().get("days", DEFAULT_DAYS))

    @property
    def sim_end(self) -> date:
        return self.sim_start + timedelta(days=self.sim_days - 1)

    def sim_dates(self) -> list[date]:
        return [self.sim_start + timedelta(days=i) for i in range(self.sim_days)]

    def data_cutoff(self, report_date: date) -> datetime:
        """业务日（UTC 自然日）对应的数据截止时间。"""
        return datetime(report_date.year, report_date.month, report_date.day, 23, 59, 59, tzinfo=UTC)


def parse_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def fmt_ts(ts: datetime | str) -> str:
    if isinstance(ts, str):
        return ts
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    return ts.strftime(TS_FMT)


def utc_now() -> datetime:
    return datetime.now(UTC)
