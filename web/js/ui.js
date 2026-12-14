/* Safe DOM helpers, SVG icons, badges, Web Audio chimes, toasts, and modals */

const SVG_NS = "http://www.w3.org/2000/svg";
let audioCtx = null;

const ICONS = {
  tx: "M4 7h16M4 17h16M16 3l4 4-4 4M8 13l-4 4 4 4",
  users: "M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75",
  alert: "M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0zM12 9v4M12 17h.01",
  ring: "M12 5a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM5 20a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM19 20a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM10.5 6.5L6.5 16M13.5 6.5L17.5 16M7 18h10",
  dollar: "M12 1v22M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6",
  shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
  pulse: "M22 12h-4l-3 9L9 3l-3 9H2",
};

export function unlockAudio() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!audioCtx) audioCtx = new Ctx();
    if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
  } catch {
    // Browser blocked or unavailable
  }
}

export function playAlertBeep() {
  try {
    unlockAudio();
    if (!audioCtx || audioCtx.state !== "running") return;
    const now = audioCtx.currentTime;
    const gain = audioCtx.createGain();
    gain.gain.setValueAtTime(0.001, now);
    gain.gain.exponentialRampToValueAtTime(0.09, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.22);
    gain.connect(audioCtx.destination);

    const osc = audioCtx.createOscillator();
    osc.type = "sine";
    osc.frequency.setValueAtTime(880, now);
    osc.frequency.setValueAtTime(1174, now + 0.09);
    osc.connect(gain);
    osc.start(now);
    osc.stop(now + 0.23);
  } catch {
    // Respect browser autoplay restrictions silently
  }
}

export function svgIcon(name, size = 16) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVG_NS, "path");
  p.setAttribute("d", ICONS[name] || ICONS.shield);
  svg.appendChild(p);
  return svg;
}

export function mulegraphLogoSvg(size = 28) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 36 36");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  const add = (t, a) => {
    const n = document.createElementNS(SVG_NS, t);
    for (const [k, v] of Object.entries(a)) n.setAttribute(k, String(v));
    svg.appendChild(n);
  };
  add("path", { d: "M9 11L18 7L27 11L18 18L9 11Z", stroke: "#2563eb", "stroke-width": 1.8 });
  add("path", { d: "M9 11L11 26L18 18L25 26L27 11", stroke: "#6d28d9", "stroke-width": 1.6 });
  add("circle", { cx: 9, cy: 11, r: 2.5, fill: "#2563eb" });
  add("circle", { cx: 27, cy: 11, r: 2.5, fill: "#2563eb" });
  add("circle", { cx: 11, cy: 26, r: 2.5, fill: "#3b82f6" });
  add("circle", { cx: 25, cy: 26, r: 2.5, fill: "#3b82f6" });
  add("circle", { cx: 18, cy: 18, r: 3.2, fill: "#6d28d9", stroke: "#ffffff", "stroke-width": 1.2 });
  return svg;
}

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "disabled" || k === "checked" || k === "selected") node[k] = Boolean(v);
    else node.setAttribute(k, String(v));
  }
  const arr = Array.isArray(children) ? children : [children];
  for (const ch of arr) {
    if (ch === null || ch === undefined) continue;
    if (typeof ch === "string" || typeof ch === "number") node.appendChild(document.createTextNode(String(ch)));
    else node.appendChild(ch);
  }
  return node;
}

export function bandBadge(band, risk = null) {
  const b = band || (risk >= 0.8 ? "High" : risk >= 0.5 ? "Medium" : "Low");
  const isCritical = risk !== null && Number(risk) >= 0.9;
  const cfg = isCritical
    ? { cls: "pill pill-critical", label: "CRITICAL" }
    : b === "High"
    ? { cls: "pill pill-high", label: "HIGH" }
    : b === "Medium"
    ? { cls: "pill pill-med", label: "MEDIUM" }
    : { cls: "pill pill-low", label: "LOW" };
  const txt = risk !== null ? `${cfg.label} (${Math.round(Number(risk) * 100)}%)` : cfg.label;
  return el("span", { class: cfg.cls, text: txt });
}

export function priorityBadge(priority) {
  const p = String(priority || "MEDIUM").toUpperCase();
  const cls =
    p === "CRITICAL"
      ? "pill pill-critical"
      : p === "HIGH"
      ? "pill pill-high"
      : p === "MEDIUM"
      ? "pill pill-med"
      : "pill pill-low";
  return el("span", { class: cls, text: p });
}

export function accountStatusBadge(status) {
  const s = String(status || "Normal");
  const low = s.toLowerCase();
  const cls =
    low.includes("frozen")
      ? "pill pill-critical"
      : low.includes("freeze") || low.includes("flagged")
      ? "pill pill-high"
      : low.includes("investigation") || low.includes("review")
      ? "pill pill-violet"
      : low.includes("cleared") || low === "normal"
      ? "pill pill-low"
      : "pill pill-muted";
  return el("span", { class: cls, text: s });
}

export function infoTip(text) {
  return el("span", { class: "info-tip", title: text, "aria-label": text, text: "i" });
}

export function animateCounter(node, target, formatter = (n) => Math.round(n).toLocaleString()) {
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const endVal = Number(target) || 0;
  if (reduced || endVal === 0) {
    node.textContent = formatter(endVal);
    return;
  }
  const start = performance.now();
  const dur = 380;
  const step = (now) => {
    const t = Math.min(1, (now - start) / dur);
    const eased = 1 - Math.pow(1 - t, 3);
    node.textContent = formatter(endVal * eased);
    if (t < 1) requestAnimationFrame(step);
    else node.textContent = formatter(endVal);
  };
  requestAnimationFrame(step);
}

export function kpiCard(label, value, tooltipText, opts = {}) {
  const accentCls = opts.accent ? ` accent-${opts.accent}` : "";
  const valNode = el("div", { class: "kpi-value tabular", text: value });
  if (typeof opts.animateTarget === "number") animateCounter(valNode, opts.animateTarget, opts.formatter);
  return el("div", { class: `card kpi-card${accentCls}` }, [
    el("div", { class: "kpi-top" }, [
      el("div", { class: "kpi-label" }, [el("span", { text: label }), infoTip(tooltipText)]),
      opts.iconName ? el("div", { class: "kpi-icon-badge" }, [svgIcon(opts.iconName, 16)]) : null,
    ]),
    valNode,
    opts.subtitle ? el("div", { class: "kpi-foot", text: opts.subtitle }) : null,
  ]);
}

export function toast(message, isError = false) {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const item = el("div", { class: isError ? "toast error" : "toast", text: message });
  region.appendChild(item);
  setTimeout(() => item.remove(), 4200);
}

export function skeletonGrid(count = 4) {
  return el("div", { class: "grid-kpis" }, Array.from({ length: count }, () => el("div", { class: "skeleton" })));
}

export function errorBanner(message, onRetry) {
  return el("div", { class: "card" }, [
    el("p", { text: `Error: ${message}` }),
    onRetry ? el("button", { class: "btn btn-primary btn-sm", text: "Retry", onclick: onRetry }) : null,
  ]);
}

export function emptyState(title, detail, actionLabel, onAction) {
  return el("div", { class: "card" }, [
    el("h3", { text: title, style: "margin-top:0;color:var(--navy)" }),
    el("p", { class: "page-subtitle", text: detail }),
    actionLabel && onAction ? el("button", { class: "btn btn-primary btn-sm", text: actionLabel, onclick: onAction }) : null,
  ]);
}

export function openModal(title, contentNodes) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  const box = el("div", { class: "modal-card" }, [
    el("div", { class: "page-header", style: "margin-bottom:12px" }, [
      el("h2", { class: "page-title", style: "font-size:18px", text: title }),
      el("button", { class: "btn btn-outline btn-sm", text: "Close (Esc)", "aria-label": "Close dialog", onclick: closeModal }),
    ]),
    ...contentNodes,
  ]);
  root.replaceChildren(box);
  root.classList.remove("hidden");
}

export function closeModal() {
  const root = document.getElementById("modal-root");
  if (!root) return;
  root.classList.add("hidden");
  root.replaceChildren();
}

export function fmtMoney(val) {
  return `$${Number(val || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtCompactMoney(val) {
  const n = Number(val || 0);
  if (n >= 1e6) return `$${(n / 1e6).toFixed(2)}M`;
  if (n >= 1e3) return `$${(n / 1e3).toFixed(1)}K`;
  return fmtMoney(n);
}
