"""Pure PyTorch 2-layer GraphSAGE model with lazy optional torch import."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.config import (
    RANDOM_SEED,
    SAGE_DROPOUT,
    SAGE_EPOCHS,
    SAGE_HIDDEN_DIM,
    SAGE_LR,
    SAGE_MAX_ACCOUNTS,
    SAGE_WEIGHT_DECAY,
)

logger = logging.getLogger(__name__)


def _try_import_torch() -> Any | None:
    """Import torch lazily so the app works without PyTorch installed."""
    try:
        import torch
        import torch.nn as nn
        import torch.nn.functional as F

        return torch, nn, F
    except Exception as exc:  # pragma: no cover - exercised when torch missing
        logger.warning("PyTorch unavailable (%s); skipping GraphSAGE.", exc)
        return None


def is_torch_available() -> bool:
    """Return True if torch can be imported in this environment."""
    return _try_import_torch() is not None


def _build_edge_index(edges_df: pd.DataFrame, acc_to_idx: dict[str, int], torch: Any) -> Any:
    """Build bidirectional edge_index tensor [2, E] for accounts in acc_to_idx."""
    if edges_df.empty:
        n = len(acc_to_idx)
        self_idx = torch.arange(n, dtype=torch.long)
        return torch.stack([self_idx, self_idx], dim=0)

    src_mapped = edges_df["src"].map(acc_to_idx)
    dst_mapped = edges_df["dst"].map(acc_to_idx)
    valid = src_mapped.notna() & dst_mapped.notna()
    if not valid.any():
        n = len(acc_to_idx)
        self_idx = torch.arange(n, dtype=torch.long)
        return torch.stack([self_idx, self_idx], dim=0)

    u = src_mapped.loc[valid].astype(np.int64).to_numpy()
    v = dst_mapped.loc[valid].astype(np.int64).to_numpy()
    pairs = np.unique(
        np.vstack([np.column_stack([u, v]), np.column_stack([v, u])]),
        axis=0,
    )
    return torch.tensor(pairs.T, dtype=torch.long)


def _create_net(in_dim: int, nn: Any, F: Any, torch: Any) -> Any:
    class SAGELayer(nn.Module):
        def __init__(self, i: int, o: int) -> None:
            super().__init__()
            self.ls = nn.Linear(i, o)
            self.ln = nn.Linear(i, o)

        def forward(self, x: Any, ei: Any) -> Any:
            src, dst = ei
            agg = torch.zeros_like(x).index_add_(0, dst, x[src])
            deg = (
                torch.zeros(x.size(0), device=x.device)
                .index_add_(0, dst, torch.ones(src.size(0), device=x.device))
                .clamp(min=1)
                .unsqueeze(1)
            )
            return self.ls(x) + self.ln(agg / deg)

    class GraphSAGE(nn.Module):
        def __init__(self, feat_dim: int) -> None:
            super().__init__()
            self.sage1 = SAGELayer(feat_dim, SAGE_HIDDEN_DIM)
            self.sage2 = SAGELayer(SAGE_HIDDEN_DIM, 2)
            self.drop = nn.Dropout(SAGE_DROPOUT)
            self.register_buffer("feat_mean", torch.zeros(feat_dim, dtype=torch.float32))
            self.register_buffer("feat_std", torch.ones(feat_dim, dtype=torch.float32))

        def forward(self, x: Any, ei: Any) -> Any:
            h = F.relu(self.sage1(x, ei))
            h = self.drop(h)
            return self.sage2(h, ei)

    return GraphSAGE(in_dim)


def train_sage(
    feats: pd.DataFrame,
    edges: pd.DataFrame,
    y: pd.Series,
    epochs: int = SAGE_EPOCHS,
) -> dict[str, Any] | None:
    """Train a 2-layer pure-PyTorch GraphSAGE classifier; returns model bundle or None."""
    imported = _try_import_torch()
    if imported is None or feats.empty:
        return None
    torch, nn, F = imported

    try:
        torch.manual_seed(RANDOM_SEED)
        rng = np.random.default_rng(RANDOM_SEED)

        work_feats = feats
        work_y = y.reindex(work_feats.index, fill_value=0)
        if len(work_feats) > SAGE_MAX_ACCOUNTS:
            pos_idx = work_y.index[work_y == 1]
            neg_idx = work_y.index[work_y == 0]
            neg_cap = max(1, SAGE_MAX_ACCOUNTS - len(pos_idx))
            sampled_neg = rng.choice(neg_idx.to_numpy(), size=min(neg_cap, len(neg_idx)), replace=False)
            keep_idx = pos_idx.union(pd.Index(sampled_neg))
            work_feats = work_feats.loc[keep_idx]
            work_y = work_y.loc[keep_idx]

        n_pos = int((work_y == 1).sum())
        n_neg = int((work_y == 0).sum())
        if n_pos == 0:
            logger.warning("No positive labels for GraphSAGE training; skipping.")
            return None

        acc_to_idx = {str(acc): i for i, acc in enumerate(work_feats.index)}
        ei = _build_edge_index(edges, acc_to_idx, torch)

        x_np = work_feats.to_numpy(dtype=np.float32)
        mean = x_np.mean(axis=0)
        std = x_np.std(axis=0)
        std = np.where(std < 1e-6, 1.0, std).astype(np.float32)
        x_norm = (x_np - mean) / std

        x_t = torch.tensor(x_norm, dtype=torch.float32)
        y_t = torch.tensor(work_y.to_numpy(dtype=np.int64), dtype=torch.long)

        net = _create_net(x_t.shape[1], nn, F, torch)
        net.feat_mean.copy_(torch.tensor(mean, dtype=torch.float32))
        net.feat_std.copy_(torch.tensor(std, dtype=torch.float32))

        pos_weight = float(n_neg) / float(max(n_pos, 1))
        criterion = nn.CrossEntropyLoss(
            weight=torch.tensor([1.0, pos_weight], dtype=torch.float32)
        )
        optimizer = torch.optim.Adam(
            net.parameters(), lr=SAGE_LR, weight_decay=SAGE_WEIGHT_DECAY
        )

        net.train()
        for _ in range(epochs):
            optimizer.zero_grad()
            logits = net(x_t, ei)
            loss = criterion(logits, y_t)
            loss.backward()
            optimizer.step()

        net.eval()
        return {
            "net": net,
            "mean": mean.tolist(),
            "std": std.tolist(),
            "feature_names": list(work_feats.columns),
        }
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.warning("GraphSAGE training failed (%s); falling back to XGBoost.", exc)
        return None


def score_sage(
    model: dict[str, Any] | None,
    feats: pd.DataFrame,
    edges: pd.DataFrame,
) -> pd.Series:
    """Compute positive-class probabilities from a trained GraphSAGE bundle."""
    if model is None or feats.empty:
        return pd.Series(np.zeros(len(feats), dtype=np.float32), index=feats.index, name="risk_sage")

    imported = _try_import_torch()
    if imported is None:
        return pd.Series(np.zeros(len(feats), dtype=np.float32), index=feats.index, name="risk_sage")
    torch, _, F = imported

    net = model["net"]
    mean = np.asarray(model["mean"], dtype=np.float32)
    std = np.asarray(model["std"], dtype=np.float32)
    acc_to_idx = {str(acc): i for i, acc in enumerate(feats.index)}
    ei = _build_edge_index(edges, acc_to_idx, torch)

    x_np = feats.to_numpy(dtype=np.float32)
    x_norm = (x_np - mean) / np.where(std < 1e-6, 1.0, std)
    x_t = torch.tensor(x_norm, dtype=torch.float32)

    net.eval()
    with torch.no_grad():
        logits = net(x_t, ei)
        probs = F.softmax(logits, dim=1)[:, 1].cpu().numpy().astype(np.float32)
    return pd.Series(probs, index=feats.index, name="risk_sage")


def save_sage(model: dict[str, Any], path: str | Path) -> None:
    """Save GraphSAGE weights and normalization stats to a .pt file."""
    imported = _try_import_torch()
    if imported is None:
        return
    torch, _, _ = imported
    torch.save(
        {
            "state_dict": model["net"].state_dict(),
            "mean": model["mean"],
            "std": model["std"],
            "feature_names": model["feature_names"],
        },
        str(path),
    )
