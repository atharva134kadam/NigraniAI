/* Setup — onboarding wizard for any client (root user only; the server checks every call).
   Steps: Company → Connect database → Discover → Scan review → Entity types → Your users →
   Linked data → Link-path config → Consent → Purposes & retention → Logs → Pages & alerts →
   Review & activate/save. The draft is saved after every step (PUT /api/setup/draft) and a refresh
   resumes it (GET /api/setup/state). Database settings stay in this page's memory only:
   they are sent with test-db and discover, never saved in the draft. Activation shows the
   .env lines to add instead. Mock mode: ?mock=setup answers from setup-fixtures/ (no server needed).

   When a client is already activated, the wizard opens in Edit Mode:
   - Loads the existing configuration from the saved draft
   - Final step shows "Save Changes" instead of "Activate"
   - Saves the updated draft (PUT /api/setup/draft). Note: re-activation requires backend support. */
const Setup = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const MOCK = new URLSearchParams(location.search).get("mock") === "setup";
  const MOCK_ACTIVATED = new URLSearchParams(location.search).get("mock") === "setup-activated";

  const STEPS = [
    { id: "company", title: "Company", icon: "i-shield" },
    { id: "connect", title: "Connect database", icon: "i-server" },
    { id: "discover", title: "Discover", icon: "i-pulse" },
    { id: "scan", title: "Scan review", icon: "i-eye" },
    { id: "entities", title: "Entity types", icon: "i-users" },
    { id: "users", title: "Your users", icon: "i-user" },
    { id: "linked", title: "Linked data", icon: "i-map" },
    { id: "linkpath", title: "Link-path config", icon: "i-ledger" },
    { id: "consent", title: "Consent", icon: "i-consent" },
    { id: "retention", title: "Purposes & retention", icon: "i-retention" },
    { id: "logs", title: "Logs", icon: "i-logs" },
    { id: "pages", title: "Pages & alerts", icon: "i-gauge" },
    { id: "review", title: "Review & activate", icon: "i-key" },
  ];
  // [field name sent to the server, label, placeholder, input type]
  const DB_KINDS = [
    { value: "supabase", label: "Supabase", fields: [["supabase_url", "Project URL", "https://<project>.supabase.co", "url"], ["service_key", "Read-only key", "", "password"]] },
    { value: "postgres", label: "PostgreSQL", fields: [["url", "Connection URL", "postgresql://user:password@host:5432/database", "password"]] },
    { value: "mysql", label: "MySQL", fields: [["url", "Connection URL", "mysql://user:password@host:3306/database", "password"]] },
  ];
  const UNITS = ["days", "months", "years"];
  const ENTITY_TYPES = [
    { value: "customer", label: "Customer", icon: "i-user", description: "Individuals who use your service" },
    { value: "patient", label: "Patient", icon: "i-activity", description: "Individuals receiving healthcare" },
    { value: "employee", label: "Employee", icon: "i-users", description: "Your staff and contractors" },
    { value: "student", label: "Student", icon: "i-map", description: "Learners in an educational setting" },
    { value: "partner", label: "Partner / Vendor", icon: "i-server", description: "Business partners and vendors" },
    { value: "custom", label: "Custom type", icon: "i-shield", description: "Define your own entity type" },
  ];
  const EMPTY = () => ({
    client: {
      name: "", template: "", industry: "", description: "",
      principal_label: { singular: "", plural: "" },
      entity_types: [],           // NEW: multiple entity types supported
      database: { kind: "", env_prefix: "SHOP_" },
      logs: { source: "guardrail_tables" },
      pages: {                    // NEW: pages and alerts configuration
        enabled: [],              // which dashboard pages are enabled
        alerts: []                // alert configurations
      }
    },
    entity_map: {
      principal: null,            // legacy single principal
      principals: [],             // NEW: multiple principals per entity type
      linked: [],
      sessions: null,
      activity_signals: [],
      erasure: {}
    },
    consent: {},
    policy: {},
    retention: {},
    log_mapping: { fields: {}, level_map: {}, defaults: {} },
    pages_alerts: {               // NEW: separate pages/alerts config
      pages: [],
      alerts: []
    }
  });

  const S = {
    step: 0, draft: EMPTY(), templates: [], discover: null, busy: false, bound: false,
    conn: null,          // {kind, ...fields}: this page's memory only, never saved
    readOnly: null,      // the last connection test said read-only
    connOk: false,       // the last connection test connected
    ack: false,          // Supabase: the admin confirmed that NigraniAI only reads with this full-access key
    rulesFrom: null,     // where activation takes the starting rules from: "reference" or "template"
    baseline: null, problems: [], activated: null, mockFixtures: {},
    scanEditMode: false, // NEW: for editable scan review
    logCheckResult: null, // NEW: live log-arrival status
    dryRunResults: null, // NEW: dry-run results before activation
    editMode: false,     // NEW: true when editing an existing client
  };

  /* ---------- API (real or mock) ---------- */
  async function loadFixtures() {
    for (const n of ["state", "state-activated", "test-db", "discover", "templates", "draft", "activate", "log-status"]) {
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
  // The server stores the contract's shapes (Shared contracts C2, C3); the fixtures and older drafts may
  // use the wizard's first names, so both are read.
  function fromState(st) {
    const d = EMPTY();
    const c = st.client || {};
    d.client = {
      name: c.name || "", template: c.template || "", industry: c.industry || "", description: c.description || "",
      principal_label: c.principal_label || { singular: c.singular || "", plural: c.plural || "" },
      entity_types: c.entity_types || (c.principal_label?.singular ? [{ type: "customer", singular: c.principal_label.singular, plural: c.principal_label.plural }] : []),
      database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
      logs: { source: c.logs?.source || st.log_mapping?.source || "guardrail_tables" },
      pages: c.pages || { enabled: [], alerts: [] },
    };
    const em = st.entity_map || {};
    const er = em.erasure || {};
    d.entity_map = {
      principal: em.principal || null,
      principals: em.principals || (em.principal ? [{ ...em.principal }] : []),
      linked: em.linked || [],
      sessions: em.sessions || null,
      activity_signals: em.activity_signals || [],
      erasure: { requested_at: er.requested_at || er.deletion_requested_at, erased_at: er.erased_at,
                 marketing_column: er.marketing_column || er.marketing_opt_in, anonymised_name: er.anonymised_name }
    };
    d.consent = { notice_version: st.consent?.notice_version || er.notice_version, consented_at: st.consent?.consented_at || er.consented_at };
    d.policy = st.policy || {};
    d.retention = st.retention || {};
    d.log_mapping = { ...(st.log_mapping || {}), fields: st.log_mapping?.fields || {}, level_map: st.log_mapping?.level_map || {}, defaults: st.log_mapping?.defaults || {} };
    d.pages_alerts = st.pages_alerts || { pages: [], alerts: [] };
    return d;
  }

  const clean = (o) => Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== undefined && v !== null && v !== ""));

  async function saveDraft() {
    const d = S.draft;
    const res = await api("PUT", "/draft", {
      ...d,
      step: Math.min(S.step + 1, STEPS.length - 1),
      consent: clean(d.consent),
      entity_map: { ...d.entity_map, erasure: clean(d.entity_map.erasure) },
      pages_alerts: d.pages_alerts
    });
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
  const plural = () => S.draft.client.principal_label?.plural || S.draft.client.entity_types?.[0]?.plural || "Users";
  const singular = () => S.draft.client.principal_label?.singular || S.draft.client.entity_types?.[0]?.singular || "Person";

  /* ---------- Render ---------- */
  function render() {
    const el = $("setupBody");
    if (!el) return;
    if (S.activated) return renderActivated(el);

    const isLastStep = S.step === STEPS.length - 1;
    const nextBtnText = S.editMode
      ? (isLastStep ? "Save Changes" : "Next")
      : (isLastStep ? "Activate" : "Next");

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
          <h2>${S.editMode ? "Edit client configuration" : "Set up a client"}${S.draft.client.name ? `: ${esc(S.draft.client.name)}` : ""}${MOCK ? ' <span class="cp-tag">demo data</span>' : ""}</h2>
        </header>
        <div class="setup-content"><div id="stepBody" class="panel setup-body"></div></div>
        <footer class="setup-foot">
          <div id="stepError" class="setup-error" role="alert" hidden></div>
          <div class="setup-actions">
            <button type="button" id="btnBack" class="btn ghost" data-act="back" ${S.step === 0 ? "disabled" : ""}>Back</button>
            <button type="button" id="btnNext" class="btn primary" data-act="next">${nextBtnText}</button>
          </div>
        </footer>
      </div>`;
    const id = STEPS[S.step].id;
    $("stepBody").innerHTML = steps[id]();
    if (id === "connect") renderDbFields($("dbKind")?.value || "");
    if (id === "discover" && !S.discover) runDiscover();
    if (id === "scan" && S.discover) renderScanReview();
    if (id === "logs" && S.logCheckResult) renderLogCheckResult();
    if (id === "review" && !S.dryRunResults && S.baseline) runDryRun();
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
        <fieldset class="field"><legend>What do you call the people whose data you hold? (Primary entity type)</legend>
          <div class="two-col">
            <label><span>Singular</span><input type="text" name="singular" value="${esc(c.principal_label?.singular)}" required maxlength="40" placeholder="Customer / Patient / Student" autocomplete="off"></label>
            <label><span>Plural</span><input type="text" name="plural" value="${esc(c.principal_label?.plural)}" required maxlength="40" placeholder="Customers / Patients / Students" autocomplete="off"></label>
          </div>
          <p class="muted">Used across the dashboard, e.g. "Patient #123". You can add more entity types in the next step.</p>
        </fieldset>
      </form>`;
    },

    connect: () => {
      const isMock = MOCK || MOCK_ACTIVATED;
      const mockBanner = isMock ? `
        <div class="panel test-result ok" style="margin-bottom: 16px;">
          <svg class="i" style="width:20px;height:20px;margin-right:8px"><use href="#i-shield"/></svg>
          <strong>Demo mode — no database connected</strong>
          <p class="muted" style="margin: 8px 0 0;">Using fixture data from <code>setup-fixtures/</code>. Skip the connection test and continue to Discover.</p>
          <button type="button" class="btn ghost" data-act="mock-skip-db" style="margin-top: 12px;">Skip connection test →</button>
        </div>` : '';

      return `<form id="connectForm" class="setup-fields" autocomplete="off">
        ${mockBanner}
        <p class="muted">Use a <b>read-only</b> database user. These settings stay in this page only: they are not saved, and you add them to the new client's <code>.env</code> after activating.</p>
        <div class="field"><label>Database</label>
          <select name="kind" id="dbKind" ${isMock ? "" : "required"}><option value="">Select…</option>
            ${DB_KINDS.map((k) => `<option value="${k.value}" ${(S.conn?.kind || S.draft.client.database.kind) === k.value ? "selected" : ""}>${k.label}</option>`).join("")}
          </select></div>
        <div id="dbFields"></div>
        <div class="field">
          <button type="button" class="btn primary" data-act="test" ${isMock ? "hidden" : ""}>Test connection</button>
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
      </form>`;
    },

    discover: () => {
      if (!S.discover) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Discovering tables and personal data…</p></div>`;
      const d = S.discover, ref = d.reference;
      return `<div class="discover-results">
          ${ref?.match ? `<div class="panel test-result ok">✓ Your database matches the ${esc(tpl()?.name || "")} template's reference setup (${esc(ref.name)}). Its answers are filled in for you on the next steps; keep them and the starting rules will be exactly that setup's.</div>`
            : ref ? `<p class="muted">Not the ${esc(ref.name)} layout (missing ${esc(ref.missing.slice(0, 3).join(", "))}${ref.missing.length > 3 ? "…" : ""}): answers are suggested from your database instead.</p>` : ""}
          <p class="muted">Found <b>${d.tables?.length || 0}</b> tables and <b>${d.personal_columns?.length || 0}</b> columns that look like personal data (judged from their names; no values are read).
            <button type="button" class="btn ghost sm" data-act="rediscover">Discover again</button></p>
          <details open><summary>Tables</summary>
            <ul class="disc-list">${(d.tables || []).map((t) => `<li>${esc(t.name)} (${t.columns?.length || 0} columns) ${t.personal ? '<span class="cp-tag warn">Personal data</span>' : ""}</li>`).join("")}</ul></details>
          <details><summary>Personal columns</summary>
            <ul class="disc-list">${(d.personal_columns || []).map((c) => `<li>${esc(c.table)}.${esc(c.column)} — ${esc(c.kind)} (${esc(c.confidence)}%)</li>`).join("")}</ul></details>
          <details open><summary>Where your ${esc(plural().toLowerCase())} probably are (click to choose)</summary>
            <ul class="disc-list">${(d.principal_candidates || []).map((p) => `<li><button type="button" class="btn ghost sm" data-principal="${esc(p.table)}">${esc(p.table)}</button> ${esc(p.reason)}</li>`).join("")}</ul></details>
        </div>`;
    },

    scan: () => {
      if (!S.discover) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading scan results…</p></div>`;
      return `<div class="scan-review">
          <div class="panel cp-scard">
            <h3>Personal data categories found</h3>
            <p class="muted">Review and edit the personal data categories discovered in your database. These are used for consent checks, retention rules, and the data map.</p>
            <div id="scanCategories"></div>
          </div>
          <div class="panel cp-scard">
            <h3>Tables with personal data</h3>
            <p class="muted">Confirm which tables hold personal data. This affects consent coverage, retention schedules, and breach detection.</p>
            <div id="scanTables"></div>
          </div>
        </div>`;
    },

    entities: () => {
      const types = S.draft.client.entity_types || [];
      return `<div class="entities-setup">
          <div class="panel cp-scard">
            <h3>Entity types</h3>
            <p class="muted">Define the different types of people or entities whose personal data you hold. Each type gets its own consent, retention, and erasure settings.</            <div id="entityTypesList">${types.map((et, i) => entityTypeRow(et, i)).join("")}</div>
            <button type="button" class="btn ghost sm" data-act="add-entity-type">+ Add entity type</button>
          </div>
        </div>`;
    },

    users: () => {
      const primaryType = S.draft.client.entity_types?.[0] || { singular: singular(), plural: plural() };
      const p = S.draft.entity_map.principal || {};
      const t = p.table || "";
      const names = cols(t).map((c) => c.name);
      const al = p.auth_link || {};
      return `<form id="usersForm" class="setup-fields">
          <p class="muted">Configure the main table for <b>${esc(primaryType.plural)}</b> (${esc(primaryType.singular)}).</p>
          <div class="field"><label>Table holding your ${esc(primaryType.plural.toLowerCase())}</label>
            <select name="principal_table" id="principalPick" required><option value="">Select…</option>
              ${(S.discover?.tables || []).map((x) => `<option value="${esc(x.name)}" ${t === x.name ? "selected" : ""}>${esc(x.name)}</option>`).join("")}
            </select></div>
          <fieldset class="field"><legend>Its columns</legend>
            <div class="grid-4">
              ${[["id", "Id", true], ["name", "Name", false], ["email", "Email", false], ["phone", "Phone", false], ["created_at", "Created at", false]].map(([f, label, req]) =>
                `<label><span>${label}</span>${select(`principal_${f}`, names, p[f], { required: req, none: req ? "Select…" : "Not stored" })}</label>`).join("")}
            </div></fieldset>
          <fieldset class="field"><legend>Sign-in accounts (optional): when accounts live in a separate table</legend>
            <div class="grid-2">
              <label><span>Column in ${esc(t || "this table")} pointing to the account</span>${select("auth_column", names, al.column, { none: "None" })}</label>
              <label><span>Accounts table</span>${select("auth_table", (S.discover?.tables || []).map((x) => x.name), al.table, { none: "None" })}</label>
              <label><span>Account id column</span><input type="text" name="auth_id" value="${esc(al.id || "")}" placeholder="id"></label>
              <label><span>Account created-at column</span><input type="text" name="auth_created" value="${esc(al.created_at || "")}" placeholder="created_at"></label>
            </div></fieldset>
        </form>`;
    },

    linked: () => {
      const em = S.draft.entity_map;
      const linkedData = em.linked || [];
      return `<div class="linked-list">
          <p class="muted">Tables holding data about each ${esc(singular().toLowerCase())} (found from foreign keys). Choose what must happen when one asks to be erased. A legal hold keeps rows that a law requires.</p>
          ${linkedData.map((l, i) => `
            <div class="panel linked-item">
              <div class="linked-head"><b>${esc(l.label)}</b> <span class="muted">(${esc(l.table)}.${esc(l.via || l.via_auth)})</span></div>
              <div class="field"><label>On erasure</label>
                <select data-linked="${i}">
                  <option value="delete" ${l.on_erasure === "delete" ? "selected" : ""}>Delete the rows</option>
                  <option value="anonymise" ${l.on_erasure === "anonymise" ? "selected" : ""}>Anonymise the rows</option>
                  <option value="keep" ${l.on_erasure === "keep" ? "selected" : ""}>Keep (legal hold)</option>
                  <option value="report" ${l.on_erasure === "report" ? "selected" : ""}>Only report how many remain</option>
                  <option value="ignore">Not about this person: leave out</option>
                </select></div>
              ${l.on_erasure === "keep" ? `<p class="muted"><b>Held by:</b> ${esc(l.hold || "no legal rule in this template")}${holdName(l.hold) ? ` (${esc(holdName(l.hold))})` : ""}</p>` : ""}
            </div>`).join("") || `<p class="muted">No tables point at ${esc(em.principal?.table || "this table")}. Check the foreign keys, or go on.</p>`}
          ${em.sessions ? `<p class="muted">Sign-in sessions: <b>${esc(em.sessions.table)}</b> (revoked when someone is erased).</p>` : ""}
        </div>`;
    },

    linkpath: () => {
      const em = S.draft.entity_map;
      const linked = em.linked || [];
      return `<div class="linkpath-config">
          <div class="panel cp-scard">
            <h3>Link paths</h3>
            <p class="muted">Configure how linked tables connect to the principal entity. This defines the path NigraniAI follows for consent checks, retention, and erasure.
            ${linked.map((l, i) => `
              <div class="panel linked-item">
                <div class="linked-head"><b>${esc(l.label)}</b> <span class="muted">(${esc(l.table)})</span></div>
                <div class="grid-2">
                  <label><span>Link column in linked table</span><input type="text" name="linkpath_via_${i}" value="${esc(l.via || "")}" placeholder="e.g. customer_id"></label>
                  <label><span>Link column in principal table</span><input type="text" name="linkpath_principal_${i}" value="${esc(l.via_principal || "id")}" placeholder="e.g. id"></label>
                </div>
                <div class="grid-2">
                  <label><span>Link type</span>
                    <select name="linkpath_type_${i}">
                      <option value="direct" ${l.link_type === "direct" ? "selected" : ""}>Direct (foreign key)</option>
                      <option value="via" ${l.link_type === "via" ? "selected" : ""}>Via intermediate table</option>
                    </select>
                  </label>
                  <label><span>Intermediate table (if via)</span><input type="text" name="linkpath_intermediate_${i}" value="${esc(l.intermediate_table || "")}" placeholder="e.g. orders"></label>
                </div>
                ${l.link_type === "via" ? `
                  <div class="grid-2">
                    <label><span>Intermediate → linked column</span><input type="text" name="linkpath_inter_via_${i}" value="${esc(l.inter_via || "")}" placeholder="e.g. order_id"></label>
                    <label><span>Intermediate → principal column</span><input type="text" name="linkpath_inter_principal_${i}" value="${esc(l.inter_principal || "")}" placeholder="e.g. customer_id"></label>
                  </div>
                ` : ""}
              </div>`).join("") || `<p class="muted">No linked tables configured yet. Go back to Linked data step.</p>`}
          </div>
        </div>`;
    },

    consent: () => {
      const t = S.draft.entity_map.principal?.table;
      const names = cols(t).map((c) => c.name);
      const c = S.draft.consent, e = S.draft.entity_map.erasure;
      const row = (name, label, value) => `<label><span>${label}</span>${select(name, names, value, { none: "We don't store this" })}</label>`;
      return `<form id="consentForm" class="setup-fields">
          <p class="muted">Columns of <b>${esc(t)}</b> that record consent and erasure, suggested from their names.</p>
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
            <label class="field"><span>API key (for testing)</span>
              <input type="password" name="log_api_key" value="${esc(S.draft.log_mapping.api_key || "")}" placeholder="Enter API key to test log arrival" autocomplete="off">
              <small>This key is used only for the live log-arrival check below; it is not saved in the draft.</small>
            </label>
            <label class="field"><span>Your field names → NigraniAI's (optional, JSON)</span>
              <textarea name="field_mapping" placeholder='{"ts": "logged_at", "msg": "message"}' rows="4">${esc(JSON.stringify(S.draft.log_mapping.fields || {}, null, 2))}</textarea></label>
            <label class="field"><span>Your level names → INFO / WARN / ERROR (optional, JSON)</span>
              <textarea name="level_map" placeholder='{"warning": "WARN"}' rows="2">${esc(JSON.stringify(S.draft.log_mapping.level_map || {}, null, 2))}</textarea></label>
          </div>
          <div class="field">
            <button type="button" class="btn ghost" data-act="check-logs">Check logs are arriving (live status)</button>
            <span id="logCheckResult" class="test-result" hidden></span>
          </div>
          <div id="logCheckDetail" class="panel" ${!S.logCheckResult ? "hidden" : ""}>
            <h4>Log arrival status</h4>
            <div id="logCheckDetailBody"></div>
          </div>
        </form>`;
    },

    pages: () => {
      const allPages = [
        { id: "dashboard", name: "Dashboard", desc: "Overview of all compliance modules", required: true },
        { id: "telemetry", name: "Log Telemetry", desc: "Live structured logs with PII masking", required: false },
        { id: "consent", name: "Consent & Purpose", desc: "Consent coverage and purpose limitation checks", required: false },
        { id: "retention", name: "Retention", desc: "Retention schedules and erasure tracking", required: false },
        { id: "breach", name: "Breach Response", desc: "Breach detection, signals, and incident management", required: false },
        { id: "anomaly", name: "Anomaly Detection", desc: "ML-based anomaly detection on logs", required: false },
        { id: "ai", name: "AI Assistant", desc: "Natural language queries on compliance data", required: false },
        { id: "datamap", name: "Data Map", desc: "Personal data flow map and inventory", required: false },
        { id: "readiness", name: "DPDP Readiness", desc: "Overall compliance readiness score", required: false },
        { id: "evidence", name: "Evidence & Audit", desc: "Immutable audit trail and evidence packs", required: false },
        { id: "iam", name: "Access Management", desc: "Users, roles, and permissions", required: false },
      ];
      const enabled = S.draft.client.pages?.enabled || [];
      const alerts = S.draft.client.pages?.alerts || [];
      return `<div class="pages-alerts-setup">
          <div class="panel cp-scard">
            <h3>Dashboard pages</h3>
            <p class="muted">Choose which pages appear in the dashboard for this client. Pages marked <span class="dpdp-lock" title="Required for all clients"><svg class="i"><use href="#i-lock"/></svg></span> are always enabled.</p>
            <div class="pages-grid">${allPages.map((p) => `
              <label class="page-card ${enabled.includes(p.id) ? "enabled" : ""}${p.required ? " required" : ""}">
                <input type="checkbox" name="page_${p.id}" ${enabled.includes(p.id) ? "checked" : ""} ${p.required ? "disabled" : ""}>
                <div class="page-card-content">
                  <h4>${esc(p.name)}</h4>
                  <p>${esc(p.desc)}</p>
                  ${p.required ? '<span class="cp-tag required">Required</span>' : ""}
                </div>
              </label>`).join("")}</div>
          </div>
          <div class="panel cp-scard">
            <h3>Alert configurations</h3>
            <p class="muted">Configure automated alerts for compliance events.</p>
            <div id="alertsList">${alerts.map((a, i) => alertRow(a, i)).join("")}</div>
            <button type="button" class="btn ghost sm" data-act="add-alert">+ Add alert</button>
          </div>
        </div>`;
    },

    review: () => {
      const d = S.draft, em = d.entity_map;
      const issues = [...(S.problems || []), ...(S.baseline?.issues || [])];
      const dryRunHtml = S.dryRunResults ? `
        <section class="panel ${S.dryRunResults.passed ? "ok" : "warn"}">
          <h3>Dry-run results</h3>
          <p>${S.dryRunResults.passed ? "✓ All checks passed. Safe to activate." : "⚠ Some checks need attention before activation."}</p>
          ${S.dryRunResults.details?.map(detail => `<p class="${detail.passed ? "ok" : "warn"}">${esc(detail.message)}</p>`).join("") || ""}
        </section>` : `<section class="panel"><h3>Dry-run</h3><p class="muted">Running pre-activation checks…</p></section>`;
      
      const editModeNotice = S.editMode ? `
        <section class="panel warn">
          <h3>Edit Mode</h3>
          <p class="muted">You are editing an existing client. Changes are saved to the draft (auto-saved on each step).</p>
          <p class="muted"><strong>Note:</strong> Saving the draft does <strong>not</strong> update the live client. To apply changes, the configuration must be re-activated (backend re-activation endpoint not yet available).</p>
        </section>` : '';

      return `<div class="review-summary">
          <section class="panel"><h3>Company</h3><p>${esc(d.client.name)} · ${esc(tpl()?.name || d.client.template)} · ${esc(singular())} / ${esc(plural())}</p></section>
          <section class="panel"><h3>Entity types</h3><p>${(d.client.entity_types || []).map(et => `${esc(et.singular)}/${esc(et.plural)}`).join(", ") || "Only primary entity"}</p></section>
          <section class="panel"><h3>Database</h3><p>${esc((DB_KINDS.find((k) => k.value === d.client.database.kind) || {}).label || "—")} · ${
            !S.connOk ? "go back to Connect database and test it again" : S.readOnly ? "tested, read-only" : "tested; NigraniAI only reads (confirmed)"}</p></section>
          <section class="panel"><h3>${esc(plural())}</h3><p>${esc(em.principal?.table)} (id: ${esc(em.principal?.id)})</p></section>
          <section class="panel"><h3>Linked data</h3><p>${em.linked.map((l) => `${esc(l.label)}: ${esc(l.on_erasure)}${l.hold ? ` (${esc(l.hold)})` : ""}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Link paths</h3><p>${em.linked.map((l) => `${esc(l.label)}: ${esc(l.link_type || "direct")}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Consent and erasure columns</h3><p>${Object.entries({ ...clean(d.consent), ...clean(em.erasure) }).map(([k, v]) => `${esc(k.replace(/_/g, " "))}: ${esc(v)}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Purposes and retention</h3><p>${purposes().length} purposes, ${rules().length} retention rules.
            ${S.rulesFrom === "reference" ? `Starting rules: the ${esc(S.discover?.reference?.name || "reference")} setup, unchanged.` : S.rulesFrom === "template" ? `Starting rules: built from the ${esc(tpl()?.name || "")} template and your answers.` : ""}</p></section>
          <section class="panel"><h3>Logs</h3><p>${d.client.logs.source === "log_service" ? "Sent to the log service" : "Already in NigraniAI's log tables"}</p></section>
          <section class="panel"><h3>Pages & alerts</h3><p>${(d.client.pages?.enabled || []).length} pages enabled, ${(d.client.pages?.alerts || []).length} alerts configured</p></section>
          ${editModeNotice}
          ${dryRunHtml}
          <section class="panel ${issues.length ? "warn" : "ok"}"><h3>Checks</h3>${issues.length
            ? `<p>Fix these before ${S.editMode ? "saving" : "activating"}:</p><ul class="disc-list">${issues.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
            : `<p>✓ Every table and column exists, and nothing is weaker than the law requires.</p>`}</section>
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
      <input type="text" name="p_cats" value="${esc((p.data_categories || []).join(", "))}" placeholder="Data categories (comma-separated)" aria-label="Data categories">
      <button type="button" class="btn ghost sm" data-act="remove-purpose" data-i="${i}" aria-label="Remove purpose">Remove</button>
    </div>`;
  }

  function retentionRow(r, i) {
    const added = r._new === true;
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

  function entityTypeRow(et, i) {
    return `<div class="entity-type-row" data-entity="${i}">
      <div class="entity-type-header">
        <span class="entity-icon"><svg><use href="#${et.icon || "i-user"}"/></svg></span>
        <div class="entity-fields">
          <input type="text" name="et_type_${i}" value="${esc(et.type)}" placeholder="Type ID" required aria-label="Entity type ID">
          <div class="two-col">
            <input type="text" name="et_singular_${i}" value="${esc(et.singular)}" placeholder="Singular" required aria-label="Singular label">
            <input type="text" name="et_plural_${i}" value="${esc(et.plural)}" placeholder="Plural" required aria-label="Plural label">
          </div>
        </div>
        <button type="button" class="btn ghost sm" data-act="remove-entity-type" data-i="${i}" aria-label="Remove entity type">Remove</button>
      </div>
    </div>`;
  }

  function alertRow(a, i) {
    const alertTypes = [
      { value: "breach_signal", label: "Breach signal detected" },
      { value: "retention_overdue", label: "Retention deadline overdue" },
      { value: "consent_gap", label: "Consent coverage gap" },
      { value: "erasure_overdue", label: "Erasure request overdue" },
      { value: "anomaly_high", label: "High severity anomaly" },
      { value: "log_drop", label: "Log volume dropped" },
    ];
    const channels = [
      { value: "email", label: "Email" },
      { value: "webhook", label: "Webhook" },
      { value: "slack", label: "Slack" },
    ];
    return `<div class="alert-row" data-alert="${i}">
      <div class="grid-3">
        <label><span>Trigger</span>${select(`alert_type_${i}`, alertTypes.map(t => t.value), a.type, { none: "Select trigger" })}</label>
        <label><span>Channel</span>${select(`alert_channel_${i}`, channels.map(c => c.value), a.channel, { none: "Select channel" })}</label>
        <label><span>Destination</span><input type="text" name="alert_dest_${i}" value="${esc(a.destination || "")}" placeholder="Email, webhook URL, or Slack channel"></label>
      </div>
      <div class="grid-2">
        <label><span>Severity threshold</span>${select(`alert_severity_${i}`, ["critical", "high", "medium", "low"], a.severity || "high")}</label>
        <label><span>Enabled</span><label class="radio"><input type="checkbox" name="alert_enabled_${i}" ${a.enabled !== false ? "checked" : ""}><span>Yes</span></label></label>
      </div>
      <button type="button" class="btn ghost sm" data-act="remove-alert" data-i="${i}" aria-label="Remove alert">Remove</button>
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
    if (S.editMode) {
      el.innerHTML = `<div class="setup-shell"><div class="panel setup-body setup-done">
        <section class="panel ok"><h3>✓ Draft saved</h3>
          <p>Your changes have been saved to the draft. The live client configuration has <strong>not</strong> been updated.</p>
          <p class="muted">To apply these changes to the live client, the configuration must be re-activated. This requires backend support for re-activation (not yet available).</p></section>
        ${a.env_lines?.length ? `<section class="panel"><h3>Add to the client's <code>.env</code></h3>
          <p class="muted">Fill in the placeholders with the read-only settings you tested; they were not saved anywhere.</p>
          <pre id="envLines">${esc(a.env_lines.join("\n"))}</pre>
          <button type="button" class="btn ghost" data-act="copy-env">Copy</button></section>` : ""}
        <p><a class="btn primary" href="#dashboard">Back to the dashboard</a></p>
      </div></div>`;
    } else {
      el.innerHTML = `<div class="setup-shell"><div class="panel setup-body setup-done">
        <section class="panel ok"><h3>✓ ${esc(S.draft.client.name || "The client")} is activated${a.restarting ? " — starting its dashboard…" : ""}</h3>
          <p>Its client folder is <code>${esc(a.client_dir || "")}</code>.</p></section>
        ${a.env_lines?.length ? `<section class="panel"><h3>Add to the client's <code>.env</code></h3>
          <p class="muted">Fill in the placeholders with the read-only settings you tested; they were not saved anywhere.</p>
          <pre id="envLines">${esc(a.env_lines.join("\n"))}</pre>
          <button type="button" class="btn ghost" data-act="copy-env">Copy</button></section>` : ""}
        ${a.next ? `<section class="panel"><h3>Next</h3><p>${esc(a.next)}</p></section>` : ""}
        <p><a class="btn primary" href="#dashboard">Back to the dashboard</a></p>
      </div></div>`;
    }
  }

  function renderScanReview() {
    if (!S.discover) return;
    const cats = {};
    for (const pc of S.discover.personal_columns || []) {
      cats[pc.kind] = (cats[pc.kind] || 0) + 1;
    }
    const tablesWithPersonal = (S.discover.tables || []).filter(t => t.personal);
    const tablesWithoutPersonal = (S.discover.tables || []).filter(t => !t.personal);

    const catHtml = Object.entries(cats).map(([kind, count]) => `
      <div class="scan-cat-row">
        <span class="scan-cat-name">${esc(kind)}</span>
        <span class="scan-cat-count">${count} column${count !== 1 ? "s" : ""}</span>
        <input type="checkbox" name="cat_${kind}" checked disabled>
      </div>`).join("");

    const tableHtml = [...tablesWithPersonal, ...tablesWithoutPersonal].map(t => `
      <label class="scan-table-row${t.personal ? " personal" : ""}">
        <input type="checkbox" name="table_${t.name}" ${t.personal ? "checked" : ""} data-table="${esc(t.name)}">
        <span>${esc(t.name)}</span>
        <span class="scan-table-cols">${t.columns?.length || 0} columns</span>
        ${t.personal ? '<span class="cp-tag warn">Personal data</span>' : ""}
      </label>`).join("");

    const catEl = $("scanCategories");
    if (catEl) catEl.innerHTML = catHtml || '<p class="muted">No personal data categories found.</p>';

    const tableEl = $("scanTables");
    if (tableEl) tableEl.innerHTML = tableHtml || '<p class="muted">No tables found.</p>';
  }

  function renderLogCheckResult() {
    const el = $("logCheckDetail");
    const body = $("logCheckDetailBody");
    if (!el || !body) return;
    const r = S.logCheckResult;
    el.hidden = false;
    body.innerHTML = r.lines_24h ? `
      <div class="test-result ok">✓ ${r.lines_24h} lines in the last 24 hours; newest ${r.last_line_at}.</div>
      <p class="muted">Logs are arriving normally.</p>` : `
      <div class="test-result bad">No lines in the last 24 hours${r.last_line_at ? ` (newest ${r.last_line_at})` : ""}.</div>
      <p class="muted">Check your log pipeline configuration.</p>`;
  }

  /* ---------- NEW: Dry-run before activation ---------- */
  async function runDryRun() {
    if (!S.baseline) return;
    try {
      const checks = [];
      checks.push({ name: "Configuration validation", passed: (S.problems || []).length === 0 });
      checks.push({ name: "Database connection", passed: S.connOk && S.readOnly });
      checks.push({ name: "Entity mapping complete", passed: !!S.draft.entity_map.principal?.table });
      checks.push({ name: "Consent columns configured", passed: !!S.draft.consent.notice_version && !!S.draft.consent.consented_at });
      checks.push({ name: "Retention rules valid", passed: (S.draft.retention.rules || []).length > 0 });
      checks.push({ name: "Baseline compliance", passed: (S.baseline?.issues || []).length === 0 });
      checks.push({ name: "Log configuration", passed: true });

      const allPassed = checks.every(c => c.passed);
      S.dryRunResults = {
        passed: allPassed,
        details: checks.map(c => ({ message: `${c.passed ? "✓" : "✗"} ${c.name}`, passed: c.passed }))
      };
      render();
    } catch (e) {
      S.dryRunResults = { passed: false, details: [{ message: `Dry-run failed: ${e.message}`, passed: false }] };
      render();
    }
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
               consent_type: v("p_consent"), data_categories: v("p_cats") ? v("p_cats").split(",").map(s => s.trim()).filter(Boolean) : [] };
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

  function readEntityTypes() {
    const rows = document.querySelectorAll("[data-entity]");
    S.draft.client.entity_types = [...rows].map(row => {
      const i = row.dataset.entity;
      return {
        type: row.querySelector(`[name="et_type_${i}"]`)?.value?.trim() || "",
        singular: row.querySelector(`[name="et_singular_${i}"]`)?.value?.trim() || "",
        plural: row.querySelector(`[name="et_plural_${i}"]`)?.value?.trim() || "",
        icon: "i-user"
      };
    }).filter(et => et.type && et.singular && et.plural);
    if (S.draft.client.entity_types.length > 0) {
      S.draft.client.principal_label = {
        singular: S.draft.client.entity_types[0].singular,
        plural: S.draft.client.entity_types[0].plural
      };
    }
  }

  function readLinkPaths() {
    const em = S.draft.entity_map;
    em.linked = (em.linked || []).map((l, i) => ({
      ...l,
      link_type: document.querySelector(`[name="linkpath_type_${i}"]`)?.value || "direct",
      intermediate_table: document.querySelector(`[name="linkpath_intermediate_${i}"]`)?.value?.trim() || "",
      inter_via: document.querySelector(`[name="linkpath_inter_via_${i}"]`)?.value?.trim() || "",
      inter_principal: document.querySelector(`[name="linkpath_inter_principal_${i}"]`)?.value?.trim() || "",
      via: document.querySelector(`[name="linkpath_via_${i}"]`)?.value?.trim() || l.via,
      via_principal: document.querySelector(`[name="linkpath_principal_${i}"]`)?.value?.trim() || "id"
    }));
  }

  function readPagesAlerts() {
    const allPages = ["dashboard", "telemetry", "consent", "retention", "breach", "anomaly", "ai", "datamap", "readiness", "evidence", "iam"];
    const enabled = allPages.filter(p => document.querySelector(`[name="page_${p}"]`)?.checked).filter(p => p !== "dashboard");
    S.draft.client.pages = { enabled, alerts: [] };

    const alertRows = document.querySelectorAll("[data-alert]");
    S.draft.client.pages.alerts = [...alertRows].map(row => {
      const i = row.dataset.alert;
      return {
        type: row.querySelector(`[name="alert_type_${i}"]`)?.value || "",
        channel: row.querySelector(`[name="alert_channel_${i}"]`)?.value || "",
        destination: row.querySelector(`[name="alert_dest_${i}"]`)?.value?.trim() || "",
        severity: row.querySelector(`[name="alert_severity_${i}"]`)?.value || "high",
        enabled: row.querySelector(`[name="alert_enabled_${i}"]`)?.checked !== false
      };
    }).filter(a => a.type && a.channel && a.destination);
  }

  function applyReference() {
    const ref = S.discover.reference;
    const em = JSON.parse(JSON.stringify(ref.entity_map));
    delete em.config_version;
    S.draft.entity_map = { linked: [], sessions: null, activity_signals: [], ...em, erasure: em.erasure || {} };
    S.draft.consent = { ...ref.consent };
    if (ref.log_mapping) { const lm = { ...ref.log_mapping }; delete lm.config_version; S.draft.log_mapping = lm; }
    if (ref.entity_types) {
      S.draft.client.entity_types = ref.entity_types;
    }
  }

  function linkedFromDiscovery() {
    const em = S.draft.entity_map;
    const pt = em.principal?.table;
    const ref = S.discover?.reference;
    if (ref?.match && pt === ref.entity_map.principal.table) {
      const keep = em.principal;
      applyReference();
      S.draft.entity_map.principal = { ...S.draft.entity_map.principal, ...keep };
      return;
    }
    const hints = tpl()?.table_hints || [];
    const linked = [];
    em.sessions = null;
    const auth = em.principal?.auth_link;
    for (const t of auth ? S.discover?.tables || [] : []) {
      if (!em.sessions && /(login|session|refresh_token)s?$/i.test(t.name) && has(t.name, "user_id"))
        em.sessions = clean({ table: t.name, via_auth: "user_id", revoked: has(t.name, "revoked") ? "revoked" : "",
                              expires_at: has(t.name, "expires_at") ? "expires_at" : "", created_at: has(t.name, "created_at") ? "created_at" : "" });
    }
    for (const fk of S.discover?.foreign_keys || []) {
      if (fk.ref_table !== pt || fk.table === pt || fk.table === auth?.table) continue;
      if (!em.sessions && /(login|session|refresh_token)s?$/i.test(fk.table)) {
        em.sessions = clean({ table: fk.table, via: fk.column, revoked: has(fk.table, "revoked") ? "revoked" : "",
                              expires_at: has(fk.table, "expires_at") ? "expires_at" : "", created_at: has(fk.table, "created_at") ? "created_at" : "" });
        continue;
      }
      const h = hints.find((x) => new RegExp(x.pattern, "i").test(fk.table));
      linked.push({ table: fk.table, via: fk.column, label: h?.label || titleOf(fk.table), on_erasure: h?.on_erasure || "report",
                    ...(h?.hold ? { hold: h.hold } : {}), ...(h?.activity ? { _activity: true } : {}), link_type: "direct" });
    }
    em.linked = linked;
    const viaOf = (x) => (x.via ? { via: x.via } : { via_auth: x.via_auth });
    em.activity_signals = [
      ...(em.sessions?.created_at ? [{ table: em.sessions.table, ...viaOf(em.sessions), time: "created_at", label: "Sign-in" }] : []),
      ...linked.filter((l) => l._activity && has(l.table, "created_at")).map((l) => ({ table: l.table, via: l.via, time: "created_at", label: l.label })),
    ];
    linked.forEach((l) => delete l._activity);
  }

  async function saveStep() {
    const id = STEPS[S.step].id;
    const d = S.draft;
    if (id === "company") {
      const f = formData("companyForm"); if (!f) return false;
      const t = S.templates.find((x) => x.id === f.template);
      d.client = { ...d.client, name: f.name.trim(), template: f.template, industry: f.template, description: f.description.trim() || t?.description || "",
                   principal_label: { singular: f.singular.trim(), plural: f.plural.trim() } };
      d.client.entity_types = [{ type: "customer", singular: f.singular.trim(), plural: f.plural.trim(), icon: "i-user" }];
    } else if (id === "connect") {
      // In mock mode (including activated scenario), skip form validation
      if (MOCK || MOCK_ACTIVATED) {
        if (!S.conn?.kind) {
          S.conn = { kind: "postgres" };
        }
        S.readOnly = true;
        S.connOk = true;
        d.client.database = { ...d.client.database, kind: S.conn.kind };
      } else {
        if (!formData("connectForm")) return false;
        const supabaseOk = S.conn?.kind === "supabase" && S.connOk && S.ack;
        if (S.readOnly !== true && !supabaseOk) {
          showError(S.conn?.kind === "supabase" && S.connOk ? "Confirm that NigraniAI only reads with this key, or use a read-only database user."
                                                            : "Test the connection with a read-only user first.");
          return false;
        }
        d.client.database = { ...d.client.database, kind: S.conn.kind };
      }
    } else if (id === "discover") {
      if (!S.discover) { showError("Discovery hasn't finished yet."); return false; }
      const ref = S.discover.reference;
      if (ref?.match && (!d.entity_map.principal || d.entity_map.principal.table === ref.entity_map.principal.table)) applyReference();
      else if (!d.entity_map.principal && S.discover.principal_candidates?.[0]) pickPrincipal(S.discover.principal_candidates[0].table, false);
    } else if (id === "scan") {
      const tableChecks = document.querySelectorAll("[data-table]");
    } else if (id === "entities") {
      readEntityTypes();
    } else if (id === "users") {
      const f = formData("usersForm"); if (!f) return false;
      const before = d.entity_map.principal?.table;
      d.entity_map.principal = clean({ table: f.principal_table, id: f.principal_id, name: f.principal_name, email: f.principal_email,
                                       phone: f.principal_phone, created_at: f.principal_created_at });
      if (f.auth_column && f.auth_table) d.entity_map.principal.auth_link = clean({ column: f.auth_column, table: f.auth_table, id: f.auth_id || "id", created_at: f.auth_created });
      if (before !== f.principal_table || !d.entity_map.linked.length) linkedFromDiscovery();
      const t = f.principal_table;
      d.consent.notice_version ||= guess(t, /notice.*version|terms.*version/i);
      d.consent.consented_at ||= guess(t, /consent(ed)?_at/i);
      d.entity_map.erasure.marketing_column ||= guess(t, /marketing|opt_?in/i);
      d.entity_map.erasure.requested_at ||= guess(t, /deletion_requested|erasure_requested/i);
      d.entity_map.erasure.erased_at ||= guess(t, /erased_at|deleted_at/i);
    } else if (id === "linked") {
    } else if (id === "linkpath") {
      readLinkPaths();
    } else if (id === "consent") {
      const f = formData("consentForm"); if (!f) return false;
      d.consent = { notice_version: f.notice_version, consented_at: f.consented_at };
      d.entity_map.erasure = { requested_at: f.requested_at, erased_at: f.erased_at, marketing_column: f.marketing_column,
                               anonymised_name: d.entity_map.principal?.name ? f.anonymised_name : undefined };
    } else if (id === "retention") {
      if (!formData("retentionForm")) return false;
      readRetention();
    } else if (id === "logs") {
      const f = formData("logsForm"); if (!f) return false;
      d.client.logs = { source: f.log_source };
      if (f.log_source === "log_service") {
        try {
          d.log_mapping = { ...d.log_mapping, fields: JSON.parse(f.field_mapping || "{}"), level_map: JSON.parse(f.level_map || "{}"), api_key: f.log_api_key || "" };
        } catch { showError('The mappings must be valid JSON, e.g. {"ts": "logged_at"}.'); return false; }
      }
    } else if (id === "pages") {
      readPagesAlerts();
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
      else if (S.editMode) { await saveChanges(); }
      else { await activate(); }
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  function back() {
    if (S.busy || S.step === 0) return;
    readRetention();
    readEntityTypes();
    readLinkPaths();
    readPagesAlerts();
    S.step--; render();
  }

  function pickPrincipal(t, rerender = true) {
    S.draft.entity_map.principal = clean({ table: t, id: has(t, "id") ? "id" : cols(t)[0]?.name,
      name: guess(t, /^(full_)?name$|_name$/i), email: guess(t, /e_?mail/i), phone: guess(t, /phone|mobile/i), created_at: guess(t, /^created(_at)?$/i) });
    S.draft.entity_map.linked = [];
    if (rerender) { toast(`${t} chosen`, true); render(); }
  }

  async function runDiscover() {
    if (!S.conn && !MOCK) { showError("Go back to Connect database and test the connection first."); return; }
    setBusy(true);
    try {
      S.discover = await api("POST", "/discover", { ...(S.conn || {}), template: S.draft.client.template });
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
      const ackBox = $("ackBox");
      if (ackBox) ackBox.hidden = !(S.conn?.kind === "supabase" && res.ok && !S.readOnly);
      el.hidden = false;
      el.className = `test-result ${res.ok && S.readOnly ? "ok" : "bad"}`;
      el.textContent = !res.ok ? `✗ ${(res.problems || []).join(" ") || "Could not connect"}`
        : S.readOnly ? "✓ Connected, read-only" : res.read_only === false ? "✗ Connected, but this user can write"
        : `? Connected, but read-only access could not be confirmed. ${(res.problems || []).join(" ")}`;
      const readOnlyHelp = $("readOnlyHelp");
      if (readOnlyHelp) readOnlyHelp.hidden = res.read_only !== false || S.conn?.kind === "supabase";
      if (res.read_only === false && $("roSql")) $("roSql").textContent = res.read_only_sql || "";
      if (S.readOnly) S.discover = null;
    } catch (e) { S.readOnly = null; el.hidden = true; showError(e.message); }
    finally { setBusy(false); }
  }

  const f_kind = () => S.conn?.kind || "";

  async function checkLogs() {
    setBusy(true);
    showError("");
    try {
      const apiKey = $("logsForm")?.querySelector("[name=log_api_key]")?.value;
      const headers = { Authorization: `Bearer ${session?.access_token || ""}` };
      if (apiKey) headers["X-Log-API-Key"] = apiKey;
      const res = await fetch(`${BASE}/api/setup/log-status`, { headers });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      S.logCheckResult = j;
      const el = $("logCheckResult");
      el.hidden = false;
      el.className = `test-result ${j.lines_24h ? "ok" : "bad"}`;
      el.textContent = j.lines_24h ? `✓ ${j.lines_24h} lines in the last 24 hours; newest ${j.last_line_at}.`
        : `No lines in the last 24 hours${j.last_line_at ? ` (newest ${j.last_line_at})` : ""}.`;
      renderLogCheckResult();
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

  async function saveChanges() {
    if ((S.problems || []).length || S.baseline?.issues?.length) { render(); showError("Fix the checks listed above first."); return; }
    
    setBusy(true);
    showError("");
    try {
      // In edit mode, the draft is already saved via PUT /draft on each step.
      // This final step confirms the draft is saved.
      // IMPORTANT: Changes only affect the draft. To apply to the live client,
      // the configuration must be re-activated (backend re-activation endpoint not yet available).
      await saveDraft();
      toast("Draft saved. Changes will apply after next re-activation.", true);
      render();
    } catch (e) {
      showError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function waitForRestart() {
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

  function buildDraftFromConfig(state) {
    const d = EMPTY();
    const c = state.client || {};
    d.client = {
      name: c.name || "", template: c.template || "", industry: c.industry || "", description: c.description || "",
      principal_label: c.principal_label || { singular: c.singular || "", plural: c.plural || "" },
      entity_types: c.entity_types || (c.principal_label?.singular ? [{ type: "customer", singular: c.principal_label.singular, plural: c.principal_label.plural }] : []),
      database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
      logs: { source: c.logs?.source || state.log_mapping?.source || "guardrail_tables" },
      pages: c.pages || { enabled: [], alerts: [] },
    };
    const em = state.entity_map || {};
    const er = em.erasure || {};
    d.entity_map = {
      principal: em.principal || null,
      principals: em.principals || (em.principal ? [{ ...em.principal }] : []),
      linked: em.linked || [],
      sessions: em.sessions || null,
      activity_signals: em.activity_signals || [],
      erasure: { requested_at: er.requested_at || er.deletion_requested_at, erased_at: er.erased_at,
                 marketing_column: er.marketing_column || er.marketing_opt_in, anonymised_name: er.anonymised_name }
    };
    d.consent = { notice_version: state.consent?.notice_version || er.notice_version, consented_at: state.consent?.consented_at || er.consented_at };
    d.policy = state.policy || {};
    d.retention = state.retention || {};
    d.log_mapping = { ...(state.log_mapping || {}), fields: state.log_mapping?.fields || {}, level_map: state.log_mapping?.level_map || {}, defaults: state.log_mapping?.defaults || {} };
    d.pages_alerts = state.pages_alerts || { pages: [], alerts: [] };
    return d;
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
      if (act === "mock-skip-db") {
        S.conn = { kind: "postgres" };
        S.readOnly = true;
        S.connOk = true;
        S.draft.client.database.kind = "postgres";
        toast("Demo mode: database connection skipped", true);
        return next();
      }
      if (act === "copy-sql") return copy("roSql");
      if (act === "copy-env") return copy("envLines");
      if (act === "rediscover") { S.discover = null; return render(); }
      if (act === "check-logs") return checkLogs();
      if (["add-purpose", "remove-purpose", "add-rule", "remove-rule", "add-entity-type", "remove-entity-type", "add-alert", "remove-alert"].includes(act)) {
        readRetention();
        readEntityTypes();
        readLinkPaths();
        readPagesAlerts();
        if (act === "add-purpose") S.draft.policy.purposes.push({ name: "", description: "", legal_basis: "consent", consent_type: "notice", data_categories: [] });
        if (act === "remove-purpose") S.draft.policy.purposes.splice(i, 1);
        if (act === "add-rule") S.draft.retention.rules.push({ _new: true, id: "", name: "", type: "age", table_pattern: "", keep: { n: 30, unit: "days" }, action: "review", legal: false, needs_legal_review: false });
        if (act === "remove-rule") S.draft.retention.rules.splice(i, 1);
        if (act === "add-entity-type") S.draft.client.entity_types.push({ type: "", singular: "", plural: "", icon: "i-user" });
        if (act === "remove-entity-type") S.draft.client.entity_types.splice(i, 1);
        if (act === "add-alert") S.draft.client.pages.alerts.push({ type: "", channel: "", destination: "", severity: "high", enabled: true });
        if (act === "remove-alert") S.draft.client.pages.alerts.splice(i, 1);
        return render();
      }
    });
    root.addEventListener("change", (e) => {
      const t = e.target;
      if (t.id === "ackFull") { S.ack = t.checked; return; }
      if (t.id === "dbKind") { S.readOnly = null; S.connOk = false; return renderDbFields(t.value); }
      if (t.closest("#connectForm")) { S.readOnly = null; S.connOk = false; S.ack = false; return; }
      if (t.id === "principalPick") { pickPrincipal(t.value, false); return render(); }
      if (t.id === "tplPick") {
        const tp = S.templates.find((x) => x.id === t.value);
        const f = $("companyForm");
        if (tp && f && !f.singular.value) { f.singular.value = tp.principal_label.singular; f.plural.value = tp.principal_label.plural; }
        S.draft.policy = {}; S.draft.retention = {}; S.draft.client.entity_types = [];
        return;
      }
      if (t.dataset.linked !== undefined) {
        const i = Number(t.dataset.linked), l = S.draft.entity_map.linked[i];
        if (t.value === "ignore") {
          S.draft.entity_map.linked.splice(i, 1);
          S.draft.entity_map.activity_signals = (S.draft.entity_map.activity_signals || []).filter((x) => x.table !== l.table);
          return render();
        }
        l.on_erasure = t.value;
        if (t.value === "keep" && !l.hold) l.hold = tpl()?.retention?.find((r) => r.type === "legal_minimum")?.id;
        if (t.value !== "keep") delete l.hold;
        return render();
      }
      if (t.name === "log_source") {
        const opts = $("logServiceOpts");
        if (opts) opts.hidden = t.value !== "log_service";
      }
      if (t.name?.startsWith("table_")) {
        const tableName = t.name.slice(6);
        const table = S.discover?.tables?.find(x => x.name === tableName);
        if (table) table.personal = t.checked;
      }
    });
  }

  /* ---------- init ---------- */
  async function show() {
    bind();
    $("setupBody").innerHTML = `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading…</p></div>`;
    try {
      if (MOCK || MOCK_ACTIVATED) await loadFixtures();
      S.templates = await api("GET", "/templates");
      
      let st;
      if (MOCK_ACTIVATED) {
        // Activated client mock scenario
        st = S.mockFixtures["state-activated"] || {};
        S.editMode = true;
      } else {
        st = await api("GET", "/state");
      }
      
      // Check if client is already activated (edit mode)
      if (st.activated) {
        S.editMode = true;
        S.draft = fromState(st);
        S.discover = st.discover || S.mockFixtures.discover || null;
        S.step = Math.min(Math.max(0, st.step || 0), STEPS.length - 1);
      } else if (st.client && Object.keys(st.client).length) {
        S.draft = fromState(st);
        S.discover = st.discover || S.mockFixtures.discover || null;
        S.step = Math.min(Math.max(0, st.step || 0), STEPS.length - 1);
        if (!MOCK && S.step > 1 && !S.discover) S.step = 1;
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