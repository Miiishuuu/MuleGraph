/* Shared application state with safe localStorage persistence */

function readStore(key, fallback) {
  try {
    const val = window.localStorage.getItem(key);
    return val === null ? fallback : JSON.parse(val);
  } catch {
    return fallback;
  }
}

function writeStore(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota or private-mode failures
  }
}

export const state = {
  k: Number(readStore("mg_k", 200)) || 200,
  layout: readStore("mg_layout", "cose") || "cose",
  replaySpeed: Number(readStore("mg_speed", 10)) || 10,
  soundEnabled: readStore("mg_sound", true) !== false,
  threshold: 0.7,
  unreadAlerts: 0,
  liveAlerts: [],
  liveFeed: [],
  alertTimestamps: [],
  chimeSeenIds: new Set(),
  aiHistory: [],
  health: null,
  wsStatus: "connecting",
  cache: new Map(),
  listeners: new Set(),
};

export function setK(nextK) {
  const clamped = Math.max(20, Math.min(1000, Number(nextK) || 200));
  state.k = clamped;
  writeStore("mg_k", clamped);
  notify();
}

export function setLayout(layout) {
  state.layout = layout === "breadthfirst" ? "breadthfirst" : "cose";
  writeStore("mg_layout", state.layout);
}

export function setReplaySpeedState(speed) {
  state.replaySpeed = Math.max(1, Math.min(50, Number(speed) || 10));
  writeStore("mg_speed", state.replaySpeed);
}

export function setSoundEnabled(enabled) {
  state.soundEnabled = Boolean(enabled);
  writeStore("mg_sound", state.soundEnabled);
  notify();
}

export function setThresholdState(val) {
  state.threshold = Math.max(0.5, Math.min(0.99, Number(val) || 0.7));
  notify();
}

export function invalidateCache() {
  state.cache.clear();
}

export function subscribe(fn) {
  state.listeners.add(fn);
  return () => state.listeners.delete(fn);
}

export function notify() {
  for (const fn of state.listeners) {
    try {
      fn(state);
    } catch {
      // Ignore subscriber errors
    }
  }
}
