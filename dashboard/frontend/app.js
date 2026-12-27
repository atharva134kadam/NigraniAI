/* Compliance Dashboard shell: login, navigation, theme, and the main dashboard
   (dashboard.js). Log Telemetry lives in telemetry.js, the other sections in
   consent.js, retention.js and breach.js. */
const CFG = window.COMPLIANCE_CONFIG || {};
const DASH_URL = (CFG.DASHBOARD_URL || "").replace(/\/$/, "");
const DASH_KEY = CFG.DASHBOARD_ANON_KEY || "";
const DB_SCHEMA = CFG.DB_SCHEMA || "guardrail";

// Where the log tables are read from. The service says so in /api/health: "log_tables" lists the ones it answers
// from ClickHouse (consent_service/log_store.py): activity_logs with LOG_STORE=clickhouse, and database_logs too
// for a client whose logs go to the log service. The pages send the same queries either way. Every other table,
// and a log table not in the list, is read from Supabase.
const LogStore = (() => {
  const base = (CFG.CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  let health = null;
  const load = () => health || (health = fetch(`${base}/api/health`).then((r) => r.json())
    .then((j) => ({ store: j.log_store || "supabase", tables: j.log_tables || (j.log_store === "clickhouse" ? ["activity_logs"] : []) }))
    .catch(() => { health = null; return { store: "supabase", tables: [] }; }));
  const which = async () => (await load()).store;
  async function url(table) {
    return (await load()).tables.includes(table) ? new URL(`${base}/api/logs/${table}`) : new URL(`${DASH_URL}/rest/v1/${table}`);
  }
  return { url, which };
})();

// Data requests carry the signed-in user's JWT; the "signed-in read" RLS
// policies on guardrail decide what it can see (anon key alone sees nothing).
let session = null, currentView = "dashboard", firstShow = true;
// Effective permissions from consent_service (/api/me): {email, root, allowed: [actions]}. Deny by default.
let ME = null;
const can = (action) => !!ME && (ME.root || ME.allowed.includes(action));
// The action each section needs before it appears in the navigation.
const VIEW_ACTION = { dashboard: "dashboard:View", telemetry: "telemetry:ReadLogs", consent: "consent:ReadFindings", retention: "retention:ReadSchedule", breach: "breach:ReadSignals", anomaly: "breach:ReadSignals", ai: "ai:Ask", iam: null, usage: null, readiness: null, evidence: null, datamap: "datamap:Read", account: null, setup: "setup:Read" };
const canUsage = () => can("usage:ViewOwnUsage") || can("usage:ViewAllUsage");

// Client profile (from /api/client): {name, industry, template, principal_label}
let CLIENT = null;
async function loadClient() {
  try {
    const base = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
    const r = await fetch(`${base}/api/client`, { headers: { Authorization: `Bearer ${session?.access_token || ""}` },
                                                  signal: AbortSignal.timeout(3000) });   // a slow server never holds the page
    if (r.ok) CLIENT = await r.json();
  } catch {}
  CLIENT ||= { name: "NigraniAI", principal_label: { singular: "Customer", plural: "Customers" } };
}
function term(form, opts = {}) { // "singular" | "plural"
  const w = CLIENT?.principal_label?.[form] || (form === "singular" ? "Customer" : "Customers");
  return opts.lower ? w.toLowerCase() : w;
}
// Words in the page's own HTML that name the client's people (<span data-term="plural">, "singular-lower", …).
function applyTerms() {
  document.querySelectorAll("[data-term]").forEach((el) => {
    const [form, lower] = el.dataset.term.split("-");
    el.textContent = term(form, { lower: lower === "lower" });
  });
}
// Shared with the page modules (Breach, Consent, Retention) so they use the client's own words.
window.Term = term;
window.getClient = () => CLIENT;
// The DPDP baseline (/api/dpdp-baseline): what the law fixes in each rule set. Consent, Retention, Breach and
// Anomaly lock those items: they stay on, keep their legal reference, and can be made stricter but not weaker.
// The server enforces the same limits on every save.
const Baseline = (() => {
  const base = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  let data = null, pending = null;
  function load() {
    if (data) return Promise.resolve(data);
    return pending || (pending = fetch(`${base}/api/dpdp-baseline`, { headers: { Authorization: `Bearer ${session?.access_token || ""}` } })
      .then((r) => (r.ok ? r.json() : null)).then((d) => { data = d; pending = null; return d; }).catch(() => { pending = null; return null; }));
  }
  // `then` re-renders the caller once the baseline arrives (the first render may run before it).
  const get = (then) => { if (!data && then) load().then((d) => d && then()); return data; };
  const tag = (ref) => `<span class="dpdp-lock" title="Fixed by law${ref ? `: ${esc(ref)}` : ""}. It can be made stricter, not weaker."><svg class="i"><use href="#i-lock"/></svg>DPDP baseline</span>`;
  const note = (text) => `<p class="dpdp-note"><svg class="i"><use href="#i-lock"/></svg><span>${text}</span></p>`;
  const SEV = ["low", "medium", "high", "critical"];
  const sevAllowed = (s, min) => !min || SEV.indexOf(s) >= SEV.indexOf(min);
  return { load, get, tag, note, sevAllowed };
})();
function applyAccess() {
  document.querySelectorAll("#nav [data-view]").forEach((b) => {
    const v = b.dataset.view;
    b.hidden = v === "iam" ? !(can("iam:ListUsers") || can("iam:ListPolicies"))
      : v === "usage" ? !canUsage()
      : v === "readiness" ? !(can("readiness:Read") || can("readiness:Run"))
      : v === "evidence" ? !(can("readiness:Read") || can("readiness:VerifyIntegrity") || can("readiness:ExportEvidence"))
      : v === "setup" ? !(CLIENT?.setup_required ? can("setup:Read") : ME?.root)   // first run: Setup; once set up: Edit setup (root only)
      : !!VIEW_ACTION[v] && !can(VIEW_ACTION[v]);
  });
  const sb = document.querySelector('#nav [data-view="setup"]');
  if (sb) { const t = CLIENT && !CLIENT.setup_required ? "Edit setup" : "Setup"; sb.querySelector("span").textContent = t; sb.setAttribute("aria-label", t); }
  // body.deny-<service>-<Action> for every action not allowed; style.css hides the matching controls.
  const cls = [...document.body.classList].filter((c) => !c.startsWith("deny-"));
  document.body.className = cls.join(" ");
  if (ME && !ME.root) for (const a of ME.catalog || []) if (!ME.allowed.includes(a)) document.body.classList.add(`deny-${a.replace(":", "-")}`);
  if (ME && VIEW_ACTION[currentView] && !can(VIEW_ACTION[currentView])) show(firstAllowed());
  if (ME && currentView === "usage" && !canUsage()) show(firstAllowed());
  billingBanner();
  if ($("wsName")) $("wsName").textContent = CLIENT?.name || ME?.client?.name || "";
  if (ME && currentView === "datamap") DataMap.access();
  if (ME && currentView === "evidence") Evidence.access();
  if (ME && typeof Dashboard !== "undefined") Dashboard.access();
}
const firstAllowed = () => Object.keys(VIEW_ACTION).find((v) => VIEW_ACTION[v] && can(VIEW_ACTION[v])) || "account";
const $ = (id) => document.getElementById(id);

/* ---------- REST ---------- */
// fetch with the user's token; on 401 (expired JWT) refresh once and retry.
async function authedFetch(url, opts = {}) {
  const go = () => fetch(url, { ...opts, headers: { ...opts.headers, apikey: DASH_KEY, Authorization: `Bearer ${session?.access_token || DASH_KEY}` } });
  let r = await go();
  if (r.status === 401 && session?.refresh_token) {
    try { await refreshSession(); r = await go(); } catch { signOut(); }
  }
  return r;
}
async function rest(path, params = {}) {
  const u = new URL(`${DASH_URL}/rest/v1${path}`);
  Object.entries(params).forEach(([k, v]) => { if (v !== "" && v != null) u.searchParams.set(k, v); });
  const r = await authedFetch(u, { headers: { "Accept-Profile": DB_SCHEMA } });
  if (!r.ok) throw new Error(`${path} → ${r.status}`);
  return r.json();
}

/* ---------- Theme ---------- */
// The sidebar buttons ([data-theme-set]) are bound here; the account menu's Light / Dark / Auto
// ([data-theme-pref]) is handled by account.js, which turns Auto into light or dark.
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("theme", t); } catch {}
  document.querySelectorAll("[data-theme-set]").forEach((b) => {
    const on = b.dataset.themeSet === t;
    b.classList.toggle("on", on); b.setAttribute("aria-checked", on);
  });
}
document.querySelectorAll("[data-theme-set]").forEach((b) => (b.onclick = () => setTheme(b.dataset.themeSet)));
setTheme(document.documentElement.dataset.theme || "light");

/* ---------- Auth (Supabase GoTrue) ---------- */
const LS_KEY = "comp_session";
const loadStored = () => { try { return JSON.parse(localStorage.getItem(LS_KEY)); } catch { return null; } };
const store = (s) => { try { s ? localStorage.setItem(LS_KEY, JSON.stringify(s)) : localStorage.removeItem(LS_KEY); } catch {} };

async function auth(path, body) {
  const r = await fetch(`${DASH_URL}/auth/v1${path}`, {
    method: "POST", headers: { apikey: DASH_KEY, "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.msg || d.error_description || d.error || `Request failed (${r.status})`);
  return d;
}
const withExpiry = (d) => ({ ...d, expires_at: d.expires_at || Math.floor(Date.now() / 1000) + (d.expires_in || 3600) });

let refreshTimer, refreshing = null;
// One in-flight refresh shared by the timer and any 401 retries.
function refreshSession() {
  refreshing ||= auth("/token?grant_type=refresh_token", { refresh_token: session.refresh_token })
    .then((d) => signedIn(withExpiry(d), true))
    .finally(() => (refreshing = null));
  return refreshing;
}
function scheduleRefresh(s) {
  clearTimeout(refreshTimer);
  const ms = Math.max(30, s.expires_at - Math.floor(Date.now() / 1000) - 120) * 1000;
  refreshTimer = setTimeout(() => refreshSession().catch(signOut), ms);
}

async function restoreSession() {
  const s = loadStored();
  if (!s?.access_token) return false;
  try {
    if (s.expires_at && s.expires_at - Date.now() / 1000 > 60) {
      const r = await fetch(`${DASH_URL}/auth/v1/user`, { headers: { apikey: DASH_KEY, Authorization: `Bearer ${s.access_token}` } });
      if (r.ok) { signedIn({ ...s, user: await r.json() }); return true; }
    }
    if (s.refresh_token) { signedIn(withExpiry(await auth("/token?grant_type=refresh_token", { refresh_token: s.refresh_token }))); return true; }
  } catch {}
  store(null);
  return false;
}

$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const btn = $("loginBtn"), err = $("loginErr");
  const email = $("email").value.trim(), password = $("password").value;
  err.textContent = "";
  if (!email || !password) { err.textContent = "Enter your email and password."; return; }
  btn.disabled = true; btn.classList.add("loading"); btn.textContent = "Signing in…";
  try {
    signedIn(withExpiry(await auth("/token?grant_type=password", { email, password })));
  } catch (ex) {
    err.textContent = /invalid/i.test(ex.message) ? "Incorrect email or password." : ex.message;
    $("password").select();
  } finally { btn.disabled = false; btn.classList.remove("loading"); btn.textContent = "Sign in"; }
};
$("pwToggle").onclick = () => {
  const p = $("password"), show = p.type === "password";
  p.type = show ? "text" : "password";
  $("pwToggle").setAttribute("aria-label", show ? "Hide password" : "Show password");
  $("pwToggle").classList.toggle("on", show);
};

async function signedIn(s, silent = false) {
  session = s; store(s); scheduleRefresh(s);
  if (silent) return;
  document.activeElement?.blur?.(); // close any browser autofill popup on the login form
  $("loginView").hidden = true; $("appView").hidden = false;
  // Load client profile (for dynamic labels) — wait for it before first draw
  await loadClient();
  applyTerms();
  // Profile, role and saved preferences (theme, start page, live updates).
  const start = Account.init();
  // First run: no client is set up yet, so only the Setup wizard works (the server refuses everything else).
  document.body.classList.toggle("setup-mode", !!CLIENT?.setup_required);
  if (CLIENT?.setup_required) { show("setup", { replace: true }); firstShow = false; return; }
  await PagePlan.load();   // which pages work for this client (contract C7); every page is full if it can't be read
  const linked = location.hash.slice(1); // a refresh or a bookmarked #view opens that view
  let target = firstShow ? (TITLES[linked] && linked !== "account" ? linked : TITLES[start] ? start : currentView) : currentView;
  if (VIEW_ACTION[target] && ME && !can(VIEW_ACTION[target])) target = firstAllowed();
  show(target, { replace: true });
  firstShow = false;
}
async function signOut() {
  clearTimeout(refreshTimer);
  try { if (session?.access_token) await fetch(`${DASH_URL}/auth/v1/logout`, { method: "POST", headers: { apikey: DASH_KEY, Authorization: `Bearer ${session.access_token}` } }); } catch {}
  store(null); session = null; firstShow = true; ME = null;
  $("appView").hidden = true; $("loginView").hidden = false;
  $("password").value = ""; $("email").focus();
}
$("logoutBtn").onclick = signOut;

/* ---------- Navigation ---------- */
const TITLES = { dashboard: "Dashboard", telemetry: "Log Telemetry", consent: "Consent & Purpose", retention: "Retention", breach: "Breach Response", anomaly: "Anomaly detection", ai: "AI Assistant", iam: "Access management", usage: "Usage & plan", readiness: "DPDP readiness", evidence: "Evidence & audit", datamap: "Data map", account: "Account", setup: "Setup" };
// An unpaid invoice shows on every page (with Pay now for people who may see billing).
function billingBanner() {
  const el = $("billBanner"), bl = ME?.billing;
  if (!el) return;
  el.hidden = !(bl && (bl.overdue || bl.restricted));
  if (el.hidden) return;
  el.innerHTML = `<span><b>${bl.restricted ? "Free-plan limits apply:" : "Invoice overdue:"}</b> ₹${Number(bl.amount_due).toLocaleString("en-IN")} unpaid.${bl.restricted ? " Pay to restore your plan; monitoring keeps running." : bl.limit_on ? ` Free-plan limits from ${new Date(bl.limit_on).toLocaleDateString("en-IN", { day: "numeric", month: "short" })} if unpaid.` : ""}</span><button class="link" onclick="Usage.openBilling()">Pay now</button>`;
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// The navigation menu on screens up to 1100 px wide: ☰ opens the sidebar over the page; the backdrop, ✕,
// Escape, choosing a page or Back close it. While it's open the page behind can't be scrolled or tabbed into.
const Nav = (() => {
  const app = $("appView"), toggle = $("navToggle"), wide = matchMedia("(min-width:1101px)");
  const isOpen = () => app.classList.contains("nav-open");
  const set = (open, focusBack = false) => {
    if (open === isOpen()) return;
    app.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open);
    toggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
    $("navScrim").hidden = !open;
    $("main").inert = open;
    document.body.classList.toggle("nav-lock", open);
    if (open) (document.querySelector("#nav button.on:not([hidden])") || $("navClose")).focus();
    else if (focusBack) toggle.focus();
  };
  toggle.onclick = () => set(!isOpen());
  $("navClose").onclick = () => set(false, true);
  $("navScrim").onclick = () => set(false, true);
  // Capture phase, so an open account menu gets the first Escape (account.js closes it) and the menu the next.
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && isOpen() && $("acctMenu").hidden) set(false, true); }, true);
  wide.addEventListener("change", () => set(false));
  // Choosing a page or an account item closes it (not other page changes, such as the one after sign-in).
  $("side").addEventListener("click", (e) => {
    if (isOpen() && e.target.closest("#nav button, #acctMenu [data-acct], #logoutBtn")) { set(false); $("main").focus({ preventScroll: true }); }
  });
  return { close: () => set(false) };
})();
function show(view, opts = {}) {
  if (CLIENT?.setup_required && view !== "setup" && view !== "account") view = "setup";
  if (view === "setup" && CLIENT && !CLIENT.setup_required && !ME?.root) view = "dashboard";   // Edit setup is for the root user
  if (ME && VIEW_ACTION[view] && !can(VIEW_ACTION[view])) view = firstAllowed();
  currentView = view;
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
  $("viewTitle").textContent = view === "setup" && CLIENT && !CLIENT.setup_required ? "Edit setup" : TITLES[view];
  Object.keys(TITLES).forEach((v) => ($(`view-${v}`).hidden = v !== view));
  $("tStatus").hidden = view !== "telemetry";
  $("live").closest("label").hidden = view === "account" || view === "ai" || view === "iam" || view === "readiness" || view === "evidence" || view === "setup";
  Latency.sync();
  billingBanner();
  if (view === "usage" && ME && !canUsage()) return show(firstAllowed(), { replace: true });
  // Each view is its own browser history entry (#view), so Back and Forward move between views
  // instead of leaving the dashboard.
  if (!opts.fromHistory && location.hash !== `#${view}`) history[opts.replace ? "replaceState" : "pushState"]({ view }, "", `#${view}`);
  if (typeof Usage !== "undefined") Usage.banner();
  if (!CLIENT?.setup_required && !PagePlan.apply(view)) return;   // unavailable: only the page plan's card shows
  if (view === "dashboard") Dashboard.show();
  else if (view === "telemetry") Telemetry.show();
  else if (view === "consent") Consent.show();
  else if (view === "retention") Retention.show();
  else if (view === "breach") Breach.show();
  else if (view === "anomaly") Anomaly.show();
  else if (view === "ai") AI.show();
  else if (view === "account") Account.show();
  else if (view === "iam") IAM.show();
  else if (view === "usage") Usage.show();
  else if (view === "readiness") Readiness.show();
  else if (view === "evidence") Evidence.show();
  else if (view === "datamap") DataMap.show();
  else if (view === "setup") Setup.show();
}
document.querySelectorAll("#nav button").forEach((b) => (b.onclick = () => show(b.dataset.view)));
window.addEventListener("popstate", () => {
  Nav.close();
  const v = location.hash.slice(1);
  if (session && !$("appView").hidden && TITLES[v] && v !== currentView) show(v, { fromHistory: true });
});

// The "Live" badge in each section header follows the Live switch.
function syncLivePills() { const on = $("live").checked; document.querySelectorAll(".vh-live").forEach((p) => { p.classList.toggle("off", !on); p.textContent = on ? "Live" : "Paused"; }); }
syncLivePills();
// Live latency: a tiny unauthenticated ping (/api/health, not metered) every 5 s while Live is on, timed to the
// response. Shows the latest round trip, coloured by speed, with the recent median in the tooltip.
const Latency = (() => {
  const el = $("liveLat"), BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  let timer = null, busy = false, last = [];
  const on = () => $("live").checked && !$("live").closest("label").hidden && !$("appView").hidden && !document.hidden;
  async function ping() {
    if (busy || !on()) return;
    busy = true;
    const t0 = performance.now();
    try {
      const r = await fetch(`${BASE}/api/health`, { cache: "no-store" });
      await r.text();
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const ms = Math.round(performance.now() - t0);
      last = [...last.slice(-11), ms];
      const med = [...last].sort((a, b) => a - b)[last.length >> 1];
      el.className = `lat ${ms < 150 ? "good" : ms < 400 ? "ok" : "slow"}`;
      el.querySelector("b").textContent = ms;
      el.querySelector("small").textContent = "ms";
      el.title = `Round trip to the NigraniAI server: ${ms} ms now, ${med} ms typical over the last ${last.length} checks (every 5 s)`;
    } catch {
      el.className = "lat down";
      el.querySelector("b").textContent = "Offline";
      el.querySelector("small").textContent = "";
      el.title = "The NigraniAI server did not answer the last check";
    } finally { busy = false; }
  }
  function sync() {
    const live = on();
    el.hidden = !live;
    if (live && !timer) { ping(); timer = setInterval(ping, 5000); }
    if (!live && timer) { clearInterval(timer); timer = null; }
  }
  document.addEventListener("visibilitychange", sync);
  return { sync };
})();
$("live").addEventListener("change", () => { syncLivePills(); Latency.sync(); if (currentView === "datamap") DataMap.liveChanged(); });
let ticks = 0;
setInterval(() => {
  if (!$("live").checked || document.hidden || $("appView").hidden) return;
  ticks++;
  if (!PagePlan.usable(currentView)) { /* nothing to refresh on an unavailable page */ }
  else if (currentView === "dashboard") Dashboard.tick(ticks); // charts and module numbers every 10 s
  else if (currentView === "telemetry") Telemetry.tick();
  else if (currentView === "consent" && ticks % 8 === 0) Consent.tick(); // every 16 s
  else if (currentView === "retention" && ticks % 15 === 0) Retention.tick(); // every 30 s
  else if (currentView === "breach") Breach.tick(ticks); // re-scans about every 15 s
  else if (currentView === "anomaly") Anomaly.tick(ticks); // newest lines scored every 10 s
  else if (currentView === "usage") Usage.tick(ticks); // every 20 s
  else if (currentView === "datamap" && ticks % 2 === 0) DataMap.tick(); // new database-log rows every 4 s
  if (ticks % 30 === 0 && typeof Account !== "undefined") Account.refreshMe(); // usage banner and permissions every minute
}, 2000);

// The page plan changes when a log source starts or stops sending, or after Edit setup: re-read it every
// 5 minutes and redraw the open page only if something changed.
setInterval(() => {
  if (!session || $("appView").hidden || CLIENT?.setup_required || document.hidden) return;
  PagePlan.load(true).then((changed) => changed && show(currentView, { replace: true }));
}, 5 * 60e3);

restoreSession().then((ok) => { if (!ok) { $("loginView").hidden = false; $("email").focus(); } });
