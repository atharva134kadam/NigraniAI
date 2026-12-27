// Browser tests for the dashboard: headless Chrome driven over the DevTools protocol, no npm packages.
//
//   NIGRANI_EMAIL=… NIGRANI_PASSWORD=… node tests/browser/run.mjs [suite …]
//
// Suites (all by default):
//   pages     every page in the navigation opens, shows content, and follows the page plan (C7)
//   plan      a made-up limited plan (plans/limited.json): Not available cards, Limited banners, nav marks
//   phone     every page at 390, 820 and 1024 px: nothing wider than the screen; ☰ menu and icon rail work
//   keyboard  skip link first, every control reachable, named and with a focus ring, Escape closes the menu
//   wizard    the 11-step Setup wizard on demo answers (?mock=setup), Company to Review
//   edit      Edit setup on a copy that is set up: steps, Versions (reads only, never applies)
//
// Every suite also fails on script errors and on /api/ requests that answer 4xx or 5xx.
// Settings (environment):
//   NIGRANI_URL       the dashboard page (default http://localhost:8090/)
//   NIGRANI_EMAIL     a root user of that copy, and NIGRANI_PASSWORD (never written to disk)
//   CHROME            the Chrome or Chromium binary (default: the usual macOS and Linux paths)
//   OUT               where screenshots go (default tests/browser/out, ignored by git)
// Node 22 or later; on Node 20 run with --experimental-websocket. Point it at each test client's copy
// (ShopSmart, the clinic, the hotel) in turn: the pages suite checks each page against that copy's own plan.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const URL0 = (process.env.NIGRANI_URL || "http://localhost:8090/").replace(/#.*$/, "");
const EMAIL = process.env.NIGRANI_EMAIL, PASSWORD = process.env.NIGRANI_PASSWORD;
const OUT = process.env.OUT || join(HERE, "out");
const ALL = ["pages", "plan", "phone", "keyboard", "wizard", "edit"];
const SUITES = process.argv.slice(2).length ? process.argv.slice(2) : ALL;
const CHROME = process.env.CHROME || ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome",
  "/usr/bin/chromium", "/usr/bin/chromium-browser"].find((p) => existsSync(p));
// The data each page reads itself, for checking that a Not available page reads nothing. (Other pages'
// background refreshes may run at the same time, so only the page's own endpoints count.)
const OWN_SRC = `({ telemetry: /\\/api\\/(pii|logs)\\b/, consent: /\\/api\\/(policy|customers|table)\\b/, anomaly: /\\/api\\/breach\\/model\\b/,
  datamap: /\\/api\\/datamap\\b/, retention: /\\/api\\/(retention|query)\\b/, breach: /\\/api\\/(breach\\/scan|incidents)\\b/ })`;
// Pages that load data for a while before they settle.
const SLOW = new Set(["consent", "datamap", "breach", "retention", "anomaly", "telemetry"]);

if (typeof WebSocket === "undefined") { console.error("Needs Node 22+, or Node 20 with --experimental-websocket"); process.exit(2); }
if (!EMAIL || !PASSWORD) { console.error("Set NIGRANI_EMAIL and NIGRANI_PASSWORD (a root user of the copy under test)"); process.exit(2); }
if (!CHROME) { console.error("Chrome not found: set CHROME"); process.exit(2); }
for (const s of SUITES) if (!ALL.includes(s)) { console.error(`Unknown suite ${s}. Suites: ${ALL.join(", ")}`); process.exit(2); }
mkdirSync(OUT, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const ok = (name, pass, detail = "") => {
  if (!pass) failures++;
  console.log(`${pass ? "  ok  " : "  FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
  return pass;
};

/* ---------- one headless browser ---------- */
async function browser({ width = 1400, height = 1000, mobile = false, init = "" } = {}) {
  const profile = mkdtempSync(join(tmpdir(), "nigrani-bt-"));
  const port = 9400 + Math.floor(Math.random() * 500);
  const proc = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", `--window-size=${width},${height}`, "about:blank"], { stdio: "ignore" });
  let target;
  for (let i = 0; i < 60 && !target; i++) {
    await sleep(250);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page"); } catch {}
  }
  if (!target) throw new Error("Chrome did not start");
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let id = 0;
  const waiting = new Map(), errors = [], failed = [];
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && waiting.has(d.id)) { waiting.get(d.id)(d); waiting.delete(d.id); }
    if (d.method === "Network.responseReceived") {
      const r = d.params.response, path = r.url.replace(/^https?:\/\/[^/]+/, "").split("?")[0];
      if (r.status >= 400 && path.startsWith("/api/")) failed.push(`${r.status} ${path}`);
    }
    if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description?.split("\n")[0] || d.params.exceptionDetails.text);
    if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") errors.push(d.params.args.map((a) => a.value ?? a.description).join(" ").slice(0, 200));
  };
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; waiting.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async (expr) => {
    const r = await send("Runtime.evaluate", { expression: `(async()=>{${expr}})()`, awaitPromise: true, returnByValue: true });
    if (r.result?.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description?.split("\n")[0] || "evaluate failed");
    return r.result?.result?.value;
  };
  await send("Network.enable"); await send("Runtime.enable"); await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: mobile ? 2 : 1, mobile });
  if (mobile) await send("Emulation.setTouchEmulationEnabled", { enabled: true });
  if (init) await send("Page.addScriptToEvaluateOnNewDocument", { source: init });
  const b = {
    send, ev, errors, failed,
    async waitFor(expr, ms = 20000) { for (let t = 0; t < ms; t += 250) { try { if (await ev(`return !!(${expr})`)) return true; } catch {} await sleep(250); } return false; },
    async go(hash = "") { await send("Page.navigate", { url: URL0 + hash }); await sleep(1500); },
    // Controls marked data-bt-ring that show no outline or shadow with :focus and :focus-visible forced on
    // (a script's focus() doesn't count as keyboard focus, so the state is forced through DevTools instead).
    async ringless() {
      await send("DOM.enable"); await send("CSS.enable");
      const root = (await send("DOM.getDocument", { depth: 0 })).result.root.nodeId;
      const ids = (await send("DOM.querySelectorAll", { nodeId: root, selector: "[data-bt-ring]" })).result?.nodeIds || [];
      const out = new Set();
      for (const nodeId of ids) {
        await send("CSS.forcePseudoState", { nodeId, forcedPseudoClasses: ["focus", "focus-visible"] });
        const { object } = (await send("DOM.resolveNode", { nodeId })).result || {};
        // A field may draw its ring on the box around it (:focus-within), as the AI chat box does.
        const parent = object && (await send("Runtime.callFunctionOn", { objectId: object.objectId, functionDeclaration: "function () { return this.parentElement; }" })).result?.result;
        const parentId = parent?.objectId && (await send("DOM.requestNode", { objectId: parent.objectId })).result?.nodeId;
        if (parentId) await send("CSS.forcePseudoState", { nodeId: parentId, forcedPseudoClasses: ["focus-within"] });
        const r = object && (await send("Runtime.callFunctionOn", { objectId: object.objectId, returnByValue: true, functionDeclaration: `function () {
          const s = getComputedStyle(this), mark = (e) => { const x = getComputedStyle(e); return (x.outlineStyle !== "none" && parseFloat(x.outlineWidth) > 0) || x.boxShadow !== "none"; };
          const ring = mark(this) || (this.parentElement && mark(this.parentElement) && this.parentElement.matches(":focus-within")) || (this.matches("input[type=checkbox], input[type=radio]") && this.nextElementSibling && mark(this.nextElementSibling));
          return ring ? "" : this.tagName.toLowerCase() + (typeof this.className === "string" && this.className.trim() ? "." + this.className.trim().split(/\\s+/)[0] : ""); }` })).result?.result?.value;
        if (r) out.add(r);
        await send("CSS.forcePseudoState", { nodeId, forcedPseudoClasses: [] });
        if (parentId) await send("CSS.forcePseudoState", { nodeId: parentId, forcedPseudoClasses: [] });
      }
      await ev(`document.querySelectorAll("[data-bt-ring]").forEach((e) => e.removeAttribute("data-bt-ring"))`);
      return [...out].slice(0, 6);
    },
    async shot(name) { const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(OUT, `${name}.png`), Buffer.from(r.result.data, "base64")); },
    async signIn(hash = "") {
      await b.go(hash);
      await b.waitFor(`document.getElementById("loginForm")`);
      await ev(`document.getElementById("email").value=${JSON.stringify(EMAIL)}; document.getElementById("password").value=${JSON.stringify(PASSWORD)}; document.getElementById("loginForm").requestSubmit();`);
      if (!await b.waitFor(`!document.getElementById("appView").hidden`, 30000)) throw new Error("sign-in failed: check NIGRANI_EMAIL / NIGRANI_PASSWORD and that the service is running");
      await sleep(2500);
      if (!await b.waitFor(`typeof ME !== "undefined" && ME && ME.root`, 10000))
        throw new Error("signed in, but the consent service didn't answer /api/me as a root user: is it running, and is this user root?");
    },
    // The navigation's pages this user can open, in order.
    pages: () => ev(`return [...document.querySelectorAll("#nav [data-view]")].filter((x) => !x.hidden).map((x) => x.dataset.view)`),
    async open(view) {
      await ev(`show(${JSON.stringify(view)})`);
      await sleep(SLOW.has(view) ? 7000 : 3000);
    },
    // Script errors and failed requests since the mark.
    mark() { return [errors.length, failed.length]; },
    since([e, f]) { return [...errors.slice(e), ...failed.slice(f)]; },
    close() { try { ws.close(); } catch {} proc.kill(); setTimeout(() => rmSync(profile, { recursive: true, force: true }), 500); },
  };
  return b;
}

/* ---------- suites ---------- */
const suites = {
  // Every page opens, has content, and shows what the copy's own page plan says.
  async pages() {
    const b = await browser();
    try {
      await b.signIn();
      const plan = await b.ev(`await PagePlan.load(true); return [...document.querySelectorAll("#nav [data-view]")].map((x) => [x.dataset.view, PagePlan.state(x.dataset.view)])`);
      for (const v of await b.pages()) {
        const m = b.mark();
        await b.open(v);
        const st = Object.fromEntries(plan)[v] || "full";
        const r = await b.ev(`const s = document.getElementById("view-${v}");
          return { shown: !!s && !s.hidden, text: (s?.innerText || "").trim().length, card: !!s?.querySelector(":scope > .pp-card"), banner: !!s?.querySelector(":scope > .pp-banner") }`);
        const planOk = st === "unavailable" ? r.card : st === "limited" ? r.banner && !r.card : !r.card && !r.banner;
        const bad = b.since(m);
        if (!ok(`${v} (${st})`, r.shown && r.text > 40 && planOk && !bad.length,
          [!r.shown && "not shown", r.text <= 40 && "empty", !planOk && `plan marks wrong (card ${r.card}, banner ${r.banner})`, ...bad].filter(Boolean).join("; "))) await b.shot(`fail-pages-${v}`);
      }
    } finally { b.close(); }
  },

  // A made-up plan with pages of every state: the pages follow it and unavailable pages make no requests.
  async plan() {
    const plan = readFileSync(join(HERE, "plans", "limited.json"), "utf8");
    const init = `{ const F = ${JSON.stringify(plan)}, of = window.fetch;
      window.fetch = (u, o) => String(u).includes("/api/capabilities") ? Promise.resolve(new Response(F, { status: 200, headers: { "Content-Type": "application/json" } })) : of(u, o); }`;
    const b = await browser({ init });
    try {
      await b.signIn();
      const P = JSON.parse(plan);
      const marks = await b.ev(`return [...document.querySelectorAll("#nav [data-view] .pp-mark")].map((m) => m.closest("[data-view]").dataset.view).sort().join(",")`);
      const want = P.pages.filter((p) => p.state !== "full").map((p) => p.id).sort().join(",");
      ok("nav marks the limited and unavailable pages", marks === want, `${marks || "none"} (want ${want})`);
      for (const p of P.pages.filter((x) => x.state !== "full")) {
        if (!(await b.pages()).includes(p.id)) continue;
        const m = b.mark();
        await b.ev(`window.OWN = ${OWN_SRC}; window.__req = []; const of = window.fetch; window.fetch = (u, o) => { window.__req.push(String(u)); return of(u, o); }`);
        await b.open(p.id);
        const r = await b.ev(`const s = document.getElementById("view-${p.id}");
          return { card: !!s.querySelector(":scope > .pp-card"), banner: !!s.querySelector(":scope > .pp-banner"), reqs: window.__req.filter((u) => OWN[${JSON.stringify(p.id)}]?.test(u)),
                   off: [...s.classList].filter((c) => c.startsWith("pp-off-")).sort().join(",") }`);
        if (p.state === "unavailable") ok(`${p.id}: Not available card, no data requests`, r.card && !r.reqs.length, r.reqs.join(" ") || (!r.card ? "no card" : ""));
        else ok(`${p.id}: Limited banner and pp-off classes`, r.banner && r.off === p.off.map((o) => `pp-off-${o.part}`).sort().join(","), `classes ${r.off || "none"}`);
        const bad = b.since(m);
        if (bad.length) ok(`${p.id}: no errors`, false, bad.join("; "));
      }
      await b.open("dashboard");
      const hidden = await b.ev(`return [...document.querySelectorAll("#view-dashboard [data-pp-page]")].filter((e) => !e.hidden && PagePlan.state(e.dataset.ppPage) === "unavailable").map((e) => e.dataset.ppPage).join(",")`);
      ok("dashboard hides cards of unavailable pages", !hidden, hidden);
    } finally { b.close(); }
  },

  // Smaller screens: a phone (390 x 844), a tablet (820) and a small laptop (1024). No page is wider than the
  // screen (things inside a scrolling box, like wide tables, are fine), and the navigation works at each size:
  // on the phone ☰ opens a menu with every page, the account button and sign-out, and Escape closes it; on the
  // tablet and laptop the sidebar is a narrow icon rail and ☰ opens the full menu over the page.
  async phone() {
    for (const [width, height, kind] of [[390, 844, "phone"], [820, 1180, "tablet"], [1024, 1366, "laptop"]]) {
      console.log(`  ${kind}, ${width} px`);
      const b = await browser({ width, height, mobile: true });
      try {
        await b.signIn();
        const nav = await b.ev(`const side = document.querySelector(".side"), t = document.getElementById("navToggle"), vis = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
          const before = { toggle: vis(t), side: vis(side), sideW: Math.round(side.getBoundingClientRect().width) };
          t.click(); await new Promise((r) => setTimeout(r, 300));
          const pages = [...document.querySelectorAll("#nav button:not([hidden])")];
          const open = { expanded: t.getAttribute("aria-expanded"), side: vis(side), labels: pages.filter((p) => vis(p.querySelector("span"))).length, pages: pages.length,
            acct: vis(document.getElementById("acctBtn")), inert: document.getElementById("main").inert, focusIn: side.contains(document.activeElement) };
          return { before, open };`);
        await b.shot(`${kind}-menu`);
        Object.assign(nav, await b.ev(`const t = document.getElementById("navToggle"), vis = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
          document.getElementById("acctBtn").click(); await new Promise((r) => setTimeout(r, 200));
          const out = vis(document.getElementById("logoutBtn"));
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
          await new Promise((r) => setTimeout(r, 200));
          const stillOpen = document.getElementById("appView").classList.contains("nav-open");
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
          await new Promise((r) => setTimeout(r, 300));
          return { out, stillOpen, closed: !document.getElementById("appView").classList.contains("nav-open") && !document.getElementById("main").inert, back: document.activeElement === t };`));
        ok(`☰ shows${kind === "phone" ? " and the sidebar is hidden" : ", sidebar is a narrow rail"}`, nav.before.toggle && (kind === "phone" ? !nav.before.side : nav.before.side && nav.before.sideW <= 80), JSON.stringify(nav.before));
        ok("☰ opens the menu: every page with its name, the account button, page behind blocked", nav.open.expanded === "true" && nav.open.side && nav.open.labels === nav.open.pages && nav.open.pages > 0 && nav.open.acct && nav.open.inert && nav.open.focusIn, JSON.stringify(nav.open));
        ok("sign-out reachable from the menu", nav.out);
        ok("Escape closes the account menu first, then the menu, and focus goes back to ☰", nav.stillOpen && nav.closed && nav.back, JSON.stringify({ stillOpen: nav.stillOpen, closed: nav.closed, back: nav.back }));
        for (const v of [...await b.pages(), "account"]) {
          const m = b.mark();
          await b.open(v);
          const r = await b.ev(`const W = document.documentElement.clientWidth, out = [];
            const clipped = (el) => { for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o === "auto" || o === "scroll" || o === "hidden") return true; } return false; };
            for (const el of document.querySelectorAll("#view-${v} *, .top *, .side *")) {
              const r = el.getBoundingClientRect();
              if (r.width && r.right > W + 1 && !clipped(el) && getComputedStyle(el).position !== "fixed") out.push((el.id ? "#" + el.id : el.tagName.toLowerCase() + (el.className && typeof el.className === "string" ? "." + el.className.trim().split(/\\s+/).join(".") : "")) + " " + Math.round(r.right) + "px");
            }
            const h = document.getElementById("viewTitle"), oneLine = h.getBoundingClientRect().height < parseFloat(getComputedStyle(h).fontSize) * 2;
            return { wide: document.documentElement.scrollWidth > W + 1, W, sw: document.documentElement.scrollWidth, out: [...new Set(out)].slice(0, 6), oneLine }`);
          await b.shot(`${kind}-${v}`);
          const bad = b.since(m);
          ok(`${v} fits ${r.W} px`, !r.wide && !r.out.length && r.oneLine && !bad.length, [r.wide && `page is ${r.sw} px wide`, !r.oneLine && "title wraps", ...r.out, ...bad].filter(Boolean).join("; "));
        }
      } finally { b.close(); }
    }
  },

  // Keyboard use, checked in the page itself (headless Chrome doesn't deliver real key presses to the signed-in
  // page reliably): Tab order starts at the skip link, nothing is out of reach or unnamed, focus is visible,
  // and the account menu answers Escape.
  async keyboard() {
    const b = await browser();
    try {
      await b.signIn();
      // Focusable, visible controls in Tab order (no positive tabindex is allowed, so Tab order is DOM order).
      const FOCUSABLE = `a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), [tabindex]`;
      const tabOrder = `[...document.querySelectorAll(${JSON.stringify(FOCUSABLE)})].filter((e) => e.tabIndex >= 0 && e.getClientRects().length && getComputedStyle(e).visibility !== "hidden")`;
      await b.open("dashboard");
      ok("no positive tabindex", await b.ev(`return ![...document.querySelectorAll("[tabindex]")].some((e) => e.tabIndex > 0)`));
      ok("the skip link comes first in Tab order", await b.ev(`const a = document.querySelector(".skip-link"); return document.querySelectorAll(${JSON.stringify(FOCUSABLE)})[0] === a && a.tabIndex === 0`));
      await b.ev(`document.querySelector(".skip-link").click()`);
      await sleep(200);
      ok("the skip link moves focus to the main content", await b.ev(`return document.activeElement === document.getElementById("main")`), await b.ev(`return document.activeElement?.tagName`));
      const nav = await b.pages();
      const navOk = await b.ev(`return [...document.querySelectorAll("#nav [data-view]")].filter((x) => !x.hidden).filter((x) => x.tagName !== "BUTTON" || x.tabIndex < 0).map((x) => x.dataset.view)`);
      ok("every page in the navigation can be reached with Tab", !navOk.length && nav.length > 0, navOk.join(", "));
      for (const v of [...nav, "account"]) {
        await b.open(v);
        // Every control on the page has a name a screen reader can say, and shows a ring when focused.
        const r = await b.ev(`const els = ${tabOrder}.filter((e) => e.closest("#view-${v}") || e.closest("#nav"));
          const name = (e) => (e.getAttribute("aria-label") || e.getAttribute("title") || e.innerText || e.value || e.placeholder || (e.id && document.querySelector('label[for="' + e.id + '"]')?.innerText) || e.closest("label")?.innerText || e.getAttribute("aria-labelledby") || "").trim();
          const unnamed = [...new Set(els.filter((e) => !name(e)).map((e) => e.tagName.toLowerCase() + (e.className && typeof e.className === "string" ? "." + e.className.trim().split(/\\s+/)[0] : "") + (e.dataset.act ? "[" + e.dataset.act + "]" : "")))];
          els.slice(0, 80).forEach((e, i) => e.setAttribute("data-bt-ring", i));
          document.activeElement?.blur();
          return { n: els.length, unnamed: unnamed.slice(0, 6) }`);
        r.noRing = await b.ringless();
        ok(`${v}: ${r.n} controls named and with a focus ring`, !r.unnamed.length && !r.noRing.length,
          [r.unnamed.length && `no name: ${r.unnamed.join(", ")}`, r.noRing.length && `no focus ring: ${r.noRing.join(", ")}`].filter(Boolean).join("; "));
      }
      // The account menu: its button opens it, Escape closes it and gives focus back to the button.
      await b.ev(`document.getElementById("acctBtn").click()`);
      await sleep(300);
      const opened = await b.ev(`return !document.getElementById("acctMenu").hidden`);
      await b.ev(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))`);
      await sleep(300);
      ok("account menu opens, and Escape closes it", opened && await b.ev(`return document.getElementById("acctMenu").hidden && document.activeElement?.id === "acctBtn"`));
      const bad = b.since([0, 0]);
      if (bad.length) ok("no errors", false, bad.join("; "));
    } finally { b.close(); }
  },

  // The Setup wizard on its demo answers (setup-fixtures/): every step to Review, with no errors.
  async wizard() {
    const b = await browser();
    try {
      await b.signIn();
      await b.go("?mock=setup#setup");
      await b.waitFor(`!document.getElementById("appView").hidden`, 30000);
      await b.ev(`show("setup")`);
      ok("wizard opens with 11 steps", await b.waitFor(`document.querySelectorAll(".setup-step").length === 11 && document.getElementById("companyForm")`, 15000));
      const title = () => b.ev(`return document.querySelector(".setup-step.active .setup-step-title")?.textContent || ""`);
      const err = () => b.ev(`const e = document.getElementById("stepError"); return e && !e.hidden ? e.textContent : ""`);
      const next = async () => { await b.ev(`document.getElementById("btnNext").click()`); await sleep(900); await b.waitFor(`!document.getElementById("btnNext")?.classList.contains("loading")`, 10000); await sleep(400); };
      const steps = [];
      for (let i = 0; i < 14; i++) {
        const t = await title();
        steps.push(t);
        if (/Review/.test(t)) break;
        if (t === "Connect database") {
          await b.ev(`const f = document.getElementById("connectForm"); f.kind.value = "postgres"; f.kind.dispatchEvent(new Event("change", { bubbles: true }));`);
          await b.ev(`document.querySelector('#dbFields [name="url"]').value = "postgresql://reader:demo@db.example:5432/clinic"; document.querySelector('[data-act="test"]').click()`);
          await b.waitFor(`document.getElementById("testResult").textContent.includes("read-only")`, 8000);
        }
        if (t === "People" && await b.ev(`return !document.querySelector("[data-person]")`)) { await b.ev(`document.querySelector("[data-principal]")?.click()`); await sleep(500); }
        if (t === "Scan review") await b.waitFor(`document.querySelector(".scan-tables")`, 8000);
        if (t === "Linked data") await b.waitFor(`document.querySelector(".link-row") || document.querySelector(".setup-body .muted")`, 8000);
        if (t === "Dry run") await b.waitFor(`document.querySelector(".dry")`, 8000);
        await next();
        const e = await err();
        if (e && (await title()) === t) { ok(`step "${t}"`, false, e); await b.shot("fail-wizard"); break; }
      }
      ok("Company to Review on demo answers", /Review/.test(steps[steps.length - 1] || ""), steps.join(" → "));
      const bad = b.since([0, 0]);
      ok("no errors in the wizard", !bad.length, bad.join("; "));
    } finally { b.close(); }
  },

  // Edit setup (a copy that is set up): opens for the root user, steps open directly, Versions lists versions.
  // Reads only: nothing is saved or applied.
  async edit() {
    const b = await browser();
    try {
      await b.signIn();
      if (await b.ev(`return !!CLIENT?.setup_required`)) { console.log("  skip  this copy isn't set up yet: no Edit setup"); return; }
      ok("navigation says Edit setup", await b.ev(`const x = document.querySelector('#nav [data-view="setup"]'); return !x.hidden && x.innerText.trim() === "Edit setup"`));
      await b.ev(`show("setup")`);
      ok("Edit setup opens with 10 steps", await b.waitFor(`document.querySelectorAll("button.setup-step").length === 10 && document.getElementById("companyForm")`, 15000));
      ok("template is locked", await b.ev(`return !document.getElementById("tplPick") && !!document.querySelector('#companyForm input[type=hidden][name=template]')`));
      await b.ev(`document.querySelector('[data-tab="versions"]').click()`);
      ok("Versions shows the live version", await b.waitFor(`document.querySelector(".ver.live")`, 15000));
      await b.ev(`document.querySelector('[data-tab="change"]').click()`);
      await b.waitFor(`document.getElementById("companyForm")`, 5000);
      const bad = b.since([0, 0]);
      ok("no errors in Edit setup", !bad.length, bad.join("; "));
    } finally { b.close(); }
  },
};

/* ---------- run ---------- */
console.log(`Dashboard at ${URL0} · suites: ${SUITES.join(", ")} · screenshots in ${OUT}`);
for (const s of SUITES) {
  console.log(`\n${s}`);
  try { await suites[s](); }
  catch (e) { ok(`${s} ran`, false, e.message); }
}
console.log(failures ? `\n${failures} failed` : "\nall passed");
process.exit(failures ? 1 : 0);
