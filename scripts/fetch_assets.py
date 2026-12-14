"""Download and vendor Cytoscape.js locally for offline dashboard use."""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

CYTOSCAPE_URL = "https://cdn.jsdelivr.net/npm/cytoscape@3.30.2/dist/cytoscape.min.js"
OUT_PATH = ROOT_DIR / "web" / "vendor" / "cytoscape.min.js"


def fetch_assets(out_path: Path = OUT_PATH) -> bool:
    """Download cytoscape.min.js to web/vendor/, failing softly if offline."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        req = urllib.request.Request(
            CYTOSCAPE_URL,
            headers={"User-Agent": "MuleGraph/1.0"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
        if len(data) < 10_000:
            raise ValueError("Downloaded asset unexpectedly small")
        out_path.write_bytes(data)
        print(f"Vendored {out_path} ({len(data):,} bytes)")
        return True
    except Exception as exc:
        print(
            f"Warning: could not vendor cytoscape.min.js ({exc}). "
            "The dashboard will fall back to jsDelivr CDN at runtime.",
            file=sys.stderr,
        )
        return False


if __name__ == "__main__":
    fetch_assets()
