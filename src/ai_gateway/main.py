"""FastAPI application: assistant, SQL agent, automations, MCP, health checks and the web UI."""

import contextlib
import hmac
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from prometheus_client import start_http_server

from ai_gateway.assistant import Assistant
from ai_gateway.auth import (
    AuthenticationError,
    AuthorizationError,
    EntraTokenValidator,
    bearer_token,
    require_app_role,
    require_user_scope,
)
from ai_gateway.automation.alerts import AlertSummarizer, DatadogAlert, TeamsNotifier
from ai_gateway.automation.secrets import AutomationSecrets
from ai_gateway.automation.terraform_review import (
    TerraformPlanReviewer,
    TerraformReviewRequest,
    TerraformReviewResponse,
)
from ai_gateway.aws.bedrock import BedrockClient
from ai_gateway.config import GatewayConfig
from ai_gateway.database import Database
from ai_gateway.logging_config import get_logger, set_logger
from ai_gateway.mcp_server import McpAuthMiddleware, build_mcp_server
from ai_gateway.metrics import AUTOMATION_RUNS, FEEDBACK, REQUEST_DURATION, REQUESTS
from ai_gateway.models import AskRequest, AskResponse, FeedbackRequest, User
from ai_gateway.rate_limit import RateLimiter
from ai_gateway.retriever import HybridRetriever
from ai_gateway.sql_agent.agent import SqlAgent, SqlAskRequest, SqlAskResponse
from ai_gateway.sql_agent.obo import OnBehalfOfClient, TokenExchangeError
from ai_gateway.sql_agent.starrocks import StarRocksClient
from ai_gateway.usage import UsageStore
from ai_gateway.vector_store import VectorStore

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
LOCAL_USER = User(object_id="local-developer", username="local-developer", roles=[], scopes=["Assistant.Ask"])

# The UI only loads its own script and talks to its own API and the EntraID endpoints.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self' https://login.microsoftonline.com; frame-ancestors 'none'; base-uri 'none'"
)
THROTTLING_ERROR_CODES = {"ThrottlingException", "ServiceQuotaExceededException", "TooManyRequestsException"}
WEBHOOK_TOKEN_HEADER = "X-AI-Gateway-Token"  # noqa: S105 - a header name, not a secret


@dataclass(frozen=True)
class Services:
    """Everything the HTTP layer calls. Optional features are None when disabled."""

    assistant: Assistant
    retriever: HybridRetriever
    store: VectorStore
    usage: UsageStore
    rate_limiter: RateLimiter
    validator: EntraTokenValidator | None
    sql_agent: SqlAgent | None
    plan_reviewer: TerraformPlanReviewer
    alert_summarizer: AlertSummarizer | None
    datadog_webhook_token: str
    mcp_server: MCPServer | None


def create_app(config: GatewayConfig, services: Services) -> FastAPI:
    """Build the FastAPI application from its collaborators.

    The validator is None only when authentication is disabled for local development.
    """
    mcp_app = None
    if services.mcp_server is not None:
        # DNS-rebinding protection is for servers on localhost; this one sits behind the ALB
        # and every request must carry a valid EntraID token.
        mcp_app = services.mcp_server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if services.mcp_server is None:
            yield
            return
        async with services.mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Data platform AI gateway", docs_url=None, redoc_url=None, lifespan=lifespan)
    rate_limiter = services.rate_limiter
    validator = services.validator

    def caller(authorization: Annotated[str | None, Header()] = None) -> User:
        """Return the authenticated caller (user or application) or raise 401."""
        if validator is None:
            return LOCAL_USER
        try:
            return validator.validate(bearer_token(authorization))
        except AuthenticationError as error:
            logger.info("auth_rejected", reason=str(error))
            raise HTTPException(status_code=401, detail="Invalid or missing access token") from error

    def signed_in_user(user: Annotated[User, Depends(caller)]) -> User:
        """Require a user token with the assistant scope (applications are refused)."""
        if validator is None:
            return user
        try:
            require_user_scope(user, validator.required_scope)
        except AuthorizationError as error:
            logger.info("auth_forbidden", reason=str(error))
            raise HTTPException(status_code=403, detail="Token does not grant access to the assistant") from error
        return user

    def automation_caller(user: Annotated[User, Depends(caller)]) -> User:
        """Require the automation app role (CI jobs use application tokens)."""
        if validator is None:
            return user
        try:
            require_app_role(user, config.automation.automation_role)
        except AuthorizationError as error:
            raise HTTPException(status_code=403, detail="The automation app role is required") from error
        return user

    def enforce_limits(user: User, endpoint: str) -> None:
        """Apply the per-minute rate limit and the daily token budgets."""
        if not rate_limiter.allow(user.object_id):
            REQUESTS.labels(endpoint=endpoint, outcome="rate_limited").inc()
            raise HTTPException(status_code=429, detail="Too many requests, please wait a minute")
        budget = services.usage.check_budget(user.object_id)
        if not budget.allowed:
            REQUESTS.labels(endpoint=endpoint, outcome="over_budget").inc()
            raise HTTPException(status_code=429, detail=budget.reason)

    def call_model[T](endpoint: str, request_id: str, action: Callable[[], T]) -> T:
        """Run a model call and translate Bedrock errors into HTTP errors."""
        try:
            return action()
        except ClientError as error:
            error_code = error.response.get("Error", {}).get("Code", "")
            logger.error("bedrock_error", request_id=request_id, error_code=error_code, error=str(error))
            REQUESTS.labels(endpoint=endpoint, outcome="error").inc()
            if error_code in THROTTLING_ERROR_CODES:
                raise HTTPException(status_code=503, detail="The assistant is busy, please retry") from error
            raise HTTPException(status_code=502, detail="The model service returned an error") from error
        except BotoCoreError as error:
            logger.error("bedrock_unreachable", request_id=request_id, error=str(error))
            REQUESTS.labels(endpoint=endpoint, outcome="error").inc()
            raise HTTPException(status_code=502, detail="The model service is unreachable") from error

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Add security headers to every response."""
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe: the process is up."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        """Readiness probe: the database is reachable."""
        try:
            services.store.check_connection()
        except Exception as error:  # Any failure means not ready; the reason is logged.
            logger.warning("readiness_failed", error=str(error))
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return JSONResponse(content={"status": "ready"})

    @app.get("/config")
    def ui_config() -> dict[str, str | bool]:
        """Public settings the web UI needs."""
        return {
            "authDisabled": config.auth.disabled,
            "tenantId": config.auth.tenant_id,
            "clientId": config.auth.ui_client_id,
            "apiScope": config.auth.api_scope,
            "sqlEnabled": services.sql_agent is not None,
        }

    @app.post("/api/ask", response_model=AskResponse)
    def ask(body: AskRequest, user: Annotated[User, Depends(signed_in_user)]) -> AskResponse:
        """Answer a platform documentation question for the signed-in user."""
        enforce_limits(user, "ask")
        request_id = str(uuid.uuid4())
        started = time.monotonic()
        outcome = call_model(
            "ask", request_id, lambda: services.assistant.answer(body.question, user, request_id, body.history)
        )
        services.usage.record(user.object_id, outcome.input_tokens, outcome.output_tokens)
        REQUESTS.labels(endpoint="ask", outcome=outcome.outcome).inc()
        REQUEST_DURATION.labels(endpoint="ask").observe(time.monotonic() - started)
        return outcome.response

    @app.post("/api/feedback", status_code=204)
    def feedback(body: FeedbackRequest, user: Annotated[User, Depends(signed_in_user)]) -> Response:
        """Store a thumbs up or down for one answer."""
        services.usage.save_feedback(body.request_id, user.object_id, body.rating, body.comment)
        FEEDBACK.labels(rating="up" if body.rating > 0 else "down").inc()
        return Response(status_code=204)

    @app.post("/api/sql/ask", response_model=SqlAskResponse)
    def sql_ask(
        body: SqlAskRequest,
        user: Annotated[User, Depends(signed_in_user)],
        authorization: Annotated[str | None, Header()] = None,
    ) -> SqlAskResponse:
        """Answer a data question by querying StarRocks as the signed-in user."""
        agent = services.sql_agent
        if agent is None:
            raise HTTPException(status_code=404, detail="The SQL assistant is not enabled")
        enforce_limits(user, "sql")
        request_id = str(uuid.uuid4())
        started = time.monotonic()
        try:
            user_token = bearer_token(authorization)
        except AuthenticationError as error:
            # Only reachable with authentication disabled: OBO needs a real user token.
            raise HTTPException(status_code=401, detail="The SQL assistant needs a signed-in user") from error
        try:
            outcome = call_model("sql", request_id, lambda: agent.answer(body.question, user, user_token, request_id))
        except TokenExchangeError as error:
            logger.warning("obo_exchange_failed", request_id=request_id, error=str(error))
            REQUESTS.labels(endpoint="sql", outcome="error").inc()
            raise HTTPException(status_code=403, detail="Could not obtain StarRocks access for your account") from error
        services.usage.record(user.object_id, outcome.input_tokens, outcome.output_tokens)
        REQUESTS.labels(endpoint="sql", outcome=outcome.outcome).inc()
        REQUEST_DURATION.labels(endpoint="sql").observe(time.monotonic() - started)
        return outcome.response

    @app.post("/api/automation/terraform-plan-review", response_model=TerraformReviewResponse)
    def terraform_plan_review(
        body: TerraformReviewRequest, caller_user: Annotated[User, Depends(automation_caller)]
    ) -> TerraformReviewResponse:
        """Review a Terraform plan for a merge request (called by CI with an application token)."""
        request_id = str(uuid.uuid4())
        outcome = call_model("terraform_review", request_id, lambda: services.plan_reviewer.review(body))
        services.usage.record(caller_user.object_id, outcome.input_tokens, outcome.output_tokens)
        AUTOMATION_RUNS.labels(automation="terraform_review", outcome=outcome.response.risk).inc()
        logger.info("terraform_plan_reviewed", project=body.project, risk=outcome.response.risk)
        return outcome.response

    @app.post("/api/automation/datadog-alert", status_code=202)
    def datadog_alert(
        alert: DatadogAlert,
        background_tasks: BackgroundTasks,
        x_ai_gateway_token: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        """Accept a Datadog webhook; the summary is posted to Teams in the background."""
        summarizer = services.alert_summarizer
        if summarizer is None:
            raise HTTPException(status_code=404, detail="Alert automation is not enabled")
        expected = services.datadog_webhook_token.encode()
        received = (x_ai_gateway_token or "").encode()
        if not expected or not hmac.compare_digest(expected, received):
            raise HTTPException(status_code=401, detail=f"Missing or wrong {WEBHOOK_TOKEN_HEADER} header")
        background_tasks.add_task(summarizer.handle, alert)
        return {"status": "accepted"}

    @app.get("/")
    def index() -> FileResponse:
        """Serve the chat UI."""
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    if mcp_app is not None:
        app.mount("/mcp", McpAuthMiddleware(mcp_app, validator, LOCAL_USER))
    return app


def build_services(config: GatewayConfig) -> Services:
    """Create all collaborators from the configuration."""
    database = Database(config.database)
    store = VectorStore(database)
    bedrock = BedrockClient(config.bedrock)
    retriever = HybridRetriever(bedrock, store, config.retrieval)
    assistant = Assistant(bedrock, retriever)

    validator: EntraTokenValidator | None = None
    if not config.auth.disabled:
        validator = EntraTokenValidator(config.auth)

    sql_agent: SqlAgent | None = None
    if config.sql_agent.enabled:
        token_exchanger = OnBehalfOfClient.from_secret(
            config.auth.tenant_id,
            config.sql_agent.starrocks_scope,
            config.sql_agent.obo_secret_arn,
            config.bedrock.aws_region,
        )
        sql_agent = SqlAgent(bedrock, StarRocksClient(config.sql_agent), token_exchanger, config.sql_agent)

    alert_summarizer: AlertSummarizer | None = None
    webhook_token = ""
    if config.automation.enabled:
        secrets = AutomationSecrets.load(config.automation.secret_arn, config.bedrock.aws_region)
        webhook_token = secrets.datadog_webhook_token
        notifier = TeamsNotifier(secrets.teams_webhook_url)
        alert_summarizer = AlertSummarizer(bedrock, retriever, notifier, config.automation.alert_read_roles)

    usage = UsageStore(database, config.limits)
    rate_limiter = RateLimiter(config.limits.requests_per_minute)
    mcp_server = build_mcp_server(assistant, retriever, usage, rate_limiter) if config.mcp_enabled else None
    return Services(
        assistant=assistant,
        retriever=retriever,
        store=store,
        usage=usage,
        rate_limiter=rate_limiter,
        validator=validator,
        sql_agent=sql_agent,
        plan_reviewer=TerraformPlanReviewer(bedrock),
        alert_summarizer=alert_summarizer,
        datadog_webhook_token=webhook_token,
        mcp_server=mcp_server,
    )


def build_app() -> FastAPI:
    """Create the application from environment variables (used by uvicorn)."""
    set_logger()
    config = GatewayConfig.from_env()
    if config.auth.disabled:
        logger.warning("auth_disabled_local_only")

    services = build_services(config)
    # Metrics are served on their own port so they are not reachable through the ingress.
    start_http_server(config.metrics_port)
    logger.info(
        "gateway_starting",
        environment=config.environment,
        chat_model=config.bedrock.chat_model_id,
        guardrail_enabled=config.bedrock.guardrail_enabled,
        rerank_enabled=bool(config.bedrock.rerank_model_id),
        sql_agent_enabled=config.sql_agent.enabled,
        automations_enabled=config.automation.enabled,
        mcp_enabled=config.mcp_enabled,
    )
    return create_app(config, services)
