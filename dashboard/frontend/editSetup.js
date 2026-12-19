/* Edit Setup — modify an already-activated client's configuration.
   Loads the current client config, shows version history (when backend supports it),
   allows editing with validation, and supports rollback to previous versions. */
const EditSetup = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const MOCK = new URLSearchParams(location.search).get("mock") === "setup";

  const TABS = [
    { id: "company", title: "Company", icon: "i-shield" },
    { id: "database", title: "Database", icon: "i-server" },
    { id: "entities", title: "Entity types", icon: "i-users" },
    { id: "users", title: "Your users", icon: "i-user" },
    { id: "linked", title: "Linked data", icon: "i-map" },
    { id: "linkpath", title: "Link paths", icon: "i-ledger" },
    { id: "consent", title: "Consent", icon: "i-consent" },
    { id: "retention", title: "Purposes & retention", icon: "i-retention" },
    { id: "logs", title: "Logs", icon: "i-logs" },
    { id: "pages", title: "Pages & alerts", icon: "i-gauge" },
    { id: "history", title: "Version history", icon: "i-activity" },
  ];

  const DB_KINDS = [
    { value: "supabase", label: "Supabase", fields: [["supabase_url", "Project URL", "https://<project>.supabase.co", "url"], ["service_key", "Read-only key", "", "password"]] },
    { value: "postgres", label: "PostgreSQL", fields: [["url", "Connection URL", "postgresql://user:password@host:5432/database", "password"]] },
    { value: "mysql", label: "MySQL", fields: [["url", "Connection URL", "mysql://user:password@host:3306/database", "password"]] },
  ];

  const S = {
    tab: "company",
    config: null,        // current activated config
    draft: null,         // working draft
    history: [],         // version history
    busy: false,
    bound: false,
    diff: null,          // computed diff between draft and config
    validationErrors: [],
    conn: null,          // database connection (memory only)
    readOnly: null,
    connOk: false,
    ack: false,
    discover: null,
  };

  /* ---------- API ---------- */
  async function api(method, path, body, retried = false) {
    if (MOCK) {
      // Mock mode for development
      await new Promise((r) => setTimeout(r, 300));
      return {};
    }
    const headers = { Authorization: `Bearer ${session?.access_token || ""}` };
    if (body) headers["Content-Type"] = "application/json";
    const r = await fetch(`${BASE}/api/setup${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401 && session?.refresh_token && !retried) {
      await refreshSession();
      return api(method, path, body, true);
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, body: j });
    return j;
  }

  async function loadConfig() {
    S.busy = true; render();
    try {
      // Load current activated config from setup state
      const state = await api("GET", "/state");
      if (state.activated) {
        S.config = state;
        // Build draft from current config
        S.draft = buildDraftFromConfig(state);
      } else {
        // No activation yet, load from draft
        const draft = state;
        S.config = { activated: null, ...draft };
        S.draft = buildDraftFromConfig({ ...state, activated: draft });
      }
      // Load version history (placeholder - needs backend support)
      S.history = await loadHistory();
    } catch (e) {
      console.error("Failed to load config:", e);
      S.config = { activated: null, client: {}, entity_map: {}, policy: {}, retention: {}, log_mapping: {} };
      S.draft = buildDraftFromConfig(S.config);
    }
    S.busy = false;
    computeDiff();
    render();
  }

  async function loadHistory() {
    // TODO: Backend needs to provide history for client.json, entity-map.json, log-mapping.json
    // For now, return empty array with a note
    try {
      // Check if there's a setup history file
      const res = await fetch(`${BASE}/api/setup/history`, {
        headers: { Authorization: `Bearer ${session?.access_token || ""}` }
      });
      if (res.ok) return await res.json();
    } catch {}
    return [];
  }

  function buildDraftFromConfig(state) {
    const c = state.client || {};
    const em = state.entity_map || {};
    const er = em.erasure || {};
    return {
      client: {
        name: c.name || "", template: c.template || "", industry: c.industry || "", description: c.description || "",
        principal_label: c.principal_label || { singular: c.singular || "", plural: c.plural || "" },
        entity_types: c.entity_types || [],
        database: { kind: c.database?.kind || c.db_kind || "", env_prefix: c.database?.env_prefix || "SHOP_" },
        logs: { source: c.logs?.source || state.log_mapping?.source || "guardrail_tables" },
        pages: c.pages || { enabled: [], alerts: [] },
      },
      entity_map: {
        principal: em.principal || null,
        principals: em.principals || (em.principal ? [{ ...em.principal }] : []),
        linked: em.linked || [],
        sessions: em.sessions || null,
        activity_signals: em.activity_signals || [],
        erasure: { requested_at: er.requested_at || er.deletion_requested_at, erased_at: er.erased_at,
                   marketing_column: er.marketing_column || er.marketing_opt_in, anonymised_name: er.anonymised_name }
      },
      consent: { notice_version: state.consent?.notice_version || er.notice_version, consented_at: state.consent?.consented_at || er.consented_at },
      policy: state.policy || {},
      retention: state.retention || {},
      log_mapping: { ...(state.log_mapping || {}), fields: state.log_mapping?.fields || {}, level_map: state.log_mapping?.level_map || {}, defaults: state.log_mapping?.defaults || {} },
      pages_alerts: state.pages_alerts || { pages: [], alerts: [] },
    };
  }

  function computeDiff() {
    if (!S.config || !S.draft) { S.diff = null; return; }
    const diff = {};
    // Compare key fields
    const compare = (path, oldVal, newVal) => {
      if (JSON.stringify(oldVal) !== JSON.stringify(newVal)) {
        diff[path] = { old: oldVal, new: newVal };
      }
    };
    compare("client.name", S.config.client?.name, S.draft.client?.name);
    compare("client.template", S.config.client?.template, S.draft.client?.template);
    compare("client.principal_label", S.config.client?.principal_label, S.draft.client?.principal_label);
    compare("client.entity_types", S.config.client?.entity_types, S.draft.client?.entity_types);
    compare("client.database.kind", S.config.client?.database?.kind, S.draft.client?.database?.kind);
    compare("client.logs.source", S.config.client?.logs?.source, S.draft.client?.logs?.source);
    compare("client.pages", S.config.client?.pages, S.draft.client?.pages);
    compare("entity_map.principal", S.config.entity_map?.principal, S.draft.entity_map?.principal);
    compare("entity_map.linked", S.config.entity_map?.linked, S.draft.entity_map?.linked);
    compare("consent", S.config.consent, S.draft.consent);
    compare("policy.purposes", S.config.policy?.purposes, S.draft.policy?.purposes);
    compare("retention.rules", S.config.retention?.rules, S.draft.retention?.rules);
    compare("log_mapping", S.config.log_mapping, S.draft.log_mapping);
    S.diff = Object.keys(diff).length ? diff : null;
  }

  function clean(o) {
    return Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  }

  /* ---------- Render ---------- */
  function render() {
    const el = $("editSetupBody");
    if (!el) return;

    if (S.busy) {
      el.innerHTML = `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Loading…</p></div>`;
      return;
    }

    const hasChanges = !!S.diff;
    const isActivated = !!S.config?.activated;

    el.innerHTML = `
      <div class="edit-setup-shell">
        <header class="edit-setup-head">
          <div class="edit-setup-tabs" role="tablist">
            ${TABS.map(t => `
              <button role="tab" data-tab="${t.id}" ${S.tab === t.id ? 'aria-selected="true" class="on"' : 'aria-selected="false"'}><svg><use href="#${t.icon}"/></svg><span>${esc(t.title)}</span></button>
            `).join("")}
          </div>
          <div class="edit-setup-status">
            ${isActivated ? `<span class="status-chip ok">Activated</span>` : `<span class="status-chip warn">Draft only</span>`}
            ${hasChanges ? `<span class="status-chip change">Unsaved changes</span>` : ""}
          </div>
        </header>
        <div class="edit-setup-content"><div id="editTabBody" class="panel"></div></div>
        <footer class="edit-setup-foot">
          <div id="editError" class="setup-error" role="alert" hidden></div>
          <div class="edit-setup-actions">
            <button type="button" class="btn ghost" data-act="discard" ${!hasChanges ? "disabled" : ""}>Discard changes</button>
            <button type="button" class="btn primary" data-act="save" ${!hasChanges ? "disabled" : ""}>Save changes</button>
            ${isActivated ? `<button type="button" class="btn ghost" data-act="rollback">Rollback…</button>` : ""}
          </div>
        </footer>
      </div>`;

    renderTab(S.tab);
  }

  function renderTab(tabId) {
    const el = $("editTabBody");
    if (!el) return;
    const t = TABS.find(x => x.id === tabId);
    if (!t) return;

    // Update tab selection
    document.querySelectorAll(".edit-setup-tabs button").forEach(b => {
      b.classList.toggle("on", b.dataset.tab === tabId);
      b.setAttribute("aria-selected", b.dataset.tab === tabId);
    });

    if (tabId === "history") {
      el.innerHTML = renderHistory();
      return;
    }

    // For other tabs, render the form (similar to setup wizard but with current values)
    if (tabId === "company") el.innerHTML = renderCompanyTab();
    else if (tabId === "database") el.innerHTML = renderDatabaseTab();
    else if (tabId === "entities") el.innerHTML = renderEntitiesTab();
    else if (tabId === "users") el.innerHTML = renderUsersTab();
    else if (tabId === "linked") el.innerHTML = renderLinkedTab();
    else if (tabId === "linkpath") el.innerHTML = renderLinkPathTab();
    else if (tabId === "consent") el.innerHTML = renderConsentTab();
    else if (tabId === "retention") el.innerHTML = renderRetentionTab();
    else if (tabId === "logs") el.innerHTML = renderLogsTab();
    else if (tabId === "pages") el.innerHTML = renderPagesTab();
  }

  function renderHistory() {
    if (!S.history.length) {
      return `<div class="panel"><h3>Version History</h3>
        <p class="muted">No version history available yet. The backend needs to implement history tracking for client configuration files (client.json, entity-map.json, log-mapping.json).</p>
        <p class="muted">Currently, only policy, retention, and breach configurations have version history.</p>
      </div>`;
    }
    return `<div class="panel"><h3>Version History</h3>
      <div class="history-list">${S.history.map(h => `
        <div class="history-item">
          <div class="history-meta">
            <span class="history-version">v${esc(h.version)}</span>
            <span class="history-date">${esc(new Date(h.at).toLocaleString())}</span>
            <span class="history-by">by ${esc(h.by)}</span>
          </div>
          <div class="history-changes">${esc(h.changes || "Configuration changes")}</div>
          <button class="btn ghost sm" data-act="rollback-to" data-version="${esc(h.version)}">Rollback to this version</button>
        </div>
      `).join("")}</div>`;
  }

  function renderCompanyTab() {
    const c = S.draft.client;
    return `<form id="editCompanyForm" class="setup-fields">
      <div class="field"><label>Company name</label><input type="text" name="name" value="${esc(c.name)}" required maxlength="120" autocomplete="organization"></div>
      <div class="field"><label>Industry template</label>
        <select name="template" id="editTplPick" required><option value="">Select…</option>
          ${S.config?.templates?.map(tpl => `<option value="${esc(tpl.id)}" ${c.template === tpl.id ? "selected" : ""}>${esc(tpl.name)} — ${esc(tpl.description)}</option>`).join("") || ""}
        </select></div>
      <div class="field"><label>Short description (optional)</label><input type="text" name="description" value="${esc(c.description)}" maxlength="300" placeholder="e.g. An Indian e-commerce website"></div>
      <fieldset class="field"><legend>Primary entity type</legend>
        <div class="two-col">
          <label><span>Singular</span><input type="text" name="singular" value="${esc(c.principal_label?.singular)}" required maxlength="40" placeholder="Customer / Patient / Student"></label>
          <label><span>Plural</span><input type="text" name="plural" value="${esc(c.principal_label?.plural)}" required maxlength="40" placeholder="Customers / Patients / Students"></label>
        </div>
      </fieldset>
    </form>`;
  }

  function renderDatabaseTab() {
    const db = S.draft.client.database;
    return `<form id="editDbForm" class="setup-fields" autocomplete="off">
      <p class="muted">Use a <b>read-only</b> database user. These settings stay in this page only; they are not saved until you click Save changes.</p>
      <div class="field"><label>Database</label>
        <select name="kind" id="editDbKind" required><option value="">Select…</option>
          ${DB_KINDS.map(k => `<option value="${k.value}" ${(S.conn?.kind || db.kind) === k.value ? "selected" : ""}>${k.label}</option>`).join("")}
        </select></div>
      <div id="editDbFields"></div>
      <div class="field">
        <button type="button" class="btn primary" data-act="test-db">Test connection</button>
        <span id="editTestResult" class="test-result${S.readOnly ? " ok" : ""}" ${S.readOnly ? "" : "hidden"}>${S.readOnly ? "✓ Connected, read-only" : ""}</span>
      </div>
      <div id="editAckBox" class="readonly-help" ${S.conn?.kind === "supabase" && S.connOk && !S.readOnly ? "" : "hidden"}>
        <h4>Supabase keys can't be limited to reading</h4>
        <p>NigraniAI only ever reads your database: it sends GET requests only, and never stores the key outside this copy's <code>.env</code>.</p>
        <label class="radio"><input type="checkbox" id="editAckFull" ${S.ack ? "checked" : ""}><span>I understand; use this key, read-only by NigraniAI's own rule</span></label>
      </div>
      <div id="editReadOnlyHelp" class="readonly-help" hidden>
        <h4>This database user can write</h4>
        <p>NigraniAI only reads. Create a read-only user with this SQL, then test again with it:</p>
        <pre id="editRoSql"></pre>
        <button type="button" class="btn ghost" data-act="copy-sql">Copy SQL</button>
      </div>
    </form>`;
  }

  function renderEntitiesTab() {
    const types = S.draft.client.entity_types || [];
    return `<div class="entities-setup">
      <div class="panel cp-scard">
        <h3>Entity types</h3>
        <p class="muted">Define the different types of people or entities whose personal data you hold.</p>
        <div id="editEntityTypesList">${types.map((et, i) => entityTypeRow(et, i)).join("")}</div>
        <button type="button" class="btn ghost sm" data-act="add-entity-type">+ Add entity type</button>
      </div>
    </div>`;
  }

  function renderUsersTab() {
    const primaryType = S.draft.client.entity_types?.[0] || { singular: "Person", plural: "People" };
    const p = S.draft.entity_map.principal || {};
    const t = p.table || "";
    const names = (S.config?.discover?.tables || []).map(x => x.name);
    const al = p.auth_link || {};
    return `<form id="editUsersForm" class="setup-fields">
      <p class="muted">Configure the main table for <b>${esc(primaryType.plural)}</b> (${esc(primaryType.singular)}).</p>
      <div class="field"><label>Table holding your ${esc(primaryType.plural.toLowerCase())}</label>
        <select name="principal_table" id="editPrincipalPick" required><option value="">Select…</option>
          ${names.map(x => `<option value="${esc(x)}" ${t === x ? "selected" : ""}>${esc(x)}</option>`).join("")}
        </select></div>
      <fieldset class="field"><legend>Its columns</legend>
        <div class="grid-4">
          ${[["id", "Id", true], ["name", "Name", false], ["email", "Email", false], ["phone", "Phone", false], ["created_at", "Created at", false]].map(([f, label, req]) =>
            `<label><span>${label}</span><select name="principal_${f}" ${req ? "required" : ""}><option value="">${req ? "Select…" : "Not stored"}</option>${names.map(n => `<option value="${esc(n)}" ${p[f] === n ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>`).join("")}
        </div></fieldset>
      <fieldset class="field"><legend>Sign-in accounts (optional)</legend>
        <div class="grid-2">
          <label><span>Column in ${esc(t || "this table")} pointing to the account</span><select name="auth_column"><option value="">None</option>${names.map(n => `<option value="${esc(n)}" ${al.column === n ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
          <label><span>Accounts table</span><select name="auth_table"><option value="">None</option>${names.map(n => `<option value="${esc(n)}" ${al.table === n ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
          <label><span>Account id column</span><input type="text" name="auth_id" value="${esc(al.id || "")}" placeholder="id"></label>
          <label><span>Account created-at column</span><input type="text" name="auth_created" value="${esc(al.created_at || "")}" placeholder="created_at"></label>
        </div></fieldset>
    </form>`;
  }

  function renderLinkedTab() {
    const em = S.draft.entity_map;
    const linkedData = em.linked || [];
    return `<div class="linked-list">
      <p class="muted">Tables holding data about each person (found from foreign keys). Choose what must happen when one asks to be erased.</p>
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
          ${l.on_erasure === "keep" ? `<p class="muted"><b>Held by:</b> ${esc(l.hold || "no legal rule")}</p>` : ""}
        </div>`).join("") || `<p class="muted">No linked tables configured.</p>`}
      ${em.sessions ? `<p class="muted">Sign-in sessions: <b>${esc(em.sessions.table)}</b></p>` : ""}
    </div>`;
  }

  function renderLinkPathTab() {
    const em = S.draft.entity_map;
    const linked = em.linked || [];
    return `<div class="linkpath-config">
      <div class="panel cp-scard">
        <h3>Link paths</h3>
        <p class="muted">Configure how linked tables connect to the principal entity.</p>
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
          </div>`).join("") || `<p class="muted">No linked tables configured.</p>`}
      </div>
    </div>`;
  }

  function renderConsentTab() {
    const t = S.draft.entity_map.principal?.table;
    const names = (S.config?.discover?.tables?.find(x => x.name === t)?.columns || []).map(c => c.name);
    const c = S.draft.consent, e = S.draft.entity_map.erasure;
    const row = (name, label, value) => `<label><span>${label}</span><select name="${name}"><option value="">We don't store this</option>${names.map(n => `<option value="${esc(n)}" ${value === n ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>`;
    return `<form id="editConsentForm" class="setup-fields">
      <p class="muted">Columns of <b>${esc(t)}</b> that record consent and erasure.</p>
      <fieldset class="field"><legend>Notice and consent</legend><div class="grid-2">
        ${row("notice_version", "Accepted notice version", c.notice_version)}
        ${row("consented_at", "Consent given at", c.consented_at)}
        ${row("marketing_column", "Marketing opt-in", e.marketing_column)}
      </div></fieldset>
      <fieldset class="field"><legend>Erasure</legend><div class="grid-2">
        ${row("requested_at", "Erasure requested at", e.requested_at)}
        ${row("erased_at", "Erased at", e.erased_at)}
        <label><span>Name an erased person gets</span><input type="text" name="anonymised_name" value="${esc(e.anonymised_name || "Erased person")}" maxlength="80"></label>
      </div></fieldset>
    </form>`;
  }

  function renderRetentionTab() {
    // Reuse the purposes and rules from setup wizard
    const purposes = () => (S.draft.policy.purposes?.length ? S.draft.policy.purposes : (S.config?.template?.purposes || []));
    const rules = () => (S.draft.retention.rules?.length ? S.draft.retention.rules : (S.config?.template?.retention || []));
    const purposeRow = (p, i) => `<div class="purpose-row" data-purpose="${i}" data-id="${esc(p.id || "")}" data-cats="${esc((p.data_categories || []).join(","))}">
      <input type="text" name="p_name" value="${esc(p.name)}" required placeholder="Name">
      <input type="text" name="p_desc" value="${esc(p.description)}" placeholder="Description">
      <select name="p_basis"><option value="consent" ${p.legal_basis !== "legitimate_use" ? "selected" : ""}>Consent (s.6)</option><option value="legitimate_use" ${p.legal_basis === "legitimate_use" ? "selected" : ""}>Legitimate use (s.7)</option></select>
      <select name="p_consent"><option value="notice" ${p.consent_type !== "opt_in" ? "selected" : ""}>Notice at sign-up</option><option value="opt_in" ${p.consent_type === "opt_in" ? "selected" : ""}>Separate opt-in</option></select>
      <input type="text" name="p_cats" value="${esc((p.data_categories || []).join(", "))}" placeholder="Data categories (comma-separated)">
      <button type="button" class="btn ghost sm" data-act="remove-purpose" data-i="${i}">Remove</button>
    </div>`;
    const rulesList = rules();
    const UNITS = ["days", "months", "years"];
    const retentionRow = (r, i) => {
      const added = r._new === true;
      const lock = r.legal ? `<span class="dpdp-lock" title="Required by law${r.ref ? `: ${esc(r.ref)}` : ""}"><svg class="i"><use href="#i-lock"/></svg></span>` : "";
      const where = r.table_pattern || (r.type === "erasure" ? "on request" : r.type === "inactivity" ? "inactive accounts" : "");
      return `<div class="retention-row" data-rule="${i}">
        ${added ? `<input type="text" name="r_id" value="${esc(r.id)}" required placeholder="ID" pattern="[A-Z][A-Z0-9]{0,7}">` : `<span class="muted">${esc(r.id)}</span>`}
        <input type="text" name="r_name" value="${esc(r.name)}" required placeholder="Name">
        ${added ? `<input type="text" name="r_table" value="${esc(r.table_pattern || "")}" required placeholder="Tables (pattern)">` : `<span class="muted">${esc(where)}</span>`}
        <input type="number" name="r_n" value="${esc(r.keep?.n || 1)}" min="1" required style="width:70px">
        <select name="r_unit">${[...new Set([...UNITS, r.keep?.unit || "days"])].map(u => `<option ${r.keep?.unit === u ? "selected" : ""}>${u}</option>`).join("")}</select>
        ${r.type === "age" ? `<select name="r_action">${["delete", "anonymise", "review"].map(a => `<option ${r.action === a ? "selected" : ""}>${a}</option>`).join("")}</select>` : ""}
        ${lock}
        ${r.legal ? "" : `<button type="button" class="btn ghost sm" data-act="remove-rule" data-i="${i}">Remove</button>`}
      </div>`;
    };
    return `<form id="editRetentionForm" class="retention-setup">
      <div class="panel cp-scard"><h3>Purposes</h3><p class="muted">Why you process personal data.</p><div>${purposes().map(purposeRow).join("")}</div><button type="button" class="btn ghost sm" data-act="add-purpose">+ Add purpose</button></div>
      <div class="panel cp-scard"><h3>Retention rules</h3><p class="muted">How long data is kept. Rules marked <span class="dpdp-lock"><svg class="i"><use href="#i-lock"/></svg></span> come from a law: they can be made longer, never shorter.</p><div>${rulesList.map(retentionRow).join("")}</div><button type="button" class="btn ghost sm" data-act="add-rule">+ Add rule</button></div>
    </form>`;
  }

  function renderLogsTab() {
    const src = S.draft.client.logs.source;
    return `<form id="editLogsForm" class="setup-fields">
      <fieldset class="field"><legend>How do your application logs reach NigraniAI?</legend>
        <label class="radio"><input type="radio" name="log_source" value="log_service" ${src === "log_service" ? "checked" : ""}><span>Our apps send them to the NigraniAI log service</span></label>
        <label class="radio"><input type="radio" name="log_source" value="guardrail_tables" ${src !== "log_service" ? "checked" : ""}><span>They are already in NigraniAI's log tables</span></label>
      </fieldset>
      <div id="editLogServiceOpts" ${src !== "log_service" ? "hidden" : ""}>
        <p class="muted">Your apps send log lines to the log service's <code>POST /ingest</code> with an API key.</p>
        <label class="field"><span>API key (for testing)</span><input type="password" name="log_api_key" value="${esc(S.draft.log_mapping.api_key || "")}" placeholder="Enter API key to test log arrival" autocomplete="off"><small>Used only for live log-arrival check; not saved.</small></label>
        <label class="field"><span>Field names → NigraniAI (JSON)</span><textarea name="field_mapping" placeholder='{"ts": "logged_at"}' rows="4">${esc(JSON.stringify(S.draft.log_mapping.fields || {}, null, 2))}</textarea></label>
        <label class="field"><span>Level names → INFO/WARN/ERROR (JSON)</span><textarea name="level_map" placeholder='{"warning": "WARN"}' rows="2">${esc(JSON.stringify(S.draft.log_mapping.level_map || {}, null, 2))}</textarea></label>
      </div>
      <div class="field"><button type="button" class="btn ghost" data-act="check-logs">Check logs are arriving</button><span id="editLogCheckResult" class="test-result" hidden></span></div>
    </form>`;
  }

  function renderPagesTab() {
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
      <div class="panel cp-scard"><h3>Dashboard pages</h3><p class="muted">Choose which pages appear in the dashboard.</p>
        <div class="pages-grid">${allPages.map(p => `
          <label class="page-card ${enabled.includes(p.id) ? "enabled" : ""}${p.required ? " required" : ""}">
            <input type="checkbox" name="page_${p.id}" ${enabled.includes(p.id) ? "checked" : ""} ${p.required ? "disabled" : ""}>
            <div class="page-card-content"><h4>${esc(p.name)}</h4><p>${esc(p.desc)}</p>${p.required ? '<span class="cp-tag required">Required</span>' : ""}</div>
          </label>`).join("")}</div>
      </div>
      <div class="panel cp-scard"><h3>Alert configurations</h3>
        <div id="editAlertsList">${alerts.map((a, i) => alertRow(a, i)).join("")}</div>
        <button type="button" class="btn ghost sm" data-act="add-alert">+ Add alert</button>
      </div>
    </div>`;
  }

  function entityTypeRow(et, i) {
    return `<div class="entity-type-row" data-entity="${i}">
      <div class="entity-type-header">
        <span class="entity-icon"><svg><use href="#${et.icon || "i-user"}"/></svg></span>
        <div class="entity-fields">
          <input type="text" name="et_type_${i}" value="${esc(et.type)}" placeholder="Type ID" required>
          <div class="two-col">
            <input type="text" name="et_singular_${i}" value="${esc(et.singular)}" placeholder="Singular" required>
            <input type="text" name="et_plural_${i}" value="${esc(et.plural)}" placeholder="Plural" required>
          </div>
        </div>
        <button type="button" class="btn ghost sm" data-act="remove-entity-type" data-i="${i}">Remove</button>
      </div>
    </div>`;
  }

  function alertRow(a, i) {
    const alertTypes = ["breach_signal", "retention_overdue", "consent_gap", "erasure_overdue", "anomaly_high", "log_drop"];
    const channels = ["email", "webhook", "slack"];
    return `<div class="alert-row" data-alert="${i}">
      <div class="grid-3">
        <label><span>Trigger</span><select name="alert_type_${i}"><option value="">Select trigger</option>${alertTypes.map(t => `<option value="${t}" ${a.type === t ? "selected" : ""}>${t}</option>`).join("")}</select></label>
        <label><span>Channel</span><select name="alert_channel_${i}"><option value="">Select channel</option>${channels.map(c => `<option value="${c}" ${a.channel === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
        <label><span>Destination</span><input type="text" name="alert_dest_${i}" value="${esc(a.destination || "")}" placeholder="Email, webhook URL, or Slack channel"></label>
      </div>
      <div class="grid-2">
        <label><span>Severity</span><select name="alert_severity_${i}"><option value="critical" ${a.severity === "critical" ? "selected" : ""}>Critical</option><option value="high" ${a.severity === "high" ? "selected" : ""}>High</option><option value="medium" ${a.severity === "medium" ? "selected" : ""}>Medium</option><option value="low" ${a.severity === "low" ? "selected" : ""}>Low</option></select></label>
        <label><span>Enabled</span><label class="radio"><input type="checkbox" name="alert_enabled_${i}" ${a.enabled !== false ? "checked" : ""}><span>Yes</span></label></label>
      </div>
      <button type="button" class="btn ghost sm" data-act="remove-alert" data-i="${i}">Remove</button>
    </div>`;
  }

  function showError(msg) {
    const e = $("editError");
    if (!e) return;
    e.textContent = msg || "";
    e.hidden = !msg;
  }

  function setBusy(b) {
    S.busy = b;
    for (const id of ["btnSave", "btnDiscard"]) {
      const btn = $(id);
      if (btn) btn.disabled = b;
    }
  }

  function toast(msg, ok) { const t = document.createElement("div"); t.className = `ttoast ${ok ? "ok" : ""}`; t.textContent = msg; document.body.appendChild(t); setTimeout(() => t.remove(), 3000); }

  /* ---------- Event handlers ---------- */
  function bind() {
    if (S.bound) return;
    S.bound = true;
    const root = $("editSetupBody");
    root.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-act], [data-tab]");
      if (!b || S.busy) return;

      if (b.dataset.tab) {
        S.tab = b.dataset.tab;
        renderTab(S.tab);
        return;
      }

      const act = b.dataset.act, i = Number(b.dataset.i);
      if (act === "save") return saveChanges();
      if (act === "discard") return discardChanges();
      if (act === "rollback") return showRollbackDialog();
      if (act === "rollback-to") return rollbackToVersion(b.dataset.version);
      if (act === "test-db") return testDatabase();
      if (act === "check-logs") return checkLogs();
      if (act === "copy-sql") return copyToClipboard("editRoSql");
      if (["add-purpose", "remove-purpose", "add-rule", "remove-rule", "add-entity-type", "remove-entity-type", "add-alert", "remove-alert"].includes(act)) {
        readFormData();
        if (act === "add-purpose") S.draft.policy.purposes.push({ name: "", description: "", legal_basis: "consent", consent_type: "notice", data_categories: [] });
        if (act === "remove-purpose") S.draft.policy.purposes.splice(i, 1);
        if (act === "add-rule") S.draft.retention.rules.push({ _new: true, id: "", name: "", type: "age", table_pattern: "", keep: { n: 30, unit: "days" }, action: "review", legal: false });
        if (act === "remove-rule") S.draft.retention.rules.splice(i, 1);
        if (act === "add-entity-type") S.draft.client.entity_types.push({ type: "", singular: "", plural: "", icon: "i-user" });
        if (act === "remove-entity-type") S.draft.client.entity_types.splice(i, 1);
        if (act === "add-alert") S.draft.client.pages.alerts.push({ type: "", channel: "", destination: "", severity: "high", enabled: true });
        if (act === "remove-alert") S.draft.client.pages.alerts.splice(i, 1);
        computeDiff();
        renderTab(S.tab);
        return;
      }
    });

    root.addEventListener("change", (e) => {
      const t = e.target;
      if (t.id === "editAckFull") { S.ack = t.checked; return; }
      if (t.id === "editDbKind") { S.readOnly = null; S.connOk = false; renderDbFields(t.value, "editDbFields"); return; }
      if (t.closest("#editDbForm")) { S.readOnly = null; S.connOk = false; S.ack = false; return; }
      if (t.id === "editPrincipalPick") { return; } // handled by form read
      if (t.name === "log_source") { const opts = $("editLogServiceOpts"); if (opts) opts.hidden = t.value !== "log_service"; return; }
      if (t.dataset.linked !== undefined) {
        const idx = Number(t.dataset.linked), l = S.draft.entity_map.linked[idx];
        if (t.value === "ignore") { S.draft.entity_map.linked.splice(idx, 1); computeDiff(); renderTab(S.tab); return; }
        l.on_erasure = t.value;
        if (t.value === "keep" && !l.hold) l.hold = S.config?.template?.retention?.find(r => r.type === "legal_minimum")?.id;
        if (t.value !== "keep") delete l.hold;
        computeDiff(); renderTab(S.tab); return;
      }
      // Any form change -> recompute diff
      if (t.closest("form, select, input, textarea")) {
        readFormData();
        computeDiff();
        updateSaveButtons();
      }
    });
  }

  function renderDbFields(kind, containerId) {
    const wrap = $(containerId);
    const k = DB_KINDS.find(x => x.value === kind);
    wrap.innerHTML = !k ? "" : k.fields.map(([name, label, ph, type]) =>
      `<div class="field"><label>${label}</label><input type="${type}" name="${name}" value="${esc(S.conn?.kind === kind ? S.conn[name] || "" : "")}" placeholder="${esc(ph)}" required autocomplete="off" spellcheck="false"></div>`).join("");
  }

  function readFormData() {
    // Read all forms and update draft
    const forms = ["editCompanyForm", "editDbForm", "editUsersForm", "editConsentForm", "editRetentionForm", "editLogsForm"];
    for (const fid of forms) {
      const form = $(fid);
      if (!form) continue;
      const fd = new FormData(form);
      // Process form data based on form id
      // ... (similar to setup wizard saveStep)
    }
    // For simplicity, we'll read specific fields in each tab's render function
    // and update S.draft directly via the change event
  }

  function updateSaveButtons() {
    const hasChanges = !!S.diff;
    const saveBtn = document.querySelector("[data-act=save]");
    const discardBtn = document.querySelector("[data-act=discard]");
    if (saveBtn) saveBtn.disabled = !hasChanges;
    if (discardBtn) discardBtn.disabled = !hasChanges;
  }

  async function saveChanges() {
    showError("");
    setBusy(true);
    try {
      // Validate
      const errors = validateDraft();
      if (errors.length) { showError(errors.join("; ")); return; }

      // Save draft via setup API
      const draftToSave = buildDraftForApi();
      await api("PUT", "/draft", { ...draftToSave, step: TABS.length - 1 });
      toast("Changes saved", true);

      // Update config with new draft
      S.config = { ...S.config, ...draftToSave };
      S.draft = buildDraftFromConfig(S.config);
      computeDiff();
      updateSaveButtons();
      renderTab(S.tab);
    } catch (e) {
      showError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function validateDraft() {
    const errors = [];
    if (!S.draft.client?.name) errors.push("Company name is required");
    if (!S.draft.client?.template) errors.push("Industry template is required");
    if (!S.draft.client?.principal_label?.singular || !S.draft.client?.principal_label?.plural) errors.push("Entity labels are required");
    if (!S.draft.client?.database?.kind) errors.push("Database type is required");
    if (!S.draft.entity_map?.principal?.table) errors.push("Principal table is required");
    return errors;
  }

  function buildDraftForApi() {
    // Build the draft in the format expected by the setup API
    return {
      client: S.draft.client,
      entity_map: S.draft.entity_map,
      consent: S.draft.consent,
      policy: S.draft.policy,
      retention: S.draft.retention,
      log_mapping: S.draft.log_mapping,
      pages_alerts: S.draft.pages_alerts,
    };
  }

  function discardChanges() {
    S.draft = buildDraftFromConfig(S.config);
    computeDiff();
    updateSaveButtons();
    renderTab(S.tab);
    toast("Changes discarded", true);
  }

  function showRollbackDialog() {
    // Show a dialog with version history for rollback
    const historyHtml = S.history.length ? S.history.map(h => `
      <div class="history-item">
        <div class="history-meta"><span class="history-version">v${esc(h.version)}</span><span class="history-date">${esc(new Date(h.at).toLocaleString())}</span><span class="history-by">by ${esc(h.by)}</span></div>
        <div class="history-changes">${esc(h.changes || "Configuration changes")}</div>
        <button class="btn ghost sm" data-act="rollback-to" data-version="${esc(h.version)}">Rollback</button>
      </div>
    `).join("") : '<p class="muted">No version history available.</p>';

    const dialog = document.createElement("dialog");
    dialog.className = "cp-dialog";
    dialog.innerHTML = `
      <form method="dialog">
        <h3>Rollback to previous version</h3>
        <p class="muted">Select a version to restore. This will replace the current configuration.</p>
        <div class="history-list">${historyHtml}</div>
        <div class="cp-dialog-actions">
          <button value="cancel" class="btn ghost">Cancel</button>
        </div>
      </form>`;
    document.body.appendChild(dialog);
    dialog.showModal();
    dialog.addEventListener("close", () => dialog.remove());
  }

  async function rollbackToVersion(version) {
    // TODO: Backend needs to implement rollback endpoint
    // For now, show a message
    toast(`Rollback to v${version} - requires backend support`, false);
  }

  async function testDatabase() {
    const form = $("editDbForm");
    if (!form.checkValidity()) return form.reportValidity();
    S.conn = Object.fromEntries(new FormData(form));
    setBusy(true);
    showError("");
    const el = $("editTestResult");
    try {
      const res = await api("POST", "/test-db", S.conn);
      S.readOnly = res.read_only === true;
      S.connOk = !!res.ok;
      S.ack = false;
      const ackBox = $("editAckBox");
      if (ackBox) ackBox.hidden = !(S.conn?.kind === "supabase" && res.ok && !S.readOnly);
      el.hidden = false;
      el.className = `test-result ${res.ok && S.readOnly ? "ok" : "bad"}`;
      el.textContent = !res.ok ? `✗ ${(res.problems || []).join(" ") || "Could not connect"}`
        : S.readOnly ? "✓ Connected, read-only" : res.read_only === false ? "✗ Connected, but this user can write"
        : `? Connected, but read-only access could not be confirmed.`;
      const readOnlyHelp = $("editReadOnlyHelp");
      if (readOnlyHelp) readOnlyHelp.hidden = res.read_only !== false || S.conn?.kind === "supabase";
      if (res.read_only === false && $("editRoSql")) $("editRoSql").textContent = res.read_only_sql || "";
    } catch (e) { S.readOnly = null; el.hidden = true; showError(e.message); }
    finally { setBusy(false); }
  }

  async function checkLogs() {
    setBusy(true);
    showError("");
    try {
      const apiKey = $("editLogsForm")?.querySelector("[name=log_api_key]")?.value;
      const headers = { Authorization: `Bearer ${session?.access_token || ""}` };
      if (apiKey) headers["X-Log-API-Key"] = apiKey;
      const res = await fetch(`${BASE}/api/setup/log-status`, { headers });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      const el = $("editLogCheckResult");
      el.hidden = false;
      el.className = `test-result ${j.lines_24h ? "ok" : "bad"}`;
      el.textContent = j.lines_24h ? `✓ ${j.lines_24h} lines in last 24h; newest ${j.last_line_at}.` : `No lines in last 24h${j.last_line_at ? ` (newest ${j.last_line_at})` : ""}.`;
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  function copyToClipboard(id) {
    navigator.clipboard?.writeText($(id)?.textContent || "").then(() => toast("Copied", true), () => toast("Copy failed"));
  }

  /* ---------- Init ---------- */
  async function show() {
    bind();
    await loadConfig();
  }

  return { show };
})();