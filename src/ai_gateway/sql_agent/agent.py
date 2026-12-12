"""Text-to-SQL agent: the model explores the schema and runs read-only queries through tools."""

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, Field

from ai_gateway.aws.bedrock import GuardrailResult
from ai_gateway.config import SqlAgentConfig
from ai_gateway.logging_config import get_logger
from ai_gateway.metrics import GUARDRAIL_BLOCKS
from ai_gateway.models import User
from ai_gateway.sql_agent.sql_guard import UnsafeSqlError, prepare_read_query, validate_identifier
from ai_gateway.sql_agent.starrocks import QueryResult, StarRocksQueryError

logger = get_logger(__name__)

# Rows sent back to the model per query; the user sees up to max_rows in the response.
ROWS_FOR_MODEL = 50

SYSTEM_PROMPT_TEMPLATE = """You answer questions about data in the data platform by querying StarRocks.

Tools:
- list_databases, list_tables and describe_table show only what the user may read.
- run_query runs one read-only SELECT. Always fully qualify tables as {catalog}.<database>.<table>.

Rules:
- Explore the schema before writing SQL; never guess table or column names.
- Write StarRocks SQL. Prefer aggregates over returning many raw rows.
- If a tool returns a permission error, tell the user they lack access to that data product
  and that they can request it from the data platform team. Do not try to work around it.
- When you have the answer, reply with a short explanation of the result. Mention any
  assumptions you made (for example time ranges or filters).
- Never invent numbers. Only report what the queries returned."""


class SqlAskRequest(BaseModel):
    """Body of POST /api/sql/ask."""

    question: str = Field(min_length=3, max_length=2000)


class SqlAskResponse(BaseModel):
    """Body returned by POST /api/sql/ask."""

    answer: str
    queries: list[str]
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    blocked: bool
    request_id: str


class AgentModel(Protocol):
    """The Bedrock operations the agent needs."""

    def converse(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_config: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]: ...

    def check_input(self, question: str) -> GuardrailResult: ...

    def check_text_output(self, text: str) -> GuardrailResult: ...


class StatementRunner(Protocol):
    """Runs a statement on StarRocks as a user."""

    def execute(self, username: str, access_token: str, statement: str, max_rows: int) -> QueryResult: ...


class TokenExchanger(Protocol):
    """Exchanges the user's gateway token for a StarRocks token."""

    def exchange(self, user_token: str) -> str: ...


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Build a Converse tool specification."""
    schema = {"type": "object", "properties": properties, "required": required}
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": schema}}}


TOOL_CONFIG: dict[str, Any] = {
    "tools": [
        _tool("list_databases", "List the databases the user can read.", {}, []),
        _tool(
            "list_tables",
            "List the tables of one database.",
            {"database": {"type": "string"}},
            ["database"],
        ),
        _tool(
            "describe_table",
            "Show the columns and types of one table.",
            {"database": {"type": "string"}, "table": {"type": "string"}},
            ["database", "table"],
        ),
        _tool(
            "run_query",
            "Run one read-only SELECT query and return its rows.",
            {"sql": {"type": "string", "description": "A single StarRocks SELECT statement"}},
            ["sql"],
        ),
    ]
}


@dataclass
class _Session:
    """State of one agent run."""

    username: str
    access_token: str
    queries: list[str] = field(default_factory=list)
    last_result: QueryResult | None = None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class SqlOutcome:
    """The response plus its token usage, for metrics and budgets."""

    response: SqlAskResponse
    outcome: str
    input_tokens: int
    output_tokens: int


class SqlAgent:
    """Answers data questions by letting the model call schema and query tools."""

    def __init__(
        self,
        model: AgentModel,
        runner: StatementRunner,
        token_exchanger: TokenExchanger,
        config: SqlAgentConfig,
    ) -> None:
        self._model = model
        self._runner = runner
        self._token_exchanger = token_exchanger
        self._config = config
        self._system_prompt = SYSTEM_PROMPT_TEMPLATE.format(catalog=config.catalog)

    def answer(self, question: str, user: User, user_token: str, request_id: str) -> SqlOutcome:
        """Run the tool loop for one question."""
        started = time.monotonic()
        log = logger.bind(request_id=request_id, user_oid=user.object_id)

        input_check = self._model.check_input(question)
        if input_check.intervened:
            GUARDRAIL_BLOCKS.labels(stage="sql_input").inc()
            return SqlOutcome(self._blocked(input_check.message, request_id), "blocked", 0, 0)

        session = _Session(username=user.username, access_token=self._token_exchanger.exchange(user_token))
        messages: list[dict[str, Any]] = [{"role": "user", "content": [{"text": question}]}]
        final_text = ""
        tool_calls = 0

        while True:
            response = self._model.converse(self._system_prompt, messages, TOOL_CONFIG)
            usage = response.get("usage", {})
            session.input_tokens += int(usage.get("inputTokens", 0))
            session.output_tokens += int(usage.get("outputTokens", 0))
            message = response["output"]["message"]
            messages.append(message)

            tool_uses = [block["toolUse"] for block in message["content"] if "toolUse" in block]
            if response.get("stopReason") != "tool_use" or not tool_uses:
                final_text = "".join(block.get("text", "") for block in message["content"])
                break

            tool_calls += len(tool_uses)
            if tool_calls > self._config.max_tool_calls:
                final_text = "I could not finish within the allowed number of steps. Please ask a narrower question."
                log.info("sql_agent_step_limit", tool_calls=tool_calls)
                break

            results = [self._run_tool(tool_use, session) for tool_use in tool_uses]
            messages.append({"role": "user", "content": results})

        output_check = self._model.check_text_output(final_text)
        if output_check.intervened:
            GUARDRAIL_BLOCKS.labels(stage="sql_output").inc()
            response_body = self._blocked(output_check.message, request_id)
            return SqlOutcome(response_body, "blocked", session.input_tokens, session.output_tokens)

        last = session.last_result
        log.info(
            "sql_answered",
            tool_calls=tool_calls,
            queries=len(session.queries),
            input_tokens=session.input_tokens,
            output_tokens=session.output_tokens,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        response_body = SqlAskResponse(
            answer=final_text,
            queries=session.queries,
            columns=last.columns if last else [],
            rows=last.rows if last else [],
            truncated=last.truncated if last else False,
            blocked=False,
            request_id=request_id,
        )
        return SqlOutcome(response_body, "answered", session.input_tokens, session.output_tokens)

    def _run_tool(self, tool_use: dict[str, Any], session: _Session) -> dict[str, Any]:
        """Execute one tool call and wrap its result (or error) for the model."""
        name = tool_use["name"]
        arguments = tool_use.get("input", {})
        try:
            payload = self._dispatch(name, arguments, session)
            status = "success"
        except (UnsafeSqlError, StarRocksQueryError) as error:
            payload = {"error": str(error)}
            status = "error"
        return {"toolResult": {"toolUseId": tool_use["toolUseId"], "content": [{"json": payload}], "status": status}}

    def _dispatch(self, name: str, arguments: dict[str, Any], session: _Session) -> dict[str, Any]:
        """Map a tool name to the statement it runs."""
        catalog = validate_identifier(self._config.catalog)
        if name == "list_databases":
            result = self._execute(session, f"SHOW DATABASES FROM {catalog}")
            return {"databases": [row[0] for row in result.rows]}
        if name == "list_tables":
            database = validate_identifier(str(arguments.get("database", "")))
            result = self._execute(session, f"SHOW TABLES FROM {catalog}.{database}")
            return {"tables": [row[0] for row in result.rows]}
        if name == "describe_table":
            database = validate_identifier(str(arguments.get("database", "")))
            table = validate_identifier(str(arguments.get("table", "")))
            result = self._execute(session, f"DESCRIBE {catalog}.{database}.{table}")
            return {"columns": [{"name": row[0], "type": row[1]} for row in result.rows]}
        if name == "run_query":
            sql = prepare_read_query(str(arguments.get("sql", "")), self._config.max_rows)
            result = self._execute(session, sql)
            session.queries.append(sql)
            session.last_result = result
            return {
                "columns": result.columns,
                "rows": result.rows[:ROWS_FOR_MODEL],
                "row_count": len(result.rows),
                "truncated": result.truncated or len(result.rows) > ROWS_FOR_MODEL,
            }
        raise UnsafeSqlError(f"Unknown tool: {name}")

    def _execute(self, session: _Session, statement: str) -> QueryResult:
        """Run a statement as the session's user."""
        return self._runner.execute(session.username, session.access_token, statement, self._config.max_rows)

    @staticmethod
    def _blocked(message: str, request_id: str) -> SqlAskResponse:
        """Response used when a guardrail intervenes."""
        return SqlAskResponse(
            answer=message or "I can't help with that request.",
            queries=[],
            columns=[],
            rows=[],
            truncated=False,
            blocked=True,
            request_id=request_id,
        )
