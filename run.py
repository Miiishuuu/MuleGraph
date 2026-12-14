"""Single-command launcher: ensures demo data, trained artifacts, DB migration, and starts uvicorn."""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from app.main import create_app
from core.config import (
    ARTIFACTS_DIR,
    DB_PATH,
    DEFAULT_HOST,
    DEMO_CSV_PATH,
    PORT_CANDIDATES,
    WEB_DIR,
)
from core.db import Database, DatabaseCorruptError
from core.models import train_all
from scripts.make_demo_data import generate_demo_csv

REQUIRED_ARTIFACTS = ("meta.json", "xgb.json", "scores.parquet", "edges.parquet")


def _ensure_artifacts(artifacts_dir: Path, csv_path: Path) -> None:
    missing = [name for name in REQUIRED_ARTIFACTS if not (artifacts_dir / name).exists()]
    if not missing:
        return
    print(f"Artifacts missing ({', '.join(missing)}). Preparing demo pipeline...")
    if not csv_path.exists():
        print(f"Generating demo transactions at {csv_path}...")
        generate_demo_csv(csv_path)
    print(f"Training offline models -> {artifacts_dir}...")
    train_all(csv=csv_path, out_dir=artifacts_dir, db_path=DB_PATH)


def _ensure_database(db_path: Path, recreate: bool = False) -> None:
    if recreate and db_path.exists():
        db_path.unlink()
    db = Database(db_path)
    try:
        db.init_schema()
    except DatabaseCorruptError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if sys.stdin.isatty():
            ans = input("Recreate corrupt database? [y/N]: ").strip().lower()
            if ans == "y":
                db.close()
                db_path.unlink(missing_ok=True)
                db = Database(db_path)
                db.init_schema()
                return
        raise SystemExit(1)
    finally:
        db.close()


def _pick_port(host: str) -> int:
    for port in PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(
        f"All candidate ports {PORT_CANDIDATES[0]}-{PORT_CANDIDATES[-1]} on {host} are busy."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Start the MuleGraph prototype server.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window automatically")
    parser.add_argument("--recreate-db", action="store_true", help="Recreate SQLite database if corrupt")
    parser.add_argument("--port", type=int, default=None, help="Explicit port (defaults to first free in 8000-8010)")
    args = parser.parse_args()

    try:
        _ensure_artifacts(ARTIFACTS_DIR, DEMO_CSV_PATH)
        _ensure_database(DB_PATH, recreate=args.recreate_db)
        port = args.port if args.port is not None else _pick_port(DEFAULT_HOST)
    except Exception as exc:
        print(f"Startup error: {exc}", file=sys.stderr)
        return 1

    url = f"http://{DEFAULT_HOST}:{port}/"
    print(f"Starting MuleGraph dashboard at {url}")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    application = create_app(artifacts_dir=ARTIFACTS_DIR, db_path=DB_PATH, web_dir=WEB_DIR)
    uvicorn.run(application, host=DEFAULT_HOST, port=port, log_level="info", timeout_keep_alive=120)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
