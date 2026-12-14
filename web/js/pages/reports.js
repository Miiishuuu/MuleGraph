/* Investigation Reports: Permanent Stored Report Repository, Reopenable Snapshots, Ring Dossiers & Model Analytics */

import { api } from "../api.js";
import { prBarsSvg, prCurveSvg } from "../charts.js";
import { mountRingGraph } from "../graph.js";
import { navigate } from "../router.js";
import { state } from "../state.js";
import { accountStatusBadge, bandBadge, el, emptyState, errorBanner, fmtCompactMoney, fmtMoney, skeletonGrid, toast } from "../ui.js";

export async function render(container, { param } = {}) {
  container.replaceChildren(skeletonGrid(4));
  let searchFilter = "";
  let typeFilter = "";
  let ringShapeFilter = "all";

  try {
    const [savedRes, ringsData, metrics] = await Promise.all([
      api.reportsList(),
      api.rings(state.k, 3),
      api.metrics(),
    ]);

    let reports = savedRes.reports || [];
    const rings = ringsData.rings || [];
    const viewerBox = el("div", { class: "card hidden", style: "margin-bottom:16px;border:1px solid #93c5fd" });
    const repoTbody = el("tbody");

    async function openSavedReport(reportCode) {
      try {
        const doc = await api.reportDetail(reportCode);
        viewerBox.classList.remove("hidden");
        const susp = doc.suspicious_accounts || [];
        const cyEl = el("div", { class: "cy-box", style: "height:350px;margin-top:10px" });
        const hasInteractive = Boolean(doc.primary_ring_report?.elements?.nodes?.length);

        viewerBox.replaceChildren(
          el("div", { class: "page-header", style: "margin-bottom:10px" }, [
            el("div", {}, [
              el("div", { class: "row-gap", style: "margin-bottom:4px" }, [
                el("span", { class: "pill pill-blue", text: doc.report_code }),
                el("span", { class: "pill pill-violet", text: doc.analysis_type === "LIVE" ? "LIVE ANALYSIS" : "UPLOADED DATA ANALYSIS" }),
                el("span", { class: "pill pill-low", text: `Status: ${doc.status || "finalized"}` }),
              ]),
              el("h2", { class: "page-title", text: `Saved Investigation Report: ${doc.report_code}` }),
              el("p", {
                class: "page-subtitle",
                text: `Generated: ${String(doc.created_at || "").replace("T", " ").slice(0, 19)} | Investigator: ${doc.actor || doc.investigator_id || "analyst"} | Checked: ${doc.accounts_checked} | Suspicious: ${doc.suspicious_count} | Rings: ${doc.rings_count} | Amount: ${fmtCompactMoney(doc.total_suspicious_amt)}`,
              }),
            ]),
            el("div", { class: "row-gap" }, [
              el("a", { href: api.reportPdfUrl(doc.report_code), class: "btn btn-primary btn-sm", text: "Download PDF" }),
              el("a", { href: api.reportCsvUrl(doc.report_code), class: "btn btn-outline btn-sm", text: "Download CSV Evidence" }),
              el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Close Viewer", onclick: () => viewerBox.classList.add("hidden") }),
            ]),
          ]),
          el("div", { class: "card layman-summary-box", style: "margin-bottom:12px" }, [
            el("div", { class: "card-title" }, el("span", { text: "MuleGraph AI Investigation Summary" })),
            ...String(doc.ai_summary || doc.summary_text || "").split("\n\n").map((p) => el("p", { style: "margin:0 0 8px;color:var(--text-2);font-size:13.5px", text: p })),
          ]),
          el("div", { class: "grid-2", style: "margin-bottom:12px" }, [
            el("div", { class: "card" }, [
              el("div", { class: "card-title" }, el("span", { text: "Stored Mule-Ring Graph Snapshot (PNG)" })),
              el("img", {
                src: api.reportPngUrl(doc.report_code),
                alt: `Mule-ring graph image for ${doc.report_code}`,
                style: "width:100%;border-radius:8px;border:1px solid var(--border)",
              }),
            ]),
            hasInteractive
              ? el("div", { class: "card" }, [
                  el("div", { class: "card-title" }, el("span", { text: "Interactive Network Explorer" })),
                  cyEl,
                ])
              : el("div", { class: "card" }, [
                  el("div", { class: "card-title" }, el("span", { text: "Network Snapshot Metadata" })),
                  el("p", { class: "page-subtitle", text: "No multi-account ring component met minimum ring criteria in this snapshot." }),
                ]),
          ]),
          susp.length
            ? el("div", { class: "table-wrap" }, [
                el("table", {}, [
                  el("thead", {}, el("tr", {}, ["Account ID", "Role", "Risk Score", "Received", "Sent", "Senders", "Receivers", "Status"].map((h) => el("th", { text: h })))),
                  el("tbody", {}, susp.slice(0, 60).map((a) =>
                    el("tr", { class: "clickable", onclick: () => navigate("account", a.acc) }, [
                      el("td", { class: "mono", style: "font-weight:700", text: a.acc }),
                      el("td", { text: a.role }),
                      el("td", { class: "tabular", text: `${Math.round(a.risk_pct)}/100` }),
                      el("td", { class: "tabular", text: fmtMoney(a.in_amt) }),
                      el("td", { class: "tabular", text: fmtMoney(a.out_amt) }),
                      el("td", { class: "mono", style: "font-size:11.5px", text: (a.senders || []).slice(0, 2).join(", ") || "-" }),
                      el("td", { class: "mono", style: "font-size:11.5px", text: (a.receivers || []).slice(0, 2).join(", ") || "-" }),
                      el("td", {}, [accountStatusBadge(a.detection_status)]),
                    ])
                  )),
                ]),
              ])
            : el("p", { class: "page-subtitle", text: "0 suspicious accounts recorded in this report snapshot." })
        );

        if (hasInteractive) {
          await mountRingGraph(cyEl, doc.primary_ring_report.elements, "cose", {
            onNodeClick: (d) => navigate("account", d.id),
          });
        }
        viewerBox.scrollIntoView({ behavior: "smooth", block: "start" });
      } catch (err) {
        toast(err.message, true);
      }
    }

    function redrawRepo() {
      const q = searchFilter.toLowerCase();
      const filtered = reports.filter((r) => {
        if (typeFilter && r.analysis_type !== typeFilter) return false;
        if (!q) return true;
        return String(r.report_code || "").toLowerCase().includes(q) || String(r.actor || "").toLowerCase().includes(q);
      });
      if (!filtered.length) {
        repoTbody.replaceChildren(
          el("tr", {}, el("td", { colspan: 9, class: "page-subtitle", text: "No saved reports yet. Click 'Generate Live Snapshot Report' or run a Data Analysis to create a permanent report." }))
        );
        return;
      }
      repoTbody.replaceChildren(
        ...filtered.map((r) => {
          const ts = String(r.created_at || "").replace("T", " ").replace("Z", "");
          const [datePart, timePart] = ts.split(" ");
          const typeLabel = r.analysis_type === "LIVE" ? "LIVE ANALYSIS" : "UPLOADED DATA ANALYSIS";
          return el("tr", { class: "clickable", onclick: () => openSavedReport(r.report_code) }, [
            el("td", { class: "mono", style: "font-weight:800", text: r.report_code }),
            el("td", {}, el("span", { class: r.analysis_type === "LIVE" ? "pill pill-low" : "pill pill-blue", text: typeLabel })),
            el("td", { class: "tabular", text: datePart || "-" }),
            el("td", { class: "tabular", text: timePart || "-" }),
            el("td", { class: "mono", text: r.actor || "analyst" }),
            el("td", { class: "tabular", style: "font-weight:700", text: String(r.suspicious_count ?? 0) }),
            el("td", { class: "tabular", style: "font-weight:700", text: String(r.rings_count ?? 0) }),
            el("td", {}, el("span", { class: "pill pill-muted", text: r.status || "finalized" })),
            el("td", {}, [
              el("div", { class: "row-gap", onclick: (e) => e.stopPropagation() }, [
                el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Open", onclick: () => openSavedReport(r.report_code) }),
                el("a", { href: api.reportPdfUrl(r.report_code), class: "btn btn-outline btn-sm", text: "PDF" }),
                el("a", { href: api.reportCsvUrl(r.report_code), class: "btn btn-outline btn-sm", text: "CSV" }),
              ]),
            ]),
          ]);
        })
      );
    }

    const header = el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { class: "page-title", text: "Investigation Reports & Permanent Repository" }),
        el("p", { class: "page-subtitle", text: "Every generated Live or Data Analysis report is stored permanently on disk and linked in SQLite across application restarts." }),
      ]),
      el("div", { class: "row-gap" }, [
        el("button", {
          type: "button",
          class: "btn btn-primary btn-sm",
          text: "Generate Live Snapshot Report",
          onclick: async () => {
            const created = await api.generateReport({ analysis_type: "LIVE" });
            toast(`Saved permanent report ${created.report_code}.`);
            const refreshed = await api.reportsList();
            reports = refreshed.reports || [];
            redrawRepo();
            await openSavedReport(created.report_code);
          },
        }),
      ]),
    ]);

    const repoCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: `Permanent Report History (${reports.length})` }),
        el("div", { class: "row-gap" }, [
          el("input", { type: "search", placeholder: "Search Report ID or Investigator...", oninput: (e) => { searchFilter = e.target.value.trim(); redrawRepo(); } }),
          el("select", { onchange: (e) => { typeFilter = e.target.value; redrawRepo(); } }, [
            el("option", { value: "", text: "All Analysis Types" }),
            el("option", { value: "LIVE", text: "LIVE ANALYSIS" }),
            el("option", { value: "DATA_ANALYSIS", text: "UPLOADED DATA ANALYSIS" }),
          ]),
        ]),
      ]),
      el("div", { class: "table-wrap" }, [
        el("table", {}, [
          el("thead", {}, el("tr", {}, ["Report ID", "Analysis Type", "Date", "Time", "Investigator ID", "Mule Accounts", "Mule Rings", "Status", "Actions"].map((h) => el("th", { text: h })))),
          repoTbody,
        ]),
      ]),
    ]);

    // Active Mule Ring Dossiers
    const ringsTbody = el("tbody");
    const shapes = ["all", ...Array.from(new Set(rings.map((r) => r.shape)))];
    function redrawRings() {
      const filtered = rings.filter((r) => ringShapeFilter === "all" || r.shape === ringShapeFilter);
      ringsTbody.replaceChildren(
        ...filtered.map((r) =>
          el("tr", {}, [
            el("td", { class: "mono", style: "font-weight:800", text: `MR-${String(r.id).padStart(3, "0")}` }),
            el("td", { text: r.shape }),
            el("td", { class: "tabular", text: String(r.size) }),
            el("td", { class: "tabular", text: fmtMoney(r.amount) }),
            el("td", {}, [bandBadge(r.risk_mean >= 0.8 ? "High" : "Medium", r.risk_mean)]),
            el("td", { style: "max-width:280px", text: r.summary }),
            el("td", {}, [
              el("div", { class: "row-gap" }, [
                el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Hop Time Machine", onclick: () => navigate("ring", String(r.id)) }),
                el("a", { href: api.ringPdfUrl(r.id, state.k), class: "btn btn-outline btn-sm", text: "PDF" }),
                el("a", { href: api.ringCsvUrl(r.id, state.k), class: "btn btn-outline btn-sm", text: "CSV" }),
                el("a", { href: api.ringJsonUrl(r.id, state.k), class: "btn btn-outline btn-sm", text: "JSON" }),
              ]),
            ]),
          ])
        )
      );
    }

    const ringsCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: `Detected Mule Rings (${rings.length})` }),
        el("select", { onchange: (e) => { ringShapeFilter = e.target.value; redrawRings(); } }, shapes.map((s) => el("option", { value: s, text: s === "all" ? "All Topologies" : s }))),
      ]),
      rings.length
        ? el("div", { class: "table-wrap" }, [
            el("table", {}, [
              el("thead", {}, el("tr", {}, ["Ring ID", "Pattern", "Accounts", "Internal Volume", "Risk", "Summary", "Dossiers"].map((h) => el("th", { text: h })))),
              ringsTbody,
            ]),
          ])
        : emptyState("No rings detected", "Adjust Scope K or ingest transaction records.", "Go to Data Analysis", () => navigate("data")),
    ]);

    const ablation = metrics.ablation || [];
    const evalCard = el("div", { class: "card" }, [
      el("div", { class: "card-title" }, [
        el("span", { text: "Model Evaluation & Ablation Benchmark (Test Window)" }),
        el("span", { class: "pill pill-violet", text: metrics.torch_used ? "XGBoost + GraphSAGE" : "XGBoost + Rules" }),
      ]),
      el("p", { class: "page-subtitle", style: "margin-bottom:12px", text: metrics.notes || "" }),
      el("div", { class: "grid-2" }, [el("div", {}, [prBarsSvg(ablation)]), el("div", {}, [prCurveSvg(metrics.pr_vs_k || [])])]),
    ]);

    container.replaceChildren(header, viewerBox, repoCard, ringsCard, evalCard);
    redrawRepo();
    if (rings.length) redrawRings();
    if (param) await openSavedReport(param);
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container, { param })));
  }
}
