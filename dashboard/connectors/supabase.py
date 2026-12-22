
"""Supabase (PostgREST) read-only connector implementing the C4 interface."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .base import (FALSE, Connector, ConnectorError, normalise_limit, normalise_offset, simplify_where,
                   validate_ident, validate_where)


class SupabaseConnector(Connector):
    kind = "supabase"

    def __init__(self, url: str, service_key: str):
        if not isinstance(url, str) or not url.strip():
            raise ConnectorError("Supabase URL is required.")
        if not isinstance(service_key, str) or not service_key.strip():
            raise ConnectorError("Supabase API key is required.")

        self.url = url.rstrip("/")
        self.service_key = service_key
        self._schema_cache = None
        self._openapi_cache = None

    def _headers(self, extra=None):
        headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
        }
        if extra:
            headers.update(extra)
        return headers

    def _request(self, path, params=None, headers=None):
        query = urllib.parse.urlencode(params or [])
        url = f"{self.url}/rest/v1/{path}"

        if query:
            url += f"?{query}"

        req = urllib.request.Request(
            url,
            headers=self._headers(headers),
            method="GET",
        )

        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                body = response.read()
                data = json.loads(body) if body else None
                return data, response.headers

        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            raise ConnectorError(
                f"Supabase HTTP {exc.code}: {details[:500]}"
            ) from exc

        except Exception as exc:
            raise ConnectorError(
                f"Supabase request failed: {exc}"
            ) from exc

    def _load_openapi(self):
        if self._openapi_cache is not None:
            return self._openapi_cache

        req = urllib.request.Request(
            f"{self.url}/rest/v1/",
            headers=self._headers({
                "Accept": "application/openapi+json"
            }),
        )

        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                spec = json.load(response)

            if not isinstance(spec, dict):
                raise ConnectorError("Invalid Supabase OpenAPI response.")

            self._openapi_cache = spec
            return spec

        except Exception as exc:
            raise ConnectorError(
                f"Could not load Supabase schema: {exc}"
            ) from exc

    def _decode_jwt_role(self):
        """Read the JWT role claim without exposing the API key."""
        try:
            parts = self.service_key.split(".")
            if len(parts) != 3:
                return None

            payload = parts[1]
            payload += "=" * (-len(payload) % 4)

            decoded = base64.urlsafe_b64decode(payload)
            claims = json.loads(decoded)

            return claims.get("role")

        except Exception:
            return None

    def test(self):
        try:
            self._load_openapi()

            role = self._decode_jwt_role()
            problems = []

            if role == "service_role":
                read_only = False
                problems.append(
                    "Supabase service_role keys have elevated access "
                    "and must not be used as read-only credentials."
                )
            else:
                read_only = None
                problems.append(
                    "Read-only permissions cannot be verified through "
                    "the PostgREST API alone. Use a restricted database "
                    "role and verify its permissions separately."
                )

            return {
                "ok": True,
                "read_only": read_only,
                "server": "Supabase PostgREST",
                "role": role,
                "problems": problems,
            }

        except Exception as exc:
            return {
                "ok": False,
                "read_only": None,
                "server": "Supabase",
                "problems": [str(exc)],
            }

    def schema(self):
        if self._schema_cache is not None:
            return self._schema_cache

        spec = self._load_openapi()
        definitions = spec.get("definitions", {})

        result = {}

        for table, definition in definitions.items():
            properties = definition.get("properties", {})

            if not properties:
                continue

            required = set(definition.get("required", []))
            columns = []

            for column, prop in properties.items():
                nullable = prop.get("nullable")

                if nullable is None:
                    nullable = column not in required

                columns.append({
                    "name": column,
                    "type": (
                        prop.get("format")
                        or prop.get("type")
                        or ""
                    ),
                    "nullable": bool(nullable),
                })

            result[table] = columns

        self._schema_cache = result
        return result

    def foreign_keys(self):
        """Extract foreign-key relationships from OpenAPI descriptions."""

        definitions = self._load_openapi().get("definitions", {})
        fks = []

        pattern = re.compile(
            r"Foreign Key to\s+`(?:[\w-]+\.)?([\w-]+)\.([\w-]+)`",
            re.IGNORECASE,
        )

        for table, definition in definitions.items():
            for column, prop in definition.get("properties", {}).items():
                description = prop.get("description", "")

                match = pattern.search(description)

                if match:
                    fks.append({
                        "table": table,
                        "column": column,
                        "ref_table": match.group(1),
                        "ref_column": match.group(2),
                    })

        return fks

    def _check_table(self, table):
        validate_ident(table, "table")

        schema = self.schema()

        if table not in schema:
            raise ConnectorError(
                f"Table {table!r} does not exist in Supabase schema."
            )

        return schema[table]

    def _check_column(self, table, column):
        validate_ident(column, "column")

        available = {
            item["name"]
            for item in self._check_table(table)
        }

        if column not in available:
            raise ConnectorError(
                f"Column {column!r} does not exist in table {table!r}."
            )

    @staticmethod
    def _normalise_limit(limit, offset):
        # Same rules as the SQL connectors. Supabase itself also caps a page at its max-rows (1000 by default).
        return normalise_limit(limit, 1000, 100000), normalise_offset(offset)

    def primary_key(self, table):
        """Primary-key columns, from the "<pk/>" marks in Supabase's OpenAPI description."""
        props = self._load_openapi().get("definitions", {}).get(table, {}).get("properties", {})
        return [c for c, p in props.items() if "<pk/>" in (p.get("description") or "")]

    @staticmethod
    def _literal(value):
        """Safely encode a value for PostgREST filter syntax."""

        if value is None:
            return "null"

        if isinstance(value, bool):
            return "true" if value else "false"

        if isinstance(value, (int, float)):
            return str(value)

        value = str(value)

        if any(char in value for char in ',.:()"\\') or value != value.strip():
            value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

        return value

    
    def _filter_expression(self, table, column, operator, value):
        """Build a PostgREST filter value for a validated column."""
        self._check_column(table, column)

        if operator == "is_null":
            return "is.null"

        if operator == "not_null":
            return "not.is.null"

        if operator == "in":
            values = ",".join(self._literal(v) for v in value)
            return f"in.({values})"

        if operator == "ends_with":
            return "like." + self._literal("*" + value)

        return f"{operator}.{self._literal(value)}"

    def _build_where(self, table, where):
        """Convert C4 filters (already validated and simplified) into PostgREST query parameters."""

        def render(clauses):
            expressions = []

            for clause in clauses:
                if isinstance(clause, dict):
                    inner = render(clause["any"])
                    expressions.append(f"or({inner})")
                else:
                    column, operator, value = clause

                    filter_value = self._filter_expression(
                        table, column, operator, value
                    )

                    expressions.append(f"{column}.{filter_value}")

            return ",".join(expressions)

        params = []

        for clause in where or []:
            if isinstance(clause, dict):
                params.append(("or", f"({render(clause['any'])})"))
            else:
                column, operator, value = clause

                filter_value = self._filter_expression(
                    table, column, operator, value
                )

                params.append((column, filter_value))

        return params

    def _normalise_columns(self, table, columns):
        if columns == "*":
            return "*"

        if isinstance(columns, str):
            selected = [c.strip() for c in columns.split(",")]
        elif isinstance(columns, list):
            selected = columns
        else:
            raise ConnectorError(
                "columns must be '*' or a list/string of column names."
            )

        if not selected or any(not c for c in selected):
            raise ConnectorError("Invalid columns selection.")

        for column in selected:
            self._check_column(table, column)

        return ",".join(selected)

    def _normalise_order(self, table, order):
        if order is None:
            return None

        if not isinstance(order, str) or not order.strip():
            raise ConnectorError("Invalid order expression.")

        parts = []

        for item in order.split(","):
            tokens = item.strip().split()

            if len(tokens) not in (1, 2):
                raise ConnectorError(f"Invalid order expression: {item!r}")

            column = tokens[0]
            direction = tokens[1].lower() if len(tokens) == 2 else "asc"

            self._check_column(table, column)

            if direction not in {"asc", "desc"}:
                raise ConnectorError(
                    "Order direction must be ASC or DESC."
                )

            parts.append(f"{column}.{direction}")

        return ",".join(parts)

    def select(
        self,
        table,
        columns="*",
        where=None,
        order=None,
        limit=None,
        offset=0,
    ):
        validate_where(where)
        self._check_table(table)

        limit, offset = self._normalise_limit(limit, offset)
        selected = self._normalise_columns(table, columns)
        ordering = self._normalise_order(table, order)
        where = simplify_where(where)
        if where is FALSE:
            return []

        params = [
            ("select", selected),
            ("limit", str(limit)),
            ("offset", str(offset)),
        ]

        params.extend(self._build_where(table, where) or [])

        if ordering:
            params.append(("order", ordering))

        data, _ = self._request(
            urllib.parse.quote(table, safe=""),
            params=params,
        )

        if not isinstance(data, list):
            raise ConnectorError("Unexpected Supabase SELECT response.")

        return data

    def estimate(self, table):
        """PostgREST's "estimated" count: exact for small tables, the query planner's estimate for big ones."""
        self._check_table(table)
        _, headers = self._request(
            urllib.parse.quote(table, safe=""),
            params=[("select", "*")],
            headers={"Prefer": "count=estimated", "Range-Unit": "items", "Range": "0-0"},
        )
        total = (headers.get("Content-Range") or "").rsplit("/", 1)[-1]
        if not total.isdigit():
            return {"rows": self.count(table), "exact": True}
        n = int(total)
        if n < self.EXACT_BELOW:
            return {"rows": self.count(table), "exact": True}
        return {"rows": n, "exact": False}

    def count(self, table, where=None):
        validate_where(where)
        self._check_table(table)
        where = simplify_where(where)
        if where is FALSE:
            return 0

        params = [("select", "*")]
        params.extend(self._build_where(table, where) or [])

        _, headers = self._request(
            urllib.parse.quote(table, safe=""),
            params=params,
            headers={
                "Prefer": "count=exact",
                "Range-Unit": "items",
                "Range": "0-0",
            },
        )

        content_range = headers.get("Content-Range")

        if not content_range or "/" not in content_range:
            raise ConnectorError(
                "Supabase did not return an exact count."
            )

        total = content_range.rsplit("/", 1)[1]

        if total == "*":
            raise ConnectorError(
                "Supabase returned an unknown row count."
            )

        return int(total)
