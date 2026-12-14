"""Offline training CLI for MuleGraph."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.config import ARTIFACTS_DIR, DEMO_CSV_PATH
from core.models import train_all


def main() -> int:
    parser = argparse.ArgumentParser(description="Train MuleGraph XGBoost and optional GraphSAGE models.")
    parser.add_argument("--csv", default=str(DEMO_CSV_PATH), help="Path to IBM-AML-format CSV")
    parser.add_argument("--out", default=str(ARTIFACTS_DIR), help="Output artifacts directory")
    parser.add_argument("--days", type=float, default=None, help="Limit to first N days of CSV")
    parser.add_argument("--max-rows", type=int, default=None, help="Limit maximum CSV rows read")
    parser.add_argument("--no-sage", action="store_true", help="Disable optional GraphSAGE training")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"Error: CSV file not found: {csv_path}", file=sys.stderr)
        return 1

    try:
        meta = train_all(
            csv=csv_path,
            out_dir=args.out,
            days=args.days,
            max_rows=args.max_rows,
            use_sage=not args.no_sage,
        )
    except Exception as exc:
        print(f"Error during training: {exc}", file=sys.stderr)
        return 1

    k = meta["k"]
    print(f"Trained MuleGraph ({meta['source']}) -> {args.out} | test_accounts={meta['n_accounts']} | positives={meta['n_positive']} | torch={meta['torch_used']}")
    print(f"{'Model':<36} {'PR-AUC':>9} {'Rec@1%FPR':>11} {f'Prec@{k}':>10}")
    print("-" * 70)
    for row in meta["metrics_table"]:
        print(
            f"{row['model']:<36} "
            f"{row['PR-AUC']:>9.4f} "
            f"{row['Recall@1%FPR']:>11.4f} "
            f"{row[f'Precision@{k}']:>10.4f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
