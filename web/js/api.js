/* Typed API client with short-TTL caching for enterprise MuleGraph routes */

import { invalidateCache, state } from "./state.js";

async function request(url, options = {}) {
  const isBinary = options.body instanceof FormData || options.body instanceof Blob;
  const resp = await fetch(url, {
    headers: {
      ...(options.body && !isBinary ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      if (err && err.detail) detail = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail);
    } catch {
      // Keep HTTP status fallback
    }
    throw new Error(detail);
  }
  const ct = resp.headers.get("content-type") || "";
  if (ct.includes("application/json")) return resp.json();
  return resp.text();
}

const inflight = new Map();

async function cachedGet(url, ttlMs = 15000) {
  const hit = state.cache.get(url);
  if (hit && Date.now() - hit.at < ttlMs) return hit.data;
  if (inflight.has(url)) return inflight.get(url);
  const p = request(url)
    .then((data) => {
      state.cache.set(url, { at: Date.now(), data });
      return data;
    })
    .finally(() => inflight.delete(url));
  inflight.set(url, p);
  return p;
}

export const api = {
  health: () => request("/api/health"),
  overview: (k) => cachedGet(`/api/overview?k=${k}`),
  rings: (k, minSize = 3) => cachedGet(`/api/rings?k=${k}&min_size=${minSize}`),
  ringGraph: (id, neighbours, maxEdges, k, minSize = 3) =>
    cachedGet(`/api/rings/${id}/graph?neighbours=${neighbours}&max_edges=${maxEdges}&k=${k}&min_size=${minSize}`),
  ringReport: (id, k, minSize = 3) => cachedGet(`/api/rings/${id}/report?k=${k}&min_size=${minSize}`),
  ringCsvUrl: (id, k) => `/api/rings/${id}/case.csv?k=${k}`,
  ringPdfUrl: (id, k) => `/api/rings/${id}/report.pdf?k=${k}`,
  ringJsonUrl: (id, k) => `/api/rings/${id}/report.json?k=${k}`,
  account: (acc) => cachedGet(`/api/accounts/${encodeURIComponent(acc)}`),
  accountDeep: (acc) => cachedGet(`/api/accounts/${encodeURIComponent(acc)}/deep`),
  accountStatus: (acc) => request(`/api/accounts/${encodeURIComponent(acc)}/status`),
  accountTx: (acc) => cachedGet(`/api/accounts/${encodeURIComponent(acc)}/transactions`),
  search: (q, limit = 10) => request(`/api/search?q=${encodeURIComponent(q)}&limit=${limit}`),
  metrics: () => cachedGet("/api/metrics", 60000),
  liveFeed: (limit = 80, q = "", band = "") =>
    request(`/api/live/feed?limit=${limit}${q ? `&q=${encodeURIComponent(q)}` : ""}${band ? `&band=${encodeURIComponent(band)}` : ""}`),
  alerts: (sinceId = 0, status = "") =>
    request(`/api/alerts?since_id=${sinceId}${status ? `&status=${encodeURIComponent(status)}` : ""}`),
  patchAlert: async (id, status) => {
    const res = await request(`/api/alerts/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    invalidateCache();
    return res;
  },
  alertsCsvUrl: () => "/api/export/alerts.csv",
  postTransactions: async (payload) => {
    const res = await request("/api/transactions", { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  uploadInit: (payload) => request("/api/uploads/init", { method: "POST", body: JSON.stringify(payload) }),
  uploadPreview: (fileSlice, filename) => {
    const form = new FormData();
    form.append("file", fileSlice, filename);
    return request("/api/uploads/preview", { method: "POST", body: form });
  },
  uploadChunk: (uploadId, index, blob, signal) =>
    request(`/api/uploads/${uploadId}/chunk?index=${index}`, {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream" },
      body: blob,
      signal,
    }),
  uploadComplete: async (uploadId, columnMapping = null) => {
    const res = await request(`/api/uploads/${uploadId}/complete`, {
      method: "POST",
      body: JSON.stringify(columnMapping ? { column_mapping: columnMapping } : {}),
    });
    invalidateCache();
    return res;
  },
  uploadStatus: (uploadId) => request(`/api/uploads/${uploadId}`),
  uploadHistory: () => request("/api/uploads"),
  uploadCancel: (uploadId) => request(`/api/uploads/${uploadId}`, { method: "DELETE" }),
  datasets: () => request("/api/datasets"),
  datasetDetail: (id, q = "", limit = 100, offset = 0) =>
    request(`/api/datasets/${id}?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`),
  replayStart: () => request("/api/replay/start", { method: "POST" }),
  replayPause: () => request("/api/replay/pause", { method: "POST" }),
  replayResume: () => request("/api/replay/resume", { method: "POST" }),
  replayReset: () => request("/api/replay/reset", { method: "POST" }),
  replayStop: () => request("/api/replay/stop", { method: "POST" }),
  replaySpeed: (speed) => request("/api/replay/speed", { method: "POST", body: JSON.stringify({ speed }) }),
  replayStatus: () => request("/api/replay/status"),
  cases: (status = "") => request(`/api/cases${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  caseDetail: (id) => request(`/api/cases/${id}`),
  createCase: async (payload) => {
    const res = await request("/api/cases", { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  patchCase: async (id, payload) => {
    const res = await request(`/api/cases/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  addCaseNote: async (id, note) => {
    const res = await request(`/api/cases/${id}/notes`, { method: "POST", body: JSON.stringify({ note }) });
    invalidateCache();
    return res;
  },
  recommendFreeze: async (acc, payload) => {
    const res = await request(`/api/accounts/${encodeURIComponent(acc)}/freeze-recommend`, { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  approveFreeze: async (acc, payload) => {
    const res = await request(`/api/accounts/${encodeURIComponent(acc)}/freeze-approve`, { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  simulateFreeze: async (acc, payload) => {
    const res = await request(`/api/accounts/${encodeURIComponent(acc)}/freeze-simulate`, { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  clearAccount: async (acc, payload) => {
    const res = await request(`/api/accounts/${encodeURIComponent(acc)}/clear`, { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  freezeRecommendations: () => request("/api/freeze-recommendations"),
  assistantQuery: (query, ringId = null, acc = null) =>
    request("/api/assistant/query", { method: "POST", body: JSON.stringify({ query, ring_id: ringId, acc }) }),
  audit: (limit = 120) => request(`/api/audit?limit=${limit}`),
  settings: () => request("/api/settings"),
  updateSettings: async (payload) => {
    const res = await request("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  dbStats: () => request("/api/db/stats"),
  resetLive: async () => {
    const res = await request("/api/admin/reset-live", { method: "POST", body: JSON.stringify({ confirm: true }) });
    invalidateCache();
    return res;
  },
  liveAnalysis: () => request("/api/analyses/live"),
  sessionAnalysis: (sid) => request(`/api/analyses/session/${encodeURIComponent(sid)}`),
  generateReport: async (payload) => {
    const res = await request("/api/reports/generate", { method: "POST", body: JSON.stringify(payload) });
    invalidateCache();
    return res;
  },
  reportsList: (analysisType = "", q = "") =>
    request(`/api/reports?limit=100${analysisType ? `&analysis_type=${encodeURIComponent(analysisType)}` : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}`),
  reportDetail: (reportId) => request(`/api/reports/${encodeURIComponent(reportId)}`),
  reportPdfUrl: (reportId) => `/api/reports/${encodeURIComponent(reportId)}/pdf`,
  reportCsvUrl: (reportId) => `/api/reports/${encodeURIComponent(reportId)}/csv`,
  reportPngUrl: (reportId) => `/api/reports/${encodeURIComponent(reportId)}/graph.png`,
};
