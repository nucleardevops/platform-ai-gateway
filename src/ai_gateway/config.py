"""Configuration for the AI gateway, read from environment variables."""

import os
from dataclasses import dataclass
from typing import Self

from ai_gateway.database import DatabaseConfig

LOCAL_ENVIRONMENT = "local"


def _required(name: str) -> str:
    """Return a required environment variable or raise if it is missing or empty."""
    value = os.environ.get(name, "")
    if not value:
        raise EnvironmentError(f"Missing required environment variable: {name}")
    return value


def _flag(name: str, default: str = "false") -> bool:
    """Read a true/false environment variable."""
    return os.environ.get(name, default).lower() == "true"


def _split_list(value: str) -> list[str]:
    """Split a comma-separated environment value into a list of non-empty items."""
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class BedrockConfig:
    """Amazon Bedrock models and guardrail used by the gateway."""

    aws_region: str
    chat_model_id: str
    embedding_model_id: str
    embedding_dimensions: int
    rerank_model_id: str
    guardrail_id: str
    guardrail_version: str
    max_answer_tokens: int

    @property
    def guardrail_enabled(self) -> bool:
        """Return True when a Bedrock guardrail is configured."""
        return bool(self.guardrail_id)

    @classmethod
    def from_env(cls) -> Self:
        """Create the Bedrock configuration from environment variables."""
        return cls(
            aws_region=_required("AWS_REGION"),
            chat_model_id=_required("BEDROCK_CHAT_MODEL_ID"),
            embedding_model_id=os.environ.get("BEDROCK_EMBEDDING_MODEL_ID", "amazon.titan-embed-text-v2:0"),
            embedding_dimensions=int(os.environ.get("EMBEDDING_DIMENSIONS", "1024")),
            rerank_model_id=os.environ.get("BEDROCK_RERANK_MODEL_ID", ""),
            guardrail_id=os.environ.get("BEDROCK_GUARDRAIL_ID", ""),
            guardrail_version=os.environ.get("BEDROCK_GUARDRAIL_VERSION", "DRAFT"),
            max_answer_tokens=int(os.environ.get("MAX_ANSWER_TOKENS", "1024")),
        )


@dataclass(frozen=True)
class AuthConfig:
    """Azure EntraID settings used to validate access tokens and configure the web UI."""

    tenant_id: str
    api_audiences: list[str]
    required_scope: str
    ui_client_id: str
    api_scope: str
    disabled: bool

    @classmethod
    def from_env(cls, environment: str) -> Self:
        """Create the auth configuration from environment variables.

        AUTH_DISABLED is only accepted in the local environment, so a misconfigured
        deployment can never run without authentication.
        """
        disabled = _flag("AUTH_DISABLED")
        if disabled and environment != LOCAL_ENVIRONMENT:
            raise EnvironmentError("AUTH_DISABLED=true is only allowed when ENVIRONMENT=local")
        if disabled:
            return cls(tenant_id="", api_audiences=[], required_scope="", ui_client_id="", api_scope="", disabled=True)
        return cls(
            tenant_id=_required("ENTRA_TENANT_ID"),
            api_audiences=_split_list(_required("ENTRA_API_AUDIENCES")),
            required_scope=os.environ.get("ENTRA_REQUIRED_SCOPE", "Assistant.Ask"),
            ui_client_id=_required("ENTRA_UI_CLIENT_ID"),
            api_scope=_required("ENTRA_API_SCOPE"),
            disabled=False,
        )


@dataclass(frozen=True)
class RetrievalConfig:
    """Settings for hybrid search and reranking."""

    top_k: int
    candidates: int
    min_similarity: float

    @classmethod
    def from_env(cls) -> Self:
        """Create the retrieval configuration from environment variables."""
        return cls(
            top_k=int(os.environ.get("RETRIEVAL_TOP_K", "6")),
            candidates=int(os.environ.get("RETRIEVAL_CANDIDATES", "20")),
            min_similarity=float(os.environ.get("RETRIEVAL_MIN_SIMILARITY", "0.35")),
        )


@dataclass(frozen=True)
class LimitsConfig:
    """Per-user request rate and daily token budgets that protect cost."""

    requests_per_minute: int
    user_daily_tokens: int
    global_daily_tokens: int

    @classmethod
    def from_env(cls) -> Self:
        """Create the limits configuration from environment variables."""
        return cls(
            requests_per_minute=int(os.environ.get("REQUESTS_PER_MINUTE_PER_USER", "20")),
            user_daily_tokens=int(os.environ.get("USER_DAILY_TOKEN_BUDGET", "200000")),
            global_daily_tokens=int(os.environ.get("GLOBAL_DAILY_TOKEN_BUDGET", "5000000")),
        )


@dataclass(frozen=True)
class SqlAgentConfig:
    """Text-to-SQL agent on StarRocks, reached through the EntraID-aware MySQL proxy.

    The gateway exchanges the caller's token for a StarRocks-app token (On-Behalf-Of),
    so queries run with the caller's own StarRocks roles.
    """

    enabled: bool
    proxy_host: str
    proxy_port: int
    proxy_ca_file: str
    catalog: str
    starrocks_scope: str
    obo_secret_arn: str
    max_rows: int
    max_tool_calls: int
    query_timeout_seconds: int

    @classmethod
    def from_env(cls) -> Self:
        """Create the SQL agent configuration; only validated when the agent is enabled."""
        enabled = _flag("SQL_AGENT_ENABLED")
        return cls(
            enabled=enabled,
            proxy_host=_required("STARROCKS_PROXY_HOST") if enabled else "",
            proxy_port=int(os.environ.get("STARROCKS_PROXY_PORT", "9030")),
            proxy_ca_file=os.environ.get("STARROCKS_PROXY_CA_FILE", ""),
            catalog=os.environ.get("STARROCKS_CATALOG", "iceberg_glue_catalog"),
            starrocks_scope=_required("STARROCKS_API_SCOPE") if enabled else "",
            obo_secret_arn=_required("ENTRA_OBO_SECRET_ARN") if enabled else "",
            max_rows=int(os.environ.get("SQL_MAX_ROWS", "200")),
            max_tool_calls=int(os.environ.get("SQL_MAX_TOOL_CALLS", "8")),
            query_timeout_seconds=int(os.environ.get("SQL_QUERY_TIMEOUT_SECONDS", "60")),
        )


@dataclass(frozen=True)
class AutomationConfig:
    """Automations: Terraform plan review (called by CI) and Datadog alert summaries to Teams."""

    secret_arn: str
    automation_role: str
    alert_read_roles: list[str]

    @property
    def enabled(self) -> bool:
        """Automations need the secret holding the webhook token and the Teams URL."""
        return bool(self.secret_arn)

    @classmethod
    def from_env(cls) -> Self:
        """Create the automation configuration from environment variables."""
        return cls(
            secret_arn=os.environ.get("AUTOMATION_SECRET_ARN", ""),
            automation_role=os.environ.get("AUTOMATION_APP_ROLE", "Automation.Run"),
            # Alert summaries may use platform-team runbooks that normal users cannot read.
            alert_read_roles=_split_list(os.environ.get("ALERT_RUNBOOK_ROLES", "all,Platform.Engineer")),
        )


@dataclass(frozen=True)
class GatewayConfig:
    """Complete configuration of the AI gateway service."""

    environment: str
    bedrock: BedrockConfig
    auth: AuthConfig
    retrieval: RetrievalConfig
    database: DatabaseConfig
    limits: LimitsConfig
    sql_agent: SqlAgentConfig
    automation: AutomationConfig
    mcp_enabled: bool
    metrics_port: int

    @classmethod
    def from_env(cls) -> Self:
        """Create the gateway configuration from environment variables."""
        environment = _required("ENVIRONMENT")
        return cls(
            environment=environment,
            bedrock=BedrockConfig.from_env(),
            auth=AuthConfig.from_env(environment),
            retrieval=RetrievalConfig.from_env(),
            database=DatabaseConfig.from_env(),
            limits=LimitsConfig.from_env(),
            sql_agent=SqlAgentConfig.from_env(),
            automation=AutomationConfig.from_env(),
            mcp_enabled=_flag("MCP_ENABLED", "true"),
            metrics_port=int(os.environ.get("METRICS_PORT", "9090")),
        )
