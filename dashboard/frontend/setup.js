/* Setup — onboarding wizard for any client (root user only; the server checks every call).
   Steps: Company → Connect database → Discover → Your users → Linked data → Consent →
   Purposes & retention → Logs → Review & activate. The draft is saved after every step
   (PUT /api/setup/draft) and a refresh resumes it (GET /api/setup/state).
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
    { id: "discover", title: "Discover", icon: "i-pulse" },
    { id: "users", title: "Your users", icon: "i-users" },
    { id: "linked", title: "Linked data", icon: "i-map" },
    { id: "consent", title: "Consent", icon: "i-consent" },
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
  const EMPTY = () => ({ client: { principal_label: {}, database: {}, logs: {} }, entity_map: { linked: [], erasure: {} }, consent: {},
                         policy: {}, retention: {}, log_mapping: { fields: {}, level_map: {} } });

  const S = {
    step: 0, draft: EMPTY(), templates: [], discover: null, busy: false, bound: false,
    conn: null,          // {kind, ...fields}: this page's memory only, never saved
    readOnly: null,      // the last connection test said read-only
    baseline: null, problems: [], activated: null, mockFixtures: {},
  };

  /* ---------- API (real or mock) ---------- */
  async function loadFixtures() {
    for (const n of ["state", "test-db", "discover", "templates", "draft", "activate", "log-status"]) {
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
      database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
      logs: { source: c.logs?.source || st.log_mapping?.source || "guardrail_tables" },
    };
    const em = st.entity_map || {};
    const er = em.erasure || {};
    d.entity_map = { principal: em.principal || null, linked: em.linked || [], sessions: em.sessions || null, activity_signals: em.activity_signals || [],
                     erasure: { requested_at: er.requested_at || er.deletion_requested_at, erased_at: er.erased_at,
                                marketing_column: er.marketing_column || er.marketing_opt_in, anonymised_name: er.anonymised_name } };
    d.consent = { notice_version: st.consent?.notice_version || er.notice_version, consented_at: st.consent?.consented_at || er.consented_at };
    d.policy = st.policy || {};
    d.retention = st.retention || {};
    d.log_mapping = { fields: st.log_mapping?.fields || {}, level_map: st.log_mapping?.level_map || {}, defaults: st.log_mapping?.defaults || {} };
    return d;
  }

  const clean = (o) => Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== undefined && v !== null && v !== ""));

  async function saveDraft() {
    const d = S.draft;
    const res = await api("PUT", "/draft", { ...d, step: Math.min(S.step + 1, STEPS.length - 1), consent: clean(d.consent),   // resume on the next step
                                             entity_map: { ...d.entity_map, erasure: clean(d.entity_map.erasure) } });
    S.baseline = res.baseline || null;
    S.problems = res.problems || [];
  }

  const tpl = () => S.templates.find((t) => t.id === S.draft.client.template);
  const table = (name) => S.discover?.tables?.find((t) => t.name === name);
  const cols = (name) => table(name)?.columns || [];
  const has = (name, col) => cols(name).some((c) => c.name === col);
  const guess = (name, rx) => cols(name).find((c) => rx.test(c.name))?.name || "";
  const titleOf = (t) => t.replace(/[_-]+/g, " ").replace(/^\w/, (x) => x.toUpperCase());
  const plural = () => S.draft.client.principal_label?.plural || "Users";
  const singular = () => S.draft.client.principal_label?.singular || "Person";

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
    if (id === "discover" && !S.discover) runDiscover();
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
        <div id="readOnlyHelp" class="readonly-help" hidden>
          <h4>This database user can write</h4>
          <p>NigraniAI only reads. Create a read-only user with this SQL, then test again with it:</p>
          <pre id="roSql"></pre>
          <button type="button" class="btn ghost" data-act="copy-sql">Copy SQL</button>
        </div>
      </form>`,

    discover: () => {
      if (!S.discover) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Discovering tables and personal data…</p></div>`;
      const d = S.discover;
      return `<div class="discover-results">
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

    users: () => {
      const p = S.draft.entity_map.principal || {};
      const t = p.table || "";
      const names = cols(t).map((c) => c.name);
      const al = p.auth_link || {};
      return `<form id="usersForm" class="setup-fields">
          <div class="field"><label>Table holding your ${esc(plural().toLowerCase())}</label>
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
      return `<div class="linked-list">
          <p class="muted">Tables holding data about each ${esc(singular().toLowerCase())} (found from foreign keys). Choose what must happen when one asks to be erased. A legal hold keeps rows that a law requires.</p>
          ${em.linked.map((l, i) => `
            <div class="panel linked-item">
              <div class="linked-head"><b>${esc(l.label)}</b> <span class="muted">(${esc(l.table)}.${esc(l.via || l.via_auth)})</span></div>
              <div class="field"><label>On erasure</label>
                <select data-linked="${i}">
                  <option value="delete" ${l.on_erasure === "delete" ? "selected" : ""}>Delete the rows</option>
                  <option value="anonymise" ${l.on_erasure === "anonymise" ? "selected" : ""}>Anonymise the rows</option>
                  <option value="keep" ${l.on_erasure === "keep" ? "selected" : ""}>Keep (legal hold)</option>
                  <option value="report" ${l.on_erasure === "report" ? "selected" : ""}>Only report how many remain</option>
                </select></div>
              ${l.on_erasure === "keep" ? `<p class="muted"><b>Held by:</b> ${esc(l.hold || "no legal rule in this template")}${holdName(l.hold) ? ` (${esc(holdName(l.hold))})` : ""}</p>` : ""}
            </div>`).join("") || `<p class="muted">No tables point at ${esc(em.principal?.table || "this table")}. Check the foreign keys, or go on.</p>`}
          ${em.sessions ? `<p class="muted">Sign-in sessions: <b>${esc(em.sessions.table)}</b> (revoked when someone is erased).</p>` : ""}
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
      const d = S.draft, em = d.entity_map;
      const issues = [...(S.problems || []), ...(S.baseline?.issues || [])];
      return `<div class="review-summary">
          <section class="panel"><h3>Company</h3><p>${esc(d.client.name)} · ${esc(tpl()?.name || d.client.template)} · ${esc(singular())} / ${esc(plural())}</p></section>
          <section class="panel"><h3>Database</h3><p>${esc((DB_KINDS.find((k) => k.value === d.client.database.kind) || {}).label || "—")} · ${S.readOnly ? "tested, read-only" : "test it again before going live"}</p></section>
          <section class="panel"><h3>${esc(plural())}</h3><p>${esc(em.principal?.table)} (id: ${esc(em.principal?.id)})</p></section>
          <section class="panel"><h3>Linked data</h3><p>${em.linked.map((l) => `${esc(l.label)}: ${esc(l.on_erasure)}${l.hold ? ` (${esc(l.hold)})` : ""}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Consent and erasure columns</h3><p>${Object.entries({ ...clean(d.consent), ...clean(em.erasure) }).map(([k, v]) => `${esc(k.replace(/_/g, " "))}: ${esc(v)}`).join(" · ") || "none"}</p></section>
          <section class="panel"><h3>Purposes and retention</h3><p>${purposes().length} purposes, ${rules().length} retention rules</p></section>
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
        <section class="panel ok"><h3>✓ ${esc(S.draft.client.name || "The client")} is activated</h3>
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

  function linkedFromDiscovery() {
    // Tables whose foreign keys point at the principal table; sign-in sessions are recognised by name.
    const em = S.draft.entity_map;
    const pt = em.principal?.table;
    const hints = tpl()?.table_hints || [];
    const linked = [];
    em.sessions = null;
    for (const fk of S.discover?.foreign_keys || []) {
      if (fk.ref_table !== pt || fk.table === pt) continue;
      if (!em.sessions && /(login|session|refresh_token)s?$/i.test(fk.table)) {
        em.sessions = clean({ table: fk.table, via: fk.column, revoked: has(fk.table, "revoked") ? "revoked" : "",
                              expires_at: has(fk.table, "expires_at") ? "expires_at" : "", created_at: has(fk.table, "created_at") ? "created_at" : "" });
        continue;
      }
      const h = hints.find((x) => new RegExp(x.pattern, "i").test(fk.table));
      linked.push({ table: fk.table, via: fk.column, label: titleOf(fk.table), on_erasure: h?.on_erasure || "report", ...(h?.hold ? { hold: h.hold } : {}) });
    }
    em.linked = linked;
    em.activity_signals = [
      ...(em.sessions?.created_at ? [{ table: em.sessions.table, via: em.sessions.via, time: "created_at", label: "Sign-in" }] : []),
      ...linked.filter((l) => has(l.table, "created_at")).map((l) => ({ table: l.table, via: l.via, time: "created_at", label: l.label })),
    ];
  }

  async function saveStep() {
    const id = STEPS[S.step].id;
    const d = S.draft;
    if (id === "company") {
      const f = formData("companyForm"); if (!f) return false;
      const t = S.templates.find((x) => x.id === f.template);
      d.client = { ...d.client, name: f.name.trim(), template: f.template, industry: f.template, description: t?.description || d.client.description,
                   principal_label: { singular: f.singular.trim(), plural: f.plural.trim() } };
    } else if (id === "connect") {
      if (!formData("connectForm")) return false;
      if (S.readOnly !== true) { showError("Test the connection with a read-only user first."); return false; }
      d.client.database = { ...d.client.database, kind: S.conn.kind };
    } else if (id === "discover") {
      if (!S.discover) { showError("Discovery hasn't finished yet."); return false; }
      if (!d.entity_map.principal && S.discover.principal_candidates?.[0]) pickPrincipal(S.discover.principal_candidates[0].table, false);
    } else if (id === "users") {
      const f = formData("usersForm"); if (!f) return false;
      const before = d.entity_map.principal?.table;
      d.entity_map.principal = clean({ table: f.principal_table, id: f.principal_id, name: f.principal_name, email: f.principal_email,
                                       phone: f.principal_phone, created_at: f.principal_created_at });
      if (f.auth_column && f.auth_table) d.entity_map.principal.auth_link = clean({ column: f.auth_column, table: f.auth_table, id: f.auth_id || "id", created_at: f.auth_created });
      if (before !== f.principal_table || !d.entity_map.linked.length) linkedFromDiscovery();
      const t = f.principal_table;            // suggest the consent and erasure columns from their names
      d.consent.notice_version ||= guess(t, /notice.*version|terms.*version/i);
      d.consent.consented_at ||= guess(t, /consent(ed)?_at/i);
      d.entity_map.erasure.marketing_column ||= guess(t, /marketing|opt_?in/i);
      d.entity_map.erasure.requested_at ||= guess(t, /deletion_requested|erasure_requested/i);
      d.entity_map.erasure.erased_at ||= guess(t, /erased_at|deleted_at/i);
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

  function back() {
    if (S.busy || S.step === 0) return;
    readRetention();                                     // keep edits made on Purposes & retention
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
      S.discover = await api("POST", "/discover", S.conn || {});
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
      el.hidden = false;
      el.className = `test-result ${res.ok && S.readOnly ? "ok" : "bad"}`;
      el.textContent = !res.ok ? `✗ ${(res.problems || []).join(" ") || "Could not connect"}`
        : S.readOnly ? "✓ Connected, read-only" : res.read_only === false ? "✗ Connected, but this user can write"
        : `? Connected, but read-only access could not be confirmed. ${(res.problems || []).join(" ")}`;
      $("readOnlyHelp").hidden = res.read_only !== false;
      if (res.read_only === false) $("roSql").textContent = res.read_only_sql || "";
      if (S.readOnly) S.discover = null;          // a new connection: discover again
    } catch (e) { S.readOnly = null; el.hidden = true; showError(e.message); }
    finally { setBusy(false); }
  }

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
    S.activated = await api("POST", "/activate");
    toast("Client activated", true);
    render();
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
      if (act === "rediscover") { S.discover = null; return render(); }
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
      if (t.id === "dbKind") { S.readOnly = null; return renderDbFields(t.value); }
      if (t.closest("#connectForm")) { S.readOnly = null; return; }       // changed settings must be tested again
      if (t.id === "principalPick") { pickPrincipal(t.value, false); return render(); }
      if (t.id === "tplPick") {
        const tp = S.templates.find((x) => x.id === t.value);
        const f = $("companyForm");
        if (tp && f && !f.singular.value) { f.singular.value = tp.principal_label.singular; f.plural.value = tp.principal_label.plural; }
        S.draft.policy = {}; S.draft.retention = {};                      // a new template: start from its rules
        return;
      }
      if (t.dataset.linked !== undefined) {
        const l = S.draft.entity_map.linked[Number(t.dataset.linked)];
        l.on_erasure = t.value;
        if (t.value === "keep" && !l.hold) l.hold = tpl()?.retention?.find((r) => r.type === "legal_minimum")?.id;
        if (t.value !== "keep") delete l.hold;
        return render();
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
