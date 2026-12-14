"""Central configuration constants and path definitions for MuleGraph."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ARTIFACTS_DIR = BASE_DIR / "artifacts"
WEB_DIR = BASE_DIR / "web"
DB_PATH = DATA_DIR / "mulegraph.db"
DEMO_CSV_PATH = DATA_DIR / "DEMO_Trans.csv"

# Data cleaning and splitting
TRAIN_TEST_SPLIT_FRAC = 0.4

# Rule thresholds (Section 5)
FAN_IN_THRESHOLD = 10
FAN_OUT_THRESHOLD = 10
PASSTHRU_WINDOW_MIN = 30
PASSTHRU_RATIO_MIN = 0.8
PASSTHRU_RATIO_MAX = 1.0
PASSTHRU_MIN_COUNT = 3
LOW_RETENTION_RATIO_MIN = 0.8
LOW_RETENTION_RATIO_MAX = 1.0
LOW_RETENTION_MIN_IN_CNT = 5
CYCLE_MIN_LEN = 3
CYCLE_MAX_LEN = 4
CYCLE_WINDOW_HOURS = 6
CYCLE_CANDIDATE_CAP = 300
CYCLE_MAX_RESULTS = 200
RULE_TX_ID_CAP = 20

# Features (exact order required across training and live scoring)
FEATURE_NAMES = [
    "out_cnt",
    "out_sum",
    "out_mean",
    "n_receivers",
    "in_cnt",
    "in_sum",
    "in_mean",
    "n_senders",
    "out_in_ratio",
    "fan_in_day",
    "fan_out_day",
    "burst_hr",
    "passthru_cnt",
    "rule_score",
]
RAW_FEATURE_NAMES = ["out_cnt", "out_sum", "in_cnt", "in_sum"]
LOG1P_FEATURES = ["out_sum", "in_sum", "out_mean", "in_mean"]

# Risk bands (Section 7)
RISK_HIGH_THRESHOLD = 0.8
RISK_MEDIUM_THRESHOLD = 0.5

# Models and artifacts (Section 6)
RANDOM_SEED = 42
SAGE_MAX_ACCOUNTS = 150_000
SAGE_HIDDEN_DIM = 64
SAGE_DROPOUT = 0.3
SAGE_LR = 1e-3
SAGE_WEIGHT_DECAY = 5e-4
SAGE_EPOCHS = 150
TOP_SCORES_PARQUET = 20_000
TOP_EDGES_ACCOUNTS = 3_000

# Live engine & API limits (Sections 9, 10)
MAX_BATCH_SIZE = 5000
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB (2048 MB)
UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB configurable chunk size (5-10 MB range)
UPLOAD_STREAM_READ_BYTES = 1024 * 1024  # 1 MB server streaming buffer
CSV_PROCESS_CHUNK_ROWS = 200_000
MAX_WINDOW_ROWS = 250_000
MAX_CONCURRENT_UPLOADS = 2
UPLOAD_SESSION_TIMEOUT_SECONDS = 3600
UPLOAD_TEMP_DIR = DATA_DIR / "uploads_tmp"
REPORTS_DIR = DATA_DIR / "reports"
MAX_ALERTS_MEMORY = 1000
DEFAULT_ALERT_THRESHOLD = 0.7
DEFAULT_CRITICAL_THRESHOLD = 0.9
DEFAULT_AUTO_SIMULATED_FREEZE = False
DEFAULT_ALERT_DEDUPE_MINUTES = 15
ALERT_THRESHOLD_MIN = 0.5
ALERT_THRESHOLD_MAX = 0.99
CRITICAL_THRESHOLD_MIN = 0.75
CRITICAL_THRESHOLD_MAX = 0.99
ALERT_DEDUPE_MIN = 1
ALERT_DEDUPE_MAX = 120
DEFAULT_K = 200
DEFAULT_MIN_RING_SIZE = 3
DEFAULT_ACTOR = "analyst"
TEXT_MAX_LEN = 2000

# SQLite schema
SCHEMA_VERSION = 4

# Server
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
PORT_CANDIDATES = list(range(8000, 8011))


def risk_band(score: float) -> str:
    """Map a risk score in [0, 1] to High, Medium, or Low."""
    if score >= RISK_HIGH_THRESHOLD:
        return "High"
    if score >= RISK_MEDIUM_THRESHOLD:
        return "Medium"
    return "Low"
