"""End-to-end tests through the HTTP API against real PostgreSQL + pgvector.

Bedrock, StarRocks, EntraID's token endpoint and Teams are faked. FastAPI, token
validation, SQL (including the least-privilege API user's grants), role filtering,
hybrid search, budgets and the MCP transport are real.
"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from ai_gateway.assistant import Assistant
from ai_gateway.auth import EntraTokenValidator
from ai_gateway.automation.alerts import AlertSummarizer, TeamsNotifier
from ai_gateway.automation.terraform_review import TerraformPlanReviewer
from ai_gateway.config import (
    AuthConfig,
    AutomationConfig,
    BedrockConfig,
    GatewayConfig,
    LimitsConfig,
    RetrievalConfig,
    SqlAgentConfig,
)
from ai_gateway.database import Database, DatabaseConfig
from ai_gateway.ingestion.chunking import MarkdownChunker
from ai_gateway.ingestion.documents import build_document
from ai_gateway.ingestion.indexer import Indexer
from ai_gateway.main import Services, create_app
from ai_gateway.mcp_server import build_mcp_server
from ai_gateway.rate_limit import RateLimiter
from ai_gateway.retriever import HybridRetriever
from ai_gateway.sql_agent.agent import SqlAgent
from ai_gateway.usage import UsageStore
from ai_gateway.vector_store import VectorStore
from utils.fakes import (
    API_AUDIENCE,
    DIMENSIONS,
    TENANT_ID,
    FakeBedrock,
    FakeStarRocks,
    FakeTokenExchanger,
    TokenFactory,
    text_response,
    tool_response,
    word_embedding,
)

PUBLIC_DOC = build_document(
    "git:public/starrocks-access.md",
    "git",
    "StarRocks access",
    "https://gitlab/docs/starrocks-access.md",
    "# StarRocks access\n\n## Request access\n\nTo get StarRocks read access for your team, raise a Jira ticket "
    "in the PLAT project with your data product name. The proxy work is tracked in PLAT-1234.",
    ["all"],
)
RESTRICTED_DOC = build_document(
    "git:platform-team/starrocks-grants.md",
    "git",
    "StarRocks grant script",
    "https://gitlab/docs/starrocks-grants.md",
    "# StarRocks grant script\n\n## Running\n\nPlatform engineers grant StarRocks access by running the grant "
    "script from the starrocks-deployment repository.",
    ["Platform.Engineer"],
)
WEBHOOK_TOKEN = "datadog-shared-token"


class StaticSource:
    def load(self):
        return [PUBLIC_DOC, RESTRICTED_DOC]


def gateway_config(limits: LimitsConfig) -> GatewayConfig:
    return GatewayConfig(
        environment="test",
        bedrock=BedrockConfig(
            "eu-central-1", "eu.test-model", "amazon.titan-embed-text-v2:0", DIMENSIONS, "", "", "DRAFT", 512
        ),
        auth=AuthConfig(
            TENANT_ID, [API_AUDIENCE], "Assistant.Ask", "ui-client-id", f"{API_AUDIENCE}/Assistant.Ask", False
        ),
        retrieval=RetrievalConfig(top_k=5, candidates=20, min_similarity=0.2),
        database=DatabaseConfig("unused", 5432, "unused", "", "", "unused", "", "disable", "eu-central-1"),
        limits=limits,
        sql_agent=SqlAgentConfig(
            True, "proxy", 9030, "", "iceberg_glue_catalog", "api://starrocks/.default", "arn", 200, 8, 60
        ),
        automation=AutomationConfig("arn", "Automation.Run", ["all", "Platform.Engineer"]),
        mcp_enabled=True,
        metrics_port=0,
    )


class Harness:
    """Wires the app with fakes around the real database."""

    def __init__(self, api_database: Database, tokens: TokenFactory, limits: LimitsConfig | None = None) -> None:
        self.model = FakeBedrock()
        self.starrocks = FakeStarRocks()
        self.teams_posts: list[dict] = []
        config = gateway_config(
            limits or LimitsConfig(requests_per_minute=20, user_daily_tokens=100000, global_daily_tokens=1000000)
        )
        store = VectorStore(api_database)
        retriever = HybridRetriever(self.model, store, config.retrieval)
        assistant = Assistant(self.model, retriever)

        def teams_handler(request: httpx.Request) -> httpx.Response:
            self.teams_posts.append(json.loads(request.content))
            return httpx.Response(202)

        notifier = TeamsNotifier(
            "https://teams.example/webhook", httpx.Client(transport=httpx.MockTransport(teams_handler))
        )
        usage = UsageStore(api_database, config.limits)
        rate_limiter = RateLimiter(config.limits.requests_per_minute)
        services = Services(
            assistant=assistant,
            retriever=retriever,
            store=store,
            usage=usage,
            rate_limiter=rate_limiter,
            validator=EntraTokenValidator(config.auth, jwk_client=tokens.jwk_client),  # type: ignore[arg-type]
            sql_agent=SqlAgent(self.model, self.starrocks, FakeTokenExchanger(), config.sql_agent),
            plan_reviewer=TerraformPlanReviewer(self.model),
            alert_summarizer=AlertSummarizer(self.model, retriever, notifier, config.automation.alert_read_roles),
            datadog_webhook_token=WEBHOOK_TOKEN,
            mcp_server=build_mcp_server(assistant, retriever, usage, rate_limiter),
        )
        self.client = TestClient(create_app(config, services))


@pytest.fixture
def tokens() -> TokenFactory:
    return TokenFactory()


@pytest.fixture
def indexed(store: VectorStore) -> VectorStore:
    report = Indexer({"git": StaticSource()}, MarkdownChunker(1500, 100), FakeBedrock(), store).run()
    assert report.succeeded and report.indexed == 2
    return store


@pytest.fixture
def harness(indexed: VectorStore, api_database: Database, tokens: TokenFactory) -> Harness:
    return Harness(api_database, tokens)


def ask(client: TestClient, token: str | None, question: str = "How do I get StarRocks access for my team?", **extra):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/ask", json={"question": question, **extra}, headers=headers)


# --- Retrieval and access control -------------------------------------------------------------


def test_api_user_can_search_but_not_modify_chunks(indexed: VectorStore, api_database: Database) -> None:
    api_store = VectorStore(api_database)
    assert api_store.vector_search(word_embedding("StarRocks access"), ["all"], 5)
    with pytest.raises(Exception, match="permission denied"):
        api_store.delete_documents([PUBLIC_DOC.source_id])


def test_keyword_search_finds_exact_ticket_keys(indexed: VectorStore) -> None:
    results = indexed.keyword_search("PLAT-1234", word_embedding("PLAT-1234"), ["all"], 5)
    assert [result.chunk.source_id for result in results] == [PUBLIC_DOC.source_id]


def test_user_without_role_only_gets_public_sources(harness: Harness, tokens: TokenFactory) -> None:
    response = ask(harness.client, tokens.token(roles=[]))

    assert response.status_code == 200
    assert {source["title"] for source in response.json()["sources"]} == {"StarRocks access"}
    assert "grant script" not in harness.model.chat_calls[-1][1]


def test_platform_engineer_also_gets_restricted_sources(harness: Harness, tokens: TokenFactory) -> None:
    response = ask(
        harness.client, tokens.token(roles=["Platform.Engineer"]), "How do I run the StarRocks grant script?"
    )
    titles = [source["title"] for source in response.json()["sources"]]
    assert "StarRocks grant script" in titles


def test_follow_up_with_history(harness: Harness, tokens: TokenFactory) -> None:
    harness.model.rewrite = "How do I get StarRocks access?"
    history = [{"role": "user", "content": "Tell me about StarRocks"}, {"role": "assistant", "content": "Sure."}]
    response = ask(harness.client, tokens.token(), "and access?", history=history)
    assert response.status_code == 200
    assert response.json()["sources"]


# --- Authentication, limits, budgets and feedback ---------------------------------------------


def test_requests_without_valid_user_token_are_rejected(harness: Harness, tokens: TokenFactory) -> None:
    assert ask(harness.client, None).status_code == 401
    assert ask(harness.client, "not-a-jwt").status_code == 401
    assert ask(harness.client, tokens.token(scope="User.Read")).status_code == 403
    assert ask(harness.client, tokens.token(scope=None, roles=["Automation.Run"])).status_code == 403


def test_rate_limit_and_daily_budget(indexed: VectorStore, api_database: Database, tokens: TokenFactory) -> None:
    limited = Harness(
        api_database, tokens, LimitsConfig(requests_per_minute=2, user_daily_tokens=10**6, global_daily_tokens=10**7)
    )
    token = tokens.token()
    assert [ask(limited.client, token).status_code for _ in range(3)] == [200, 200, 429]

    # Each answer costs 120 tokens in the fake model; a 100-token budget is spent after one answer.
    budgeted = Harness(
        api_database, tokens, LimitsConfig(requests_per_minute=50, user_daily_tokens=100, global_daily_tokens=10**7)
    )
    other_user = tokens.token(object_id="00000000-0000-0000-0000-000000000002")
    assert ask(budgeted.client, other_user).status_code == 200
    second = ask(budgeted.client, other_user)
    assert second.status_code == 429
    assert "daily usage limit" in second.json()["detail"]


def test_feedback_is_stored_once_per_user_and_request(
    harness: Harness, tokens: TokenFactory, database: Database
) -> None:
    token = tokens.token()
    request_id = ask(harness.client, token).json()["request_id"]
    headers = {"Authorization": f"Bearer {token}"}

    assert (
        harness.client.post("/api/feedback", json={"request_id": request_id, "rating": 1}, headers=headers).status_code
        == 204
    )
    assert (
        harness.client.post(
            "/api/feedback", json={"request_id": request_id, "rating": -1, "comment": "wrong"}, headers=headers
        ).status_code
        == 204
    )
    with database.connect(register_vector_type=False) as connection:
        rows = connection.execute("SELECT rating, comment FROM feedback").fetchall()
    assert rows == [(-1, "wrong")]


def test_health_config_ui_and_metrics(harness: Harness, tokens: TokenFactory) -> None:
    client = harness.client
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json() == {"status": "ready"}
    assert client.get("/config").json()["sqlEnabled"] is True
    page = client.get("/")
    assert "Data Platform Assistant" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]

    ask(client, tokens.token())
    metrics = generate_latest().decode()
    assert 'requests_total{endpoint="ask",outcome="answered"}' in metrics
    assert "tokens_total" in metrics


# --- SQL agent ------------------------------------------------------------------------------------


def test_sql_agent_runs_as_the_user_through_the_proxy(harness: Harness, tokens: TokenFactory) -> None:
    harness.model.converse_script = [
        tool_response("list_databases", {}),
        tool_response(
            "run_query",
            {
                "sql": "SELECT AVG(order_value_eur) AS avg_order_value FROM "
                "iceberg_glue_catalog.sales_analytics.daily_orders"
            },
        ),
        text_response("The average order value was 84.2 EUR."),
    ]
    response = harness.client.post(
        "/api/sql/ask",
        json={"question": "What was the average order value?"},
        headers={"Authorization": f"Bearer {tokens.token()}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == [[84.2]]
    assert body["queries"][0].endswith("LIMIT 200")
    assert {statement[1] for statement in harness.starrocks.statements} == {"starrocks-token"}
    assert {statement[0] for statement in harness.starrocks.statements} == {"jane.doe@example.com"}


# --- Automations -------------------------------------------------------------------------------------


def test_terraform_review_requires_automation_role(harness: Harness, tokens: TokenFactory) -> None:
    plan = {
        "resource_changes": [
            {
                "address": "aws_db_instance.this",
                "type": "aws_db_instance",
                "change": {"actions": ["delete", "create"], "before": {}, "after": {}},
            }
        ]
    }
    body = {"project": "ai-gateway", "plan": plan}

    denied = harness.client.post(
        "/api/automation/terraform-plan-review", json=body, headers={"Authorization": f"Bearer {tokens.token()}"}
    )
    assert denied.status_code == 403

    app_token = tokens.token(scope=None, roles=["Automation.Run"])
    allowed = harness.client.post(
        "/api/automation/terraform-plan-review", json=body, headers={"Authorization": f"Bearer {app_token}"}
    )
    assert allowed.status_code == 200
    assert allowed.json()["risk"] == "critical"


def test_datadog_alert_is_summarised_and_posted_to_teams(harness: Harness) -> None:
    alert = {
        "title": "StarRocks access errors",
        "message": "Users cannot get StarRocks access",
        "transition": "Triggered",
        "priority": "P2",
        "link": "https://app.datadoghq.eu/monitors/1",
    }

    assert harness.client.post("/api/automation/datadog-alert", json=alert).status_code == 401
    accepted = harness.client.post(
        "/api/automation/datadog-alert", json=alert, headers={"X-AI-Gateway-Token": WEBHOOK_TOKEN}
    )

    assert accepted.status_code == 202
    assert len(harness.teams_posts) == 1
    card = harness.teams_posts[0]["attachments"][0]["content"]
    assert card["body"][0]["text"] == "P2 StarRocks access errors"
    assert any("StarRocks" in action["title"] for action in card["actions"][1:])


# --- MCP -----------------------------------------------------------------------------------------------

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def mcp_call(client: TestClient, token: str | None, method: str, params: dict) -> httpx.Response:
    headers = dict(MCP_HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp/", json=payload, headers=headers)


def test_mcp_requires_token_and_filters_by_role(
    indexed: VectorStore, api_database: Database, tokens: TokenFactory
) -> None:
    harness = Harness(api_database, tokens)
    with harness.client as client:  # runs the lifespan that starts the MCP session manager
        assert mcp_call(client, None, "tools/list", {}).status_code == 401

        listed = mcp_call(client, tokens.token(), "tools/list", {})
        assert listed.status_code == 200
        names = {tool["name"] for tool in listed.json()["result"]["tools"]}
        assert names == {"search_platform_docs", "ask_platform_assistant"}

        searched = mcp_call(
            client,
            tokens.token(roles=[]),
            "tools/call",
            {"name": "search_platform_docs", "arguments": {"query": "StarRocks grant script"}},
        )
        assert searched.status_code == 200
        text = str(searched.json()["result"])
        assert "StarRocks access" in text
        assert "starrocks-grants.md" not in text

        asked = mcp_call(
            client,
            tokens.token(),
            "tools/call",
            {"name": "ask_platform_assistant", "arguments": {"question": "How do I get StarRocks access?"}},
        )
        assert asked.status_code == 200
        assert "Request access through the onboarding form" in str(asked.json()["result"])
    with api_database.connect(register_vector_type=False) as connection:
        recorded = connection.execute("SELECT sum(requests) FROM usage_daily").fetchone()
    assert recorded is not None and recorded[0] == 1


def test_disabled_features_return_404(indexed: VectorStore, api_database: Database, tokens: TokenFactory) -> None:
    harness = Harness(api_database, tokens)
    config = gateway_config(LimitsConfig(20, 10**6, 10**7))
    client = TestClient(create_app(config, _services_without_sql(harness, api_database, tokens, config)))
    alert = client.post("/api/automation/datadog-alert", json={"title": "x"}, headers={"X-AI-Gateway-Token": "t"})
    assert alert.status_code == 404
    response = client.post(
        "/api/sql/ask", json={"question": "x?x"}, headers={"Authorization": f"Bearer {tokens.token()}"}
    )
    assert response.status_code == 404


def _services_without_sql(
    harness: Harness, api_database: Database, tokens: TokenFactory, config: GatewayConfig
) -> Services:
    store = VectorStore(api_database)
    retriever = HybridRetriever(harness.model, store, config.retrieval)
    assistant = Assistant(harness.model, retriever)
    return Services(
        assistant=assistant,
        retriever=retriever,
        store=store,
        usage=UsageStore(api_database, config.limits),
        rate_limiter=RateLimiter(config.limits.requests_per_minute),
        validator=EntraTokenValidator(config.auth, jwk_client=tokens.jwk_client),  # type: ignore[arg-type]
        sql_agent=None,
        plan_reviewer=TerraformPlanReviewer(harness.model),
        alert_summarizer=None,
        datadog_webhook_token="",
        mcp_server=None,
    )
