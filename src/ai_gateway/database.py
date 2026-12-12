"""PostgreSQL connection handling.

Two ways to authenticate:
- IAM token (DB_IAM_USER): used by the API. RDS checks an IAM-signed token, so the
  API has no password at all and connects as a least-privilege user.
- RDS-managed secret (DB_SECRET_ARN): used by the ingestion job, which owns the schema.
- DB_USER/DB_PASSWORD: local development only.
"""

import json
import os
import threading
from dataclasses import dataclass
from typing import Self

import boto3
import psycopg
from pgvector.psycopg import register_vector

from ai_gateway.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class DatabaseConfig:
    """Connection settings for the pgvector database."""

    host: str
    port: int
    name: str
    secret_arn: str
    iam_user: str
    user: str
    password: str
    sslmode: str
    aws_region: str

    @classmethod
    def from_env(cls) -> Self:
        """Create the database configuration from environment variables."""
        host = os.environ.get("DB_HOST", "")
        if not host:
            raise EnvironmentError("Missing required environment variable: DB_HOST")
        secret_arn = os.environ.get("DB_SECRET_ARN", "")
        iam_user = os.environ.get("DB_IAM_USER", "")
        user = os.environ.get("DB_USER", "")
        if not secret_arn and not iam_user and not user:
            raise EnvironmentError("Set DB_IAM_USER, DB_SECRET_ARN, or DB_USER and DB_PASSWORD for local development")
        return cls(
            host=host,
            port=int(os.environ.get("DB_PORT", "5432")),
            name=os.environ.get("DB_NAME", "ai_gateway"),
            secret_arn=secret_arn,
            iam_user=iam_user,
            user=user,
            password=os.environ.get("DB_PASSWORD", ""),
            sslmode=os.environ.get("DB_SSLMODE", "require"),
            aws_region=os.environ.get("AWS_REGION", ""),
        )


class Database:
    """Creates PostgreSQL connections with pgvector support.

    RDS rotates the managed master password, so credentials read from Secrets
    Manager are cached and re-read once when a connection fails to authenticate.
    IAM tokens are generated for every connection; they are signed locally and
    valid for 15 minutes.
    """

    def __init__(self, config: DatabaseConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._credentials: tuple[str, str] | None = None

    def connect(self, register_vector_type: bool = True) -> psycopg.Connection:
        """Open a new connection.

        The pgvector type is registered by default. Pass register_vector_type=False
        only to create the extension itself, because registration fails before it exists.
        """
        try:
            connection = self._open(refresh_credentials=False)
        except psycopg.OperationalError as error:
            if not self._config.secret_arn or "authentication failed" not in str(error):
                raise
            logger.info("db_auth_failed_refreshing_secret")
            connection = self._open(refresh_credentials=True)
        if register_vector_type:
            register_vector(connection)
        return connection

    def _open(self, refresh_credentials: bool) -> psycopg.Connection:
        """Open a connection using the configured authentication method."""
        user, password = self._get_credentials(refresh_credentials)
        return psycopg.connect(
            host=self._config.host,
            port=self._config.port,
            dbname=self._config.name,
            user=user,
            password=password,
            sslmode=self._config.sslmode,
            connect_timeout=10,
        )

    def _get_credentials(self, refresh: bool) -> tuple[str, str]:
        """Return (user, password) for the configured authentication method."""
        if self._config.iam_user:
            return self._config.iam_user, self._iam_token()
        if not self._config.secret_arn:
            return self._config.user, self._config.password
        with self._lock:
            if self._credentials is None or refresh:
                self._credentials = self._read_secret()
            return self._credentials

    def _iam_token(self) -> str:
        """Generate an RDS IAM authentication token for the IAM user."""
        client = boto3.client("rds", region_name=self._config.aws_region)
        token: str = client.generate_db_auth_token(
            DBHostname=self._config.host,
            Port=self._config.port,
            DBUsername=self._config.iam_user,
            Region=self._config.aws_region,
        )
        return token

    def _read_secret(self) -> tuple[str, str]:
        """Read the RDS-managed secret, which holds JSON with username and password."""
        client = boto3.client("secretsmanager", region_name=self._config.aws_region)
        response = client.get_secret_value(SecretId=self._config.secret_arn)
        secret = json.loads(response["SecretString"])
        return secret["username"], secret["password"]
