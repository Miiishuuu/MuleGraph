/* Detailed Account Intelligence & Simulated Freeze Governance Workflow */

import { api } from "../api.js";
import { askAssistant } from "../assistant.js";
import { riskGaugeSvg, txScatterSvg } from "../charts.js";
import { mountEgoGraph } from "../graph.js";
import { navigate } from "../router.js";
import { accountStatusBadge, bandBadge, el, errorBanner, fmtCompactMoney, fmtMoney, priorityBadge, skeletonGrid, toast } from "../ui.js";

export async function render(container, { param }) {
  container.replaceChildren(skeletonGrid(4));

  try {
    let targetAcc = param;
    if (!targetAcc) {
      const top = await api.search("", 1);
      if (top.results?.length) targetAcc = top.results[0].acc;
    }

    if (!targetAcc) {
      container.replaceChildren(el("div", { class: "card" }, el("p", { text: "No accounts scored yet." })));
      return;
    }

    const [prof, txRes] = await Promise.all([api.accountDeep(targetAcc), api.accountTx(targetAcc)]);
    const s = prof.summary || {};
    const b = prof.behaviour || {};
    const txs = txRes.transactions || [];
    const rationaleInp = el("input", { type: "text", placeholder: "Investigator rationale / review note...", style: "flex:1;min-width:240px" });

    async function doFreezeStep(fn, msg) {
      try {
        await fn(prof.acc, { ring_id: prof.ring_id, rationale: rationaleInp.value.trim() || msg });
        toast(msg);
        await render(container, { param: prof.acc });
      } catch (err) {
        toast(err.message, true);
      }
    }

    const dispStatus = prof.detection_status === "Frozen" && prof.status_record?.simulated !== false ? "Simulated Frozen" : prof.detection_status;
    const header = el("div", { class: "page-header" }, [
      el("div", {}, [
        el("div", { class: "row-gap", style: "margin-bottom:4px" }, [
          bandBadge(prof.band, prof.risk),
          priorityBadge(prof.priority),
          accountStatusBadge(dispStatus),
          prof.linked_rings?.length
            ? el("button", { type: "button", class: "btn btn-outline btn-sm", text: `Ring ${prof.linked_rings[0].ring_code}`, onclick: () => navigate("ring", String(prof.linked_rings[0].id)) })
            : null,
        ]),
        el("h1", { class: "page-title mono", text: prof.acc }),
        el("p", {
          class: "page-subtitle",
          text: `Model Score: ${prof.risk_pct}%   |   Alert Threshold: ${Math.round((prof.threshold || 0.7) * 100)}%   |   First: ${prof.first_ts ? String(prof.first_ts).slice(0, 16).replace("T", " ") : "N/A"}   |   Last: ${prof.last_ts ? String(prof.last_ts).slice(0, 16).replace("T", " ") : "N/A"}`,
        }),
      ]),
      el("div", { class: "row-gap" }, [
        el("button", { type: "button", class: "btn btn-ai btn-sm", text: "Ask AI Assistant", onclick: () => askAssistant(`Explain why ${prof.acc} was flagged`, prof.ring_id, prof.acc) }),
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Back to Reports", onclick: () => navigate("reports") }),
      ]),
    ]);

    // Freeze Recommendation Workflow Card
    const governanceCard = el("div", { class: "card", style: "margin-bottom:16px;border-left:4px solid var(--high)" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: "Freeze Recommendation & Account Governance Workflow" }),
        el("span", { class: "pill pill-muted", text: "SIMULATED (No Core Bank API Connected)" }),
      ]),
      el("p", {
        class: "page-subtitle",
        style: "margin-bottom:10px",
        text: "Account freezes are NEVER executed automatically from an AI score. Investigators review evidence, generate a recommendation, record approval, and trigger a clearly labelled SIMULATED hold logged in the immutable Compliance Audit trail.",
      }),
      el("div", { class: "row-gap" }, [
        rationaleInp,
        el("button", { type: "button", class: "btn btn-warning btn-sm", text: "Recommend Freeze", onclick: () => doFreezeStep(api.recommendFreeze, `Freeze recommended for ${prof.acc}.`) }),
        el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Approve Review", onclick: () => doFreezeStep(api.approveFreeze, `Freeze request approved for ${prof.acc}.`) }),
        el("button", { type: "button", class: "btn btn-danger btn-sm", text: "Execute Simulated Freeze", onclick: () => doFreezeStep(api.simulateFreeze, `SIMULATED freeze executed for ${prof.acc}.`) }),
        el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Clear Account", onclick: () => doFreezeStep(api.clearAccount, `Account ${prof.acc} marked Cleared.`) }),
      ]),
    ]);

    // Summary + Behaviour Metrics
    const topGrid = el("div", { class: "grid-2" }, [
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, [el("span", { text: "Identity & Risk Explanation (SHAP + Rules)" }), riskGaugeSvg(prof.risk)]),
        el("ul", { style: "margin:0 0 10px 18px;padding:0;font-size:13px" }, (prof.reasons || []).map((r) => el("li", { style: "margin-bottom:5px", text: r.text }))),
        el("div", { class: "row-gap" }, [
          el("span", { class: "pill pill-blue", text: `XGBoost: ${Math.round((prof.risk_xgb || 0) * 100)}%` }),
          prof.risk_sage !== null && prof.risk_sage !== undefined ? el("span", { class: "pill pill-violet", text: `GraphSAGE: ${Math.round(prof.risk_sage * 100)}%` }) : null,
          el("span", { class: "pill pill-muted", text: `Rules Fired: ${prof.rule_score}/5` }),
        ]),
      ]),
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: "Transaction Summary & Graph Behaviour" })),
        el("div", { class: "grid-3", style: "margin-bottom:10px;gap:10px" }, [
          el("div", {}, [el("div", { class: "kpi-label", text: "Incoming" }), el("strong", { class: "tabular", text: `${s.in_cnt} tx / ${fmtCompactMoney(s.in_sum)}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Outgoing" }), el("strong", { class: "tabular", text: `${s.out_cnt} tx / ${fmtCompactMoney(s.out_sum)}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Net Retained" }), el("strong", { class: "tabular", text: fmtCompactMoney(s.net_retained) })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Unique Senders / Recv" }), el("strong", { class: "tabular", text: `${s.unique_senders} / ${s.unique_receivers}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Avg / Max Tx" }), el("strong", { class: "tabular", text: `${fmtCompactMoney(s.avg_tx_amt)} / ${fmtCompactMoney(s.max_tx_amt)}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Pass-Through / Retention" }), el("strong", { class: "tabular", text: `${b.passthru_cnt}x (${b.passthru_ratio ?? "N/A"}) / ${b.retention_ratio ?? "N/A"}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Fan-In / Fan-Out" }), el("strong", { class: "tabular", text: `${b.fan_in_day} / ${b.fan_out_day} (Freq ${b.tx_frequency_per_hr}/h)` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "Degree / Betweenness" }), el("strong", { class: "tabular", text: `${b.degree_centrality} / ${b.betweenness_centrality}` })]),
          el("div", {}, [el("div", { class: "kpi-label", text: "PageRank / Max Hops" }), el("strong", { class: "tabular", text: `${b.pagerank} / ${b.max_hops_reachable}` })]),
        ]),
        el("p", { style: "margin:0;font-size:11.5px;color:var(--muted)", text: b.centrality_disclaimer || "" }),
      ]),
    ]);

    const egoBox = el("div", { class: "cy-box", style: "height:340px" });
    const midGrid = el("div", { class: "grid-2" }, [
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: "Connected Account Network (Click Neighbour)" })),
        egoBox,
      ]),
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: "IN vs OUT Timeline & Pass-Through Pairs" })),
        txScatterSvg(txs),
      ]),
    ]);

    // Connections tables
    const cpsCard = el("div", { class: "grid-2" }, [
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: `Incoming Senders (${(prof.senders || []).length})` })),
        el("div", { class: "table-wrap" }, [
          el("table", {}, [
            el("thead", {}, el("tr", {}, ["Account", "Tx", "Amount", "Risk"].map((h) => el("th", { text: h })))),
            el("tbody", {}, (prof.senders || []).slice(0, 12).map((c) =>
              el("tr", { class: "clickable", onclick: () => navigate("account", c.acc) }, [
                el("td", { class: "mono", text: c.acc }),
                el("td", { class: "tabular", text: String(c.cnt) }),
                el("td", { class: "tabular", text: fmtMoney(c.amt) }),
                el("td", {}, [bandBadge(null, c.risk)]),
              ])
            )),
          ]),
        ]),
      ]),
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: `Outgoing Receivers (${(prof.receivers || []).length})` })),
        el("div", { class: "table-wrap" }, [
          el("table", {}, [
            el("thead", {}, el("tr", {}, ["Account", "Tx", "Amount", "Risk"].map((h) => el("th", { text: h })))),
            el("tbody", {}, (prof.receivers || []).slice(0, 12).map((c) =>
              el("tr", { class: "clickable", onclick: () => navigate("account", c.acc) }, [
                el("td", { class: "mono", text: c.acc }),
                el("td", { class: "tabular", text: String(c.cnt) }),
                el("td", { class: "tabular", text: fmtMoney(c.amt) }),
                el("td", {}, [bandBadge(null, c.risk)]),
              ])
            )),
          ]),
        ]),
      ]),
    ]);

    const txCard = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, el("span", { text: `Account Transfer History (${txs.length})` })),
      el("div", { class: "table-wrap" }, [
        el("table", {}, [
          el("thead", {}, el("tr", {}, ["Timestamp", "Dir", "Sender", "Receiver", "Amount", "Type"].map((h) => el("th", { text: h })))),
          el("tbody", {}, txs.slice(0, 60).map((t) =>
            el("tr", {}, [
              el("td", { class: "tabular", text: String(t.ts || "").replace("T", " ").slice(0, 19) }),
              el("td", {}, el("span", { class: t.direction === "IN" ? "pill pill-low" : "pill pill-blue", text: t.direction })),
              el("td", { class: "mono", text: t.src }),
              el("td", { class: "mono", text: t.dst }),
              el("td", { class: "tabular", text: fmtMoney(t.amt) }),
              el("td", { text: t.fmt }),
            ])
          )),
        ]),
      ]),
    ]);

    container.replaceChildren(header, governanceCard, topGrid, midGrid, cpsCard, txCard);
    await mountEgoGraph(egoBox, prof.acc, txs, (nextAcc) => navigate("account", nextAcc));
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container, { param })));
  }
}
