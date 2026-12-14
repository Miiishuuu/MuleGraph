# MuleGraph Bug Log

Every bug encountered during milestone verification, root cause, fix, and regression test is recorded here.

| ID | Symptom | Root Cause | Fix | Regression Test |
|----|---------|------------|-----|-----------------|
| BUG-001 | `AttributeError: 'Pandas' object has no attribute '_day'` in `detect_motifs` | `DataFrame.itertuples()` renames leading-underscore column `_day` to positional field | Renamed temporary grouping column `_day` to `tx_day` in `core/rules.py` | `test_f1_planted_fan_in_fires_r1`, `test_f5_incremental_equals_full_window_features` |
| BUG-002 | `ModuleNotFoundError: No module named 'core'` when running `python scripts/make_demo_data.py` | Running a script inside `scripts/` puts `scripts/` on `sys.path[0]` instead of repo root | Added repo root insertion into `sys.path` in `scripts/make_demo_data.py` | `test_d1_demo_script_importable` (and CLI smoke run) |
