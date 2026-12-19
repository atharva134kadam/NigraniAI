/* Setup — onboarding wizard for any client (root user only; the server checks every call).
   Steps: Company → Connect database → Scan review → People → Linked data → Consent & rights →
   Purposes & retention → Logs → Review & activate. The draft is saved after every step
   (PUT /api/setup/draft) and a refresh resumes it (GET /api/setup/state).
   The draft's entity map is version 2 (contract C6): one or more kinds of people, links that reach a person
   through up to 4 tables (suggested by POST /api/setup/paths), and a category for every personal column.
   Database settings stay in this page's memory only: they are sent with test-db and discover,
   never saved in the draft. Activation shows the .env lines to add instead.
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
    { id: "review", title: "Review & activate", icon: "i-key" },
  ];
  // [field name sent to the server, label, placeholder, input type]
  const DB_KINDS = [
    { value: "supabase", label: "Supabase", fields: [["supabase_url", "Project URL", "https://<project>.supabase.co", "url"], ["service_key", "Read-only key", "", "password"]] },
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
  const EMPTY = () => ({ client: { principal_label: {}, database: {}, logs: {} }, entity_map: EMPTY_EM(), consent: {}, events: {},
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
  };

  /* ---------- API (real or mock) ---------- */
  async function loadFixtures() {
    for (const n of ["state", "test-db", "discover", "templates", "draft", "activate", "log-status", "paths"]) {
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
      principal_label: c.principal_label || { singular: c.singular || "", plural: c.plural || "" },
      database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
      logs: { source: c.logs?.source || st.log_mapping?.source || "guardrail_tables" },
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

  async function saveDraft() {
    const d = S.draft, em = d.entity_map;
    const people = em.people.map((p) => {
      const x = { ...p, columns: clean(p.columns) };
      if (!x.auth_link?.table) delete x.auth_link;
      if (x.erasure) { x.erasure = clean(x.erasure); if (!Object.keys(x.erasure).length) delete x.erasure; }
      return x;
    });
    const res = await api("PUT", "/draft", { ...d, step: Math.min(S.step + 1, STEPS.length - 1), consent: clean(d.consent),   // resume on the next step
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
    el.innerHTML = `
      <div class="setup-shell">
        <header class="setup-head">
          <div class="setup-progress" role="progressbar" aria-valuenow="${S.step + 1}" aria-valuemin="1" aria-valuemax="${STEPS.length}" aria-label="Setup progress">
            ${STEPS.map((s, i) => `
              <div class="setup-step${i === S.step ? " active" : ""}${i < S.step ? " done" : ""}">
                <span class="setup-step-num">${i + 1}</span>
                <span class="setup-step-title">${esc(s.title)}</span>
                <svg class="setup-step-icon"><use href="#${s.icon}"/></svg>
              </div>`).join("")}
          </div>
          <h2>Set up a client${S.draft.client.name ? `: ${esc(S.draft.client.name)}` : ""}${MOCK ? ' <span class="cp-tag">demo data</span>' : ""}</h2>
        </header>
        <div class="setup-content"><div id="stepBody" class="panel setup-body"></div></div>
        <footer class="setup-foot">
          <div id="stepError" class="setup-error" role="alert" hidden></div>
          <div class="setup-actions">
            <button type="button" id="btnBack" class="btn ghost" data-act="back" ${S.step === 0 ? "disabled" : ""}>Back</button>
            <button type="button" id="btnNext" class="btn primary" data-act="next">${S.step === STEPS.length - 1 ? "Activate" : "Next"}</button>
          </div>
        </footer>
      </div>`;
    const id = STEPS[S.step].id;
    $("stepBody").innerHTML = steps[id]();
    if (id === "connect") renderDbFields($("dbKind").value);
    if (id === "scan" && !S.discover) runDiscover();
    if (id === "linked" && people().some(needsPaths)) loadPaths();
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

  const select = (name, options, value, { required = false, none = "Select…" } = {}) =>
    `<select name="${name}" ${required ? "required" : ""}><option value="">${esc(none)}</option>${options.map((o) =>
      `<option value="${esc(o)}" ${o === value ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;

  /* ---------- Steps ---------- */
  const steps = {
    company: () => {
      const c = S.draft.client;
      return `<form id="companyForm" class="setup-fields">
        <div class="field"><label>Company name</label><input type="text" name="name" value="${esc(c.name)}" required maxlength="120" autocomplete="organization"></div>
        <div class="field"><label>Industry template</label>
          <select name="template" id="tplPick" required><option value="">Select…</option>
            ${S.templates.map((t) => `<option value="${esc(t.id)}" ${c.template === t.id ? "selected" : ""}>${esc(t.name)} — ${esc(t.description)}</option>`).join("")}
          </select></div>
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
        <p class="muted">Use a <b>read-only</b> database user. These settings stay in this page only: they are not saved, and you add them to the new client's <code>.env</code> after activating.</p>
        <div class="field"><label>Database</label>
          <select name="kind" id="dbKind" required><option value="">Select…</option>
            ${DB_KINDS.map((k) => `<option value="${k.value}" ${(S.conn?.kind || S.draft.client.database.kind) === k.value ? "selected" : ""}>${k.label}</option>`).join("")}
          </select></div>
        <div id="dbFields"></div>
        <div class="field">
          <button type="button" class="btn primary" data-act="test">Test connection</button>
          <span id="testResult" class="test-result${S.readOnly ? " ok" : ""}" ${S.readOnly ? "" : "hidden"}>${S.readOnly ? "✓ Connected, read-only" : ""}</span>
        </div>
        <div id="ackBox" class="readonly-help" ${S.conn?.kind === "supabase" && S.connOk && !S.readOnly ? "" : "hidden"}>
          <h4>Supabase keys can't be limited to reading</h4>
          <p>NigraniAI only ever reads your database: it sends GET requests only, and never stores the key outside this copy's <code>.env</code>.</p>
          <label class="radio"><input type="checkbox" id="ackFull" ${S.ack ? "checked" : ""}><span>I understand; use this key, read-only by NigraniAI's own rule</span></label>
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
          <p class="muted">Found <b>${d.tables?.length || 0}</b> tables. <b>${pd.length}</b> columns are marked as personal data; the scan judged them from their names, without reading any values.
            Check each category, and mark anything it got wrong (a product's or a room's name, say) as not personal data.
            <br><span class="muted">Contact is email, phone and address; Other is age, gender, photos and the like; Free text is notes and comments that may hold anything.</span>
            <button type="button" class="btn ghost sm" data-act="rediscover">Scan again</button></p>
          <div class="scan-tables">
            ${Object.entries(byTable).map(([t, rs]) => `<section class="scan-table">
              <h4><code>${esc(t)}</code><span class="muted">${rs.filter((r) => r.category).length} of ${rs.length} personal</span></h4>
              ${rs.map((r) => `<div class="scan-row${r.category ? "" : " off"}"><code>${esc(r.column)}</code><span class="scan-hint" title="What the scan thought it was">${esc(r.hint)}</span>${catSelect(r)}</div>`).join("")}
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
            <ul class="disc-list">${(d.tables || []).map((t) => `<li>${esc(t.name)} (${t.columns?.length || 0} columns) ${t.personal ? '<span class="cp-tag warn">Personal data</span>' : ""}</li>`).join("")}</ul></details>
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
          ${!ps.length && cands.length ? `<div class="people-cands"><span>Tables that look like people, best guess first:</span>${cands.map((c) => `<button type="button" class="btn ghost sm" data-principal="${esc(c.table)}" title="${esc(c.reason)}">${esc(c.table)}</button>`).join("")}<small class="muted">A guess from column names: check it's really a table of people, not of rooms or products.</small></div>` : ""}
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
      const src = S.draft.client.logs.source;
      return `<form id="logsForm" class="setup-fields">
          <fieldset class="field"><legend>How do your application logs reach NigraniAI?</legend>
            <label class="radio"><input type="radio" name="log_source" value="log_service" ${src === "log_service" ? "checked" : ""}><span>Our apps send them to the NigraniAI log service</span></label>
            <label class="radio"><input type="radio" name="log_source" value="guardrail_tables" ${src !== "log_service" ? "checked" : ""}><span>They are already in NigraniAI's log tables</span></label>
          </fieldset>
          <div id="logServiceOpts" ${src !== "log_service" ? "hidden" : ""}>
            <p class="muted">Your apps send log lines to the log service's <code>POST /ingest</code> (port 8095 by default) with an API key, which the NigraniAI admin makes with <code>java -jar log-service.jar keygen &lt;client id&gt;</code> (see <code>log-service/README.md</code>).</p>
            <label class="field"><span>Your field names → NigraniAI's (optional, JSON)</span>
              <textarea name="field_mapping" placeholder='{"ts": "logged_at", "msg": "message"}' rows="4">${esc(JSON.stringify(S.draft.log_mapping.fields || {}, null, 2))}</textarea></label>
            <label class="field"><span>Your level names → INFO / WARN / ERROR (optional, JSON)</span>
              <textarea name="level_map" placeholder='{"warning": "WARN"}' rows="2">${esc(JSON.stringify(S.draft.log_mapping.level_map || {}, null, 2))}</textarea></label>
          </div>
          <div class="field">
            <button type="button" class="btn ghost" data-act="check-logs">Check logs are arriving</button>
            <span id="logCheckResult" class="test-result" hidden></span>
          </div>
        </form>`;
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
            !S.connOk ? "go back to Connect database and test it again (the connection is never saved)" : S.readOnly ? "tested, read-only" : "tested; NigraniAI only reads (confirmed)"}</p></section>
          <section class="panel"><h3>Personal data</h3><p>${em.personal_data.length} columns: ${Object.entries(cats).map(([k, n]) => `${esc((CATEGORIES.find(([v]) => v === k) || [k, k])[1].replace(/ \(.*/, ""))} ${n}`).join(" · ") || "none"}</p></section>
          ${em.people.map((p, i) => `<section class="panel"><h3>${esc(words(p, i).plural)}</h3><p>${esc(p.table)} (id: ${esc(p.key)})${i === 0 ? " · the main kind of person" : ""}</p>
            <p>${linksOf(p).map((l) => `${esc(l.label)}${l.path.length > 1 ? ` <span class="muted">(${l.path.length} steps)</span>` : ""}: ${esc(l.on_erasure)}${l.hold ? ` (${esc(l.hold)})` : ""}`).join(" · ") || "No linked data"}</p></section>`).join("")}
          <section class="panel"><h3>Consent and erasure columns</h3><p>${Object.entries({ ...clean(d.consent), ...clean(p0.erasure) }).map(([k, v]) => `${esc(k.replace(/_/g, " "))}: ${esc(v)}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Purposes and retention</h3><p>${purposes().length} purposes, ${rules().length} retention rules.
            ${S.rulesFrom === "reference" ? `Starting rules: the ${esc(S.discover?.reference?.name || "reference")} setup, unchanged.` : S.rulesFrom === "template" ? `Starting rules: built from the ${esc(tpl()?.name || "")} template and your answers.` : ""}
            ${em.people.length > 1 ? `<br><span class="muted">Retention and consent rules follow ${esc(plural().toLowerCase())} for now; the other kinds of people and their links appear on the Data map.</span>` : ""}</p></section>
          <section class="panel"><h3>Logs</h3><p>${d.client.logs.source === "log_service" ? "Sent to the log service" : "Already in NigraniAI's log tables"}</p></section>
          <section class="panel ${issues.length ? "warn" : "ok"}"><h3>Checks</h3>${issues.length
            ? `<p>Fix these before activating:</p><ul class="disc-list">${issues.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
            : "<p>✓ Every table and column exists, and nothing is weaker than the law requires.</p>"}</section>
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

  function renderDbFields(kind) {
    const wrap = $("dbFields");
    const k = DB_KINDS.find((x) => x.value === kind);
    wrap.innerHTML = !k ? "" : k.fields.map(([name, label, ph, type]) =>
      `<div class="field"><label>${label}</label><input type="${type}" name="${name}" value="${esc(S.conn?.kind === kind ? S.conn[name] || "" : "")}" placeholder="${esc(ph)}" required autocomplete="off" spellcheck="false"></div>`).join("");
  }

  function renderActivated(el) {
    const a = S.activated;
    el.innerHTML = `<div class="setup-shell"><div class="panel setup-body setup-done">
        <section class="panel ok"><h3>✓ ${esc(S.draft.client.name || "The client")} is activated${a.restarting ? " — starting its dashboard…" : ""}</h3>
          <p>Its client folder is <code>${esc(a.client_dir || "")}</code>.</p></section>
        ${a.env_lines?.length ? `<section class="panel"><h3>Add to the new client's <code>.env</code></h3>
          <p class="muted">Fill in the placeholders with the read-only settings you tested; they were not saved anywhere.</p>
          <pre id="envLines">${esc(a.env_lines.join("\n"))}</pre>
          <button type="button" class="btn ghost" data-act="copy-env">Copy</button></section>` : ""}
        ${a.next ? `<section class="panel"><h3>Next</h3><p>${esc(a.next)}</p></section>` : ""}
        <p><a class="btn primary" href="#dashboard">Back to the dashboard</a></p>
      </div></div>`;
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
               consent_type: v("p_consent"), data_categories: row.dataset.cats ? row.dataset.cats.split(",") : [] };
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

  /* ---------- Scan review: a category for every personal column ---------- */
  // The scan's personal columns plus any the admin added, each with its category ("" = not personal data).
  function scanRows() {
    const pd = S.draft.entity_map.personal_data, seen = new Set(), rows = [];
    const at = (t, c) => pd.find((x) => x.table === t && x.column === c);
    for (const x of S.discover?.personal_columns || []) {
      if (x.kind === "consent" || x.kind === "erasure" || seen.has(`${x.table}.${x.column}`)) continue;
      seen.add(`${x.table}.${x.column}`);
      rows.push({ table: x.table, column: x.column, hint: x.kind.replace(/_/g, " "), category: at(x.table, x.column)?.category || "" });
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
      out.push({ table: x.table, column: x.column, category: KIND_CATEGORY[x.kind] || "other" });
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
    if (STEPS[S.step].id === "linked") render();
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
    const em = v1ToV2(ref.entity_map, singular());
    if (mergeFirst && p0) em.people[0] = { ...em.people[0], ...p0, id: em.people[0].id, erasure: em.people[0].erasure };
    const others = old.people.slice(1), ids = new Set(others.map((p) => p.id));
    em.people.push(...others);
    for (const k of ["links", "session_tables", "activity"]) em[k].push(...old[k].filter((x) => ids.has(x.person)));
    em.personal_data = old.personal_data;
    S.draft.entity_map = em;
    S.draft.consent = { ...ref.consent };
    if (ref.log_mapping) { const lm = { ...ref.log_mapping }; delete lm.config_version; S.draft.log_mapping = lm; }
    delete S.paths[em.people[0].id];
    S.linksSet.add(em.people[0].id);                                   // its links are chosen: other suggestions start unticked
  }
  const refTable = () => S.discover?.reference?.match ? S.discover.reference.entity_map?.principal?.table : null;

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
    const id = STEPS[S.step].id;
    const d = S.draft;
    if (id === "company") {
      const f = formData("companyForm"); if (!f) return false;
      const t = S.templates.find((x) => x.id === f.template);
      d.client = { ...d.client, name: f.name.trim(), template: f.template, industry: f.template, description: f.description.trim() || t?.description || "",
                   principal_label: { singular: f.singular.trim(), plural: f.plural.trim() } };
      const p = first();
      if (p) { const was = p.id; p.id = slug(singular()); renamePerson(was, p.id); }   // the main person's id follows the word
    } else if (id === "connect") {
      if (!formData("connectForm")) return false;
      const supabaseOk = S.conn?.kind === "supabase" && S.connOk && S.ack;
      if (S.readOnly !== true && !supabaseOk) {
        showError(S.conn?.kind === "supabase" && S.connOk ? "Confirm that NigraniAI only reads with this key, or use a read-only database user."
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
      p.erasure = clean({ requested_at: f.requested_at, erased_at: f.erased_at, marketing_column: f.marketing_column,
                          anonymised_name: p.columns?.name ? f.anonymised_name : undefined });
    } else if (id === "retention") {
      if (!formData("retentionForm")) return false;
      readRetention();
    } else if (id === "logs") {
      const f = formData("logsForm"); if (!f) return false;
      d.client.logs = { source: f.log_source };
      if (f.log_source === "log_service") {
        try {
          d.log_mapping = { ...d.log_mapping, fields: JSON.parse(f.field_mapping || "{}"), level_map: JSON.parse(f.level_map || "{}") };
        } catch { showError('The mappings must be valid JSON, e.g. {"ts": "logged_at"}.'); return false; }
      }
    }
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
      if (S.step < STEPS.length - 1) { S.step++; render(); }
      else await activate();
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  // Keep what was typed on the step being left.
  function keepTyped() {
    const id = STEPS[S.step].id;
    if (id === "retention") readRetention();
    if (id === "people") readPeople(false);
    if (id === "linked") readLinks();
  }
  const pathsKey = (p) => `${p.table}.${p.key}|${p.auth_link ? `${p.auth_link.table}.${p.auth_link.id}` : ""}`;
  const needsPaths = (p) => p.table && (!S.paths[p.id] || (!S.paths[p.id].loading && S.paths[p.id].key !== pathsKey(p)));
  function back() {
    if (S.busy || S.step === 0) return;
    keepTyped();
    S.step--; render();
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
      $("ackBox").hidden = !(f_kind() === "supabase" && res.ok && !S.readOnly);
      el.hidden = false;
      el.className = `test-result ${res.ok && S.readOnly ? "ok" : "bad"}`;
      el.textContent = !res.ok ? `✗ ${(res.problems || []).join(" ") || "Could not connect"}`
        : S.readOnly ? "✓ Connected, read-only" : res.read_only === false ? "✗ Connected, but this user can write"
        : `? Connected, but read-only access could not be confirmed. ${(res.problems || []).join(" ")}`;
      $("readOnlyHelp").hidden = res.read_only !== false || f_kind() === "supabase";
      if (res.read_only === false) $("roSql").textContent = res.read_only_sql || "";
      if (S.readOnly) S.discover = null;          // a new connection: discover again
    } catch (e) { S.readOnly = null; el.hidden = true; showError(e.message); }
    finally { setBusy(false); }
  }

  const f_kind = () => S.conn?.kind || "";

  async function checkLogs() {
    setBusy(true);
    showError("");
    try {
      const res = await api("GET", "/log-status");
      const el = $("logCheckResult");
      el.hidden = false;
      el.className = `test-result ${res.lines_24h ? "ok" : "bad"}`;
      el.textContent = res.lines_24h ? `✓ ${res.lines_24h} lines in the last 24 hours; newest ${res.last_line_at}.`
        : `No lines in the last 24 hours${res.last_line_at ? ` (newest ${res.last_line_at})` : ""}.`;
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  async function activate() {
    if ((S.problems || []).length || S.baseline?.issues?.length) { render(); showError("Fix the checks listed above first."); return; }
    S.activated = await api("POST", "/activate", S.conn ? { connection: S.conn, acknowledged_full_access: !!S.ack } : {});
    toast("Client activated", true);
    render();
    if (S.activated.restarting) waitForRestart();
  }

  async function waitForRestart() {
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
      const b = e.target.closest("[data-act], [data-principal]");
      if (!b || S.busy) return;
      if (b.dataset.principal) return pickPrincipal(b.dataset.principal);
      const act = b.dataset.act, i = Number(b.dataset.i);
      if (act === "next") return next();
      if (act === "back") return back();
      if (act === "test") return testConnection();
      if (act === "copy-sql") return copy("roSql");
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
      if (t.id === "dbKind") { S.readOnly = null; S.connOk = false; return renderDbFields(t.value); }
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
      if (st.client && Object.keys(st.client).length) {
        S.draft = fromState(st);
        S.discover = st.discover || S.mockFixtures.discover || null;
        S.step = Math.min(Math.max(0, st.step || 0), STEPS.length - 1);
        if (!MOCK && S.step > 1 && !S.discover) S.step = 1;          // nothing discovered yet: go back to Connect
        if (st.done) S.activated = { client_dir: st.activated?.client_dir || "", next: "This draft was already activated." };
      }
    } catch (e) {
      $("setupBody").innerHTML = `<div class="panel setup-error" role="alert">${esc(e.message)}</div>`;
      return;
    }
    render();
  }

  return { show };
})();
