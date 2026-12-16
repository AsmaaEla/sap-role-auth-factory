"use strict";
/* Draws the factory blueprint (factory/factory.yaml, Open Factory Spec) as an SVG diagram.
   Layout comes from each stage's x-raf {row, col}; the live state of a ticket is overlaid. */

const SVGNS = "http://www.w3.org/2000/svg";
const BP = { colW: 220, left: 34, rowY: [112, 282], nodeW: 172, nodeH: 74, width: 1144, height: 372 };

function svg(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, v);
  for (const c of children.flat()) if (c !== null && c !== undefined) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}

const STAGE_OF_STATION = { intake: "intake", diagnosis: "diagnose", tester: "test", reviewer: "review", explainer: "explain" };
const AGENT_ORDER = ["intake", "diagnose", "test", "review", "explain"];

/** Live state of each stage and gate for one ticket. */
function blueprintOverlay(d) {
  const nodes = {}, gates = { approval: "idle", sap_change: "idle", release: "idle" };
  const set = (id, state, extra = {}) => { nodes[id] = { ...(nodes[id] || {}), state, ...extra }; };
  const runs = (d.agent_runs || []).filter((r) => r.attempt === d.attempt);
  for (const r of runs) {
    const id = STAGE_OF_STATION[r.station];
    if (!id) continue;
    const st = { ok: "done", flag: "flag", stop: "stop", error: "error" }[r.status] || "done";
    nodes[id] = { state: st, runs: [...((nodes[id] || {}).runs || []), r] };
  }
  const status = d.status;
  const last = runs[runs.length - 1];
  if (["New", "Diagnosing", "Rejected"].includes(status) && !(last && last.status === "stop")) {
    let next = "intake";
    if (last) {
      const i = AGENT_ORDER.indexOf(STAGE_OF_STATION[last.station]);
      next = (STAGE_OF_STATION[last.station] === "review" && last.status === "flag") ? "diagnose" : AGENT_ORDER[i + 1];
    }
    if (next) set(next, "working");
  }
  const done = (...ids) => ids.forEach((id) => set(id, "done"));
  if (status === "Awaiting approval") gates.approval = "waiting";
  if (status === "Awaiting SAP change") { gates.approval = "done"; gates.sap_change = "waiting"; set("apply", "working"); }
  if (status === "SAP change done") { gates.approval = "done"; gates.sap_change = "done"; set("apply", "working"); }
  if (["Approved", "Applying"].includes(status)) { gates.approval = "done"; set("apply", "working"); }
  if (status === "Testing") { gates.approval = "done"; done("apply"); set("verify", "working"); }
  if (status === "Awaiting release") { gates.approval = "done"; done("apply", "verify", "transport"); gates.release = "waiting"; }
  if (status === "Released") { gates.approval = gates.release = "done"; done("apply", "verify", "transport"); set("close", "working"); }
  if (status === "Done") {
    if (d.outcome === "not_authorization_problem") done("close");
    else { gates.approval = gates.release = "done"; done("apply", "verify", "transport", "close"); }
  }
  if (status === "Handed over") {
    set("handover", "stop");
    const trail = (d.trail || []).map((t) => t.status);
    const before = trail.filter((s) => s !== "Handed over").pop();
    if (before === "Applying" || before === "Approved") { gates.approval = "done"; set("apply", "stop"); }
    if (before === "Testing") { gates.approval = "done"; done("apply"); set("verify", "stop"); }
  }
  return { nodes, gates, active: Object.entries(nodes).find(([, v]) => v.state === "working")?.[0]
    || (gates.approval === "waiting" ? "explain" : gates.sap_change === "waiting" ? "apply" : gates.release === "waiting" ? "transport" : null)
    || (status === "Handed over" ? "handover" : status === "Done" ? "close" : null) };
}

function renderBlueprint(graph, overlay, opts = {}) {
  const ov = overlay || { nodes: {}, gates: {} };
  const byId = Object.fromEntries(graph.nodes.map((n) => [n.id, n]));
  const pos = (n) => ({ cx: BP.left + n.col * BP.colW + BP.colW / 2, cy: BP.rowY[n.row] });
  const box = (n) => { const { cx, cy } = pos(n); return { l: cx - BP.nodeW / 2, r: cx + BP.nodeW / 2, t: cy - BP.nodeH / 2, b: cy + BP.nodeH / 2, cx, cy }; };
  const toHandover = new Set(graph.edges.filter((e) => e.to === "handover").map((e) => e.from));
  const root = svg("svg", { viewBox: `0 0 ${BP.width} ${BP.height}`, class: "bp-svg", role: "img",
    "aria-label": `Blueprint of ${graph.name}` });
  root.append(svg("defs", {},
    ["arrow", "arrow-back", "arrow-live"].map((id) => svg("marker", { id: `bp-${id}`, viewBox: "0 0 10 10", refX: 9, refY: 5,
      markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" },
      svg("path", { d: "M0,0 L10,5 L0,10 z", class: `bp-${id}` })))));

  const edgesG = svg("g", { class: "bp-edges" }), labelsG = svg("g"), nodesG = svg("g"), gatesG = svg("g");
  const label = (x, y, text, title) => {
    const w = text.length * 6.6 + 12;
    labelsG.append(svg("g", { class: "bp-label" }, svg("title", {}, title || text),
      svg("rect", { x: x - w / 2, y: y - 10, width: w, height: 18, rx: 9 }), svg("text", { x, y: y + 3, "text-anchor": "middle" }, text)));
  };
  const path = (d, cls, title) => edgesG.append(svg("path", { d, class: `bp-edge ${cls}`, "marker-end": `url(#bp-${cls.includes("back") ? "arrow-back" : "arrow"})` },
    svg("title", {}, title || "")));

  // start
  const first = byId[graph.edges.find((e) => e.from === "start")?.to];
  if (first) {
    const b = box(first);
    edgesG.append(svg("circle", { cx: 12, cy: b.cy, r: 7, class: "bp-start" }, svg("title", {}, "start")));
    path(`M19,${b.cy} L${b.l - 2},${b.cy}`, "fwd", "start");
  }
  let backTop = 0, backMid = 0;
  for (const e of graph.edges) {
    const a = byId[e.from], z = byId[e.to];
    if (!a || !z || e.to === "handover") continue;  // hand-overs are shown as a marker on each stage
    const A = box(a), Z = box(z);
    const title = e.when || "";
    if (a.row === z.row && Math.abs(a.col - z.col) === 1) {               // neighbours on a row
      const dir = z.col > a.col ? 1 : -1;
      const x1 = dir > 0 ? A.r : A.l, x2 = dir > 0 ? Z.l : Z.r;
      path(`M${x1},${A.cy} L${x2 - 2 * dir},${Z.cy}`, "fwd", title);
      const gate = a.gates.find((g) => z.id !== "diagnose");
      if (gate) gateMark((x1 + x2) / 2, A.cy, gate, ov.gates[gate.name], "below");
    } else if (a.col === z.col && z.row > a.row) {                         // down the same column
      const x = z.id === "close" ? A.cx - 46 : A.cx;
      path(`M${x},${A.b} L${x},${Z.t - 2}`, "fwd", title);
      const gate = a.gates[0];
      if (gate && z.id !== "close") gateMark(x, (A.b + Z.t) / 2, gate, ov.gates[gate.name]);
      if (e.label) label(x + (z.id === "close" ? -2 : 60), (A.b + Z.t) / 2, e.label, title);
    } else if (z.row === a.row && z.row === 0 && z.col < a.col) {           // back, above the top row
      const h = 34 + backTop * 22; backTop++;
      const sx = A.cx - 30, tx = Z.cx + 20 + backTop * 14;
      path(`M${sx},${A.t} C${sx},${A.t - h} ${tx},${Z.t - h} ${tx},${Z.t - 2}`, "back", title);
      label((sx + tx) / 2, A.t - h * 0.75, e.label || "", title);
    } else if (z.row < a.row) {                                             // back, from the bottom row up
      const sx = A.cx - 40 - backMid * 10, tx = Z.cx + 30 + backMid * 18; backMid++;
      const my = (Z.b + A.t) / 2 + (backMid % 2 ? -10 : 10);
      path(`M${sx},${A.t} C${sx},${my} ${tx},${my} ${tx},${Z.b + 2}`, "back", title);
      label((sx + tx) / 2 + 10, my + (backMid % 2 ? -6 : 8), e.label || "", title);
    }
  }

  function gateMark(x, y, gate, state = "idle", where = "right") {
    const s = 15;
    const lx = where === "below" ? x : x + s + 6, ly = where === "below" ? y + s + 16 : y + 4;
    gatesG.append(svg("g", { class: `bp-gate ${state}`, tabindex: 0 },
      svg("title", {}, `Human gate "${gate.name}": ${gate.prompt}`),
      svg("path", { d: `M${x},${y - s} L${x + s},${y} L${x},${y + s} L${x - s},${y} z` }),
      svg("text", { x, y: y + 4, "text-anchor": "middle", class: "bp-gate-ico" }, "👤"),
      svg("text", { x: lx, y: ly, class: "bp-gate-label", "text-anchor": where === "below" ? "middle" : "start" },
        ({ approval: "Gate 1 · approval", release: "Gate 2 · release", sap_change: "Manual SAP change" })[gate.name] || gate.name)));
  }

  for (const n of graph.nodes) {
    const b = box(n), st = (ov.nodes[n.id] || {}).state || "idle";
    const sub = n.executor === "code" ? "code · " + (n.id === "handover" || n.id === "close" ? "end" : "write path")
      : `${n.worker} · ${(ov.nodes[n.id]?.runs?.slice(-1)[0]?.by || opts.byDefault || "agent").replace(/^~/, "").replace(/-latest$/, "").split("/").pop()}`;
    const g = svg("g", { class: `bp-node ${st} ${n.executor} ${opts.selected === n.id ? "selected" : ""}`, tabindex: 0, "data-id": n.id },
      svg("title", {}, `${n.label}: ${n.description || n.outputs}`),
      svg("rect", { x: b.l, y: b.t, width: BP.nodeW, height: BP.nodeH, rx: 12 }),
      svg("text", { x: b.l + 14, y: b.t + 30, class: "bp-ico" }, n.icon),
      svg("text", { x: b.l + 44, y: b.t + 30, class: "bp-title" }, n.label),
      svg("text", { x: b.l + 44, y: b.t + 50, class: "bp-sub" }, sub.length > 22 ? sub.slice(0, 21) + "…" : sub),
      toHandover.has(n.id) ? svg("text", { x: b.r - 18, y: b.t + 18, class: "bp-ho" }, svg("title", {}, "Can hand the ticket to a person"), "🙋") : null,
      st === "working" ? svg("circle", { cx: b.r - 16, cy: b.b - 16, r: 5, class: "bp-pulse" }) : null,
      (ov.nodes[n.id]?.runs || []).length > 1 ? svg("text", { x: b.r - 12, y: b.b - 10, class: "bp-rounds", "text-anchor": "end" }, `×${ov.nodes[n.id].runs.length}`) : null);
    if (opts.onSelect) {
      g.addEventListener("click", () => opts.onSelect(n.id));
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") opts.onSelect(n.id); });
    }
    nodesG.append(g);
  }
  root.append(edgesG, nodesG, gatesG, labelsG);
  return root;
}

/** Details of one stage: who staffs it, what happened on this ticket, and its outgoing rules. */
function blueprintDetails(graph, overlay, id, labelOf) {
  const n = graph.nodes.find((x) => x.id === id);
  if (!n) return h("div");
  const ov = (overlay?.nodes || {})[id] || {};
  const runs = ov.runs || [];
  const out = graph.edges.filter((e) => e.from === id && e.to !== "end");
  const name = (sid) => graph.nodes.find((x) => x.id === sid)?.label || sid;
  return h("div", { class: "bp-details" },
    h("div", { class: "bp-d-head" }, h("span", { class: "bp-d-ico" }, n.icon), h("div", {},
      h("b", {}, n.label), h("div", { class: "small muted" },
        n.executor === "code" ? "Runs in the foreman's code, through raf-mcp and its checks" : `Worker "${n.worker}" (role ${n.role})`))),
    n.description ? h("p", { class: "small" }, n.description) : null,
    runs.length ? h("div", {}, runs.map((r) => h("div", { class: `bp-run ${r.status}` },
      h("span", { class: "st-by" }, labelOf(r.by)), r.round > 1 ? h("span", { class: "st-round" }, `round ${r.round}`) : null,
      r.seconds ? h("span", { class: "st-by" }, `${r.seconds}s`) : null, h("div", {}, r.summary)))) : null,
    n.gates.map((g) => h("div", { class: "bp-d-gate" }, h("b", {}, `👤 Human gate: ${g.name}. `), g.prompt)),
    out.length ? h("div", { class: "bp-d-rules" }, h("div", { class: "small muted" }, "Where the ticket goes next"),
      h("ul", {}, out.map((e) => h("li", {}, h("b", {}, `→ ${name(e.to)}: `), e.when || "always")))) : null);
}
