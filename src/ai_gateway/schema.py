"""Database schema: created and migrated by the ingestion job, which runs as the owner.

The API connects as a separate least-privilege user (RDS IAM authentication) that can
read chunks and write only usage and feedback rows.
"""

from psycopg import sql

from ai_gateway.database import Database
from ai_gateway.logging_config import get_logger

logger = get_logger(__name__)


def create_schema(database: Database, embedding_dimensions: int, api_db_user: str) -> None:
    """Create or upgrade all tables and indexes, and the API database user's grants."""
    with database.connect(register_vector_type=False) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")

    statements = [
        f"""
        CREATE TABLE IF NOT EXISTS doc_chunks (
            id BIGSERIAL PRIMARY KEY,
            source_id TEXT NOT NULL,
            source_type TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            heading TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            allowed_roles TEXT[] NOT NULL,
            embedding vector({embedding_dimensions}) NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (source_id, chunk_index)
        )
        """,
        # Keyword index for hybrid search. Added with ALTER so existing tables are upgraded in place.
        """
        ALTER TABLE doc_chunks ADD COLUMN IF NOT EXISTS content_tsv tsvector
            GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || heading || ' ' || content)) STORED
        """,
        "CREATE INDEX IF NOT EXISTS doc_chunks_embedding_idx ON doc_chunks USING hnsw (embedding vector_cosine_ops)",
        "CREATE INDEX IF NOT EXISTS doc_chunks_tsv_idx ON doc_chunks USING gin (content_tsv)",
        "CREATE INDEX IF NOT EXISTS doc_chunks_roles_idx ON doc_chunks USING gin (allowed_roles)",
        "CREATE INDEX IF NOT EXISTS doc_chunks_source_idx ON doc_chunks (source_id)",
        """
        CREATE TABLE IF NOT EXISTS usage_daily (
            user_oid TEXT NOT NULL,
            usage_date DATE NOT NULL,
            requests INTEGER NOT NULL DEFAULT 0,
            input_tokens BIGINT NOT NULL DEFAULT 0,
            output_tokens BIGINT NOT NULL DEFAULT 0,
            PRIMARY KEY (user_oid, usage_date)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id BIGSERIAL PRIMARY KEY,
            request_id TEXT NOT NULL,
            user_oid TEXT NOT NULL,
            rating SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
            comment TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (request_id, user_oid)
        )
        """,
    ]
    with database.connect() as connection:
        for statement in statements:
            connection.execute(statement)

    if api_db_user:
        _grant_api_user(database, api_db_user)


def _grant_api_user(database: Database, api_db_user: str) -> None:
    """Create the API's login role and give it only the privileges it needs."""
    role = sql.Identifier(api_db_user)
    with database.connect(register_vector_type=False) as connection:
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (api_db_user,)).fetchone()
        if exists is None:
            connection.execute(sql.SQL("CREATE ROLE {} WITH LOGIN").format(role))
            logger.info("api_db_user_created", user=api_db_user)

        # rds_iam only exists on RDS; it lets the role log in with an IAM token instead of a password.
        rds_iam = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = 'rds_iam'").fetchone()
        if rds_iam is not None:
            connection.execute(sql.SQL("GRANT rds_iam TO {}").format(role))

        database_name = connection.execute("SELECT current_database()").fetchone()
        assert database_name is not None
        grants = [
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database_name[0]), role),
            sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role),
            sql.SQL("GRANT SELECT ON doc_chunks TO {}").format(role),
            sql.SQL("GRANT SELECT, INSERT, UPDATE ON usage_daily TO {}").format(role),
            sql.SQL("GRANT SELECT, INSERT, UPDATE ON feedback TO {}").format(role),
            sql.SQL("GRANT USAGE ON SEQUENCE feedback_id_seq TO {}").format(role),
        ]
        for grant in grants:
            connection.execute(grant)
