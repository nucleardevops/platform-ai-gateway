"""Synchronise the vector store with the current set of source documents."""

from dataclasses import dataclass, field
from typing import Protocol

from ai_gateway.ingestion.chunking import MarkdownChunker
from ai_gateway.logging_config import get_logger
from ai_gateway.models import Chunk, Document

logger = get_logger(__name__)


class Embedder(Protocol):
    """Anything that turns text into an embedding vector."""

    def embed(self, text: str) -> list[float]: ...


class DocumentSource(Protocol):
    """Anything that returns the current documents of one source type."""

    def load(self) -> list[Document]: ...


class DocumentStore(Protocol):
    """The vector store operations the indexer needs."""

    def get_document_hashes(self) -> dict[str, str]: ...

    def replace_document(self, source_id: str, chunks: list[Chunk], embeddings: list[list[float]]) -> None: ...

    def delete_documents(self, source_ids: list[str]) -> None: ...


@dataclass
class IndexReport:
    """What one indexing run did."""

    indexed: int = 0
    unchanged: int = 0
    deleted: int = 0
    chunks_written: int = 0
    failed_sources: list[str] = field(default_factory=list)
    failed_documents: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        """True when every source and document was processed."""
        return not self.failed_sources and not self.failed_documents


class Indexer:
    """Indexes new and changed documents and removes documents that disappeared.

    Deletion only happens for source types that loaded successfully, so a Confluence
    outage never wipes the Confluence documents from the index.
    """

    def __init__(
        self,
        sources: dict[str, DocumentSource],
        chunker: MarkdownChunker,
        embedder: Embedder,
        store: DocumentStore,
    ) -> None:
        self._sources = sources
        self._chunker = chunker
        self._embedder = embedder
        self._store = store

    def run(self) -> IndexReport:
        """Run one full synchronisation and return what happened."""
        report = IndexReport()
        existing_hashes = self._store.get_document_hashes()

        for source_type, source in self._sources.items():
            try:
                documents = source.load()
            except Exception as error:  # A failing source must not stop the other sources.
                logger.error("source_load_failed", source_type=source_type, error=str(error))
                report.failed_sources.append(source_type)
                continue

            seen_ids = {document.source_id for document in documents}
            for document in documents:
                self._index_document(document, existing_hashes, report)

            removed_ids = [
                source_id
                for source_id in existing_hashes
                if source_id.startswith(f"{source_type}:") and source_id not in seen_ids
            ]
            self._store.delete_documents(removed_ids)
            report.deleted += len(removed_ids)

        logger.info(
            "indexing_finished",
            indexed=report.indexed,
            unchanged=report.unchanged,
            deleted=report.deleted,
            chunks_written=report.chunks_written,
            failed_sources=report.failed_sources,
            failed_documents=len(report.failed_documents),
        )
        return report

    def _index_document(self, document: Document, existing_hashes: dict[str, str], report: IndexReport) -> None:
        """Embed and store one document unless it is unchanged since the last run."""
        if existing_hashes.get(document.source_id) == document.content_hash:
            report.unchanged += 1
            return

        chunks = self._chunker.chunk(document)
        if not chunks:
            # An emptied document is removed rather than kept with stale content.
            self._store.delete_documents([document.source_id])
            report.indexed += 1
            return

        try:
            embeddings = [self._embedder.embed(chunk.content) for chunk in chunks]
            self._store.replace_document(document.source_id, chunks, embeddings)
        except Exception as error:  # Keep going; the document is retried on the next run.
            logger.error("document_index_failed", source_id=document.source_id, error=str(error))
            report.failed_documents.append(document.source_id)
            return

        report.indexed += 1
        report.chunks_written += len(chunks)
