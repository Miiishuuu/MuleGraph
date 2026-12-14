"""Simulate a live stream of transactions (including occasional mule bursts) to POST /api/transactions."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def main() -> int:
    parser = argparse.ArgumentParser(description="Stream live transactions into MuleGraph.")
    parser.add_argument("--rate", type=float, default=20.0, help="Target transactions per second")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="MuleGraph base URL")
    parser.add_argument("--count", type=int, default=200, help="Total transactions to send (0 = infinite)")
    args = parser.parse_args()

    rng = np.random.default_rng(17)
    base_url = args.url.rstrip("/")

    try:
        with httpx.Client(timeout=10.0) as client:
            meta_resp = client.get(f"{base_url}/api/metrics")
            meta_resp.raise_for_status()
            test_range = meta_resp.json().get("test_range") or []
            cur_ts = pd.Timestamp(test_range[1]) if len(test_range) == 2 else pd.Timestamp.now(tz="UTC")

            sent = 0
            burst_seq = 0
            delay = 1.0 / max(args.rate, 0.5)
            while args.count == 0 or sent < args.count:
                cur_ts += pd.Timedelta(seconds=int(rng.integers(5, 45)))
                if sent > 0 and sent % 40 == 0:
                    # Plant a live 12-sender fan-in + pass-through burst
                    burst_seq += 1
                    hub = f"STREAM_MULE_{burst_seq:03d}"
                    batch = [
                        {
                            "ts": (cur_ts + pd.Timedelta(seconds=i * 15)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "src": f"STREAM_S_{burst_seq}_{i}",
                            "dst": hub,
                            "amt": round(float(rng.uniform(4500, 8500)), 2),
                            "fmt": "Wire",
                        }
                        for i in range(12)
                    ] + [
                        {
                            "ts": (cur_ts + pd.Timedelta(minutes=6, seconds=j * 20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "src": hub,
                            "dst": f"STREAM_C_{burst_seq}_{j}",
                            "amt": round(float(rng.uniform(4200, 8000)), 2),
                            "fmt": "ACH",
                        }
                        for j in range(4)
                    ]
                    resp = client.post(f"{base_url}/api/transactions", json=batch)
                    resp.raise_for_status()
                    res = resp.json()
                    sent += len(batch)
                    print(f"[Burst #{burst_seq}] sent={len(batch)} alerts={len(res.get('alerts', []))}")
                else:
                    tx = {
                        "ts": cur_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "src": f"N{int(rng.integers(0, 500)):05d}",
                        "dst": f"M{int(rng.integers(0, 25)):03d}",
                        "amt": round(float(np.exp(rng.normal(4.8, 0.9)) + 15.0), 2),
                        "fmt": "ACH",
                    }
                    resp = client.post(f"{base_url}/api/transactions", json=tx)
                    resp.raise_for_status()
                    sent += 1
                time.sleep(delay)
    except KeyboardInterrupt:
        print("\nStream stopped.")
    except Exception as exc:
        print(f"Stream error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
