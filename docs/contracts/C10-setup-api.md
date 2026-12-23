# C10 Setup API (the Setup wizard's server side)

**Owner:** Member 1 · **Used by:** Member 4 (the wizard) · **Code:** `dashboard/consent_service/setup_api.py`,
routes in `server.py` · **Examples:** [examples/setup-draft.hotel.json](examples/setup-draft.hotel.json)

Every route is for the root user only. A copy with no client yet runs the wizard (setup mode). On a copy
that is set up, the same routes work as **Edit setup** (see the end of this document). Nothing here writes
to the client's database. Connection settings are sent again with
each call that needs them and are never stored (demo copies with `NIGRANI_SETUP_WRITES_ENV=1` are the only
exception, at activation).

Errors are `400 {"error": "<plain sentence>"}`. Passwords and keys never appear in a reply.

## The routes, in wizard order

| Step | Route | Body | Reply |
|---|---|---|---|
| any | `GET /api/setup/state` | | The saved draft, the last scan (names only) and `done` |
| 1 | `GET /api/setup/templates` | | The industry templates |
| 2 | `POST /api/setup/test-db` | connection | `{ok, read_only, problems[], read_only_sql?}` |
| 3 | `POST /api/setup/discover` | connection + `template` | Tables, personal columns, links, people-table candidates, `reference` (when it matches: its entity map, consent columns, log mapping and `events`, the names its D5/D7 match) |
| 5 | `POST /api/setup/paths` | `{table, key, auth_link?}` | **New.** Suggested link paths to that kind of person |
| 8 | `GET /api/setup/log-status` | | Whether log lines are arriving: `{source, client_id, readable, last_line_at, lines_24h}`. In setup mode it answers for the draft's client and log source; `readable: false` when the lines go to the log service but this copy has no ClickHouse store |
| 9 | `GET /api/setup/events` | | **New.** The events detectors watch (see C7) |
| every | `PUT /api/setup/draft` | the draft | `{saved, problems[], baseline: {ok, issues[]}, rules_from}` |
| 10 | `POST /api/setup/dry-run` | connection | **New.** Every page's reads on the real data, and the page plan |
| 11 | `POST /api/setup/activate` | `{}` (demo: `{connection}`) | `{activated, client_dir, …}` |
| edit | `POST /api/setup/apply` | `{note?}` | **Edit setup.** The saved edit becomes the client folder, as a new version |
| edit | `GET /api/setup/versions` | | **Edit setup.** Every version, newest first, with what changed |
| edit | `POST /api/setup/rollback` | `{version}` | **Edit setup.** An earlier version back, as a new version |

**Connection:** `{"kind": "supabase", "url": "https://….supabase.co", "key": "…"}`, or
`{"kind": "postgres" | "mysql", "url": "postgresql://user:password@host:5432/db"}`.

## The draft

```json
{ "step": 10,
  "client": { "name": "Hotel Test", "template": "ecommerce", "singular": "Customer", "plural": "Customers", "db_kind": "supabase" },
  "entity_map": { "config_version": 2, "people": [...], "links": [...], "session_tables": [], "activity": [...], "personal_data": [...] },
  "consent": { "notice_version": "privacy_notice_version", "consented_at": "consented_at" },
  "events": { "list_viewed": "ADMIN_LIST_VIEWED" },
  "policy": { "purposes": [] }, "retention": { "rules": [] }, "log_mapping": { "source": "log_service" } }
```

- **`entity_map`** may be version 2 ([C6](C6-entity-map-v2.md): several kinds of people, paths of up to 4 hops,
  a category on each personal column) or version 1 (what today's wizard sends). A version 2 draft is activated as
  a version 2 `entity-map.json`. Either way it is checked as the service will load it, and every table and
  column it names, including each hop's `to`, must exist in the last scan.
- **`consent`**: where the main kind of person's consent is recorded. In version 1 drafts these may still
  come inside `entity_map.erasure`.
- **`client.logs`**: `{"source": "log_service" | "guardrail_tables"}`, and with the log service optionally
  `"supabase": {"project_ref", "logs": ["api", "auth", "postgres"], "every_seconds": 15-3600, "backfill_hours": 0-168}`:
  the log service then fetches the project's own Supabase logs. Activate, Edit setup and rollback send it
  through the admin API (`null` when it was removed). The access token never goes through the dashboard: the
  log service's admin puts it in `NIGRANI_SUPABASE_TOKEN_<CLIENT_ID>` or in a file of that name in its
  secrets folder. Activate's `log_service.supabase` repeats the settings with that name.
- **`events`**: the client's names for the events D5 and D7 watch (C7). An event left out keeps its
  detector off, with the reason shown in the page plan.
- **Rules:** built from the template (or the template's reference setup when the database matches it).
  For now the policy, retention and data map use the **first** kind of person. Consent activities are
  made from its one-hop links only, because two-hop links can't be expressed in the policy yet. Retention
  for every kind of person comes later.

## `POST /api/setup/paths`

```json
{ "table": "profiles", "key": "id" }
```
```json
{ "person": "profiles.id",
  "paths": [
    { "table": "bookings", "label": "Bookings", "hops": 1, "personal": true,
      "path": [ { "table": "bookings", "column": "user_id", "to": "profiles.id" } ] },
    { "table": "booking_guests", "label": "Booking guests", "hops": 2, "personal": true,
      "path": [ { "table": "booking_guests", "column": "booking_id", "to": "bookings.id" },
                { "table": "bookings", "column": "user_id", "to": "profiles.id" } ] } ] }
```

- **Where the paths come from:** every table that reaches the person through the scan's links (declared
  foreign keys, plus links guessed from column names such as `customer_id`). Each table gets its shortest
  path, in C6 form, ready to put in `links[].path`.
- **Order:** shortest paths first, then by table name.
- **Sign-in table:** with `auth_link` (`{"table", "id", "column"}`), paths that end at the person's sign-in
  table count too.
- **Not included:** the person's own table and the sign-in table, and tables only reached by leaving the
  person, such as rooms or room types.
- **In the wizard:** show the paths as suggestions. The admin picks the links, names them, and chooses
  `on_erasure`.

## `POST /api/setup/dry-run`

It takes the saved draft and runs each page's reads once on the real database, on a sample of 20 people
per kind. It keeps only counts.

```json
{ "ready": true, "problems": [],
  "checks": [
    { "id": "database", "page": "all", "ok": true, "text": "11 tables readable" },
    { "id": "people:customer", "page": "consent", "ok": true, "text": "23 customers in profiles" },
    { "id": "links:customer:guests_on_their_bookings", "page": "datamap", "ok": true,
      "text": "Guests on their bookings: 32 rows for 10 of the 20 sampled customers (2 hops)" },
    { "id": "erasure", "page": "retention", "ok": true,
      "text": "Erasure requests aren't recorded in the database: erasure tracking will be off" },
    { "id": "inactivity", "page": "retention", "ok": true, "text": "23 people checked for inactivity, 0 past the deadline" } ],
  "plan": { "...": "the page plan activation would give (C7), trigger \"activate\"" } }
```

- **`problems`:** set when the draft can't be activated yet, as from `PUT /api/setup/draft`. Then `checks`
  is empty and `plan` is `null`.
- **A failing check** (`ok: false`) is a finding, not an error. Its `text` gives the database's answer,
  for example a missing column or a login refused. The other checks still run. `ready` is true only when
  every check passed.
- **Row-level security:** a people table that has rows the login can't see fails with that reason.
- **Check ids:** `database`, `people:<person>`, `links:<person>:<label>`, `session_tables:…`,
  `activity:…`, `consent`, `erasure`, `inactivity`. `page` says which page the check stands for.

## Edit setup (a copy that is set up)

Once a client is set up, the routes above change the live setup instead of creating one. **The page:** Edit
setup in the navigation, for the root user only (`dashboard/frontend/setup.js` in edit mode). It has the wizard's
steps without Purposes & retention, opens any step directly, and ends in Apply; a Versions tab rolls back.
The page plan's "not available" cards link to the step that fixes them.

- **Which routes:** `activate` is refused (409). Every other route works, plus `apply`, `versions` and
  `rollback`, which are refused in setup mode.
- **The edit draft:** `GET /api/setup/state` returns the current setup in the draft's shape, or the saved edit
  if there is one. It adds `"mode": "edit"`, `edited` (true when a saved edit exists) and `version` (the
  current version number). `events` holds the names D5 and D7 match now.
- **Saving:** `PUT /api/setup/draft` saves to `data/setup/edit.json`, never over the live setup. The client
  id, template and database settings can't change; they are put back from the live setup. The reply's
  `checked_against_scan` says whether the tables and columns were checked against a scan. Run `discover`
  again first to check them against the database as it is now.
- **Dry run:** `POST /api/setup/dry-run` checks the edit against the **live** retention and breach rules,
  with the edit's event names.

### `POST /api/setup/apply`

```json
{ "note": "Guests added; D5 renamed" }
```
```json
{ "applied": true, "version": 4, "restarting": true,
  "changes": [ "client.json name: \"ShopSmart\" -> \"ShopSmart Test\"", "entity-map.json linked[Wishlist]: removed",
               "default_breach.json: added" ],
  "review": [ "Consent & Purpose: activity 'Wishlist' reads customer_wishlist, which the setup no longer links to anyone" ] }
```

- **What it writes:** `client.json`, `entity-map.json` and `log-mapping.json` from the edit.
- **Renamed events:** they go into the client's own breach floor (`default_breach.json` in the client
  folder). On restart, the start-up baseline check puts the new names into the live breach rules as a new
  version. The breach page can't change them, because the baseline locks detector conditions.
- **Checked first:** the new folder must load exactly as the service will load it. If it wouldn't, nothing
  is written. An edit that changes nothing is refused with `"nothing changed"`.
- **Versions:** before the first change, the folder as it was is kept as version 1. Each apply is kept as
  the next version in `data/setup/versions/<n>/`, which holds a full copy of the folder's JSON files plus an
  index. They live in the copy's data folder, not in git.
- **Rule sets are never rewritten.** Admins may have edited the policy, retention or data map on their
  pages. `review` lists what the edit has made out of date, so the root user can fix it on those pages.
  Gaps that were already there before the edit are not listed.
- **Restart:** the service restarts as the changed client (`restarting: true`). Wait for `/api/client` to
  answer again.

### `GET /api/setup/versions` and `POST /api/setup/rollback`

```json
{ "current": 3,
  "versions": [ { "version": 3, "at": "…", "by": "root@…", "note": "Rolled back to version 1", "restored": 1,
                  "changes": [ "default_breach.json: removed", "entity-map.json linked[Reviews]: added" ] },
                { "version": 2, "note": "Rename, new D5 event, drop reviews link", "changes": [ "…" ] },
                { "version": 1, "note": "The setup before the first edit", "changes": [] } ] }
```

- **`changes`:** the difference from the version before. List items are named by their `id`, `label`,
  `table` or `table.column` when they have one. A version 1 entity map saved as version 2 (or back) is
  compared in version 2 form: one line says so, and only real changes follow.
- **Rollback:** `{"version": 1}` copies that version back. It is recorded as a new version, so history
  only grows, and the service restarts. Rolling back to the current version, or to one that doesn't exist,
  is refused.
