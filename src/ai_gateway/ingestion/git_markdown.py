"""Load Markdown documents that a Git repository's CI pipeline synced to S3."""

import posixpath
from typing import Any

from ai_gateway.ingestion.documents import build_document
from ai_gateway.ingestion.sources_config import GitSourceConfig
from ai_gateway.logging_config import get_logger
from ai_gateway.models import Document

logger = get_logger(__name__)

SOURCE_TYPE = "git"


class GitMarkdownSource:
    """Reads *.md files under the configured S3 prefix and applies the access rules."""

    def __init__(self, config: GitSourceConfig, bucket: str, s3_client: Any) -> None:
        if not bucket:
            raise ValueError("DOCS_BUCKET must be set when the git source is enabled")
        self._config = config
        self._bucket = bucket
        self._s3 = s3_client

    def load(self) -> list[Document]:
        """Return every Markdown document that matches an access rule."""
        documents: list[Document] = []
        skipped_without_rule = 0
        for key in self._list_markdown_keys():
            relative_path = key[len(self._config.s3_prefix) :]
            roles = self._config.roles_for(relative_path)
            if roles is None:
                skipped_without_rule += 1
                continue
            content = self._read(key)
            documents.append(
                build_document(
                    source_id=f"{SOURCE_TYPE}:{relative_path}",
                    source_type=SOURCE_TYPE,
                    title=self._title(content, relative_path),
                    url=self._config.web_url_base + relative_path,
                    content=content,
                    allowed_roles=roles,
                )
            )
        logger.info("git_source_loaded", documents=len(documents), skipped_without_rule=skipped_without_rule)
        return documents

    def _list_markdown_keys(self) -> list[str]:
        """List all .md object keys under the prefix, following pagination."""
        keys: list[str] = []
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=self._config.s3_prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                if key.lower().endswith(".md"):
                    keys.append(key)
        return keys

    def _read(self, key: str) -> str:
        """Read one object as UTF-8 text."""
        response = self._s3.get_object(Bucket=self._bucket, Key=key)
        body: bytes = response["Body"].read()
        return body.decode("utf-8")

    @staticmethod
    def _title(content: str, relative_path: str) -> str:
        """Use the first level-1 heading as the title, or the file name without extension."""
        for line in content.splitlines():
            if line.startswith("# "):
                return line[2:].strip()
        file_name = posixpath.basename(relative_path)
        return posixpath.splitext(file_name)[0].replace("-", " ").replace("_", " ")
