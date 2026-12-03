/* Setup — onboarding wizard for any client.
   Steps: Company → Connect DB → Discover → Your Users → Linked Data → Consent →
   Purposes & Retention → Logs → Review & Activate.
   Mock mode: ?mock=setup loads fixtures from setup-fixtures/. */
const Setup = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const MOCK = new URLSearchParams(location.search).get("mock") === "setup";

  const STEPS = [
    { id: "company", title: "Company", icon: "i-shield" },
    { id: "connect", title: "Connect Database", icon: "i-server" },
    { id: "discover", title: "Discover", icon: "i-pulse" },
    { id: "users", title: "Your Users", icon: "i-users" },
    { id: "linked", title: "Linked Data", icon: "i-map" },
    { id: "consent", title: "Consent", icon: "i-consent" },
    { id: "retention", title: "Purposes & Retention", icon: "i-retention" },
    { id: "logs", title: "Logs", icon: "i-logs" },
    { id: "review", title: "Review & Activate", icon: "i-key" },
  ];

  const S = {
    step: 0,
    draft: { client: {}, entity_map: {}, policy: {}, retention: {}, log_mapping: {} },
    templates: [],
    discover: null,
    busy: false,
    error: "",
    mockFixtures: {},
  };

  const DB_KINDS = [
    { value: "supabase", label: "Supabase (PostgreSQL)", fields: ["SUPABASE_URL", "SUPABASE_SERVICE_KEY"] },
    { value: "postgres", label: "PostgreSQL", fields: ["DB_URL"] },
    { value: "mysql", label: "MySQL", fields: ["DB_URL"] },
  ];

  /* ---------- Mock fixtures ---------- */
  async function loadFixtures() {
    if (!MOCK) return;
    const names = ["state", "test-db", "discover", "templates", "draft", "activate", "log-status"];
    for (const n of names) {
      try {
        const r = await fetch(`setup-fixtures/${n}.json`, { cache: "no-store" });
        if (r.ok) S.mockFixtures[n] = await r.json();
      } catch {}
    }
  }

  /* ---------- API (real or mock) ---------- */
  async function api(method, path, body) {
    if (MOCK) {
      const key = path.split("/").pop().replace(/^setup\//, "");
      const fixture = S.mockFixtures[key];
      if (!fixture) throw new Error(`No mock fixture for ${key}`);
      await new Promise((r) => setTimeout(r, 300));
      if (fixture.error) throw new Error(fixture.error);
      return fixture;
    }
    const url = `${BASE}/api/setup${path}`;
    const headers = { Authorization: `Bearer ${session?.access_token || ""}` };
    if (body) headers["Content-Type"] = "application/json";
    const r = await fetch(url, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401 && session?.refresh_token) { await refreshSession(); return api(method, path, body); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, body: j });
    return j;
  }

  /* ---------- Render ---------- */
  function render() {
    const el = $("setupBody");
    if (!el) return;
    el.innerHTML = `
      <div class="setup-shell">
        <header class="setup-head">
          <div class="setup-progress" role="progressbar" aria-valuenow="${S.step + 1}" aria-valuemin="1" aria-valuemax="${STEPS.length}" aria-label="Setup progress">
            ${STEPS.map((s, i) => `
              <div class="setup-step${i === S.step ? " active" : ""}${i < S.step ? " done" : ""}" data-step="${i}">
                <span class="setup-step-num">${i + 1}</span>
                <span class="setup-step-title">${esc(s.title)}</span>
                <svg class="setup-step-icon"><use href="#${s.icon}"/></svg>
              </div>
            `).join("")}
          </div>
          <h2>Setup ${esc(CLIENT?.name || "your dashboard")}</h2>
        </header>
        <div class="setup-content">
          <div id="stepBody" class="panel setup-body"></div>
        </div>
        <footer class="setup-foot">
          <div id="stepError" class="setup-error" role="alert" hidden></div>
          <div class="setup-actions">
            <button id="btnBack" class="btn ghost" ${S.step === 0 ? "disabled" : ""} onclick="Setup.back()">Back</button>
            <button id="btnNext" class="btn primary" onclick="Setup.next()">${S.step === STEPS.length - 1 ? "Activate" : "Next"}</button>
          </div>
        </footer>
      </div>`;
    renderStep();
  }

  function renderStep() {
    const body = $("stepBody");
    const errEl = $("stepError");
    errEl.hidden = true; errEl.textContent = "";
    if (!body) return;
    const step = STEPS[S.step];
    body.innerHTML = steps[step.id]();
    afterRender(step.id);
  }

  function showError(msg) {
    const errEl = $("stepError");
    errEl.textContent = msg;
    errEl.hidden = false;
  }

  function setBusy(b) {
    S.busy = b;
    const btnNext = $("btnNext");
    const btnBack = $("btnBack");
    if (btnNext) { btnNext.disabled = b; if (b) btnNext.classList.add("loading"); else btnNext.classList.remove("loading"); }
    if (btnBack) btnBack.disabled = b || S.step === 0;
  }

  function toast(msg, ok) { const t = document.createElement("div"); t.className = `ttoast ${ok ? "ok" : ""}`; t.textContent = msg; document.body.appendChild(t); setTimeout(() => t.remove(), 3000); }

  /* ---------- Step renderers ---------- */
  const steps = {
    company: () => `
      <form id="companyForm">
        <div class="field"><label>Company name</label><input type="text" name="name" value="${esc(S.draft.client.name || "")}" required maxlength="120" autocomplete="organization"></div>
        <div class="field"><label>Industry template</label>
          <select name="template" required>
            <option value="">Select…</option>
            ${S.templates.map(t => `<option value="${esc(t.id)}" ${S.draft.client.template === t.id ? "selected" : ""}>${esc(t.name)} — ${esc(t.description)}</option>`).join("")}
          </select>
        </div>
        <fieldset class="field">
          <legend>What do you call your data principals?</legend>
          <div class="two-col">
            <label><span>Singular</span><input type="text" name="singular" value="${esc(S.draft.client.singular || "")}" required maxlength="40" placeholder="Customer / Patient / User" autocomplete="off"></label>
            <label><span>Plural</span><input type="text" name="plural" value="${esc(S.draft.client.plural || "")}" required maxlength="40" placeholder="Customers / Patients / Users" autocomplete="off"></label>
          </div>
          <p class="muted">Used everywhere in the dashboard (e.g. "Customer #123", "Patients past deadline").</p>
        </fieldset>
      </form>`,

    connect: () => `
      <form id="connectForm">
        <div class="field"><label>Database kind</label>
          <select name="kind" id="dbKind" required>
            <option value="">Select…</option>
            ${DB_KINDS.map(k => `<option value="${k.value}" ${S.draft.client.db_kind === k.value ? "selected" : ""}>${k.label}</option>`).join("")}
          </select>
        </div>
        <div id="dbFields" class="setup-fields"></div>
        <div class="field">
          <button type="button" class="btn primary" id="testConn" onclick="Setup.testConnection()">Test connection</button>
          <span id="testResult" class="test-result" hidden></span>
        </div>
        <div id="readOnlyHelp" class="readonly-help" hidden>
          <h4>Your database user can write</h4>
          <p>NigraniAI needs a read-only user. Run this SQL for your database kind:</p>
          <pre id="roSql"></pre>
          <button class="btn ghost" onclick="copyRoSql()">Copy SQL</button>
        </div>
      </form>`,

    discover: () => {
      if (!S.discover) return `<div class="setup-loading"><svg class="spin"><use href="#i-pulse"/></svg><p>Discovering tables and personal data…</p></div>`;
      const d = S.discover;
      return `
        <div class="discover-results">
          <p class="muted">Found <b>${d.tables?.length || 0}</b> tables. Personal columns detected in <b>${d.personal_columns?.length || 0}</b> columns.</p>
          <details open><summary>Tables</summary>
            <ul class="disc-list">${(d.tables || []).map(t => `<li>${esc(t.name)} (${t.columns?.length || 0} columns) ${t.personal ? '<span class="cp-tag warn">Personal data</span>' : ""}</li>`).join("")}</ul>
          </details>
          <details><summary>Personal columns (confidence ≥ 65)</summary>
            <ul class="disc-list">${(d.personal_columns || []).map(c => `<li>${esc(c.table)}.${esc(c.column)} — ${esc(c.kind)} (${c.confidence}%)</li>`).join("")}</ul>
          </details>
          <details><summary>Suggested principal table</summary>
            <p>${d.principal_candidates?.map(p => `<button class="btn ghost sm" data-principal="${esc(p.table)}" onclick="Setup.pickPrincipal('${esc(p.table)}')">${esc(p.table)}</button> (${esc(p.reason)})`).join(" ")}</p>
          </details>
        </div>`;
    },

    users: () => {
      const em = S.draft.entity_map;
      const principal = em.principal || {};
      const table = principal.table || "";
      const cols = S.discover?.tables?.find(t => t.name === table)?.columns || [];
      return `
        <form id="usersForm">
          <div class="field"><label>Principal table</label>
            <select name="principal_table" required>
              <option value="">Select…</option>
              ${(S.discover?.tables || []).map(t => `<option value="${esc(t.name)}" ${table === t.name ? "selected" : ""}>${esc(t.name)}</option>`).join("")}
            </select>
          </div>
          <fieldset class="field">
            <legend>Principal columns (required)</legend>
            <div class="grid-4">
              ${["id", "name", "email", "phone", "created_at"].map(f => `
                <label><span>${f}</span>
                  <select name="principal_${f}" ${f !== "phone" ? "required" : ""}>
                    <option value="">Select…</option>
                    ${cols.map(c => `<option value="${esc(c.name)}" ${principal[f] === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                  </select>
                </label>
              `).join("")}
            </div>
          </fieldset>
          <fieldset class="field">
            <legend>Auth link (optional, for sign-up time)</legend>
            <div class="two-col">
              <label><span>Auth table</span><input type="text" name="auth_table" value="${esc(principal.auth_link?.table || "")}" placeholder="auth_users"></label>
              <label><span>Auth id column</span><input type="text" name="auth_id" value="${esc(principal.auth_link?.id || "")}" placeholder="id"></label>
            </div>
            <div class="two-col">
              <label><span>Link column (in principal table)</span><input type="text" name="auth_link_col" value="${esc(principal.auth_link?.column || "")}" placeholder="auth_user_id"></label>
              <label><span>Auth created_at column</span><input type="text" name="auth_created" value="${esc(principal.auth_link?.created_at || "")}" placeholder="created_at"></label>
            </div>
          </fieldset>
        </form>`;
    },

    linked: () => {
      const linked = S.draft.entity_map.linked || [];
      return `
        <div class="linked-list">
          <p class="muted">Each table linked to your principal. Choose what happens on erasure.</p>
          ${linked.map((l, i) => `
            <div class="panel linked-item" data-idx="${i}">
              <div class="linked-head">
                <b>${esc(l.label || l.table)}</b> <span class="muted">(${esc(l.table)})</span>
              </div>
              <div class="field">
                <label>Erasure action</label>
                <select name="on_erasure" data-idx="${i}" onchange="Setup.updateLinked(${i}, this.value)">
                  <option value="delete" ${l.on_erasure === "delete" ? "selected" : ""}>Delete — remove all rows</option>
                  <option value="anonymise" ${l.on_erasure === "anonymise" ? "selected" : ""}>Anonymise — keep rows, strip identifiers</option>
                  <option value="keep" ${l.on_erasure === "keep" ? "selected" : ""}>Keep (legal hold) — cannot delete</option>
                  <option value="report" ${l.on_erasure === "report" ? "selected" : ""}>Just report — count only</option>
                </select>
              </div>
              ${l.hold ? `<p class="muted"><b>Legal hold:</b> ${esc(l.hold)} (from template)</p>` : ""}
              <input type="hidden" name="linked_table_${i}" value="${esc(l.table)}">
              <input type="hidden" name="linked_via_${i}" value="${esc(l.via)}">
            </div>
          `).join("") || `<p class="muted">No linked tables found. Check foreign keys in Discover.</p>`}
        </div>`;
    },

    consent: () => {
      const em = S.draft.entity_map;
      const erasure = em.erasure || {};
      const cols = S.discover?.tables?.find(t => t.name === em.principal?.table)?.columns || [];
      const principalSingular = term("singular");
      const principalPlural = term("plural");
      return `
        <form id="consentForm">
          <p class="muted">Map your consent facts to columns. "We don't store this" is allowed.</p>
          <fieldset class="field">
            <legend>Notice & consent</legend>
            <div class="grid-2">
              <label><span>Notice version column</span>
                <select name="notice_version">
                  <option value="">We don't store this</option>
                  ${cols.map(c => `<option value="${esc(c.name)}" ${erasure.notice_version === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
              </label>
              <label><span>Consented at column</span>
                <select name="consented_at">
                  <option value="">We don't store this</option>
                  ${cols.map(c => `<option value="${esc(c.name)}" ${erasure.consented_at === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
              </label>
            </div>
          </fieldset>
          <fieldset class="field">
            <legend>Marketing & erasure</legend>
            <div class="grid-2">
              <label><span>Marketing opt-in column</span>
                <select name="marketing_opt_in">
                  <option value="">We don't store this</option>
                  ${cols.map(c => `<option value="${esc(c.name)}" ${erasure.marketing_opt_in === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
              </label>
              <label><span>Deletion requested at column</span>
                <select name="deletion_requested_at">
                  <option value="">We don't store this</option>
                  ${cols.map(c => `<option value="${esc(c.name)}" ${erasure.deletion_requested_at === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
              </label>
              <label><span>Erased at column</span>
                <select name="erased_at">
                  <option value="">We don't store this</option>
                  ${cols.map(c => `<option value="${esc(c.name)}" ${erasure.erased_at === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
              </label>
              <label><span>Anonymised ${principalSingular} name</span>
                <input type="text" name="anonymised_name" value="${esc(erasure.anonymised_name || `Erased ${principalSingular}`)}" placeholder="Erased ${principalSingular}">
              </label>
            </div>
          </fieldset>
        </form>`;
    },

    retention: () => {
      const tpl = S.templates.find(t => t.id === S.draft.client.template);
      const purposes = tpl?.purposes || [];
      const retention = tpl?.retention || [];
      return `
        <div class="retention-setup">
          <div class="panel cp-scard">
            <h3>Purposes (from template)</h3>
            <p class="muted">Edit, add or remove purposes. These drive consent rules and retention.</p>
            <div id="purposesList">${purposes.map((p, i) => purposeRow(p, i)).join("")}</div>
            <button class="btn ghost sm" onclick="Setup.addPurpose()">+ Add purpose</button>
          </div>
          <div class="panel cp-scard">
            <h3>Retention rules (from template)</h3>
            <p class="muted">Map each rule to a table. Rules marked <span class="dpdp-lock" title="Legal minimum"><svg class="i"><use href="#i-lock"/></svg></span> cannot be shortened.</p>
            <div id="retentionList">${retention.map((r, i) => retentionRow(r, i)).join("")}</div>
            <button class="btn ghost sm" onclick="Setup.addRetention()">+ Add rule</button>
          </div>
        </div>`;
    },

    logs: () => `
      <form id="logsForm">
        <fieldset class="field">
          <legend>How do logs reach NigraniAI?</legend>
          <label class="radio"><input type="radio" name="log_source" value="log_service" ${S.draft.log_mapping?.source === "log_service" ? "checked" : ""} onchange="Setup.toggleLogSource()"><span>Send to the NigraniAI Log Service</span></label>
          <label class="radio"><input type="radio" name="log_source" value="guardrail_tables" ${S.draft.log_mapping?.source !== "log_service" ? "checked" : ""} onchange="Setup.toggleLogSource()"><span>Already in NigraniAI tables (guardrail)</span></label>
        </fieldset>
        <div id="logServiceOpts" class="setup-fields" ${S.draft.log_mapping?.source !== "log_service" ? "hidden" : ""}>
          <p class="muted">Your developers send logs to <code>${BASE.replace(":8091", ":8092")}/ingest</code> with an ingest key.</p>
          <p class="muted">Get a key from the admin (CLI: <code>python consent_service/server.py ingest-key &lt;client&gt;</code>).</p>
          <p class="muted">Example (clinic): see <code>test-apps/clinic/logs/generate.py --send URL KEY</code>.</p>
        </div>
        <div id="guardrailOpts" class="setup-fields" ${S.draft.log_mapping?.source === "log_service" ? "hidden" : ""}>
          <label class="field"><span>Field mapping (optional)</span>
            <textarea name="field_mapping" placeholder='{"their_field": "our_field"}' rows="4">${esc(JSON.stringify(S.draft.log_mapping?.fields || {}, null, 2))}</textarea>
          </label>
          <div class="field">
            <label><span>Level map (optional)</span>
              <textarea name="level_map" placeholder='{"warning": "WARN"}' rows="2">${esc(JSON.stringify(S.draft.log_mapping?.level_map || {}, null, 2))}</textarea>
            </label>
          </div>
          <button type="button" class="btn primary" onclick="Setup.checkLogs()">Check logs are arriving</button>
          <span id="logCheckResult" class="test-result" hidden></span>
        </div>
      </form>`,

    review: () => {
      const d = S.draft;
      const principalSingular = term("singular");
      const principalPlural = term("plural");
      return `
        <div class="review-summary">
          <section class="panel"><h3>Company</h3><p>${esc(d.client?.name)} (${esc(d.client?.template)}) — ${esc(d.client?.singular)} / ${esc(d.client?.plural)}</p></section>
          <section class="panel"><h3>Database</h3><p>${esc(d.client?.db_kind)} — ${d.client?.db_url ? "configured" : "not set"}</p></section>
          <section class="panel"><h3>Principal</h3><p>${esc(d.entity_map?.principal?.table)} (id: ${esc(d.entity_map?.principal?.id)})</p></section>
          <section class="panel"><h3>Linked tables</h3><p>${(d.entity_map?.linked || []).map(l => `${esc(l.label)} → ${l.on_erasure}`).join(", ") || "none"}</p></section>
          <section class="panel"><h3>Consent columns</h3><p>${Object.entries(d.entity_map?.erasure || {}).filter(([k]) => k !== "anonymised_name").map(([k, v]) => `${k}: ${v || "not stored"}`).join(", ")}</p></section>
          <section class="panel"><h3>Purposes & Retention</h3><p>${(d.policy?.purposes || []).length} purposes, ${(d.retention?.rules || []).length} retention rules</p></section>
          <section class="panel"><h3>Logs</h3><p>${d.log_mapping?.source === "log_service" ? "Log Service" : "Guardrail tables"}</p></section>
          ${S.draft.baseline ? `<section class="panel ${S.draft.baseline.ok ? "ok" : "warn"}"><h3>Baseline check</h3><p>${S.draft.baseline.ok ? "✓ All legal minimums satisfied" : "⚠ Issues: " + (S.draft.baseline.issues || []).map(esc).join(", ")}</p></section>` : ""}
        </div>`;
    },
  };

  function purposeRow(p, i) {
    return `<div class="purpose-row" data-idx="${i}">
      <input type="text" name="purpose_name_${i}" value="${esc(p.name)}" required placeholder="Name">
      <input type="text" name="purpose_desc_${i}" value="${esc(p.description)}" placeholder="Description">
      <select name="purpose_basis_${i}">
        <option value="consent" ${p.legal_basis === "consent" ? "selected" : ""}>Consent (s.6)</option>
        <option value="legitimate_use" ${p.legal_basis === "legitimate_use" ? "selected" : ""}>Legitimate use (s.7)</option>
      </select>
      <select name="purpose_consent_${i}">
        <option value="notice" ${p.consent_type === "notice" ? "selected" : ""}>Notice at sign-up</option>
        <option value="opt_in" ${p.consent_type === "opt_in" ? "selected" : ""}>Separate opt-in</option>
      </select>
      <button type="button" class="btn ghost sm" onclick="Setup.removePurpose(${i})" aria-label="Remove purpose">Remove</button>
    </div>`;
  }

  function retentionRow(r, i) {
    const lock = r.legal ? `<span class="dpdp-lock" title="Legal minimum"><svg class="i"><use href="#i-lock"/></svg></span>` : "";
    return `<div class="retention-row" data-idx="${i}">
      <input type="text" name="ret_id_${i}" value="${esc(r.id)}" required placeholder="ID">
      <input type="text" name="ret_name_${i}" value="${esc(r.name)}" required placeholder="Name">
      <select name="ret_type_${i}" ${r.legal ? "disabled" : ""}>
        <option value="age" ${r.type === "age" ? "selected" : ""}>After a period</option>
        <option value="legal_minimum" ${r.type === "legal_minimum" ? "selected" : ""}>Legal minimum</option>
        <option value="inactivity" ${r.type === "inactivity" ? "selected" : ""}>Inactivity</option>
        <option value="erasure" ${r.type === "erasure" ? "selected" : ""}>Erasure request</option>
      </select>
      <input type="text" name="ret_table_${i}" value="${esc(r.table_pattern || "")}" placeholder="Table pattern" required>
      <input type="text" name="ret_keep_${i}" value="${esc(r.keep?.n || "")}" placeholder="n" style="width:50px"> <select name="ret_unit_${i}"><option value="days">days</option><option value="months">months</option><option value="years">years</option></select>
      <select name="ret_action_${i}"><option value="delete">Delete</option><option value="anonymise">Anonymise</option><option value="review">Review</option></select>
      ${lock}
      <button type="button" class="btn ghost sm" onclick="Setup.removeRetention(${i})" aria-label="Remove rule">Remove</button>
    </div>`;
  }

  function afterRender(stepId) {
    if (stepId === "connect") {
      const sel = $("dbKind");
      sel.onchange = () => renderDbFields(sel.value);
      renderDbFields(sel.value);
    }
    if (stepId === "discover" && !S.discover) runDiscover();
    if (stepId === "retention") {
      // Ensure dynamic labels update
      const purposesList = $("purposesList");
      const retentionList = $("retentionList");
    }
  }

  function renderDbFields(kind) {
    const wrap = $("dbFields");
    const k = DB_KINDS.find(x => x.value === kind);
    if (!k) { wrap.innerHTML = ""; return; }
    const vals = S.draft.client.db_fields || {};
    wrap.innerHTML = k.fields.map(f => `
      <div class="field"><label>${f}</label><input type="text" name="db_${f.toLowerCase()}" value="${esc(vals[f] || "")}" ${f !== "DB_URL" ? 'placeholder="https://…"' : 'placeholder="postgresql://user:pass@host:5432/db"'} required></div>
    `).join("");
  }

  /* ---------- Actions ---------- */
  async function next() {
    if (S.busy) return;
    if (!await saveStep(S.step)) return;
    if (S.step < STEPS.length - 1) { S.step++; render(); }
    else await activate();
  }

  function back() {
    if (S.busy || S.step === 0) return;
    S.step--; render();
  }

  async function saveStep(stepIdx) {
    const step = STEPS[stepIdx];
    const form = document.getElementById(`${step.id}Form`);
    if (form && !form.checkValidity()) { form.reportValidity(); return false; }
    const data = form ? Object.fromEntries(new FormData(form)) : {};

    switch (step.id) {
      case "company":
        S.draft.client = { name: data.name, template: data.template, principal_label: { singular: data.singular, plural: data.plural } };
        break;
      case "connect":
        const kind = data.kind;
        const fields = {}; DB_KINDS.find(k => k.value === kind)?.fields.forEach(f => fields[f] = data[`db_${f.toLowerCase()}`]);
        S.draft.client.db_kind = kind; S.draft.client.db_fields = fields;
        break;
      case "users":
        S.draft.entity_map.principal = {
          table: data.principal_table,
          id: data.principal_id, name: data.principal_name, email: data.principal_email,
          phone: data.principal_phone, created_at: data.principal_created_at,
          auth_link: data.auth_table ? { table: data.auth_table, id: data.auth_id, column: data.auth_link_col, created_at: data.auth_created } : undefined
        };
        break;
      case "linked":
        break; // updated onchange
      case "consent":
        S.draft.entity_map.erasure = {
          notice_version: data.notice_version || undefined,
          consented_at: data.consented_at || undefined,
          marketing_opt_in: data.marketing_opt_in || undefined,
          deletion_requested_at: data.deletion_requested_at || undefined,
          erased_at: data.erased_at || undefined,
          anonymised_name: data.anonymised_name || `Erased ${term("singular")}`,
        };
        break;
      case "retention":
        break; // updated inline
      case "logs":
        S.draft.log_mapping = {
          source: data.log_source,
          fields: data.field_mapping ? JSON.parse(data.field_mapping) : {},
          level_map: data.level_map ? JSON.parse(data.level_map) : {},
        };
        break;
    }
    await saveDraft();
    return true;
  }

  function updateLinked(idx, val) {
    if (S.draft.entity_map.linked[idx]) S.draft.entity_map.linked[idx].on_erasure = val;
  }

  function pickPrincipal(table) {
    const t = S.discover.tables.find(x => x.name === table);
    const cols = t?.columns || [];
    S.draft.entity_map.principal = { table, id: cols.find(c => c.name === "id")?.name || cols[0]?.name, name: cols.find(c => /name/i.test(c.name))?.name, email: cols.find(c => /email/i.test(c.name))?.name, phone: cols.find(c => /phone|mobile/i.test(c.name))?.name, created_at: cols.find(c => /created/i.test(c.name))?.name };
    if (S.step === 3) render();
  }

  function addPurpose() { S.draft.policy.purposes = S.draft.policy.purposes || []; S.draft.policy.purposes.push({ name: "", description: "", legal_basis: "consent", consent_type: "notice", data_categories: [] }); render(); }
  function removePurpose(i) { S.draft.policy.purposes.splice(i, 1); render(); }
  function addRetention() { S.draft.retention.rules = S.draft.retention.rules || []; S.draft.retention.rules.push({ id: "", name: "", type: "age", table_pattern: "", keep: { n: 30, unit: "days" }, action: "delete", legal: false }); render(); }
  function removeRetention(i) { S.draft.retention.rules.splice(i, 1); render(); }

  function toggleLogSource() {
    const src = document.querySelector('input[name="log_source"]:checked')?.value;
    $("logServiceOpts").hidden = src !== "log_service";
    $("guardrailOpts").hidden = src === "log_service";
  }

  async function runDiscover() {
    setBusy(true);
    showError("");
    try {
      const db = { kind: S.draft.client.db_kind, ...S.draft.client.db_fields };
      S.discover = await api("POST", "/discover", db);
      render();
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  async function testConnection() {
    setBusy(true);
    showError("");
    try {
      const db = { kind: S.draft.client.db_kind, ...S.draft.client.db_fields };
      const res = await api("POST", "/test-db", db);
      const el = $("testResult");
      el.hidden = false;
      el.className = `test-result ${res.ok ? "ok" : "bad"}`;
      el.innerHTML = res.ok ? `✓ Connected (read-only: ${res.read_only ? "yes" : "no"})` : `✗ ${res.problems?.join(", ") || "Failed"}`;
      if (res.read_only === false) { $("readOnlyHelp").hidden = false; $("roSql").textContent = res.fix_sql || "-- No fix SQL provided"; }
      else { $("readOnlyHelp").hidden = true; }
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  function copyRoSql() { navigator.clipboard.writeText($("roSql").textContent); toast("SQL copied", true); }

  async function checkLogs() {
    setBusy(true);
    showError("");
    try {
      const res = await api("GET", "/log-status");
      const el = $("logCheckResult");
      el.hidden = false;
      el.className = "test-result ok";
      el.textContent = `✓ Logs arriving. Last line: ${res.last_line_at || "never"}, ${res.lines_24h || 0} lines in 24h.`;
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  async function saveDraft() {
    try {
      const res = await api("PUT", "/draft", S.draft);
      if (res.baseline) S.draft.baseline = res.baseline;
    } catch (e) { showError("Draft save failed: " + e.message); }
  }

  async function activate() {
    setBusy(true);
    showError("");
    try {
      const res = await api("POST", "/activate");
      toast("Dashboard activated! Redirecting…", true);
      setTimeout(() => location.href = "#dashboard", 1500);
    } catch (e) { showError(e.message); }
    finally { setBusy(false); }
  }

  /* ---------- Init ---------- */
  async function init() {
    await loadFixtures();
    if (!MOCK) {
      try { S.templates = await api("GET", "/templates"); } catch { S.templates = []; }
    } else {
      S.templates = S.mockFixtures.templates || [];
    }
    if (MOCK && S.mockFixtures.state) {
      S.step = S.mockFixtures.state.step || 0;
      S.draft = S.mockFixtures.state.draft || S.draft;
    }
    render();
  }

  return { show: init, next, back, testConnection, copyRoSql, checkLogs, pickPrincipal, updateLinked, addPurpose, removePurpose, addRetention, removeRetention, toggleLogSource };
})();