"""Pure-Python graph PNG renderer, PDF 1.4 generator with embedded graph image, and permanent report repository."""

from __future__ import annotations

import csv
import io
import json
import math
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from core.config import DEFAULT_ACTOR, REPORTS_DIR
from core.security import csv_safe, json_safe


def _pdf_escape(text: str) -> str:
    ascii_txt = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in str(text))
    return ascii_txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _encode_png_rgb(width: int, height: int, arr: np.ndarray) -> bytes:
    """Encode an HxWx3 uint8 RGB numpy array into a valid PNG byte stream."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    scanlines = np.hstack([np.zeros((height, 1), dtype=np.uint8), arr.reshape(height, width * 3)]).tobytes()
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(scanlines, 3)) + _chunk(b"IEND", b"")


def render_ring_graph_png(elements: dict[str, Any] | None, width: int = 720, height: int = 360) -> tuple[bytes, bytes, int, int]:
    """Render actual ring nodes (green=source, purple=mule, red=collector) & directional orange arrows using NumPy."""
    img = np.full((height, width, 3), (248, 250, 252), dtype=np.uint8)
    img[0, :] = (203, 213, 225)
    img[-1, :] = (203, 213, 225)
    img[:, 0] = (203, 213, 225)
    img[:, -1] = (203, 213, 225)

    def draw_line(x0: float, y0: float, x1: float, y1: float, rgb: tuple[int, int, int]) -> None:
        steps = max(2, int(math.hypot(x1 - x0, y1 - y0) * 1.4))
        xs = np.rint(np.linspace(x0, x1, steps)).astype(np.int32)
        ys = np.rint(np.linspace(y0, y1, steps)).astype(np.int32)
        for dx, dy in ((0, 0), (1, 0), (0, 1)):
            vx = np.clip(xs + dx, 0, width - 1)
            vy = np.clip(ys + dy, 0, height - 1)
            img[vy, vx] = rgb

    r_node = 11
    yy, xx = np.ogrid[-r_node : r_node + 1, -r_node : r_node + 1]
    d2 = xx * xx + yy * yy
    fill_mask = d2 <= (r_node - 2) ** 2
    border_mask = (d2 <= r_node**2) & (~fill_mask)

    def draw_circle(cx: float, cy: float, fill: tuple[int, int, int]) -> None:
        ix, iy = int(cx), int(cy)
        x0, x1 = max(0, ix - r_node), min(width, ix + r_node + 1)
        y0, y1 = max(0, iy - r_node), min(height, iy + r_node + 1)
        mx0, my0 = x0 - (ix - r_node), y0 - (iy - r_node)
        mx1, my1 = mx0 + (x1 - x0), my0 + (y1 - y0)
        patch = img[y0:y1, x0:x1]
        patch[fill_mask[my0:my1, mx0:mx1]] = fill
        patch[border_mask[my0:my1, mx0:mx1]] = (15, 23, 42)

    nodes = (elements or {}).get("nodes", [])[:45]
    edges = (elements or {}).get("edges", [])[:150]
    if nodes:
        role_order = {"source": 0, "mule": 1, "collector": 2, "neighbour": 3}
        buckets: dict[int, list[dict[str, Any]]] = {0: [], 1: [], 2: [], 3: []}
        for n in nodes:
            rc = n.get("data", {}).get("role_code", "mule")
            buckets[role_order.get(rc, 1)].append(n["data"])

        coords: dict[str, tuple[float, float]] = {}
        active_cols = [col for col in (0, 1, 2, 3) if buckets[col]]
        n_cols = max(1, len(active_cols))
        for ci, col_id in enumerate(active_cols):
            items = buckets[col_id]
            x_pos = 95.0 + (ci / max(1, n_cols - 1)) * (width - 190.0) if n_cols > 1 else width / 2.0
            for ri, item in enumerate(items):
                y_pos = 52.0 + ((ri + 0.5) / max(1, len(items))) * (height - 104.0)
                coords[str(item["id"])] = (x_pos, y_pos)

        for e in edges:
            ed = e.get("data", {})
            src, dst = str(ed.get("source", "")), str(ed.get("target", ""))
            if src in coords and dst in coords and src != dst:
                x1, y1 = coords[src]
                x2, y2 = coords[dst]
                draw_line(x1, y1, x2, y2, (245, 158, 11))
                ang = math.atan2(y2 - y1, x2 - x1)
                ax, ay = x2 - 14 * math.cos(ang), y2 - 14 * math.sin(ang)
                draw_line(ax, ay, ax - 9 * math.cos(ang - 0.45), ay - 9 * math.sin(ang - 0.45), (217, 119, 6))
                draw_line(ax, ay, ax - 9 * math.cos(ang + 0.45), ay - 9 * math.sin(ang + 0.45), (217, 119, 6))

        color_map = {
            "source": (22, 163, 74),
            "mule": (124, 58, 237),
            "collector": (220, 38, 38),
            "neighbour": (100, 116, 139),
        }
        for n in nodes:
            nd = n["data"]
            nid = str(nd["id"])
            if nid not in coords:
                continue
            cx, cy = coords[nid]
            draw_circle(cx, cy, color_map.get(nd.get("role_code", "mule"), (124, 58, 237)))

    raw_rgb = img.tobytes()
    return _encode_png_rgb(width, height, img), raw_rgb, width, height


class _PDFCanvas:
    """Multi-page PDF 1.4 writer with Type1 Helvetica fonts, vector boxes, and embedded RGB image XObject."""

    def __init__(self) -> None:
        self.pages: list[list[str]] = [[]]
        self.y = 742.0
        self.margin = 46.0
        self.images: list[tuple[str, bytes, int, int]] = []

    def _cur(self) -> list[str]:
        return self.pages[-1]

    def new_page(self) -> None:
        self.pages.append([])
        self.y = 742.0
        self.draw_header("MULEGRAPH INTELLIGENCE - INVESTIGATION REPORT (CONT.)")

    def ensure_space(self, needed: float) -> None:
        if self.y - needed < 54.0:
            self.new_page()

    def rect(self, x: float, y: float, w: float, h: float, fill_rgb: tuple[float, float, float] | None = None, stroke_rgb: tuple[float, float, float] | None = None, line_w: float = 0.75) -> None:
        c = self._cur()
        c.append("q")
        c.append(f"{line_w:.2f} w")
        if fill_rgb:
            c.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg")
        if stroke_rgb:
            c.append(f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG")
        op = "B" if (fill_rgb and stroke_rgb) else ("f" if fill_rgb else "S")
        c.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re {op}")
        c.append("Q")

    def line(self, x1: float, y1: float, x2: float, y2: float, rgb: tuple[float, float, float] = (0.78, 0.83, 0.90), lw: float = 0.8) -> None:
        self._cur().append(f"q {lw:.2f} w {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q")

    def text(self, x: float, y: float, msg: str, size: int = 9, bold: bool = False, rgb: tuple[float, float, float] = (0.06, 0.09, 0.16)) -> None:
        font = "/F2" if bold else "/F1"
        self._cur().append(f"BT {font} {size} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg 1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(msg)}) Tj ET")

    def draw_rgb_image(self, x: float, y: float, w: float, h: float, raw_rgb: bytes, px_w: int, px_h: int) -> None:
        name = f"Im{len(self.images) + 1}"
        self.images.append((name, raw_rgb, px_w, px_h))
        self._cur().append(f"q {w:.2f} 0 0 {h:.2f} {x:.2f} {y:.2f} cm /{name} Do Q")

    def draw_header(self, title: str) -> None:
        self.rect(0, 756, 612, 36, fill_rgb=(0.059, 0.090, 0.165))
        self.text(46, 770, title, size=11, bold=True, rgb=(1.0, 1.0, 1.0))
        self.y = 736.0

    def section(self, heading: str) -> None:
        self.ensure_space(28)
        self.y -= 6
        self.text(self.margin, self.y, heading, size=11, bold=True, rgb=(0.059, 0.090, 0.165))
        self.line(self.margin, self.y - 4, 566, self.y - 4, rgb=(0.145, 0.388, 0.922), lw=1.0)
        self.y -= 18

    def para(self, msg: str, size: int = 9, indent: float = 0.0, bold: bool = False, rgb: tuple[float, float, float] = (0.20, 0.25, 0.33)) -> None:
        max_chars = max(40, int((520 - indent) / (size * 0.52)))
        for paragraph in str(msg).split("\n"):
            words = paragraph.split()
            if not words:
                self.y -= 6
                continue
            cur = ""
            for w in words:
                if len(cur) + len(w) + 1 <= max_chars:
                    cur = f"{cur} {w}".strip()
                else:
                    self.ensure_space(14)
                    self.text(self.margin + indent, self.y, cur, size=size, bold=bold, rgb=rgb)
                    self.y -= 12.5
                    cur = w
            if cur:
                self.ensure_space(14)
                self.text(self.margin + indent, self.y, cur, size=size, bold=bold, rgb=rgb)
                self.y -= 12.5

    def build_bytes(self) -> bytes:
        objects: list[bytes] = [
            b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
            b"",
            b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
            b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj\n",
        ]
        next_id = 5
        xobj_entries: list[str] = []
        for name, raw_rgb, px_w, px_h in self.images:
            comp = zlib.compress(raw_rgb, 6)
            img_id = next_id
            next_id += 1
            header = f"{img_id} 0 obj << /Type /XObject /Subtype /Image /Width {px_w} /Height {px_h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >> stream\n".encode("ascii")
            objects.append(header + comp + b"\nendstream\nendobj\n")
            xobj_entries.append(f"/{name} {img_id} 0 R")

        xobj_dict = f"/XObject << {' '.join(xobj_entries)} >>" if xobj_entries else ""
        page_ids: list[int] = []
        for p_idx, cmds in enumerate(self.pages, start=1):
            cmds.append(f"BT /F1 8 Tf 0.45 0.50 0.58 rg 1 0 0 1 46 28 Tm (MuleGraph Intelligence - Persistent Verified Investigation Report - Page {p_idx} of {len(self.pages)}) Tj ET")
            stream = "\n".join(cmds).encode("latin-1", errors="replace")
            content_id = next_id
            page_id = next_id + 1
            next_id += 2
            objects.append(f"{content_id} 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream\nendobj\n")
            objects.append(f"{page_id} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> {xobj_dict} >> /Contents {content_id} 0 R >> endobj\n".encode("ascii"))
            page_ids.append(page_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[1] = f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >> endobj\n".encode("ascii")

        out = bytearray(b"%PDF-1.4\n")
        offsets: list[int] = [0]
        for obj in objects:
            offsets.append(len(out))
            out.extend(obj)
        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
        return bytes(out)


def build_ring_pdf_report(report: dict[str, Any]) -> bytes:
    """Render a ring-specific PDF report embedding the real rendered graph image."""
    pdf = _PDFCanvas()
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    ring = report["ring"]
    pdf.draw_header(f"MULEGRAPH INTELLIGENCE  |  MULE RING REPORT {report['ring_code']}")
    pdf.text(46, pdf.y, f"Report ID: {report['report_id']}   |   Generated: {generated_at}", size=8, rgb=(0.35, 0.42, 0.52))
    pdf.y -= 18

    pdf.rect(46, pdf.y - 54, 520, 58, fill_rgb=(0.973, 0.980, 0.988), stroke_rgb=(0.82, 0.86, 0.91))
    pdf.text(58, pdf.y - 16, f"Ring: {report['ring_code']} ({ring['shape']})   |   Status: {report.get('investigation_status', 'open')}", size=10.5, bold=True)
    pdf.text(58, pdf.y - 31, f"Overall Risk: {report['overall_risk_pct']}% ({report['risk_category']} / {report['priority']})   |   Threshold: {int(float(report.get('threshold', 0.7))*100)}%", size=9)
    pdf.text(58, pdf.y - 45, f"Accounts: {ring['size']}   |   Internal Tx: {report['tx_count']}   |   Hops: {report['hop_count']}   |   Volume: ${ring['amount']:,.2f}", size=9)
    pdf.y -= 70

    _, raw_rgb, pw, ph = render_ring_graph_png(report.get("elements"))
    pdf.section("1. Detected Mule-Ring Graph Image (Green=Source, Purple=Mule, Red=Collector)")
    pdf.ensure_space(215)
    img_y = pdf.y - 196
    pdf.draw_rgb_image(46, img_y, 520, 195, raw_rgb, pw, ph)
    pdf.y = img_y - 14

    pdf.section("2. Account-Wise Breakdown")
    pdf.text(46, pdf.y, "Account ID               Role                  In   Out    Received        Sent        Risk    Status", size=7.5, bold=True)
    pdf.y -= 12
    for row in report.get("account_breakdown", [])[:30]:
        pdf.ensure_space(12)
        line = f"{row['acc'][:20]:<22} {row['inferred_role'][:18]:<20} {row['in_cnt']:>3} {row['out_cnt']:>4} ${row['in_amt']:>10,.2f} ${row['out_amt']:>10,.2f} {row['risk_pct']:>5.1f}%  {row['status']}"
        pdf.text(46, pdf.y, line, size=7)
        pdf.y -= 10.5

    pdf.section("3. Hop-by-Hop Fund Movement")
    for h in report.get("hops", [])[:12]:
        pdf.para(f"Hop {h['hop']} ({h['tx_count']} tx, ${h['amount_moved']:,.2f}, cumulative ${h['cumulative_amount']:,.2f}): {h['label']}", size=8)

    pdf.section("4. Transaction Evidence Ledger")
    for tx in report.get("transactions", [])[:45]:
        pdf.ensure_space(11)
        pdf.text(46, pdf.y, f"[Hop {tx['hop']}] #{tx['tx_id']} {tx['ts']} {tx['src']} -> {tx['dst']} ${tx['amt']:,.2f} ({tx['fmt']})", size=7)
        pdf.y -= 10
    return pdf.build_bytes()


def persist_analysis_report(
    engine: Any,
    analysis: dict[str, Any],
    actor: str = DEFAULT_ACTOR,
    reports_root: Path | None = None,
) -> dict[str, Any]:
    """Generate and permanently save PDF, JSON, PNG graph, and CSV evidence under data/reports/<TYPE>/<REPORT_ID>/."""
    seq = engine.db.next_report_seq()
    report_code = f"REPORT_{seq:03d}"
    atype = "LIVE" if analysis.get("analysis_type") == "LIVE" else "DATA_ANALYSIS"
    base_root = Path(reports_root) if reports_root else REPORTS_DIR
    out_dir = (base_root / ("LIVE" if atype == "LIVE" else "DATA_ANALYSIS") / report_code).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%Y-%m-%d")
    time_str = now_utc.strftime("%H:%M:%S UTC")

    primary_ring = analysis.get("primary_ring_report")
    elements = (primary_ring or {}).get("elements") or {"nodes": [], "edges": []}
    png_bytes, raw_rgb, pw, ph = render_ring_graph_png(elements)
    png_path = out_dir / "graph.png"
    png_path.write_bytes(png_bytes)

    # Build comprehensive PDF including Layman AI Investigation Summary + embedded actual graph PNG
    pdf = _PDFCanvas()
    pdf.draw_header(f"MULEGRAPH INTELLIGENCE  |  {report_code} ({'LIVE ANALYSIS' if atype == 'LIVE' else 'UPLOADED DATA ANALYSIS'})")
    pdf.text(46, pdf.y, f"Report ID: {report_code}   |   Date: {date_str} {time_str}   |   Investigator: {actor}", size=8.5, rgb=(0.35, 0.42, 0.52))
    pdf.y -= 16

    pdf.rect(46, pdf.y - 46, 520, 50, fill_rgb=(0.973, 0.980, 0.988), stroke_rgb=(0.82, 0.86, 0.91))
    pdf.text(58, pdf.y - 16, f"Accounts Checked: {analysis['accounts_checked']:,}   |   Suspicious Detected: {analysis['suspicious_count']:,}   |   Non-Suspicious: {analysis['non_suspicious_count']:,}", size=9.5, bold=True)
    pdf.text(58, pdf.y - 34, f"Mule Rings Detected: {analysis['rings_detected']}   |   Total Suspicious Amount: ${analysis['total_suspicious_amt']:,.2f}   |   Threshold: {int(analysis['threshold']*100)}%", size=9)
    pdf.y -= 60

    pdf.section("1. MuleGraph AI Investigation Summary (Layman Language)")
    pdf.para(analysis.get("ai_summary", ""), size=8.5)

    pdf.section("2. Detected Mule-Ring Graph Image")
    pdf.ensure_space(215)
    iy = pdf.y - 196
    pdf.draw_rgb_image(46, iy, 520, 195, raw_rgb, pw, ph)
    pdf.y = iy - 12

    pdf.section("3. Suspicious Accounts Detected (Excludes Normal Accounts)")
    if analysis.get("suspicious_accounts"):
        pdf.text(46, pdf.y, "Account ID             Role                   Risk    In    Out     Received          Sent       Status", size=7.5, bold=True)
        pdf.y -= 12
        for acc in analysis["suspicious_accounts"][:35]:
            pdf.ensure_space(12)
            line = f"{acc['acc'][:18]:<20} {acc['role'][:19]:<21} {acc['risk_pct']:>5.1f}% {acc['in_cnt']:>4} {acc['out_cnt']:>5} ${acc['in_amt']:>10,.2f} ${acc['out_amt']:>10,.2f}  {acc['detection_status']}"
            pdf.text(46, pdf.y, line, size=7)
            pdf.y -= 10.5
    else:
        pdf.para("No accounts exceeded the configured risk threshold during this analysis.", size=8.5)

    if primary_ring and primary_ring.get("hops"):
        pdf.section(f"4. Hop-by-Hop Transaction Summary ({primary_ring['ring_code']})")
        for h in primary_ring["hops"][:12]:
            pdf.para(f"Hop {h['hop']} ({h['tx_count']} tx, ${h['amount_moved']:,.2f}, cumulative ${h['cumulative_amount']:,.2f}): {h['label']}", size=8)

    tx_rows = (primary_ring or {}).get("transactions", [])
    if tx_rows:
        pdf.section("5. Key Transaction Evidence")
        for tx in tx_rows[:35]:
            pdf.ensure_space(11)
            pdf.text(46, pdf.y, f"[Hop {tx['hop']}] #{tx['tx_id']} {tx['ts']} {tx['src']} -> {tx['dst']} ${tx['amt']:,.2f} ({tx['fmt']})", size=7)
            pdf.y -= 10

    pdf_bytes = pdf.build_bytes()
    pdf_path = out_dir / "report.pdf"
    pdf_path.write_bytes(pdf_bytes)

    # Write CSV evidence (transactions + suspicious summary)
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf, lineterminator="\n")
    writer.writerow(["record_type", "report_id", "tx_id_or_acc", "hop_or_role", "src_or_senders", "dst_or_receivers", "amount", "ts", "risk_pct", "status", "reason"])
    for acc in analysis.get("suspicious_accounts", []):
        writer.writerow([
            "SUSPICIOUS_ACCOUNT", report_code, csv_safe(acc["acc"]), csv_safe(acc["role"]),
            csv_safe(";".join(acc.get("senders", []))), csv_safe(";".join(acc.get("receivers", []))),
            csv_safe(f"{acc['in_amt']:.2f}"), csv_safe(acc.get("last_ts") or ""),
            csv_safe(f"{acc['risk_pct']:.1f}"), csv_safe(acc["detection_status"]),
            csv_safe(" | ".join(acc.get("reasons", []))),
        ])
    for tx in tx_rows[:500]:
        writer.writerow([
            "TRANSACTION", report_code, csv_safe(tx["tx_id"]), csv_safe(f"Hop {tx['hop']}"),
            csv_safe(tx["src"]), csv_safe(tx["dst"]), csv_safe(f"{tx['amt']:.2f}"),
            csv_safe(tx["ts"]), "", csv_safe(tx["fmt"]), "",
        ])
    csv_path = out_dir / "transactions.csv"
    csv_path.write_text(csv_buf.getvalue(), encoding="utf-8")

    # Write full permanent JSON snapshot
    snapshot = json_safe({
        **analysis,
        "report_code": report_code,
        "analysis_type_label": "LIVE ANALYSIS" if atype == "LIVE" else "UPLOADED DATA ANALYSIS",
        "generated_date": date_str,
        "generated_time": time_str,
        "investigator_id": actor,
        "status": "finalized",
    })
    json_path = out_dir / "report.json"
    json_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")

    db_row = engine.db.create_generated_report(
        {
            "report_code": report_code,
            "session_id": analysis.get("session_id", ""),
            "analysis_type": atype,
            "ring_id": (primary_ring or {}).get("ring", {}).get("id"),
            "accounts_checked": analysis["accounts_checked"],
            "suspicious_count": analysis["suspicious_count"],
            "non_suspicious_count": analysis["non_suspicious_count"],
            "rings_detected": analysis["rings_detected"],
            "rings_count": analysis["rings_detected"],
            "total_suspicious_amt": analysis["total_suspicious_amt"],
            "status": "finalized",
            "dir_path": str(out_dir),
            "pdf_path": str(pdf_path),
            "json_path": str(json_path),
            "csv_path": str(csv_path),
            "png_path": str(png_path),
            "summary_text": analysis.get("ai_summary", ""),
        },
        actor=actor,
    )
    return {**snapshot, **db_row}
