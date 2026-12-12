"""Load pages from Confluence spaces through the REST API."""

import re
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from ai_gateway.ingestion.documents import build_document
from ai_gateway.ingestion.sources_config import ConfluenceSourceConfig, ConfluenceSpaceConfig
from ai_gateway.logging_config import get_logger
from ai_gateway.models import Document

logger = get_logger(__name__)

SOURCE_TYPE = "confluence"
PAGE_SIZE = 50
CODE_MACRO_NAMES = {"code", "noformat"}


class ConfluenceSource:
    """Reads current pages of the configured spaces and converts them to Markdown-like text.

    Page-level restrictions are not mapped to roles: only configure spaces where every
    page is readable by everyone holding the space's allowed_roles, and use
    exclude_labels for pages that must not be indexed.
    """

    def __init__(self, config: ConfluenceSourceConfig, base_url: str, http_client: httpx.Client) -> None:
        if not base_url:
            raise ValueError("CONFLUENCE_BASE_URL must be set when the confluence source is enabled")
        self._config = config
        self._base_url = base_url
        self._http = http_client

    def load(self) -> list[Document]:
        """Return the pages of all configured spaces, except excluded labels."""
        documents: list[Document] = []
        for space in self._config.spaces:
            space_documents = self._load_space(space)
            logger.info("confluence_space_loaded", space=space.space_key, documents=len(space_documents))
            documents.extend(space_documents)
        return documents

    def _load_space(self, space: ConfluenceSpaceConfig) -> list[Document]:
        """Page through all current pages of one space."""
        documents: list[Document] = []
        start = 0
        while True:
            pages = self._fetch_pages(space.space_key, start)
            for page in pages:
                labels = {label["name"] for label in page.get("metadata", {}).get("labels", {}).get("results", [])}
                if labels.intersection(space.exclude_labels):
                    continue
                documents.append(self._to_document(page, space))
            if len(pages) < PAGE_SIZE:
                break
            start += PAGE_SIZE
        return documents

    def _fetch_pages(self, space_key: str, start: int) -> list[dict[str, Any]]:
        """Fetch one page of results from the content API."""
        response = self._http.get(
            f"{self._base_url}/rest/api/content",
            params={
                "spaceKey": space_key,
                "type": "page",
                "status": "current",
                "expand": "body.storage,version,metadata.labels",
                "start": start,
                "limit": PAGE_SIZE,
            },
        )
        response.raise_for_status()
        results: list[dict[str, Any]] = response.json().get("results", [])
        return results

    def _to_document(self, page: dict[str, Any], space: ConfluenceSpaceConfig) -> Document:
        """Convert one API page object to a Document."""
        html = page.get("body", {}).get("storage", {}).get("value", "")
        web_path = page.get("_links", {}).get("webui", "")
        return build_document(
            source_id=f"{SOURCE_TYPE}:{page['id']}",
            source_type=SOURCE_TYPE,
            title=page["title"],
            url=f"{self._base_url}{web_path}",
            content=storage_to_markdown(html),
            allowed_roles=space.allowed_roles,
        )


def storage_to_markdown(html: str) -> str:
    """Convert Confluence storage format to plain text with Markdown headings, lists and code blocks."""
    soup = BeautifulSoup(html, "html.parser")

    for macro in soup.find_all("ac:structured-macro"):
        if not isinstance(macro, Tag):
            continue
        if macro.get("ac:name") in CODE_MACRO_NAMES:
            body = macro.find("ac:plain-text-body")
            code = body.get_text() if body else ""
            macro.replace_with(f"\n```\n{code}\n```\n")

    for level in range(1, 7):
        for heading in soup.find_all(f"h{level}"):
            heading.replace_with(f"\n{'#' * level} {heading.get_text(' ', strip=True)}\n")

    for item in soup.find_all("li"):
        item.insert(0, "- ")

    for row in soup.find_all("tr"):
        if not isinstance(row, Tag):
            continue
        cells = [cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"])]
        row.replace_with(" | ".join(cells) + "\n")

    for block in soup.find_all(["p", "li", "br", "div"]):
        block.append("\n")

    text = soup.get_text()
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
