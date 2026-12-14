/* Cytoscape.js directed graph renderer with role colors, hover tooltips, and cumulative hop highlighting */

let cdnLoadingPromise = null;
let sharedTooltip = null;

function getTooltipEl() {
  if (!sharedTooltip || !document.body.contains(sharedTooltip)) {
    sharedTooltip = document.createElement("div");
    sharedTooltip.className = "cy-tooltip hidden";
    document.body.appendChild(sharedTooltip);
  }
  return sharedTooltip;
}

function hideTooltip() {
  const tip = getTooltipEl();
  tip.classList.add("hidden");
  tip.replaceChildren();
}

function showTooltip(evt, lines) {
  const tip = getTooltipEl();
  tip.replaceChildren(
    ...lines.map((ln, idx) => {
      const row = document.createElement("div");
      row.textContent = ln;
      if (idx === 0) row.style.fontWeight = "800";
      return row;
    })
  );
  const oe = evt.originalEvent || {};
  const px = Number(oe.clientX || 200) + 14;
  const py = Number(oe.clientY || 200) + 14;
  tip.style.left = `${Math.min(window.innerWidth - 310, Math.max(8, px))}px`;
  tip.style.top = `${Math.min(window.innerHeight - 190, Math.max(8, py))}px`;
  tip.classList.remove("hidden");
}

export async function ensureCytoscape() {
  if (typeof window.cytoscape === "function") return window.cytoscape;
  if (!cdnLoadingPromise) {
    cdnLoadingPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://cdn.jsdelivr.net/npm/cytoscape@3.30.2/dist/cytoscape.min.js";
      script.onload = () => resolve(window.cytoscape);
      script.onerror = () => reject(new Error("Failed to load Cytoscape.js"));
      document.head.appendChild(script);
    });
  }
  return cdnLoadingPromise;
}

export function layoutConfig(layoutName) {
  if (layoutName === "breadthfirst") {
    return { name: "breadthfirst", directed: true, padding: 30, spacingFactor: 1.4, animate: false };
  }
  return {
    name: "cose",
    padding: 30,
    animate: false,
    nodeRepulsion: () => 6800,
    idealEdgeLength: () => 115,
  };
}

function nodeColor(ele) {
  const role = ele.data("role_code");
  if (role === "source") return "#16a34a"; // Green: Source account
  if (role === "collector") return "#dc2626"; // Red: Collector / Destination account
  if (role === "mule") return "#7c3aed"; // Purple: Mule / Intermediary account
  if (ele.data("in_ring")) return "#7c3aed";
  return "#64748b"; // Neutral slate context neighbour
}

export async function mountRingGraph(container, elements, layoutName, handlers = {}) {
  const cytoscape = await ensureCytoscape();
  hideTooltip();
  const cy = cytoscape({
    container,
    elements,
    layout: layoutConfig(layoutName),
    style: [
      {
        selector: "node",
        style: {
          "background-color": nodeColor,
          width: (ele) => 28 + Math.round((ele.data("risk") || 0) * 24),
          height: (ele) => 28 + Math.round((ele.data("risk") || 0) * 24),
          label: "data(label)",
          color: "#0f172a",
          "font-size": 10.5,
          "font-weight": 700,
          "text-valign": "bottom",
          "text-margin-y": 5,
          "text-outline-width": 2.5,
          "text-outline-color": "#ffffff",
          "border-width": (ele) => (ele.data("in_ring") ? 2.5 : 1.5),
          "border-color": (ele) => (ele.data("in_ring") ? "#0f172a" : "#94a3b8"),
        },
      },
      {
        selector: "edge",
        style: {
          width: (ele) => Math.max(1.8, Math.min(6.5, Math.log1p(ele.data("amt") || 1) * 0.55)),
          "line-color": "#f59e0b",
          "target-arrow-color": "#ea580c",
          "target-arrow-shape": "triangle",
          "arrow-scale": 1.25,
          "curve-style": "bezier",
          label: (ele) => `$${Math.round(Number(ele.data("amt") || 0)).toLocaleString()}`,
          "font-size": 9,
          color: "#334155",
          "text-background-color": "#ffffff",
          "text-background-opacity": 0.9,
          "text-background-padding": 2,
          opacity: 0.88,
        },
      },
      { selector: ".faded", style: { opacity: 0.12 } },
      { selector: ".highlighted", style: { "border-color": "#2563eb", "border-width": 4, opacity: 1 } },
      { selector: ".hop-past-edge", style: { "line-color": "#f59e0b", "target-arrow-color": "#ea580c", width: 2.5, opacity: 0.65 } },
      { selector: ".hop-active-edge", style: { "line-color": "#dc2626", "target-arrow-color": "#dc2626", width: 4.5, opacity: 1 } },
      { selector: ".hop-active-node", style: { "border-color": "#0f172a", "border-width": 4, opacity: 1 } },
    ],
  });

  cy.on("mouseover", "node", (evt) => {
    const d = evt.target.data();
    showTooltip(evt, [
      `Account: ${d.id}`,
      `Role: ${d.role || "Account"}`,
      `Risk Score: ${Math.round(Number(d.risk || 0) * 100)}/100`,
      `Incoming Tx: ${d.in_cnt ?? 0} ($${Number(d.in_amt || 0).toLocaleString()})`,
      `Outgoing Tx: ${d.out_cnt ?? 0} ($${Number(d.out_amt || 0).toLocaleString()})`,
      `Status: ${d.detection_status || "Normal"}`,
    ]);
  });

  cy.on("mouseover", "edge", (evt) => {
    const d = evt.target.data();
    showTooltip(evt, [
      `Transfer #${d.tx_id || d.id}`,
      `From: ${d.source}`,
      `To: ${d.target}`,
      `Amount: $${Number(d.amt || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
      `Timestamp: ${d.ts || "N/A"}`,
    ]);
  });

  let moveRaf = false;
  cy.on("mousemove", (evt) => {
    const tip = getTooltipEl();
    if (tip.classList.contains("hidden") || !evt.originalEvent || moveRaf) return;
    const cx = evt.originalEvent.clientX;
    const cyPos = evt.originalEvent.clientY;
    moveRaf = true;
    requestAnimationFrame(() => {
      moveRaf = false;
      tip.style.left = `${Math.min(window.innerWidth - 310, Math.max(8, cx + 14))}px`;
      tip.style.top = `${Math.min(window.innerHeight - 190, Math.max(8, cyPos + 14))}px`;
    });
  });

  cy.on("mouseout", "node, edge", hideTooltip);

  cy.on("tap", "node", (evt) => {
    const node = evt.target;
    cy.elements().removeClass("highlighted").addClass("faded");
    node.closedNeighborhood().removeClass("faded").addClass("highlighted");
    if (handlers.onNodeClick) handlers.onNodeClick(node.data());
  });

  cy.on("tap", "edge", (evt) => {
    const edge = evt.target;
    cy.elements().removeClass("highlighted").addClass("faded");
    edge.removeClass("faded").addClass("highlighted");
    edge.connectedNodes().removeClass("faded").addClass("highlighted");
    if (handlers.onEdgeClick) handlers.onEdgeClick(edge.data());
  });

  cy.on("dbltap", "node", (evt) => {
    if (handlers.onNodeExpand) handlers.onNodeExpand(evt.target.data("id"));
  });

  cy.on("tap", (evt) => {
    if (evt.target === cy) cy.elements().removeClass("faded highlighted hop-active-edge hop-past-edge hop-active-node");
  });

  return cy;
}

export function applyHopHighlight(cy, accountsUpToHop, edgeIdsUpToHop, edgeIdsAtHop = []) {
  if (!cy) return;
  cy.elements().removeClass("faded highlighted hop-active-edge hop-past-edge hop-active-node");
  if (!accountsUpToHop || !accountsUpToHop.length) return;
  const accSet = new Set(accountsUpToHop);
  const upToSet = new Set(edgeIdsUpToHop || []);
  const atHopSet = new Set(edgeIdsAtHop || []);
  cy.elements().addClass("faded");
  cy.nodes().forEach((n) => {
    if (accSet.has(n.data("id"))) n.removeClass("faded").addClass("hop-active-node");
  });
  cy.edges().forEach((e) => {
    const eid = e.data("id");
    if (atHopSet.has(eid)) e.removeClass("faded").addClass("hop-active-edge");
    else if (upToSet.has(eid)) e.removeClass("faded").addClass("hop-past-edge");
  });
}

export async function mountEgoGraph(container, centerAcc, transactions, onSelectAcc) {
  const nodeIds = new Set([centerAcc]);
  const edges = [];
  transactions.slice(0, 60).forEach((t, i) => {
    nodeIds.add(t.src);
    nodeIds.add(t.dst);
    edges.push({
      data: {
        id: `e:ego:${t.tx_id || i}`,
        tx_id: t.tx_id || i,
        source: t.src,
        target: t.dst,
        amt: Number(t.amt || 0),
        ts: t.ts || "",
      },
    });
  });

  const elements = {
    nodes: Array.from(nodeIds).map((id) => ({
      data: {
        id,
        label: id,
        risk: id === centerAcc ? 0.9 : 0.35,
        in_ring: id === centerAcc,
        role_code: id === centerAcc ? "mule" : "neighbour",
        role: id === centerAcc ? "Focus Account" : "Connected Counterparty",
      },
    })),
    edges,
  };

  return mountRingGraph(container, elements, "cose", {
    onNodeClick: (d) => {
      if (d.id !== centerAcc && onSelectAcc) onSelectAcc(d.id);
    },
  });
}
