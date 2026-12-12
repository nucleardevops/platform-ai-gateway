"""Data models shared by the API, the assistant and the ingestion job."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

# Role given to documents that every authenticated user may read.
PUBLIC_ROLE = "all"


@dataclass(frozen=True)
class User:
    """The authenticated caller, taken from the EntraID access token.

    is_application is True for app-only tokens (client credentials), used by CI jobs.
    """

    object_id: str
    username: str
    roles: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    is_application: bool = False

    def readable_roles(self) -> list[str]:
        """Return the document roles this user may read, including public documents."""
        return [PUBLIC_ROLE, *self.roles]


@dataclass(frozen=True)
class Document:
    """A whole source document before chunking."""

    source_id: str
    source_type: str
    title: str
    url: str
    content: str
    allowed_roles: list[str]
    content_hash: str


@dataclass(frozen=True)
class Chunk:
    """A piece of a document as stored in and returned from the vector store."""

    source_id: str
    source_type: str
    title: str
    url: str
    heading: str
    chunk_index: int
    content: str
    content_hash: str
    allowed_roles: list[str]


@dataclass(frozen=True)
class SearchResult:
    """A chunk returned by a search.

    similarity is the cosine similarity to the question (0..1), keyword_match says the
    chunk was also found by keyword search, and rerank_score is set when a reranker
    ordered the results.
    """

    chunk: Chunk
    similarity: float
    keyword_match: bool = False
    rerank_score: float | None = None

    @property
    def key(self) -> tuple[str, int]:
        """Identify a chunk across result lists."""
        return (self.chunk.source_id, self.chunk.chunk_index)


class ConversationTurn(BaseModel):
    """One earlier message of the conversation, sent back by the client for follow-up questions."""

    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class AskRequest(BaseModel):
    """Body of POST /api/ask."""

    question: str = Field(min_length=3, max_length=2000)
    history: list[ConversationTurn] = Field(default_factory=list, max_length=6)


class SourceReference(BaseModel):
    """A document cited in an answer. The index matches the [n] markers in the answer."""

    index: int
    title: str
    url: str
    heading: str


class AskResponse(BaseModel):
    """Body returned by POST /api/ask."""

    answer: str
    sources: list[SourceReference]
    blocked: bool
    request_id: str


class FeedbackRequest(BaseModel):
    """Body of POST /api/feedback: thumbs up (1) or down (-1) on one answer."""

    request_id: str = Field(min_length=1, max_length=64)
    rating: Literal[-1, 1]
    comment: str = Field(default="", max_length=1000)
