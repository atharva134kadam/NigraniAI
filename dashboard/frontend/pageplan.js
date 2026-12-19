/* Page plan (contract C7, GET /api/capabilities): what each page can show for this client.

   full         the page as it is
   limited      the page, with one banner naming the parts that are off; each part is hidden by its id
                (a page marks a part with data-pp-part="<id>", and style.css hides it under .pp-off-<id>)
   unavailable  one card saying what is missing and which setup step adds it; the page itself doesn't load

   The side menu marks limited and unavailable pages. When the plan can't be read (an older server, the service
   is down) every page is treated as full, so the dashboard behaves exactly as before. */
const PagePlan = (() => {
  const BASE = ((window.COMPLIANCE_CONFIG || {}).CONSENT_API || "http://localhost:8091").replace(/\/$/, "");
  const FRESH_MS = 5 * 60e3;   // the server keeps its plan for 5 minutes too
  // The setup step each fix_step names, numbered as in the wizard.
  const STEPS = { company: [1, "Company"], connect: [2, "Connect database"], scan: [3, "Scan review"], people: [4, "People"],
                  links: [5, "Linked data"], consent: [6, "Consent & rights"], retention: [7, "Purposes & retention"],
                  logs: [8, "Logs"], pages: [9, "Pages & alerts"] };
  let plan = null, at = 0, pending = null;

  const page = (id) => plan?.pages?.find((p) => p.id === id) || null;
  const state = (id) => page(id)?.state || "full";
  const usable = (id) => state(id) !== "unavailable";
  const detector = (id) => plan?.detectors?.find((d) => d.id === id) || null;
  // Why a detector can't run ("" when it can, or when there's no plan).
  const why = (id) => { const d = detector(id); return d && !d.on ? d.missing.map((m) => m.text).join(" · ") : ""; };
  const stepText = (s) => (STEPS[s] ? `setup step ${STEPS[s][0]}, ${STEPS[s][1]}` : "setup");
  const key = (p) => JSON.stringify(p && [p.pages, p.detectors]);

  // Read the plan; resolves true when it changed. Never throws, and never holds the page for more than 4 s.
  function load(force = false) {
    if (!force && plan && Date.now() - at < FRESH_MS) return Promise.resolve(false);
    return pending || (pending = fetch(`${BASE}/api/capabilities`, { headers: { Authorization: `Bearer ${session?.access_token || ""}` },
                                                                     signal: AbortSignal.timeout(4000) })
      .then((r) => (r.ok ? r.json() : null))
      .then((p) => {
        if (!p || !Array.isArray(p.pages)) return false;
        const changed = key(p) !== key(plan);
        plan = p; at = Date.now();
        return changed;
      })
      .catch(() => false)
      .finally(() => { pending = null; nav(); }));
  }

  // A dot on each limited or unavailable page in the side menu, with the reason as its tooltip.
  function nav() {
    document.querySelectorAll("#nav [data-view]").forEach((b) => {
      b.querySelector(".pp-mark")?.remove();
      const p = page(b.dataset.view);
      if (!p || p.state === "full") { b.removeAttribute("title"); return; }
      const text = (p.state === "unavailable" ? p.missing : p.off).map((m) => m.text).join(" · ");
      b.title = `${p.state === "unavailable" ? "Not available" : "Limited"}: ${text}`;
      b.insertAdjacentHTML("beforeend", `<i class="pp-mark ${p.state}" aria-hidden="true"></i>`);
    });
  }

  // Before a page loads: add its banner or card. Returns false when the page shouldn't load at all.
  function apply(view) {
    const sec = $(`view-${view}`);
    if (!sec) return true;
    sec.querySelectorAll(":scope > .pp-box").forEach((el) => el.remove());
    sec.classList.remove("pp-unavail");
    [...sec.classList].filter((c) => c.startsWith("pp-off-")).forEach((c) => sec.classList.remove(c));
    const p = page(view);
    if (!p || p.state === "full") return true;
    const item = (m) => `<li><span>${esc(m.text)}</span><small>Added in ${esc(stepText(m.fix_step))}</small></li>`;
    if (p.state === "unavailable") {
      sec.classList.add("pp-unavail");
      sec.insertAdjacentHTML("afterbegin", `<section class="panel pp-box pp-card" role="status">
          <svg class="pp-ico" aria-hidden="true"><use href="#i-lock"/></svg>
          <h3>${esc(TITLES[view] || view)} isn't available yet</h3>
          <p class="muted">This page needs something your setup doesn't have yet:</p>
          <ul class="pp-list">${p.missing.map(item).join("")}</ul>
          <p class="muted">Your NigraniAI admin can add it in Edit setup. Every other page keeps working.</p>
        </section>`);
      return false;
    }
    p.off.forEach((o) => sec.classList.add(`pp-off-${o.part}`));
    sec.insertAdjacentHTML("afterbegin", `<div class="pp-box pp-banner" role="status">
        <b>Some parts of this page are off for your setup</b>
        <ul class="pp-list">${p.off.map(item).join("")}</ul>
      </div>`);
    return true;
  }

  // Hide every element marked data-pp-page="<page>" whose page is unavailable (Dashboard cards).
  function prune(root) {
    root?.querySelectorAll("[data-pp-page]").forEach((el) => (el.hidden = !usable(el.dataset.ppPage)));
  }

  return { load, apply, nav, prune, usable, state, page, detector, why, get plan() { return plan; } };
})();
