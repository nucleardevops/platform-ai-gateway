"""Shared pytest fixtures.

Tests that need PostgreSQL with pgvector read TEST_DB_HOST/TEST_DB_PORT/TEST_DB_USER/
TEST_DB_PASSWORD/TEST_DB_NAME and are skipped when TEST_DB_HOST is not set.
"""

import os
from collections.abc import Iterator

import pytest

from ai_gateway.database import Database, DatabaseConfig
from ai_gateway.schema import create_schema
from ai_gateway.vector_store import VectorStore
from utils.fakes import DIMENSIONS

TABLES = ["doc_chunks", "usage_daily", "feedback"]
TEST_API_USER = "ai_gateway_api_test"


def database_config(user: str, password: str) -> DatabaseConfig:
    return DatabaseConfig(
        host=os.environ.get("TEST_DB_HOST", ""),
        port=int(os.environ.get("TEST_DB_PORT", "5432")),
        name=os.environ.get("TEST_DB_NAME", "ai_gateway_test"),
        secret_arn="",
        iam_user="",
        user=user,
        password=password,
        sslmode="disable",
        aws_region="eu-central-1",
    )


@pytest.fixture
def database() -> Iterator[Database]:
    """The schema owner's connection to an empty test database with the full schema."""
    if not os.environ.get("TEST_DB_HOST"):
        pytest.skip("TEST_DB_HOST is not set; skipping tests that need PostgreSQL with pgvector")
    owner = Database(
        database_config(os.environ.get("TEST_DB_USER", "postgres"), os.environ.get("TEST_DB_PASSWORD", ""))
    )
    _drop_tables(owner)
    create_schema(owner, DIMENSIONS, TEST_API_USER)
    yield owner
    _drop_tables(owner)


@pytest.fixture
def api_database(database: Database) -> Database:
    """A connection as the least-privilege API user (local password instead of IAM)."""
    with database.connect(register_vector_type=False) as connection:
        connection.execute(f"ALTER ROLE {TEST_API_USER} WITH PASSWORD 'api-test-password'")
    return Database(database_config(TEST_API_USER, "api-test-password"))


@pytest.fixture
def store(database: Database) -> VectorStore:
    """A vector store on an empty schema, connected as the owner (as ingestion is)."""
    return VectorStore(database)


def _drop_tables(database: Database) -> None:
    with database.connect(register_vector_type=False) as connection:
        for table in TABLES:
            connection.execute(f"DROP TABLE IF EXISTS {table}")
