/* Enterprise light-theme inline SVG analytics visualizations */

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== null) node.textContent = String(text);
  return node;
}

export function riskGaugeSvg(risk) {
  const r = Math.max(0, Math.min(1, Number(risk) || 0));
  const color = r >= 0.9 ? "#dc2626" : r >= 0.8 ? "#ea580c" : r >= 0.5 ? "#d97706" : "#16a34a";
  const circ = 2 * Math.PI * 38;
  const dash = `${(r * circ).toFixed(1)} ${circ.toFixed(1)}`;
  const svg = svgEl("svg", { viewBox: "0 0 104 104", width: "96", height: "96", role: "img", "aria-label": `Risk score ${(r * 100).toFixed(0)} percent` });
  svg.appendChild(svgEl("circle", { cx: 52, cy: 52, r: 38, fill: "none", stroke: "#e2e8f0", "stroke-width": 10 }));
  svg.appendChild(svgEl("circle", { cx: 52, cy: 52, r: 38, fill: "none", stroke: color, "stroke-width": 10, "stroke-dasharray": dash, transform: "rotate(-90 52 52)", "stroke-linecap": "round" }));
  svg.appendChild(svgEl("text", { x: 52, y: 50, "text-anchor": "middle", fill: "#0f172a", "font-size": 17, "font-weight": 800 }, `${(r * 100).toFixed(0)}%`));
  svg.appendChild(svgEl("text", { x: 52, y: 65, "text-anchor": "middle", fill: "#64748b", "font-size": 9, "font-weight": 700 }, "RISK"));
  return svg;
}

export function activityChartSvg(series) {
  const w = 560, h = 210, padL = 42, padB = 34, padT = 18, padR = 14;
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: "210", role: "img", "aria-label": "Transaction activity over time" });
  if (!series || !series.length) {
    svg.appendChild(svgEl("text", { x: w / 2, y: h / 2, "text-anchor": "middle", fill: "#64748b", "font-size": 12 }, "No activity buckets in window"));
    return svg;
  }
  const maxCnt = Math.max(1, ...series.map((s) => s.count));
  const maxVol = Math.max(1, ...series.map((s) => s.volume));
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const step = plotW / series.length;
  const barW = Math.max(10, Math.min(28, step * 0.56));

  for (let g = 0; g <= 3; g += 1) {
    const gy = padT + (g / 3) * plotH;
    svg.appendChild(svgEl("line", { x1: padL, y1: gy, x2: w - padR, y2: gy, stroke: "#e2e8f0" }));
  }

  const volPts = [];
  series.forEach((pt, idx) => {
    const cx = padL + idx * step + step / 2;
    const bh = (pt.count / maxCnt) * plotH;
    const by = padT + plotH - bh;
    const rect = svgEl("rect", { x: (cx - barW / 2).toFixed(1), y: by.toFixed(1), width: barW.toFixed(1), height: Math.max(2, bh).toFixed(1), rx: 4, fill: "rgba(37,99,235,0.22)", stroke: "#2563eb", "stroke-width": 1.2 });
    const tip = document.createElementNS(SVG_NS, "title");
    tip.textContent = `${pt.bucket}: ${pt.count.toLocaleString()} tx ($${Number(pt.volume).toLocaleString()})`;
    rect.appendChild(tip);
    svg.appendChild(rect);

    const vy = padT + plotH - (pt.volume / maxVol) * plotH;
    volPts.push(`${cx.toFixed(1)},${vy.toFixed(1)}`);
    if (idx % Math.max(1, Math.ceil(series.length / 6)) === 0) {
      svg.appendChild(svgEl("text", { x: cx.toFixed(1), y: h - 12, "text-anchor": "middle", fill: "#64748b", "font-size": 10 }, pt.bucket.slice(0, 5)));
    }
  });
  svg.appendChild(svgEl("polyline", { fill: "none", stroke: "#6d28d9", "stroke-width": 2.4, points: volPts.join(" ") }));
  svg.appendChild(svgEl("text", { x: padL, y: 12, fill: "#2563eb", "font-size": 10.5, "font-weight": 700 }, "■ Tx Count"));
  svg.appendChild(svgEl("text", { x: padL + 78, y: 12, fill: "#6d28d9", "font-size": 10.5, "font-weight": 700 }, "— Volume ($)"));
  return svg;
}

export function riskDonutSvg(dist) {
  const high = Number(dist?.high || 0);
  const med = Number(dist?.medium || 0);
  const low = Number(dist?.low || 0);
  const total = Math.max(1, high + med + low);
  const w = 248, h = 190, cx = 84, cy = 95, r = 56, circ = 2 * Math.PI * r;
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: "190", role: "img", "aria-label": "Risk distribution donut chart" });

  const segs = [
    { label: "High", val: high, color: "#dc2626" },
    { label: "Medium", val: med, color: "#ea580c" },
    { label: "Low", val: low, color: "#16a34a" },
  ];
  let offset = 0;
  segs.forEach((s, idx) => {
    const len = (s.val / total) * circ;
    if (s.val > 0) {
      svg.appendChild(svgEl("circle", { cx, cy, r, fill: "none", stroke: s.color, "stroke-width": 16, "stroke-dasharray": `${len.toFixed(2)} ${circ.toFixed(2)}`, "stroke-dashoffset": (-offset).toFixed(2), transform: `rotate(-90 ${cx} ${cy})` }));
    }
    offset += len;
    const ly = 54 + idx * 38;
    svg.appendChild(svgEl("rect", { x: 162, y: ly - 9, width: 10, height: 10, rx: 3, fill: s.color }));
    svg.appendChild(svgEl("text", { x: 178, y: ly, fill: "#0f172a", "font-size": 12, "font-weight": 700 }, s.label));
    svg.appendChild(svgEl("text", { x: 178, y: ly + 14, fill: "#64748b", "font-size": 11 }, s.val.toLocaleString()));
  });
  svg.appendChild(svgEl("text", { x: cx, y: cy + 3, "text-anchor": "middle", fill: "#0f172a", "font-size": 18, "font-weight": 800 }, total.toLocaleString()));
  svg.appendChild(svgEl("text", { x: cx, y: cy + 18, "text-anchor": "middle", fill: "#64748b", "font-size": 9.5, "font-weight": 700 }, "ACCOUNTS"));
  return svg;
}

export function sparklineSvg(counts, stroke = "#2563eb", fill = "rgba(37,99,235,0.12)") {
  const vals = counts && counts.length ? counts : [0, 0, 0, 0, 0, 0];
  const max = Math.max(1, ...vals);
  const w = 360, h = 76;
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: "76", role: "img", "aria-label": "Detection trend chart" });
  const pts = vals.map((v, i) => {
    const x = (i / Math.max(1, vals.length - 1)) * (w - 16) + 8;
    const y = h - 10 - (v / max) * (h - 22);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  svg.appendChild(svgEl("polygon", { fill, points: `8,${h - 10} ${pts.join(" ")} ${w - 8},${h - 10}` }));
  svg.appendChild(svgEl("polyline", { fill: "none", stroke, "stroke-width": 2.4, points: pts.join(" ") }));
  return svg;
}

export function prBarsSvg(rows) {
  const w = 500, rowH = 38, h = Math.max(90, rows.length * rowH + 16);
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: String(h), role: "img", "aria-label": "PR-AUC comparison chart" });
  rows.forEach((row, idx) => {
    const y = 12 + idx * rowH;
    const score = Math.max(0, Math.min(1, Number(row["PR-AUC"] || 0)));
    const isEnsemble = row.model.toLowerCase().includes("ensemble");
    const color = isEnsemble ? "#6d28d9" : row.model.toLowerCase().includes("rules") ? "#dc2626" : "#2563eb";
    svg.appendChild(svgEl("text", { x: 4, y: y + 15, fill: "#0f172a", "font-size": 12, "font-weight": 600 }, row.model));
    svg.appendChild(svgEl("rect", { x: 222, y: y + 4, width: 210, height: 15, rx: 5, fill: "#e2e8f0" }));
    svg.appendChild(svgEl("rect", { x: 222, y: y + 4, width: Math.max(3, score * 210), height: 15, rx: 5, fill: color }));
    svg.appendChild(svgEl("text", { x: 440, y: y + 15, fill: "#0f172a", "font-size": 12, "font-weight": 800 }, score.toFixed(4)));
  });
  return svg;
}

export function prCurveSvg(points) {
  const w = 500, h = 215, pad = 36;
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: "215", role: "img", "aria-label": "Precision and recall versus K" });
  svg.appendChild(svgEl("line", { x1: pad, y1: h - pad, x2: w - 12, y2: h - pad, stroke: "#cbd5e1" }));
  svg.appendChild(svgEl("line", { x1: pad, y1: 14, x2: pad, y2: h - pad, stroke: "#cbd5e1" }));
  if (!points || !points.length) return svg;
  const maxK = Math.max(...points.map((p) => p.k), 1);
  const toXY = (k, v) => `${(pad + (k / maxK) * (w - pad - 16)).toFixed(1)},${(h - pad - Math.max(0, Math.min(1, v)) * (h - pad - 20)).toFixed(1)}`;
  svg.appendChild(svgEl("polyline", { fill: "none", stroke: "#ea580c", "stroke-width": 2.5, points: points.map((p) => toXY(p.k, p.precision)).join(" ") }));
  svg.appendChild(svgEl("polyline", { fill: "none", stroke: "#2563eb", "stroke-width": 2.5, points: points.map((p) => toXY(p.k, p.recall)).join(" ") }));
  svg.appendChild(svgEl("text", { x: w - 175, y: 24, fill: "#ea580c", "font-size": 11, "font-weight": 700 }, "— Precision@K"));
  svg.appendChild(svgEl("text", { x: w - 88, y: 24, fill: "#2563eb", "font-size": 11, "font-weight": 700 }, "— Recall@K"));
  return svg;
}

export function txScatterSvg(txs) {
  const w = 520, h = 190, pad = 32;
  const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", height: "190", role: "img", "aria-label": "Incoming and outgoing transfer timeline" });
  svg.appendChild(svgEl("line", { x1: pad, y1: h - pad, x2: w - 12, y2: h - pad, stroke: "#cbd5e1" }));
  if (!txs || !txs.length) {
    svg.appendChild(svgEl("text", { x: w / 2, y: h / 2, "text-anchor": "middle", fill: "#64748b", "font-size": 12 }, "No transfers in window"));
    return svg;
  }
  const times = txs.map((t) => Date.parse(t.ts) || 0);
  const tMin = Math.min(...times);
  const tMax = Math.max(...times, tMin + 1);
  const maxAmt = Math.max(1, ...txs.map((t) => Math.log1p(t.amt)));
  const ins = [], outs = [];
  txs.slice(0, 180).forEach((t) => {
    const ms = Date.parse(t.ts) || tMin;
    const x = pad + ((ms - tMin) / (tMax - tMin)) * (w - pad - 18);
    const y = h - pad - (Math.log1p(t.amt) / maxAmt) * (h - pad - 22);
    const pt = { x, y, ms };
    if (t.direction === "IN") ins.push(pt);
    else outs.push(pt);
    svg.appendChild(svgEl("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: 4.2, fill: t.direction === "IN" ? "#16a34a" : "#2563eb", opacity: 0.9 }));
  });
  ins.forEach((pIn) => {
    const m = outs.find((pOut) => pOut.ms >= pIn.ms && pOut.ms - pIn.ms <= 30 * 60 * 1000);
    if (m) svg.appendChild(svgEl("line", { x1: pIn.x.toFixed(1), y1: pIn.y.toFixed(1), x2: m.x.toFixed(1), y2: m.y.toFixed(1), stroke: "#dc2626", "stroke-width": 1.5, "stroke-dasharray": "3 2" }));
  });
  svg.appendChild(svgEl("text", { x: pad, y: 16, fill: "#16a34a", "font-size": 11, "font-weight": 700 }, "● IN"));
  svg.appendChild(svgEl("text", { x: pad + 42, y: 16, fill: "#2563eb", "font-size": 11, "font-weight": 700 }, "● OUT"));
  svg.appendChild(svgEl("text", { x: pad + 92, y: 16, fill: "#dc2626", "font-size": 11, "font-weight": 700 }, "--- Rapid Pass-Through (<=30m)"));
  return svg;
}
