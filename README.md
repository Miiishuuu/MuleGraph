# MuleGraph

Graph-based money-laundering and mule-ring detection prototype combining a FastAPI backend, SQLite persistence, XGBoost + optional pure-PyTorch GraphSAGE scoring, and an interactive Cytoscape.js investigation dashboard.

## Install

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
pip install -r requirements.txt
```

Optional extras:
- `torch` (CPU) enables the 2-layer pure-PyTorch GraphSAGE model during offline training. When `torch` is absent, MuleGraph automatically falls back to XGBoost + rules with all features intact.
- `playwright` enables the optional browser E2E tests in `tests/test_e2e_optional.py`.

## Commands

```bash
python scripts/fetch_assets.py                                  # optional once: vendor cytoscape.min.js
python train.py --csv data/DEMO_Trans.csv                       # offline training (--days N, --max-rows N, --no-sage)
python run.py                                                   # one-command launch (auto-trains if needed, opens browser)
python scripts/simulate_stream.py --rate 20                     # optional: stream live transactions + bursts
python selfcheck.py                                             # verify every REST & WebSocket endpoint against temp DB
pytest -q                                                       # run test suite
```

## Architecture

```
IBM-AML CSV ──> Cleaning & Time Split (40% train / 20% gap / 40% test)
                     │
                     ├──> Rules (R1-R5) + 14 Account Features (compute_features)
                     │         │
                     │         ├──> XGBoost (+ optional GraphSAGE) ──> artifacts/*.parquet, xgb.json, meta.json
                     │
                     ▼
             Live Engine (sliding window + SQLite WAL + XGBoost rescoring + deduped alerts)
                     │
                     ├──> FastAPI REST + WebSocket (/api/*, /ws/alerts)
                     └──> Cytoscape.js Vanilla ES Module Dashboard (8 views)
```

## REST & WebSocket API

| Method & Path | Purpose |
|---|---|
| `GET /api/health` | Service status, dataset source, window size, torch/DB status |
| `GET /api/overview?k=200` | Top-K KPIs (flagged, rings, internal volume, eval precision/recall) |
| `GET /api/rings?k=200&min_size=3` | Connected-component rings sorted by risk sum |
| `GET /api/rings/{id}/graph` | Cytoscape nodes & edges (`e:<n>`) with optional 1-hop neighbours |
| `GET /api/rings/{id}/case.csv` | Formula-injection-safe CSV export for a ring |
| `GET /api/accounts/{acc}` | Risk breakdown, rule hits, model drivers (`pred_contribs`), counterparties |
| `GET /api/accounts/{acc}/transactions` | Recent transfers involving account |
| `GET /api/search?q=&limit=10` | Prefix account search ordered by risk |
| `GET /api/metrics` | Offline ablation table & precision/recall vs K curve (evaluation only) |
| `POST /api/transactions` | Ingest 1..5000 live JSON transactions, rescore, emit alerts |
| `POST /api/transactions/upload` | Stream-upload CSV up to 2 GB (`utf-8-sig`, simple or 11-column IBM format) |
| `POST /api/uploads/init`, `PUT /api/uploads/{id}/chunk`, `POST /api/uploads/{id}/complete`, `GET/DELETE /api/uploads/{id}` | Chunked, resumable 2 GB CSV upload & progress polling |
| `GET /api/alerts`, `PATCH /api/alerts/{id}`, `GET /api/export/alerts.csv` | Alert queue, triage status updates, safe CSV export |
| `WS /ws/alerts` | Real-time alert stream |
| `POST /api/replay/start\|pause\|resume\|reset\|speed`, `GET /api/replay/status` | In-memory non-persisting test-window replay |
| `POST /api/cases`, `GET /api/cases`, `GET /api/cases/{id}`, `PATCH /api/cases/{id}`, `POST /api/cases/{id}/notes` | Investigation case workflow & notes |
| `GET /api/audit`, `GET /api/settings`, `PUT /api/settings`, `GET /api/db/stats`, `POST /api/admin/reset-live` | Audit log, threshold settings, DB stats, live reset |

## Database Tables (`data/mulegraph.db`)

- `transactions`: persisted `batch`/`live`/`upload` transactions with `sha1(ts|src|dst|amt)` `dedupe_key`.
- `accounts`: live-rescored account scores, bands, rule scores, and JSON features.
- `alerts`: triggered alerts (`new`, `acknowledged`, `dismissed`).
- `cases`, `case_accounts`, `case_notes`: investigator cases with `ON DELETE CASCADE` links and notes.
- `audit_log`: immutable mutation log populated in the same SQLite transaction as every write.
- `settings`: `alert_threshold` (0.50-0.99) and `alert_dedupe_minutes` (1-120).
- `model_runs`: recorded offline training runs and metrics.

## Using Your Own IBM-AML CSV

```bash
python train.py --csv path/to/HI-Small_Trans.csv --days 5
```

On 8 GB laptops, passing `--days 5` keeps peak memory comfortably under 2 GB while preserving the 40% / 20% / 40% chronological split.

## Assumptions

- Workspace root acts directly as the `mulegraph/` package root.
- `compute_features()` computes `rule_score` from strictly 1-hop account-local rules (R1-R4) so incremental feature evaluation on touched accounts equals full-window features mathematically for every account (including accounts participating in cycles). Full 3-4 hop cycle detection (R5) runs in `detect_motifs()` for explanations, ring classification, and candidate inspection.
- `DEMO_Trans.csv` timestamps start on `2022-09-01`; live test helpers and `scripts/simulate_stream.py` anchor new timestamps right after `test_range[1]` so historical test-window edges remain inside the sliding window.
- Single-process Uvicorn server (`127.0.0.1:8000..8010`) with no `reload` or multi-worker fork on Windows.
- `X-Actor` header defaults to `"analyst"` when omitted.
- Large CSV uploads up to 2 GB (`2,048 MB`) stream to disk in 4 MB chunks (`data/uploads_tmp/`), process in 200,000-row pandas chunks, bound the in-memory sliding window to 250,000 recent rows, defer secondary SQLite indexes during >25 MB bulk imports, and rescore top active accounts at completion.

## Limitations

- Synthetic demo data is generated unless you supply a real IBM-AML or custom CSV file.
- Models are trained offline in batch; live scoring runs XGBoost + local rules on the sliding in-memory window (GraphSAGE is batch-only).
- Ground-truth metrics (`Precision@K`, `Recall@K`, `ground_truth_share`) are for offline evaluation only.
- Single-process architecture with no user authentication or authorization; not connected to any live banking or payment rail (`hold_recommended` is simulated).

## Dataset Citation

Altman, E., Blanuša, J., von Niederhäusern, L., Egressy, B., Anghel, A., & Atasu, K. (2023). *Realistic Synthetic Financial Transactions for Anti-Money Laundering Models*. NeurIPS 2023 Datasets and Benchmarks Track.
