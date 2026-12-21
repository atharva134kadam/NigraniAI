# Contracts between team members

A contract fixes the shape of something one member produces and another uses, so both can build at the same
time against the contract and its example files instead of waiting for each other's code.

| Contract | Owner | Used by | Status | Where |
|---|---|---|---|---|
| C1–C5 | Member 1 | everyone | in use | C1 client folder layout, C2 `client.json`, C3 entity map v1, C4 connector interface, C5 log mapping (`dashboard/consent_service/client_config.py`, `dashboard/connectors/`, [log format](../log-format.md)) |
| **C6 Entity map v2** | Member 1 | Members 2, 4 | ready for review | [C6-entity-map-v2.md](C6-entity-map-v2.md) |
| **C7 Page plan** | Member 1 | Member 4 | route live: `GET /api/capabilities` | [C7-page-plan.md](C7-page-plan.md) |
| **C8 Connector calls v2** | Member 2 | Member 1 | ready for review | [C8-connector-calls-v2.md](C8-connector-calls-v2.md) |
| **C9 Database activity format** | Member 3 | Members 1, 2 | ready for review | [C9-database-activity.md](C9-database-activity.md) |
| **C10 Setup API** | Member 1 | Member 4 | routes live (setup mode and Edit setup) | [C10-setup-api.md](C10-setup-api.md) |

## Rules

1. A contract changes only through a pull request that the members who use it approve.
2. Each contract has example files in [examples/](examples/) and a checker with tests. Build against the
   examples; run the checker on what you produce.
3. A change that would break existing files comes with an automatic conversion (as C6 converts version 1
   entity maps), so the ShopSmart golden tests stay identical.
