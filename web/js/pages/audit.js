/* Compliance & Audit Page: Policy Settings, Freeze Governance Queue, Cases, and Chronological Audit History */

import { api } from "../api.js";
import { navigate } from "../router.js";
import { setThresholdState } from "../state.js";
import { accountStatusBadge, el, errorBanner, openModal, skeletonGrid, toast } from "../ui.js";

export async function render(container) {
  container.replaceChildren(skeletonGrid(4));

  try {
    const [auditRes, freezeRes, casesRes, settings] = await Promise.all([
      api.audit(200),
      api.freezeRecommendations(),
      api.cases(),
      api.settings(),
    ]);

    const audits = auditRes.audit || [];
    const freezes = freezeRes.recommendations || [];
    const cases = casesRes.cases || [];

    // Policy Thresholds & Auto-Simulated Freeze Settings Card
    const threshInp = el("input", { type: "number", min: "0.50", max: "0.99", step: "0.01", value: Number(settings.alert_threshold).toFixed(2), style: "width:90px" });
    const critInp = el("input", { type: "number", min: "0.75", max: "0.99", step: "0.01", value: Number(settings.critical_threshold ?? 0.9).toFixed(2), style: "width:90px" });
    const dedupeInp = el("input", { type: "number", min: "1", max: "120", step: "1", value: String(settings.alert_dedupe_minutes), style: "width:80px" });
    const autoFreezeChk = el("input", { type: "checkbox", checked: Boolean(settings.auto_simulated_freeze) });

    const cfgCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: "Threshold, Critical Review & Freeze Policy Settings" }),
        el("span", { class: "pill pill-muted", text: "All updates audited immutably" }),
      ]),
      el("div", { class: "row-gap" }, [
        el("label", {}, ["Alert Threshold (0.50–0.99)", threshInp]),
        el("label", {}, ["Critical Threshold (0.75–0.99)", critInp]),
        el("label", {}, ["Dedupe (min)", dedupeInp]),
        el("label", {}, [autoFreezeChk, "Auto-execute Simulated Freeze on Critical"]),
        el("button", {
          type: "button",
          class: "btn btn-primary btn-sm",
          text: "Update Policy",
          onclick: async () => {
            const updated = await api.updateSettings({
              alert_threshold: Number(threshInp.value),
              critical_threshold: Number(critInp.value),
              auto_simulated_freeze: Boolean(autoFreezeChk.checked),
              alert_dedupe_minutes: Number(dedupeInp.value),
            });
            setThresholdState(updated.alert_threshold);
            toast("Compliance policy updated and logged to audit history.");
            await render(container);
          },
        }),
      ]),
    ]);

    // Freeze Recommendation Governance Queue
    const freezeCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: `Freeze Recommendation & Simulated Hold Queue (${freezes.length})` }),
        el("span", { class: "pill pill-muted", text: "Status: Flagged -> Freeze Recommended -> Freeze Requested -> Simulated Frozen / Cleared" }),
      ]),
      freezes.length
        ? el("div", { class: "table-wrap" }, [
            el("table", {}, [
              el("thead", {}, el("tr", {}, ["ID", "Account", "Model Risk", "Status", "Requester", "Approver", "Reason", "Actions"].map((h) => el("th", { text: h })))),
              el("tbody", {}, freezes.map((f) =>
                el("tr", {}, [
                  el("td", { class: "mono tabular", text: `FR-${String(f.id).padStart(3, "0")}` }),
                  el("td", { class: "mono", text: f.acc }),
                  el("td", { class: "tabular", text: `${Math.round(Number(f.model_risk || 0) * 100)}/100` }),
                  el("td", {}, [accountStatusBadge(f.status === "simulated_frozen" ? "Simulated Frozen" : f.status)]),
                  el("td", { text: f.requested_by || "-" }),
                  el("td", { text: f.approved_by || "-" }),
                  el("td", { style: "max-width:220px", text: f.rationale || "" }),
                  el("td", {}, [
                    el("div", { class: "row-gap" }, [
                      el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Account", onclick: () => navigate("account", f.acc) }),
                      f.status === "recommended"
                        ? el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Approve", onclick: async () => { await api.approveFreeze(f.acc, { rec_id: f.id, rationale: "Approved from Governance Queue" }); toast(`Approved freeze request #${f.id}.`); await render(container); } })
                        : null,
                      f.status !== "simulated_frozen"
                        ? el("button", { type: "button", class: "btn btn-danger btn-sm", text: "Simulate Freeze", onclick: async () => { await api.simulateFreeze(f.acc, { rec_id: f.id, rationale: "Simulated execution from Governance Queue" }); toast(`Executed Simulated Frozen status for #${f.id}.`); await render(container); } })
                        : null,
                    ]),
                  ]),
                ])
              )),
            ]),
          ])
        : el("p", { class: "page-subtitle", text: "No freeze recommendations submitted yet." }),
    ]);

    // Investigation Cases Table
    const casesCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, el("span", { text: `Investigation Cases (${cases.length})` })),
      cases.length
        ? el("div", { class: "table-wrap" }, [
            el("table", {}, [
              el("thead", {}, el("tr", {}, ["Case ID", "Title", "Status", "Priority", "Updated", "Action"].map((h) => el("th", { text: h })))),
              el("tbody", {}, cases.map((c) =>
                el("tr", {}, [
                  el("td", { class: "mono tabular", text: `#${c.id}` }),
                  el("td", { text: c.title }),
                  el("td", { text: c.status }),
                  el("td", { text: c.priority }),
                  el("td", { class: "tabular", text: String(c.updated_at || "").replace("T", " ").slice(0, 16) }),
                  el("td", {}, [
                    el("button", {
                      type: "button",
                      class: "btn btn-outline btn-sm",
                      text: "Open Case",
                      onclick: async () => {
                        const det = await api.caseDetail(c.id);
                        const noteInp = el("input", { type: "text", placeholder: "Add investigator note...", style: "flex:1" });
                        const stSel = el("select", {}, ["open", "under_review", "hold_recommended", "closed_confirmed", "closed_false_positive"].map((s) => el("option", { value: s, text: s, selected: s === det.status })));
                        openModal(`Case #${det.id} — ${det.title}`, [
                          el("p", { class: "page-subtitle", text: det.summary || "" }),
                          el("div", { class: "row-gap", style: "margin:10px 0" }, [
                            stSel,
                            el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Save Status", onclick: async () => { await api.patchCase(det.id, { status: stSel.value }); toast("Case updated."); await render(container); } }),
                          ]),
                          el("div", { class: "row-gap", style: "margin:10px 0" }, [
                            noteInp,
                            el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Add Note", onclick: async () => { if (!noteInp.value.trim()) return; await api.addCaseNote(det.id, noteInp.value.trim()); toast("Note saved."); await render(container); } }),
                          ]),
                          el("ul", { style: "font-size:12px" }, (det.notes || []).map((n) => el("li", { text: `[${n.created_at}] ${n.author}: ${n.note}` }))),
                        ]);
                      },
                    }),
                  ]),
                ])
              )),
            ]),
          ])
        : el("p", { class: "page-subtitle", text: "No formal investigation cases opened yet." }),
    ]);

    // Chronological Immutable Compliance & Audit Ledger
    const chronological = [...audits].reverse();
    const auditCard = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: `Immutable Compliance & Audit History (${chronological.length})` }),
        el("span", { class: "pill pill-violet", text: "Chronological Append-Only Trail" }),
      ]),
      chronological.length
        ? el("div", { class: "table-wrap" }, [
            el("table", {}, [
              el("thead", {}, el("tr", {}, ["Timestamp", "Investigator ID", "Activity Type", "Account / Ring / Report ID", "Previous Status", "New Status", "Result"].map((h) => el("th", { text: h })))),
              el("tbody", {}, chronological.map((a) => {
                const det = a.detail || {};
                const entityRef = `${a.entity}: ${a.entity_id}`;
                return el("tr", {}, [
                  el("td", { class: "tabular", text: String(a.ts || "").replace("T", " ").slice(0, 19) }),
                  el("td", { class: "mono", text: a.actor }),
                  el("td", { class: "mono", style: "font-weight:700", text: a.action }),
                  el("td", { class: "mono", text: entityRef }),
                  el("td", { text: det.prev_status || "-" }),
                  el("td", { text: det.new_status || "-" }),
                  el("td", { text: det.result || "recorded" }),
                ]);
              })),
            ]),
          ])
        : el("p", { class: "page-subtitle", text: "No audit records recorded yet." }),
    ]);

    container.replaceChildren(
      el("div", { class: "page-header" }, [
        el("div", {}, [
          el("h1", { class: "page-title", text: "Compliance, Freeze Governance & Audit Trail" }),
          el("p", { class: "page-subtitle", text: "Chronological immutable ledger recording uploads, analyses, detections, freezes, report exports, and threshold updates." }),
        ]),
      ]),
      cfgCard,
      freezeCard,
      casesCard,
      auditCard
    );
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container)));
  }
}
