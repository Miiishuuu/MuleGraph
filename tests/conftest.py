"""Shared pytest fixtures for MuleGraph tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.db import Database
from core.models import train_all
from scripts.make_demo_data import generate_demo_csv


@pytest.fixture
def tmp_db(tmp_path: Path) -> Database:
    """Provide an initialized temporary SQLite Database and close connections after the test."""
    db = Database(tmp_path / "test_mulegraph.db")
    db.init_schema()
    yield db
    db.close()


@pytest.fixture(scope="session")
def demo_artifacts(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate demo CSV and train read-only artifacts once per test session."""
    tmp_dir = tmp_path_factory.mktemp("session_artifacts")
    csv_path = tmp_dir / "DEMO_Trans.csv"
    generate_demo_csv(csv_path, seed=7)
    art_dir = tmp_dir / "artifacts"
    train_all(csv=csv_path, out_dir=art_dir, use_sage=False, db_path=tmp_dir / "train.db")
    return art_dir
