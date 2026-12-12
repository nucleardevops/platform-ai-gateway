"""Tests for the document sources and the indexer."""

from dataclasses import dataclass, field

import httpx
import pytest

from ai_gateway.ingestion.chunking import MarkdownChunker
from ai_gateway.ingestion.confluence import ConfluenceSource, storage_to_markdown
from ai_gateway.ingestion.documents import build_document
from ai_gateway.ingestion.git_markdown import GitMarkdownSource
from ai_gateway.ingestion.indexer import Indexer
from ai_gateway.ingestion.sources_config import (
    ConfluenceSourceConfig,
    ConfluenceSpaceConfig,
    GitAccessRule,
    GitSourceConfig,
)
from ai_gateway.models import Chunk, Document
from utils.fakes import FakeBedrock, FakeS3

GIT_CONFIG = GitSourceConfig(
    s3_prefix="platform-docs/",
    web_url_base="https://gitlab.example.com/platform-docs/-/blob/main/",
    access_rules=[
        GitAccessRule(path_prefix="public/", allowed_roles=["all"]),
        GitAccessRule(path_prefix="public/admin/", allowed_roles=["Platform.Engineer"]),
    ],
)


def test_git_source_applies_most_specific_rule_and_skips_unmatched_files() -> None:
    s3 = FakeS3(
        {
            "platform-docs/public/onboarding.md": "# Onboarding\n\nSteps.",
            "platform-docs/public/admin/runbook.md": "No title heading",
            "platform-docs/private/secret.md": "# Secret",
            "platform-docs/public/image.png": "binary",
        }
    )
    documents = {document.source_id: document for document in GitMarkdownSource(GIT_CONFIG, "bucket", s3).load()}

    assert set(documents) == {"git:public/onboarding.md", "git:public/admin/runbook.md"}
    onboarding = documents["git:public/onboarding.md"]
    assert onboarding.title == "Onboarding"
    assert onboarding.url == "https://gitlab.example.com/platform-docs/-/blob/main/public/onboarding.md"
    assert onboarding.allowed_roles == ["all"]
    runbook = documents["git:public/admin/runbook.md"]
    assert runbook.title == "runbook"
    assert runbook.allowed_roles == ["Platform.Engineer"]


def confluence_page(page_id: str, title: str, labels: list[str]) -> dict:
    return {
        "id": page_id,
        "title": title,
        "body": {"storage": {"value": f"<h2>{title} section</h2><p>Body of {title}.</p>"}},
        "metadata": {"labels": {"results": [{"name": label} for label in labels]}},
        "_links": {"webui": f"/spaces/DP/pages/{page_id}"},
    }


def test_confluence_source_pages_through_results_and_excludes_labels() -> None:
    first_page = [confluence_page(str(number), f"Page {number}", []) for number in range(50)]
    second_page = [confluence_page("50", "Hidden", ["ai-exclude"]), confluence_page("51", "Last", [])]
    requested_starts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/wiki/rest/api/content"
        assert request.url.params["spaceKey"] == "DP"
        start = int(request.url.params["start"])
        requested_starts.append(start)
        return httpx.Response(200, json={"results": first_page if start == 0 else second_page})

    config = ConfluenceSourceConfig(
        enabled=True,
        spaces=[ConfluenceSpaceConfig(space_key="DP", allowed_roles=["all"], exclude_labels=["ai-exclude"])],
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    documents = ConfluenceSource(config, "https://example.atlassian.net/wiki", client).load()

    assert requested_starts == [0, 50]
    assert len(documents) == 51
    assert "confluence:50" not in {document.source_id for document in documents}
    last = documents[-1]
    assert last.url == "https://example.atlassian.net/wiki/spaces/DP/pages/51"
    assert "## Last section" in last.content


def test_storage_format_conversion_keeps_structure() -> None:
    html = (
        "<h1>Title</h1><p>Intro</p><ul><li>one</li><li>two</li></ul>"
        "<table><tr><th>Env</th><th>Account</th></tr><tr><td>test</td><td>211</td></tr></table>"
        '<ac:structured-macro ac:name="code"><ac:plain-text-body>kubectl get pods</ac:plain-text-body>'
        "</ac:structured-macro>"
    )
    text = storage_to_markdown(html)
    assert "# Title" in text
    assert "- one" in text and "- two" in text
    assert "Env | Account" in text and "test | 211" in text
    assert "```\nkubectl get pods\n```" in text


@dataclass
class MemoryStore:
    """In-memory stand-in for the vector store."""

    hashes: dict[str, str] = field(default_factory=dict)
    chunks: dict[str, list[Chunk]] = field(default_factory=dict)

    def get_document_hashes(self) -> dict[str, str]:
        return dict(self.hashes)

    def replace_document(self, source_id: str, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        self.chunks[source_id] = chunks
        self.hashes[source_id] = chunks[0].content_hash

    def delete_documents(self, source_ids: list[str]) -> None:
        for source_id in source_ids:
            self.chunks.pop(source_id, None)
            self.hashes.pop(source_id, None)


@dataclass
class StaticSource:
    documents: list[Document]
    fail: bool = False

    def load(self) -> list[Document]:
        if self.fail:
            raise RuntimeError("source unavailable")
        return self.documents


def doc(source_id: str, content: str) -> Document:
    source_type = source_id.split(":")[0]
    return build_document(source_id, source_type, source_id, "https://example", f"# T\n\n{content}", ["all"])


@pytest.fixture
def chunker() -> MarkdownChunker:
    return MarkdownChunker(max_chars=500, overlap_chars=50)


def test_indexer_indexes_new_skips_unchanged_and_deletes_removed(chunker: MarkdownChunker) -> None:
    store = MemoryStore()
    model = FakeBedrock()
    git = StaticSource([doc("git:a.md", "alpha"), doc("git:b.md", "beta")])

    first = Indexer({"git": git}, chunker, model, store).run()
    assert (first.indexed, first.unchanged, first.deleted) == (2, 0, 0)

    git.documents = [doc("git:a.md", "alpha"), doc("git:c.md", "gamma")]
    second = Indexer({"git": git}, chunker, model, store).run()
    assert (second.indexed, second.unchanged, second.deleted) == (1, 1, 1)
    assert set(store.chunks) == {"git:a.md", "git:c.md"}
    assert second.succeeded


def test_failed_source_keeps_its_documents(chunker: MarkdownChunker) -> None:
    store = MemoryStore()
    model = FakeBedrock()
    sources = {"git": StaticSource([doc("git:a.md", "alpha")]), "confluence": StaticSource([doc("confluence:1", "x")])}
    Indexer(sources, chunker, model, store).run()

    sources["confluence"].fail = True
    report = Indexer(sources, chunker, model, store).run()

    assert report.failed_sources == ["confluence"]
    assert not report.succeeded
    assert "confluence:1" in store.chunks


def test_failed_embedding_is_reported_and_other_documents_are_indexed(chunker: MarkdownChunker) -> None:
    store = MemoryStore()
    model = FakeBedrock(fail_embedding_for="broken")
    source = StaticSource([doc("git:ok.md", "fine"), doc("git:bad.md", "broken")])

    report = Indexer({"git": source}, chunker, model, store).run()

    assert report.failed_documents == ["git:bad.md"]
    assert set(store.chunks) == {"git:ok.md"}
