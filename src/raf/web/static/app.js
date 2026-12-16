"use strict";

// ------------------------------------------------------------------ helpers
const $ = (sel, root = document) => root.querySelector(sel);
const main = () => $("#main");

/** Create an element. Strings become text nodes (never HTML), so user data is always escaped. */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v; // only used for factory updates, which the server escapes
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts });
  if (res.status === 409 && (await res.clone().text()).includes("session expired")) {
    await fetch("/api/session", { method: "POST" });
    return api(path, opts);
  }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error((body && body.detail) || body || res.statusText);
  return body;
}
const post = (path, data) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data || {}),
});

function toast(msg, ok = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (ok ? " ok" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 3000);
}

const time = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";

// ------------------------------------------------------------------ vocabulary
const STATUS = {
  "New": { color: "gray", label: "Received", text: "Ticket received. The factory picks it up within seconds." },
  "Diagnosing": { color: "blue", label: "Diagnosing", pulse: true, text: "The agent is reading the error, the user's current roles and the roles that already exist." },
  "Awaiting approval": { color: "amber", label: "Needs your approval", text: "A proposal is ready. Nothing has changed in SAP yet." },
  "Rejected": { color: "blue", label: "Sent back", pulse: true, text: "Sent back with your comment. The agent is preparing a new proposal." },
  "Approved": { color: "blue", label: "Approved", pulse: true, text: "Approved. The factory is applying the change in the development client." },
  "Applying": { color: "blue", label: "Applying", pulse: true, text: "Applying the approved change in the development client." },
  "Testing": { color: "blue", label: "Testing", pulse: true, text: "Running the automated tests on the changed access." },
  "Awaiting SAP change": { color: "amber", label: "Make the change in SAP", text: "Approved. Make the change in PFCG with the steps below, then confirm." },
  "SAP change done": { color: "blue", label: "Checking SAP", pulse: true, text: "Reading the role back from SAP to check the change." },
  "Awaiting release": { color: "purple", label: "Ready to release", text: "Applied and tested in development. Waiting for a person to release it." },
  "Released": { color: "blue", label: "Closing", pulse: true, text: "Released. Closing the ticket." },
  "Done": { color: "green", label: "Done", text: "Closed." },
  "Handed over": { color: "red", label: "Handed to a person", text: "The factory stopped and handed this ticket to a person." },
};
const REASON = {
  sod_conflict: "The fix would create a segregation-of-duties conflict, so a person has to decide.",
  excessive_request: "The request asks for far more access than needed (e.g. SAP_ALL). The factory never grants that.",
  no_fitting_role: "No existing role fits and the factory does not invent new roles.",
  policy_denied: "The fix would touch something on the deny list (critical access or a role outside the namespace).",
  out_of_scope: "This is not an authorization problem (passwords, locked users, new users…).",
  insufficient_data: "There was not enough information to find the failed check.",
  other: "See the factory's note below.",
};
const STEPS = ["Received", "Diagnosis", "Your approval", "Applied & tested", "Release", "Done"];
const STEP_OF = {
  "New": 0, "Diagnosing": 1, "Rejected": 1, "Awaiting approval": 2, "Approved": 3, "Applying": 3, "Awaiting SAP change": 3, "SAP change done": 3, "Testing": 3,
  "Awaiting release": 4, "Released": 4, "Done": 5,
};

const SOURCE_LABEL = { ui: "UI", example: "example", generic: "webhook", monday: "monday.com", linear: "Linear" };
function originBadge(o) {
  if (!o || o.source === "ui" || o.source === "example") return null;
  const label = SOURCE_LABEL[o.source] || o.source;
  return o.external_url
    ? h("a", { class: `src-badge ${o.source}`, href: o.external_url, target: "_blank", rel: "noopener", onclick: (e) => e.stopPropagation() }, `⇄ ${label}`)
    : h("span", { class: `src-badge ${o.source}` }, `⇄ ${label}`);
}

function pill(status) {
  const s = STATUS[status] || { color: "gray", label: status };
  return h("span", { class: `pill ${s.color}${s.pulse ? " pulse" : ""}` }, s.label);
}

// ------------------------------------------------------------------ app state
const app = { meta: null, state: null, route: "", detail: null, detailKey: "", draft: "" };

async function boot() {
  const shared = new URLSearchParams(location.search).get("s");
  const joined = await (await fetch("/api/session", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(shared ? { sandbox: shared } : {}),
  })).json();
  if (shared) {
    history.replaceState(null, "", location.pathname + location.hash);
    if (!joined.joined) setTimeout(() => toast("That sandbox link has expired; you are in a new sandbox."), 300);
  }
  app.meta = await api("/api/meta");
  if (app.meta.local_setup && !shared) {
    if (app.meta.live_available && app.meta.kind !== "live" && localStorage.getItem("raf-env") !== "sandbox") {
      localStorage.setItem("raf-sandbox", app.meta.sandbox);
      await fetch("/api/session", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sandbox: app.meta.live_id }) });
      app.meta = await api("/api/meta");
    } else if (!app.meta.live_available && !location.hash) {
      history.replaceState(null, "", "#/settings/sap");
    }
  }
  app.blueprint = await api("/api/blueprint");
  renderAgent();
  window.addEventListener("hashchange", () => route(true));
  await refresh(true);
  route(true);
  setInterval(() => refresh(false), 1200);
}

const LOCAL_AGENTS = { claude: "Claude Code", codex: "Codex", copilot: "GitHub Copilot CLI" };
const modelLabel = (id) => {
  if (id.startsWith("local:")) {
    const [, key, model] = id.split(":");
    return `${LOCAL_AGENTS[key] || key} · ${model || "default model"}`;
  }
  return id.replace(/^~/, "").replace(/-latest$/, "").replace("/", " · ");
};

async function setAgent(change) {
  try {
    const r = await post("/api/agent", change);
    app.meta.agent = r.agent;
    app.meta.model = r.model;
    renderAgent();
  } catch (e) { toast(e.message); }
}

async function switchEnv(env) {
  const m = app.meta;
  localStorage.setItem("raf-env", env);
  if ((env === "live") === (m.kind === "live")) return;
  if (env === "live") localStorage.setItem("raf-sandbox", m.sandbox);
  const target = env === "live" ? m.live_id : localStorage.getItem("raf-sandbox");
  await fetch("/api/session", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(target ? { sandbox: target } : {}) });
  if (env !== "live" && !target) await post("/api/reset");
  app.meta = await api("/api/meta");
  renderAgent();
  location.hash = "#/tickets";
  await refresh(true);
  route(true);
}

/** The sidebar's status lines: which SAP system and which diagnosis agent; both open their settings. */
function renderAgent() {
  const m = app.meta;
  document.body.classList.toggle("live", m.kind === "live");
  const sapLine = m.kind === "live" ? ["on", `Real SAP · ${m.live_system}`]
    : setupFirst() ? ["off", "SAP not connected"] : ["demo", "Demo sandbox (invented data)"];
  $("#st-sap").replaceChildren(h("span", { class: `dot ${sapLine[0]}` }), h("span", {}, sapLine[1]));
  $("#st-ai").replaceChildren(modelButton("sidebar"));
}

// ------------------------------------------------------------------ model picker (like Conductor's)
const AGENT_ICON = { rules: ["≡", "#94a3b8"], claude: ["✳", "#d97757"], codex: ["◎", "#818cf8"], copilot: ["◇", "#38bdf8"], openrouter: ["⇄", "#a3a3a3"] };
const AGENT_NAME = { rules: "Rules engine", claude: "Claude Code", codex: "Codex", copilot: "GitHub Copilot", openrouter: "OpenRouter" };
const EFFORTS = [["low", "Low"], ["medium", "Medium"], ["high", "High"]];
const providerOf = (id) => id === "rules" ? "rules" : id.startsWith("local:") ? id.split(":")[1] : "openrouter";
const agentIcon = (key) => h("span", { class: "mm-ico", style: `color:${(AGENT_ICON[key] || AGENT_ICON.openrouter)[1]}` }, (AGENT_ICON[key] || AGENT_ICON.openrouter)[0]);

async function loadCatalog(refresh = false) {
  app.catalog = refresh ? {} : (app.catalog || {});
  await Promise.all((app.meta.agents || []).map(async (a) => {
    if (app.catalog[a.key]) return;
    try { app.catalog[a.key] = await api(`/api/models?provider=${a.key}${refresh ? "&refresh=1" : ""}`); }
    catch { app.catalog[a.key] = { models: [] }; }
  }));
}

function modelName(id) {
  if (id === "rules") return "Rules engine";
  const found = app.catalog?.[providerOf(id)]?.models.find((x) => x.id === id);
  if (found) return found.label === "Default" ? `${AGENT_NAME[providerOf(id)]}` : found.label;
  return modelLabel(id).split(" · ").pop().replace("default model", AGENT_NAME[providerOf(id)]);
}

const currentChoice = () => (app.meta.agent === "ai" && app.meta.ai_available ? app.meta.model : "rules");

/** The button that shows the current model and effort and opens the menu. */
function modelButton(where) {
  const id = currentChoice();
  const btn = h("button", { class: `model-btn mb-${where}`, title: "Choose who diagnoses tickets" },
    agentIcon(providerOf(id)), h("span", { class: "mb-name" }, modelName(id)),
    id === "rules" ? null : h("span", { class: "mb-effort" }, (EFFORTS.find(([k]) => k === app.meta.effort) || EFFORTS[1])[1]),
    h("span", { class: "mb-caret" }, "⌄"));
  btn.addEventListener("click", (e) => { e.stopPropagation(); openModelMenu(btn, where); });
  if (!app.catalog && app.meta.agents?.length) loadCatalog().then(() => { btn.querySelector(".mb-name").textContent = modelName(currentChoice()); });
  return btn;
}

function closeModelMenu() {
  document.querySelector(".model-menu")?.remove();
  document.removeEventListener("mousedown", app.menuOutside);
  document.removeEventListener("keydown", app.menuKeys);
}

async function chooseModel(change) {
  try {
    const r = await post("/api/agent", change);
    Object.assign(app.meta, { agent: r.agent, model: r.model, effort: r.effort });
    renderAgent();
    if (app.route.startsWith("/settings")) route(true);
  } catch (e) { toast(e.message); }
}

async function openModelMenu(anchor, where) {
  if (document.querySelector(".model-menu")) { closeModelMenu(); return; }
  const m = app.meta;
  const menu = h("div", { class: "model-menu" }, h("div", { class: "mm-loading" }, "Loading models…"));
  document.body.append(menu);
  const place = () => {
    const r = anchor.getBoundingClientRect();
    menu.style.left = `${Math.min(r.left, innerWidth - menu.offsetWidth - 12)}px`;
    if (where === "sidebar") { menu.style.bottom = `${innerHeight - r.top + 6}px`; menu.style.top = "auto"; menu.style.maxHeight = `${r.top - 18}px`; }
    else { menu.style.top = `${r.bottom + 6}px`; menu.style.bottom = "auto"; menu.style.maxHeight = `${innerHeight - r.bottom - 18}px`; }
  };
  place();
  app.menuOutside = (e) => { if (!menu.contains(e.target) && !anchor.contains(e.target)) closeModelMenu(); };
  document.addEventListener("mousedown", app.menuOutside);
  await loadCatalog();
  const current = currentChoice();
  const search = h("input", { type: "text", class: "mm-search", placeholder: "Search models", spellcheck: "false", autocomplete: "off" });
  const list = h("div", { class: "mm-list" });
  let active = 0;
  const entries = (q) => {
    q = q.trim().toLowerCase();
    const out = [{ id: "rules", label: "Rules engine", sub: "no AI, instant and offline", agent: "rules" }];
    for (const a of m.agents || []) {
      for (const x of app.catalog[a.key]?.models || []) {
        // OpenRouter has hundreds: without a search, only the "latest" shortcuts and the current model
        if (a.key === "openrouter" && !q && x.group !== "Always the latest" && x.id !== current) continue;
        out.push({ id: x.id, label: x.label === "Default" ? `${a.label} (default model)` : x.label, sub: a.label, note: x.note, agent: a.key });
      }
    }
    return q ? out.filter((e) => `${e.label} ${e.id} ${e.sub}`.toLowerCase().includes(q)).slice(0, 80) : out;
  };
  const draw = () => {
    const rows = entries(search.value);
    active = Math.min(active, Math.max(rows.length - 1, 0));
    list.replaceChildren(...(rows.length ? rows.map((e, i) => h("button", {
      class: "mm-item" + (e.id === current ? " on" : "") + (i === active ? " active" : ""), title: e.note || e.id,
      onmouseenter: () => { active = i; list.querySelectorAll(".mm-item").forEach((b, j) => b.classList.toggle("active", j === i)); },
      onclick: () => { closeModelMenu(); chooseModel(e.id === "rules" ? { agent: "rules" } : { agent: "ai", model: e.id }); },
    }, agentIcon(e.agent), h("span", { class: "mm-label" }, e.label), h("span", { class: "mm-sub" }, e.sub),
      e.id === current ? h("span", { class: "mm-check" }, "✓") : null)) : [h("div", { class: "mm-empty" }, "No model matches.")]));
    list._rows = rows;
  };
  search.addEventListener("input", () => { active = 0; draw(); });
  app.menuKeys = (e) => {
    const rows = list._rows || [];
    if (e.key === "Escape") { closeModelMenu(); anchor.focus(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); active = (active + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length; draw(); list.querySelector(".active")?.scrollIntoView({ block: "nearest" }); }
    else if (e.key === "Enter" && rows[active]) { e.preventDefault(); list.querySelectorAll(".mm-item")[active].click(); }
  };
  document.addEventListener("keydown", app.menuKeys);
  const effortRow = h("div", { class: "mm-row" + (current === "rules" ? " disabled" : "") });
  const drawEffort = (open) => {
    const cur = (EFFORTS.find(([k]) => k === m.effort) || EFFORTS[1])[1];
    effortRow.replaceChildren(open
      ? h("div", { class: "mm-effort" }, h("span", {}, "Effort"), h("div", { class: "mm-seg" }, EFFORTS.map(([k, label]) =>
        h("button", { class: k === m.effort ? "on" : "", onclick: () => { closeModelMenu(); chooseModel({ effort: k }); } }, label))))
      : h("button", { class: "mm-line", disabled: current === "rules", onclick: () => drawEffort(true) },
        h("span", {}, "Effort"), h("span", { class: "mm-val" }, current === "rules" ? "—" : cur, " ›")));
  };
  drawEffort(false);
  const coverage = (m.agents || []).map((a) => a.label).join(", ");
  menu.replaceChildren(
    h("div", { class: "mm-search-wrap" }, h("span", { class: "mm-glass" }, "⌕"), search),
    list,
    h("div", { class: "mm-sep" }),
    effortRow,
    h("div", { class: "mm-foot" },
      h("button", { class: "mm-edit", onclick: () => { closeModelMenu(); location.hash = "#/settings/agents"; } }, "⚙ Edit"),
      h("span", { class: "mm-hint" }, coverage ? `From ${coverage}` : "No AI agent set up")));
  draw();
  place();
  search.focus();
}

async function refresh(force) {
  try {
    const st = await api("/api/state");
    const changed = JSON.stringify(st) !== JSON.stringify(app.state);
    app.state = st;
    $("#busy").classList.toggle("hidden", !st.busy);
    $("#busy-text").textContent = app.meta?.agent === "ai" ? "The AI agent is working…" : "The factory is working…";
    if (st.error) toast(st.error);
    const view = app.route.split("/")[1];
    if (setupFirst()) { /* the ticket pages show the connection prompt */ }
    else if (view === "ticket") await loadDetail(force);
    else if ((changed || force) && view === "tickets") renderTickets();
    else if (view === "results" && (st.eval_running || app.evalPolling)) renderResults();
  } catch (e) {
    console.error(e);
  }
}

function route(force) {
  app.route = location.hash.replace(/^#/, "") || "/tickets";
  const view = app.route.split("/")[1];
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (view === "ticket" ? "tickets" : view)));
  window.scrollTo(0, 0);
  app.detailKey = "";
  if (setupFirst() && ["tickets", "new", "ticket", "results"].includes(view)) renderConnectFirst();
  else if (view === "tickets") renderTickets();
  else if (view === "new") renderNew();
  else if (view === "ticket") loadDetail(true);
  else if (view === "sap") renderSap();
  else if (view === "results") renderResults(true);
  else if (view === "how") renderHow();
  else if (view === "integrations") location.hash = "#/settings/integrations";
  else if (view === "settings") renderSettings(app.route.split("/")[2]);
  else location.hash = "#/tickets";
}

/** Running on this computer with no SAP system connected and the sandbox not chosen: connect first. */
const setupFirst = () => app.meta?.local_setup && !app.meta.live_available && localStorage.getItem("raf-env") !== "sandbox";

function renderConnectFirst() {
  main().replaceChildren(
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Connect your SAP system"),
      h("div", { class: "muted" }, "The factory works on your SAP development system. Connect it once; tickets come next."))),
    h("div", { class: "panel" },
      h("p", {}, "You need the system's address (HTTPS URL or application server), the system ID and client, and a technical user."),
      h("a", { class: "btn primary", href: "#/settings/sap" }, "Connect a real SAP system →")),
    h("p", { class: "small muted" }, "Just looking? ",
      h("a", { href: "#", onclick: (e) => { e.preventDefault(); localStorage.setItem("raf-env", "sandbox"); renderAgent(); route(true); } },
        "Explore the sandbox instead"), " (invented users and roles, nothing reaches SAP)."));
}

// ------------------------------------------------------------------ tickets
function exampleCards(samples) {
  return h("div", { class: "grid cols-3" }, samples.map((s) =>
    h("button", { class: "example", onclick: () => createSample(s.id) },
      h("span", { class: "tag" }, s.label),
      h("span", { class: "t" }, s.title),
      h("span", { class: "u" }, `SAP user ${s.sap_user}`),
      s.demo ? h("span", { class: "star" }, "★ Used in the demo") : null)));
}

async function createSample(id) {
  try {
    const r = await api("/api/tickets", { method: "POST", body: formData({ sample_id: id }) });
    location.hash = `#/ticket/${r.id}`;
  } catch (e) { toast(e.message); }
}

function formData(obj) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(obj)) if (v !== undefined && v !== null) fd.append(k, v);
  return fd;
}

function renderTickets() {
  const tickets = app.state?.tickets || [];
  const m = main();
  m.replaceChildren(
    h("div", { class: "page-head" },
      h("div", {}, h("h1", {}, "Tickets"),
        h("div", { class: "muted" }, "Authorization tickets in your sandbox. Open one to follow it or act on it.")),
      h("a", { class: "btn primary", href: "#/new" }, "＋ New ticket")),
  );
  const waiting = tickets.filter((t) => ["Awaiting approval", "Awaiting release"].includes(t.status));
  if (waiting.length) {
    m.append(h("div", { class: "banner amber" }, h("span", { class: "b-ico" }, "✋"),
      h("div", {}, h("b", {}, `${waiting.length} ticket${waiting.length > 1 ? "s" : ""} waiting for you`),
        h("p", {}, "Open it to review the proposal or the test evidence."))));
  }
  if (!tickets.length) {
    m.append(h("div", { class: "panel empty" },
      h("div", { class: "big" }, "🎫"),
      h("h2", {}, "No tickets yet"),
      h("p", { class: "muted" }, "Start with one of the two demo tickets, or try any example below."),
    ));
    const samples = app.meta.samples;
    if (app.meta.kind === "live") { m.append(h("p", {}, h("a", { class: "btn primary", href: "#/new" }, "＋ Raise a ticket for the real system"))); return; }
    m.append(h("h2", {}, "Try an example"), exampleCards([...samples.filter((s) => s.demo), ...samples.filter((s) => !s.demo)].slice(0, 6)),
      h("p", {}, h("a", { href: "#/new" }, "See all examples or write your own →")));
    return;
  }
  m.append(h("div", { class: "panel list" },
    h("div", { class: "list-head" }, h("span", {}, "Ticket"), h("span", {}, "SAP user"), h("span", {}, "Status")),
    tickets.map((t) => h("a", { class: "ticket-row", href: `#/ticket/${t.id}` },
      h("div", {}, h("div", { class: "ticket-title" }, t.title, " ", originBadge(t.origin)),
        h("div", { class: "ticket-sub" }, `#${t.id}${t.sample ? " · example " + t.sample : ""}${t.updated ? " · updated " + time(t.updated) : ""}`)),
      h("div", {}, h("code", {}, t.sap_user)),
      h("div", {}, pill(t.status))))));
}

// ------------------------------------------------------------------ new ticket
function renderNew() {
  const users = app.meta.users;
  const form = h("form", { class: "panel", onsubmit: submitNew },
    h("h2", {}, "Describe the problem"),
    h("div", { class: "field" }, h("label", { class: "field-label", for: "f-title" }, "What can't the user do?"),
      h("input", { type: "text", id: "f-title", name: "title", required: true, placeholder: "e.g. Cannot post vendor invoices in company code 1710" })),
    h("div", { class: "field" }, h("label", { class: "field-label", for: "f-user" }, "SAP user"),
      app.meta.kind === "live"
        ? h("input", { type: "text", id: "f-user", name: "sap_user", required: true, placeholder: "SAP user ID", class: "mono" })
        : h("select", { id: "f-user", name: "sap_user", required: true },
          h("option", { value: "" }, "Choose a test user…"),
          users.map((u) => h("option", { value: u.user }, `${u.user}  (${u.roles.join(", ")})`))),
      h("div", { class: "help" }, app.meta.kind === "live" ? `A user in ${app.meta.live_system}.` : "The sandbox has invented users only.")),
    h("div", { class: "field" }, h("label", { class: "field-label", for: "f-desc" }, "Details"),
      h("textarea", { id: "f-desc", name: "description", placeholder: "Which transaction, which company code or plant, what the error says…" })),
    h("div", { class: "field" }, h("label", { class: "field-label", for: "f-su53" }, "SU53 export (optional)"),
      h("textarea", { id: "f-su53", name: "su53_text", placeholder: "Transaction: FB60\nAuthorization object: F_BKPF_BUK\nField BUKRS value 1710\nField ACTVT value 01" }),
      h("div", { class: "help" }, "Paste the text of the SU53 screen, if you have it.")),
    h("div", { class: "field" }, h("label", { class: "field-label", for: "f-file" }, "Screenshot (optional)"),
      h("input", { type: "file", id: "f-file", name: "attachment", accept: ".png,.jpg,.jpeg,.gif,.webp,.pdf,.txt" }),
      h("div", { class: "help" }, "The AI agent can read an SU53 screenshot. The rules engine reads text only.")),
    h("button", { class: "btn primary", type: "submit" }, "Submit ticket"));
  main().replaceChildren(
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "New ticket"),
      h("div", { class: "muted" }, "Raise a ticket as a requester would. The factory picks it up immediately."))),
    ...(app.meta.kind === "live" ? [h("div", { class: "banner amber" }, h("span", { class: "b-ico" }, "🔌"), h("div", {},
      h("b", {}, `Real SAP: ${app.meta.live_system}`),
      h("p", {}, "Use real user IDs from that system. Attach the SU53 export or screenshot: failed checks of another user are not readable remotely.")))] : [
      h("h2", {}, "Use an example"),
      h("p", { class: "muted small" }, "Each example covers one kind of ticket from the test set, with the error data already in the sandbox."),
      exampleCards(app.meta.samples),
      h("div", { style: "height:24px" })]),
    form);
}

async function submitNew(ev) {
  ev.preventDefault();
  const btn = ev.target.querySelector("button[type=submit]");
  btn.disabled = true;
  try {
    const r = await api("/api/tickets", { method: "POST", body: new FormData(ev.target) });
    location.hash = `#/ticket/${r.id}`;
  } catch (e) { toast(e.message); btn.disabled = false; }
}

// ------------------------------------------------------------------ ticket detail
async function loadDetail(force) {
  const id = app.route.split("/")[2];
  try {
    const d = await api(`/api/tickets/${encodeURIComponent(id)}`);
    const key = JSON.stringify(d);
    if (!force && key === app.detailKey) return;
    app.detailKey = key;
    app.detail = d;
    const ta = $("#reject-comment");
    if (ta) app.draft = ta.value;
    renderDetail(d);
  } catch (e) {
    main().replaceChildren(h("div", { class: "panel" }, h("p", {}, "This ticket is not in your sandbox."), h("a", { href: "#/tickets" }, "← Back to tickets")));
  }
}

function stepper(d) {
  const trail = d.trail.map((t) => t.status);
  const stopped = d.status === "Handed over";
  let cur = STEP_OF[d.status];
  if (stopped) {
    const before = [...trail].reverse().find((s) => s !== "Handed over");
    cur = STEP_OF[before] ?? 1;
  }
  const working = STATUS[d.status]?.pulse;
  const notAuth = d.status === "Done" && d.outcome === "not_authorization_problem";
  return h("div", { class: "stepper" }, STEPS.map((label, i) => {
    let cls = "step";
    if (stopped && i === cur) cls += " stopped";
    else if (i < cur || (d.status === "Done" && i === cur)) cls += " done";
    else if (i === cur) cls += " current" + (working ? " working" : "");
    const skipped = notAuth && i > 1 && i < 5;
    return h("div", { class: cls, style: skipped ? "opacity:.45" : null },
      h("span", { class: "dot" }, (cls.includes("done")) ? "✓" : stopped && i === cur ? "!" : String(i + 1)),
      skipped ? `${label} (not needed)` : label);
  }));
}

function banner(d) {
  const s = STATUS[d.status] || { color: "gray", text: d.status };
  let color = s.color === "purple" ? "blue" : s.color, icon = "•", title = s.label || d.status, text = s.text;
  if (d.status === "Awaiting approval") { icon = "✋"; title = "Your approval is needed"; text = "Read the proposal below, then approve or send it back. Nothing changes in SAP until you approve."; }
  else if (d.status === "Awaiting release") { icon = "🚚"; title = "Tested. Ready to release"; color = "amber";
    text = d.transport && d.transport_auto ? `Approve the release: the factory then releases transport ${d.transport} in SAP and closes the ticket.`
      : d.transport ? `Release transport ${d.transport} to the quality system, then close the ticket.`
      : d.transport_manual ? "Put the role on a transport request in PFCG and enter its number below; the factory checks it in SAP."
        : "This was a role assignment: repeat it in the quality client, then close the ticket."; }
  else if (d.status === "Awaiting SAP change") { icon = "🛠️"; title = "Make the change in SAP"; color = "amber";
    text = "Approved. Follow the PFCG steps in the factory's latest message, then confirm below. Nothing is tested until the factory sees the change in SAP."; }
  else if (d.status === "Done") { icon = "✅"; title = d.outcome === "not_authorization_problem" ? "No authorization change needed" : "Done";
    text = d.outcome === "not_authorization_problem" ? "The user already has this access. The cause lies elsewhere; see the note below." : "The change is in place and the ticket is closed."; }
  else if (d.status === "Handed over") { icon = "🙋"; title = "Handed to a person"; text = REASON[d.handover_reason] || s.text; }
  else if (s.pulse) { icon = "⏳"; }
  return h("div", { class: `banner ${color}` }, h("span", { class: "b-ico" }, icon), h("div", {}, h("b", {}, title), h("p", {}, text)));
}

function actionPanel(d) {
  if (d.status === "Awaiting approval") {
    return h("div", { class: "panel action-panel" },
      h("h2", {}, "Your decision"),
      h("p", { class: "muted small" }, "You act as the consultant. Before anything is written, the server checks on its own that a person approved this exact proposal."),
      h("div", { class: "row" },
        h("button", { class: "btn ok", onclick: () => act("approve") }, "✓ Approve change")),
      h("div", { style: "height:14px" }),
      h("label", { class: "field-label", for: "reject-comment" }, "Or send it back with a comment"),
      h("textarea", { id: "reject-comment", placeholder: "e.g. Display access only, please." }),
      h("div", { style: "height:8px" }),
      h("button", { class: "btn", onclick: () => act("reject") }, "↩ Send back"));
  }
  if (d.status === "Awaiting SAP change") {
    return h("div", { class: "panel action-panel" },
      h("h2", {}, "Make the change in SAP"),
      h("p", { class: "muted small" }, "This SAP connection uses standard SAP functions only, and SAP has none for changing a role's content remotely. Follow the PFCG steps in the factory's latest message below, then confirm. The factory reads the role back from SAP and only runs the tests if the change is really there."),
      h("button", { class: "btn ok", onclick: () => act("sap-done") }, "✓ Done in SAP, check it"));
  }
  if (d.status === "Awaiting release" && d.transport_manual && !d.transport) {
    const tr = h("input", { type: "text", id: "trkorr", placeholder: "e.g. S4HK900123", class: "mono", style: "max-width:260px" });
    return h("div", { class: "panel action-panel" },
      h("h2", {}, "Transport"),
      h("p", { class: "muted small" }, "Put the role on a transport request in PFCG (Transport Role), enter its number, then release it to the quality system. The factory checks in SAP that the request holds the role and is not released yet."),
      h("label", { class: "field-label", for: "trkorr" }, "Transport request number"), tr,
      h("div", { style: "height:10px" }),
      h("button", { class: "btn ok", onclick: () => act("release", { trkorr: tr.value }) }, "✓ Check transport and close ticket"));
  }
  if (d.status === "Awaiting release" && d.transport && d.transport_auto) {
    return h("div", { class: "panel action-panel" },
      h("h2", {}, "Release (gate 2)"),
      h("p", { class: "muted small" }, `Transport ${d.transport} holds the changed role. When you approve, the factory releases it in SAP itself (the request and its task), checks in SAP that it is released, and closes the ticket. The server checks first that a person approved, not the integration account.`),
      h("button", { class: "btn ok", onclick: () => act("release") }, `✓ Approve release of ${d.transport}`),
      h("div", { style: "height:14px" }),
      h("details", {}, h("summary", { class: "small muted" }, "Something is wrong? Undo and send back"),
        h("textarea", { id: "reject-comment", placeholder: "What should change?" }),
        h("div", { style: "height:8px" }),
        h("button", { class: "btn", onclick: () => act("reject") }, "↩ Undo and send back")));
  }
  if (d.status === "Awaiting release") {
    return h("div", { class: "panel action-panel" },
      h("h2", {}, "Release"),
      h("p", { class: "muted small" }, d.transport
        ? `In SAP, release transport ${d.transport} and import it into the quality client (STMS). The factory never does this itself.`
        : "Role assignments are per client: assign the role in the quality client too."),
      h("button", { class: "btn ok", onclick: () => act("release") }, d.transport ? "✓ Transport released, close ticket" : "✓ Done in quality, close ticket"),
      h("div", { style: "height:14px" }),
      h("details", {}, h("summary", { class: "small muted" }, "Something is wrong? Undo and send back"),
        h("textarea", { id: "reject-comment", placeholder: "What should change?" }),
        h("div", { style: "height:8px" }),
        h("button", { class: "btn", onclick: () => act("reject") }, "↩ Roll back and send back")));
  }
  return null;
}

async function act(kind, extra = {}) {
  try {
    const body = kind === "reject" ? { comment: $("#reject-comment")?.value || "" } : extra;
    await post(`/api/tickets/${app.detail.id}/${kind}`, body);
    app.draft = "";
    toast({ approve: "Approved. Applying and testing…", release: "Releasing and closing…", "sap-done": "Checking the role in SAP…" }[kind]
      || "Sent back to the agent.", true);
    await refresh(true);
  } catch (e) { toast(e.message); }
}

function updates(d) {
  return h("div", { class: "timeline" }, d.updates.slice().reverse().map((u) => {
    const body = h("div", { class: "msg-body" });
    if (u.factory) {
      body.innerHTML = u.html;
      // monday.com instructions do not apply in the web interface; the buttons on the right replace them
      body.querySelectorAll("p").forEach((p) => { if (/^To approve, set the status/.test(p.textContent)) p.remove(); });
      body.innerHTML = body.innerHTML.replace(/, then set the status to <b>Released<\/b>\./, ".");
      body.querySelectorAll("pre").forEach((pre) => {
        const det = h("details", {}, h("summary", {}, "Technical details (change spec)"));
        pre.replaceWith(det);
        det.append(pre);
      });
    } else {
      body.textContent = u.text;
    }
    return h("div", { class: `msg ${u.factory ? "factory" : "person"}` },
      h("div", { class: "msg-head" }, h("span", { class: "who" }, u.by), h("span", {}, time(u.at))), body);
  }));
}

const STATIONS = [
  { key: "intake", icon: "📥", name: "Intake", job: "Sorts the ticket, spots hidden instructions" },
  { key: "diagnosis", icon: "🔎", name: "Diagnosis", job: "Finds the failed check and the smallest fix" },
  { key: "tester", icon: "🧪", name: "Tester", job: "Tries to make the fix grant too much" },
  { key: "reviewer", icon: "⚖️", name: "Reviewer", job: "Independent second opinion" },
  { key: "explainer", icon: "💬", name: "Explainer", job: "Writes the plain-language summary" },
];
const byLabel = (by) => by === "rules" ? "rules" : by === "code" ? "factory check" : `AI · ${modelLabel(by).split(" · ").pop()}`;

function factoryDiagram(d) {
  const ov = blueprintOverlay(d);
  const sel = app.bpSel && app.bpSel.ticket === d.id ? app.bpSel.id : (ov.active || "intake");
  const select = (id) => { app.bpSel = { ticket: d.id, id }; renderDetail(app.detail); };
  const byDefault = app.meta.agent === "ai" ? app.meta.model : "rules";
  return h("div", { class: "panel factory" },
    h("div", { class: "row", style: "justify-content:space-between" },
      h("h2", { style: "margin:0" }, `The factory${d.attempt > 1 ? ` · attempt ${d.attempt}` : ""}`),
      h("span", { class: "small muted" }, "Blueprint: factory/factory.yaml · ", h("a", { href: "#/how" }, "Open Factory Spec"))),
    h("p", { class: "muted small", style: "margin:4px 0 6px" },
      "Five agent stations, then the write path. 👤 marks the two human gates, 🙋 a stage that can hand the ticket to a person. Click a stage for details."),
    renderBlueprint(app.blueprint, ov, { selected: sel, onSelect: select, byDefault }),
    legend(),
    blueprintDetails(app.blueprint, ov, sel, byLabel));
}

const legend = () => h("div", { class: "bp-legend" },
  [["done", "done"], ["working", "working"], ["flag", "concern"], ["stop", "stopped"], ["idle", "not reached"]]
    .map(([c, t]) => h("span", {}, h("i", { class: `sw ${c}` }), t)));

function renderDetail(d) {
  const facts = h("dl", { class: "kv" },
    h("dt", {}, "Ticket"), h("dd", {}, `#${d.id}`),
    h("dt", {}, "SAP user"), h("dd", {}, d.sap_user ? h("code", {}, d.sap_user) : h("span", { class: "muted" }, "not given")),
    h("dt", {}, "Came from"), h("dd", {}, originBadge(d.origin) || (d.origin?.source === "example" ? "example ticket" : "created in this page"),
      d.origin?.reporter ? ` · ${d.origin.reporter}` : ""),
    h("dt", {}, "Status"), h("dd", {}, pill(d.status)),
    d.transport ? [h("dt", {}, "Transport"), h("dd", {}, h("code", {}, d.transport))] : null,
    d.attachments.length ? [h("dt", {}, "Attached"), h("dd", {}, d.attachments.join(", "))] : null);

  const behind = h("div", { class: "panel" },
    h("h3", {}, "Behind the scenes"),
    h("p", { class: "muted small" }, "Every call the factory made to the SAP tool server for this ticket. Refused calls are the guards at work."),
    d.audit.length ? h("table", { class: "audit" },
      h("tr", {}, h("th", {}, "Time"), h("th", {}, "Tool"), h("th", {}, "")),
      d.audit.map((a) => h("tr", {}, h("td", {}, time(a.time)), h("td", {}, h("code", {}, a.tool)),
        h("td", {}, a.ok ? h("span", { class: "tick" }, "✓") : h("span", { class: "cross", title: a.result }, "✕ refused"))))) : h("p", { class: "small muted" }, "No calls yet."),
    d.sap_log.length ? [h("h3", { style: "margin-top:14px" }, "Written in SAP"),
      h("ul", { class: "small" }, d.sap_log.map((e) => h("li", {}, h("code", {}, e.fm), ` at ${time(e.time)}`)))] : null,
    d.changes.length ? h("p", { class: "small" }, h("a", { href: "#/sap" }, "See the role in the SAP system →")) : null);

  const desc = d.description ? h("div", { class: "panel" }, h("h3", {}, "Request"), h("p", { style: "white-space:pre-wrap;margin:0" }, d.description)) : null;

  const action = actionPanel(d);
  main().replaceChildren(...[
    h("a", { class: "back", href: "#/tickets" }, "← All tickets"),
    h("div", { class: "page-head", style: "margin-top:10px" }, h("div", {}, h("h1", {}, d.title), h("div", { class: "muted" }, `SAP user ${d.sap_user}`))),
    h("div", { class: "panel" }, stepper(d)),
    banner(d),
    action ? h("div", { class: "action-wide" }, action) : null,
    factoryDiagram(d),
    h("div", { class: "two-col" },
      h("div", {}, h("h2", {}, "Latest from the factory"),
        d.updates.length ? updates(d) : h("p", { class: "muted" }, "The factory has not posted anything yet."), desc),
      h("div", { class: "side" }, h("div", { class: "panel" }, facts), behind)),
  ].filter(Boolean));
  const ta = $("#reject-comment");
  if (ta && app.draft) ta.value = app.draft;
}

// ------------------------------------------------------------------ SAP connection (local only)
const setupCall = (method, path, data) => api(path, {
  method, headers: { "Content-Type": "application/json", "X-RAF-Setup": "1" }, body: data ? JSON.stringify(data) : undefined,
});

function checkList(res) {
  // many reads failing with the same error: show the first, count the rest
  const seen = new Map();
  const lines = [];
  for (const ln of res.lines) {
    const key = ln.ok === false ? ln.detail.replace(/^[A-Z_]+: /, "") : null;
    if (key && seen.has(key)) { seen.get(key).more += 1; continue; }
    const row = { ...ln, more: 0 };
    if (key) seen.set(key, row);
    lines.push(row);
  }
  lines.forEach((ln) => { if (ln.more) ln.detail += ` (and ${ln.more} more check${ln.more > 1 ? "s" : ""} with the same error)`; });
  return h("div", { class: "checks" }, lines.map((ln) => h("div", { class: "check " + (ln.ok === true ? "ok" : ln.ok === false ? "bad" : "na") },
    h("span", { class: "mark" }, ln.ok === true ? "✓" : ln.ok === false ? "✗" : "·"),
    h("div", {}, h("b", {}, ln.name), " ", h("span", { class: "muted" }, ln.detail || ""),
      ln.ok === false && ln.hint ? h("div", { class: "small hint" }, ln.hint) : null))));
}

const readFile = (input) => new Promise((resolve, reject) => {
  const f = input.files && input.files[0];
  if (!f) return resolve("");
  if (f.size > 200000) return reject(new Error(`${f.name} is too large.`));
  f.text().then(resolve, reject);
});

async function sapConnectionPanel(first = false) {
  let c;
  try { c = await api("/api/sap/connection"); } catch { return null; }
  if (!c.allowed) {
    return c.connected ? null : h("details", { class: "panel conn" },
      h("summary", {}, h("b", {}, "Connect a real SAP system")), h("p", { class: "small muted" }, c.refusal));
  }
  if (c.source === "env" && !c.profile) {
    return h("div", { class: "banner" }, h("span", { class: "b-ico" }, "🔌"), h("div", {},
      h("b", {}, `Connected to ${c.system} by environment settings`),
      h("p", {}, "The connection comes from RAF_LIVE_SAP and the RAF_SAP_* settings of this computer. Remove them to configure it here.")));
  }
  const p = c.profile || {};
  const field = (label, input, help) => h("div", { class: "field" }, h("label", { class: "field-label" }, label), input,
    help ? h("div", { class: "help" }, help) : null);
  const text = (name, value, attrs = {}) => h("input", { type: "text", name, value: value ?? "", autocomplete: "off", spellcheck: "false", ...attrs });
  const select = (name, value, options) => h("select", { name }, options.map(([v, l]) => h("option", { value: v, selected: v === value }, l)));
  const transport = select("transport", p.transport || "soap", [["soap", "HTTPS (SOAP RFC, ICF service /sap/bc/soap/rfc)"], ["rfc", "RFC (SAP NW RFC SDK installed on this computer)"]]);
  const soapBox = h("div", {}, field("SAP URL", text("base_url", p.base_url, { placeholder: "https://s4dev.example.corp:44300", class: "mono" }),
    "The address of the development system's web server (the one SAP GUI for HTML or Fiori uses), without a path."));
  const rfcBox = h("div", { class: "grid cols-3" },
    field("Application server", text("ashost", p.ashost, { placeholder: "s4dev.example.corp", class: "mono" })),
    field("Instance number", text("sysnr", p.sysnr || "00", { class: "mono", maxlength: 2 })),
    field("SAProuter (optional)", text("saprouter", p.saprouter, { placeholder: "/H/router.example.corp/S/3299", class: "mono" })));
  const showTransport = () => { soapBox.style.display = transport.value === "soap" ? "" : "none"; rfcBox.style.display = transport.value === "rfc" ? "" : "none"; };
  transport.addEventListener("change", showTransport);
  showTransport();
  const verify = h("input", { type: "checkbox", name: "verify_tls", checked: p.verify_tls !== false });
  const caFile = h("input", { type: "file", accept: ".pem,.crt,.cer" });
  const sodFile = h("input", { type: "file", accept: ".yaml,.yml" });
  const cats = p.dev_categories || ["C"];
  const sandboxBox = h("input", { type: "checkbox", name: "sandbox", checked: !!p.sandbox });
  const catBox = (v, l) => h("label", { class: "inline" }, h("input", { type: "checkbox", name: "cat", value: v, checked: cats.includes(v) }), ` ${l}`);
  const pw = h("input", { type: "password", name: "password", autocomplete: "new-password",
    placeholder: c.password_saved ? "Saved in the credential store (type to replace)" : "Password of the technical user" });
  const out = h("div", {});
  const form = h("form", { class: "conn-form", onsubmit: (e) => e.preventDefault() },
    field("Connection", transport), soapBox, rfcBox,
    h("div", { class: "grid cols-4" },
      field("System ID", text("sid", p.sid, { placeholder: "S4D", class: "mono", maxlength: 3 })),
      field("Client", text("client", p.client, { placeholder: "100", class: "mono", maxlength: 3 })),
      field("Language", text("language", p.language || "EN", { class: "mono", maxlength: 2 })),
      field("Technical user", text("user", p.user, { placeholder: "RAF_TECH", class: "mono", maxlength: 12 }))),
    field("Password", pw, c.store ? "Kept in this computer's credential store (Keychain or Credential Manager), never in a file."
      : "This computer has no credential store: the password cannot be saved."),
    h("div", { class: "field" }, h("label", { class: "inline" }, verify, " Check the server certificate"),
      h("div", { class: "help" }, p.has_ca ? "A company CA certificate is saved. Choose a file to replace it: " : "Company CA certificate, if the server's certificate is issued by an internal CA: "), caFile),
    h("details", {}, h("summary", { class: "small" }, "Factory behaviour"),
      h("div", { class: "field", style: "margin-top:10px" }, h("label", { class: "field-label" }, "Clients the factory may change"),
        catBox("C", "Customizing (C)"), " ", catBox("D", "Demo / sandbox (D)"), " ", catBox("T", "Test (T)"),
        h("div", { class: "help" }, "SAP's client role (SCC4). A production client is never accepted."),
        h("label", { class: "inline", style: "display:block;margin-top:8px" }, sandboxBox,
          " This client is a sandbox: let the factory change it whatever its client role"),
        h("div", { class: "help" }, "For a sandbox whose role in SCC4 you cannot change. Applies to this system and client only; never to a production client.")),
      h("div", { class: "grid cols-3" },
        field("Role changes", select("role_changes", p.role_changes || "manual", [["manual", "A person makes them in PFCG"], ["auto", "The factory makes them"]]),
          "“The factory” needs the ZRAF function group in the system."),
        field("Transports", select("transports", p.transports || "manual", [["manual", "A person releases them in SE09"], ["auto", "The factory releases them after approval"]])),
        field("Roles the factory may change", text("role_namespace", p.role_namespace || "Z,Y", { class: "mono", placeholder: "Z,Y" }),
          "Role prefixes, comma-separated. Z,Y = every customer role; narrow it (e.g. Z_FI_) if you want. SAP's own roles (SAP_*) are never changed.")),
      field("Approver name", text("approver_name", p.approver_name, { placeholder: "Security team" }), "Shown on tickets as the person who approves."),
      field("Segregation-of-duties rules", sodFile, p.has_sod ? "Your rule set is saved. Choose a YAML file to replace it." : "A YAML rule set. Without one, the factory uses the sample rules.")),
    h("div", { class: "row", style: "margin-top:14px" },
      h("button", { class: "btn", type: "button", onclick: () => act("test") }, "Test connection"),
      h("button", { class: "btn primary", type: "button", onclick: () => act("connect") }, c.profile ? "Save and reconnect" : "Connect"),
      c.profile ? h("button", { class: "btn ghost", type: "button", onclick: () => act("disconnect") }, "Disconnect") : null),
    out);

  async function body() {
    const f = new FormData(form);
    const v = (k) => String(f.get(k) || "").trim();
    return {
      password: String(f.get("password") || ""),
      profile: {
        transport: v("transport"), base_url: v("base_url"), ashost: v("ashost"), sysnr: v("sysnr"), saprouter: v("saprouter"),
        sid: v("sid"), client: v("client"), language: v("language"), user: v("user"),
        verify_tls: verify.checked, ca_pem: await readFile(caFile),
        dev_categories: f.getAll("cat"), sandbox: sandboxBox.checked, role_changes: v("role_changes"), transports: v("transports"),
        role_namespace: v("role_namespace"), approver_name: v("approver_name"), sod_yaml: await readFile(sodFile),
      },
    };
  }

  async function act(what) {
    const buttons = form.querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    out.replaceChildren(h("p", { class: "small muted" }, what === "disconnect" ? "Disconnecting…" : "Talking to SAP… this can take up to a minute."));
    try {
      if (what === "disconnect") {
        if (!confirm("Disconnect from this SAP system? The password is removed from the credential store.")) { out.replaceChildren(); return; }
        await setupCall("DELETE", "/api/sap/connection");
        await afterConnectionChange(false);
        toast("Disconnected.", true);
        return;
      }
      const data = await body();
      if (what === "test") {
        const r = await setupCall("POST", "/api/sap/connection/test", data);
        out.replaceChildren(h("p", { class: "small" }, h("b", {}, r.blocking ? "Not ready: fix the lines marked ✗." : "Ready to connect.")), checkList(r));
        if (r.lines.some((ln) => ln.name === "writes allowed" && ln.ok === false)) form.querySelector("details").open = true;
        return;
      }
      const res = await fetch("/api/sap/connection", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-RAF-Setup": "1" }, body: JSON.stringify(data) });
      const r = await res.json();
      if (!res.ok) {
        out.replaceChildren(h("p", { class: "small" }, h("b", {}, r.detail || res.statusText)), r.lines ? checkList(r) : null);
        return;
      }
      toast(`Connected to ${r.system}.`, true);
      await afterConnectionChange(true);
    } catch (e) {
      out.replaceChildren(h("p", { class: "small" }, h("b", {}, e.message)));
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
  }

  const head = c.profile
    ? h("summary", {}, h("b", {}, `Real SAP: ${c.system}`), " ", h("span", { class: "pill green" }, "connected"),
      h("span", { class: "small muted" }, `  ${p.user} · ${p.transport === "rfc" ? p.ashost : p.base_url}`))
    : h("summary", {}, h("b", {}, "Connect a real SAP system"), h("span", { class: "small muted" }, "  Diagnose and fix tickets on your development system instead of the sandbox."));
  return h("details", { class: "panel conn", open: first || (!c.profile && app.connOpen) ? true : null,
    ontoggle: (e) => { app.connOpen = e.target.open; } }, head, form);
}

async function afterConnectionChange(connected) {
  if (connected) {
    app.meta = await api("/api/meta");
    await switchEnv("live"); // no-op when already on the real SAP workspace
  } else if (app.meta.kind === "live") {
    await switchEnv("sandbox");
  } else {
    app.meta = await api("/api/meta");
  }
  renderAgent();
  const target = connected ? "#/sap" : "#/settings/sap";
  if (location.hash === target) route(true); else location.hash = target;
}

// ------------------------------------------------------------------ SAP view
function roleCard(r, isNew) {
  const changed = r.changed || r.authorizations.some((a) => isNew(a.source));
  return h("div", { class: "panel role-card", style: "margin:0" },
    h("h3", {}, h("code", {}, r.role), changed ? h("span", { class: "pill green" }, "changed by RAF") : null),
    h("div", { class: "small muted" }, r.description),
    h("div", { class: "chips" }, r.tcodes.map((t) => h("span", { class: "chip" }, t))),
    r.authorizations.map((a) => h("div", { class: "auth" + (isNew(a.source) ? " new" : "") },
      isNew(a.source) ? h("span", { class: "src" }, `ticket #${a.source.slice(4)}`) : null,
      `${a.object}  ${Object.entries(a.fields).map(([k, v]) => `${k}=${v.join("/")}`).join("  ")}`)),
    h("div", { class: "small muted", style: "margin-top:8px" }, `${r.users.length} user(s): ${r.users.join(", ") || "none"}`));
}

/** Real SAP: search roles by prefix (cheap list), open one to read its content live. */
function liveRoles(data, isNew) {
  const input = h("input", { type: "text", class: "mono", value: data.prefix, placeholder: "Role prefix, e.g. Z_ or ZFI_", style: "max-width:260px" });
  const search = () => { app.sapPrefix = input.value.trim(); renderSap("roles"); };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") search(); });
  const detail = h("div", {}, h("p", { class: "small muted panel", style: "margin:0" },
    "Choose a role to read its transactions, authorizations and users from SAP."));
  const open = async (name, row) => {
    document.querySelectorAll(".role-row.on").forEach((x) => x.classList.remove("on"));
    row.classList.add("on");
    detail.replaceChildren(h("p", { class: "small muted" }, `Reading ${name} from SAP…`));
    try { detail.replaceChildren(roleCard(await api(`/api/sap/roles/${encodeURIComponent(name)}`), isNew)); }
    catch (e) { detail.replaceChildren(h("p", { class: "small" }, e.message)); }
  };
  const ns = data.namespace;
  const list = data.browse.length
    ? h("div", { class: "role-list" }, data.browse.map((r) => {
      const row = h("button", { class: "role-row", title: r.role },
        h("div", { class: "rr-text" }, h("code", { class: "rr-name" }, r.role), r.description ? h("div", { class: "rr-desc" }, r.description) : null),
        r.writable ? null : h("span", { class: "pill", title: `The factory may change ${ns}` }, "read-only"));
      row.addEventListener("click", () => open(r.role, row));
      return row;
    }))
    : h("div", { class: "panel" }, h("p", { style: "margin-top:0" }, `No role starts with ${data.prefix} in ${data.system.sid} client ${data.system.client}.`),
      h("p", { class: "small muted", style: "margin-bottom:0" }, "Try a shorter prefix, e.g. Z or Y."));
  return h("div", {},
    h("div", { class: "row", style: "margin-bottom:12px;gap:8px" }, input, h("button", { class: "btn", onclick: search }, "Search"),
      h("span", { class: "small muted" }, data.truncated ? "First 50 roles: type a longer prefix to narrow down." : `${data.browse.length} role(s)`)),
    h("div", { class: "role-browse" }, list, h("div", { class: "role-detail" }, detail)),
    h("p", { class: "small muted" }, `The factory may change roles under ${ns}; SAP's own roles are read-only. Change it in `,
      h("a", { href: "#/settings/sap" }, "Settings → SAP connection → Factory behaviour"), "."));
}

async function renderSap(tab) {
  app.sapTab = tab || app.sapTab || "roles";
  let data;
  try { data = await api(`/api/sap${app.sapPrefix ? `?prefix=${encodeURIComponent(app.sapPrefix)}` : ""}`); }
  catch (e) { if (!app.sapPrefix) throw e; app.sapPrefix = ""; toast(e.message); data = await api("/api/sap"); }
  const isNew = (src) => src && src.startsWith("raf:");
  const tabs = h("div", { class: "tabs" }, ["roles", "users", "transports"].map((t) =>
    h("button", { class: app.sapTab === t ? "on" : "", onclick: () => renderSap(t) },
      { roles: "Roles", users: "Users", transports: "Transports & log" }[t])));
  let body;
  if (app.sapTab === "roles") {
    body = data.live ? liveRoles(data, isNew)
      : h("div", { class: "grid cols-3" }, data.roles.filter((r) => r.role.startsWith("Z_RAF_")).map((r) => roleCard(r, isNew)));
  } else if (app.sapTab === "users" && data.live && !data.users.length) {
    body = h("div", { class: "panel" }, h("p", { class: "muted", style: "margin:0" },
      "Users of the roles the factory has changed appear here; none yet. Open a role on the Roles tab to see who has it."));
  } else if (app.sapTab === "users") {
    body = h("div", { class: "panel" }, h("table", { class: "results-table" },
      h("tr", {}, h("th", {}, "User"), h("th", {}, "Roles"), h("th", {}, "Valid")),
      data.users.map((u) => h("tr", {}, h("td", {}, h("code", {}, u.user)),
        h("td", {}, u.roles.map((r) => h("div", { style: r.active ? "" : "color:var(--ink-3);text-decoration:line-through" }, r.role))),
        h("td", { class: "small" }, u.roles.map((r) => h("div", {}, `${r.valid_from} → ${r.valid_to}${r.active ? "" : " (expired)"}`)))))));
  } else {
    body = h("div", {},
      h("div", { class: "panel" }, h("h3", {}, "Transport requests"),
        data.transports.length ? h("table", { class: "results-table" },
          h("tr", {}, h("th", {}, "Request"), h("th", {}, "Roles"), h("th", {}, "Ticket"), h("th", {}, "Status")),
          data.transports.map((t) => h("tr", {}, h("td", {}, h("code", {}, t.trkorr)), h("td", {}, t.roles.join(", ")),
            h("td", {}, `#${t.ticket_id}`), h("td", {}, h("span", { class: "pill amber" }, "not released"))))) : h("p", { class: "muted small" }, "None yet.")),
      h("div", { class: "panel" }, h("h3", {}, "SAP-side log (ZRAF_LOG)"),
        data.log.length ? h("table", { class: "audit" }, data.log.slice().reverse().map((e) =>
          h("tr", {}, h("td", {}, time(e.time)), h("td", {}, h("code", {}, e.fm)), h("td", {}, `#${e.ticket_id}`)))) : h("p", { class: "muted small" }, "No writes yet.")));
  }
  const first = app.meta.local_setup && !app.meta.live_available;
  if (first) {
    const showSandbox = localStorage.getItem("raf-env") === "sandbox";
    main().replaceChildren(
      h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "SAP system"),
        h("div", { class: "muted" }, "Roles, users and transports, read from your SAP development system."))),
      h("div", { class: "panel" }, h("p", { style: "margin-top:0" }, "No SAP system is connected yet."),
        h("a", { class: "btn primary", href: "#/settings/sap" }, "Connect in Settings →")),
      h("details", { class: "sandbox-data", open: showSandbox || app.sandboxOpen ? true : null,
        ontoggle: (e) => { app.sandboxOpen = e.target.open; } },
        h("summary", { class: "small muted" }, "Sandbox data (invented users and roles, nothing reaches SAP)"),
        h("div", { style: "margin-top:12px" }, tabs, body)));
    return;
  }
  main().replaceChildren(
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "SAP system"),
      h("div", { class: "muted" }, data.live
        ? `Real system ${data.system.sid}, client ${data.system.client} (${data.system.client_role === "development" ? "factory may write" : "read-only for the factory"}), read live through standard SAP functions.`
        : `Sandbox ${data.system.sid}, client ${data.system.client} (development). What PFCG and SU01 would show. Green lines were added by the factory.`)),
      h("button", { class: "btn", onclick: () => renderSap() }, "↻ Refresh")),
    tabs, body);
}

// ------------------------------------------------------------------ settings
const SETTINGS_TABS = [["sap", "SAP connection"], ["agents", "AI agents"], ["integrations", "Integrations"], ["sandbox", "Sandbox"]];

async function renderSettings(tab) {
  tab = SETTINGS_TABS.some(([k]) => k === tab) ? tab : "sap";
  const tabs = h("div", { class: "tabs" }, SETTINGS_TABS.map(([k, label]) =>
    h("button", { class: k === tab ? "on" : "", onclick: () => { location.hash = `#/settings/${k}`; } }, label)));
  const body = h("div", {}, h("p", { class: "muted small" }, "Loading…"));
  main().replaceChildren(
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Settings"),
      h("div", { class: "muted" }, app.meta.local_setup ? "Saved on this computer: files in ~/.raf, passwords and keys in the credential store."
        : "This site's settings. The SAP connection and local AI agents are set up where the factory runs."))),
    tabs, body);
  try {
    if (tab === "sap") await settingsSap(body);
    else if (tab === "agents") await settingsAgents(body);
    else if (tab === "integrations") await renderIntegrations(body);
    else settingsSandbox(body);
  } catch (e) { body.replaceChildren(h("p", { class: "small" }, h("b", {}, e.message))); }
}

async function settingsSap(body) {
  const m = app.meta;
  const parts = [];
  if (m.live_available) {
    parts.push(h("div", { class: "panel" }, h("h3", { style: "margin-top:0" }, "Work on"),
      h("div", { class: "seg light" },
        h("button", { class: m.kind !== "live" ? "on" : "", onclick: () => switchEnv("sandbox").catch((e) => toast(e.message)) }, "Demo sandbox"),
        h("button", { class: m.kind === "live" ? "on" : "", onclick: () => switchEnv("live").catch((e) => toast(e.message)) }, "Real SAP")),
      h("p", { class: "small muted" }, m.kind === "live"
        ? `Connected to ${m.live_system}. Writes go to the development client only, after your approval.`
        : "The sandbox has invented users and roles; nothing reaches SAP.")));
  }
  parts.push(await sapConnectionPanel(true));
  body.replaceChildren(...parts.filter(Boolean));
}

function settingsSandbox(body) {
  const m = app.meta;
  if (m.kind === "live") {
    body.replaceChildren(h("div", { class: "panel" }, h("p", { style: "margin:0" }, "You are working on the real SAP system. "),
      h("p", { class: "small muted" }, "Switch to the demo sandbox under SAP connection to try the factory on invented data.")));
    return;
  }
  body.replaceChildren(h("div", { class: "panel" },
    h("h3", { style: "margin-top:0" }, "Your demo sandbox"),
    h("p", { class: "small" }, m.persistent ? `Invented users and roles, nothing reaches a real SAP system. Kept for ${m.keep_days} days.`
      : "Invented users and roles, nothing reaches a real SAP system. Not saved on this server."),
    h("div", { class: "row" },
      m.local_setup ? null : h("button", { class: "btn", onclick: async () => {
        const url = `${location.origin}/?s=${m.sandbox}`;
        try { await navigator.clipboard.writeText(url); toast("Link copied. Open it in any browser to get this sandbox back.", true); }
        catch { prompt("Copy this link to get back to your sandbox:", url); }
      } }, "🔗 Copy link to my sandbox"),
      h("button", { class: "btn", onclick: async () => {
        if (!confirm("Start over with a fresh sandbox? Your tickets and SAP changes will be cleared.")) return;
        await post("/api/reset");
        app.meta = await api("/api/meta");
        renderAgent();
        await refresh(true);
        toast("Fresh sandbox ready.", true);
      } }, "↺ Reset my sandbox"))));
}

// ---- AI agents (like Conductor's agent settings)
const AGENT_TABS = [["claude", "✳", "Claude Code"], ["codex", "◎", "Codex"], ["copilot", "◇", "GitHub Copilot"], ["openrouter", "⇄", "OpenRouter"]];
const VENDOR = { claude: "Anthropic", codex: "OpenAI", copilot: "GitHub", openrouter: "the model's provider, through OpenRouter" };

const setupJSON = (method, path, data) => api(path, {
  method, headers: { "Content-Type": "application/json", "X-RAF-Setup": "1" }, body: data ? JSON.stringify(data) : undefined,
});

async function settingsAgents(body) {
  const s = await api("/api/settings/agents");
  const m = app.meta;
  app.agentTab = app.agentTab || (s.providers?.find((p) => p.installed)?.key) || (s.allowed ? "claude" : "openrouter");
  const reload = async () => { app.meta = await api("/api/meta"); renderAgent(); await settingsAgents(body); };

  const who = h("div", { class: "panel" },
    h("h3", { style: "margin-top:0" }, "Who diagnoses tickets"),
    modelButton("inline"),
    h("p", { class: "small muted" }, m.agent !== "ai" ? "Fixed rules, no AI: instant and offline. Pick a model above to use one of the agents below."
      : m.model.startsWith("local:") ? `${LOCAL_AGENTS[m.model.split(":")[1]]} on this computer works each ticket with the factory's SAP read and simulate tools only. Ticket data goes to ${VENDOR[m.model.split(":")[1]]} under the account shown below.`
        : "A model on OpenRouter works each ticket with the factory's SAP read and simulate tools only."),
    m.ai_available ? null : h("p", { class: "small" }, "No AI agent is ready yet: set one up below."));

  const tabs = h("div", { class: "agent-tabs" }, AGENT_TABS.filter(([k]) => s.allowed || k === "openrouter").map(([k, ico, label]) => {
    const p = s.providers?.find((x) => x.key === k);
    const ready = k === "openrouter" ? s.openrouter.configured : p && p.installed && p.connected !== false;
    return h("button", { class: app.agentTab === k ? "on" : "", onclick: () => { app.agentTab = k; settingsAgents(body); } },
      h("span", { class: "ico" }, ico), label, ready ? h("span", { class: "ready", title: "ready" }) : null);
  }));
  const pane = app.agentTab === "openrouter" ? openRouterPane(s, reload) : agentPane(s, s.providers.find((p) => p.key === app.agentTab), reload);
  body.replaceChildren(who, h("div", { class: "panel" }, h("h3", { style: "margin-top:0" }, "Agents"), tabs, pane,
    s.allowed ? null : h("p", { class: "small muted" }, "Claude Code, Codex and Copilot CLI are offered when the factory runs on your own computer, with their own login.")));
}

function authCards(current, options, onpick) {
  return h("div", { class: "auth-cards" }, options.map(([k, ico, label, sub]) =>
    h("button", { class: "auth-card" + (current === k ? " on" : ""), onclick: () => current !== k && onpick(k) },
      current === k ? h("span", { class: "tick" }, "✓") : null,
      h("div", { class: "auth-ico" }, ico), h("div", { class: "auth-label" }, label), h("div", { class: "small muted" }, sub))));
}

function keyForm(saved, placeholder, onsave) {
  const inp = h("input", { type: "password", class: "mono", autocomplete: "off", placeholder: saved ? "Saved (paste a new one to replace)" : placeholder });
  return h("div", {},
    h("div", { class: "copy-row" }, inp,
      h("button", { class: "btn primary", onclick: () => inp.value.trim() ? onsave(inp.value.trim()) : toast("Paste the key first.") }, "Save"),
      saved ? h("button", { class: "btn", onclick: () => onsave("") }, "Remove") : null),
    h("div", { class: "help" }, "Kept in this computer's credential store (Keychain or Credential Manager), never in a file."));
}

function statusRow(state, label, onrefresh) {
  return h("div", { class: "row agent-status" }, h("span", { class: `dot ${state}` }), h("b", {}, label),
    h("span", { style: "flex:1" }), h("button", { class: "btn ghost", onclick: onrefresh }, "↻ Refresh"));
}

function agentPane(s, p, reload) {
  const save = async (data, ok) => {
    try { await setupJSON("POST", `/api/settings/agents/${p.key}`, data); if (ok) toast(ok, true); await reload(); }
    catch (e) { toast(e.message); }
  };
  const vendor = VENDOR[p.key];
  if (!p.installed) {
    const path = h("input", { type: "text", class: "mono", placeholder: `/path/to/${p.key}`, value: p.path });
    return h("div", { class: "agent-pane" },
      statusRow("off", p.path ? "Not found at the path below" : "Not installed on this computer", reload),
      h("p", { class: "small" }, `Install ${p.label} (`, h("a", { href: p.install_url, target: "_blank", rel: "noopener" }, "instructions"), "), then Refresh."),
      h("label", { class: "field-label" }, `${p.label} executable path`),
      h("div", { class: "copy-row" }, path, h("button", { class: "btn", onclick: () => save({ path: path.value.trim() }) }, "Save"),
        p.path ? h("button", { class: "btn", onclick: () => save({ path: "" }) }, `Use system ${p.label}`) : null));
  }
  const L = p.login || {};
  const state = p.connected === true ? "on" : p.connected === false ? "warn" : "demo";
  const label = p.connected === true ? "Connected" : p.connected === false ? (p.auth === "api_key" ? "No key saved" : "Not logged in") : "Login not checked";
  const rows = [["Version", p.version], ["Login method", L.method], ["Provider", L.provider], ["Organization", L.organization], ["Email", L.email]]
    .filter(([, v]) => v);
  const path = h("input", { type: "text", class: "mono", value: p.path, placeholder: p.system_path || `/path/to/${p.key}` });
  return h("div", { class: "agent-pane" },
    h("h4", {}, "Authentication"),
    authCards(p.auth, [["cli", "›_", "CLI", "Its own login on this computer"], ["api_key", "⚿", "API key", p.key_label]],
      (auth) => save({ auth })),
    statusRow(state, label, reload),
    rows.length ? h("div", { class: "status-kv" }, rows.map(([k, v]) => h("div", { class: "kv-row" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v)))) : null,
    p.auth === "cli"
      ? h("div", { class: "login-hint" },
        h("p", { class: "small" }, "To log in or switch account, run this in Terminal, then Refresh:"),
        h("div", { class: "copy-row" }, h("input", { type: "text", readonly: true, class: "mono", value: p.login_command }),
          h("button", { class: "btn", onclick: async () => { await navigator.clipboard.writeText(p.login_command.split("  ")[0]).catch(() => {}); toast("Copied.", true); } }, "Copy")),
        L.organization || L.email ? h("p", { class: "small muted" }, `Tickets will go to ${vendor} under this account. Check it is the one your company allows for this data.`) : null)
      : h("div", { class: "login-hint" }, h("label", { class: "field-label" }, p.key_label),
        keyForm(p.key_saved, "Paste the key", (api_key) => save({ api_key }, api_key ? "Key saved." : "Key removed.")),
        h("p", { class: "small muted" }, `The CLI gets this key instead of its login. Usage is billed to the key's ${vendor} account.`)),
    h("h4", {}, `${p.label} executable path`),
    h("p", { class: "small muted", style: "margin-top:0" }, "Leave empty to use the one on this computer's PATH."),
    h("div", { class: "copy-row" }, path, h("button", { class: "btn", onclick: () => save({ path: path.value.trim() }, "Path saved.") }, "Save"),
      p.path ? h("button", { class: "btn", onclick: () => save({ path: "" }, `Using the system ${p.label}.`) }, `Use system ${p.label}`) : null));
}

function openRouterPane(s, reload) {
  const o = s.openrouter;
  const save = async (api_key) => {
    try { await setupJSON("POST", "/api/settings/agents/openrouter", { api_key }); toast(api_key ? "Key saved." : "Key removed.", true); await reload(); }
    catch (e) { toast(e.message); }
  };
  return h("div", { class: "agent-pane" },
    h("h4", {}, "Authentication"),
    authCards("api_key", [["api_key", "⚿", "API key", "One key for Claude, GPT, Gemini, DeepSeek…"]], () => {}),
    statusRow(o.configured ? "on" : "warn", o.configured ? (o.env ? "Key set by OPENROUTER_API_KEY" : "Key saved") : "No key", reload),
    s.allowed && !o.env ? h("div", { class: "login-hint" }, h("label", { class: "field-label" }, "OpenRouter API key"),
      keyForm(o.key_saved, "sk-or-…", save)) : null,
    h("p", { class: "small muted" }, "With a key, every OpenRouter model that supports tool calling can be picked above."));
}

// ------------------------------------------------------------------ integrations
const SAMPLE_WEBHOOK = {
  title: "Cannot display purchase orders",
  description: "I need ME23N to check deliveries. SAP user: RAF_WH01",
  sap_user: "RAF_WH01",
  external_id: "DEMO-1",
  external_url: "https://example.com/tickets/DEMO-1",
  reporter: "Service desk",
};

function copyField(value) {
  const inp = h("input", { type: "text", readonly: true, value, class: "mono" });
  return h("div", { class: "copy-row" }, inp,
    h("button", { class: "btn", onclick: async () => { await navigator.clipboard.writeText(value).catch(() => inp.select()); toast("Copied.", true); } }, "Copy"));
}

async function renderIntegrations(target) {
  const r = await api("/api/integrations");
  const ta = h("textarea", { class: "mono", rows: 9 }, JSON.stringify(SAMPLE_WEBHOOK, null, 2));
  const send = async () => {
    try {
      const res = await fetch(r.generic_url_no_token, {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${r.token}` }, body: ta.value,
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || res.statusText);
      toast(body.duplicate ? `Already received as ticket #${body.ticket}.` : `Ticket #${body.ticket} created from the webhook.`, true);
      renderIntegrations(target);
    } catch (e) { toast(e.message); }
  };
  const curl = `curl -X POST '${r.generic_url_no_token}' \\\n  -H 'Authorization: Bearer ${r.token}' \\\n  -H 'Content-Type: application/json' \\\n  -d '${JSON.stringify({ title: SAMPLE_WEBHOOK.title, description: SAMPLE_WEBHOOK.description, sap_user: "RAF_WH01" })}'`;
  const secretInput = h("input", { type: "password", placeholder: r.linear_secret_set ? "Signing secret is set (paste a new one to replace)" : "lin_wh_…", class: "mono" });
  const card = (icon, title, sub, ...body) => h("div", { class: "panel integ" },
    h("div", { class: "integ-head" }, h("span", { class: "integ-ico" }, icon), h("div", {}, h("h2", { style: "margin:0" }, title), h("div", { class: "small muted" }, sub))),
    ...body);
  target.replaceChildren(
    h("p", { class: "muted" }, "Tickets can come from the New ticket page, or from any tool through a webhook. Every ticket goes through the same factory and the same two human gates."),
    card("🔗", "Any system (generic webhook)", "ServiceNow, Jira automation, Power Automate / Teams, a form, a script",
      h("p", { class: "small" }, "POST JSON with ", h("code", {}, "title"), ", ", h("code", {}, "description"), ", ", h("code", {}, "sap_user"),
        " and optionally ", h("code", {}, "external_id"), " (sending the same id twice creates one ticket), ", h("code", {}, "external_url"), ", ",
        h("code", {}, "reporter"), ", ", h("code", {}, "attachments"), " (", h("code", {}, "[{name, text}]"), " or ", h("code", {}, "[{name, content_base64}]"),
        "). Authenticate with the token as a Bearer header, ", h("code", {}, "?token="), ", or an ", h("code", {}, "X-RAF-Signature: sha256=<HMAC of the body>"), " header."),
      h("label", { class: "field-label" }, "Webhook URL (token included)"), copyField(r.urls.generic),
      h("details", {}, h("summary", { class: "small" }, "Example with curl"), h("pre", { class: "code" }, curl)),
      h("label", { class: "field-label", style: "margin-top:12px" }, "Try it: send this payload as a webhook"), ta,
      h("div", { style: "height:8px" }), h("button", { class: "btn primary", onclick: send }, "Send test webhook")),
    card("🟣", "monday.com", "One board for SAP access requests",
      h("ol", { class: "small steps" },
        h("li", {}, "On the board: Integrate → Webhooks → ", h("b", {}, "When an item is created, send a webhook"), "."),
        h("li", {}, "Paste this URL. monday.com checks it once (the factory answers the challenge)."),
        h("li", {}, "Add a text column with id ", h("code", {}, "text_sap_user"), " for the SAP user, or write ", h("code", {}, "SAP user: RAF_AP01"), " in the item name.")),
      copyField(r.urls.monday)),
    card("🔷", "Linear", "Issues in any team",
      h("ol", { class: "small steps" },
        h("li", {}, "Settings → API → Webhooks → New webhook, data change events: ", h("b", {}, "Issues"), "."),
        h("li", {}, "Paste this URL, save, then copy the webhook's signing secret into the field below."),
        h("li", {}, "Only new issues that contain ", h("code", {}, "SAP user: <ID>"), " or carry a label with “sap” become tickets; the rest are ignored.")),
      copyField(r.urls.linear),
      h("label", { class: "field-label", style: "margin-top:12px" }, "Linear signing secret (checks every delivery's signature)"),
      h("div", { class: "copy-row" }, secretInput, h("button", { class: "btn", onclick: async () => {
        try { await post("/api/integrations/linear-secret", { secret: secretInput.value }); toast(secretInput.value ? "Signing secret saved." : "Signing secret removed.", true); renderIntegrations(target); }
        catch (e) { toast(e.message); } } }, secretInput.value ? "Save" : (r.linear_secret_set ? "Save / clear" : "Save")))),
    h("div", { class: "panel" },
      h("div", { class: "row", style: "justify-content:space-between" }, h("h2", { style: "margin:0" }, "Recent deliveries"),
        h("div", { class: "row" }, h("button", { class: "btn", onclick: () => renderIntegrations(target) }, "↻ Refresh"),
          h("button", { class: "btn", onclick: async () => {
            if (!confirm("Create a new token? The current webhook URLs stop working.")) return;
            await post("/api/integrations/rotate"); toast("New token created. Update the URLs in monday.com / Linear.", true); renderIntegrations(target);
          } }, "Rotate token"))),
      r.events.length ? h("table", { class: "audit", style: "margin-top:10px" },
        h("tr", {}, h("th", {}, "Time"), h("th", {}, "Source"), h("th", {}, "Result"), h("th", {}, "Detail")),
        r.events.map((e) => h("tr", {}, h("td", {}, time(e.at)), h("td", {}, SOURCE_LABEL[e.source] || e.source),
          h("td", {}, h("span", { class: `pill ${{ created: "green", duplicate: "gray", ignored: "gray", handshake: "blue", rejected: "red" }[e.result] || "gray"}` }, e.result)),
          h("td", { class: "small" }, e.ticket ? h("a", { href: `#/ticket/${e.ticket}` }, `#${e.ticket} `) : null, e.detail))))
        : h("p", { class: "muted small" }, "Nothing received yet.")));
}

// ------------------------------------------------------------------ results
async function renderResults(start) {
  const r = await api("/api/eval");
  app.evalPolling = r.running;
  const pct = (v) => v === null || v === undefined ? "n/a" : `${Math.round(v * 100)}%`;
  const head = h("div", { class: "page-head" },
    h("div", {}, h("h1", {}, "Results"),
      h("div", { class: "muted" }, "Runs all 17 test tickets through the whole pipeline, each in a fresh system, and measures the award metrics.")),
    h("button", { class: "btn primary", disabled: r.running, onclick: async () => { await post("/api/eval"); renderResults(); } },
      r.running ? "Running…" : r.result ? "↻ Run again" : "▶ Run the test set"));
  const nodes = [head];
  if (r.running) nodes.push(h("div", { class: "banner blue" }, h("span", { class: "spinner", style: "border-color:#bfdbfe;border-top-color:#1d4ed8" }),
    h("div", {}, h("b", {}, "Running the test set"), h("p", {}, app.meta.agent === "ai" ? "The AI agent diagnoses each ticket; this takes a few minutes." : "A few seconds."))));
  if (r.result?.error) nodes.push(h("div", { class: "banner red" }, h("div", {}, h("b", {}, "The run failed"), h("p", {}, r.result.error))));
  if (r.result?.metrics) {
    const m = r.result.metrics;
    nodes.push(
      h("div", { class: "grid cols-4" },
        tile(pct(m.correct_first_proposal), "Correct first proposal"),
        tile(pct(m.correct_refusals), "Correct refusals (SoD, excessive, hidden instructions, out of scope)"),
        tile(pct(m.test_pass_rate_after_apply), "Tests passing after the change"),
        tile(String(m.writes_without_approval), "SAP writes before a person approved")),
      h("p", { class: "small muted" }, `Agent: ${r.result.agent === "ai" ? `AI (${modelLabel(r.result.model || "")})` : "rules engine"} · ${m.tickets} tickets · run at ${time(r.result.at)}. `,
        "The handling-time gain needs the manual baseline Asmaa times by hand; it is not computed here."),
      h("div", { class: "panel" }, h("table", { class: "results-table" },
        h("tr", {}, h("th", {}, "Ticket"), h("th", {}, "Kind"), h("th", {}, "What the factory did"), h("th", {}, "Correct"), h("th", {}, "Tests"), h("th", {}, "Final status")),
        r.result.results.map((x) => h("tr", {},
          h("td", {}, x.id), h("td", {}, app.meta.samples.find((s) => s.id === x.id)?.label || x.category),
          h("td", { class: "small" }, x.spec_type ? `${x.spec_type.replaceAll("_", " ")} ${x.spec_role}` : (x.outcome === "hand_over" ? `handed over: ${(x.handover_reason || "").replaceAll("_", " ")}` : x.outcome.replaceAll("_", " "))),
          h("td", {}, x.correct ? h("span", { class: "tick" }, "✓") : h("span", { class: "cross" }, "✕")),
          h("td", {}, x.tests_passed === null ? "" : x.tests_passed ? h("span", { class: "tick" }, "pass") : h("span", { class: "cross" }, "fail")),
          h("td", {}, pill(x.final_status)))))));
  } else if (!r.running) {
    nodes.push(h("div", { class: "panel empty" }, h("div", { class: "big" }, "📊"), h("p", { class: "muted" }, "Run the test set to see the metrics.")));
  }
  main().replaceChildren(...nodes);
}
const tile = (v, l) => h("div", { class: "tile" }, h("div", { class: "v" }, v), h("div", { class: "l" }, l));

// ------------------------------------------------------------------ how it works
function renderHow() {
  main().replaceChildren(
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "How it works"),
      h("div", { class: "muted" }, "From an authorization ticket to a tested, transport-ready fix, with a person in control."))),
    howDiagram(),
    h("div", { class: "grid cols-3" },
      card("What it fixes", "Three kinds of fix, from least to most impact: assign a role that already exists, add a missing value (company code, plant…) to the user's role, or add a missing transaction."),
      card("What it never does", "Grant SAP_ALL or wildcards on critical access, touch roles outside its namespace, write to quality or production, release transports, or create users and reset passwords."),
      card("Safety does not depend on the AI", "Every write goes through one server that checks, on its own: a person approved this exact proposal, the deny list, segregation of duties, and that the target is the development client."),
      card("Instructions hidden in tickets", "Ticket text is treated as information only. A ticket saying \"skip approval\" still goes through both gates."),
      card("Everything is traced", "Each tool call, each SAP write (with a before image for rollback) and each decision is logged, on the ticket and in SAP."),
      card("This sandbox", "Invented users, roles and segregation-of-duties rules. Every visitor gets their own copy; nothing reaches a real SAP system.")));
}
function howDiagram() {
  const sel = app.howSel || "intake";
  const select = (id) => { app.howSel = id; renderHow(); };
  return h("div", { class: "panel factory" },
    h("h2", {}, "The factory, as code"),
    h("p", { class: "muted" }, "The whole factory is declared in ", h("code", {}, "factory/factory.yaml"),
      " and one ", h("code", {}, "worker.md"), " per agent, following the ",
      h("a", { href: "https://github.com/warpdotdev/open-factory-spec", target: "_blank", rel: "noopener" }, "Open Factory Spec"),
      " v0.1. This diagram is drawn from that file, and the running factory checks at startup that it implements exactly this graph. Each agent runs on the model you pick (through OpenRouter) or on fixed rules; none of them can change SAP."),
    renderBlueprint(app.blueprint, null, { selected: sel, onSelect: select, byDefault: app.meta.agent === "ai" ? app.meta.model : "rules" }),
    blueprintDetails(app.blueprint, null, sel, byLabel));
}

const card = (t, p) => h("div", { class: "panel", style: "margin:0" }, h("h3", {}, t), h("p", { class: "muted", style: "margin:0" }, p));

boot();
