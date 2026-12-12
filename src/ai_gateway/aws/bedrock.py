"""Amazon Bedrock client for embeddings, chat, tool use, reranking and guardrails."""

import json
from dataclasses import dataclass
from typing import Any, Literal

import boto3
from botocore.config import Config

from ai_gateway.config import BedrockConfig
from ai_gateway.metrics import TOKENS


@dataclass(frozen=True)
class ChatResult:
    """Text and token usage of one Converse call."""

    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str


@dataclass(frozen=True)
class GuardrailResult:
    """Outcome of one ApplyGuardrail call."""

    intervened: bool
    message: str


@dataclass(frozen=True)
class RerankedItem:
    """Position of a document in the reranker's input list, with its relevance (0..1)."""

    index: int
    score: float


class BedrockClient:
    """Thin wrapper around bedrock-runtime and the bedrock-agent-runtime Rerank API.

    Guardrails are applied with the separate ApplyGuardrail API, not inside the
    Converse call, so input checks run before any retrieval and the output check
    can use the retrieved documents as the grounding source.
    """

    def __init__(
        self,
        config: BedrockConfig,
        runtime_client: Any | None = None,
        agent_runtime_client: Any | None = None,
    ) -> None:
        self._config = config
        client_config = Config(retries={"max_attempts": 5, "mode": "adaptive"}, read_timeout=120)
        # Typed as Any: tests inject fakes, and the responses are read as plain dictionaries.
        self._client: Any = runtime_client or boto3.client(
            "bedrock-runtime", region_name=config.aws_region, config=client_config
        )
        self._agent_client: Any = agent_runtime_client
        if self._agent_client is None and config.rerank_model_id:
            self._agent_client = boto3.client(
                "bedrock-agent-runtime", region_name=config.aws_region, config=client_config
            )

    @property
    def rerank_enabled(self) -> bool:
        """Return True when a rerank model is configured."""
        return bool(self._config.rerank_model_id)

    def embed(self, text: str) -> list[float]:
        """Return a normalised embedding vector for the text (Titan Text Embeddings V2)."""
        body = {"inputText": text, "dimensions": self._config.embedding_dimensions, "normalize": True}
        response = self._client.invoke_model(
            modelId=self._config.embedding_model_id,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        payload = json.loads(response["body"].read())
        embedding: list[float] = payload["embedding"]
        return embedding

    def chat(self, system_prompt: str, user_message: str, max_tokens: int | None = None) -> ChatResult:
        """Send one user message with a system prompt and return the model's text answer."""
        messages = [{"role": "user", "content": [{"text": user_message}]}]
        response = self.converse(system_prompt, messages, max_tokens=max_tokens)
        content = response["output"]["message"]["content"]
        text = "".join(block.get("text", "") for block in content)
        usage = response.get("usage", {})
        return ChatResult(
            text=text,
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            stop_reason=str(response.get("stopReason", "")),
        )

    def converse(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_config: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Call the Converse API and return the raw response (used directly by the SQL agent)."""
        arguments: dict[str, Any] = {
            "modelId": self._config.chat_model_id,
            "system": [{"text": system_prompt}],
            "messages": messages,
            "inferenceConfig": {"maxTokens": max_tokens or self._config.max_answer_tokens, "temperature": 0.0},
        }
        if tool_config is not None:
            arguments["toolConfig"] = tool_config
        response: dict[str, Any] = self._client.converse(**arguments)

        usage = response.get("usage", {})
        TOKENS.labels(direction="input").inc(int(usage.get("inputTokens", 0)))
        TOKENS.labels(direction="output").inc(int(usage.get("outputTokens", 0)))
        return response

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankedItem]:
        """Order documents by relevance to the query with the Bedrock rerank model."""
        if not self._config.rerank_model_id or self._agent_client is None:
            raise RuntimeError("No rerank model is configured")
        model_arn = f"arn:aws:bedrock:{self._config.aws_region}::foundation-model/{self._config.rerank_model_id}"
        response = self._agent_client.rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[
                {"type": "INLINE", "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": document}}}
                for document in documents
            ],
            rerankingConfiguration={
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "modelConfiguration": {"modelArn": model_arn},
                    "numberOfResults": min(top_n, len(documents)),
                },
            },
        )
        return [
            RerankedItem(index=int(item["index"]), score=float(item["relevanceScore"])) for item in response["results"]
        ]

    def check_input(self, question: str) -> GuardrailResult:
        """Check the user's question for prompt attacks, denied topics and sensitive data."""
        return self._apply_guardrail("INPUT", [{"text": {"text": question}}])

    def check_output(self, question: str, answer: str, grounding_source: str) -> GuardrailResult:
        """Check the answer for sensitive data and for claims not grounded in the retrieved documents."""
        content = [
            {"text": {"text": grounding_source, "qualifiers": ["grounding_source"]}},
            {"text": {"text": question, "qualifiers": ["query"]}},
            {"text": {"text": answer, "qualifiers": ["guard_content"]}},
        ]
        return self._apply_guardrail("OUTPUT", content)

    def check_text_output(self, text: str) -> GuardrailResult:
        """Check generated text for sensitive data and denied content, without a grounding check.

        Used where there are no source documents, for example SQL results and alert summaries.
        """
        return self._apply_guardrail("OUTPUT", [{"text": {"text": text, "qualifiers": ["guard_content"]}}])

    def _apply_guardrail(self, source: Literal["INPUT", "OUTPUT"], content: list[dict[str, Any]]) -> GuardrailResult:
        """Run the configured guardrail on the content; a no-op when no guardrail is configured."""
        if not self._config.guardrail_enabled:
            return GuardrailResult(intervened=False, message="")
        response = self._client.apply_guardrail(
            guardrailIdentifier=self._config.guardrail_id,
            guardrailVersion=self._config.guardrail_version,
            source=source,
            content=content,
        )
        intervened = response.get("action") == "GUARDRAIL_INTERVENED"
        outputs = response.get("outputs", [])
        message = outputs[0].get("text", "") if outputs else ""
        return GuardrailResult(intervened=intervened, message=message)
