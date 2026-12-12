"""Validation of model-generated SQL before it is sent to StarRocks.

Read-only access is enforced by the user's StarRocks roles. This check is a second,
independent layer: only one read query is accepted and the result size is capped.
"""

import re

import sqlglot
from sqlglot import exp

FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,
    exp.Set,
    exp.Grant,
    exp.Into,
)
FORBIDDEN_DATABASES = {"sys", "_statistics_"}
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,128}$")


class UnsafeSqlError(Exception):
    """Raised when generated SQL is not a single read-only query."""


def prepare_read_query(sql: str, max_rows: int) -> str:
    """Return the query with a LIMIT of at most max_rows, or raise UnsafeSqlError."""
    try:
        statements = sqlglot.parse(sql, read="starrocks")
    except sqlglot.errors.ParseError as error:
        raise UnsafeSqlError(f"The SQL could not be parsed: {error}") from error

    statements = [statement for statement in statements if statement is not None]
    if len(statements) != 1:
        raise UnsafeSqlError("Exactly one SQL statement is allowed")
    statement = statements[0]

    if not isinstance(statement, exp.Query):
        raise UnsafeSqlError("Only SELECT queries are allowed")
    for node in statement.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeSqlError(f"{type(node).__name__} is not allowed")
        if isinstance(node, exp.Table) and node.db.lower() in FORBIDDEN_DATABASES:
            raise UnsafeSqlError(f"Querying {node.db} is not allowed")

    limit = statement.args.get("limit")
    current_limit = _limit_value(limit)
    if current_limit is None or current_limit > max_rows:
        statement = statement.limit(max_rows)
    return statement.sql(dialect="starrocks")


def _limit_value(limit: exp.Expression | None) -> int | None:
    """Return the numeric LIMIT, or None when there is none or it is not a plain number."""
    if limit is None:
        return None
    expression = limit.args.get("expression")
    if isinstance(expression, exp.Literal) and expression.is_int:
        return int(expression.this)
    return None


def validate_identifier(value: str) -> str:
    """Accept only plain database or table names, so they can be placed in SHOW/DESCRIBE statements."""
    if not IDENTIFIER_PATTERN.match(value):
        raise UnsafeSqlError(f"Invalid identifier: {value!r}")
    return value
