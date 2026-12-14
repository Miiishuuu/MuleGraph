/* Live Transaction Intelligence: Exclusive Suspicious Accounts View, Detection Counts, Layman AI Summary & Reports */

import { api } from "../api.js";
import { navigate } from "../router.js";
import { setReplaySpeedState, state } from "../state.js";
import { accountStatusBadge, el, emptyState, errorBanner, fmtCompactMoney, fmtMoney, kpiCard, priorityBadge, skeletonGrid, toast } from "../ui.js";

export async function render(container) {
  container.replaceChildren(skeletonGrid(4));
  let searchFilter = "";
  let savedReport = null;
  const knownAccs = new Set();

  try {
    const [liveData, replay] = await Promise.all([api.liveAnalysis(), api.replayStatus()]);
    (liveData.suspicious_accounts || []).forEach((a) => knownAccs.add(a.acc));

    const headerBanner = el("div", { class: "card", style: "margin-bottom:16px;border-left:4px solid var(--blue)" });
    const summaryBox = el("div", { class: "card layman-summary-box", style: "margin-bottom:16px" });
    const suspQueueCard = el("div", { class: "card", style: "margin-bottom:16px" });
    const suspTbody = el("tbody");
    const statusText = el("span", {
      class: "pill pill-blue tabular",
      text: `Stream: ${replay.state} | Processed: ${replay.processed}/${replay.total} | Alerts: ${replay.alerts}`,
    });

    let lastRenderSig = "";

    function drawLiveSections(data, rStatus, force = false) {
      const sig = `${data.accounts_checked}|${data.suspicious_count}|${data.total_suspicious_amt}|${data.rings_detected}|${rStatus?.state}|${rStatus?.processed}|${searchFilter}|${savedReport?.report_code || ""}`;
      if (!force && sig === lastRenderSig) return;
      lastRenderSig = sig;
      const susp = (data.suspicious_accounts || []).filter((a) => {
        if (!searchFilter) return true;
        return a.acc.toLowerCase().includes(searchFilter) || (a.ring_code || "").toLowerCase().includes(searchFilter);
      });
      const reportBtns = el("div", { class: "row-gap" }, [
        el("button", {
          type: "button",
          class: "btn btn-primary btn-sm",
          text: "Generate Investigation Report",
          onclick: async () => {
            savedReport = await api.generateReport({ analysis_type: "LIVE" });
            toast(`Saved permanent Live Report ${savedReport.report_code}.`);
            drawLiveSections(data, rStatus);
          },
        }),
        el("button", {
          type: "button",
          class: "btn btn-outline btn-sm",
          text: "Download Report (PDF)",
          onclick: async () => {
            if (!savedReport) savedReport = await api.generateReport({ analysis_type: "LIVE" });
            window.open(api.reportPdfUrl(savedReport.report_code), "_blank");
          },
        }),
        savedReport ? el("a", { href: api.reportCsvUrl(savedReport.report_code), class: "btn btn-outline btn-sm", text: "Download CSV" }) : null,
      ]);

      headerBanner.replaceChildren(
        el("div", { class: "page-header", style: "margin-bottom:12px" }, [
          el("div", {}, [
            el("div", { class: "row-gap", style: "margin-bottom:6px" }, [
              el("span", { class: "pill pill-violet", text: "Simulated Transaction Stream / Live Engine" }),
              el("span", { class: "pill pill-critical", text: `${data.suspicious_count} / ${data.accounts_checked} Mule Accounts Detected` }),
            ]),
            el("h2", { class: "page-title", text: `ACCOUNTS CHECKED: ${data.accounts_checked.toLocaleString()}   |   MULE ACCOUNTS DETECTED: ${data.suspicious_count.toLocaleString()}   |   NON-SUSPICIOUS: ${data.non_suspicious_count.toLocaleString()}` }),
          ]),
          reportBtns,
        ]),
        el("div", { class: "grid-kpis", style: "margin-bottom:0" }, [
          kpiCard("Accounts Checked", String(data.accounts_checked), "Total accounts monitored in active window.", { subtitle: "Live + window" }),
          kpiCard("Mule Accounts Detected", String(data.suspicious_count), `Accounts >= ${Math.round((data.threshold || 0.7) * 100)}% risk threshold.`, { accent: "red", subtitle: "Suspicious queue below" }),
          kpiCard("Non-Suspicious Accounts", String(data.non_suspicious_count), "Normal accounts excluded from alert queue.", { accent: "green", subtitle: "Normal traffic" }),
          kpiCard("Suspicious Amount", fmtCompactMoney(data.total_suspicious_amt), "Total volume across flagged accounts.", { accent: "orange", subtitle: `${data.rings_detected} mule ring(s)` }),
          kpiCard("Critical / High Risk", `${data.critical_alerts_count} / ${data.high_risk_accounts}`, `Critical >= ${Math.round((data.critical_threshold || 0.9) * 100)}% / High >= 80%.`, { accent: "violet", subtitle: "Auto-review policy" }),
        ])
      );

      summaryBox.replaceChildren(
        el("div", { class: "card-title" }, [
          el("span", { text: "MuleGraph AI Investigation Summary" }),
          el("span", { class: "pill pill-violet", text: "Live Analysis Summary" }),
        ]),
        ...String(data.ai_summary || "").split("\n\n").map((p) => el("p", { style: "margin:0 0 8px;color:var(--text-2);font-size:13.5px", text: p }))
      );

      if (!susp.length) {
        suspTbody.replaceChildren(
          el("tr", {}, el("td", { colspan: 10, class: "page-subtitle", text: "No suspicious accounts detected above threshold in active stream." }))
        );
      } else {
        suspTbody.replaceChildren(
          ...susp.slice(0, 120).map((a) => {
            const isNew = !knownAccs.has(a.acc);
            knownAccs.add(a.acc);
            return el("tr", { class: isNew ? "clickable row-highlight" : "clickable", onclick: () => navigate("account", a.acc) }, [
              el("td", { class: "mono", style: "font-weight:700", text: a.acc }),
              el("td", {}, [priorityBadge(a.priority), el("div", { class: "tabular", style: "font-weight:800;font-size:12px", text: `${Math.round(a.risk_pct)}/100` })]),
              el("td", { class: "tabular", text: fmtMoney(a.in_amt) }),
              el("td", { class: "tabular", text: fmtMoney(a.out_amt) }),
              el("td", { class: "mono", style: "font-size:11.5px;max-width:130px", text: (a.senders || []).slice(0, 3).join(", ") || "-" }),
              el("td", { class: "mono", style: "font-size:11.5px;max-width:130px", text: (a.receivers || []).slice(0, 3).join(", ") || "-" }),
              el("td", { class: "tabular", text: String(a.connected_count) }),
              el("td", { class: "tabular", style: "font-size:11.5px", text: a.last_ts ? String(a.last_ts).replace("T", " ").slice(0, 16) : "-" }),
              el("td", {}, a.ring_id ? el("button", { type: "button", class: "btn btn-outline btn-sm", text: a.ring_code, onclick: (e) => { e.stopPropagation(); navigate("ring", String(a.ring_id)); } }) : el("span", { text: "-" })),
              el("td", {}, [accountStatusBadge(a.detection_status)]),
            ]);
          })
        );
      }

      if (rStatus) {
        statusText.textContent = `Stream: ${rStatus.state} | Processed: ${rStatus.processed}/${rStatus.total} | Alerts: ${rStatus.alerts}`;
      }
    }

    let currentReplayState = replay.state || "idle";

    async function refreshLive(force = false) {
      try {
        const [fresh, rStatus] = await Promise.all([api.liveAnalysis(), api.replayStatus()]);
        currentReplayState = rStatus.state || "idle";
        drawLiveSections(fresh, rStatus, force);
      } catch {
        // Ignore transient poll errors
      }
    }

    const speedSel = el(
      "select",
      {
        "aria-label": "Stream speed multiplier",
        onchange: async (e) => {
          const sp = Number(e.target.value);
          setReplaySpeedState(sp);
          await api.replaySpeed(sp);
          toast(`Stream speed set to ${sp}x.`);
        },
      },
      [1, 5, 10, 25, 50].map((v) => el("option", { value: v, text: `${v}x`, selected: v === state.replaySpeed }))
    );

    const header = el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { class: "page-title", text: "Live Transaction Analysis" }),
        el("p", {
          class: "page-subtitle",
          text: "Exclusively monitors and displays suspicious mule accounts detected in the stream. Normal accounts are excluded from the detection queue.",
        }),
      ]),
      el("div", { class: "row-gap" }, [
        el("a", { href: api.alertsCsvUrl(), class: "btn btn-outline btn-sm", text: "Export Alerts CSV" }),
      ]),
    ]);

    const controls = el("div", { class: "toolbar" }, [
      el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Start Monitoring", onclick: async () => { await api.replayStart(); toast("Live simulated monitoring started."); await refreshLive(); } }),
      el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Pause", onclick: async () => { await api.replayPause(); await refreshLive(); } }),
      el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Resume", onclick: async () => { await api.replayResume(); await refreshLive(); } }),
      el("button", { type: "button", class: "btn btn-danger btn-sm", text: "Stop", onclick: async () => { await api.replayStop(); toast("Monitoring stopped."); await refreshLive(); } }),
      el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Reset", onclick: async () => { await api.replayReset(); await refreshLive(); } }),
      el("label", {}, ["Speed", speedSel]),
      statusText,
    ]);

    suspQueueCard.replaceChildren(
      el("div", { class: "card-title" }, [
        el("span", { text: "Live Suspicious Account Detection Queue (Suspicious Only)" }),
        el("input", { type: "search", placeholder: "Search account or ring ID...", oninput: (e) => { searchFilter = e.target.value.trim().toLowerCase(); refreshLive(); } }),
      ]),
      el("div", { class: "table-wrap" }, [
        el("table", {}, [
          el("thead", {}, el("tr", {}, ["Account ID", "Risk Score", "Received", "Transferred", "Senders", "Receivers", "Linked", "Detected At", "Ring ID", "Status"].map((h) => el("th", { text: h })))),
          suspTbody,
        ]),
      ])
    );

    const srcInp = el("input", { type: "text", value: "LIVE_SRC_01", placeholder: "Sender ID" });
    const dstInp = el("input", { type: "text", value: "LIVE_MULE_TARGET", placeholder: "Receiver ID" });
    const amtInp = el("input", { type: "number", value: "9600", min: "1", step: "0.01" });
    const fmtInp = el("input", { type: "text", value: "Wire" });
    const testCard = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, el("span", { text: "Submit Test Transaction (Triggers Detection & Audit Log)" })),
      el("div", { class: "row-gap" }, [
        srcInp, dstInp, amtInp, fmtInp,
        el("button", {
          type: "button",
          class: "btn btn-primary btn-sm",
          text: "Ingest & Score",
          onclick: async () => {
            try {
              const res = await api.postTransactions({
                ts: new Date().toISOString(),
                src: srcInp.value.trim(),
                dst: dstInp.value.trim(),
                amt: Number(amtInp.value),
                fmt: fmtInp.value.trim() || "Wire",
              });
              toast(`Accepted: ${res.accepted}, Alerts triggered: ${(res.alerts || []).length}`);
              await refreshLive();
            } catch (err) {
              toast(err.message, true);
            }
          },
        }),
      ]),
    ]);

    container.replaceChildren(header, controls, headerBanner, suspQueueCard, summaryBox, testCard);
    drawLiveSections(liveData, replay);

    const onAlert = () => refreshLive(true);
    window.addEventListener("mg-alert", onAlert);
    let tickCount = 0;
    const timer = setInterval(() => {
      if (!document.body.contains(suspTbody)) {
        clearInterval(timer);
        window.removeEventListener("mg-alert", onAlert);
        return;
      }
      tickCount += 1;
      if (currentReplayState === "running" || tickCount % 4 === 0) refreshLive(false);
    }, 2500);
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container)));
  }
}
