/* Setup — onboarding wizard for any client (root user only; the server checks every call).
   Steps: Company → Connect database → Scan review → People → Linked data → Consent & rights →
   Purposes & retention → Logs → Pages & alerts → Dry run → Review & activate. The draft is saved after every step
   (PUT /api/setup/draft) and a refresh resumes it (GET /api/setup/state).
   The draft's entity map is version 2 (contract C6): one or more kinds of people, links that reach a person
   through up to 4 tables (suggested by POST /api/setup/paths), and a category for every personal column.
   Database settings stay in this page's memory only: they are sent with test-db and discover,
   never saved in the draft. Activation shows the .env lines to add instead.
   Edit setup: on a copy that is set up, the same page changes the live setup (contract C10, "Edit setup"). The
   steps open in any order, Purposes & retention is left out (rules change on their own pages), the connection is
   optional (needed only to scan again and for the dry run), and the last step applies the edit as a new version.
   A Versions tab lists every version with what changed, and rolls back to one.
   Mock mode: ?mock=setup answers from setup-fixtures/ (no server needed). */
const Setup = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const MOCK = new URLSearchParams(location.search).get("mock") === "setup";

  const STEPS = [
    { id: "company", title: "Company", icon: "i-shield" },
    { id: "connect", title: "Connect database", icon: "i-server" },
    { id: "scan", title: "Scan review", icon: "i-pulse" },
    { id: "people", title: "People", icon: "i-users" },
    { id: "linked", title: "Linked data", icon: "i-map" },
    { id: "consent", title: "Consent & rights", icon: "i-consent" },
    { id: "retention", title: "Purposes & retention", icon: "i-retention" },
    { id: "logs", title: "Logs", icon: "i-logs" },
    { id: "pages", title: "Pages & alerts", icon: "i-breach" },
    { id: "dryrun", title: "Dry run", icon: "i-gauge" },
    { id: "review", title: "Review & activate", icon: "i-key" },
  ];
  // Edit setup (a copy that is set up): the same steps on the live setup, without Purposes & retention (rules are
  // never rewritten by an edit; they change on their own pages), ending in Apply instead of Activate.
  const ST = () => (S.edit ? STEPS.filter((x) => x.id !== "retention").map((x) => (x.id === "review" ? { ...x, title: "Review & apply" } : x)) : STEPS);
  // [field name sent to the server, label, placeholder, input type]
  const DB_KINDS = [
    { value: "supabase", label: "Supabase", modes: [
      { value: "login", label: "Read-only database login (recommended)", fields: [["db_url", "Session pooler URL", "postgresql://nigrani_reader.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres", "password"]] },
      { value: "api", label: "API key (can't be limited to reading)", fields: [["supabase_url", "Project URL", "https://<project>.supabase.co", "url"], ["service_key", "API key", "", "password"]] }] },
    { value: "postgres", label: "PostgreSQL", fields: [["url", "Connection URL", "postgresql://user:password@host:5432/database", "password"]] },
    { value: "mysql", label: "MySQL", fields: [["url", "Connection URL", "mysql://user:password@host:3306/database", "password"]] },
  ];
  const UNITS = ["days", "months", "years"];
  // Kinds of personal data (contract C6); the DPDP baseline reads them.
  const CATEGORIES = [["name", "Name"], ["contact", "Contact"], ["government_id", "Government ID"], ["financial", "Financial"],
    ["health", "Health"], ["biometric", "Biometric"], ["children", "About children"], ["location", "Precise location"],
    ["credentials", "Passwords, tokens"], ["free_text", "Free text"], ["other", "Other"]];
  // What the scan calls a column -> its category.
  const KIND_CATEGORY = { name: "name", email: "contact", phone: "contact", address: "contact", pincode: "contact", government_id: "government_id",
    gstin: "government_id", card: "financial", ifsc: "financial", bank_account: "financial", upi: "financial", ip: "location", geo: "location",
    free_text: "free_text", birth_date: "other" };
  const MAX_PEOPLE = 5, MAX_HOPS = 4;
  const SESSION_RX = /(login|session|refresh_token)s?$/i;
  const EMPTY_EM = () => ({ config_version: 2, people: [], links: [], session_tables: [], activity: [], personal_data: [] });
  const EMPTY = () => ({ client: { principal_label: {}, database: {}, logs: {} }, entity_map: EMPTY_EM(), consent: {}, children: {}, events: {},
                         policy: {}, retention: {}, log_mapping: { fields: {}, level_map: {} } });

  const S = {
    step: 0, draft: EMPTY(), templates: [], discover: null, busy: false, bound: false,
    conn: null,          // {kind, ...fields}: this page's memory only, never saved
    readOnly: null,      // the last connection test said read-only
    connOk: false,       // the last connection test connected
    ack: false,          // Supabase: the admin confirmed that NigraniAI only reads with this full-access key
    rulesFrom: null,     // where activation takes the starting rules from: "reference" or "template"
    baseline: null, problems: [], activated: null, mockFixtures: {},
    paths: {},           // person id -> {key: "table.key|auth", paths: [...], error} from POST /api/setup/paths
    linksSet: new Set(), // people whose links were chosen already: their other suggestions start unticked
    sampleText: "",      // log lines pasted on the Logs step: this page only
    sample: null,        // the sample test's result
    events: null,        // GET /api/setup/events
    dry: null,           // POST /api/setup/dry-run result for the saved draft
    edit: false,         // Edit setup: this copy is set up and the steps change the live setup
    version: 1,          // Edit setup: the live version
    edited: false,       // Edit setup: a saved edit that isn't applied yet
    tab: "change",       // Edit setup: "change" (the steps) or "versions"
    versions: null,      // GET /api/setup/versions
    applied: null,       // POST /api/setup/apply or /rollback result
    logSvc: undefined,   // Edit setup › Logs: the log service block of GET /api/setup/log-status (undefined: not read yet)
    newKey: null,        // a key just made in Edit setup: {key, key_hint, ingest_url}, this page's memory only
    wait: null,          // waiting for the first log line: {since, arrived, at, count, error}
    waitTimer: null,
  };

  /* ---------- API (real or mock) ---------- */
  async function loadFixtures() {
    for (const n of ["state", "test-db", "discover", "templates", "draft", "activate", "log-status", "log-key", "paths", "events", "dry-run", "audit-guide"]) {
      try {
        const r = await fetch(`setup-fixtures/${n}.json`, { cache: "no-store" });
        if (r.ok) S.mockFixtures[n] = await r.json();
      } catch {}
    }
  }

  async function api(method, path, body, retried = false) {
    if (MOCK) {
      const fixture = S.mockFixtures[path.split("/").pop()];
      if (!fixture) throw new Error(`No mock fixture for ${path}`);
      await new Promise((r) => setTimeout(r, 300));
      if (fixture.error) throw new Error(fixture.error);
      return JSON.parse(JSON.stringify(fixture));
    }
    const headers = { Authorization: `Bearer ${session?.access_token || ""}` };
    if (body) headers["Content-Type"] = "application/json";
    const r = await fetch(`${BASE}/api/setup${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401 && session?.refresh_token && !retried) {     // retry once with a fresh token
      await refreshSession();
      return api(method, path, body, true);
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, body: j });
    return j;
  }

  /* ---------- the saved draft <-> this page ---------- */
  // A short id for a kind of person, made from its word as the server does ("Customer" -> "customer").
  const slug = (text) => { const s = String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, ""); return /^[a-z][a-z0-9_]{0,30}$/.test(s) ? s : "person"; };
  const pathKey = (path) => (path || []).map((h) => `${h.table}.${h.column}>${h.to}`).join("|");

  // A version 1 entity map (older drafts, the template's reference setup) as version 2: one person, one-hop
  // paths. The same conversion as the server's client_config.v1_to_v2, so a kept reference setup still matches.
  function v1ToV2(v1, singular) {
    const p = v1?.principal;
    if (!p?.table) return EMPTY_EM();
    const pid = slug(singular), al = p.auth_link && clean(p.auth_link);
    const person = { id: pid, table: p.table, key: p.id || "id", columns: clean({ name: p.name, email: p.email, phone: p.phone, created_at: p.created_at }) };
    if (al?.table) person.auth_link = al;
    const er = clean(v1.erasure);
    delete er.notice_version; delete er.consented_at;                   // consent facts live in draft.consent
    if (Object.keys(er).length) person.erasure = er;
    const path = (x) => x.via ? [{ table: x.table, column: x.via, to: `${p.table}.${p.id || "id"}` }] : [{ table: x.table, column: x.via_auth, to: `${al?.table}.${al?.id}` }];
    return {
      config_version: 2, people: [person],
      links: (v1.linked || []).map((l) => ({ person: pid, label: l.label, path: path(l), on_erasure: l.on_erasure, ...(l.hold ? { hold: l.hold } : {}) })),
      session_tables: v1.sessions ? [{ person: pid, path: path(v1.sessions), ...clean({ revoked: v1.sessions.revoked, expires_at: v1.sessions.expires_at, created_at: v1.sessions.created_at }) }] : [],
      activity: (v1.activity_signals || []).map((a) => ({ person: pid, path: path(a), time: a.time, label: a.label })),
      personal_data: [["name", "name"], ["email", "contact"], ["phone", "contact"]].filter(([k]) => p[k]).map(([k, c]) => ({ table: p.table, column: p[k], category: c })),
    };
  }

  // The server stores the contract's shapes (C2, C6); the fixtures and older drafts may use the wizard's
  // first names, so both are read.
  function fromState(st) {
    const d = EMPTY();
    const c = st.client || {};
    d.client = {
      name: c.name || "", template: c.template || "", industry: c.industry || "", description: c.description || "",
      ...(st.mode === "edit" && c.client_id ? { client_id: c.client_id } : {}),       // a live client's id never changes
      principal_label: c.principal_label || { singular: c.singular || "", plural: c.plural || "" },
      database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
      logs: { source: c.logs?.source || st.log_mapping?.source || "guardrail_tables", ...(c.logs?.supabase ? { supabase: c.logs.supabase } : {}) },
    };
    const em = st.entity_map || {};
    const v1er = em.erasure || {};
    d.entity_map = em.people ? { ...EMPTY_EM(), ...JSON.parse(JSON.stringify(em)), config_version: 2 } : v1ToV2(em, d.client.principal_label.singular);
    d.consent = { notice_version: st.consent?.notice_version || v1er.notice_version, consented_at: st.consent?.consented_at || v1er.consented_at };
    d.events = st.events || {};
    d.policy = st.policy || {};
    d.retention = st.retention || {};
    d.log_mapping = { ...(st.log_mapping || {}), fields: st.log_mapping?.fields || {}, level_map: st.log_mapping?.level_map || {}, defaults: st.log_mapping?.defaults || {} };
    for (const p of d.entity_map.people) if (d.entity_map.links.some((l) => l.person === p.id) || d.entity_map.session_tables.some((x) => x.person === p.id)) S.linksSet.add(p.id);
    return d;
  }

  const clean = (o) => Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== undefined && v !== null && v !== ""));

  async function saveDraft(resumeAt = Math.min(S.step + 1, ST().length - 1)) {
    const d = S.draft, em = d.entity_map;
    const people = em.people.map((p) => {
      const x = { ...p, columns: clean(p.columns) };
      if (!x.auth_link?.table) delete x.auth_link;
      if (x.erasure) { x.erasure = clean(x.erasure); if (!Object.keys(x.erasure).length) delete x.erasure; }
      return x;
    });
    const res = await api("PUT", "/draft", { ...d, step: resumeAt, consent: clean(d.consent),   // resume on the next step
                                             entity_map: { ...em, config_version: 2, people } });
    S.baseline = res.baseline || null;
    S.problems = res.problems || [];
    S.rulesFrom = res.rules_from || null;
  }

  const tpl = () => S.templates.find((t) => t.id === S.draft.client.template);
  const table = (name) => S.discover?.tables?.find((t) => t.name === name);
  const cols = (name) => table(name)?.columns || [];
  const has = (name, col) => cols(name).some((c) => c.name === col);
  const guess = (name, rx) => cols(name).find((c) => rx.test(c.name))?.name || "";
  const titleOf = (t) => t.replace(/[_-]+/g, " ").replace(/^\w/, (x) => x.toUpperCase());
  const plural = () => S.draft.client.principal_label?.plural || "Users";
  const singular = () => S.draft.client.principal_label?.singular || "Person";
  const people = () => S.draft.entity_map.people;
  const first = () => people()[0] || null;
  const words = (p, i) => (i === 0 || p === first() ? { singular: singular(), plural: plural() } : { singular: p.label?.singular || "Person", plural: p.label?.plural || "People" });
  const timeCols = (t) => cols(t).filter((c) => /(_at|_on|date|time)$/i.test(c.name) || /timestamp|date/i.test(c.type || "")).map((c) => c.name);
  const hopsText = (path) => path.map((h) => h.table).concat(path.length ? [path[path.length - 1].to.replace(/\.[^.]+$/, "")] : []).join(" → ");
  const hopsTitle = (path) => path.map((h) => `${h.table}.${h.column} → ${h.to}`).join("\n");

  /* ---------- Render ---------- */
  function render() {
    const el = $("setupBody");
    if (!el) return;
    if (S.activated) return renderActivated(el);
    if (S.applied) return renderApplied(el);
    if (S.edit && S.tab === "versions") return renderVersions(el);
    // Edit setup: every step can be opened directly (the setup is complete); the wizard goes in order.
    const stepTag = S.edit ? "button" : "div";
    el.innerHTML = `
      <div class="setup-shell">
        <header class="setup-head">
          ${editTabs()}
          <div class="setup-progress" role="progressbar" aria-valuenow="${S.step + 1}" aria-valuemin="1" aria-valuemax="${ST().length}" aria-label="Setup progress">
            ${ST().map((s, i) => `
              <${stepTag} ${S.edit ? `type="button" data-goto="${i}" aria-current="${i === S.step ? "step" : "false"}"` : ""} class="setup-step${i === S.step ? " active" : ""}${i < S.step || S.edit ? " done" : ""}">
                <span class="setup-step-num">${i + 1}</span>
                <span class="setup-step-title">${esc(s.title)}</span>
                <svg class="setup-step-icon"><use href="#${s.icon}"/></svg>
              </${stepTag}>`).join("")}
          </div>
          <p class="setup-now" aria-live="polite">Step ${S.step + 1} of ${ST().length}: <b>${esc(ST()[S.step].title)}</b></p>
          ${S.edit ? `<h2>Edit setup: ${esc(S.draft.client.name)} <span class="cp-tag">version ${S.version} live</span>${S.edited ? ' <span class="cp-tag warn">saved edit, not applied</span>' : ""}</h2>
              <p class="muted">Changes are saved as you go but change nothing until you apply them on the last step. Each apply is a new version you can roll back.</p>`
            : `<h2>Set up a client${S.draft.client.name ? `: ${esc(S.draft.client.name)}` : ""}${MOCK ? ' <span class="cp-tag">demo data</span>' : ""}</h2>`}
        </header>
        <div class="setup-content"><div id="stepBody" class="panel setup-body"></div></div>
        <footer class="setup-foot">
          <div id="stepError" class="setup-error" role="alert" hidden></div>
          <div class="setup-actions">
            <button type="button" id="btnBack" class="btn ghost" data-act="back" ${S.step === 0 ? "disabled" : ""}>Back</button>
            <button type="button" id="btnNext" class="btn primary" data-act="next">${S.step < ST().length - 1 ? "Next" : S.edit ? `Apply as version ${S.version + 1}` : "Activate"}</button>
          </div>
        </footer>
      </div>`;
    const id = ST()[S.step].id;
    // On a narrow screen the progress row scrolls: keep the current step in view.
    const cur = el.querySelector(".setup-progress .active"), row = cur?.parentElement;
    if (cur && row.scrollWidth > row.clientWidth) row.scrollLeft = cur.offsetLeft - row.clientWidth / 2 + cur.offsetWidth / 2;
    const watch = S.edit && id === "scan" && !MOCK;          // Edit setup: the nightly re-scan's change report first
    if (watch && S.rescan === undefined) loadRescan();
    if (noScan() && SCAN_STEPS[id]) { $("stepBody").innerHTML = (watch ? rescanPanel() : "") + noScanNote(SCAN_STEPS[id]); return; }
    $("stepBody").innerHTML = (watch ? rescanPanel() : "") + steps[id]();
    if (id === "connect") renderDbFields($("dbKind").value);
    if (id === "scan" && !S.discover) runDiscover();
    if (id === "linked" && people().some(needsPaths)) loadPaths();
    if (id === "pages" && !S.events) loadEvents();
    if (id === "logs" && S.audit?.key !== auditKey()) loadAudit(S.audit?.kind);
    if (id === "dryrun" && !S.dry && (S.conn || MOCK)) runDry();
  }

  /* ---------- Database activity: the audit setup guide (Logs step) ---------- */
  // The tables to audit: every table of people and every table with a personal column marked on Scan review.
  const auditTables = () => [...new Set([...people().map((p) => p.table), ...S.draft.entity_map.personal_data.map((x) => x.table)].filter(Boolean))].sort();
  const auditKey = () => `${S.draft.client.database.kind}|${auditTables().join(",")}`;
  function auditBox() {
    const g = S.audit;
    const head = `<h4>4 · Database activity (optional, recommended)</h4>
      <p class="muted">Lets the Data map show who reads each table, and turns on the breach checks that watch the database itself. Run these once on your database; NigraniAI never asks for an admin login.</p>`;
    if (!g || g.loading) return `${head}<p class="muted">Preparing the steps for your database…</p>`;
    if (g.error) return `${head}<p class="cp-red">${esc(g.error)}</p>`;
    const code = (c, id) => c ? `<div class="guide-code"><pre id="${id}">${esc(c)}</pre><button type="button" class="btn ghost sm" data-copy="${id}">Copy</button></div>` : "";
    return `${head}
      ${g.choices.length > 1 ? `<label class="field"><span>Your database</span><select id="auditKind">${g.choices.map((c) => `<option value="${esc(c.kind)}" ${c.kind === g.kind ? "selected" : ""}>${esc(c.title)}</option>`).join("")}</select></label>` : `<p><b>${esc(g.title)}</b></p>`}
      <p class="muted">${esc(g.fits)}</p>
      ${g.tables.length ? `<p class="muted">Audited: ${g.tables.length} table${g.tables.length > 1 ? "s" : ""} with personal data (${esc(g.tables.slice(0, 6).join(", "))}${g.tables.length > 6 ? "…" : ""}).</p>` : ""}
      <ol class="guide-steps">${g.steps.map((st, i) => `<li><b>${esc(st.title)}</b><p>${esc(st.text)}</p>${code(st.code, `guide${i}`)}</li>`).join("")}
        <li><b>Check it works</b><p>${esc(g.check.text)}</p>${code(g.check.code, "guideCheck")}</li></ol>
      <details><summary>Turn it off again</summary>${code(g.undo.code, "guideUndo")}</details>
      ${g.notes?.length ? `<ul class="muted guide-notes">${g.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}`;
  }
  async function loadAudit(kind) {
    const key = auditKey();
    S.audit = { loading: true, key, kind };
    const paint = () => { const el = $("auditBox"); if (el) el.innerHTML = auditBox(); };
    paint();
    try {
      const g = await api("POST", "/audit-guide", { db_kind: S.draft.client.database.kind, kind, tables: auditTables() });
      S.audit = { ...g, key };
    } catch (e) { S.audit = { error: e.message, key, kind }; }
    paint();
  }

  /* ---------- Nightly re-scan (Edit setup, Scan review step) ---------- */
  const SEV = { high: "warn", medium: "warn", low: "" };
  function rescanPanel() {
    const r = S.rescan;
    if (r === undefined || r === null) return `<section class="panel rescan" id="rescanPanel"><h3>Nightly re-scan</h3><p class="muted">Loading the last re-scan…</p></section>`;
    if (r.error) return `<section class="panel rescan" id="rescanPanel"><h3>Nightly re-scan</h3><p class="cp-red">${esc(r.error)}</p></section>`;
    const open = (r.changes || []).filter((c) => c.open), conf = open.filter((c) => c.fix === "confirm"), edit = open.filter((c) => c.fix === "edit");
    const when = r.scanned_at ? new Date(r.scanned_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : null;
    const item = (c) => `<li><span class="cp-tag ${SEV[c.severity]}">${esc(c.severity)}</span> ${esc(c.text)}${c.pages.length ? ` <small class="muted">· limits ${esc(c.pages.join(", "))}</small>` : ""}</li>`;
    return `<section class="panel rescan" id="rescanPanel">
        <h3>Nightly re-scan ${open.length ? `<span class="cp-tag warn">${open.length} change${open.length > 1 ? "s" : ""} to check</span>` : '<span class="cp-tag ok">no changes</span>'}</h3>
        <p class="muted">${when ? `Last scanned ${esc(when)}.` : "Not scanned yet."} The database is scanned every night after ${r.hour_ist ?? 2}:00 (India time)${r.on === false ? " (switched off on this server)" : ""}
          and compared with this setup. Pages a change affects show as Limited until it's dealt with.
          <button type="button" class="btn ghost sm" data-act="rescan-now">Scan now</button></p>
        ${edit.length ? `<p><b>The setup reads something that isn't in the database.</b> Change it in these steps (People, Linked data, Consent, or the personal columns below), then apply:</p><ul class="disc-list">${edit.map(item).join("")}</ul>` : ""}
        ${conf.length ? `<p><b>New in the database.</b> Add any new personal columns below if the setup should cover them, then confirm:</p><ul class="disc-list">${conf.map(item).join("")}</ul>
          <button type="button" class="btn ghost sm" data-act="rescan-confirm">Confirm ${conf.length} change${conf.length > 1 ? "s" : ""}</button>` : ""}
      </section>`;
  }
  function paintRescan() { const el = $("rescanPanel"); if (el) el.outerHTML = rescanPanel(); }
  async function loadRescan() {
    S.rescan = null;
    try { S.rescan = await api("GET", "/rescan"); } catch (e) { S.rescan = { error: e.message }; }
    paintRescan();
  }
  async function rescanAct(path, body, done) {
    setBusy(true); showError("");
    try { S.rescan = await api("POST", path, body); paintRescan(); toast(done, true); if (typeof PagePlan !== "undefined") PagePlan.load(true); }
    catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  function showError(msg) {
    const e = $("stepError");
    if (!e) return;
    e.textContent = msg || "";
    e.hidden = !msg;
  }

  function setBusy(b) {
    S.busy = b;
    for (const id of ["btnNext", "btnBack"]) {
      const btn = $(id);
      if (btn) { btn.disabled = b || (id === "btnBack" && S.step === 0); btn.classList.toggle("loading", b && id === "btnNext"); }
    }
  }

  function toast(msg, ok) { const t = document.createElement("div"); t.className = `ttoast ${ok ? "ok" : ""}`; t.textContent = msg; document.body.appendChild(t); setTimeout(() => t.remove(), 3000); }

  // The saved value stays an option even when the scan doesn't list it (Edit setup without a new scan).
  const select = (name, options, value, { required = false, none = "Select…" } = {}) =>
    `<select name="${name}" ${required ? "required" : ""}><option value="">${esc(none)}</option>${(value && !options.includes(value) ? [value, ...options] : options).map((o) =>
      `<option value="${esc(o)}" ${o === value ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
  // Edit setup with no scan of the database: the steps that pick tables keep the live answers as they are.
  const noScan = () => S.edit && !S.discover && !S.conn;
  const SCAN_STEPS = { scan: "The personal data columns", people: "The kinds of people", linked: "The linked tables" };
  const noScanNote = (what) => `<div class="panel setup-note" role="status"><h4>${esc(what)} stay as they are</h4>
      <p class="muted">Changing them needs a scan of your database as it is now. Go back to <b>Connect database</b>, enter the read-only settings, and the scan runs on the next step.</p></div>`;

  // Children (DPDP s.9): which column gives each person's age, and where a parent's consent is recorded.
  const AGE_KIND = (c) => (/(dob|birth)/i.test(c) ? "dob" : /minor|child|under_?18/i.test(c) ? "minor" : "age");
  function childGuess(t) {
    const names = cols(t).map((c) => c.name), scan = (S.discover?.personal_columns || []).filter((x) => x.table === t);
    const age = scan.find((x) => x.kind === "age" || x.category === "children")?.column || names.find((c) => /(^|_)(dob|date_of_birth|birth_?date|age|is_minor|minor)$/i.test(c)) || "";
    const own = names.find((c) => /(guardian|parent)/i.test(c) && /(consent|verified|_at$)/i.test(c));
    if (own) return { age, guardian: `col:${own}` };
    for (const o of guardianOptions(t)) if (/(guardian|parent)/i.test(o.value) && /(consent|verified|_at$)/i.test(o.value.split("|")[2] || "")) return { age, guardian: o.value };
    return { age, guardian: "" };
  }
  // A column of the person's own table, or a time column of a table that points at the person (guardians.student_id).
  function guardianOptions(t) {
    const out = cols(t).map((c) => ({ value: `col:${c.name}`, label: `${t}.${c.name}` }));
    for (const f of S.discover?.foreign_keys || []) {
      if (f.ref_table !== t || f.table === t) continue;
      for (const c of cols(f.table)) if (c.name !== f.column) out.push({ value: `tbl:${f.table}|${f.column}|${c.name}`, label: `${f.table}.${c.name} (linked by ${f.column})` });
    }
    return out;
  }
  const guardianValue = (g) => (!g ? "" : g.column ? `col:${g.column}` : g.table ? `tbl:${g.table}|${g.principal_column}|${g.time}` : "");
  function childrenBox(t) {
    const ch = S.draft.children || {}, names = cols(t).map((c) => c.name);
    const found = (S.discover?.personal_columns || []).some((x) => x.category === "children");
    const g = ch.age ? ch : childGuess(t), ageCol = ch.age?.column ?? g.age, kind = ch.age?.kind || (ageCol ? AGE_KIND(ageCol) : "dob");
    const gv = ch.age ? guardianValue(ch.guardian) : g.guardian;
    const opts = guardianOptions(t);
    return `<fieldset class="field"><legend>Children (DPDP s.9)</legend>
        <p class="muted">If anyone under 18 can use your service, a parent's or guardian's consent is needed first, and no tracking or targeted ads may reach them. Pick where each ${esc(singular().toLowerCase())}'s age is kept, and NigraniAI checks both.${found ? ` <b class="cp-red">The scan found children's data.</b>` : ""}</p>
        <div class="grid-2">
          <label><span>Age is in</span>${select("child_age", names, ageCol, { none: "We don't store ages" })}</label>
          <label><span>That column holds</span><select name="child_kind">
            <option value="dob" ${kind === "dob" ? "selected" : ""}>A date of birth</option>
            <option value="age" ${kind === "age" ? "selected" : ""}>An age in years</option>
            <option value="minor" ${kind === "minor" ? "selected" : ""}>Yes / no: under 18</option></select></label>
          <label><span>Parent's consent recorded in</span><select name="child_guardian"><option value="">Not recorded</option>${opts.map((o) =>
            `<option value="${esc(o.value)}" ${o.value === gv ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select></label>
        </div>
        <p class="muted">The parent's consent column should hold when it was given (or yes / no). Only the date each person turns 18 leaves the server, not their date of birth.</p>
      </fieldset>`;
  }
  function readChildren(f) {
    if (!f.child_age) return {};
    const [kind, ...rest] = String(f.child_guardian || "").split(":"), v = rest.join(":");
    const [table, principal_column, time] = v.split("|");
    return { age: { column: f.child_age, kind: f.child_kind || AGE_KIND(f.child_age) },
             ...(kind === "col" && v ? { guardian: { column: v } } : kind === "tbl" && time ? { guardian: { table, principal_column, time } } : {}) };
  }

  /* ---------- Steps ---------- */
  const steps = {
    company: () => {
      const c = S.draft.client;
      return `<form id="companyForm" class="setup-fields">
        <div class="field"><label>Company name</label><input type="text" name="name" value="${esc(c.name)}" required maxlength="120" autocomplete="organization"></div>
        ${S.edit ? `<div class="field"><label>Industry template</label><p class="locked-val">${esc(tpl()?.name || c.template)} <span class="muted">· the template, client id and database can't change in Edit setup</span></p><input type="hidden" name="template" value="${esc(c.template)}"></div>` : `<div class="field"><label>Industry template</label>
          <select name="template" id="tplPick" required><option value="">Select…</option>
            ${S.templates.map((t) => `<option value="${esc(t.id)}" ${c.template === t.id ? "selected" : ""}>${esc(t.name)} — ${esc(t.description)}</option>`).join("")}
          </select></div>`}
        <div class="field"><label>Short description (optional)</label><input type="text" name="description" value="${esc(c.description)}" maxlength="300" placeholder="e.g. An Indian e-commerce website"></div>
        <fieldset class="field"><legend>What do you call the people whose data you hold?</legend>
          <div class="two-col">
            <label><span>Singular</span><input type="text" name="singular" value="${esc(c.principal_label?.singular)}" required maxlength="40" placeholder="Customer / Patient / Student" autocomplete="off"></label>
            <label><span>Plural</span><input type="text" name="plural" value="${esc(c.principal_label?.plural)}" required maxlength="40" placeholder="Customers / Patients / Students" autocomplete="off"></label>
          </div>
          <p class="muted">Used across the dashboard, e.g. "Patient #123".</p>
        </fieldset>
      </form>`;
    },

    connect: () => `<form id="connectForm" class="setup-fields" autocomplete="off">
        ${S.edit ? `<p class="muted"><b>Optional.</b> Enter the read-only settings again to scan your database as it is now (to change people, linked tables or personal columns) and to run the dry run. They stay in this page only and are not saved.
            To change only names, consent columns, logs or alerts, leave them empty and press Next.</p>`
          : `<p class="muted">Use a <b>read-only</b> database user. These settings stay in this page only: they are not saved, and you add them to the new client's <code>.env</code> after activating.</p>`}
        <div class="field"><label>Database</label>
          ${S.edit ? `<input type="hidden" name="kind" value="${esc(S.draft.client.database.kind)}">` : ""}
          <select ${S.edit ? "disabled" : 'name="kind"'} id="dbKind" required><option value="">Select…</option>
            ${DB_KINDS.map((k) => `<option value="${k.value}" ${(S.edit ? S.draft.client.database.kind : S.conn?.kind || S.draft.client.database.kind) === k.value ? "selected" : ""}>${k.label}</option>`).join("")}
          </select></div>
        <div id="dbFields"></div>
        <div class="field">
          <button type="button" class="btn primary" data-act="test">Test connection</button>
          <span id="testResult" class="test-result${S.readOnly ? " ok" : ""}" ${S.readOnly ? "" : "hidden"}>${S.readOnly ? "✓ Connected, read-only" : ""}</span>
        </div>
        <div id="ackBox" class="readonly-help" ${S.conn?.kind === "supabase" && S.conn.sb_mode === "api" && S.connOk && !S.readOnly ? "" : "hidden"}>
          <h4>Supabase keys can't be limited to reading</h4>
          <p>NigraniAI only ever reads your database: it sends GET requests only, and never stores the key outside this copy's <code>.env</code>.</p>
          <label class="radio"><input type="checkbox" id="ackFull" ${S.ack ? "checked" : ""}><span>I understand; use this key, read-only by NigraniAI's own rule</span></label>
        </div>
        <div id="rlsHelp" class="readonly-help" hidden>
          <h4>Some tables look empty to this login</h4>
          <p id="rlsText"></p>
          <p>This SQL lets only this login read them; nobody else's access changes. Run it in the Supabase SQL editor, then test again:</p>
          <pre id="rlsSql"></pre>
          <button type="button" class="btn ghost" data-act="copy-fix">Copy SQL</button>
        </div>
        <div id="readOnlyHelp" class="readonly-help" hidden>
          <h4>This database user can write</h4>
          <p>NigraniAI only reads. Create a read-only user with this SQL, then test again with it:</p>
          <pre id="roSql"></pre>
          <button type="button" class="btn ghost" data-act="copy-sql">Copy SQL</button>
        </div>
      </form>`,

    scan: () => {
      if (!S.discover) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Scanning tables and personal data…</p></div>`;
      const d = S.discover, ref = d.reference, pd = S.draft.entity_map.personal_data;
      const rows = scanRows();
      const byTable = {};
      rows.forEach((r) => (byTable[r.table] ||= []).push(r));
      const catSelect = (r) => `<select data-cat="${esc(r.table)}|${esc(r.column)}" aria-label="Category of ${esc(r.table)}.${esc(r.column)}">
          ${CATEGORIES.map(([v, l]) => `<option value="${v}" ${r.category === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
          <option value="" ${!r.category ? "selected" : ""}>Not personal data</option></select>`;
      const tableNames = (d.tables || []).map((t) => t.name);
      return `<div class="discover-results">
          ${ref?.match ? `<div class="panel test-result ok">✓ Your database matches the ${esc(tpl()?.name || "")} template's reference setup (${esc(ref.name)}). Its answers are filled in for you on the next steps; keep them and the starting rules will be exactly that setup's.</div>`
            : ref ? `<p class="muted">Not the ${esc(ref.name)} layout (missing ${esc(ref.missing.slice(0, 3).join(", "))}${ref.missing.length > 3 ? "…" : ""}): answers are suggested from your database instead.</p>` : ""}
          <p class="muted">Found <b>${d.tables?.length || 0}</b> tables. <b>${pd.length}</b> columns are marked as personal data. ${d.scan?.values_sampled
              ? `The scan judged each column by its name and a sample of up to ${d.scan.sample_size} values, checked in memory and not kept (hover a column to see why).`
              : "The scan judged them from their names, without reading any values."}
            Check each category, and mark anything it got wrong as not personal data.
            <br><span class="muted">Contact is email, phone and address; Other is age, gender, photos and the like; Free text is notes and comments that may hold anything.</span>
            <button type="button" class="btn ghost sm" data-act="rediscover">Scan again</button></p>
          ${d.scan?.tables_unreadable?.length ? `<p class="cp-red">This login couldn't read ${d.scan.tables_unreadable.length} table${d.scan.tables_unreadable.length > 1 ? "s" : ""} (${esc(d.scan.tables_unreadable.slice(0, 5).join(", "))}): judged by column names only.</p>` : ""}
          ${(d.personal_columns || []).some((x) => x.category === "children") ? `<p class="cp-red">Some sampled people are under 18. Children's data needs a parent's verifiable consent (DPDP section 9).</p>` : ""}
          <div class="scan-tables">
            ${Object.entries(byTable).map(([t, rs]) => `<section class="scan-table">
              <h4><code>${esc(t)}</code><span class="muted">${rs.filter((r) => r.category).length} of ${rs.length} personal</span></h4>
              ${rs.map((r) => `<div class="scan-row${r.category ? "" : " off"}"><code>${esc(r.column)}</code><span class="scan-hint" title="${esc(r.why || "What the scan thought it was")}">${esc(r.hint)}</span>${catSelect(r)}</div>`).join("")}
            </section>`).join("") || `<p class="muted">The scan found no personal columns. Add the ones it missed below.</p>`}
          </div>
          <form id="scanAdd" class="scan-add" autocomplete="off">
            <span>Missed a column?</span>
            <select name="t" id="scanAddTable" aria-label="Table"><option value="">Table…</option>${tableNames.map((n) => `<option>${esc(n)}</option>`).join("")}</select>
            <select name="c" id="scanAddCol" aria-label="Column"><option value="">Column…</option></select>
            <select name="k" aria-label="Category">${CATEGORIES.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("")}</select>
            <button type="button" class="btn ghost sm" data-act="scan-add">Add</button>
          </form>
          <details><summary>All tables (${tableNames.length})</summary>
            <ul class="disc-list">${(d.tables || []).map((t) => `<li>${esc(t.name)} (${t.columns?.length || 0} columns${t.rows != null ? `, ${t.rows_exact ? "" : "about "}${Number(t.rows).toLocaleString("en-IN")} rows` : ""}) ${t.personal ? '<span class="cp-tag warn">Personal data</span>' : ""}</li>`).join("")}</ul></details>
          ${d.not_personal?.length ? `<details><summary>Named like personal data, but ruled out (${d.not_personal.length})</summary>
            <ul class="disc-list">${d.not_personal.map((x) => `<li><code>${esc(x.table)}.${esc(x.column)}</code>: ${esc(x.why)}</li>`).join("")}</ul></details>` : ""}
        </div>`;
    },

    people: () => {
      const ps = people(), cands = S.discover?.principal_candidates || [];
      const tables = (S.discover?.tables || []).map((x) => x.name);
      const card = (p, i) => {
        const names = cols(p.table).map((c) => c.name), al = p.auth_link || {}, w = words(p, i);
        return `<fieldset class="panel person-card" data-person="${i}">
          <legend>${i === 0 ? `Main kind of person: <b>${esc(w.plural)}</b>` : `<b>${esc(w.plural)}</b>`}</legend>
          ${i === 0 ? `<p class="muted">Named on the Company step. The dashboard's pages show this kind of person.</p>`
            : `<div class="two-col"><label><span>Singular</span><input type="text" name="singular" value="${esc(p.label?.singular || "")}" required maxlength="40" placeholder="Guest" autocomplete="off"></label>
                 <label><span>Plural</span><input type="text" name="plural" value="${esc(p.label?.plural || "")}" required maxlength="40" placeholder="Guests" autocomplete="off"></label></div>`}
          <div class="grid-2">
            <label><span>Table with one row per ${esc(w.singular.toLowerCase())}</span>
              <select name="table" data-person-table="${i}" required><option value="">Select…</option>${tables.map((n) => `<option ${p.table === n ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
            <label><span>Its id column</span>${select("key", names, p.key, { required: true })}</label>
          </div>
          <div class="grid-4">
            ${[["name", "Name"], ["email", "Email"], ["phone", "Phone"], ["created_at", "Created at"]].map(([f, label]) =>
              `<label><span>${label}</span>${select(`col_${f}`, names, p.columns?.[f], { none: "Not stored" })}</label>`).join("")}
          </div>
          <details ${al.table ? "open" : ""}><summary>Sign-in accounts in a separate table (optional)</summary>
            <div class="grid-2">
              <label><span>Column in ${esc(p.table || "this table")} pointing to the account</span>${select("auth_column", names, al.column, { none: "None" })}</label>
              <label><span>Accounts table</span>${select("auth_table", tables, al.table, { none: "None" })}</label>
              <label><span>Account id column</span><input type="text" name="auth_id" value="${esc(al.id || "")}" placeholder="id"></label>
              <label><span>Account created-at column</span><input type="text" name="auth_created" value="${esc(al.created_at || "")}" placeholder="created_at"></label>
            </div></details>
          ${i > 0 ? `<button type="button" class="btn ghost sm" data-act="remove-person" data-i="${i}">Remove ${esc(w.plural.toLowerCase())}</button>` : ""}
        </fieldset>`;
      };
      return `<form id="peopleForm" class="setup-fields">
          <p class="muted">Whose personal data does the database hold? Start with your ${esc(plural().toLowerCase())}; add other kinds if their data is kept too, such as guests on a booking or staff.</p>
          ${!ps.length && cands.length ? `<div class="people-cands"><span>Tables that look like people, best guess first:</span>${cands.map((c) => `<button type="button" class="btn ghost sm" data-principal="${esc(c.table)}" title="${esc(c.reason)}">${esc(c.table)}</button>`).join("")}<small class="muted">Ranked by email, phone and a sign-in link (hover for why): check it's really a table of people.</small></div>` : ""}
          ${(ps.length ? ps : [{ table: "", key: "", columns: {} }]).map(card).join("")}
          ${ps.length && ps.length < MAX_PEOPLE ? `<button type="button" class="btn ghost" data-act="add-person">+ Add another kind of person</button>` : ""}
        </form>`;
    },

    linked: () => {
      const blocks = people().map((p, i) => {
        const w = words(p, i), st = S.paths[p.id];
        if (!st || st.loading) return `<section class="link-person"><h3>Data about each ${esc(w.singular.toLowerCase())}</h3><p class="muted">Finding the tables that lead to ${esc(p.table)}…</p></section>`;
        if (st.error) return `<section class="link-person"><h3>Data about each ${esc(w.singular.toLowerCase())}</h3><p class="cp-red">${esc(st.error)}</p></section>`;
        const rows = linkRows(p);
        return `<section class="link-person" data-person-links="${esc(p.id)}">
          <h3>Data about each ${esc(w.singular.toLowerCase())} <span class="muted">(${esc(p.table)})</span></h3>
          ${rows.length ? `<div class="link-rows">${rows.map((r) => linkRow(p, r)).join("")}</div>`
            : `<p class="muted">No table leads to ${esc(p.table)}. Check the foreign keys, or go on.</p>`}
        </section>`;
      }).join("");
      return `<div class="linked-list">
          <p class="muted">Tables that hold data about each person, found from the database's links, including through middle tables (up to ${MAX_HOPS} steps).
            Tick the ones that are about that person, name them, and choose what must happen when someone asks to be erased. A legal hold keeps rows that a law requires.</p>
          ${blocks}
        </div>`;
    },

    consent: () => {
      const p = first() || {}, t = p.table;
      const names = cols(t).map((c) => c.name);
      const c = S.draft.consent, e = p.erasure || {};
      const row = (name, label, value) => `<label><span>${label}</span>${select(name, names, value, { none: "We don't store this" })}</label>`;
      return `<form id="consentForm" class="setup-fields">
          <p class="muted">Columns of <b>${esc(t)}</b> that record your ${esc(plural().toLowerCase())}' consent and erasure requests, suggested from their names. If you don't record one, leave it: the page that needs it will say so.</p>
          <fieldset class="field"><legend>Notice and consent</legend><div class="grid-2">
            ${row("notice_version", "Accepted notice version", c.notice_version)}
            ${row("consented_at", "Consent given at", c.consented_at)}
            ${row("marketing_column", "Marketing opt-in", e.marketing_column)}
          </div></fieldset>
          <fieldset class="field"><legend>Erasure</legend><div class="grid-2">
            ${row("requested_at", "Erasure requested at", e.requested_at)}
            ${row("erased_at", "Erased at", e.erased_at)}
            <label><span>Name an erased ${esc(singular().toLowerCase())} gets</span><input type="text" name="anonymised_name" value="${esc(e.anonymised_name || `Erased ${singular().toLowerCase()}`)}" maxlength="80"></label>
          </div></fieldset>
          ${childrenBox(t)}
        </form>`;
    },

    retention: () => `<form id="retentionForm" class="retention-setup">
          <div class="panel cp-scard"><h3>Purposes</h3>
            <p class="muted">Why you process personal data, starting from the ${esc(tpl()?.name || "")} template: edit, add or remove.</p>
            <div>${purposes().map(purposeRow).join("")}</div>
            <button type="button" class="btn ghost sm" data-act="add-purpose">+ Add purpose</button></div>
          <div class="panel cp-scard"><h3>Retention rules</h3>
            <p class="muted">How long data is kept. Rules marked <span class="dpdp-lock" title="Required by law"><svg class="i"><use href="#i-lock"/></svg></span> come from a law: they can be made longer, never shorter.</p>
            <div>${rules().map(retentionRow).join("")}</div>
            <button type="button" class="btn ghost sm" data-act="add-rule">+ Add rule</button></div>
        </form>`,

    logs: () => {
      const src = S.draft.client.logs.source, lm = S.draft.log_mapping;
      const mapRows = Object.entries(lm.fields || {});
      const lvlRows = Object.entries(lm.level_map || {});
      // A saved mapping may name a column the list doesn't describe (is_demo, scenario): it stays an option.
      const ours = (v) => `<select name="m_ours" aria-label="NigraniAI field">${(v && !LOG_FIELDS.some(([f]) => f === v) ? [[v, ""], ...LOG_FIELDS] : LOG_FIELDS).map(([f, d]) => `<option value="${f}" ${v === f ? "selected" : ""}>${f}${d ? ` · ${esc(d)}` : ""}</option>`).join("")}</select>`;
      const t = S.sample;
      return `<form id="logsForm" class="setup-fields" autocomplete="off">
          <fieldset class="field"><legend>How do your application logs reach NigraniAI?</legend>
            <label class="radio"><input type="radio" name="log_source" value="log_service" ${src === "log_service" ? "checked" : ""}><span>Our apps send them to the NigraniAI log service</span></label>
            <label class="radio"><input type="radio" name="log_source" value="guardrail_tables" ${src !== "log_service" ? "checked" : ""}><span>They are already in NigraniAI's shared log tables (the ShopSmart demo only)</span></label>
            <p class="muted">You can also go on without logs: the pages that need them say "waiting for logs" until lines arrive.</p>
          </fieldset>
          <div id="logServiceOpts" class="log-opts" ${src !== "log_service" ? "hidden" : ""}>
            <section class="panel log-box"><h4>1 · Test a sample of your logs</h4>
              <p class="muted">Paste a few lines from your app's logs, one JSON object per line. They stay in this page: nothing is sent or stored.</p>
              <textarea name="sample" rows="5" spellcheck="false" placeholder='{"@timestamp":"2026-12-19T10:00:00Z","log.level":"info","service.name":"api","msg":"GET /orders 200"}'>${esc(S.sampleText || "")}</textarea>
              <div class="log-btns"><button type="button" class="btn ghost sm" data-act="suggest-map">Suggest the mapping from the sample</button><button type="button" class="btn primary sm" data-act="test-sample">Test the sample</button></div>
              ${t ? `<div class="sample-result ${t.rejected.length ? "warn" : "ok"}">
                  <b>${t.accepted} of ${t.total} line${t.total === 1 ? "" : "s"} would be accepted.</b>
                  ${t.rejected.length ? `<ul>${t.rejected.slice(0, 5).map((r) => `<li>Line ${r.line}: ${esc(r.reason)}</li>`).join("")}</ul>` : ""}
                  ${t.first ? `<details ${t.rejected.length ? "" : "open"}><summary>The first line as NigraniAI stores it</summary><pre>${esc(JSON.stringify(t.first, null, 2))}</pre></details>` : ""}
                  ${t.events.length ? `<p class="muted">Event names in the sample: ${t.events.map((e) => `<code>${esc(e)}</code>`).join(" ")}. You can use them on the next step.</p>` : ""}
                  <p class="muted">A preview of the log service's own rules; run its <code>check</code> command on a bigger file before going live.</p>
                </div>` : ""}
            </section>
            <section class="panel log-box"><h4>2 · Your field names → NigraniAI's</h4>
              <p class="muted">Fields already named like NigraniAI's pass through; anything else is kept in <code>details</code>. Every line needs <b>logged_at, service, level, kind</b> and <b>message</b>, from the line or a default below.</p>
              <div class="map-rows">${mapRows.map(([theirs, o], i) => `<div class="map-row" data-map="${i}"><input type="text" name="m_theirs" value="${esc(theirs)}" placeholder="their field, e.g. @timestamp" aria-label="Your field">${ours(o)}<button type="button" class="btn ghost sm" data-act="remove-map" data-i="${i}" aria-label="Remove">✕</button></div>`).join("")}</div>
              <button type="button" class="btn ghost sm" data-act="add-map">+ Add a field</button>
              <div class="grid-2 log-defaults">
                <label><span>Default kind (when a line has none)</span><select name="d_kind"><option value="">None</option>${KINDS.map((k) => `<option ${lm.defaults?.kind === k ? "selected" : ""}>${k}</option>`).join("")}</select></label>
                <label><span>Default service (when a line has none)</span><input type="text" name="d_service" value="${esc(lm.defaults?.service || "")}" maxlength="100" placeholder="e.g. website"></label>
              </div>
              <details ${lvlRows.length ? "open" : ""}><summary>Level names other than info, warning and error (optional)</summary>
                <div class="map-rows">${lvlRows.map(([theirs, o], i) => `<div class="map-row" data-level="${i}"><input type="text" name="l_theirs" value="${esc(theirs)}" placeholder="their level, e.g. notice" aria-label="Your level"><select name="l_ours" aria-label="NigraniAI level">${["INFO", "WARN", "ERROR"].map((x) => `<option ${o === x ? "selected" : ""}>${x}</option>`).join("")}</select><button type="button" class="btn ghost sm" data-act="remove-level" data-i="${i}" aria-label="Remove">✕</button></div>`).join("")}</div>
                <button type="button" class="btn ghost sm" data-act="add-level">+ Add a level name</button>
              </details>
            </section>
            <section class="panel log-box" id="logKeyBox">${S.edit ? editKeyBox() : `<h4>3 · Send the logs</h4>
              <p>Your apps, or a log shipper such as Fluent Bit or Vector, send lines to the log service.
                <b>When you activate, NigraniAI registers <code>${esc(clientId())}</code> with the log service and shows its API key once</b>, with settings ready to paste, then waits for the first line.</p>`}
            </section>
            ${supabaseLogsBox()}
            <section class="panel log-box" id="auditBox">${auditBox()}</section>
          </div>
          <div class="log-btns"><button type="button" class="btn ghost sm" data-act="check-logs">Check logs are arriving</button><span id="logCheckResult" class="test-result" hidden></span></div>
        </form>`;
    },

    pages: () => {
      const ev = S.events;
      if (!ev) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading the alerts…</p></div>`;
      const named = S.draft.events || {};
      return `<form id="pagesForm" class="setup-fields" autocomplete="off">
          <p class="muted">Two breach checks look for an event your apps log. Every app names these events differently, so tell NigraniAI what yours are called, exactly as they appear in the log's <code>event</code> field.
            Leave one empty if your apps don't log it: that check stays off, and the Breach page says why.</p>
          ${ev.events.map((e) => `<div class="panel event-card">
              <label><span><b>${esc(e.text)}</b> <span class="muted">· used by ${esc(e.detectors.join(", ") || "no check")}</span></span>
                <input type="text" name="ev_${esc(e.id)}" value="${esc(named[e.id] ?? e.name ?? "")}" maxlength="64" pattern="[A-Za-z0-9 :.+\\-_]*" list="sampleEvents" placeholder="e.g. ${esc(e.example)}"></label>
            </div>`).join("") || `<p class="muted">No check needs an event name.</p>`}
          <datalist id="sampleEvents">${(S.sample?.events || []).map((x) => `<option value="${esc(x)}">`).join("")}</datalist>
          <p class="muted">Names may use letters, digits, spaces and <code>: . + - _</code>. The next step, the dry run, shows which pages and checks will work.</p>
        </form>`;
    },

    dryrun: () => {
      const r = S.dry;
      if (!S.conn && !MOCK && S.edit) return `<div class="panel setup-note" role="status"><h4>Dry run skipped</h4><p class="muted">The dry run reads your database, and the connection is never saved. To run it, go back to <b>Connect database</b> and enter the read-only settings. You can apply without it: the edit is still checked against the last scan and the DPDP baseline.</p></div>`;
      if (!S.conn && !MOCK) return `<div class="panel setup-error" role="alert">The dry run reads your database, and the connection is never saved. Go back to <b>Connect database</b> and test it again, then return here.</div>`;
      if (!r || r.running) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Running every page's checks on your real data (a sample of ${DRY_SAMPLE} people)…</p></div>`;
      if (r.error) return `<div class="panel setup-error" role="alert">${esc(r.error)}</div><p><button type="button" class="btn ghost" data-act="run-dry">Run again</button></p>`;
      if (r.problems?.length) return `<section class="panel warn"><h3>Fix these first</h3><ul class="disc-list">${r.problems.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></section>`;
      const failed = r.checks.filter((c) => !c.ok);
      const st = { full: ["ok", "Works fully"], limited: ["warn", "Limited"], unavailable: ["bad", "Not available"] };
      const pages = (r.plan?.pages || []).filter((p) => !["iam", "usage", "account", "ai"].includes(p.id));
      const offDet = (r.plan?.detectors || []).filter((d) => !d.on);
      return `<div class="dry">
          <section class="panel ${failed.length ? "warn" : "ok"}"><h3>${failed.length ? `${failed.length} of ${r.checks.length} checks failed` : `All ${r.checks.length} checks passed`}</h3>
            <p class="muted">${failed.length ? "A failed check is a finding, not an error: the page it stands for will show it. Fix it in the database or in an earlier step, then run again." : "Every page can read what it needs. Only counts were kept; no personal data was stored."}</p>
            <button type="button" class="btn ghost sm" data-act="run-dry">Run again</button></section>
          <section class="panel"><h3>Checks on your data</h3><ul class="dry-list">${r.checks.map((c) => `<li class="${c.ok ? "ok" : "bad"}"><span class="dry-mark">${c.ok ? "✓" : "✗"}</span><span>${esc(c.text)}</span><small>${esc(c.page === "all" ? "every page" : TITLE[c.page] || c.page)}</small></li>`).join("")}</ul></section>
          <section class="panel"><h3>What each page will show</h3><ul class="dry-list">${pages.map((p) => { const [cls, txt] = st[p.state] || ["", p.state]; const why = (p.state === "unavailable" ? p.missing : p.off).map((m) => m.text).join(" · ");
              return `<li class="${cls}"><span class="rt-pill ${cls}">${txt}</span><span><b>${esc(TITLE[p.id] || p.id)}</b>${why ? ` <span class="muted">· ${esc(why)}</span>` : ""}</span></li>`; }).join("")}</ul>
            ${offDet.length ? `<p class="muted">Checks that will be off: ${offDet.map((d) => `<b>${esc(d.id)}</b> (${esc(d.missing.map((m) => m.text).join("; "))})`).join(" · ")}</p>` : `<p class="muted">Every breach check will run.</p>`}</section>
        </div>`;
    },

    review: () => {
      const d = S.draft, em = d.entity_map, p0 = first() || {};
      const issues = [...(S.problems || []), ...(S.baseline?.issues || [])];
      const linksOf = (p) => em.links.filter((l) => l.person === p.id);
      const cats = {};
      em.personal_data.forEach((x) => (cats[x.category] = (cats[x.category] || 0) + 1));
      return `<div class="review-summary">
          <section class="panel"><h3>Company</h3><p>${esc(d.client.name)} · ${esc(tpl()?.name || d.client.template)} · ${esc(singular())} / ${esc(plural())}</p></section>
          <section class="panel"><h3>Database</h3><p>${esc((DB_KINDS.find((k) => k.value === d.client.database.kind) || {}).label || "—")} · ${
            S.edit ? (S.conn ? "unchanged; scanned again for this edit" : `unchanged; checked against ${S.discover ? "the last scan" : "the live setup (no scan)"}`)
            : !S.connOk ? "go back to Connect database and test it again (the connection is never saved)" : S.readOnly ? "tested, read-only" : "tested; NigraniAI only reads (confirmed)"}</p></section>
          <section class="panel"><h3>Personal data</h3><p>${em.personal_data.length} columns: ${Object.entries(cats).map(([k, n]) => `${esc((CATEGORIES.find(([v]) => v === k) || [k, k])[1].replace(/ \(.*/, ""))} ${n}`).join(" · ") || "none"}</p></section>
          ${em.people.map((p, i) => `<section class="panel"><h3>${esc(words(p, i).plural)}</h3><p>${esc(p.table)} (id: ${esc(p.key)})${i === 0 ? " · the main kind of person" : ""}</p>
            <p>${linksOf(p).map((l) => `${esc(l.label)}${l.path.length > 1 ? ` <span class="muted">(${l.path.length} steps)</span>` : ""}: ${esc(l.on_erasure)}${l.hold ? ` (${esc(l.hold)})` : ""}`).join(" · ") || "No linked data"}</p></section>`).join("")}
          <section class="panel"><h3>Consent and erasure columns</h3><p>${Object.entries({ ...clean(d.consent), ...clean(p0.erasure) }).map(([k, v]) => `${esc(k.replace(/_/g, " "))}: ${esc(v)}`).join(" · ") || "none"}</p></section>
          ${S.edit ? `<section class="panel"><h3>Purposes, retention and breach rules</h3><p>Not changed by Edit setup: change them on the Consent, Retention and Breach pages.
            After applying, anything this edit makes out of date there is listed for you to fix.${Object.values(d.events || {}).some(Boolean) ? " Renamed alert events are the exception: they go into the breach rules as a new version." : ""}</p></section>`
          : `<section class="panel"><h3>Purposes and retention</h3><p>${purposes().length} purposes, ${rules().length} retention rules.
            ${S.rulesFrom === "reference" ? `Starting rules: the ${esc(S.discover?.reference?.name || "reference")} setup, unchanged.` : S.rulesFrom === "template" ? `Starting rules: built from the ${esc(tpl()?.name || "")} template and your answers.` : ""}
            ${em.people.length > 1 ? `<br><span class="muted">Retention and consent rules follow ${esc(plural().toLowerCase())} for now; the other kinds of people and their links appear on the Data map.</span>` : ""}</p></section>`}
          <section class="panel"><h3>Logs</h3><p>${d.client.logs.source === "log_service" ? `Sent to the log service as client <code>${esc(clientId())}</code> · ${Object.keys(d.log_mapping.fields || {}).length} fields mapped` : "Already in NigraniAI's shared log tables"}</p></section>
          <section class="panel"><h3>Alerts</h3><p>${(S.events?.events || Object.keys(d.events || {}).map((id) => ({ id, text: id }))).map((e) => `${esc(e.text)}: ${d.events?.[e.id] ? `<code>${esc(d.events[e.id])}</code>` : "<span class=\"muted\">not named, its check stays off</span>"}`).join("<br>") || "No event names needed"}</p></section>
          ${S.dry?.checks ? `<section class="panel ${S.dry.ready ? "ok" : "warn"}"><h3>Dry run</h3><p>${S.dry.ready ? `All ${S.dry.checks.length} checks passed.` : `${S.dry.checks.filter((c) => !c.ok).length} of ${S.dry.checks.length} checks failed; the pages they stand for will show it.`}
            ${(S.dry.plan?.pages || []).filter((p) => p.state !== "full").map((p) => `${esc(TITLE[p.id] || p.id)}: ${p.state === "limited" ? "limited" : "not available"}`).join(" · ")}</p></section>` : ""}
          <section class="panel ${issues.length ? "warn" : "ok"}"><h3>Checks</h3>${issues.length
            ? `<p>Fix these before ${S.edit ? "applying" : "activating"}:</p><ul class="disc-list">${issues.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
            : "<p>✓ Every table and column exists, and nothing is weaker than the law requires.</p>"}</section>
          ${S.edit ? `<section class="panel"><h3>Apply</h3>
            <label class="field"><span>What changed, in a few words <small>(kept with the version)</small></span><input type="text" id="applyNote" maxlength="200" placeholder="e.g. Guests added; D5 event renamed" value="${esc(S.note || "")}"></label>
            <p class="muted">Applying makes this version ${S.version + 1} and restarts the service as the changed setup (a few seconds). You can roll back from <b>Versions</b>.</p></section>` : ""}
        </div>`;
    },
  };


  const purposes = () => (S.draft.policy.purposes?.length ? S.draft.policy.purposes : (tpl()?.purposes || []));
  const rules = () => (S.draft.retention.rules?.length ? S.draft.retention.rules : (tpl()?.retention || []));
  const holdName = (id) => tpl()?.retention?.find((r) => r.id === id)?.name || "";

  function purposeRow(p, i) {
    return `<div class="purpose-row" data-purpose="${i}" data-id="${esc(p.id || "")}" data-cats="${esc((p.data_categories || []).join(","))}">
      <input type="text" name="p_name" value="${esc(p.name)}" required placeholder="Name" aria-label="Purpose name">
      <input type="text" name="p_desc" value="${esc(p.description)}" placeholder="Description" aria-label="Purpose description">
      <select name="p_basis" aria-label="Legal basis">
        <option value="consent" ${p.legal_basis !== "legitimate_use" ? "selected" : ""}>Consent (s.6)</option>
        <option value="legitimate_use" ${p.legal_basis === "legitimate_use" ? "selected" : ""}>Legitimate use (s.7)</option></select>
      <select name="p_consent" aria-label="How consent is given">
        <option value="notice" ${p.consent_type !== "opt_in" ? "selected" : ""}>Notice at sign-up</option>
        <option value="opt_in" ${p.consent_type === "opt_in" ? "selected" : ""}>Separate opt-in</option></select>
      ${S.draft.children?.age ? `<label class="check" title="Tracking, behavioural monitoring or targeted ads: never for children (DPDP s.9(3))"><input type="checkbox" name="p_tracking" ${(p.tracking ?? p.consent_type === "opt_in") ? "checked" : ""}> Tracking or ads</label>` : ""}
      <button type="button" class="btn ghost sm" data-act="remove-purpose" data-i="${i}" aria-label="Remove purpose">Remove</button>
    </div>`;
  }

  function retentionRow(r, i) {
    const added = r._new === true;           // a rule the admin added here; template rules keep their id and tables
    const lock = r.legal ? `<span class="dpdp-lock" title="Required by law${r.ref ? `: ${esc(r.ref)}` : ""}"><svg class="i"><use href="#i-lock"/></svg></span>` : "";
    const where = r.table_pattern || (r.type === "erasure" ? "on request" : r.type === "inactivity" ? "inactive accounts" : "");
    return `<div class="retention-row" data-rule="${i}">
      ${added ? `<input type="text" name="r_id" value="${esc(r.id)}" required placeholder="ID, e.g. A2" pattern="[A-Z][A-Z0-9]{0,7}" aria-label="Rule id">` : `<span class="muted">${esc(r.id)}</span>`}
      <input type="text" name="r_name" value="${esc(r.name)}" required placeholder="Name" aria-label="Rule name">
      ${added ? `<input type="text" name="r_table" value="${esc(r.table_pattern || "")}" required placeholder="Tables (pattern)" aria-label="Tables">` : `<span class="muted">${esc(where)}</span>`}
      <input type="number" name="r_n" value="${esc(r.keep?.n || 1)}" min="1" required style="width:70px" aria-label="Keep for">
      <select name="r_unit" aria-label="Unit">${[...new Set([...UNITS, r.keep?.unit || "days"])].map((u) => `<option ${r.keep?.unit === u ? "selected" : ""}>${u}</option>`).join("")}</select>
      ${r.type === "age" ? `<select name="r_action" aria-label="Then">${["delete", "anonymise", "review"].map((a) => `<option ${r.action === a ? "selected" : ""}>${a}</option>`).join("")}</select>` : ""}
      ${lock}
      ${r.legal ? "" : `<button type="button" class="btn ghost sm" data-act="remove-rule" data-i="${i}" aria-label="Remove rule">Remove</button>`}
    </div>`;
  }

  function renderDbFields(kind, mode) {
    const wrap = $("dbFields");
    const k = DB_KINDS.find((x) => x.value === kind);
    if (!k) { wrap.innerHTML = ""; return; }
    // Supabase: a read-only database login (recommended) or an API key.
    const m = k.modes ? (k.modes.find((x) => x.value === (mode || (S.conn?.kind === kind && S.conn.sb_mode))) || k.modes[0]) : null;
    const fields = m ? m.fields : k.fields;
    wrap.innerHTML = (m ? `<div class="field"><label>How NigraniAI signs in</label>${k.modes.map((x) =>
        `<label class="radio"><input type="radio" name="sb_mode" value="${x.value}" ${x === m ? "checked" : ""}><span>${esc(x.label)}</span></label>`).join("")}</div>` : "")
      + fields.map(([name, label, ph, type]) =>
      `<div class="field"><label>${label}</label><input type="${type}" name="${name}" value="${esc(S.conn?.kind === kind ? S.conn[name] || "" : "")}" placeholder="${esc(ph)}" required autocomplete="off" spellcheck="false"></div>`).join("");
  }

  function renderActivated(el) {
    const a = S.activated, holding = a.restarting && a.log_service?.key;
    el.innerHTML = `<div class="setup-shell"><div class="panel setup-body setup-done">
        <section class="panel ok"><h3>✓ ${esc(S.draft.client.name || "The client")} is activated${a.restarting && !holding ? " — starting its dashboard…" : ""}</h3>
          <p>Its client folder is <code>${esc(a.client_dir || "")}</code>.</p></section>
        ${activatedLogs(a.log_service)}
        ${holding ? `<p><button type="button" class="btn primary" data-act="key-done">I've copied the key: open the dashboard</button></p>` : ""}
        ${a.env_lines?.length ? `<section class="panel"><h3>Add to the new client's <code>.env</code></h3>
          <p class="muted">Fill in the placeholders with the read-only settings you tested; they were not saved anywhere.</p>
          <pre id="envLines">${esc(a.env_lines.join("\n"))}</pre>
          <button type="button" class="btn ghost" data-act="copy-env">Copy</button></section>` : ""}
        ${a.next ? `<section class="panel"><h3>Next</h3><p>${esc(a.next)}</p></section>` : ""}
        ${holding ? "" : `<p><a class="btn primary" href="#dashboard">Back to the dashboard</a></p>`}
      </div></div>`;
    if (a.log_service?.key && !a.restarting && !S.waitTimer && !S.wait?.arrived) startWait();
  }

  /* ---------- Logs: the client's API key from the log service ---------- */
  const SAMPLE_LINE = '{"@timestamp":"2026-12-23T10:00:00Z","log.level":"info","service.name":"api","message":"GET /orders 200"}';

  // Settings to paste, with the address filled in. Only the curl test carries the key itself; the others read it
  // from NIGRANI_LOG_KEY, so the key stays out of config files and code.
  function snippets(url, key) {
    let u;
    try { u = new URL(url); } catch { u = new URL("https://logs.example.com/ingest"); }
    const tls = u.protocol === "https:", port = u.port || (tls ? "443" : "80");
    return [
      ["Test with curl", `curl -X POST '${url}' \\\n  -H 'Authorization: Bearer ${key || "<API key>"}' \\\n  -H 'Content-Type: application/x-ndjson' \\\n  --data-binary '${SAMPLE_LINE}'`],
      ["Fluent Bit", `[OUTPUT]\n    Name    http\n    Match   *\n    Host    ${u.hostname}\n    Port    ${port}\n    URI     ${u.pathname}\n    Format  json_lines\n    tls     ${tls ? "On" : "Off"}\n    Header  Authorization Bearer \${NIGRANI_LOG_KEY}`],
      ["Vector", `[sinks.nigrani]\ntype = "http"\ninputs = ["app_logs"]\nuri = "${url}"\nencoding.codec = "json"\nframing.method = "newline_delimited"\nrequest.headers.Authorization = "Bearer \${NIGRANI_LOG_KEY}"`],
      ["Node.js", `// lines: an array of log objects\nawait fetch("${url}", {\n  method: "POST",\n  headers: { Authorization: \`Bearer \${process.env.NIGRANI_LOG_KEY}\`, "Content-Type": "application/x-ndjson" },\n  body: lines.map((l) => JSON.stringify(l)).join("\\n"),\n});`],
      ["Python", `# lines: a list of log dicts\nimport json, os, urllib.request\nreq = urllib.request.Request("${url}", data="\\n".join(json.dumps(l) for l in lines).encode(),\n    headers={"Authorization": "Bearer " + os.environ["NIGRANI_LOG_KEY"], "Content-Type": "application/x-ndjson"})\nurllib.request.urlopen(req, timeout=10)`],
    ];
  }

  // The key (shown once, when there is one) and where and how to send.
  function keyPanel(info) {
    const url = info.ingest_url || "https://<your NigraniAI log service>/ingest";
    return `<section class="panel log-box${info.key ? " ok" : ""}">
        ${info.key ? `<h4>API key for <code>${esc(clientId())}</code>: shown only once</h4>
          <div class="key-row"><code id="logKey" class="log-key">${esc(info.key)}</code><button type="button" class="btn primary sm" data-copy="logKey">Copy</button></div>
          <p class="muted"><b>Copy it now</b> and keep it in your apps' secret settings as <code>NIGRANI_LOG_KEY</code>. It isn't stored anywhere, so it can't be shown again; if it's lost, make a new key.</p>`
        : `<h4>API key</h4><p>The key ending <code>…${esc(info.key_hint || "")}</code> is in use.</p>`}
        <p>Send logs to <code>${esc(url)}</code></p>
        <div class="snippets">${snippets(url, info.key).map(([name, code], i) => `<details${i === 0 ? " open" : ""}><summary>${esc(name)}</summary>
          <pre id="snip${i}">${esc(code)}</pre><button type="button" class="btn ghost sm" data-copy="snip${i}">Copy</button></details>`).join("")}</div>
      </section>`;
  }

  // Supabase keeps its own API, auth and database logs; the log service can fetch them (SupabasePuller).
  // The project id is guessed from the connection; the access token is never typed here.
  function projectRef() {
    const c = S.conn || {};
    const m = String(c.supabase_url || "").match(/^https:\/\/([a-z0-9]{10,40})\.supabase\.co/i)
      || String(c.db_url || "").match(/\/\/[^.:@/]+\.([a-z0-9]{10,40})[:@]/i)
      || String(c.db_url || "").match(/@db\.([a-z0-9]{10,40})\.supabase\.co/i);
    return m ? m[1].toLowerCase() : "";
  }
  const tokenEnv = () => "NIGRANI_SUPABASE_TOKEN_" + clientId().toUpperCase().replace(/-/g, "_");

  function tokenHelp(env) {
    return `<p class="muted">Supabase only gives these logs to an <b>access token</b>, which is never typed into this wizard. Your NigraniAI admin makes one at
        <code>supabase.com/dashboard/account/tokens</code> and puts it on the log service's server, either as the environment variable <code>${esc(env)}</code>
        or as a file <code>config/secrets/${esc(env)}</code> holding only the token (readable by the log service alone). It's picked up within 30 seconds; no restart.</p>
      <p class="muted">Give the token the least access Supabase offers: this project only, logs read-only. A token with more access can manage every project its account can see, so if it can't be limited, make it from an account that is a member of this project only.</p>`;
  }

  function supabaseLogsBox() {
    const sb = S.draft.client.logs.supabase;
    const kind = S.conn?.kind || S.draft.client.database.kind;
    if (kind !== "supabase" && !sb) return "";
    const kinds = sb?.logs || ["api", "auth", "postgres"];
    const every = sb?.every_seconds || 60;
    const puller = S.edit ? S.logSvc?.supabase?.puller : null;
    return `<section class="panel log-box" id="sbLogsBox"><h4>4 · Your Supabase project's own logs (optional)</h4>
        <label class="check"><input type="checkbox" name="sb_on" ${sb ? "checked" : ""}><span>Also fetch this project's logs from Supabase: who signed in, API requests and database errors</span></label>
        <div id="sbOpts" ${sb ? "" : "hidden"}>
          <div class="grid-2">
            <label><span>Project id</span><input type="text" name="sb_ref" value="${esc(sb?.project_ref || projectRef())}" pattern="[a-z0-9]{10,40}" maxlength="40" placeholder="the abcd… in https://abcd….supabase.co" spellcheck="false"></label>
            <label><span>Fetch every</span><select name="sb_every">${[[30, "30 seconds"], [60, "minute"], [300, "5 minutes"], [900, "15 minutes"]].map(([v, l]) => `<option value="${v}" ${every === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          </div>
          <fieldset class="field"><legend>Which logs</legend>
            ${[["auth", "Sign-ins and accounts (auth)"], ["api", "API requests (edge)"], ["postgres", "Database errors and slow queries (postgres)"]].map(([v, l]) =>
              `<label class="check"><input type="checkbox" name="sb_kind" value="${v}" ${kinds.includes(v) ? "checked" : ""}><span>${l}</span></label>`).join("")}
          </fieldset>
          ${tokenHelp(sb?.token_env || tokenEnv())}
          <p id="sbPuller">${pullerText(puller)}</p>
        </div>
      </section>`;
  }

  // Edit setup: how the log service's Supabase puller for this client is doing.
  function pullerText(p) {
    if (!p) return "";
    return p.running
      ? `<span class="rt-pill ok">Fetching</span> ${p.last_success ? `last fetched ${esc(atText(p.last_success))}` : "first fetch on its way"} · ${(p.lines || 0).toLocaleString("en-IN")} lines${p.last_error ? ` · <span class="test-result bad">last error: ${esc(p.last_error)}</span>` : ""}`
      : `<span class="rt-pill bad">Not fetching yet</span> ${p.token_set ? "the log service starts it within 30 seconds" : "waiting for the access token on the log service's server"}`;
  }

  // After Activate: where the Supabase token goes (the log service fetches the logs once it's there).
  function activatedSupabase(ls) {
    const sb = ls?.supabase;
    if (!sb) return "";
    return `<section class="panel log-box"><h4>Supabase logs: one step left for your NigraniAI admin</h4>
        <p>The log service will fetch the <b>${esc(sb.logs.join(", "))}</b> logs of project <code>${esc(sb.project_ref)}</code> every ${esc(String(sb.every_seconds))} seconds once it has the access token.</p>
        ${tokenHelp(sb.token_env)}</section>`;
  }

  // Activate's answer about the log service (POST /api/setup/activate → log_service).
  function activatedLogs(ls) {
    if (!ls || ls.state === "not_used") return "";
    return activatedLogsMain(ls) + activatedSupabase(ls);
  }

  function activatedLogsMain(ls) {
    if (ls.state === "registered") return keyPanel(ls) + (ls.key && !S.activated.restarting ? waitPanel() : "");
    if (ls.state === "updated" || ls.state === "done") return `<section class="panel log-box"><h4>Logs</h4>
        <p><code>${esc(clientId())}</code> is registered with the log service; its key ends <code>…${esc(ls.key_hint || "")}</code>. Keys are shown only once: make a new one if you need it (the old one stops working).</p>
        <p><button type="button" class="btn ghost sm" data-act="log-newkey">Make a new key</button></p></section>`
      + (S.newKey ? keyPanel(S.newKey) + waitPanel() : "");
    if (ls.state === "failed") return `<section class="panel log-box warn"><h4>Logs: not connected yet</h4>
        <p>The client is activated, but registering it with the log service failed: ${esc(ls.error || "")}</p>
        <p><button type="button" class="btn primary sm" data-act="log-connect">Try again</button></p></section>`;
    return manualKeyBox(ls.problems);
  }

  // When this copy can't reach the log service's admin API: the key is made by hand.
  function manualKeyBox(problems) {
    return `<section class="panel log-box"><h4>Logs: make the API key by hand</h4>
        <p>This copy of NigraniAI isn't connected to the log service's admin API${problems?.length ? ` (${esc(problems.join("; "))})` : ""}, so your NigraniAI admin makes the key for <code>${esc(clientId())}</code>
          with <code>java -jar log-service.jar keygen ${esc(clientId())}</code>, adds it to the log service's <code>clients.json</code> with this client's <code>log-mapping.json</code>, and gives the key to you.</p>
        <p class="muted">To have the wizard do this, set <code>NIGRANI_LOG_SERVICE_ADMIN_URL</code> and <code>NIGRANI_LOG_SERVICE_ADMIN_TOKEN</code> in the dashboard's <code>.env</code>.</p></section>`;
  }

  // Edit setup › Logs: the key's state, with the buttons to change it.
  function editKeyBox() {
    const ls = S.logSvc, src = S.draft.client.logs.source;
    if (ls === undefined) { loadLogSvc(); return `<h4>3 · The API key</h4><p class="muted">Checking the log service…</p>`; }
    const head = `<h4>3 · The API key</h4>`;
    if (S.newKey) return head + `<p>New key made; the old one no longer works.</p>` + keyPanel(S.newKey) + waitPanel();
    if (!ls) return head + `<p>${src === "log_service" ? "Apply this edit: the client is registered with the log service then, and its key is shown once." : ""}</p>`;
    if (ls.configured === false) return manualKeyBox(ls.problems);
    if (ls.error) return head + `<p class="test-result bad">${esc(ls.error)}</p><p><button type="button" class="btn ghost sm" data-act="log-refresh">Check again</button></p>`;
    if (!ls.registered) return head + `<p><code>${esc(clientId())}</code> isn't registered with the log service yet.</p>
        <p><button type="button" class="btn primary sm" data-act="log-connect">Register and make a key</button></p>`;
    const last = [ls.last_accepted_at, ls.last_test_at].filter(Boolean).sort().pop();
    return head + `<p>Key ending <code>…${esc(ls.key_hint || "?")}</code>${ls.key_created_at ? `, made ${esc(atText(ls.key_created_at))}` : ""} ·
        ${ls.enabled ? `<span class="rt-pill ok">Accepting logs</span>` : `<span class="rt-pill bad">Not accepting logs</span>`}</p>
      <p class="muted">${(ls.accepted || 0).toLocaleString("en-IN")} lines${ls.accepted_test ? ` and ${ls.accepted_test} test lines` : ""} since the log service started${last ? `; newest ${esc(atText(last))}` : ""}${ls.rejected ? ` · ${ls.rejected} refused${ls.last_reject_reason ? ` (last: ${esc(ls.last_reject_reason)})` : ""}` : ""}.</p>
      <p class="log-btns"><button type="button" class="btn ghost sm" data-act="log-newkey">Make a new key</button>
        <button type="button" class="btn ghost sm" data-act="${ls.enabled ? "log-disable" : "log-enable"}">${ls.enabled ? "Stop accepting logs" : "Accept logs again"}</button></p>
      ${keyPanel({ key_hint: ls.key_hint, ingest_url: ls.ingest_url })}`;
  }

  async function loadLogSvc() {
    S.logSvc = null;
    try { S.logSvc = (await api("GET", "/log-status")).log_service || null; }
    catch (e) { S.logSvc = { error: e.message }; }
    const box = $("logKeyBox");
    if (box) box.innerHTML = editKeyBox();
    const sp = $("sbPuller");
    if (sp) sp.innerHTML = pullerText(S.logSvc?.supabase?.puller);
  }

  async function logKey(action) {
    if (action === "new_key" && !confirm("Make a new API key?\n\nThe old key stops working at once, so every app that sends logs needs the new one.")) return;
    if (action === "disable" && !confirm("Stop accepting this client's logs?\n\nLines sent with its key are refused until you accept them again. Stored logs stay.")) return;
    setBusy(true);
    showError("");
    try {
      const r = await api("POST", "/log-key", { action });
      if (r.key) {
        S.newKey = { key: r.key, key_hint: r.key_hint, ingest_url: r.ingest_url };
        if (S.activated?.log_service) S.activated.log_service = { ...S.activated.log_service, state: S.activated.log_service.state === "failed" ? "registered" : S.activated.log_service.state, ...S.newKey };
        startWait();
      } else if (action === "connect") {
        toast("Already registered: its log mapping was sent again. Make a new key if you need one.", true);
        if (S.activated?.log_service) S.activated.log_service = { state: "updated", key_hint: r.key_hint, ingest_url: r.ingest_url };
      } else {
        toast(action === "disable" ? "Logs are no longer accepted" : "Logs are accepted again", true);
      }
      if (S.edit && !S.activated) { S.logSvc = undefined; }
      render();
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  /* ---------- waiting for the first log line ---------- */
  function waitPanel() {
    const w = S.wait || {};
    return `<section class="panel log-box${w.arrived ? " ok" : ""}" id="logWait" aria-live="polite">${w.arrived
        ? `<h4>✓ Logs are arriving</h4><p>Newest line ${esc(atText(w.at))} · ${w.count.toLocaleString("en-IN")} line${w.count === 1 ? "" : "s"} so far.</p>`
        : `<h4>Waiting for the first log line…</h4><p class="muted">Send one with the key: the curl test above is quickest. This checks every 5 seconds${w.error ? `. Last check: ${esc(w.error)}` : ""}.</p>`}</section>`;
  }

  function startWait() {
    stopWait();
    S.wait = { since: Date.now(), arrived: false };
    S.waitTimer = setInterval(pollWait, 5000);
    setTimeout(pollWait, 800);
  }

  function stopWait() {
    if (S.waitTimer) clearInterval(S.waitTimer);
    S.waitTimer = null;
  }

  async function pollWait() {
    if (!S.wait || !$("logWait")) return stopWait();               // left this screen
    if (Date.now() - S.wait.since > 15 * 60 * 1000) { stopWait(); S.wait.error = "stopped after 15 minutes; check again from Edit setup › Logs"; return paintWait(); }
    try {
      const r = await api("GET", "/log-status");
      const ls = r.log_service || {};
      const n = ls.registered ? (ls.accepted || 0) + (ls.accepted_test || 0) : (r.lines_24h || 0);
      S.wait.error = ls.error || "";
      if (n > 0) { S.wait = { ...S.wait, arrived: true, count: n, at: r.last_line_at }; stopWait(); }
    } catch (e) { S.wait.error = e.message; }
    paintWait();
  }

  function paintWait() {
    const el = $("logWait");
    if (el) el.outerHTML = waitPanel();
  }

  /* ---------- reading each step ---------- */
  function formData(id) {
    const form = $(id);
    if (form && !form.checkValidity()) { form.reportValidity(); return null; }
    return form ? Object.fromEntries(new FormData(form)) : {};
  }

  function readRetention() {
    if (!document.querySelector("#retentionForm")) return;
    const srcP = purposes(), srcR = rules();
    S.draft.policy = { purposes: [...document.querySelectorAll("[data-purpose]")].map((row) => {
      const v = (n) => row.querySelector(`[name="${n}"]`)?.value?.trim() || "";
      const base = srcP[Number(row.dataset.purpose)] || {};
      return { ...base, id: row.dataset.id || undefined, name: v("p_name"), description: v("p_desc"), legal_basis: v("p_basis"),
               consent_type: v("p_consent"), data_categories: row.dataset.cats ? row.dataset.cats.split(",") : [],
               ...(row.querySelector('[name="p_tracking"]') ? { tracking: row.querySelector('[name="p_tracking"]').checked } : {}) };
    }) };
    S.draft.retention = { rules: [...document.querySelectorAll("[data-rule]")].map((row) => {
      const base = { ...(srcR[Number(row.dataset.rule)] || {}) };
      const v = (n) => row.querySelector(`[name="${n}"]`)?.value?.trim();
      if (v("r_id") !== undefined) base.id = v("r_id");
      if (v("r_table") !== undefined) base.table_pattern = v("r_table");
      base.name = v("r_name") || base.name;
      base.keep = { n: Math.max(1, parseInt(v("r_n"), 10) || 1), unit: v("r_unit") || "days" };
      if (v("r_action")) base.action = v("r_action");
      return base;
    }) };
  }

  /* ---------- Logs: the log service's mapping, previewed in this page ---------- */
  // NigraniAI's log fields (LogFormat.java), with a word on the required ones.
  const LOG_FIELDS = [["logged_at", "when (required)"], ["service", "which app (required)"], ["level", "INFO / WARN / ERROR (required)"],
    ["kind", "request, business, system… (required)"], ["message", "the text (required)"], ["event", "what happened, e.g. ORDER_PLACED"],
    ["trace_id", ""], ["http_method", ""], ["route", ""], ["http_status", ""], ["duration_ms", ""], ["actor_type", "customer, staff, system, anonymous"],
    ["actor_ref", "who did it"], ["data_category", ""], ["purpose", ""], ["consent_status", ""], ["severity", ""], ["risk_indicators", ""],
    ["source_file", ""], ["line_no", ""], ["details", "kept as extra detail"]];
  const KINDS = ["request", "business", "system", "error", "privacy", "security"];
  const COLUMNS = new Set([...LOG_FIELDS.map(([f]) => f), "is_demo", "scenario"]);
  const SERVER_OWNED = new Set(["id", "ingested_at", "pii_masked", "masked_pii_types", "processing_status"]);
  const DRY_SAMPLE = 20;
  const TITLE = { dashboard: "Dashboard", telemetry: "Log Telemetry", consent: "Consent & Purpose", datamap: "Data map", retention: "Retention",
                  breach: "Breach Response", anomaly: "Anomaly detection", readiness: "DPDP readiness", evidence: "Evidence & audit" };
  const clientId = () => S.draft.client.client_id || String(S.draft.client.name || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 63) || "<client id>";

  // Remove and return the value at a field name: the literal key first, then a dotted nested path.
  function take(o, path) {
    if (Object.prototype.hasOwnProperty.call(o, path)) { const v = o[path]; delete o[path]; return v; }
    if (!path.includes(".")) return undefined;
    const parts = path.split("."); let cur = o;
    for (const p of parts.slice(0, -1)) { if (!cur[p] || typeof cur[p] !== "object" || Array.isArray(cur[p])) return undefined; cur = cur[p]; }
    const last = parts[parts.length - 1];
    if (!(last in cur)) return undefined;
    const v = cur[last]; delete cur[last];
    return v;
  }
  function level(raw, lm) {
    const s = String(raw).trim(), m = (lm || {})[s.toLowerCase()];
    if (m) return m;
    const u = s.toUpperCase();
    if (["WARNING", "WARN"].includes(u)) return "WARN";
    if (["ERR", "ERROR", "FATAL", "SEVERE", "CRITICAL", "CRIT", "ALERT", "EMERGENCY", "PANIC"].includes(u)) return "ERROR";
    if (["INFO", "INFORMATION", "NOTICE", "DEBUG", "TRACE", "FINE", "FINER", "FINEST", "VERBOSE"].includes(u)) return "INFO";
    return u;
  }
  function when(v, tz) {
    if (typeof v === "number") return new Date(v > 1e12 ? v : v * 1000);
    let s = String(v).trim().replace(",", ".");
    if (/^\d{4}-\d\d-\d\d \d/.test(s)) s = s.replace(" ", "T");
    if (/^\d{4}-\d\d-\d\dT[\d:.]+$/.test(s) && (!tz || tz === "UTC")) s += "Z";   // no zone: the mapping's timezone (UTC unless set)
    return new Date(s);
  }
  // One line through the mapping and the main checks of LogMapper.map and LogValidator.finish.
  function mapLine(input, lm) {
    if (!input || typeof input !== "object" || Array.isArray(input)) return { reason: "not a JSON object" };
    const rest = JSON.parse(JSON.stringify(input)), out = {}, details = {};
    for (const [theirs, ours] of Object.entries(lm.fields || {})) {
      const v = take(rest, theirs);
      if (v === undefined || v === null) continue;
      if (ours === "details") Object.assign(details, typeof v === "object" && !Array.isArray(v) ? v : { [theirs]: v });
      else out[ours] = v;
    }
    for (const [k, v] of Object.entries(rest)) {
      if (v === null) continue;
      if (k === "details" && typeof v === "object") Object.assign(details, v);
      else if (k === "id") details.client_log_id = v;
      else if (COLUMNS.has(k) && !SERVER_OWNED.has(k)) { if (!(k in out)) out[k] = v; }
      else if (!SERVER_OWNED.has(k)) details[k] = v;
    }
    for (const [k, v] of Object.entries(lm.defaults || {})) if (out[k] == null) out[k] = v;
    for (const [k, m] of Object.entries(lm.value_map || {})) if (out[k] != null && typeof out[k] !== "object") out[k] = m[String(out[k]).toLowerCase()] ?? out[k];
    if (out.level != null) out.level = level(out.level, lm.level_map);
    if (out.kind != null) out.kind = String(out.kind).trim().toLowerCase();
    for (const f of ["logged_at", "service", "level", "kind", "message"]) if (out[f] == null) return { reason: `missing required field '${f}'` };
    const t = when(out.logged_at, lm.timezone);
    if (isNaN(t)) return { reason: "logged_at is not a valid time" };
    out.logged_at = t.toISOString();
    if (!["INFO", "WARN", "ERROR"].includes(out.level)) return { reason: `level must be INFO, WARN or ERROR (got '${out.level}'); add it under level names` };
    if (!KINDS.includes(out.kind)) return { reason: `kind must be one of ${KINDS.join(", ")} (got '${out.kind}')` };
    if (!String(out.service).trim() || String(out.service).length > 100) return { reason: "service must be 1-100 characters" };
    if (out.actor_type != null && !["customer", "system", "anonymous", "staff"].includes(out.actor_type)) return { reason: `actor_type must be customer, system, anonymous or staff (got '${out.actor_type}')` };
    if (typeof out.message !== "string") out.message = JSON.stringify(out.message);
    if (Object.keys(details).length) out.details = details;
    return { out };
  }
  function parseSample(text) {
    const lines = String(text || "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    if (lines.length === 1 && lines[0].startsWith("[")) { try { return JSON.parse(lines[0]).map((x) => ({ x })); } catch {} }
    return lines.slice(0, 200).map((l) => { try { return { x: JSON.parse(l) }; } catch { return { bad: "not valid JSON" }; } });
  }
  function testSample(fromForm = true) {
    if (fromForm) readLogForm();
    const items = parseSample(S.sampleText);
    if (!items.length) return showError("Paste at least one log line first.");
    showError("");
    const res = { total: items.length, accepted: 0, rejected: [], first: null, events: [] };
    items.forEach((it, i) => {
      const r = it.bad ? { reason: it.bad } : mapLine(it.x, S.draft.log_mapping);
      if (r.reason) return res.rejected.push({ line: i + 1, reason: r.reason });
      res.accepted++;
      res.first ||= r.out;
      if (r.out.event != null && !res.events.includes(String(r.out.event))) res.events.push(String(r.out.event));
    });
    res.events = res.events.slice(0, 30);
    S.sample = res;
    render();
  }
  // Mapping suggestions from the field names in the sample (common logger and shipper names).
  const GUESS = [[/^(@?timestamp|time|ts|date|datetime|logged_?at|eventtime)$/i, "logged_at"], [/^(log\.)?(level|severity|loglevel|lvl)$/i, "level"],
    [/^(service(\.name)?|app(_?name)?|application|component|logger(_name)?)$/i, "service"], [/^(msg|message|text|log)$/i, "message"],
    [/^(event(\.(name|action))?|action|event_?type|event_?name)$/i, "event"], [/^(event\.category|category|type|kind)$/i, "kind"],
    [/^(trace(\.|_)?id|traceid|request_?id|correlation_?id)$/i, "trace_id"], [/^(http\.)?(request\.)?method$/i, "http_method"],
    [/^(url\.path|path|route|endpoint|uri)$/i, "route"], [/^(http\.(response\.)?status(_code)?|status(_?code)?)$/i, "http_status"],
    [/^(duration(_?ms)?|latency(_?ms)?|response_?time|elapsed(_?ms)?)$/i, "duration_ms"], [/^(user(\.|_)?id|actor(_?id)?|customer_?id|uid)$/i, "actor_ref"]];
  function suggestMapping() {
    readLogForm();
    const items = parseSample(S.sampleText).filter((x) => x.x && typeof x.x === "object");
    if (!items.length) return showError("Paste a few JSON log lines first.");
    showError("");
    const keys = new Set();
    const walk = (o, pre) => Object.entries(o).forEach(([k, v]) => { const p = pre ? `${pre}.${k}` : k; if (v && typeof v === "object" && !Array.isArray(v) && !pre) walk(v, p); keys.add(p); });
    items.slice(0, 50).forEach((it) => walk(it.x, ""));
    const fields = { ...(S.draft.log_mapping.fields || {}) }, taken = new Set(Object.values(fields));
    // Many loggers write the log level as "severity", which is also NigraniAI's own (info … critical) field.
    const levelish = (v) => /^(trace|debug|info(rmation)?|notice|warn(ing)?|err(or)?|fatal|critical|crit|severe|alert|emergency|panic|verbose)$/i.test(String(v ?? ""));
    if (!keys.has("level") && !taken.has("level") && keys.has("severity") && !fields.severity
        && items.some((it) => levelish(it.x.severity) && !/^(info|critical)$/i.test(it.x.severity))) {   // "warning", "error"… are levels, not severities
      fields.severity = "level"; taken.add("level");
    }
    for (const k of keys) {
      if (COLUMNS.has(k) || fields[k]) continue;                 // already NigraniAI's name, or mapped
      const g = GUESS.find(([rx]) => rx.test(k));
      if (g && !taken.has(g[1]) && !keys.has(g[1])) { fields[k] = g[1]; taken.add(g[1]); }
    }
    S.draft.log_mapping.fields = fields;
    if (!S.draft.log_mapping.defaults?.kind && !taken.has("kind") && !keys.has("kind")) S.draft.log_mapping.defaults = { ...S.draft.log_mapping.defaults, kind: "system" };
    testSample(false);                             // the form still shows the old mapping: don't read it back
    toast(`${Object.keys(fields).length} fields mapped`, true);
  }
  // The Logs step as typed.
  function readLogForm() {
    const f = $("logsForm");
    if (!f) return;
    const src = f.querySelector('[name="log_source"]:checked')?.value || "guardrail_tables";
    S.draft.client.logs = { source: src };
    const on = f.querySelector('[name="sb_on"]');
    if (src === "log_service" && on?.checked) {
      S.draft.client.logs.supabase = {
        project_ref: f.querySelector('[name="sb_ref"]').value.trim().toLowerCase(),
        logs: [...f.querySelectorAll('[name="sb_kind"]:checked')].map((x) => x.value),
        every_seconds: Number(f.querySelector('[name="sb_every"]').value) || 60,
      };
    }
    S.sampleText = f.querySelector('[name="sample"]')?.value ?? S.sampleText;
    const lm = S.draft.log_mapping, fields = {}, levels = {};
    f.querySelectorAll("[data-map]").forEach((r) => { const t = r.querySelector('[name="m_theirs"]').value.trim(); if (t) fields[t] = r.querySelector('[name="m_ours"]').value; });
    f.querySelectorAll("[data-level]").forEach((r) => { const t = r.querySelector('[name="l_theirs"]').value.trim().toLowerCase(); if (t) levels[t] = r.querySelector('[name="l_ours"]').value; });
    const defaults = { ...(lm.defaults || {}) };
    const dk = f.querySelector('[name="d_kind"]')?.value, ds = f.querySelector('[name="d_service"]')?.value.trim();
    if (dk) defaults.kind = dk; else delete defaults.kind;
    if (ds) defaults.service = ds; else delete defaults.service;
    S.draft.log_mapping = { ...lm, fields, level_map: levels, defaults };
  }

  /* ---------- Pages & alerts, Dry run ---------- */
  async function loadEvents() {
    try { S.events = await api("GET", "/events"); }
    catch (e) { S.events = { events: [] }; showError(e.message); }
    if (ST()[S.step].id === "pages") render();
  }
  function readEvents() {
    const f = $("pagesForm");
    if (!f) return true;
    if (!f.checkValidity()) { f.reportValidity(); return false; }
    const ev = {};
    for (const e of S.events?.events || []) ev[e.id] = (f.querySelector(`[name="ev_${e.id}"]`)?.value || "").trim();
    S.draft.events = ev;
    return true;
  }
  async function runDry() {
    S.dry = { running: true };
    render();
    try { S.dry = await api("POST", "/dry-run", S.conn || {}); }
    catch (e) { S.dry = { error: e.message }; }
    if (ST()[S.step].id === "dryrun") render();
  }

  /* ---------- Scan review: a category for every personal column ---------- */
  // The scan's personal columns plus any the admin added, each with its category ("" = not personal data).
  function scanRows() {
    const pd = S.draft.entity_map.personal_data, seen = new Set(), rows = [];
    const at = (t, c) => pd.find((x) => x.table === t && x.column === c);
    for (const x of S.discover?.personal_columns || []) {
      if (x.kind === "consent" || x.kind === "erasure" || seen.has(`${x.table}.${x.column}`)) continue;
      seen.add(`${x.table}.${x.column}`);
      rows.push({ table: x.table, column: x.column, hint: (x.label || x.kind.replace(/_/g, " ")).toLowerCase(), why: (x.evidence || []).join("; "),
                  category: at(x.table, x.column)?.category || "" });
    }
    for (const x of pd) if (!seen.has(`${x.table}.${x.column}`)) { seen.add(`${x.table}.${x.column}`); rows.push({ table: x.table, column: x.column, hint: "added", category: x.category }); }
    return rows.sort((a, b) => a.table.localeCompare(b.table));
  }
  // The scan's suggestion for every personal column (first time, or after scanning again).
  function personalFromScan() {
    const out = [], seen = new Set();
    for (const x of S.discover?.personal_columns || []) {
      const k = `${x.table}.${x.column}`;
      if (x.kind === "consent" || x.kind === "erasure" || seen.has(k)) continue;
      seen.add(k);
      out.push({ table: x.table, column: x.column, category: x.category || KIND_CATEGORY[x.kind] || "other" });
    }
    return out;
  }
  function setCategory(t, c, cat) {
    const pd = S.draft.entity_map.personal_data, i = pd.findIndex((x) => x.table === t && x.column === c);
    if (!cat) { if (i >= 0) pd.splice(i, 1); }
    else if (i >= 0) pd[i].category = cat;
    else pd.push({ table: t, column: c, category: cat });
  }

  /* ---------- People ---------- */
  function newPerson(t, id) {
    return { id, table: t, key: has(t, "id") ? "id" : cols(t)[0]?.name || "",
             columns: clean({ name: guess(t, /^(full_)?name$|_name$/i), email: guess(t, /e_?mail/i), phone: guess(t, /phone|mobile/i), created_at: guess(t, /^created(_at)?$/i) }) };
  }
  // A person's links, sessions and activity go when its table changes or it is removed.
  function dropPersonData(pid) {
    const em = S.draft.entity_map;
    em.links = em.links.filter((x) => x.person !== pid);
    em.session_tables = em.session_tables.filter((x) => x.person !== pid);
    em.activity = em.activity.filter((x) => x.person !== pid);
    delete S.paths[pid];
    S.linksSet.delete(pid);
  }
  function renamePerson(from, to) {
    if (from === to) return;
    const em = S.draft.entity_map;
    for (const k of ["links", "session_tables", "activity"]) em[k].forEach((x) => { if (x.person === from) x.person = to; });
    if (S.paths[from]) { S.paths[to] = S.paths[from]; delete S.paths[from]; }
    if (S.linksSet.delete(from)) S.linksSet.add(to);
  }
  // The person cards as typed (Back, add, remove keep what was typed). A person keeps its links while its table
  // stays the same; its id follows its word ("Guest" -> "guest").
  function readPeople(validate) {
    const form = $("peopleForm");
    if (!form) return true;
    if (validate && !form.checkValidity()) { form.reportValidity(); return false; }
    const before = people(), out = [];
    form.querySelectorAll("[data-person]").forEach((card) => {
      const i = Number(card.dataset.person), v = (n) => card.querySelector(`[name="${n}"]`)?.value?.trim() || "";
      const t = v("table");
      if (!t) return;
      const old = before[i], same = !!old && old.table === t;
      const p = same ? { ...old } : newPerson(t, "");
      if (same) {                                   // a new table keeps the columns guessed for it
        p.key = v("key") || p.key;
        p.columns = clean({ name: v("col_name"), email: v("col_email"), phone: v("col_phone"), created_at: v("col_created_at") });
        const al = clean({ column: v("auth_column"), table: v("auth_table"), id: v("auth_id") || (v("auth_table") ? "id" : ""), created_at: v("auth_created") });
        if (al.column && al.table) p.auth_link = al; else delete p.auth_link;
      }
      if (i === 0) delete p.label; else p.label = { singular: v("singular"), plural: v("plural") };
      const base = i === 0 ? slug(singular()) : slug(p.label.singular || t);
      let id = base, n = 2;
      while (out.some((q) => q.id === id)) id = `${base.slice(0, 28)}_${n++}`;
      p.id = id;
      out.push({ p, src: same ? old.id : null });
    });
    const srcs = new Set(out.map((x) => x.src).filter(Boolean));
    for (const p of before) if (!srcs.has(p.id)) dropPersonData(p.id);             // removed, or a new table
    out.forEach((x, i) => x.src && renamePerson(x.src, `__${i}`));                  // two steps, so ids can swap
    out.forEach((x, i) => x.src && renamePerson(`__${i}`, x.p.id));
    S.draft.entity_map.people = out.map((x) => x.p);
    return true;
  }
  // Their name, email and phone columns are personal data.
  function personColumnsArePersonal() {
    for (const p of people()) for (const [role, cat] of [["name", "name"], ["email", "contact"], ["phone", "contact"]]) {
      const c = p.columns?.[role];
      if (c && !S.draft.entity_map.personal_data.some((x) => x.table === p.table && x.column === c)) setCategory(p.table, c, cat);
    }
  }

  /* ---------- Linked data: suggested paths to each person ---------- */
  async function loadPaths(force = false) {
    const jobs = people().map(async (p) => {
      const key = pathsKey(p);
      if (!force && S.paths[p.id]?.key === key && !S.paths[p.id].error) return;
      S.paths[p.id] = { key, loading: true };
      try {
        const r = await api("POST", "/paths", { table: p.table, key: p.key, ...(p.auth_link ? { auth_link: p.auth_link } : {}) });
        S.paths[p.id] = { key, paths: r.paths || [] };
      } catch (e) { S.paths[p.id] = { key, error: e.message }; }
    });
    render();
    await Promise.all(jobs);
    for (const p of people()) if (!S.linksSet.has(p.id) && S.paths[p.id]?.paths) defaultLinks(p);
    if (ST()[S.step].id === "linked") render();
  }
  // First time: every suggested table ticked, named and set up from the template's hints.
  function defaultLinks(p) {
    const em = S.draft.entity_map, hints = tpl()?.table_hints || [], used = new Set();
    for (const s of S.paths[p.id].paths) {
      if (SESSION_RX.test(s.table) && !em.session_tables.some((x) => x.person === p.id)) {
        em.session_tables.push({ person: p.id, path: s.path, ...clean({ revoked: has(s.table, "revoked") ? "revoked" : "", expires_at: has(s.table, "expires_at") ? "expires_at" : "", created_at: has(s.table, "created_at") ? "created_at" : "" }) });
        if (has(s.table, "created_at")) em.activity.push({ person: p.id, path: s.path, time: "created_at", label: "Sign-in" });
        continue;
      }
      const h = hints.find((x) => new RegExp(x.pattern, "i").test(s.table));
      let label = h?.label || s.label || titleOf(s.table);
      if (used.has(label)) label = `${label} (${titleOf(s.table)})`;
      used.add(label);
      em.links.push({ person: p.id, label, path: s.path, on_erasure: h?.on_erasure || "report", ...(h?.hold ? { hold: h.hold } : {}) });
      if (h?.activity && has(s.table, "created_at")) em.activity.push({ person: p.id, path: s.path, time: "created_at", label });
    }
    S.linksSet.add(p.id);
  }
  // One row per suggested path or chosen link: {key, path, kind: "link" | "session", link?, session?, activity?}.
  function linkRows(p) {
    const em = S.draft.entity_map, rows = [], seen = new Set();
    const add = (path, label) => {
      const key = pathKey(path);
      if (seen.has(key)) return;
      seen.add(key);
      const session = em.session_tables.find((x) => x.person === p.id && pathKey(x.path) === key);
      rows.push({ key, path, label, session: !!session || (SESSION_RX.test(path[0].table) && !em.links.some((l) => l.person === p.id && pathKey(l.path) === key)),
                  sessionOn: !!session, link: em.links.find((l) => l.person === p.id && pathKey(l.path) === key),
                  activity: em.activity.find((a) => a.person === p.id && pathKey(a.path) === key) });
    };
    em.links.filter((l) => l.person === p.id).forEach((l) => add(l.path, l.label));
    em.session_tables.filter((x) => x.person === p.id).forEach((x) => add(x.path, "Sign-in sessions"));
    (S.paths[p.id]?.paths || []).forEach((s) => add(s.path, s.label || titleOf(s.table)));
    return rows;
  }
  function linkRow(p, r) {
    const t = r.path[0].table, on = r.session ? r.sessionOn : !!r.link, l = r.link || {};
    const hops = `<span class="hops" title="${esc(hopsTitle(r.path))}">${esc(hopsText(r.path))}${r.path.length > 1 ? ` · ${r.path.length} steps` : ""}</span>`;
    const actSel = `<select name="activity" aria-label="Counts as activity"><option value="">Not a sign of activity</option>${timeCols(t).map((c) => `<option value="${esc(c)}" ${r.activity?.time === c ? "selected" : ""}>Activity: ${esc(c)}</option>`).join("")}</select>`;
    if (r.session) return `<div class="link-row session${on ? "" : " off"}" data-key="${esc(r.key)}" data-kind="session">
        <label class="link-pick"><input type="checkbox" name="on" ${on ? "checked" : ""}><b>Sign-in sessions</b></label>
        ${hops}<span class="muted">Revoked when someone is erased</span>${actSel}</div>`;
    const hold = l.on_erasure === "keep" ? `<span class="muted link-hold">Held by ${esc(l.hold || "no legal rule in this template")}${holdName(l.hold) ? ` (${esc(holdName(l.hold))})` : ""}</span>` : "";
    return `<div class="link-row${on ? "" : " off"}" data-key="${esc(r.key)}" data-kind="link">
        <label class="link-pick"><input type="checkbox" name="on" ${on ? "checked" : ""} aria-label="Include ${esc(t)}"><input type="text" name="label" value="${esc(l.label || r.label)}" maxlength="60" aria-label="Name shown on pages"></label>
        ${hops}
        <select name="on_erasure" aria-label="On erasure">
          ${[["delete", "Delete the rows"], ["anonymise", "Anonymise the rows"], ["keep", "Keep (legal hold)"], ["report", "Only report how many remain"]].map(([v, x]) => `<option value="${v}" ${(l.on_erasure || "report") === v ? "selected" : ""}>${x}</option>`).join("")}
        </select>${actSel}${hold}</div>`;
  }
  // The Linked data step as ticked and typed.
  function readLinks() {
    const em = S.draft.entity_map;
    document.querySelectorAll("[data-person-links]").forEach((sec) => {
      const pid = sec.dataset.personLinks, p = people().find((x) => x.id === pid);
      if (!p) return;
      const rows = linkRows(p), links = [], sessions = [];
      let acts = em.activity.filter((a) => a.person !== pid);
      const mine = em.activity.filter((a) => a.person === pid), keys = new Set(rows.map((r) => r.key));
      acts = acts.concat(mine.filter((a) => !keys.has(pathKey(a.path))));        // activity on paths not shown here stays
      sec.querySelectorAll("[data-key]").forEach((row) => {
        const r = rows.find((x) => x.key === row.dataset.key);
        if (!r) return;
        const v = (n) => row.querySelector(`[name="${n}"]`);
        const on = v("on").checked, actCol = v("activity")?.value || "";
        if (!on) return;
        if (row.dataset.kind === "session") {
          const old = em.session_tables.find((x) => x.person === pid && pathKey(x.path) === r.key), t = r.path[0].table;
          sessions.push(old || { person: pid, path: r.path, ...clean({ revoked: has(t, "revoked") ? "revoked" : "", expires_at: has(t, "expires_at") ? "expires_at" : "", created_at: has(t, "created_at") ? "created_at" : "" }) });
          if (actCol) acts.push({ ...(r.activity || { person: pid, path: r.path, label: "Sign-in" }), time: actCol });
          return;
        }
        const label = v("label").value.trim() || titleOf(r.path[0].table), oe = v("on_erasure").value;
        const old = r.link || {};
        const link = { person: pid, label, path: r.path, on_erasure: oe };
        if (oe === "keep") link.hold = old.on_erasure === "keep" && old.hold ? old.hold : tpl()?.retention?.find((x) => x.type === "legal_minimum")?.id;
        if (!link.hold) delete link.hold;
        links.push(link);
        if (actCol) acts.push({ ...(r.activity || { person: pid, path: r.path, label }), time: actCol });
      });
      em.links = em.links.filter((l) => l.person !== pid).concat(links);
      em.session_tables = em.session_tables.filter((x) => x.person !== pid).concat(sessions);
      em.activity = acts;
    });
  }
  function linkProblems() {
    for (const p of people()) {
      const labels = S.draft.entity_map.links.filter((l) => l.person === p.id).map((l) => l.label.toLowerCase());
      const dup = labels.find((x, i) => labels.indexOf(x) !== i);
      if (dup) return `Two links of ${words(p, people().indexOf(p)).plural.toLowerCase()} are both named "${dup}". Give each its own name.`;
      if (S.draft.entity_map.session_tables.filter((x) => x.person === p.id).length > 1) return "Tick at most one sign-in sessions table for each kind of person.";
    }
    return "";
  }

  // The template's reference setup (e.g. the ShopSmart demo shop), when the database matches it. It sets the main
  // person and its links; other kinds of people and the categories from Scan review stay. With mergeFirst, the
  // columns chosen on People win over the reference's.
  function applyReference(mergeFirst = false) {
    const ref = S.discover.reference, old = S.draft.entity_map, p0 = old.people[0];
    // A version 2 reference (several kinds of people, link paths: the hotel) is used as it is.
    const v2 = ref.entity_map?.config_version === 2;
    const em = v2 ? { ...EMPTY_EM(), ...JSON.parse(JSON.stringify(ref.entity_map)) } : v1ToV2(ref.entity_map, singular());
    if (mergeFirst && p0) em.people[0] = { ...em.people[0], ...p0, id: em.people[0].id, ...(v2 ? { label: em.people[0].label } : {}), erasure: em.people[0].erasure };
    const others = old.people.slice(1).filter((p) => !em.people.some((q) => q.table === p.table || q.id === p.id)), ids = new Set(others.map((p) => p.id));
    em.people.push(...others);
    for (const k of ["links", "session_tables", "activity"]) em[k].push(...old[k].filter((x) => ids.has(x.person)));
    em.personal_data = old.personal_data;
    S.draft.entity_map = em;
    S.draft.consent = { ...ref.consent };
    if (ref.events) S.draft.events = { ...ref.events, ...clean(S.draft.events) };   // the reference's event names, unless named already
    if (ref.log_mapping) { const lm = { ...ref.log_mapping }; delete lm.config_version; S.draft.log_mapping = lm; }
    delete S.paths[em.people[0].id];
    S.linksSet.add(em.people[0].id);                                   // its links are chosen: other suggestions start unticked
  }
  const refTable = () => { const r = S.discover?.reference; return r?.match ? (r.entity_map?.principal?.table || r.entity_map?.people?.[0]?.table || null) : null; };

  // Consent and erasure columns of the main person, suggested from their names.
  function guessConsent() {
    const p = first();
    if (!p) return;
    const t = p.table, d = S.draft;
    p.erasure ||= {};
    d.consent.notice_version ||= guess(t, /notice.*version|terms.*version/i);
    d.consent.consented_at ||= guess(t, /consent(ed)?_at/i);
    p.erasure.marketing_column ||= guess(t, /marketing|opt_?in/i);
    p.erasure.requested_at ||= guess(t, /deletion_requested|erasure_requested/i);
    p.erasure.erased_at ||= guess(t, /erased_at|deleted_at/i);
  }

  async function saveStep() {
    const id = ST()[S.step].id;
    const d = S.draft;
    if (noScan() && SCAN_STEPS[id]) {
      // Edit setup without a scan: these answers stay as they are.
    } else if (S.edit && id === "connect" && ![...document.querySelectorAll("#dbFields input")].some((x) => x.value.trim())) {
      S.conn = null; S.connOk = false; S.readOnly = null;       // no connection: the steps keep the live tables
    } else if (S.edit && id === "dryrun" && !S.conn && !MOCK) {
      // Edit setup without a connection: the dry run is skipped.
    } else if (id === "company") {
      const f = formData("companyForm"); if (!f) return false;
      const t = S.templates.find((x) => x.id === f.template);
      d.client = { ...d.client, name: f.name.trim(), template: f.template, industry: f.template, description: f.description.trim() || t?.description || "",
                   principal_label: { singular: f.singular.trim(), plural: f.plural.trim() } };
      const p = first();
      if (p) { const was = p.id; p.id = slug(singular()); renamePerson(was, p.id); }   // the main person's id follows the word
    } else if (id === "connect") {
      if (!formData("connectForm")) return false;
      const apiKey = S.conn?.kind === "supabase" && S.conn.sb_mode === "api";
      const supabaseOk = apiKey && S.connOk && S.ack;
      if (S.readOnly !== true && !supabaseOk) {
        showError(apiKey && S.connOk ? "Confirm that NigraniAI only reads with this key, or use a read-only database user."
                                                         : "Test the connection with a read-only user first.");
        return false;
      }
      d.client.database = { ...d.client.database, kind: S.conn.kind };
    } else if (id === "scan") {
      if (!S.discover) { showError("The scan hasn't finished yet."); return false; }
      const ref = refTable();
      if (ref && (!first() || first().table === ref) && !S.linksSet.has(first()?.id)) applyReference();   // otherwise the admin picks on People
      personColumnsArePersonal();
    } else if (id === "people") {
      if (!readPeople(true)) return false;
      if (!people().length) { showError(`Choose the table that holds your ${plural().toLowerCase()}.`); return false; }
      const ref = refTable();
      if (ref && first().table === ref && !S.linksSet.has(first().id)) applyReference(true);   // the reference shop's people table: its answers
      personColumnsArePersonal();
      guessConsent();
    } else if (id === "linked") {
      if (people().some((p) => !S.paths[p.id] || S.paths[p.id].loading)) { showError("Still finding the tables; wait a moment."); return false; }
      readLinks();
      const bad = linkProblems();
      if (bad) { showError(bad); return false; }
    } else if (id === "consent") {
      const f = formData("consentForm"); if (!f) return false;
      const p = first();
      d.consent = { notice_version: f.notice_version, consented_at: f.consented_at };
      d.children = readChildren(f);
      p.erasure = clean({ requested_at: f.requested_at, erased_at: f.erased_at, marketing_column: f.marketing_column,
                          anonymised_name: p.columns?.name ? f.anonymised_name : undefined });
    } else if (id === "retention") {
      if (!formData("retentionForm")) return false;
      readRetention();
    } else if (id === "logs") {
      if (!formData("logsForm")) return false;
      readLogForm();
    } else if (id === "pages") {
      if (!readEvents()) return false;
    } else if (id === "dryrun") {
      const r = S.dry;
      if (!r || r.running) { showError("Wait for the dry run to finish."); return false; }
      if (r.error || r.problems?.length) { showError("The dry run couldn't check your data: fix what it says first."); return false; }
    }
    if (id !== "dryrun") S.dry = null;          // the draft changed: run the dry run again
    await saveDraft();
    return true;
  }

  /* ---------- actions ---------- */
  async function next() {
    if (S.busy) return;
    showError("");
    setBusy(true);
    try {
      if (!await saveStep()) return;
      if (S.step < ST().length - 1) { S.step++; skipNoScan(1); render(); }
      else if (S.edit) await applyEdit();
      else await activate();
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  // Keep what was typed on the step being left.
  function keepTyped() {
    const id = ST()[S.step].id;
    if (id === "retention") readRetention();
    if (id === "people") readPeople(false);
    if (id === "linked") readLinks();
    if (id === "logs") readLogForm();
    if (id === "pages" && $("pagesForm")) { const ev = {}; for (const e of S.events?.events || []) ev[e.id] = ($("pagesForm").querySelector(`[name="ev_${e.id}"]`)?.value || "").trim(); S.draft.events = ev; }
  }
  const pathsKey = (p) => `${p.table}.${p.key}|${p.auth_link ? `${p.auth_link.table}.${p.auth_link.id}` : ""}`;
  const needsPaths = (p) => p.table && (!S.paths[p.id] || (!S.paths[p.id].loading && S.paths[p.id].key !== pathsKey(p)));
  // Edit setup without a connection: Next and Back pass over the steps that need a scan.
  function skipNoScan(dir) { while (noScan() && SCAN_STEPS[ST()[S.step]?.id] && S.step > 0 && S.step < ST().length - 1) S.step += dir; }
  // Edit setup: open any step. The step being left is checked and saved first, as Next does.
  async function goTo(i) {
    if (S.busy || i === S.step) return;
    showError("");
    setBusy(true);
    try { if (await saveStep()) { S.step = i; render(); } }
    catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }
  // Another page opens Edit setup at the step that fixes something (the page plan's fix_step).
  const FIX_STEP = { links: "linked" };
  function openAt(fixStep) { S.jump = FIX_STEP[fixStep] || fixStep; }

  function back() {
    if (S.busy || S.step === 0) return;
    keepTyped();
    S.step--; skipNoScan(-1); render();
  }

  function pickPrincipal(t) {
    S.draft.entity_map.people = [newPerson(t, slug(singular()))];
    render();
  }

  async function runDiscover() {
    if (!S.conn && !MOCK) { showError("Go back to Connect database and test the connection first."); return; }
    setBusy(true);
    try {
      S.discover = await api("POST", "/discover", { ...(S.conn || {}), template: S.draft.client.template });
      // Columns this scan found that the last one didn't get its suggested category; the admin's choices stay.
      const before = new Set((S.prevScan?.personal_columns || []).map((x) => `${x.table}.${x.column}`)), pd = S.draft.entity_map.personal_data;
      for (const x of personalFromScan()) if (!before.has(`${x.table}.${x.column}`) && !pd.some((y) => y.table === x.table && y.column === x.column)) pd.push(x);
      S.prevScan = null;
      render();
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  async function testConnection() {
    const form = $("connectForm");
    if (!form.checkValidity()) return form.reportValidity();
    S.conn = Object.fromEntries(new FormData(form));
    setBusy(true);
    showError("");
    const el = $("testResult");
    try {
      const res = await api("POST", "/test-db", S.conn);
      S.readOnly = res.read_only === true;
      S.connOk = !!res.ok;
      S.ack = false;
      $("ackBox").hidden = !(f_kind() === "supabase" && S.conn.sb_mode === "api" && res.ok && !S.readOnly);
      el.hidden = false;
      el.className = `test-result ${res.ok && S.readOnly ? "ok" : "bad"}`;
      el.textContent = !res.ok ? `✗ ${(res.problems || []).join(" ") || "Could not connect"}`
        : S.readOnly ? "✓ Connected, read-only" : res.read_only === false ? "✗ Connected, but this user can write"
        : `? Connected, but read-only access could not be confirmed. ${(res.problems || []).join(" ")}`;
      const apiKey = f_kind() === "supabase" && S.conn.sb_mode === "api";
      $("readOnlyHelp").hidden = res.read_only !== false || apiKey;
      if (res.read_only === false) $("roSql").textContent = res.read_only_sql || "";
      // Supabase login: tables whose rows this login can't see (row-level security, or no read permission).
      const hidden = (res.tables_blocked || []).filter((x) => x.why !== "unknown");
      $("rlsHelp").hidden = !(res.ok && res.fix_sql && hidden.length);
      if (!$("rlsHelp").hidden) {
        $("rlsText").textContent = `${hidden.length} table${hidden.length === 1 ? "" : "s"} (${hidden.slice(0, 6).map((x) => x.table).join(", ")}${hidden.length > 6 ? ", …" : ""}) ` +
          "would show no rows: Supabase's row-level security or a missing permission hides them from this login. Pages would wrongly say there is nothing there.";
        $("rlsSql").textContent = res.fix_sql;
      }
      if (S.readOnly) S.discover = null;          // a new connection: discover again
    } catch (e) { S.readOnly = null; el.hidden = true; showError(e.message); }
    finally { setBusy(false); }
  }

  const f_kind = () => S.conn?.kind || "";

  async function checkLogs() {
    setBusy(true);
    showError("");
    try {
      readLogForm();
      await saveDraft(S.step);                   // the server answers for the log source chosen here
      const res = await api("GET", "/log-status");
      const el = $("logCheckResult");
      el.hidden = false;
      const ls = res.log_service || {};
      const since = res.counted_by === "log_service" ? res.lines_since_start || 0 : 0;
      el.className = `test-result ${res.lines_24h || since ? "ok" : "bad"}`;
      const at = res.last_line_at ? new Date(res.last_line_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "";
      el.textContent = ls.error ? `The log service can't be asked: ${ls.error}`
        : res.counted_by === "log_service" ? (since ? `✓ ${since.toLocaleString("en-IN")} lines since the log service started; newest ${at}.` : `No lines yet for ${res.client_id || clientId()}. That's expected until your apps send with their API key.`)
        : ls.registered === false && !S.activated ? `${res.client_id || clientId()} isn't registered with the log service yet: that happens when you ${S.edit ? "apply this edit" : "activate"}.`
        : res.readable === false ? `This copy of NigraniAI can't read the log service's store yet, so lines for ${res.client_id || clientId()} can't be counted here. They will show on the dashboard once it is set up (LOG_STORE=clickhouse).`
        : res.lines_24h ? `✓ ${res.lines_24h.toLocaleString("en-IN")} lines in the last 24 hours; newest ${at}.`
        : `No lines in the last 24 hours${at ? ` (newest ${at})` : ""}. That's expected until your apps send with their API key.`;
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  async function activate() {
    if ((S.problems || []).length || S.baseline?.issues?.length) { render(); showError("Fix the checks listed above first."); return; }
    S.activated = await api("POST", "/activate", S.conn ? { connection: S.conn, acknowledged_full_access: !!S.ack } : {});
    toast("Client activated", true);
    render();
    if (S.activated.restarting && !S.activated.log_service?.key) waitForRestart();   // with a key: after the admin copied it
  }

  /* ---------- Edit setup: apply, versions, rollback ---------- */
  function editTabs() {
    if (!S.edit) return "";
    return `<div class="setup-tabs" role="tablist">
        <button type="button" role="tab" data-tab="change" aria-selected="${S.tab === "change"}" class="${S.tab === "change" ? "on" : ""}">Change setup</button>
        <button type="button" role="tab" data-tab="versions" aria-selected="${S.tab === "versions"}" class="${S.tab === "versions" ? "on" : ""}">Versions</button>
      </div>`;
  }

  async function applyEdit() {
    if ((S.problems || []).length || S.baseline?.issues?.length) { render(); showError("Fix the checks listed above first."); return; }
    S.note = ($("applyNote")?.value || "").trim();
    const res = await api("POST", "/apply", S.note ? { note: S.note } : {});
    S.applied = { kind: "apply", ...res };
    render();
    if (res.restarting && !res.log_key) waitForRestart(true);          // with a key: after the admin copied it
  }

  async function loadVersions() {
    try { S.versions = await api("GET", "/versions"); }
    catch (e) { S.versions = { error: e.message }; }
    if (S.tab === "versions") render();
  }

  async function rollback(n) {
    if (!confirm(`Roll back to version ${n}?\n\nIts setup becomes the live setup again, as version ${(S.versions?.current || S.version) + 1}. The service restarts. Rules edited on the Consent, Retention and Breach pages are not changed.`)) return;
    S.busy = true;
    try {
      const res = await api("POST", "/rollback", { version: n });
      S.applied = { kind: "rollback", to: n, ...res };
      render();
      if (res.restarting && !res.log_key) waitForRestart(true);
    } catch (e) { toast(e.message); }
    finally { S.busy = false; }
  }

  const atText = (at) => (at ? new Date(at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "");
  const changeList = (c) => (c?.length ? `<ul class="ver-changes">${c.map((x) => `<li><code>${esc(x)}</code></li>`).join("")}</ul>` : `<p class="muted">No changes recorded.</p>`);

  function renderVersions(el) {
    const v = S.versions;
    el.innerHTML = `<div class="setup-shell"><header class="setup-head">${editTabs()}
        <h2>Versions of ${esc(S.draft.client.name)}'s setup</h2>
        <p class="muted">Every apply and rollback is kept. Rolling back makes an older version live again as a new version, so nothing is lost.</p></header>
      <div class="setup-content">${!v ? `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading versions…</p></div>`
        : v.error ? `<div class="panel setup-error" role="alert">${esc(v.error)}</div>`
        : !v.versions.length ? `<ol class="ver-list"><li class="panel ver live"><div class="ver-head"><b>Version 1</b> <span class="rt-pill ok">Live</span></div>
            <p>The setup as it was activated. It hasn't been edited yet: each apply adds a version here, and you can roll back to any of them.</p></li></ol>`
        : `<ol class="ver-list">${v.versions.map((x) => `<li class="panel ver${x.version === v.current ? " live" : ""}">
            <div class="ver-head"><b>Version ${x.version}</b>${x.version === v.current ? ' <span class="rt-pill ok">Live</span>' : ""}
              <span class="muted">${esc(atText(x.at))}${x.by ? ` · ${esc(x.by)}` : ""}</span>
              ${x.version === v.current ? "" : `<button type="button" class="btn ghost sm" data-rollback="${x.version}">Roll back to this</button>`}</div>
            <p>${esc(x.note || "")}${x.restored ? ` <span class="muted">(version ${x.restored} restored)</span>` : ""}</p>
            ${x.version === 1 && !x.changes?.length ? "" : `<details${x.version === v.current ? " open" : ""}><summary>${x.changes?.length || 0} change${x.changes?.length === 1 ? "" : "s"} from the version before</summary>${changeList(x.changes)}</details>`}
          </li>`).join("")}</ol>`}</div></div>`;
  }

  function renderApplied(el) {
    const a = S.applied, back = a.back;
    el.innerHTML = `<div class="setup-shell"><div class="panel setup-body setup-done">
        <section class="panel ok"><h3>✓ ${a.kind === "rollback" ? `Rolled back to version ${esc(a.to)}: now version ${esc(a.version)}` : `Version ${esc(a.version)} applied`}${back ? "" : " — restarting the service…"}</h3>
          ${back ? `<p>The service is running the new setup.</p>` : `<p class="muted">The page reloads by itself when the service is back.</p>`}</section>
        ${a.log_key && !back ? keyPanel(a.log_key) + `<p><button type="button" class="btn primary" data-act="key-done-edit">I've copied the key: reload</button></p>` : ""}
        <section class="panel"><h3>What changed</h3>${changeList(a.changes)}</section>
        ${a.review?.length ? `<section class="panel warn"><h3>Check these pages</h3><p class="muted">Rules edited on their own pages are never rewritten. This edit made these out of date:</p>
          <ul class="disc-list">${a.review.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></section>` : ""}
        ${back ? `<p><a class="btn primary" href="#dashboard">Back to the dashboard</a></p>` : ""}
      </div></div>`;
  }

  async function waitForRestart(edit = false) {
    if (edit) {
      // Edit setup: the service restarts as the same client about 1.5 s after answering, so wait for it to go
      // away first, then for it to answer again; then reload so every page reads the new setup and page plan.
      await new Promise((r) => setTimeout(r, 2500));
      for (let i = 0; i < 60; i++) {
        try {
          const h = await (await fetch(`${BASE}/api/health`, { cache: "no-store" })).json();
          if (h.ok) {
            const { log_key, ...done } = S.applied;           // never keep a key, even for this tab
            sessionStorage.setItem("nigrani.setupDone", JSON.stringify(done));
            location.hash = "#setup"; location.reload(); return;
          }
        } catch {}
        await new Promise((r) => setTimeout(r, 1000));
      }
      toast("The service did not come back: check its terminal");
      return;
    }
    // The service restarts as the new client (demo copies); open the dashboard when it is back.
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        const h = await (await fetch(`${BASE}/api/health`, { cache: "no-store" })).json();
        if (h.ok && !h.setup_required) { location.hash = "#dashboard"; location.reload(); return; }
      } catch {}
    }
    toast("The service did not come back: check its terminal");
  }

  function copy(id) {
    navigator.clipboard?.writeText($(id)?.textContent || "").then(() => toast("Copied", true), () => toast("Copy failed: select the text instead"));
  }

  function bind() {
    if (S.bound) return;
    S.bound = true;
    const root = $("setupBody");
    root.addEventListener("click", (e) => {
      const c = e.target.closest("[data-copy]");
      if (c) return copy(c.dataset.copy);
      const b = e.target.closest("[data-act], [data-principal], [data-goto], [data-tab], [data-rollback]");
      if (!b || S.busy) return;
      if (b.dataset.tab) { if (S.tab === "change" && $("stepBody")) keepTyped(); S.tab = b.dataset.tab; if (S.tab === "versions") { S.versions = null; loadVersions(); } return render(); }
      if (b.dataset.rollback) return rollback(Number(b.dataset.rollback));
      if (b.dataset.goto !== undefined) return goTo(Number(b.dataset.goto));
      if (b.dataset.principal) return pickPrincipal(b.dataset.principal);
      const act = b.dataset.act, i = Number(b.dataset.i);
      if (act === "next") return next();
      if (act === "rediscover" && !S.conn && S.edit) return showError("Go back to Connect database and enter the read-only settings to scan again.");
      if (act === "back") return back();
      if (act === "test") return testConnection();
      if (act === "copy-sql") return copy("roSql");
      if (act === "copy-fix") return copy("rlsSql");
      if (act === "rescan-now") return rescanAct("/rescan", {}, "Scanned");
      if (act === "rescan-confirm") return rescanAct("/rescan/confirm", { all: true }, "Changes confirmed");
      if (act === "copy-env") return copy("envLines");
      if (act === "rediscover") { S.prevScan = S.discover; S.discover = null; return render(); }
      if (act === "scan-add") {
        const f = $("scanAdd"), t = f.t.value, c = f.c.value;
        if (!t || !c) return showError("Choose a table and a column to add.");
        showError(""); setCategory(t, c, f.k.value); return render();
      }
      if (act === "add-person") {
        readPeople(false);
        if (people().length >= MAX_PEOPLE) return;
        people().push({ id: "", table: "", key: "", columns: {}, label: { singular: "", plural: "" } });
        return render();
      }
      if (act === "remove-person") {
        readPeople(false);
        const p = people()[i];
        if (p && i > 0) { people().splice(i, 1); dropPersonData(p.id); }
        return render();
      }
      if (act === "check-logs") return checkLogs();
      if (act === "log-connect") return logKey("connect");
      if (act === "log-newkey") return logKey("new_key");
      if (act === "log-disable") return logKey("disable");
      if (act === "log-enable") return logKey("enable");
      if (act === "log-refresh") { S.logSvc = undefined; const box = $("logKeyBox"); if (box) box.innerHTML = editKeyBox(); return; }
      if (act === "key-done") { b.disabled = true; return waitForRestart(); }
      if (act === "key-done-edit") { b.disabled = true; return waitForRestart(true); }
      if (act === "test-sample") return testSample(true);
      if (act === "suggest-map") return suggestMapping();
      if (act === "run-dry") return runDry();
      if (["add-map", "remove-map", "add-level", "remove-level"].includes(act)) {
        readLogForm();                                     // keep what was typed
        const lm = S.draft.log_mapping;
        if (act === "add-map") lm.fields = { ...lm.fields, "": "message" };
        if (act === "remove-map") lm.fields = Object.fromEntries(Object.entries(lm.fields).filter((_, j) => j !== i));
        if (act === "add-level") lm.level_map = { ...lm.level_map, "": "INFO" };
        if (act === "remove-level") lm.level_map = Object.fromEntries(Object.entries(lm.level_map).filter((_, j) => j !== i));
        return render();
      }
      if (["add-purpose", "remove-purpose", "add-rule", "remove-rule"].includes(act)) {
        readRetention();                                   // keep what was typed
        if (act === "add-purpose") S.draft.policy.purposes.push({ name: "", description: "", legal_basis: "consent", consent_type: "notice", data_categories: [] });
        if (act === "remove-purpose") S.draft.policy.purposes.splice(i, 1);
        if (act === "add-rule") S.draft.retention.rules.push({ _new: true, id: "", name: "", type: "age", table_pattern: "", keep: { n: 30, unit: "days" }, action: "review", legal: false, needs_legal_review: false });
        if (act === "remove-rule") S.draft.retention.rules.splice(i, 1);
        return render();
      }
    });
    root.addEventListener("change", (e) => {
      const t = e.target;
      if (t.id === "ackFull") { S.ack = t.checked; return; }
      if (t.id === "auditKind") return loadAudit(t.value);
      if (t.id === "dbKind") { S.readOnly = null; S.connOk = false; return renderDbFields(t.value); }
      if (t.name === "sb_mode") { S.readOnly = null; S.connOk = false; S.ack = false; return renderDbFields("supabase", t.value); }
      if (t.closest("#connectForm")) { S.readOnly = null; S.connOk = false; S.ack = false; return; }   // changed settings must be tested again
      if (t.dataset.cat !== undefined) {                                  // Scan review: a column's category
        const [tb, c] = t.dataset.cat.split("|");
        setCategory(tb, c, t.value);
        t.closest(".scan-row")?.classList.toggle("off", !t.value);
        return;
      }
      if (t.id === "scanAddTable") {
        $("scanAddCol").innerHTML = `<option value="">Column…</option>${cols(t.value).map((c) => `<option>${esc(c.name)}</option>`).join("")}`;
        return;
      }
      if (t.dataset.personTable !== undefined) { readPeople(false); return render(); }   // a new table: its columns
      if (t.closest(".link-row")) {                                       // Linked data
        const row = t.closest(".link-row");
        if (t.name === "on") row.classList.toggle("off", !t.checked);
        if (t.name === "on_erasure") { readLinks(); return render(); }      // shows or hides the legal hold
        return;
      }
      if (t.id === "tplPick") {
        const tp = S.templates.find((x) => x.id === t.value);
        const f = $("companyForm");
        if (tp && f && !f.singular.value) { f.singular.value = tp.principal_label.singular; f.plural.value = tp.principal_label.plural; }
        S.draft.policy = {}; S.draft.retention = {};                      // a new template: start from its rules
        return;
      }
      if (t.name === "log_source") $("logServiceOpts").hidden = t.value !== "log_service";
      if (t.name === "sb_on") $("sbOpts").hidden = !t.checked;
    });
  }

  /* ---------- init ---------- */
  async function show() {
    bind();
    $("setupBody").innerHTML = `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading…</p></div>`;
    try {
      if (MOCK) await loadFixtures();
      S.templates = await api("GET", "/templates");
      const st = await api("GET", "/state");
      S.edit = st.mode === "edit";
      if (S.edit) {
        S.version = st.version || 1; S.edited = !!st.edited; S.applied = null;
        const done = sessionStorage.getItem("nigrani.setupDone");       // back after an apply or a rollback
        if (done) { sessionStorage.removeItem("nigrani.setupDone"); try { S.applied = { ...JSON.parse(done), back: true }; } catch {} }
      }
      if (st.client && Object.keys(st.client).length) {
        S.draft = fromState(st);
        S.discover = st.discover || S.mockFixtures.discover || null;
        S.step = Math.min(Math.max(0, st.step || 0), ST().length - 1);
        if (!MOCK && S.step > 1 && !S.discover) S.step = 1;          // nothing discovered yet: go back to Connect
        if (st.done && !S.edit) S.activated = { client_dir: st.activated?.client_dir || "", next: "This draft was already activated.",
          ...(st.activated?.log_service ? { log_service: { state: "done", key_hint: st.activated.log_service.key_hint } } : {}) };
        if (S.edit) {
          if (!st.edited) S.step = 0;
          if (!S.discover && S.step > 1) S.step = Math.max(0, ST().findIndex((x) => x.id === "logs"));   // no scan: those steps are skipped
          const j = S.jump ? ST().findIndex((x) => x.id === S.jump) : -1;
          if (j >= 0) { S.step = j; S.tab = "change"; }
          S.jump = null;
        }
      }
    } catch (e) {
      $("setupBody").innerHTML = `<div class="panel setup-error" role="alert">${esc(e.message)}</div>`;
      return;
    }
    render();
  }

  return { show, openAt };
})();
