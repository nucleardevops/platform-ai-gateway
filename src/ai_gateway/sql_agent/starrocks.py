"""Connection to StarRocks through the EntraID-aware MySQL proxy.

The proxy validates the access token sent as the MySQL password (cleartext
authentication, so TLS is required) and opens the session with the user's roles.
"""

import ssl
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pymysql

from ai_gateway.config import SqlAgentConfig


@dataclass(frozen=True)
class QueryResult:
    """Rows of one query, converted to JSON-friendly values."""

    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


class StarRocksQueryError(Exception):
    """Raised when StarRocks or the proxy rejects a query (for example missing grants)."""


def _json_value(value: Any) -> Any:
    """Convert database values that JSON cannot represent."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


class StarRocksClient:
    """Runs statements as a given user, one short-lived connection per statement."""

    def __init__(self, config: SqlAgentConfig) -> None:
        self._config = config
        cafile = config.proxy_ca_file or None
        self._ssl_context = ssl.create_default_context(cafile=cafile)

    def execute(self, username: str, access_token: str, statement: str, max_rows: int) -> QueryResult:
        """Run one statement as the user and return at most max_rows rows."""
        try:
            connection = pymysql.connect(
                host=self._config.proxy_host,
                port=self._config.proxy_port,
                user=username,
                password=access_token,
                ssl=self._ssl_context,
                connect_timeout=10,
                read_timeout=self._config.query_timeout_seconds,
                autocommit=True,
                charset="utf8mb4",
            )
        except pymysql.MySQLError as error:
            raise StarRocksQueryError(f"Could not connect to StarRocks: {error}") from error

        try:
            with connection.cursor() as cursor:
                cursor.execute(statement)
                columns = [column[0] for column in cursor.description or []]
                fetched = cursor.fetchmany(max_rows + 1)
        except pymysql.MySQLError as error:
            raise StarRocksQueryError(str(error)) from error
        finally:
            connection.close()

        rows = [[_json_value(value) for value in row] for row in fetched[:max_rows]]
        return QueryResult(columns=columns, rows=rows, truncated=len(fetched) > max_rows)
