/* Concise enterprise landing Overview inside existing MuleGraph Intelligence layout */

import { api } from "../api.js";
import { navigate } from "../router.js";
import { state } from "../state.js";
import { el, errorBanner, mulegraphLogoSvg, skeletonGrid } from "../ui.js";

export async function render(container) {
  container.replaceChildren(skeletonGrid(3));
  const load = async () => {
    try {
      const [health, settings, reportsRes] = await Promise.all([
        api.health(),
        api.settings(),
        api.reportsList(),
      ]);
      const threshPct = Math.round(Number(settings.alert_threshold || state.threshold || 0.7) * 100);
      const critPct = Math.round(Number(settings.critical_threshold || 0.9) * 100);
      const savedReports = (reportsRes.reports || []).length;
      const srcLabel = health.source === "demo" ? "Synthetic IBM-AML Benchmark (Simulated)" : "Uploaded / API Transaction Ledger";

      const heroCard = el("div", { class: "card", style: "margin-bottom:16px;padding:28px" }, [
        el("div", { class: "row-gap", style: "margin-bottom:14px;align-items:center" }, [
          mulegraphLogoSvg(40),
          el("div", {}, [
            el("h1", { class: "page-title", style: "font-size:24px", text: "MULEGRAPH INTELLIGENCE" }),
            el("div", { style: "font-size:13px;font-weight:700;color:var(--blue);letter-spacing:0.04em", text: "AI-Powered Financial Network Intelligence" }),
          ]),
        ]),
        el("p", {
          style: "max-width:820px;font-size:14.5px;color:var(--text-2);margin:0 0 20px",
          text: "MuleGraph analyses transaction networks using graph motif rules and machine learning to identify potentially suspicious money-mule accounts, multi-hop layering paths, and connected financial crime rings.",
        }),
        el("div", { class: "row-gap" }, [
          el("button", { type: "button", class: "btn btn-primary", text: "Open Live Analysis", onclick: () => navigate("live") }),
          el("button", { type: "button", class: "btn btn-navy", text: "Open Data Analysis", onclick: () => navigate("data") }),
          el("button", { type: "button", class: "btn btn-outline", text: "View Investigation Reports", onclick: () => navigate("reports") }),
        ]),
      ]);

      const navCards = el("div", { class: "grid-3" }, [
        el("div", { class: "card clickable", onclick: () => navigate("live") }, [
          el("div", { class: "card-title" }, [el("span", { text: "Live Transaction Analysis" }), el("span", { class: "pill pill-low", text: "Real-Time" })]),
          el("p", { class: "page-subtitle", text: "Monitor incoming transaction streams, inspect only flagged mule accounts, receive immediate critical alerts, and review layman-language AI summaries." }),
        ]),
        el("div", { class: "card clickable", onclick: () => navigate("data") }, [
          el("div", { class: "card-title" }, [el("span", { text: "Uploaded Data Analysis" }), el("span", { class: "pill pill-blue", text: "Up to 2 GB CSV" })]),
          el("p", { class: "page-subtitle", text: "Upload transaction datasets with live 10-stage AI progress, isolate suspicious accounts exclusively, inspect network graphs, and generate permanent reports." }),
        ]),
        el("div", { class: "card clickable", onclick: () => navigate("reports") }, [
          el("div", { class: "card-title" }, [el("span", { text: "Investigation Reports" }), el("span", { class: "pill pill-violet", text: `${savedReports} Saved` })]),
          el("p", { class: "page-subtitle", text: "Reopen permanent investigation dossiers with embedded network graph images, hop-by-hop time machine replay, PDF/CSV downloads, and freeze review." }),
        ]),
      ]);

      const statusBar = el("div", { class: "card" }, [
        el("div", { class: "row-gap", style: "justify-content:space-between" }, [
          el("div", { class: "row-gap" }, [
            el("span", { class: "pill pill-muted", text: `Data Source: ${srcLabel}` }),
            el("span", { class: "pill pill-blue", text: `Alert Threshold: ${threshPct}%` }),
            el("span", { class: "pill pill-critical", text: `Critical Review Threshold: ${critPct}%` }),
          ]),
          el("button", { type: "button", class: "btn btn-outline btn-sm", text: "Compliance & Audit Log", onclick: () => navigate("audit") }),
        ]),
      ]);

      container.replaceChildren(heroCard, navCards, statusBar);
    } catch (err) {
      container.replaceChildren(errorBanner(err.message, load));
    }
  };
  await load();
}
