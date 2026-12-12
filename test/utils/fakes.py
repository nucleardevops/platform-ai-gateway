"""Test doubles for Bedrock, S3, StarRocks, EntraID and Teams."""

import hashlib
import io
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from ai_gateway.aws.bedrock import ChatResult, GuardrailResult, RerankedItem
from ai_gateway.sql_agent.starrocks import QueryResult, StarRocksQueryError

DIMENSIONS = 1024
WORD_PATTERN = re.compile(r"[a-z0-9]+")


def word_embedding(text: str, dimensions: int = DIMENSIONS) -> list[float]:
    """Deterministic bag-of-words embedding, so texts sharing words are similar."""
    vector = [0.0] * dimensions
    for word in WORD_PATTERN.findall(text.lower()):
        position = int(hashlib.md5(word.encode()).hexdigest(), 16) % dimensions
        vector[position] += 1.0
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


@dataclass
class FakeBedrock:
    """Records calls and returns scripted answers, tool calls and guardrail outcomes."""

    answer: str = "Request access through the onboarding form [1]."
    rewrite: str = ""
    block_input: bool = False
    block_output: bool = False
    fail_embedding_for: str = ""
    rerank_enabled: bool = False
    rerank_fails: bool = False
    # Responses returned by converse() in order (used by the SQL agent tests).
    converse_script: list[dict[str, Any]] = field(default_factory=list)
    chat_calls: list[tuple[str, str]] = field(default_factory=list)
    converse_calls: list[list[dict[str, Any]]] = field(default_factory=list)
    rerank_calls: list[list[str]] = field(default_factory=list)
    embed_calls: int = 0

    def embed(self, text: str) -> list[float]:
        self.embed_calls += 1
        if self.fail_embedding_for and self.fail_embedding_for in text:
            raise RuntimeError("embedding failed")
        return word_embedding(text)

    def chat(self, system_prompt: str, user_message: str, max_tokens: int | None = None) -> ChatResult:
        self.chat_calls.append((system_prompt, user_message))
        is_rewrite = system_prompt.startswith("Rewrite the user's last question")
        text = self.rewrite if is_rewrite else self.answer
        return ChatResult(text=text, input_tokens=100, output_tokens=20, stop_reason="end_turn")

    def converse(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_config: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        self.converse_calls.append([dict(message) for message in messages])
        return self.converse_script.pop(0)

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankedItem]:
        self.rerank_calls.append(documents)
        if self.rerank_fails:
            raise RuntimeError("rerank unavailable")
        # Reverse the input order so tests can see the reranker decided the order.
        indexes = list(reversed(range(len(documents))))[:top_n]
        return [RerankedItem(index=index, score=0.9 - position * 0.1) for position, index in enumerate(indexes)]

    def check_input(self, question: str) -> GuardrailResult:
        if self.block_input:
            return GuardrailResult(intervened=True, message="Blocked by input guardrail.")
        return GuardrailResult(intervened=False, message="")

    def check_output(self, question: str, answer: str, grounding_source: str) -> GuardrailResult:
        return self.check_text_output(answer)

    def check_text_output(self, text: str) -> GuardrailResult:
        if self.block_output:
            return GuardrailResult(intervened=True, message="Blocked by output guardrail.")
        return GuardrailResult(intervened=False, message="")


def text_response(text: str) -> dict[str, Any]:
    """A Converse response that ends the turn with text."""
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 50, "outputTokens": 10},
    }


def tool_response(name: str, arguments: dict[str, Any], tool_use_id: str = "t1") -> dict[str, Any]:
    """A Converse response that asks for one tool call."""
    tool_use = {"toolUse": {"toolUseId": tool_use_id, "name": name, "input": arguments}}
    return {
        "output": {"message": {"role": "assistant", "content": [tool_use]}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 50, "outputTokens": 10},
    }


@dataclass
class FakeStarRocks:
    """Answers SHOW/DESCRIBE/SELECT statements from fixed data and records them."""

    databases: list[str] = field(default_factory=lambda: ["sales_analytics"])
    statements: list[tuple[str, str, str]] = field(default_factory=list)
    deny_queries: bool = False

    def execute(self, username: str, access_token: str, statement: str, max_rows: int) -> QueryResult:
        self.statements.append((username, access_token, statement))
        if statement.startswith("SHOW DATABASES"):
            return QueryResult(columns=["Database"], rows=[[name] for name in self.databases], truncated=False)
        if statement.startswith("SHOW TABLES"):
            return QueryResult(columns=["Tables"], rows=[["daily_orders"]], truncated=False)
        if statement.startswith("DESCRIBE"):
            rows = [["order_date", "DATE"], ["order_value_eur", "DOUBLE"]]
            return QueryResult(columns=["Field", "Type"], rows=rows, truncated=False)
        if self.deny_queries:
            raise StarRocksQueryError("Access denied; you need (at least one of) the SELECT privilege(s)")
        return QueryResult(columns=["avg_order_value"], rows=[[84.2]], truncated=False)


class FakeTokenExchanger:
    """Returns a predictable StarRocks token for a user token."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def exchange(self, user_token: str) -> str:
        self.calls.append(user_token)
        return "starrocks-token"


class FakeS3:
    """In-memory S3 supporting the list_objects_v2 paginator and get_object."""

    def __init__(self, objects: dict[str, str]) -> None:
        self.objects = objects

    def get_paginator(self, operation: str) -> "FakeS3":
        assert operation == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> list[dict[str, Any]]:  # noqa: N803 - boto3 argument names
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        return [{"Contents": [{"Key": key} for key in keys[:2]]}, {"Contents": [{"Key": key} for key in keys[2:]]}]

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 - boto3 argument names
        return {"Body": io.BytesIO(self.objects[Key].encode("utf-8"))}


TENANT_ID = "11111111-2222-3333-4444-555555555555"
API_AUDIENCE = "api://data-platform-ai-gateway"


class FakeSigningKey:
    """Mimics the object PyJWKClient returns."""

    def __init__(self, key: Any) -> None:
        self.key = key


class FakeJwkClient:
    """Returns a fixed public key instead of downloading the tenant's JWKS."""

    def __init__(self, public_key: Any) -> None:
        self._public_key = public_key

    def get_signing_key_from_jwt(self, token: str) -> FakeSigningKey:
        return FakeSigningKey(self._public_key)


class TokenFactory:
    """Issues RS256 tokens shaped like EntraID v2 access tokens."""

    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk_client = FakeJwkClient(self.private_key.public_key())

    def token(
        self,
        roles: list[str] | None = None,
        scope: str | None = "Assistant.Ask",
        audience: str = API_AUDIENCE,
        issuer: str = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        expires_in: int = 3600,
        include_oid: bool = True,
        object_id: str = "00000000-0000-0000-0000-00000000abcd",
    ) -> str:
        """A user token by default; scope=None gives an application (client credentials) token."""
        now = int(time.time())
        claims: dict[str, Any] = {
            "aud": audience,
            "iss": issuer,
            "iat": now,
            "exp": now + expires_in,
            "roles": roles or [],
        }
        if scope is not None:
            claims["scp"] = scope
            claims["preferred_username"] = "jane.doe@example.com"
        else:
            claims["azp"] = "ci-pipeline-client-id"
        if include_oid:
            claims["oid"] = object_id
        return jwt.encode(claims, self.private_key, algorithm="RS256")
