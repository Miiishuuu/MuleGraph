# MuleGraph Feature & Test Matrix

| Feature | Test ID | Description | Status |
|---------|---------|-------------|--------|
| Data cleaning | T-D1 | Self-transfers and invalid rows dropped | PASS |
| Data ordering | T-D2 | Stable chronological sort by timestamp | PASS |
| Time split | T-D3 | Equal-length non-overlapping train/test windows | PASS |
| Zero label leakage | T-D4 | Labels never appear in feature columns | PASS |
| CSV robustness | T-D5 | CSV with UTF-8 BOM and repeated header parses | PASS |
| Rule R1 (fan-in) | T-F1 | Planted fan-in of 12 senders fires R1 | PASS |
| Rule R3 (pass-through) | T-F2 | Planted in/out pair within 20 min at 95% counted | PASS |
| Rule R5 (cycle) | T-F3 | Planted 3-cycle with increasing timestamps detected | PASS |
| False-positive guard | T-F4 | Busy hub over 5 days (14 senders) does NOT fire R1 | PASS |
| Incremental == Full | T-F5 | Touched-account features match full-window features (1e-6) | PASS |
| Missing side handling | T-F6 | Sends-only and receives-only accounts have no NaN | PASS |
| Evaluation metrics | T-M1 | evaluate() yields 1.0 on perfect score, ~prevalence on constant | PASS |
| Training pipeline | T-M2 | train_all on demo data writes artifacts and meta.source == demo | PASS |
| Ablation study | T-M3 | Ablation table contains expected model rows | PASS |
| Optional PyTorch | T-M4 | App and training work when torch import is blocked | PASS |
| DB schema & version | T-DB1 | Schema creates cleanly and PRAGMA user_version == 1 | PASS |
| DB deduplication | T-DB2 | Duplicate transaction is ignored and counted | PASS |
| DB foreign keys | T-DB3 | Foreign keys cascade on case delete | PASS |
| DB audit trail | T-DB4 | Every mutation writes an audit_log row | PASS |
| DB concurrency | T-DB5 | 8 threads x 50 inserts end with 400 rows, no lock errors | PASS |
| DB SQLi resilience | T-DB6 | SQL-injection strings stored literally and harmless | PASS |
| DB restart persistence | T-DB7 | New Engine on same DB sees earlier live transactions | PASS |
| Engine burst alerts | T-E1 | Burst of 12 senders raises 1 alert; dedupe suppresses second burst | PASS |
| Engine late events | T-E2 | Late event older than window start stored as skipped_old | PASS |
| Engine replay states | T-E3 | Replay start/pause/resume/reset state transitions | PASS |
| Engine replay isolation | T-E4 | Replay does not persist transactions to SQLite | PASS |
| Engine latency | T-E5 | 500-transaction batch scores in under 3 s | PASS |
| API GET endpoints | T-A1 | Every GET endpoint returns 200 with documented keys | PASS |
| API 404 handling | T-A2 | Unknown account returns 404 with detail message | PASS |
| API 422 validation | T-A3 | Invalid transaction returns 422 | PASS |
| API 413 batch limit | T-A4 | Batch over 5000 rows returns 413 | PASS |
| API CSV upload | T-A5 | Good, BOM, and partially invalid CSV upload handling | PASS |
| API WebSocket alerts | T-A6 | WebSocket receives alert after POSTed burst | PASS |
| API alert PATCH | T-A7 | PATCH alert status persists in DB | PASS |
| API case lifecycle | T-A8 | Create -> note -> status change -> close with audit trail | PASS |
| API settings validation | T-A9 | PUT /api/settings enforces ranges | PASS |
| API CSV formula safety | T-A10 | CSV exports neutralize =cmd\|... cells | PASS |
| API JSON safety | T-A11 | JSON responses never contain NaN or Infinity | PASS |
| API reset confirmation | T-A12 | reset-live requires confirm:true | PASS |
| Frontend asset links | T-W1 | Every script/link path in index.html exists | PASS |
| Frontend API contract | T-W2 | Every /api/... string in web/js resolves to OpenAPI route | PASS |
| Frontend XSS hygiene | T-W3 | No innerHTML with variables, no eval | PASS |
| Frontend page modules | T-W4 | Every page module exports render() | PASS |
| Frontend router coverage | T-W5 | Router has a route for every nav item | PASS |
| E2E browser (optional) | T-E2E1..4 | Playwright UI flows (skipped: playwright not installed) | SKIP |
