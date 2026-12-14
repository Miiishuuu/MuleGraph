/* Uploaded Data Analysis Workspace: 10-Stage AI Processing, Suspicious-Only Results, Layman AI Summary & Permanent Report Generation */

import { api } from "../api.js";
import { mountRingGraph } from "../graph.js";
import { navigate } from "../router.js";
import { accountStatusBadge, el, emptyState, errorBanner, fmtCompactMoney, fmtMoney, kpiCard, mulegraphLogoSvg, openModal, skeletonGrid, toast } from "../ui.js";

const CHUNK_SIZE = 8 * 1024 * 1024; // 8 MB chunks (5-10 MB range)
const MAX_BYTES = 2 * 1024 * 1024 * 1024; // 2 GB

function fmtBytes(b) {
  const n = Number(b || 0);
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} B`;
}

let lastStageSig = "";

function renderStages(stageGrid, stages, activeMsg) {
  const list = stages && stages.length ? stages : [];
  const sig = list.map((s) => `${s.step}:${s.status}:${s.message}`).join("|") + (activeMsg || "");
  if (sig === lastStageSig && stageGrid.children.length) return;
  lastStageSig = sig;
  if (!list.length) {
    stageGrid.replaceChildren(el("p", { class: "page-subtitle", text: "Upload a CSV file and click Analyse Dataset to track live 10-stage backend AI processing." }));
    return;
  }
  stageGrid.replaceChildren(
    ...list.map((st) => {
      const ico = st.status === "completed" ? "✓" : st.status === "processing" ? "◉" : st.status === "failed" ? "✕" : "○";
      const cls = st.status === "completed" ? "stage-item completed" : st.status === "processing" ? "stage-item processing" : st.status === "failed" ? "stage-item failed" : "stage-item";
      return el("div", { class: cls }, [
        el("strong", { text: `${ico} ${st.step}.`, style: "min-width:26px" }),
        el("div", {}, [
          el("div", { style: "font-weight:700", text: st.title }),
          el("div", { style: "color:var(--muted);font-size:11.5px", text: st.message || activeMsg || st.status }),
        ]),
      ]);
    })
  );
}

export async function render(container) {
  container.replaceChildren(skeletonGrid(4));

  try {
    const [stats, datasetsRes, histRes] = await Promise.all([api.dbStats(), api.datasets(), api.uploadHistory()]);

    let selectedFile = null;
    let previewData = null;
    let activeUploadId = null;
    let resumeNextChunk = 0;
    let abortCtrl = null;
    let cancelled = false;
    let savedReport = null;
    const manualMapping = {};

    const fileInfoEl = el("div", { style: "font-size:13px;font-weight:700;color:var(--navy)", text: "No file selected" });
    const progressPctEl = el("div", { class: "tabular", style: "font-size:12.5px;font-weight:700", text: "0%" });
    const progressFillEl = el("div", { class: "progress-fill", style: "width:0%" });
    const aiStatusBanner = el("div", { style: "font-size:13px;font-weight:600;color:var(--violet)", text: "Idle — awaiting CSV inspection" });
    const aiLogoWrap = el("div", { class: "ai-logo-spin" }, [mulegraphLogoSvg(26)]);
    const stageGrid = el("div", { class: "stage-grid" });
    const previewContainer = el("div", { class: "card hidden", style: "margin-bottom:16px" });
    const resultsContainer = el("div", { class: "hidden", style: "margin-bottom:16px" });

    const btnAnalyze = el("button", { type: "button", class: "btn btn-ai btn-sm", text: "Analyse Dataset", disabled: true });
    const btnCancel = el("button", { type: "button", class: "btn btn-danger btn-sm", text: "Cancel Upload", disabled: true });
    const btnRetry = el("button", { type: "button", class: "btn btn-warning btn-sm hidden", text: "Retry Interrupted Upload" });

    renderStages(stageGrid, [], "");

    function renderAnalysisResults(analysis) {
      resultsContainer.classList.remove("hidden");
      const susp = analysis.suspicious_accounts || [];
      const threshPct = Math.round(Number(analysis.threshold || 0.7) * 100);
      savedReport = null;

      const reportActions = el("div", { class: "row-gap" });
      const btnGenRep = el("button", {
        type: "button",
        class: "btn btn-primary btn-sm",
        text: "Generate Investigation Report",
        onclick: async () => {
          btnGenRep.disabled = true;
          try {
            savedReport = await api.generateReport({ analysis_type: "DATA_ANALYSIS", session_id: analysis.session_id });
            toast(`Saved permanent report ${savedReport.report_code}.`);
            reportActions.replaceChildren(
              el("span", { class: "pill pill-low", text: `Saved: ${savedReport.report_code}` }),
              el("a", { href: api.reportPdfUrl(savedReport.report_code), class: "btn btn-primary btn-sm", text: "Download Report (PDF)" }),
              el("a", { href: api.reportCsvUrl(savedReport.report_code), class: "btn btn-outline btn-sm", text: "Download CSV" }),
              el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Open in Reports", onclick: () => navigate("reports") })
            );
          } catch (err) {
            toast(err.message, true);
          } finally {
            btnGenRep.disabled = false;
          }
        },
      });
      const btnQuickDl = el("button", {
        type: "button",
        class: "btn btn-outline btn-sm",
        text: "Download Report",
        onclick: async () => {
          if (!savedReport) {
            savedReport = await api.generateReport({ analysis_type: "DATA_ANALYSIS", session_id: analysis.session_id });
            toast(`Generated ${savedReport.report_code} for download.`);
          }
          window.open(api.reportPdfUrl(savedReport.report_code), "_blank");
        },
      });
      reportActions.replaceChildren(btnGenRep, btnQuickDl);

      const banner = el("div", { class: "card", style: "margin-bottom:16px;border-left:4px solid var(--critical)" }, [
        el("div", { class: "page-header", style: "margin-bottom:12px" }, [
          el("div", {}, [
            el("div", { class: "pill pill-critical", text: "MULE ACCOUNTS DETECTED" }),
            el("h2", { class: "page-title", style: "margin-top:6px", text: `${analysis.suspicious_count} / ${analysis.accounts_checked} mule accounts detected` }),
            el("p", { class: "page-subtitle", text: `Dataset: ${analysis.dataset_name} | Risk Threshold: >= ${threshPct}% | Exclusively showing suspicious accounts.` }),
          ]),
          reportActions,
        ]),
        el("div", { class: "grid-kpis", style: "margin-bottom:0" }, [
          kpiCard("Total Analysed", String(analysis.accounts_checked), "Total unique accounts examined in uploaded dataset.", { subtitle: "Checked accounts" }),
          kpiCard("Suspicious Detected", String(analysis.suspicious_count), `Accounts crossing ${threshPct}% threshold.`, { accent: "red", subtitle: "Shown in table below" }),
          kpiCard("Non-Suspicious", String(analysis.non_suspicious_count), "Normal accounts excluded from results.", { accent: "green", subtitle: "Filtered cleanly" }),
          kpiCard("Potential Mule Rings", String(analysis.rings_detected), "Connected suspicious clusters identified.", { accent: "violet", subtitle: "Ring networks" }),
          kpiCard("Suspicious Volume", fmtCompactMoney(analysis.total_suspicious_amt), "Total suspicious transaction amount linked to flagged accounts.", { accent: "orange", subtitle: "Observed in dataset" }),
        ]),
      ]);

      // Layman-Language Investigation Summary Box
      const summaryBox = el("div", { class: "card layman-summary-box", style: "margin-bottom:16px" }, [
        el("div", { class: "card-title" }, [
          el("span", { text: "MuleGraph AI Investigation Summary" }),
          el("span", { class: "pill pill-violet", text: "Plain-English Assessment" }),
        ]),
        ...String(analysis.ai_summary || "").split("\n\n").map((p) => el("p", { style: "margin:0 0 8px;color:var(--text-2);font-size:13.5px", text: p })),
      ]);

      // Suspicious Accounts Only Table
      const suspTable = susp.length
        ? el("div", { class: "card", style: "margin-bottom:16px" }, [
            el("div", { class: "card-title" }, [
              el("span", { text: `Detected Suspicious Accounts (${susp.length})` }),
              el("span", { class: "pill pill-muted", text: "Normal accounts hidden" }),
            ]),
            el("div", { class: "table-wrap" }, [
              el("table", {}, [
                el("thead", {}, el("tr", {}, ["Account ID", "Role", "Risk Score", "Amount Received", "Amount Sent", "Incoming Count", "Outgoing Count", "Status", "Details"].map((h) => el("th", { text: h })))),
                el("tbody", {}, susp.map((a) =>
                  el("tr", {}, [
                    el("td", { class: "mono", style: "font-weight:700", text: a.acc }),
                    el("td", { text: a.role }),
                    el("td", { class: "tabular", style: "font-weight:800", text: `${Math.round(a.risk_pct)}/100` }),
                    el("td", { class: "tabular", text: fmtMoney(a.in_amt) }),
                    el("td", { class: "tabular", text: fmtMoney(a.out_amt) }),
                    el("td", { class: "tabular", text: String(a.in_cnt) }),
                    el("td", { class: "tabular", text: String(a.out_cnt) }),
                    el("td", {}, [accountStatusBadge(a.detection_status)]),
                    el("td", {}, [
                      el("div", { class: "row-gap" }, [
                        el("button", {
                          type: "button",
                          class: "btn btn-outline btn-sm",
                          text: "Inspect Evidence",
                          onclick: () => openModal(`Suspicious Account: ${a.acc}`, [
                            el("p", { text: `Role: ${a.role} | Risk: ${Math.round(a.risk_pct)}/100 | Status: ${a.detection_status} | Ring: ${a.ring_code || "Standalone"}` }),
                            el("p", { text: `Connected Accounts: ${a.connected_count} | Max Hops: ${a.max_hops}` }),
                            el("p", { class: "mono", style: "font-size:12px", text: `Senders: ${(a.senders || []).join(", ") || "None"}` }),
                            el("p", { class: "mono", style: "font-size:12px", text: `Receivers: ${(a.receivers || []).join(", ") || "None"}` }),
                            el("ul", {}, (a.reasons || []).map((r) => el("li", { text: r }))),
                            el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Open Full Account Profile", onclick: () => { navigate("account", a.acc); } }),
                          ]),
                        }),
                        a.ring_id ? el("button", { type: "button", class: "btn btn-primary btn-sm", text: a.ring_code, onclick: () => navigate("ring", String(a.ring_id)) }) : null,
                      ]),
                    ]),
                  ])
                )),
              ]),
            ]),
          ])
        : emptyState(
            "No Suspicious Accounts Detected",
            `0 of ${analysis.accounts_checked} account(s) crossed the configured detection threshold (>= ${threshPct}%).`,
            "Open Threshold Settings",
            () => navigate("audit")
          );

      // Embedded Cytoscape Graph if primary ring exists
      const graphCard = analysis.primary_ring_report?.elements?.nodes?.length
        ? el("div", { class: "card" }, [
            el("div", { class: "card-title" }, [
              el("span", { text: `Detected Mule-Ring Network (${analysis.primary_ring_report.ring_code})` }),
              el("button", { type: "button", class: "btn btn-primary btn-sm", text: "Open Hop-by-Hop Time Machine", onclick: () => navigate("ring", String(analysis.primary_ring_report.ring.id)) }),
            ]),
            el("div", { id: "data-ring-cy", class: "cy-box", style: "height:390px" }),
          ])
        : null;

      resultsContainer.replaceChildren(...[banner, summaryBox, suspTable, graphCard].filter(Boolean));
      const cyContainer = document.getElementById("data-ring-cy");
      if (cyContainer && analysis.primary_ring_report?.elements) {
        mountRingGraph(cyContainer, analysis.primary_ring_report.elements, "cose", {
          onNodeClick: (d) => navigate("account", d.id),
        });
      }
    }

    function renderPreviewCard(schema) {
      previewData = schema;
      Object.assign(manualMapping, schema.detected_mapping || {});
      previewContainer.classList.remove("hidden");
      const errs = schema.validation_errors || [];
      const colNames = (schema.columns || []).map((c) => c.name);
      const isTx = schema.dataset_type === "transaction" && schema.subtype !== "ibm_aml";

      const mapControls = isTx
        ? el("div", { class: "row-gap", style: "margin:10px 0;padding:10px;background:var(--bg);border-radius:8px;border:1px solid var(--border)" },
            ["ts", "src", "dst", "amt", "fmt"].map((field) => {
              const sel = el(
                "select",
                { onchange: (e) => { manualMapping[field] = e.target.value; } },
                [el("option", { value: "", text: `-- ${field} --` }), ...colNames.map((c) => el("option", { value: c, text: c, selected: manualMapping[field] === c }))]
              );
              return el("label", { class: "stack", style: "font-size:11.5px;font-weight:700" }, [`Map ${field.toUpperCase()}`, sel]);
            })
          )
        : null;

      const sampleRows = schema.sample_rows || [];
      const sampleTable = sampleRows.length
        ? el("div", { class: "table-wrap", style: "margin-top:10px" }, [
            el("table", {}, [
              el("thead", {}, el("tr", {}, colNames.slice(0, 10).map((c) => el("th", { text: c })))),
              el("tbody", {}, sampleRows.slice(0, 4).map((row) =>
                el("tr", {}, colNames.slice(0, 10).map((c) => el("td", { text: String(row[c] ?? "") })))
              )),
            ]),
          ])
        : null;

      previewContainer.replaceChildren(
        ...[
          el("div", { class: "card-title" }, [
            el("span", { text: `Schema Detection Preview — ${schema.format_label || schema.dataset_type}` }),
            el("span", { class: errs.length ? "pill pill-critical" : "pill pill-low", text: errs.length ? "Validation Issue" : `Valid (${schema.delimiter || ","} | ${schema.encoding || "utf-8"})` }),
          ]),
          el("p", { class: "page-subtitle", text: schema.ml_compatibility?.message || "" }),
          errs.length ? el("p", { style: "color:var(--critical);font-weight:700", text: errs.join(" | ") }) : null,
          mapControls,
          sampleTable,
        ].filter(Boolean)
      );
      btnAnalyze.disabled = errs.length > 0 && !isTx;
    }

    async function inspectSelectedFile(file) {
      selectedFile = file;
      activeUploadId = null;
      resumeNextChunk = 0;
      btnRetry.classList.add("hidden");
      resultsContainer.classList.add("hidden");
      if (file.size > MAX_BYTES) {
        toast("File exceeds 2 GB (2048 MB) maximum size.", true);
        return;
      }
      fileInfoEl.textContent = `${file.name} (${fmtBytes(file.size)})`;
      progressPctEl.textContent = "0%";
      progressFillEl.style.width = "0%";
      aiStatusBanner.textContent = "Inspecting dataset structure and column aliases...";
      try {
        const preview = await api.uploadPreview(file.slice(0, 65536), file.name);
        renderPreviewCard(preview);
        aiStatusBanner.textContent = `Ready to upload ${fmtBytes(file.size)} in ${Math.ceil(file.size / CHUNK_SIZE)} chunk(s).`;
      } catch (err) {
        toast(err.message, true);
      }
    }

    async function runUploadAndAnalyze(resumeMode = false) {
      if (!selectedFile) return;
      cancelled = false;
      btnAnalyze.disabled = true;
      btnCancel.disabled = false;
      btnRetry.classList.add("hidden");
      aiLogoWrap.classList.add("active");
      abortCtrl = new AbortController();

      try {
        const totalChunks = Math.max(1, Math.ceil(selectedFile.size / CHUNK_SIZE));
        if (!resumeMode || !activeUploadId) {
          const initRes = await api.uploadInit({ filename: selectedFile.name, total_size: selectedFile.size, chunk_size: CHUNK_SIZE });
          activeUploadId = initRes.upload_id;
          resumeNextChunk = 0;
        }

        for (let idx = resumeNextChunk; idx < totalChunks; idx += 1) {
          if (cancelled) return;
          const start = idx * CHUNK_SIZE;
          const end = Math.min(selectedFile.size, start + CHUNK_SIZE);
          aiStatusBanner.textContent = `Streaming chunk ${idx + 1} of ${totalChunks} (${fmtBytes(end)} / ${fmtBytes(selectedFile.size)})...`;
          await api.uploadChunk(activeUploadId, idx, selectedFile.slice(start, end), abortCtrl.signal);
          resumeNextChunk = idx + 1;
          const pct = Math.round(((idx + 1) / totalChunks) * 100);
          progressPctEl.textContent = `Uploaded ${pct}%`;
          progressFillEl.style.width = `${pct}%`;
        }

        aiStatusBanner.textContent = "Examining transaction relationships and launching AI stages...";
        const useMap = previewData?.dataset_type === "transaction" && previewData?.subtype !== "ibm_aml" ? manualMapping : null;
        let st = await api.uploadComplete(activeUploadId, useMap);
        renderStages(stageGrid, st.stages, st.detail);

        while (st.status === "processing") {
          await new Promise((r) => setTimeout(r, 700));
          if (cancelled) return;
          st = await api.uploadStatus(activeUploadId);
          aiStatusBanner.textContent = st.detail || `Processed ${Number(st.processed_rows || 0).toLocaleString()} rows...`;
          progressPctEl.textContent = `${Number(st.processed_rows || 0).toLocaleString()} rows`;
          renderStages(stageGrid, st.stages, st.detail);
        }

        renderStages(stageGrid, st.stages, st.detail);
        aiLogoWrap.classList.remove("active");
        btnCancel.disabled = true;

        if (st.status === "completed") {
          aiStatusBanner.textContent = `Analysis completed in ${st.elapsed_seconds}s — ${st.suspicious_count ?? 0} suspicious out of ${st.accounts_checked ?? 0} accounts checked.`;
          toast("Dataset upload & suspicious-account analysis completed.");
          if (st.analysis_session_id) {
            const analysis = await api.sessionAnalysis(st.analysis_session_id);
            renderAnalysisResults(analysis);
          }
        } else {
          aiStatusBanner.textContent = `Failed: ${st.detail || "Processing error"}`;
          toast(st.detail || "Upload failed", true);
        }
      } catch (err) {
        aiLogoWrap.classList.remove("active");
        btnCancel.disabled = true;
        if (!cancelled) {
          btnRetry.classList.remove("hidden");
          aiStatusBanner.textContent = `Interrupted at chunk ${resumeNextChunk}: ${err.message}`;
          toast(err.message, true);
        }
      } finally {
        btnAnalyze.disabled = false;
      }
    }

    btnAnalyze.onclick = () => runUploadAndAnalyze(false);
    btnRetry.onclick = () => runUploadAndAnalyze(true);
    btnCancel.onclick = async () => {
      cancelled = true;
      abortCtrl?.abort();
      if (activeUploadId) await api.uploadCancel(activeUploadId).catch(() => {});
      aiLogoWrap.classList.remove("active");
      btnCancel.disabled = true;
      aiStatusBanner.textContent = "Upload cancelled and temporary files removed.";
      toast("Upload cancelled.");
    };

    const fileInput = el("input", { type: "file", accept: ".csv,.txt", class: "sr-only", onchange: (e) => e.target.files[0] && inspectSelectedFile(e.target.files[0]) });
    const dropzone = el("div", {
      class: "dropzone",
      onclick: () => fileInput.click(),
      ondragover: (e) => { e.preventDefault(); dropzone.classList.add("dragover"); },
      ondragleave: () => dropzone.classList.remove("dragover"),
      ondrop: (e) => {
        e.preventDefault();
        dropzone.classList.remove("dragover");
        if (e.dataTransfer?.files?.[0]) inspectSelectedFile(e.dataTransfer.files[0]);
      },
    }, [
      el("div", { style: "font-size:15px;font-weight:800;color:var(--navy)", text: "Drag & Drop CSV Dataset or Browse Files" }),
      el("div", { class: "page-subtitle", text: "Supports Transaction CSVs (IBM-AML, bank aliases, ts/src/dst/amt) & Account Feature CSVs up to 2 GB (8 MB chunked streaming)." }),
      el("button", { type: "button", class: "btn btn-primary btn-sm", style: "margin-top:10px", text: "Browse Files" }),
      fileInput,
    ]);

    const uploadCard = el("div", { class: "card", style: "margin-bottom:16px" }, [
      dropzone,
      el("div", { class: "row-gap", style: "justify-content:space-between;margin-top:14px" }, [fileInfoEl, progressPctEl]),
      el("div", { class: "progress-track", style: "margin-top:6px" }, [progressFillEl]),
      el("div", { class: "row-gap", style: "margin-top:12px" }, [btnAnalyze, btnCancel, btnRetry]),
    ]);

    const aiWorkspaceCard = el("div", { class: "card ai-workspace", style: "margin-bottom:16px" }, [
      el("div", { class: "row-gap", style: "margin-bottom:6px" }, [
        aiLogoWrap,
        el("div", {}, [
          el("div", { style: "font-size:15px;font-weight:800;color:var(--navy)", text: "AI Financial Dataset Analysis Pipeline" }),
          aiStatusBanner,
        ]),
      ]),
      stageGrid,
    ]);

    const datasets = datasetsRes.datasets || [];
    const history = histRes.uploads || [];
    const historyCard = el("div", { class: "grid-2" }, [
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: "Recent Upload Sessions" })),
        history.length
          ? el("div", { class: "table-wrap" }, [
              el("table", {}, [
                el("thead", {}, el("tr", {}, ["Filename", "Size", "Status", "Accepted", "Load"].map((h) => el("th", { text: h })))),
                el("tbody", {}, history.slice(0, 8).map((u) =>
                  el("tr", {}, [
                    el("td", { class: "mono", text: u.filename }),
                    el("td", { class: "tabular", text: fmtBytes(u.total_size) }),
                    el("td", { text: u.status }),
                    el("td", { class: "tabular", text: Number(u.accepted || 0).toLocaleString() }),
                    el("td", {}, [
                      u.analysis_session_id
                        ? el("button", {
                            type: "button",
                            class: "btn btn-outline btn-sm",
                            text: "View Results",
                            onclick: async () => {
                              const a = await api.sessionAnalysis(u.analysis_session_id);
                              renderAnalysisResults(a);
                            },
                          })
                        : null,
                    ]),
                  ])
                )),
              ]),
            ])
          : el("p", { class: "page-subtitle", text: "No chunked upload sessions recorded yet." }),
      ]),
      el("div", { class: "card" }, [
        el("div", { class: "card-title" }, el("span", { text: "Database Ledger & Maintenance" })),
        el("p", {
          class: "page-subtitle",
          text: `Live tx: ${stats.live_transactions ?? 0} | Accounts scored: ${stats.counts?.accounts ?? 0} | Alerts: ${stats.counts?.alerts ?? 0} | Audit events: ${stats.counts?.audit_log ?? 0} | Reports saved: ${stats.counts?.generated_reports ?? 0} | Account datasets: ${datasets.length} | DB Size: ${fmtBytes(stats.size_bytes ?? 0)}`,
        }),
        el("div", { class: "row-gap", style: "margin-top:10px" }, [
          el("button", {
            type: "button",
            class: "btn btn-danger btn-sm",
            text: "Reset Live & Uploaded Transactions",
            onclick: async () => {
              if (!window.confirm("Delete live/uploaded transactions, live accounts, and alerts? Permanent reports, cases, and audit logs are preserved.")) return;
              await api.resetLive();
              toast("Live database cleared.");
              await render(container);
            },
          }),
        ]),
      ]),
    ]);

    container.replaceChildren(
      el("div", { class: "page-header" }, [
        el("div", {}, [
          el("h1", { class: "page-title", text: "Data Analysis Workspace" }),
          el("p", { class: "page-subtitle", text: "Upload CSV datasets (up to 2 GB), monitor 10-stage AI processing, and review detected suspicious accounts exclusively." }),
        ]),
      ]),
      uploadCard,
      previewContainer,
      aiWorkspaceCard,
      resultsContainer,
      historyCard
    );
  } catch (err) {
    container.replaceChildren(errorBanner(err.message, () => render(container)));
  }
}
