# Contracts between team members

A contract fixes the shape of something one member produces and another uses, so both can build at the same
time against the contract and its example files instead of waiting for each other's code.

| Contract | Owner | Used by | Status | Where |
|---|---|---|---|---|
| C1–C5 | Member 1 | everyone | in use | client folder (`dashboard/consent_service/client_config.py`), [log format](../log-format.md), setup API (`setup_api.py`) |
| **C6 Entity map v2** | Member 1 | Members 2, 4 | ready for review | [C6-entity-map-v2.md](C6-entity-map-v2.md) |
| **C7 Page plan** | Member 1 | Member 4 | route live: `GET /api/capabilities` | [C7-page-plan.md](C7-page-plan.md) |
| C8 Connector calls v2 | Member 2 | Member 1 | to write in week 1 | `C8-connector-calls-v2.md` |
| C9 Database activity format | Member 3 | Members 1, 2 | to write in week 1 | `C9-database-activity.md` |

## Rules

1. A contract changes only through a pull request that the members who use it approve.
2. Each contract has example files in [examples/](examples/) and a checker with tests. Build against the
   examples; run the checker on what you produce.
3. A change that would break existing files comes with an automatic conversion (as C6 converts version 1
   entity maps), so the ShopSmart golden tests stay identical.
