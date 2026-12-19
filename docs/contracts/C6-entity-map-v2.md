# C6 Entity map version 2

**Owner:** Member 1 · **Used by:** Member 2 (scan, connectors), Member 4 (wizard, Edit setup) · **Extends:** C3

`clients/<id>/entity-map.json` says who the client's data is about and which tables hold it. Version 2 adds
what version 1 couldn't describe:

- more than one kind of person (customers and guests; patients and staff);
- links through middle tables (a guest row → its booking → the customer);
- a category for every personal column (contact, government ID, health, …).

Example: [examples/entity-map.hotel.json](examples/entity-map.hotel.json), made from the hotel-booking
database tested on 5 December 2026.

**Checker:** `client_config.load_client(<folder>)` reads both versions; an error names the file and the key.
Tests: `python dashboard/tests/test_client_config.py`.

## The file

```json
{
  "config_version": 2,
  "people":         [ { person }, … ],          1 to 5
  "links":          [ { link }, … ],
  "session_tables": [ { session table }, … ],   at most one per person
  "activity":       [ { activity signal }, … ],
  "personal_data":  [ { column }, … ]
}
```

No other top-level keys are allowed.

### people[]

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | Short name used by the other lists: lowercase letters, digits, `_` (`customer`, `guest`) |
| `label` | no | `{"singular": "Guest", "plural": "Guests"}`. The first person's label defaults to `client.json`'s `principal_label` |
| `table`, `key` | yes | The table with one row per person, and its id column |
| `columns` | no | Which column holds each role: `name`, `email`, `phone`, `created_at` (no other roles) |
| `auth_link` | no | `{"column", "table", "id", "created_at"?}`: the person's column pointing at a sign-in table |
| `erasure` | no | `{"requested_at", "erased_at", "marketing_column", "anonymised_name"}` (all optional) |

The **first person** is the main one: today's pages, which know one kind of person, show it.

### Paths: how a table reaches a person

`links`, `session_tables` and `activity` all reach their person through a `path`: a list of 1 to 4 hops.
Each hop says which column of its table points at which `table.column`.

```json
"path": [
  { "table": "booking_guests", "column": "booking_id", "to": "bookings.id" },
  { "table": "bookings",       "column": "user_id",    "to": "profiles.id" }
]
```

- The first hop's `table` is the table that holds the data.
- Each later hop starts at the table where the hop before it ended (`bookings` above).
- The last hop ends at the person's `table.key`, or at its `auth_link` table's id (for tables keyed by the
  sign-in account, such as sessions).
- `to` splits at its last dot, so a schema-qualified table (`public.bookings.id`) works.

### links[]

| Key | Required | Meaning |
|---|---|---|
| `person` | yes | One of `people[].id` |
| `label` | yes | Shown on pages (`Guests on their bookings`); unique per person |
| `path` | yes | As above |
| `on_erasure` | yes | `delete`, `anonymise`, `report` (tell the admin) or `keep` |
| `hold` | when `keep` | The retention rule that requires keeping it (`L1`) |

### session_tables[] and activity[]

- **Session table:** `person`, `path`, and optional `revoked`, `expires_at`, `created_at` columns.
- **Activity signal:** `person`, `path`, `time` (column) and `label`. It counts as a sign of activity for
  inactivity checks.

### personal_data[]

`{"table", "column", "category"}`, one entry per column, no column twice. The categories are:

| Category | Examples |
|---|---|
| `name` | full name |
| `contact` | email, phone, address |
| `government_id` | Aadhaar, PAN, passport, ID number |
| `financial` | card, bank account, payment id |
| `health` | diagnosis, prescription, lab result |
| `biometric` | fingerprint, face data |
| `children` | anything about a person under 18 |
| `location` | precise location |
| `credentials` | passwords, tokens |
| `free_text` | comments and notes that may contain anything |
| `other` | age, gender, photo, … |

The scan (Member 2) suggests categories; the admin confirms them in the wizard (Member 4).

## Version 1 files

Version 1 files (ShopSmart, clinic) keep working. On load they are converted:

- one person, with its `id` taken from the client's word (`Customer` → `customer`);
- one-hop paths;
- `personal_data` taken from the name, email and phone columns.

`load_client()` returns the version 2 keys plus the version 1 keys (`principal`, `erasure`, `linked`,
`sessions`, `activity_signals`), built from the first person and its one-hop links. Code written for version
1 works unchanged while it moves to version 2. `source_version` says which version the file was. For
ShopSmart and the clinic the version 1 keys are identical to before (tested), and the 10 ShopSmart golden
routes give the same answers.

## Not in this contract

- **Consent fields** stay in `default_policy.json`, as today.
- **What each page can show** is contract C7.
- **The wizard** saves version 2 drafts: Scan review sets `personal_data`, People sets `people`, and Linked
  data sets `links`, `session_tables` and `activity` from the paths `POST /api/setup/paths` suggests (C10).
  A template's reference setup (version 1) is converted as `v1_to_v2` does, so keeping it still gives the
  reference's rules.
