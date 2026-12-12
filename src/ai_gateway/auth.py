"""Validation of Azure EntraID access tokens and the authorization rules built on them."""

from typing import Any

import jwt
from jwt import PyJWKClient

from ai_gateway.config import AuthConfig
from ai_gateway.models import User


class AuthenticationError(Exception):
    """Raised when a request has no valid EntraID access token."""


class AuthorizationError(Exception):
    """Raised when a valid token does not grant access to the requested operation."""


class EntraTokenValidator:
    """Validates EntraID access tokens issued for the gateway API app registration.

    Both v1 (sts.windows.net) and v2 (login.microsoftonline.com) issuers are accepted,
    because the token version depends on the app registration's
    accessTokenAcceptedVersion setting.

    Delegated (user) tokens carry an scp claim. Application tokens, obtained with the
    client credentials flow by CI jobs, carry no scp and authorize through app roles.
    """

    def __init__(self, config: AuthConfig, jwk_client: PyJWKClient | None = None) -> None:
        self._config = config
        self._issuers = [
            f"https://login.microsoftonline.com/{config.tenant_id}/v2.0",
            f"https://sts.windows.net/{config.tenant_id}/",
        ]
        jwks_url = f"https://login.microsoftonline.com/{config.tenant_id}/discovery/v2.0/keys"
        self._jwk_client = jwk_client or PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600)

    @property
    def required_scope(self) -> str:
        """The delegated scope a user token needs to use the assistant."""
        return self._config.required_scope

    def validate(self, token: str) -> User:
        """Verify the token and return the caller; authorization is checked separately."""
        claims = self._decode(token)
        object_id = claims.get("oid")
        if not object_id:
            raise AuthenticationError("Token has no oid claim")

        is_application = "scp" not in claims
        if is_application:
            username = str(claims.get("azp") or claims.get("appid") or object_id)
        else:
            username = str(claims.get("preferred_username") or claims.get("upn") or object_id)
        return User(
            object_id=str(object_id),
            username=username,
            roles=[str(role) for role in claims.get("roles", [])],
            scopes=str(claims.get("scp", "")).split(),
            is_application=is_application,
        )

    def _decode(self, token: str) -> dict[str, Any]:
        """Verify the signature, expiry, audience and issuer of the token."""
        try:
            signing_key = self._jwk_client.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self._config.api_audiences,
                options={"require": ["exp", "iat", "aud", "iss"]},
            )
        except jwt.PyJWTError as error:
            raise AuthenticationError(f"Invalid token: {error}") from error

        if claims["iss"] not in self._issuers:
            raise AuthenticationError("Token issuer is not the configured tenant")
        return claims


def require_user_scope(user: User, scope: str) -> None:
    """Allow only signed-in users whose token carries the scope (not application tokens)."""
    if user.is_application or scope not in user.scopes:
        raise AuthorizationError(f"A user token with the scope {scope} is required")


def require_app_role(user: User, role: str) -> None:
    """Allow callers (applications or users) that hold the app role."""
    if role not in user.roles:
        raise AuthorizationError(f"The app role {role} is required")


def bearer_token(authorization_header: str | None) -> str:
    """Extract the token from an 'Authorization: Bearer <token>' header."""
    if not authorization_header:
        raise AuthenticationError("Missing Authorization header")
    scheme, _, token = authorization_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthenticationError("Authorization header must be 'Bearer <token>'")
    return token.strip()
