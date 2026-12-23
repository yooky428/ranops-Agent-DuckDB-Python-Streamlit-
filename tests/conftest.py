from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from ranops.agent.tools import RanopsToolkit
from ranops.config import Settings
from ranops.contracts import ContractRegistry
from ranops.pipeline import run_pipeline
from ranops.simulator.generate import generate_data
from ranops.storage.dictionary import DataDictionary


@pytest.fixture(scope="session")
def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def env(tmp_path_factory: pytest.TempPathFactory, project_root: Path) -> SimpleNamespace:
    """会话级端到端环境：生成默认 50 小区 × 30 天数据并运行完整流水线（含日报）。"""
    tmp = tmp_path_factory.mktemp("ranops_e2e")
    settings = Settings(root=project_root, data_dir=tmp / "data", reports_dir=tmp / "reports", logs_dir=tmp / "logs")
    gen = generate_data(settings)
    summary = run_pipeline(settings, mode="all")
    return SimpleNamespace(settings=settings, root=project_root, tmp=tmp, gen=gen, summary=summary)


@pytest.fixture(scope="session")
def dictionary(env: SimpleNamespace) -> DataDictionary:
    return DataDictionary.load(env.settings.dictionary_path)


@pytest.fixture(scope="session")
def contracts(env: SimpleNamespace) -> ContractRegistry:
    return ContractRegistry.from_settings(env.settings)


@pytest.fixture(scope="session")
def anomaly_cfg(env: SimpleNamespace) -> dict:
    return yaml.safe_load(env.settings.anomaly_config_path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def rules_cfg(env: SimpleNamespace) -> dict:
    return yaml.safe_load(env.settings.rules_path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def toolkit(env: SimpleNamespace) -> RanopsToolkit:
    return RanopsToolkit(env.settings)


@pytest.fixture(scope="session")
def gold(env: SimpleNamespace) -> dict[str, pd.DataFrame]:
    g = env.settings.gold_dir
    silver = env.settings.silver_dir
    return {
        "events": pd.read_parquet(g / "event_cases" / "part.parquet"),
        "recommendations": pd.read_parquet(g / "recommendations" / "part.parquet"),
        "evidence": pd.read_parquet(g / "evidence" / "part.parquet"),
        "dq": pd.read_parquet(g / "dq_issues"),
        "cell_hourly_1205": pd.read_parquet(g / "cell_hourly" / "dt=2026-12-05" / "part.parquet"),
        "pm_silver": pd.read_parquet(silver / "pm_hourly"),
        "rdc_alarms": pd.read_parquet(silver / "rdc_alarms"),
        "rdc_hourly": pd.read_parquet(silver / "rdc_alarm_hourly"),
        "quarantine_records": pd.read_parquet(g / "quarantine_records"),
        "step_metrics": pd.read_parquet(g / "etl_step_metrics"),
        "lineage": pd.read_parquet(g / "mapping_lineage"),
        "aggregates": pd.read_parquet(g / "kpi_aggregates"),
        "cm_history": pd.read_parquet(silver / "cm_config_history" / "part.parquet"),
        "nb_history": pd.read_parquet(silver / "cm_neighbor_history" / "part.parquet"),
        "audit": pd.read_parquet(g / "etl_step_audit"),
        "trend": pd.read_parquet(g / "cell_daily_trend"),
    }
