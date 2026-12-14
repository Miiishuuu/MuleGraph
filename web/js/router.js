/* Hash-based SPA router with 5 streamlined enterprise sections and investigation sub-views */

import { render as renderOverview } from "./pages/overview.js";
import { render as renderLive } from "./pages/live.js";
import { render as renderData } from "./pages/data.js";
import { render as renderReports } from "./pages/reports.js";
import { render as renderRing } from "./pages/ring.js";
import { render as renderAccount } from "./pages/account.js";
import { render as renderAudit } from "./pages/audit.js";
import { setK, state } from "./state.js";

export const ROUTES = {
  overview: renderOverview,
  live: renderLive,
  data: renderData,
  reports: renderReports,
  audit: renderAudit,
  ring: renderRing,
  account: renderAccount,
  // Legacy route compatibility
  settings: renderData,
  cases: renderAudit,
  results: renderReports,
};

const NAV_PARENT = {
  overview: "overview",
  live: "live",
  data: "data",
  settings: "data",
  reports: "reports",
  ring: "reports",
  account: "reports",
  results: "reports",
  audit: "audit",
  cases: "audit",
};

export function parseHash() {
  const raw = window.location.hash || "#/overview";
  const [pathPart, queryPart] = raw.replace(/^#\/?/, "").split("?");
  const segments = (pathPart || "overview").split("/").filter(Boolean);
  const route = ROUTES[segments[0]] ? segments[0] : "overview";
  const param = segments[1] ? decodeURIComponent(segments[1]) : null;
  const query = new URLSearchParams(queryPart || "");
  if (query.has("k")) setK(query.get("k"));
  return { route, param, query };
}

export function navigate(route, param = null, extraQuery = {}) {
  const q = new URLSearchParams({ k: String(state.k), ...extraQuery });
  const path = param ? `#/${route}/${encodeURIComponent(param)}` : `#/${route}`;
  window.location.hash = `${path}?${q.toString()}`;
}

export async function renderCurrentRoute() {
  const { route, param, query } = parseHash();
  const activeNav = NAV_PARENT[route] || route;
  document.querySelectorAll(".nav-link").forEach((link) => {
    const active = link.dataset.route === activeNav;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });

  if (route === "live") {
    state.unreadAlerts = 0;
    const badge = document.getElementById("nav-alert-badge");
    if (badge) badge.classList.add("hidden");
  }

  const container = document.getElementById("main-content");
  if (!container) return;
  await ROUTES[route](container, { param, query });
}
