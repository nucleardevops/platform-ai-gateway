"""Configuration of the ingestion job, read from environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from ai_gateway.config import BedrockConfig
from ai_gateway.database import DatabaseConfig


@dataclass(frozen=True)
class ConfluenceConnectionConfig:
    """How to reach Confluence. The token is read from Secrets Manager at runtime."""

    base_url: str
    auth_type: str
    secret_arn: str

    @classmethod
    def from_env(cls) -> Self:
        """Create the Confluence connection settings from environment variables."""
        auth_type = os.environ.get("CONFLUENCE_AUTH_TYPE", "basic")
        if auth_type not in ("basic", "bearer"):
            raise OSError("CONFLUENCE_AUTH_TYPE must be 'basic' (Cloud) or 'bearer' (Data Center PAT)")
        return cls(
            base_url=os.environ.get("CONFLUENCE_BASE_URL", "").rstrip("/"),
            auth_type=auth_type,
            secret_arn=os.environ.get("CONFLUENCE_SECRET_ARN", ""),
        )


@dataclass(frozen=True)
class IngestionConfig:
    """Complete configuration of the ingestion job."""

    environment: str
    sources_file: Path
    docs_bucket: str
    chunk_max_chars: int
    chunk_overlap_chars: int
    api_db_user: str
    bedrock: BedrockConfig
    database: DatabaseConfig
    confluence: ConfluenceConnectionConfig

    @classmethod
    def from_env(cls) -> Self:
        """Create the ingestion configuration from environment variables."""
        environment = os.environ.get("ENVIRONMENT", "")
        if not environment:
            raise OSError("Missing required environment variable: ENVIRONMENT")
        return cls(
            environment=environment,
            sources_file=Path(os.environ.get("SOURCES_FILE", "/app/config/sources.yaml")),
            docs_bucket=os.environ.get("DOCS_BUCKET", ""),
            chunk_max_chars=int(os.environ.get("CHUNK_MAX_CHARS", "3000")),
            chunk_overlap_chars=int(os.environ.get("CHUNK_OVERLAP_CHARS", "300")),
            api_db_user=os.environ.get("DB_API_USER", "ai_gateway_api"),
            bedrock=BedrockConfig.from_env(),
            database=DatabaseConfig.from_env(),
            confluence=ConfluenceConnectionConfig.from_env(),
        )
