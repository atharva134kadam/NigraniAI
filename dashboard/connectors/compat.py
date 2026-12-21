
"""Backward-compatible helpers for the existing ShopSmart application.

schema() preserves the legacy shop_schema() format.
all_rows() preserves the legacy _all(table, select, extra) behavior.
"""

import threading

from . import from_env
from .base import ConnectorError


_connector = None
_connector_lock = threading.Lock()


def _get_connector():
    global _connector

    with _connector_lock:
        if _connector is None:
            _connector = from_env(prefix="SHOP_")

    return _connector


def _split_list(text):
    """Split a PostgREST list on commas, keeping "quoted, values" whole and unquoting them."""
    items, cur, quoted, escaped, depth = [], [], False, False, 0
    for ch in text:
        if escaped:
            cur.append(ch)
            escaped = False
        elif quoted and ch == "\\":
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif ch == "(" and not quoted:
            depth += 1
            cur.append(ch)
        elif ch == ")" and not quoted:
            depth -= 1
            cur.append(ch)
        elif ch == "," and not quoted and depth == 0:
            items.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if quoted or depth:
        raise ConnectorError(f"Unbalanced quotes or brackets in filter: {text!r}")
    items.append("".join(cur).strip())
    return [i for i in items if i != ""]


def schema() -> dict:
    """Return the legacy schema format: table -> [{name, type}]."""

    current = _get_connector().schema()

    return {
        table: [
            {
                "name": column["name"],
                "type": column["type"],
            }
            for column in columns
        ]
        for table, columns in current.items()
    }


def _legacy_filters_to_c4(extra):
    """Convert legacy PostgREST filters into C4 where conditions."""

    if not extra:
        return None

    clauses = []

    for item in extra:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ConnectorError(
                f"Invalid legacy filter: {item!r}"
            )

        column, expression = item

        if not isinstance(column, str) or not isinstance(expression, str):
            raise ConnectorError("Legacy filter names and expressions must be strings.")

        expression = expression.strip()

        # Legacy OR condition:
        # ("or", "(city.eq.Pune,city.eq.Mumbai)")
        if column == "or":
            if not (expression.startswith("(") and expression.endswith(")")):
                raise ConnectorError("Invalid legacy OR filter.")

            inner = expression[1:-1]
            alternatives = []

            for part in _split_list(inner):
                pieces = part.split(".", 2)

                if len(pieces) != 3:
                    raise ConnectorError(
                        f"Invalid legacy OR expression: {part!r}"
                    )

                col, operator, value = pieces

                if operator == "not" and value == "is.null":
                    alternatives.append([col, "not_null", None])
                elif operator == "is" and value == "null":
                    alternatives.append([col, "is_null", None])
                elif operator in {"eq", "neq", "gt", "gte", "lt", "lte"}:
                    alternatives.append([col, operator, value])
                else:
                    raise ConnectorError(
                        f"Unsupported legacy OR operator: {part!r}"
                    )

            clauses.append({"any": alternatives})
            continue

        # Legacy IN condition:
        # ("customer_id", "in.(1,2,3)")
        if expression.startswith("in.(") and expression.endswith(")"):
            values = _split_list(expression[4:-1])

            clauses.append([column, "in", values])
            continue

        # Legacy NULL conditions:
        if expression == "is.null":
            clauses.append([column, "is_null", None])
            continue

        if expression == "not.is.null":
            clauses.append([column, "not_null", None])
            continue

        # Ordinary comparison:
        # ("age", "gte.18")
        pieces = expression.split(".", 1)

        if len(pieces) != 2:
            raise ConnectorError(
                f"Invalid legacy filter expression: {expression!r}"
            )

        operator, value = pieces

        if operator not in {"eq", "neq", "gt", "gte", "lt", "lte"}:
            raise ConnectorError(
                f"Unsupported legacy filter operator: {operator!r}"
            )

        clauses.append([column, operator, value])

    return clauses or None


def all_rows(table: str, select: str = "*", where=None, *, extra=None) -> list[dict]:
    """Return all matching rows, preserving the old _all() behavior."""

    if extra is not None:
        if where is not None:
            raise ConnectorError("Pass either where or extra, not both.")
        where = extra

    # Already using the new C4 format?
    if where is None:
        c4_where = None

    elif isinstance(where, list) and all(
        isinstance(item, dict)
        or (
            isinstance(item, (list, tuple))
            and len(item) == 3
        )
        for item in where
    ):
        c4_where = where or None

    else:
        # Convert the old ShopSmart/PostgREST filter format.
        c4_where = _legacy_filters_to_c4(where)

    return page_all(_get_connector(), table, select, c4_where)


def page_all(connector, table, select="*", where=None, page_size=1000) -> list[dict]:
    """Every matching row, 1,000 at a time, in primary-key order. Each page starts after the last key seen
    (connector.page), so no row is skipped or repeated and late pages are as fast as the first."""
    rows, after = [], None
    if not hasattr(connector, "page"):            # an object with only the C4 calls (test stand-ins): offsets
        order = ", ".join(connector.primary_key(table)) or None
        while True:
            chunk = connector.select(table=table, columns=select, where=where, order=order, limit=page_size, offset=len(rows))
            rows.extend(chunk)
            if len(chunk) < page_size:
                return rows
    while True:
        pg = connector.page(table, select, where, after, page_size)
        rows.extend(pg["rows"])
        after = pg["next"]
        if after is None:
            return rows
