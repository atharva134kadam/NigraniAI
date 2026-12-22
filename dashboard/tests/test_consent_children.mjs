// The consent engine's children's checks (DPDP s.9): R9 a parent's consent first, R10 no tracking or ads.
// Run: node dashboard/tests/test_consent_children.mjs
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import assert from "node:assert/strict";

const src = readFileSync(fileURLToPath(new URL("../frontend/consent.js", import.meta.url)), "utf8");
const ctx = { window: {}, document: { getElementById: () => null }, console };
vm.createContext(ctx);
vm.runInContext(src + "\nthis.Consent = Consent;", ctx);
const own = (x) => JSON.parse(JSON.stringify(x));          // values from the vm realm, as plain data
const evaluate = (...a) => own(ctx.Consent._evaluate(...a));

const R9 = { id: "R9", type: "child_guardian_consent", name: "R9", severity: "critical", enabled: true, params: { grace_seconds: 0 } };
const R10 = { id: "R10", type: "child_tracking", name: "R10", severity: "critical", enabled: true, params: {} };
const policy = (children, rules = [R9, R10]) => ({
  principal: { table: "students", id_column: "id" }, field_map: {}, notices: [], inventory: {}, rules,
  purposes: [{ id: "learning", name: "Courses", legal_basis: "consent", consent_type: "notice", tracking: false },
             { id: "register", name: "Register", legal_basis: "legitimate_use", consent_type: "notice", tracking: false },
             { id: "offers", name: "Offers", legal_basis: "consent", consent_type: "opt_in", tracking: true }],
  activities: [{ id: "lessons", name: "Lessons", table: "lessons", principal_column: "student_id", time_column: "created_at", purpose: "learning" },
               { id: "register", name: "Register", table: "register", principal_column: "student_id", time_column: "created_at", purpose: "register" },
               { id: "mails", name: "Offer mails", table: "mails", principal_column: "student_id", time_column: "created_at", purpose: "offers" }],
  ...(children ? { children: { adult_age: 18, ...children } } : {}),
});
// Student 1: under 18 until 2030, no parent consent. 2: under 18, parent consented 1 Mar 2026.
// 3: adult (18 before the Act). 4: age not recorded. 5: turned 18 on 1 Jun 2026.
const students = [
  { id: 1, adult_on: "2030-01-01", guardian_at: null },
  { id: 2, adult_on: "2029-05-05", guardian_at: "2026-03-01T00:00:00Z" },
  { id: 3, adult_on: "adult", guardian_at: null },
  { id: 4, adult_on: null, guardian_at: null },
  { id: 5, adult_on: "2026-06-01", guardian_at: null },
];
const at = (d) => `${d}T10:00:00Z`;
const data = (extra = {}) => ({
  principals: students,
  activities: {
    lessons: { rows: [{ id: 1, student_id: 1, created_at: at("2026-04-01") }, { id: 2, student_id: 2, created_at: at("2026-02-01") },
                      { id: 3, student_id: 2, created_at: at("2026-04-01") }, { id: 4, student_id: 3, created_at: at("2026-04-01") },
                      { id: 5, student_id: 4, created_at: at("2026-04-01") }, { id: 6, student_id: 5, created_at: at("2026-05-01") },
                      { id: 7, student_id: 5, created_at: at("2026-07-01") }] },
    register: { rows: [{ id: 1, student_id: 1, created_at: at("2026-04-01") }] },
    mails: { rows: [{ id: 1, student_id: 2, created_at: at("2026-04-02") }, { id: 2, student_id: 3, created_at: at("2026-04-02") }] },
  },
  linked: {}, signups: [], ...extra,
});
const hits = (r, rule) => r.findings.filter((f) => f.rule === rule).map((f) => `${f.principal}:${f.event.activity.id}#${f.event.rowId}${f.kind ? ":" + f.kind : ""}`).sort();
let n = 0;
const test = (name, fn) => { fn(); n++; console.log("ok  ", name); };

test("a parent's consent column: none, late, adults and unknown ages", () => {
  const r = evaluate(policy({ age: { column: "adult_on", kind: "dob" }, guardian: { column: "guardian_at" } }), {}, data());
  // 1 has no consent; 2's lesson before 1 March is late; 5 is flagged only before turning 18; 3 adult, 4 unknown;
  // the register (legitimate use) is not a consent purpose.
  assert.deepEqual(hits(r, "R9"), ["1:lessons#1:none", "2:lessons#2:late", "5:lessons#6:none"]);
});

test("tracking or ads for a child, even with a parent's consent", () => {
  const r = evaluate(policy({ age: { column: "adult_on", kind: "dob" }, guardian: { column: "guardian_at" } }), {}, data());
  assert.deepEqual(hits(r, "R10"), ["2:mails#1"]);
});

test("a parent's consent in its own table: the earliest consent counts", () => {
  const p = policy({ age: { column: "adult_on", kind: "dob" }, guardian: { table: "guardians", principal_column: "student_id", time: "consented_at" } });
  const r = evaluate(p, {}, data({ guardians: { rows: [{ student_id: 1, consented_at: "2026-03-15T00:00:00Z" }, { student_id: 1, consented_at: "2026-01-01T00:00:00Z" },
                                                      { student_id: 2, consented_at: null }] } }));
  assert.deepEqual(hits(r, "R9"), ["2:lessons#2:none", "2:lessons#3:none", "2:mails#1:none", "5:lessons#6:none"]);
});

test("a yes/no minor column and a consent flag", () => {
  const rows = [{ id: 1, minor: true, ok: false }, { id: 2, minor: "yes", ok: true }, { id: 3, minor: false, ok: null }];
  const r = evaluate(policy({ age: { column: "minor", kind: "minor" }, guardian: { column: "ok" } }), {}, data({ principals: rows }));
  assert.deepEqual(hits(r, "R9"), ["1:lessons#1:none"]);
  assert.deepEqual(hits(r, "R10"), ["2:mails#1"]);
});

test("an age column counts back to the time of the event", () => {
  const years = (t) => (Date.now() - new Date(t)) / 31557600000;
  const rows = [{ id: 3, age: Math.floor(18 + years(at("2026-04-01"))) - 1, g: null }];   // under 18 back then
  const r = evaluate(policy({ age: { column: "age", kind: "age" }, guardian: { column: "g" } }), {}, data({ principals: rows }));
  assert.deepEqual(hits(r, "R9"), ["3:lessons#4:none", "3:mails#2:none"]);
});

test("no children's setup: R9 and R10 find nothing", () => {
  const r = evaluate(policy(null), {}, data());
  assert.deepEqual([hits(r, "R9"), hits(r, "R10")], [[], []]);
});

test("the people list marks children", () => {
  const r = evaluate(policy({ age: { column: "adult_on", kind: "dob" }, guardian: { column: "guardian_at" } }), {}, data());
  const kids = r.coverage.filter((c) => c.child).map((c) => [c.id, c.guardianAt === null]);
  assert.deepEqual(kids, [["1", true], ["2", false]]);
});
console.log(`\n${n} passed`);
