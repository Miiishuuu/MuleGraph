"""Model evaluation and training pipeline tests (T-M1 through T-M4)."""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import numpy as np
import pytest

from core.models import evaluate, train_all
from scripts.make_demo_data import generate_demo_csv


def test_m1_evaluate_perfect_and_constant() -> None:
    """T-M1: evaluate() gives 1.0 on perfect ranking and ~prevalence on constant scores."""
    y = np.array([1] * 10 + [0] * 990)
    perfect = np.array([0.99] * 10 + [0.01] * 990)
    res_perf = evaluate(y, perfect, k=10)
    assert res_perf["PR-AUC"] == pytest.approx(1.0)
    assert res_perf["Recall@1%FPR"] == pytest.approx(1.0)
    assert res_perf["Precision@10"] == pytest.approx(1.0)

    const = np.full(1000, 0.5)
    res_const = evaluate(y, const, k=10)
    assert res_const["PR-AUC"] == pytest.approx(0.01, abs=1e-6)


def test_m2_and_m3_train_all_writes_artifacts_and_ablation(tmp_path: Path) -> None:
    """T-M2 & T-M3: train_all on demo CSV writes artifacts, meta.source=='demo', and ablation rows."""
    csv_path = tmp_path / "DEMO_Trans.csv"
    generate_demo_csv(csv_path, seed=7)
    out_dir = tmp_path / "artifacts"
    db_path = tmp_path / "test.db"

    meta = train_all(csv=csv_path, out_dir=out_dir, use_sage=True, db_path=db_path)

    assert meta["source"] == "demo"
    assert (out_dir / "xgb.json").exists()
    assert (out_dir / "meta.json").exists()
    assert (out_dir / "scores.parquet").exists()
    assert (out_dir / "edges.parquet").exists()

    loaded_meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    assert loaded_meta["source"] == "demo"
    models = [row["model"] for row in loaded_meta["metrics_table"]]
    assert "Rules only" in models
    assert "XGBoost: raw features" in models
    assert "XGBoost: + graph features + rules" in models
    assert "MuleGraph ensemble" in models


def test_m4_works_with_torch_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-M4: training completes cleanly with XGBoost only when torch import is blocked."""
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "torch" or name.startswith("torch."):
            raise ImportError("Simulated missing torch")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    csv_path = tmp_path / "DEMO_Trans.csv"
    generate_demo_csv(csv_path, seed=7)
    out_dir = tmp_path / "artifacts_notorch"
    db_path = tmp_path / "notorch.db"

    meta = train_all(csv=csv_path, out_dir=out_dir, use_sage=True, db_path=db_path)
    assert meta["torch_used"] is False
    assert (out_dir / "xgb.json").exists()
    assert not (out_dir / "sage.pt").exists()
    models = [row["model"] for row in meta["metrics_table"]]
    assert "GraphSAGE" not in models
    assert "MuleGraph ensemble" in models
