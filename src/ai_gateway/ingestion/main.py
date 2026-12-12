"""Entry point of the ingestion job (runs as a Kubernetes CronJob)."""

import json
import sys

import boto3
import httpx

from ai_gateway.aws.bedrock import BedrockClient
from ai_gateway.database import Database
from ai_gateway.ingestion.chunking import MarkdownChunker
from ai_gateway.ingestion.config import ConfluenceConnectionConfig, IngestionConfig
from ai_gateway.ingestion.confluence import ConfluenceSource
from ai_gateway.ingestion.git_markdown import GitMarkdownSource
from ai_gateway.ingestion.indexer import DocumentSource, Indexer
from ai_gateway.ingestion.sources_config import SourcesConfig
from ai_gateway.logging_config import get_logger, set_logger
from ai_gateway.schema import create_schema
from ai_gateway.vector_store import VectorStore

logger = get_logger(__name__)


def confluence_http_client(connection: ConfluenceConnectionConfig, aws_region: str) -> httpx.Client:
    """Create an HTTP client authenticated with the token stored in Secrets Manager.

    The secret is JSON: {"token": "..."} for Data Center PATs, plus "email" for Cloud API tokens.
    """
    if not connection.secret_arn:
        raise OSError("CONFLUENCE_SECRET_ARN must be set when the confluence source is enabled")
    secrets = boto3.client("secretsmanager", region_name=aws_region)
    secret = json.loads(secrets.get_secret_value(SecretId=connection.secret_arn)["SecretString"])

    if connection.auth_type == "bearer":
        return httpx.Client(headers={"Authorization": f"Bearer {secret['token']}"}, timeout=30)
    return httpx.Client(auth=(secret["email"], secret["token"]), timeout=30)


def build_sources(config: IngestionConfig, sources_config: SourcesConfig) -> dict[str, DocumentSource]:
    """Create the enabled document sources."""
    sources: dict[str, DocumentSource] = {}
    if sources_config.git is not None and sources_config.git.enabled:
        s3 = boto3.client("s3", region_name=config.bedrock.aws_region)
        sources["git"] = GitMarkdownSource(sources_config.git, config.docs_bucket, s3)
    if sources_config.confluence.enabled:
        http_client = confluence_http_client(config.confluence, config.bedrock.aws_region)
        sources["confluence"] = ConfluenceSource(sources_config.confluence, config.confluence.base_url, http_client)
    return sources


def run() -> int:
    """Run one indexing pass; returns the process exit code."""
    set_logger()
    config = IngestionConfig.from_env()
    sources_config = SourcesConfig.load(config.sources_file)

    database = Database(config.database)
    create_schema(database, config.bedrock.embedding_dimensions, config.api_db_user)
    store = VectorStore(database)

    indexer = Indexer(
        sources=build_sources(config, sources_config),
        chunker=MarkdownChunker(config.chunk_max_chars, config.chunk_overlap_chars),
        embedder=BedrockClient(config.bedrock),
        store=store,
    )
    report = indexer.run()
    if not report.succeeded:
        logger.error(
            "indexing_incomplete",
            failed_sources=report.failed_sources,
            failed_documents=report.failed_documents,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
