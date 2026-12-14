/* Grounded AI Investigation Assistant drawer & widget */

import { api } from "./api.js";
import { navigate } from "./router.js";
import { state } from "./state.js";
import { el, toast } from "./ui.js";

function renderMessages(container, messages) {
  container.replaceChildren(
    ...messages.map((m) => {
      const cls = m.role === "user" ? "msg-bubble msg-user" : "msg-bubble msg-bot";
      const children = [el("div", { text: m.text })];
      if (m.evidence && (m.evidence.acc || m.evidence.ring_id)) {
        const actions = [];
        if (m.evidence.acc) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-outline btn-sm",
              text: `Open ${m.evidence.acc}`,
              onclick: () => navigate("account", m.evidence.acc),
            })
          );
        }
        if (m.evidence.ring_id) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-primary btn-sm",
              text: `Open MR-${String(m.evidence.ring_id).padStart(3, "0")}`,
              onclick: () => navigate("ring", String(m.evidence.ring_id)),
            })
          );
        }
        children.push(el("div", { class: "row-gap", style: "margin-top:6px" }, actions));
      }
      return el("div", { class: cls }, children);
    })
  );
  container.scrollTop = container.scrollHeight;
}

export async function askAssistant(query, ringId = null, acc = null) {
  const drawer = document.getElementById("assistant-drawer");
  const msgBox = document.getElementById("assistant-messages");
  if (drawer) drawer.classList.remove("hidden");
  state.aiHistory.push({ role: "user", text: query });
  if (msgBox) renderMessages(msgBox, state.aiHistory);

  try {
    const res = await api.assistantQuery(query, ringId, acc);
    state.aiHistory.push({ role: "assistant", text: res.answer, evidence: res.evidence || {} });
  } catch (err) {
    state.aiHistory.push({ role: "assistant", text: `Query error: ${err.message}`, evidence: {} });
    toast(err.message, true);
  }
  if (msgBox) renderMessages(msgBox, state.aiHistory);
}

export function initAssistantDrawer() {
  const drawer = document.getElementById("assistant-drawer");
  const msgBox = document.getElementById("assistant-messages");
  const chips = document.getElementById("assistant-chips");
  const form = document.getElementById("assistant-form");
  const input = document.getElementById("assistant-input");
  const openBtn = document.getElementById("btn-open-assistant");
  const closeBtn = document.getElementById("btn-close-assistant");
  if (!drawer || !msgBox || !form || !input) return;

  if (!state.aiHistory.length) {
    state.aiHistory.push({
      role: "assistant",
      text: "Grounded Investigation Assistant ready. Queries use stored transactions, graph analytics, and XGBoost contributions only (no external LLM connected).",
      evidence: {},
    });
  }
  renderMessages(msgBox, state.aiHistory);

  const prompts = [
    "Summarise MR-001",
    "Which account received the highest amount in MR-001?",
    "Trace the transaction path across hops in MR-001",
    "Summarise overall risk findings",
  ];
  if (chips) {
    chips.replaceChildren(
      ...prompts.map((p) =>
        el("button", {
          type: "button",
          class: "btn btn-outline btn-sm",
          text: p,
          onclick: () => askAssistant(p),
        })
      )
    );
  }

  openBtn?.addEventListener("click", () => {
    drawer.classList.toggle("hidden");
    if (!drawer.classList.contains("hidden")) input.focus();
  });
  closeBtn?.addEventListener("click", () => drawer.classList.add("hidden"));
  form.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    await askAssistant(q);
  });
}
