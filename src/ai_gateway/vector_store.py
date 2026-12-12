"""pgvector-backed store for document chunks, with role-based filtering and hybrid search."""

from collections.abc import Sequence
from typing import Any

import numpy as np

from ai_gateway.database import Database
from ai_gateway.models import Chunk, SearchResult

# HNSW applies the role filter after the nearest-neighbour scan, so a larger
# candidate list keeps enough results when many chunks are filtered out.
HNSW_EF_SEARCH = 100

_COLUMNS = """source_id, source_type, title, url, heading, chunk_index, content,
              content_hash, allowed_roles, 1 - (embedding <=> %(vector)s) AS similarity"""


def _to_result(row: tuple[Any, ...], keyword_match: bool) -> SearchResult:
    """Map a result row (in _COLUMNS order) to a SearchResult."""
    chunk = Chunk(
        source_id=row[0],
        source_type=row[1],
        title=row[2],
        url=row[3],
        heading=row[4],
        chunk_index=row[5],
        content=row[6],
        content_hash=row[7],
        allowed_roles=list(row[8]),
    )
    return SearchResult(chunk=chunk, similarity=float(row[9]), keyword_match=keyword_match)


class VectorStore:
    """Stores document chunks with their embeddings and searches them.

    Every search is filtered in SQL to chunks whose allowed_roles overlap the
    caller's roles, so documents a user may not read never leave the database.
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    def vector_search(self, embedding: Sequence[float], readable_roles: list[str], top_k: int) -> list[SearchResult]:
        """Return the chunks closest in meaning to the embedding."""
        query = f"""
            SELECT {_COLUMNS}
            FROM doc_chunks
            WHERE allowed_roles && %(roles)s::text[]
            ORDER BY embedding <=> %(vector)s
            LIMIT %(top_k)s
        """
        parameters = {"vector": np.array(embedding, dtype=np.float32), "roles": readable_roles, "top_k": top_k}
        with self._database.connect() as connection:
            connection.execute(f"SET hnsw.ef_search = {HNSW_EF_SEARCH}")
            rows = connection.execute(query, parameters).fetchall()
        return [_to_result(row, keyword_match=False) for row in rows]

    def keyword_search(
        self, text: str, embedding: Sequence[float], readable_roles: list[str], top_k: int
    ) -> list[SearchResult]:
        """Return the chunks that best match the words of the question.

        This catches exact identifiers (ticket keys, table and role names) that
        vector search can miss. The vector similarity is returned too, so both
        result lists share one relevance scale.
        """
        query = f"""
            SELECT {_COLUMNS}
            FROM doc_chunks, websearch_to_tsquery('english', %(text)s) AS query
            WHERE allowed_roles && %(roles)s::text[]
              AND content_tsv @@ query
            ORDER BY ts_rank_cd(content_tsv, query) DESC
            LIMIT %(top_k)s
        """
        parameters = {
            "text": text,
            "vector": np.array(embedding, dtype=np.float32),
            "roles": readable_roles,
            "top_k": top_k,
        }
        with self._database.connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [_to_result(row, keyword_match=True) for row in rows]

    def get_document_hashes(self) -> dict[str, str]:
        """Return the content hash of every indexed document, keyed by source_id."""
        query = "SELECT DISTINCT source_id, content_hash FROM doc_chunks"
        with self._database.connect() as connection:
            rows = connection.execute(query).fetchall()
        return {row[0]: row[1] for row in rows}

    def replace_document(self, source_id: str, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        """Replace all chunks of one document in a single transaction."""
        if len(chunks) != len(embeddings):
            raise ValueError("Each chunk needs exactly one embedding")
        insert = """
            INSERT INTO doc_chunks (source_id, source_type, title, url, heading, chunk_index,
                                    content, content_hash, allowed_roles, embedding)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        with self._database.connect() as connection, connection.transaction():
            connection.execute("DELETE FROM doc_chunks WHERE source_id = %s", (source_id,))
            with connection.cursor() as cursor:
                for chunk, embedding in zip(chunks, embeddings, strict=True):
                    cursor.execute(
                        insert,
                        (
                            chunk.source_id,
                            chunk.source_type,
                            chunk.title,
                            chunk.url,
                            chunk.heading,
                            chunk.chunk_index,
                            chunk.content,
                            chunk.content_hash,
                            chunk.allowed_roles,
                            np.array(embedding, dtype=np.float32),
                        ),
                    )

    def delete_documents(self, source_ids: list[str]) -> None:
        """Delete all chunks of the given documents."""
        if not source_ids:
            return
        with self._database.connect() as connection:
            connection.execute("DELETE FROM doc_chunks WHERE source_id = ANY(%s)", (source_ids,))

    def check_connection(self) -> None:
        """Run a trivial query; raises if the database cannot be reached."""
        with self._database.connect() as connection:
            connection.execute("SELECT 1")
