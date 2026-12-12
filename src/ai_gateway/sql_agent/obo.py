"""EntraID On-Behalf-Of token exchange.

The gateway receives the user's token for the gateway API. To query StarRocks as
that user, it exchanges it for a token for the StarRocks app registration; the
StarRocks MySQL proxy accepts that token as the MySQL password and applies the
user's StarRocks roles from its roles claim.
"""

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any

import boto3
import httpx

# Tokens are reused until shortly before they expire.
EXPIRY_MARGIN_SECONDS = 120


class TokenExchangeError(Exception):
    """Raised when EntraID refuses the On-Behalf-Of exchange."""


@dataclass(frozen=True)
class _CachedToken:
    access_token: str
    expires_at: float


class OnBehalfOfClient:
    """Exchanges user tokens for StarRocks tokens and caches the results per user token."""

    def __init__(
        self,
        tenant_id: str,
        target_scope: str,
        client_id: str,
        client_secret: str,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
        self._target_scope = target_scope
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http_client or httpx.Client(timeout=15)
        self._cache: dict[str, _CachedToken] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_secret(cls, tenant_id: str, target_scope: str, secret_arn: str, aws_region: str) -> "OnBehalfOfClient":
        """Create the client with the gateway API app's credentials from Secrets Manager.

        The secret is JSON: {"client_id": "...", "client_secret": "..."}.
        """
        secrets = boto3.client("secretsmanager", region_name=aws_region)
        secret = json.loads(secrets.get_secret_value(SecretId=secret_arn)["SecretString"])
        return cls(tenant_id, target_scope, secret["client_id"], secret["client_secret"])

    def exchange(self, user_token: str) -> str:
        """Return a StarRocks access token for the user behind user_token."""
        cache_key = hashlib.sha256(user_token.encode()).hexdigest()
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and cached.expires_at > now:
                return cached.access_token

        response = self._http.post(
            self._token_url,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "assertion": user_token,
                "scope": self._target_scope,
                "requested_token_use": "on_behalf_of",
            },
        )
        payload: dict[str, Any] = response.json()
        if response.status_code != 200:
            raise TokenExchangeError(payload.get("error_description", f"HTTP {response.status_code}"))

        token = _CachedToken(
            access_token=str(payload["access_token"]),
            expires_at=now + int(payload.get("expires_in", 3600)) - EXPIRY_MARGIN_SECONDS,
        )
        with self._lock:
            self._remove_expired(now)
            self._cache[cache_key] = token
        return token.access_token

    def _remove_expired(self, now: float) -> None:
        """Drop expired entries so the cache does not grow without bound."""
        expired = [key for key, value in self._cache.items() if value.expires_at <= now]
        for key in expired:
            del self._cache[key]
