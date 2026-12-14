/* Mule Ring Investigation & Interactive Hop-by-Hop Time Machine */

import { api } from "../api.js";
import { askAssistant } from "../assistant.js";
import { riskGaugeSvg } from "../charts.js";
import { applyHopHighlight, layoutConfig, mountRingGraph } from "../graph.js";
import { navigate } from "../router.js";
import { setLayout, state } from "../state.js";
import { accountStatusBadge, bandBadge, el, emptyState, errorBanner, fmtCompactMoney, fmtMoney, kpiCard, priorityBadge, skeletonGrid, toast } from "../ui.js";

export async function render(container, { param }) {
  container.replaceChildren(skeletonGrid(4));
  let cy = null;
  let playTimer = null;

  const stopPlay = () => {
    if (playTimer) {
      clearInterval(playTimer);
      playTimer = null;
    }
  };

  try {
    const ringsData = await api.rings(state.k, 3);
    const rings = ringsData.rings || [];
    if (!rings.length) {
      container.replaceChildren(
        emptyState("No mule rings detected", "Adjust Scope K in the top bar or ingest transaction data to investigate rings.", "Open Reports", () => navigate("reports"))
      );
      return;
    }

    const ringId = Number(param) || rings[0].id;
    const report = await api.ringReport(ringId, state.k, 3);
    const ring = report.ring;
    const hops = report.hops || [];
    const baseBreakdown = report.account_breakdown || [];
    const allTransactions = report.transactions || [];
    const fund = report.fund_movement || {};

    let currentHopIdx = -1; // -1 = full network across all hops
    let riskFilter = "all";
    let minAmtFilter = 0;
    let accSearchFilter = "";
    let showNeighbours = true;

    const ringSel = el(
      "select",
      { onchange: (e) => { stopPlay(); navigate("ring", e.target.value); } },
      rings.map((r) => el("option", { value: r.id, text: `MR-${String(r.id).padStart(3, "0")} — ${r.shape} (${r.size} accts)`, selected: r.id === ring.id }))
    );

    const header = el("div", { class: "page-header" }, [
      el("div", {}, [
        el("div", { class: "row-gap", style: "margin-bottom:4px" }, [
          el("span", { class: "pill pill-blue", text: `DOSSIER ${report.report_id}` }),
          priorityBadge(report.priority),
          el("span", { class: "pill pill-muted", text: `Status: ${report.investigation_status}` }),
        ]),
        el("h1", { class: "page-title", text: `Mule Ring ${report.ring_code} — ${ring.shape}` }),
        el("p", { class: "page-subtitle", text: `${ring.summary} (Eval-only GT share: ${Math.round((ring.ground_truth_share || 0) * 100)}%)` }),
      ]),
      el("div", { class: "row-gap" }, [
        ringSel,
        el("a", { href: api.ringPdfUrl(ring.id, state.k), class: "btn btn-primary btn-sm", text: "Download PDF Report" }),
        el("a", { href: api.ringCsvUrl(ring.id, state.k), class: "btn btn-outline btn-sm", text: "CSV" }),
        el("button", { type: "button", class: "btn btn-ai btn-sm", text: "Ask AI Assistant", onclick: () => askAssistant(`Summarise MR-${String(ring.id).padStart(3, "0")}`, ring.id, null) }),
        el("button", {
          type: "button",
          class: "btn btn-navy btn-sm",
          text: report.case_id ? `Case #${report.case_id}` : "Create Case",
          onclick: async () => {
            if (report.case_id) { navigate("audit"); return; }
            const created = await api.createCase({ ring_id: ring.id, k: state.k, min_size: 3, priority: "high" });
            toast(`Opened investigation case #${created.id}.`);
            await render(container, { param: String(ring.id) });
          },
        }),
      ]),
    ]);

    // Dynamic KPI references updated by the Hop-by-Hop Time Machine!
    const kpiRiskCard = kpiCard("Overall Risk", `${report.overall_risk_pct}%`, "Mean model risk across linked ring accounts.", { accent: "red", subtitle: `${report.risk_category} Risk` });
    const kpiAccCard = kpiCard("Accounts Involved", String(ring.size), "Accounts involved up to the selected hop.", { subtitle: `Total ring: ${ring.size} accounts` });
    const kpiVolCard = kpiCard("Total Transferred", fmtCompactMoney(ring.amount), "Cumulative transfer amount moved up to the selected hop.", { accent: "violet", subtitle: `${allTransactions.length} transfer(s) in ${hops.length} hop(s)` });
    const kpiStageCard = kpiCard("Active Stage Transfers", String(allTransactions.length), "Transfers executing at the active hop stage.", { subtitle: report.last_ts ? `Latest: ${String(report.last_ts).slice(0, 16).replace("T", " ")}` : "Window activity" });
    const kpis = el("div", { class: "grid-kpis" }, [kpiRiskCard, kpiAccCard, kpiVolCard, kpiStageCard]);

    const hopLabelEl = el("div", { style: "font-size:13px;font-weight:700;color:var(--navy)", text: "Full Network View — Use Next/Prev Hop, Play, or Slider to replay fund movement." });
    const hopMetricsEl = el("div", { class: "row-gap", style: "font-size:12px;color:var(--text-2)" });
    const hopSlider = el("input", {
      type: "range",
      min: "0",
      max: String(Math.max(0, hops.length)),
      value: "0",
      style: "width:210px;accent-color:var(--blue)",
      oninput: (e) => { stopPlay(); applyHop(Number(e.target.value) - 1); },
    });
    const hopSelect = el(
      "select",
      { onchange: (e) => { stopPlay(); applyHop(Number(e.target.value)); } },
      [el("option", { value: "-1", text: "All Hops (Full Graph)" }), ...hops.map((h, i) => el("option", { value: String(i), text: `Up to Hop ${h.hop} (${h.tx_count} tx)` }))]
    );

    const cyBox = el("div", { class: "cy-box" });
    const inspectorBody = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, el("span", { text: "Node & Transaction Inspector" })),
      el("p", { class: "page-subtitle", text: "Hover any node or orange arrow for instant details; click a node or edge for full evidence and actions." }),
      el("div", { class: "stack", style: "margin-top:10px;font-size:12px" }, [
        el("div", { class: "row-gap" }, [el("span", { class: "pill pill-low", text: "Green Node" }), el("span", { text: "Source Account" })]),
        el("div", { class: "row-gap" }, [el("span", { class: "pill pill-violet", text: "Purple Node" }), el("span", { text: "Mule / Intermediary Account" })]),
        el("div", { class: "row-gap" }, [el("span", { class: "pill pill-critical", text: "Red Node" }), el("span", { text: "Collector / Destination Account" })]),
        el("div", { class: "row-gap" }, [el("span", { class: "pill pill-high", text: "Orange Arrows" }), el("span", { text: "Directed Fund Transfers" })]),
      ]),
    ]);

    const breakdownTbody = el("tbody");
    const txTbody = el("tbody");
    const txCardTitle = el("span", { text: `Transaction Evidence Ledger (${allTransactions.length})` });

    function redrawBreakdown(hopFrame) {
      const cumMap = hopFrame ? hopFrame.cumulative_flows || {} : null;
      const activeSet = hopFrame ? new Set(hopFrame.accounts_up_to_hop || []) : null;
      breakdownTbody.replaceChildren(
        ...baseBreakdown.map((b) => {
          const cf = cumMap ? cumMap[b.acc] || { in_cnt: 0, out_cnt: 0, in_amt: 0, out_amt: 0 } : null;
          const inC = cf ? cf.in_cnt : b.in_cnt;
          const outC = cf ? cf.out_cnt : b.out_cnt;
          const inA = cf ? cf.in_amt : b.in_amt;
          const outA = cf ? cf.out_amt : b.out_amt;
          const highlightCls = activeSet && activeSet.has(b.acc) ? "clickable row-highlight" : "clickable";
          return el("tr", { class: highlightCls, onclick: () => navigate("account", b.acc) }, [
            el("td", { class: "mono", style: "font-weight:700", text: b.acc }),
            el("td", { class: "tabular", text: String(inC) }),
            el("td", { class: "tabular", text: String(outC) }),
            el("td", { class: "tabular", text: fmtMoney(inA) }),
            el("td", { class: "tabular", text: fmtMoney(outA) }),
            el("td", { class: "tabular", text: fmtMoney(inA - outA) }),
            el("td", {}, [bandBadge(b.band, b.risk)]),
            el("td", {}, [accountStatusBadge(b.status), el("div", { style: "font-size:11px;color:var(--muted);margin-top:2px", text: b.inferred_role })]),
          ]);
        })
      );
    }

    function redrawTransactions(hopFrame) {
      const rows = hopFrame ? (hopFrame.edges || []) : allTransactions;
      txCardTitle.textContent = hopFrame
        ? `Transactions at Hop ${hopFrame.hop} (${rows.length} transfer(s) in stage)`
        : `Internal Transaction Evidence Ledger (${allTransactions.length})`;
      if (!rows.length) {
        txTbody.replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "page-subtitle", text: "No internal transactions at this stage." })));
        return;
      }
      txTbody.replaceChildren(
        ...rows.slice(0, 150).map((t) =>
          el("tr", {}, [
            el("td", { class: "mono tabular", text: `#${t.tx_id}` }),
            el("td", {}, el("span", { class: "pill pill-violet", text: `Hop ${t.hop}` })),
            el("td", { class: "tabular", text: String(t.ts || "").replace("T", " ").slice(0, 19) }),
            el("td", { class: "mono", text: t.src }),
            el("td", { class: "mono", text: t.dst }),
            el("td", { class: "tabular", text: fmtMoney(t.amt) }),
            el("td", { text: t.fmt || "Wire" }),
          ])
        )
      );
    }

    function applyHop(idx) {
      if (!hops.length) return;
      currentHopIdx = Math.max(-1, Math.min(hops.length - 1, idx));
      hopSlider.value = String(currentHopIdx + 1);
      hopSelect.value = String(currentHopIdx);

      if (currentHopIdx === -1) {
        hopLabelEl.textContent = `Full Network View (${allTransactions.length} transfers across ${hops.length} hop(s))`;
        hopMetricsEl.replaceChildren(
          el("span", { class: "pill pill-blue", text: `Total: ${fmtMoney(ring.amount)}` }),
          el("span", { class: "pill pill-muted", text: `${ring.size} accounts` })
        );
        kpiAccCard.querySelector(".kpi-value").textContent = String(ring.size);
        kpiVolCard.querySelector(".kpi-value").textContent = fmtCompactMoney(ring.amount);
        kpiStageCard.querySelector(".kpi-value").textContent = String(allTransactions.length);
        applyHopHighlight(cy, [], [], []);
        redrawBreakdown(null);
        redrawTransactions(null);
        return;
      }

      const h = hops[currentHopIdx];
      hopLabelEl.textContent = h.label;
      hopMetricsEl.replaceChildren(
        el("span", { class: "pill pill-critical", text: `Hop ${h.hop} / ${hops.length}` }),
        el("span", { class: "pill pill-high", text: `Stage Vol: ${fmtMoney(h.amount_moved)}` }),
        el("span", { class: "pill pill-violet", text: `Cumulative: ${fmtMoney(h.cumulative_amount)}` }),
        el("span", { class: "pill pill-blue", text: `Accounts Involved: ${h.accounts_up_to_hop_count ?? h.active_accounts.length}` })
      );
      kpiAccCard.querySelector(".kpi-value").textContent = String(h.accounts_up_to_hop_count ?? h.active_accounts.length);
      kpiVolCard.querySelector(".kpi-value").textContent = fmtCompactMoney(h.cumulative_amount);
      kpiStageCard.querySelector(".kpi-value").textContent = String(h.tx_count);
      applyHopHighlight(cy, h.accounts_up_to_hop || h.active_accounts, h.edge_ids_up_to_hop || [], h.edge_ids_at_hop || []);
      redrawBreakdown(h);
      redrawTransactions(h);
    }

    const timeMachineCard = el("div", { class: "time-machine-bar" }, [
      el("div", { class: "row-gap", style: "justify-content:space-between" }, [
        el("div", { class: "row-gap" }, [
          el("span", { class: "pill pill-violet", text: "HOP-BY-HOP TIME MACHINE" }),
          hopLabelEl,
        ]),
        hopMetricsEl,
      ]),
      el("div", { class: "row-gap" }, [
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Previous Hop", onclick: () => { stopPlay(); applyHop(currentHopIdx - 1); } }),
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Next Hop", onclick: () => { stopPlay(); applyHop(currentHopIdx + 1); } }),
        el("button", {
          type: "button",
          class: "btn btn-primary btn-sm",
          text: "Play",
          onclick: () => {
            if (!hops.length) return;
            stopPlay();
            if (currentHopIdx >= hops.length - 1) currentHopIdx = -1;
            applyHop(currentHopIdx + 1);
            playTimer = setInterval(() => {
              if (!document.body.contains(cyBox)) { stopPlay(); return; }
              if (currentHopIdx >= hops.length - 1) { stopPlay(); return; }
              applyHop(currentHopIdx + 1);
            }, 1400);
          },
        }),
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Pause", onclick: stopPlay }),
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Reset", onclick: () => { stopPlay(); applyHop(-1); } }),
        hopSlider,
      ]),
    ]);

    function showNodeInspector(nodeData) {
      const accId = nodeData.id;
      const row = baseBreakdown.find((b) => b.acc === accId);
      const exObj = (report.explanations || []).find((x) => x.acc === accId);
      inspectorBody.replaceChildren(
        el("div", { class: "row-gap", style: "justify-content:space-between;margin-bottom:8px" }, [
          el("div", {}, [
            el("div", { class: "mono", style: "font-weight:800;font-size:14px", text: accId }),
            el("div", { style: "font-size:12px;color:var(--muted)", text: row ? row.inferred_role : (nodeData.role || "Context Neighbour") }),
          ]),
          riskGaugeSvg(nodeData.risk || (row ? row.risk : 0)),
        ]),
        el("div", { class: "row-gap", style: "margin-bottom:8px;font-size:12px" }, [
          el("span", { class: "pill pill-low", text: `In: ${fmtMoney(nodeData.in_amt ?? row?.in_amt ?? 0)} (${nodeData.in_cnt ?? row?.in_cnt ?? 0})` }),
          el("span", { class: "pill pill-high", text: `Out: ${fmtMoney(nodeData.out_amt ?? row?.out_amt ?? 0)} (${nodeData.out_cnt ?? row?.out_cnt ?? 0})` }),
          accountStatusBadge(row ? row.status : (nodeData.detection_status || "Normal")),
        ]),
        el("ul", { style: "margin:0 0 10px 16px;padding:0;font-size:12px" },
          (exObj?.reasons || [{ text: "Connected inside suspected ring subnetwork." }]).map((r) => el("li", { text: r.text }))
        ),
        el("div", { class: "row-gap" }, [
          el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Account Investigation", onclick: () => navigate("account", accId) }),
          el("button", {
            type: "button",
            class: "btn btn-warning btn-sm",
            text: "Recommend Freeze",
            onclick: async () => {
              await api.recommendFreeze(accId, { ring_id: ring.id, rationale: `Flagged inside MR-${String(ring.id).padStart(3, "0")}` });
              toast(`Freeze recommendation created for ${accId}.`);
              await render(container, { param: String(ring.id) });
            },
          }),
        ])
      );
    }

    function showEdgeInspector(edgeData) {
      inspectorBody.replaceChildren(
        el("div", { class: "card-title" }, el("span", { text: `Transaction #${edgeData.tx_id || edgeData.id}` })),
        el("div", { class: "stack", style: "font-size:13px" }, [
          el("div", { class: "mono", text: `Sender: ${edgeData.source}` }),
          el("div", { class: "mono", text: `Receiver: ${edgeData.target}` }),
          el("div", { style: "font-weight:800;color:var(--navy)", text: `Amount: ${fmtMoney(edgeData.amt)}` }),
          el("div", { text: `Hop Stage: ${edgeData.hop ? `Hop ${edgeData.hop}` : "External / Neighbour"}` }),
          el("div", { text: `Timestamp: ${edgeData.ts || "N/A"}` }),
        ])
      );
    }

    async function renderFilteredGraph() {
      const baseElems = report.elements || { nodes: [], edges: [] };
      const keptNodes = (baseElems.nodes || []).filter((n) => {
        const d = n.data;
        if (!showNeighbours && !d.in_ring) return false;
        if (accSearchFilter && !d.id.toLowerCase().includes(accSearchFilter.toLowerCase())) return false;
        if (riskFilter === "High" && d.risk < 0.8) return false;
        if (riskFilter === "Medium" && (d.risk < 0.5 || d.risk >= 0.8)) return false;
        if (riskFilter === "Low" && d.risk >= 0.5) return false;
        return true;
      });
      const nodeSet = new Set(keptNodes.map((n) => n.data.id));
      const keptEdges = (baseElems.edges || []).filter((e) => nodeSet.has(e.data.source) && nodeSet.has(e.data.target) && Number(e.data.amt || 0) >= minAmtFilter);
      cy = await mountRingGraph(cyBox, { nodes: keptNodes, edges: keptEdges }, state.layout, {
        onNodeClick: showNodeInspector,
        onEdgeClick: showEdgeInspector,
        onNodeExpand: (id) => navigate("account", id),
      });
      if (currentHopIdx >= 0) applyHop(currentHopIdx);
    }

    const graphFilters = el("div", { class: "toolbar" }, [
      el("label", {}, [
        "Layout",
        el("select", { onchange: (e) => { setLayout(e.target.value); cy?.layout(layoutConfig(e.target.value)).run(); } }, [
          el("option", { value: "cose", text: "Network Force (CoSE)", selected: state.layout === "cose" }),
          el("option", { value: "breadthfirst", text: "Flow Hierarchy", selected: state.layout === "breadthfirst" }),
        ]),
      ]),
      el("label", {}, ["Hop", hopSelect]),
      el("label", {}, [
        "Risk",
        el("select", { onchange: (e) => { riskFilter = e.target.value; renderFilteredGraph(); } }, [
          el("option", { value: "all", text: "All Risk" }),
          el("option", { value: "High", text: "High (>=80%)" }),
          el("option", { value: "Medium", text: "Medium (50-79%)" }),
          el("option", { value: "Low", text: "Low (<50%)" }),
        ]),
      ]),
      el("label", {}, [
        "Min $",
        el("input", { type: "number", value: "0", min: "0", style: "width:90px", onchange: (e) => { minAmtFilter = Number(e.target.value) || 0; renderFilteredGraph(); } }),
      ]),
      el("input", { type: "search", placeholder: "Find account...", oninput: (e) => { accSearchFilter = e.target.value.trim(); renderFilteredGraph(); } }),
      el("label", {}, [
        el("input", { type: "checkbox", checked: showNeighbours, onchange: (e) => { showNeighbours = e.target.checked; renderFilteredGraph(); } }),
        "1-Hop Context",
      ]),
      el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Fit", onclick: () => cy?.fit(undefined, 24) }),
      el("button", {
        type: "button",
        class: "btn btn-outline btn-sm",
        text: "PNG",
        onclick: () => {
          if (!cy) return;
          const a = document.createElement("a");
          a.href = cy.png({ bg: "#ffffff", full: true });
          a.download = `mulegraph_ring_${ring.id}.png`;
          a.click();
        },
      }),
    ]);

    const fundCard = el("div", { class: "card", style: "margin:16px 0" }, [
      el("div", { class: "card-title" }, [el("span", { text: "Fund Movement Role Summary (Facts vs Inferred Roles)" }), el("span", { class: "pill pill-muted", text: `${report.hop_count} hops` })]),
      el("p", { class: "page-subtitle", style: "margin-bottom:10px", text: fund.note || "" }),
      el("div", { class: "grid-3", style: "margin-bottom:0" }, [
        el("div", {}, [el("strong", { style: "color:var(--low)", text: "Source Accounts (Green)" }), el("div", { class: "mono", style: "font-size:12px;margin-top:4px", text: (fund.sources || []).join(", ") || "None isolated" })]),
        el("div", {}, [el("strong", { style: "color:var(--violet)", text: "Mule / Intermediary Accounts (Purple)" }), el("div", { class: "mono", style: "font-size:12px;margin-top:4px", text: (fund.intermediaries || []).join(", ") || "None" })]),
        el("div", {}, [el("strong", { style: "color:var(--critical)", text: "Collector / Destination Accounts (Red)" }), el("div", { class: "mono", style: "font-size:12px;margin-top:4px", text: (fund.consolidators || []).join(", ") || "None" })]),
      ]),
    ]);

    const breakdownCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, el("span", { text: `Account-Wise Breakdown (${baseBreakdown.length})` })),
      el("div", { class: "table-wrap" }, [
        el("table", {}, [
          el("thead", {}, el("tr", {}, ["Account ID", "In Tx", "Out Tx", "Received", "Sent", "Net Retained", "Risk Score", "Status & Role"].map((h) => el("th", { text: h })))),
          breakdownTbody,
        ]),
      ]),
    ]);

    const txCard = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, [txCardTitle]),
      el("div", { class: "table-wrap" }, [
        el("table", {}, [
          el("thead", {}, el("tr", {}, ["Tx ID", "Hop", "Timestamp", "Sender Account", "Receiver Account", "Amount", "Type"].map((h) => el("th", { text: h })))),
          txTbody,
        ]),
      ]),
    ]);

    container.replaceChildren(
      header,
      kpis,
      timeMachineCard,
      graphFilters,
      el("div", { class: "grid-graph" }, [
        el("div", { class: "card", style: "padding:10px" }, [cyBox]),
        inspectorBody,
      ]),
      fundCard,
      breakdownCard,
      txCard
    );

    await renderFilteredGraph();
    applyHop(-1);
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container, { param })));
  }
}
