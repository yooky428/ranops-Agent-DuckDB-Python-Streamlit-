from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from raninsight.config import Settings
from raninsight.pipeline import run_pipeline
from raninsight.simulator import generate_data

REPO_ROOT = Path(__file__).resolve().parents[1]


def copy_config(root: Path) -> None:
    (root / "config").mkdir(parents=True, exist_ok=True)
    for name in ("data_dictionary.yaml", "rules.yaml"):
        shutil.copy(REPO_ROOT / "config" / name, root / "config" / name)


@pytest.fixture(scope="session")
def full_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Settings, dict]:
    root = tmp_path_factory.mktemp("raninsight_full")
    copy_config(root)
    settings = Settings(root=root)
    generate_data(settings)
    summary = run_pipeline(settings)
    return settings, summary


@pytest.fixture(scope="session")
def small_raw(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    root = tmp_path_factory.mktemp("raninsight_small")
    copy_config(root)
    settings = Settings(root=root)
    generate_data(settings, days=3)
    return settings
