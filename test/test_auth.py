"""Tests for EntraID token validation."""

import pytest

from ai_gateway.auth import (
    AuthenticationError,
    AuthorizationError,
    EntraTokenValidator,
    bearer_token,
    require_app_role,
    require_user_scope,
)
from ai_gateway.config import AuthConfig
from utils.fakes import API_AUDIENCE, TENANT_ID, TokenFactory

AUTH_CONFIG = AuthConfig(
    tenant_id=TENANT_ID,
    api_audiences=[API_AUDIENCE],
    required_scope="Assistant.Ask",
    ui_client_id="ui-client",
    api_scope=f"{API_AUDIENCE}/Assistant.Ask",
    disabled=False,
)


@pytest.fixture
def tokens() -> TokenFactory:
    return TokenFactory()


@pytest.fixture
def validator(tokens: TokenFactory) -> EntraTokenValidator:
    return EntraTokenValidator(AUTH_CONFIG, jwk_client=tokens.jwk_client)  # type: ignore[arg-type]


def test_valid_token_returns_user_with_roles(tokens: TokenFactory, validator: EntraTokenValidator) -> None:
    user = validator.validate(tokens.token(roles=["Platform.Engineer"]))
    assert user.username == "jane.doe@example.com"
    assert user.roles == ["Platform.Engineer"]
    assert user.readable_roles() == ["all", "Platform.Engineer"]


def test_v1_issuer_is_accepted(tokens: TokenFactory, validator: EntraTokenValidator) -> None:
    token = tokens.token(issuer=f"https://sts.windows.net/{TENANT_ID}/")
    assert validator.validate(token).object_id


@pytest.mark.parametrize(
    "token_arguments",
    [
        {"audience": "api://some-other-api"},
        {"issuer": "https://login.microsoftonline.com/other-tenant/v2.0"},
        {"expires_in": -120},
        {"include_oid": False},
    ],
)
def test_invalid_tokens_are_rejected(tokens: TokenFactory, validator: EntraTokenValidator, token_arguments) -> None:
    with pytest.raises(AuthenticationError):
        validator.validate(tokens.token(**token_arguments))


def test_token_signed_by_another_key_is_rejected(validator: EntraTokenValidator) -> None:
    other_tokens = TokenFactory()
    with pytest.raises(AuthenticationError):
        validator.validate(other_tokens.token())


def test_missing_scope_is_forbidden(tokens: TokenFactory, validator: EntraTokenValidator) -> None:
    user = validator.validate(tokens.token(scope="User.Read"))
    with pytest.raises(AuthorizationError):
        require_user_scope(user, "Assistant.Ask")


def test_application_token_is_recognised_and_authorised_by_app_role(
    tokens: TokenFactory, validator: EntraTokenValidator
) -> None:
    app = validator.validate(tokens.token(scope=None, roles=["Automation.Run"]))

    assert app.is_application is True
    assert app.username == "ci-pipeline-client-id"
    require_app_role(app, "Automation.Run")
    with pytest.raises(AuthorizationError):
        require_user_scope(app, "Assistant.Ask")
    with pytest.raises(AuthorizationError):
        require_app_role(app, "Automation.Other")


@pytest.mark.parametrize("header", [None, "", "Basic abc", "Bearer "])
def test_bearer_token_rejects_bad_headers(header: str | None) -> None:
    with pytest.raises(AuthenticationError):
        bearer_token(header)


def test_auth_cannot_be_disabled_outside_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_DISABLED", "true")
    with pytest.raises(EnvironmentError):
        AuthConfig.from_env("test")
