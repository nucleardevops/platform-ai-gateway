"""Tests for the SQL guard, the SQL agent loop and the On-Behalf-Of exchange."""

import httpx
import pytest

from ai_gateway.config import SqlAgentConfig
from ai_gateway.models import User
from ai_gateway.sql_agent.agent import SqlAgent
from ai_gateway.sql_agent.obo import OnBehalfOfClient, TokenExchangeError
from ai_gateway.sql_agent.sql_guard import UnsafeSqlError, prepare_read_query, validate_identifier
from utils.fakes import FakeBedrock, FakeStarRocks, FakeTokenExchanger, text_response, tool_response

CONFIG = SqlAgentConfig(True, "proxy", 9030, "", "iceberg_glue_catalog", "api://sr/.default", "arn", 200, 3, 60)
USER = User(object_id="oid", username="jane@example.com", roles=[], scopes=["Assistant.Ask"])


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT a FROM c.d.t", "SELECT a FROM c.d.t LIMIT 200"),
        ("SELECT a FROM c.d.t LIMIT 10", "SELECT a FROM c.d.t LIMIT 10"),
        ("SELECT a FROM c.d.t LIMIT 9999", "SELECT a FROM c.d.t LIMIT 200"),
        ("WITH x AS (SELECT 1 AS a) SELECT a FROM x", "WITH x AS (SELECT 1 AS a) SELECT a FROM x LIMIT 200"),
    ],
)
def test_read_queries_are_accepted_and_limited(sql: str, expected: str) -> None:
    assert prepare_read_query(sql, 200) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM t",
        "SELECT 1; DROP TABLE t",
        "INSERT INTO t SELECT * FROM s",
        "CREATE TABLE x AS SELECT 1",
        "SET GLOBAL query_timeout = 1",
        "SELECT * FROM sys.backends",
        "SELECT * FROM t INTO OUTFILE 's3://bucket/x'",
        "GRANT SELECT ON t TO ROLE r",
        "not sql at all (",
    ],
)
def test_unsafe_statements_are_rejected(sql: str) -> None:
    with pytest.raises(UnsafeSqlError):
        prepare_read_query(sql, 200)


@pytest.mark.parametrize("name", ["db; DROP", "a.b", "", "x" * 200, "t`"])
def test_identifiers_are_validated(name: str) -> None:
    with pytest.raises(UnsafeSqlError):
        validate_identifier(name)


def make_agent(model: FakeBedrock, starrocks: FakeStarRocks) -> SqlAgent:
    return SqlAgent(model, starrocks, FakeTokenExchanger(), CONFIG)


def test_permission_errors_are_returned_to_the_model_not_raised() -> None:
    model = FakeBedrock(
        converse_script=[
            tool_response("run_query", {"sql": "SELECT * FROM iceberg_glue_catalog.restricted.t"}),
            text_response("You do not have access to this data product."),
        ]
    )
    outcome = make_agent(model, FakeStarRocks(deny_queries=True)).answer("q?", USER, "user-token", "r")

    assert outcome.response.answer == "You do not have access to this data product."
    tool_result = model.converse_calls[1][-1]["content"][0]["toolResult"]
    assert tool_result["status"] == "error"
    assert "SELECT privilege" in tool_result["content"][0]["json"]["error"]


def test_unsafe_sql_from_the_model_never_reaches_starrocks() -> None:
    starrocks = FakeStarRocks()
    model = FakeBedrock(converse_script=[tool_response("run_query", {"sql": "DROP TABLE x"}), text_response("Sorry.")])
    make_agent(model, starrocks).answer("drop it", USER, "user-token", "r")
    assert starrocks.statements == []


def test_identifier_injection_in_schema_tools_is_rejected() -> None:
    starrocks = FakeStarRocks()
    model = FakeBedrock(
        converse_script=[tool_response("list_tables", {"database": "x; DROP DATABASE y"}), text_response("ok")]
    )
    make_agent(model, starrocks).answer("tables?", USER, "user-token", "r")
    assert starrocks.statements == []


def test_tool_call_limit_stops_the_loop() -> None:
    model = FakeBedrock(converse_script=[tool_response("list_databases", {}) for _ in range(5)])
    outcome = make_agent(model, FakeStarRocks()).answer("loop", USER, "user-token", "r")
    assert "allowed number of steps" in outcome.response.answer
    assert len(model.converse_calls) == 4  # three tool calls allowed, the fourth is refused


def test_guardrails_block_input_and_output() -> None:
    blocked_in = make_agent(FakeBedrock(block_input=True), FakeStarRocks()).answer("q", USER, "t", "r")
    assert blocked_in.response.blocked

    model = FakeBedrock(block_output=True, converse_script=[text_response("secret")])
    blocked_out = make_agent(model, FakeStarRocks()).answer("q", USER, "t", "r")
    assert blocked_out.response.blocked and blocked_out.response.answer == "Blocked by output guardrail."


def test_obo_exchange_posts_the_right_grant_and_caches_the_token() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"access_token": "sr-token", "expires_in": 3600})

    client = OnBehalfOfClient(
        "tenant", "api://sr/.default", "cid", "secret", httpx.Client(transport=httpx.MockTransport(handler))
    )

    assert client.exchange("user-token") == "sr-token"
    assert client.exchange("user-token") == "sr-token"
    assert len(requests) == 1
    form = dict(httpx.QueryParams(requests[0].content.decode()))
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert form["requested_token_use"] == "on_behalf_of"
    assert form["assertion"] == "user-token"
    assert form["scope"] == "api://sr/.default"


def test_obo_exchange_errors_are_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "AADSTS65001: consent"})

    client = OnBehalfOfClient("tenant", "scope", "cid", "secret", httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(TokenExchangeError, match="AADSTS65001"):
        client.exchange("user-token")
