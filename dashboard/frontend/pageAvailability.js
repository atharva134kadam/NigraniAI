/* Page Availability — determines Full / Limited / Not Available Yet state for each dashboard page
   based on the client configuration and what data is actually available from the backend.
   Uses the client config from /api/client (pages.enabled, entity_types, etc.) and checks
   which backend endpoints are returning data. */
const PageAvailability = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // Page definitions with their requirements
  const PAGES = [
    { id: "dashboard", name: "Dashboard", icon: "i-grid", required: true,
      checks: { hasLogs: "logs", hasConsent: "consent", hasRetention: "retention", hasBreach: "breach" },
      limitedMessage: "Some modules not configured" },
    { id: "telemetry", name: "Log Telemetry", icon: "i-logs",
      checks: { hasLogs: "logs" },
      limitedMessage: "Logs not connected",
      setupStep: "Connect database → Logs" },
    { id: "consent", name: "Consent & Purpose", icon: "i-consent",
      checks: { hasEntityMap: "entity_map", hasConsentCols: "consent" },
      limitedMessage: "Entity map incomplete",
      setupStep: "Your users → Consent" },
    { id: "retention", name: "Retention", icon: "i-retention",
      checks: { hasEntityMap: "entity_map", hasRetentionRules: "retention" },
      limitedMessage: "Retention rules not configured",
      setupStep: "Purposes & retention" },
    { id: "breach", name: "Breach Response", icon: "i-breach",
      checks: { hasLogs: "logs", hasDetectors: "breach" },
      limitedMessage: "Detectors not configured",
      setupStep: "Purposes & retention → Breach" },
    { id: "anomaly", name: "Anomaly Detection", icon: "i-pulse",
      checks: { hasLogs: "logs", hasModel: "anomaly" },
      limitedMessage: "ML model not trained",
      setupStep: "Purposes & retention → Breach" },
    { id: "ai", name: "AI Assistant", icon: "i-ai",
      checks: { hasAI: "ai" },
      limitedMessage: "AI not configured",
      setupStep: "Pages & alerts" },
    { id: "datamap", name: "Data Map", icon: "i-map",
      checks: { hasEntityMap: "entity_map", hasDataMap: "datamap" },
      limitedMessage: "Data map not scanned",
      setupStep: "Linked data → Pages & alerts" },
    { id: "readiness", name: "DPDP Readiness", icon: "i-gauge",
      checks: { hasAllModules: "all" },
      limitedMessage: "Some areas not assessed",
      setupStep: "Complete all setup steps" },
    { id: "evidence", name: "Evidence & Audit", icon: "i-ledger",
      checks: { hasEvidence: "evidence" },
      limitedMessage: "Evidence ledger not initialized",
      setupStep: "Pages & alerts" },
    { id: "iam", name: "Access Management", icon: "i-key",
      checks: { hasIAM: "iam" },
      limitedMessage: "Requires admin permissions",
      setupStep: "Pages & alerts" },
  ];

  // Cache for capability results
  let capabilityCache = null;
  let clientConfig = null;

  async function api(path, opts = {}) {
    const go = () => fetch(BASE + path, {
      ...opts,
      headers: { ...(opts.headers || {}), Authorization: `Bearer ${session?.access_token || ""}`, ...(opts.body ? { "Content-Type": "application/json" } : {}) }
    });
    let r = await go();
    if (r.status === 401 && session?.refresh_token) {
      try { await refreshSession(); r = await go(); } catch {}
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }

  async function loadClientConfig() {
    if (clientConfig) return clientConfig;
    try {
      const res = await api("/api/client");
      clientConfig = res;
    } catch {
      clientConfig = { pages: { enabled: [], alerts: [] }, entity_types: [] };
    }
    return clientConfig;
  }

  // Check if a specific backend capability is available
  async function checkCapability(capability) {
    try {
      switch (capability) {
        case "logs":
          // Check if log service is configured or guardrail tables have data
          const health = await api("/api/health");
          return health.log_store !== "none" && health.setup_required !== true;
        case "consent":
          // Check if consent policy has data
          const policy = await api("/api/policy").catch(() => null);
          return policy && policy.purposes && policy.purposes.length > 0;
        case "retention":
          // Check if retention schedule has rules
          const retention = await api("/api/retention-policy").catch(() => null);
          return retention && retention.rules && retention.rules.length > 0;
        case "breach":
          // Check if breach detectors are configured
          const breach = await api("/api/breach-policy").catch(() => null);
          return breach && breach.detectors && breach.detectors.length > 0;
        case "anomaly":
          // Check if anomaly model exists
          const anomaly = await api("/api/breach-policy").catch(() => null);
          return anomaly && anomaly.anomaly_model && anomaly.anomaly_model.enabled;
        case "ai":
          // Check if AI is configured
          const sys = await api("/api/system").catch(() => null);
          return sys && sys.ai && sys.ai.configured;
        case "datamap":
          // Check if data map has been scanned
          const dm = await api("/api/datamap").catch(() => null);
          return dm && dm.last && dm.last.at;
        case "evidence":
          // Check if evidence ledger exists
          const ev = await api("/api/evidence").catch(() => null);
          return ev && ev.ok;
        case "iam":
          // Check if IAM has users beyond root
          const iam = await api("/api/iam").catch(() => null);
          return iam && iam.users && iam.users.length > 1;
        case "entity_map":
          // Check if entity map is configured (has principal table)
          const cfg = await loadClientConfig();
          return cfg.entity_map && cfg.entity_map.principal && cfg.entity_map.principal.table;
        case "all":
          // For readiness - check if at least some modules are configured
          const [pol, ret, br, log] = await Promise.all([
            api("/api/policy").catch(() => null),
            api("/api/retention-policy").catch(() => null),
            api("/api/breach-policy").catch(() => null),
            api("/api/health").catch(() => null)
          ]);
          return (pol?.purposes?.length || 0) + (ret?.rules?.length || 0) + (br?.detectors?.length || 0) > 0;
        default:
          return false;
      }
    } catch {
      return false;
    }
  }

  // Determine page state: "full" | "limited" | "unavailable"
  async function getPageState(page) {
    const cfg = await loadClientConfig();
    const enabledPages = cfg.pages?.enabled || [];

    // If page is not enabled in config, it's unavailable
    if (!page.required && !enabledPages.includes(page.id)) {
      return { state: "unavailable", reason: "Not enabled in configuration", setupStep: page.setupStep };
    }

    // Check all required capabilities
    const results = {};
    let allPassed = true;
    let somePassed = false;

    for (const [checkName, capability] of Object.entries(page.checks)) {
      const passed = await checkCapability(capability);
      results[checkName] = passed;
      if (!passed) allPassed = false;
      else somePassed = true;
    }

    if (allPassed) {
      return { state: "full", checks: results };
    } else if (somePassed) {
      return { state: "limited", reason: page.limitedMessage, checks: results, setupStep: page.setupStep };
    } else {
      return { state: "unavailable", reason: "Required data not configured", setupStep: page.setupStep };
    }
  }

  // Get states for all pages
  async function getAllPageStates() {
    if (capabilityCache) return capabilityCache;

    const states = {};
    await Promise.all(PAGES.map(async (page) => {
      states[page.id] = await getPageState(page);
    }));
    capabilityCache = states;
    return states;
  }

  // Clear cache (call after configuration changes)
  function clearCache() {
    capabilityCache = null;
    clientConfig = null;
  }

  // Render page availability badge for navigation
  function renderNavBadge(pageId, state) {
    const navBtn = document.querySelector(`#nav [data-view="${pageId}"]`);
    if (!navBtn) return;

    // Remove existing badges
    const existing = navBtn.querySelector(".page-badge");
    if (existing) existing.remove();

    if (state === "limited") {
      const badge = document.createElement("span");
      badge.className = "page-badge limited";
      badge.title = "Limited functionality";
      badge.innerHTML = `<svg class="i"><use href="#i-alert"/></svg>`;
      navBtn.appendChild(badge);
    } else if (state === "unavailable") {
      const badge = document.createElement("span");
      badge.className = "page-badge unavailable";
      badge.title = "Not available yet";
      badge.innerHTML = `<svg class="i"><use href="#i-lock"/></svg>`;
      navBtn.appendChild(badge);
    }
  }

  // Render limited banner in page header
  function renderLimitedBanner(pageId, state) {
    const viewEl = $(`view-${pageId}`);
    if (!viewEl) return;

    let banner = viewEl.querySelector(".limited-banner");
    if (state === "limited") {
      if (!banner) {
        banner = document.createElement("div");
        banner.className = "limited-banner";
        viewEl.insertBefore(banner, viewEl.firstChild);
      }
      banner.innerHTML = `
        <svg class="i"><use href="#i-alert"/></svg>
        <span>Limited functionality: ${esc(state.reason)}</span>
        ${state.setupStep ? `<a href="#setup" class="link">Complete setup: ${esc(state.setupStep)}</a>` : ""}
      `;
      banner.hidden = false;
    } else if (banner) {
      banner.hidden = true;
    }
  }

  // Render unavailable card (for pages that are not available yet)
  function renderUnavailableCard(pageId, state) {
    const viewEl = $(`view-${pageId}`);
    if (!viewEl) return;

    if (state === "unavailable") {
      viewEl.innerHTML = `
        <div class="panel unavailable-card">
          <div class="unavailable-icon"><svg><use href="#${PAGES.find(p => p.id === pageId)?.icon || "i-lock"}"/></svg></div>
          <h3>${esc(PAGES.find(p => p.id === pageId)?.name || pageId)}</h3>
          <p class="muted">${esc(state.reason || "This page is not available yet.")}</p>
          ${state.setupStep ? `
            <p class="muted">Enable it in Setup: <strong>${esc(state.setupStep)}</strong></p>
            <a href="#setup" class="btn primary">Go to Setup</a>
          ` : ""}
        </div>
      `;
      viewEl.hidden = false;
    }
  }

  // Apply states to all pages (call after loading)
  async function applyStates() {
    const states = await getAllPageStates();

    for (const [pageId, state] of Object.entries(states)) {
      renderNavBadge(pageId, state.state);
      renderLimitedBanner(pageId, state);
      renderUnavailableCard(pageId, state);
    }

    // Update dashboard cards - only show cards for "full" pages
    updateDashboardCards(states);

    return states;
  }

  // Update dashboard KPI cards to only show for working pages
  function updateDashboardCards(states) {
    const cardMap = {
      "dbBreachBig": "breach",
      "dbConsentBig": "consent",
      "dbRetBig": "retention",
      "dbLogBig": "telemetry",
    };

    for (const [elementId, pageId] of Object.entries(cardMap)) {
      const el = $(elementId);
      if (!el) continue;
      const state = states[pageId]?.state;
      const card = el.closest(".db-kpi");
      if (card) {
        if (state === "unavailable") {
          card.style.display = "none";
        } else if (state === "limited") {
          card.style.display = "";
          card.classList.add("limited");
        } else {
          card.style.display = "";
          card.classList.remove("limited");
        }
      }
    }

    // Also update the module grid
    const modGrid = $("dbMods");
    if (modGrid) {
      // The dashboard.js will handle this when it renders
    }
  }

  // Get page definition
  function getPageDef(pageId) {
    return PAGES.find(p => p.id === pageId);
  }

  return {
    PAGES,
    getAllPageStates,
    applyStates,
    clearCache,
    getPageDef,
    checkCapability,
  };
})();