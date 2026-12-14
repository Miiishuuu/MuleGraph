/* App bootstrap: health, settings sync, WebSocket live alerts + tx feed, AI notification popups, sound chime, shortcuts */

import { api } from "./api.js";
import { initAssistantDrawer } from "./assistant.js";
import { navigate, parseHash, renderCurrentRoute } from "./router.js";
import { invalidateCache, setK, setSoundEnabled, setThresholdState, state } from "./state.js";
import { closeModal, el, fmtCompactMoney, openModal, playAlertBeep, priorityBadge, toast, unlockAudio } from "./ui.js";

let wsRetryMs = 1000;
let pollTimer = null;
let lastAlertId = 0;

function updateWsPill(status) {
  state.wsStatus = status;
  const pill = document.getElementById("ws-status-pill");
  if (!pill) return;
  pill.replaceChildren();
  if (status === "live") {
    pill.appendChild(el("span", { class: "pulse-dot" }));
    pill.appendChild(document.createTextNode("Live Stream"));
    pill.className = "pill pill-low";
  } else if (status === "reconnecting") {
    pill.textContent = "Reconnecting...";
    pill.className = "pill pill-med";
  } else {
    pill.textContent = status;
    pill.className = "pill pill-muted";
  }
}

function showAiDetectionPopup(alert) {
  const stack = document.getElementById("ai-alert-popup-stack");
  if (!stack) return;
  const pct = Math.round(Number(alert.risk || 0) * 100);
  const category = alert.detection_type || "Suspicious Activity Detected";
  const ringLabel = alert.ring_id ? `MR-${String(alert.ring_id).padStart(3, "0")}` : alert.acc;
  const prio = alert.priority || (pct >= 90 ? "CRITICAL" : pct >= 80 ? "HIGH" : "MEDIUM");

  const card = el("div", { class: "ai-alert-card", role: "alert" }, [
    el("div", { class: "row-gap", style: "justify-content:space-between;margin-bottom:6px" }, [
      el("span", { style: "font-size:11px;font-weight:800;letter-spacing:.06em;color:#93c5fd", text: `MULEGRAPH AI • ${category.toUpperCase()}` }),
      priorityBadge(prio),
    ]),
    el("div", { style: "font-size:14px;font-weight:800;margin-bottom:4px", text: `${alert.ring_id ? `Ring ${ringLabel}` : `Account ${alert.acc}`}  •  Risk ${pct}/100` }),
    el("div", { style: "font-size:12px;color:#cbd5e1;margin-bottom:8px", text: `Linked: ${alert.linked_accounts ?? "-"} accounts   |   Volume: ${fmtCompactMoney(alert.amount_involved || 0)}` }),
    el("div", { class: "row-gap", style: "justify-content:space-between" }, [
      el("button", {
        type: "button",
        class: "btn btn-primary btn-sm",
        text: "Open Investigation",
        onclick: () => {
          card.remove();
          if (alert.ring_id) navigate("ring", String(alert.ring_id));
          else navigate("account", alert.acc);
        },
      }),
      el("button", { type: "button", class: "btn btn-dark-ghost btn-sm", text: "Dismiss", onclick: () => card.remove() }),
    ]),
  ]);

  stack.prepend(card);
  while (stack.children.length > 3) stack.lastChild.remove();
  setTimeout(() => card.remove(), 9500);
}

function handleIncomingAlert(alert, fromLiveStream = true) {
  if (!alert || state.liveAlerts.some((a) => a.id === alert.id)) return;
  state.liveAlerts.unshift(alert);
  if (state.liveAlerts.length > 200) state.liveAlerts.pop();
  lastAlertId = Math.max(lastAlertId, Number(alert.id) || 0);
  state.alertTimestamps.push(Date.now());

  const { route } = parseHash();
  if (route !== "live") {
    state.unreadAlerts += 1;
    const badge = document.getElementById("nav-alert-badge");
    if (badge) {
      badge.textContent = String(state.unreadAlerts);
      badge.classList.remove("hidden");
    }
  }

  const aria = document.getElementById("live-aria-region");
  if (aria) aria.textContent = `New ${alert.priority || alert.band} detection for ${alert.acc}`;

  if (fromLiveStream && !state.chimeSeenIds.has(alert.id)) {
    state.chimeSeenIds.add(alert.id);
    if (state.soundEnabled) playAlertBeep();
    showAiDetectionPopup(alert);
  }
  window.dispatchEvent(new CustomEvent("mg-alert", { detail: alert }));
}

function startPollingFallback() {
  if (pollTimer) return;
  updateWsPill("Polling");
  pollTimer = setInterval(async () => {
    try {
      const res = await api.alerts(lastAlertId);
      (res.alerts || []).reverse().forEach((a) => handleIncomingAlert(a, true));
    } catch {
      // Transient polling errors ignored
    }
  }, 4000);
}

function connectAlertsWs() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/ws/alerts`);
  ws.onopen = () => {
    wsRetryMs = 1000;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    updateWsPill("live");
  };
  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "alert" && msg.alert) handleIncomingAlert(msg.alert, true);
      else if (msg.type === "tx" && Array.isArray(msg.items)) {
        state.liveFeed = [...msg.items.reverse(), ...state.liveFeed].slice(0, 120);
        window.dispatchEvent(new CustomEvent("mg-tx", { detail: msg.items }));
      }
    } catch {
      // Ignore malformed frame
    }
  };
  ws.onclose = () => {
    updateWsPill("reconnecting");
    startPollingFallback();
    setTimeout(connectAlertsWs, wsRetryMs);
    wsRetryMs = Math.min(16000, wsRetryMs * 2);
  };
  ws.onerror = () => ws.close();
}

export async function openSettingsModal() {
  let cfg = { alert_threshold: state.threshold, critical_threshold: 0.9, auto_simulated_freeze: false, alert_dedupe_minutes: 15 };
  try {
    cfg = await api.settings();
  } catch {
    // Fallback to state values
  }
  const threshInp = el("input", { type: "number", min: "0.50", max: "0.99", step: "0.01", value: Number(cfg.alert_threshold).toFixed(2) });
  const critInp = el("input", { type: "number", min: "0.75", max: "0.99", step: "0.01", value: Number(cfg.critical_threshold ?? 0.9).toFixed(2) });
  const autoFreezeChk = el("input", { type: "checkbox", checked: Boolean(cfg.auto_simulated_freeze) });
  const dedupeInp = el("input", { type: "number", min: "1", max: "120", step: "1", value: String(cfg.alert_dedupe_minutes) });
  const soundChk = el("input", { type: "checkbox", checked: state.soundEnabled });

  openModal("Risk Threshold & Freeze Governance Settings", [
    el("p", { class: "page-subtitle", style: "margin-bottom:14px", text: "Adjusting thresholds dynamically recalculates flagged accounts and alerts without changing the trained ML model." }),
    el("div", { class: "stack" }, [
      el("label", { class: "stack" }, [el("span", { text: "Suspicious Alert Risk Threshold (0.50 – 0.99)", style: "font-weight:700;font-size:12.5px" }), threshInp]),
      el("label", { class: "stack" }, [el("span", { text: "Critical Risk Threshold (0.75 – 0.99) — triggers urgent freeze recommendation", style: "font-weight:700;font-size:12.5px" }), critInp]),
      el("label", { class: "stack" }, [el("span", { text: "Alert Deduplication Window (1 – 120 minutes)", style: "font-weight:700;font-size:12.5px" }), dedupeInp]),
      el("label", { class: "row-gap" }, [autoFreezeChk, el("span", { text: "Auto-execute Simulated Freeze (prototype only — labelled 'Simulated Frozen')" })]),
      el("label", { class: "row-gap" }, [soundChk, el("span", { text: "Enable audible alert beep for every newly detected suspicious account" })]),
      el("div", { class: "row-gap", style: "margin-top:8px" }, [
        el("button", {
          type: "button",
          class: "btn btn-primary",
          text: "Save & Recalculate Views",
          onclick: async () => {
            try {
              const saved = await api.updateSettings({
                alert_threshold: Number(threshInp.value),
                critical_threshold: Number(critInp.value),
                auto_simulated_freeze: Boolean(autoFreezeChk.checked),
                alert_dedupe_minutes: Number(dedupeInp.value),
              });
              setThresholdState(saved.alert_threshold);
              setSoundEnabled(soundChk.checked);
              syncThresholdPill();
              syncSoundButton();
              invalidateCache();
              closeModal();
              toast(`Thresholds updated (${Math.round(saved.alert_threshold * 100)}% alert / ${Math.round(saved.critical_threshold * 100)}% critical).`);
              await renderCurrentRoute();
            } catch (err) {
              toast(err.message, true);
            }
          },
        }),
        el("button", { type: "button", class: "btn btn-outline", text: "Cancel", onclick: closeModal }),
      ]),
    ]),
  ]);
}

function syncThresholdPill() {
  const pill = document.getElementById("btn-threshold-pill");
  if (pill) pill.textContent = `Threshold: ${Math.round(state.threshold * 100)}%`;
}

function syncSoundButton() {
  const btn = document.getElementById("btn-sound-toggle");
  if (!btn) return;
  btn.textContent = state.soundEnabled ? "Sound On" : "Muted";
  btn.setAttribute("aria-pressed", String(state.soundEnabled));
}

function setupMobileMenu() {
  const toggle = document.getElementById("btn-menu-toggle");
  const sidebar = document.getElementById("app-sidebar");
  const backdrop = document.getElementById("sidebar-backdrop");
  if (!toggle || !sidebar || !backdrop) return;
  const closeMenu = () => {
    sidebar.classList.remove("open");
    backdrop.classList.add("hidden");
  };
  toggle.addEventListener("click", () => {
    const next = !sidebar.classList.contains("open");
    sidebar.classList.toggle("open", next);
    backdrop.classList.toggle("hidden", !next);
  });
  backdrop.addEventListener("click", closeMenu);
  window.addEventListener("hashchange", closeMenu);
}

function setupGlobalSearch() {
  const input = document.getElementById("global-search");
  const menu = document.getElementById("global-search-menu");
  if (!input || !menu) return;
  let timer = null;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) { menu.classList.add("hidden"); return; }
    timer = setTimeout(async () => {
      try {
        const res = await api.search(q, 8);
        const items = res.results || [];
        if (!items.length) {
          menu.replaceChildren(el("div", { class: "search-option", text: "No matching accounts" }));
        } else {
          menu.replaceChildren(
            ...items.map((it) =>
              el("button", {
                type: "button",
                class: "search-option",
                onclick: () => { menu.classList.add("hidden"); navigate("account", it.acc); },
              }, [el("span", { text: it.acc, class: "mono" }), el("span", { text: `${it.band} (${Math.round(it.risk * 100)}%)` })])
            )
          );
        }
        menu.classList.remove("hidden");
      } catch {
        menu.classList.add("hidden");
      }
    }, 240);
  });
  document.addEventListener("click", (evt) => {
    if (!menu.contains(evt.target) && evt.target !== input) menu.classList.add("hidden");
  });
}

function setupKeyboardShortcuts() {
  document.addEventListener("keydown", (evt) => {
    const tag = (evt.target && evt.target.tagName) || "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (evt.key === "Escape") { closeModal(); return; }
    if (inInput) return;
    if (evt.key === "/") {
      evt.preventDefault();
      document.getElementById("global-search")?.focus();
    } else if (evt.key === "?") {
      openModal("Keyboard Shortcuts", [
        el("ul", {}, [
          el("li", { text: "/ — Focus account search" }),
          el("li", { text: "[ / ] — Previous / next hop in Time Machine or ring step" }),
          el("li", { text: "Esc — Close open modal" }),
        ]),
      ]);
    } else if (evt.key === "[" || evt.key === "]") {
      window.dispatchEvent(new CustomEvent("mg-ring-step", { detail: evt.key === "]" ? 1 : -1 }));
    }
  });
}

async function init() {
  document.body.addEventListener("click", unlockAudio, { once: true });

  const slider = document.getElementById("global-k-slider");
  const kVal = document.getElementById("global-k-value");
  if (slider && kVal) {
    slider.value = String(state.k);
    kVal.textContent = String(state.k);
    slider.addEventListener("input", () => { kVal.textContent = slider.value; });
    slider.addEventListener("change", () => {
      setK(Number(slider.value));
      const { route, param } = parseHash();
      navigate(route, param);
    });
  }

  document.getElementById("btn-open-settings")?.addEventListener("click", openSettingsModal);
  document.getElementById("btn-threshold-pill")?.addEventListener("click", openSettingsModal);
  document.getElementById("btn-sound-toggle")?.addEventListener("click", () => {
    unlockAudio();
    setSoundEnabled(!state.soundEnabled);
    syncSoundButton();
    if (state.soundEnabled) playAlertBeep();
  });
  document.getElementById("btn-shortcuts")?.addEventListener("click", () => {
    openModal("Keyboard Shortcuts", [
      el("ul", {}, [
        el("li", { text: "/ — Focus account search" }),
        el("li", { text: "[ / ] — Step between rings" }),
        el("li", { text: "Esc — Close dialogs" }),
      ]),
    ]);
  });

  syncSoundButton();
  setupMobileMenu();
  setupGlobalSearch();
  setupKeyboardShortcuts();
  initAssistantDrawer();

  try {
    const [health, cfg, existingAlerts] = await Promise.all([api.health(), api.settings(), api.alerts(0)]);
    state.health = health;
    setThresholdState(cfg.alert_threshold || 0.7);
    syncThresholdPill();

    const srcBadge = document.getElementById("sidebar-source-badge");
    if (srcBadge) {
      srcBadge.textContent = health.source === "demo" ? "Simulated Transaction Stream" : "Uploaded / API Transaction Store";
    }
    state.liveAlerts = existingAlerts.alerts || [];
    state.liveAlerts.forEach((a) => state.chimeSeenIds.add(a.id));
    if (state.liveAlerts.length) lastAlertId = Number(state.liveAlerts[0].id) || 0;
  } catch (err) {
    toast(`Backend initialization warning: ${err.message}`, true);
  }

  connectAlertsWs();
  window.addEventListener("hashchange", renderCurrentRoute);
  await renderCurrentRoute();
}

init();
