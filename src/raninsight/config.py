"""项目路径与全局常量。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

DEFAULT_SEED = 20261217
DEFAULT_START_DATE = "2026-11-18"
DEFAULT_DAYS = 30
DEFAULT_REPORT_DATE = "2026-12-17"
TECH_COUNTS = {"LTE": 20, "NR": 18, "GSM": 12}
LOCAL_OFFSET_HOURS = 8
RULE_VERSION = "1.0.0"
DICTIONARY_VERSION = "1.0.0"

PM_METRICS = [
    "throughput_kbps",
    "prb_utilization",
    "rsrp_dbm",
    "sinr_db",
    "drop_rate",
    "ho_success_rate",
    "users",
    "traffic_mb",
]


def _find_root() -> Path:
    import os

    env = os.environ.get("RANINSIGHT_ROOT")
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
    root: Path | None = None
    data_dir: Path | None = None
    reports_dir: Path | None = None
    logs_dir: Path | None = None
    config_dir: Path | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve() if self.root else _find_root()
        self.data_dir = Path(self.data_dir).expanduser().resolve() if self.data_dir else self.root / "data"
        self.reports_dir = Path(self.reports_dir).expanduser().resolve() if self.reports_dir else self.root / "reports"
        self.logs_dir = Path(self.logs_dir).expanduser().resolve() if self.logs_dir else self.root / "logs"
        self.config_dir = Path(self.config_dir).expanduser().resolve() if self.config_dir else self.root / "config"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def bronze_dir(self) -> Path:
        return self.data_dir / "bronze"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def quarantine_dir(self) -> Path:
        return self.data_dir / "quarantine"

    @property
    def ground_truth_dir(self) -> Path:
        return self.data_dir / "ground_truth"

    @property
    def metadata_db(self) -> Path:
        return self.data_dir / "metadata.db"

    @property
    def manifest_path(self) -> Path:
        return self.raw_dir / "manifest.json"

    @property
    def dictionary_path(self) -> Path:
        return self.config_dir / "data_dictionary.yaml"

    @property
    def rules_path(self) -> Path:
        return self.config_dir / "rules.yaml"

    @property
    def docs_dir(self) -> Path:
        return self.root / "docs"

    def ensure_dirs(self) -> None:
        for p in (
            self.data_dir, self.raw_dir, self.bronze_dir, self.processed_dir,
            self.quarantine_dir, self.ground_truth_dir, self.reports_dir, self.logs_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)

    def read_manifest(self) -> dict:
        import json

        if not self.manifest_path.exists():
            return {"seed": DEFAULT_SEED, "start_date": DEFAULT_START_DATE, "days": DEFAULT_DAYS, "report_date": DEFAULT_REPORT_DATE}
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def sim_dates(self) -> list[date]:
        m = self.read_manifest()
        start = date.fromisoformat(m["start_date"])
        return [start + timedelta(days=i) for i in range(int(m["days"]))]
