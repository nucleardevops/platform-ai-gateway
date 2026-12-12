"""Secrets used by the automations, read once from AWS Secrets Manager."""

import json
from dataclasses import dataclass
from typing import Self

import boto3


@dataclass(frozen=True)
class AutomationSecrets:
    """Shared token Datadog sends with each webhook, and the Teams incoming-webhook URL.

    The secret is JSON: {"datadog_webhook_token": "...", "teams_webhook_url": "https://..."}.
    """

    datadog_webhook_token: str
    teams_webhook_url: str

    @classmethod
    def load(cls, secret_arn: str, aws_region: str) -> Self:
        """Read and parse the automation secret."""
        client = boto3.client("secretsmanager", region_name=aws_region)
        secret = json.loads(client.get_secret_value(SecretId=secret_arn)["SecretString"])
        return cls(
            datadog_webhook_token=secret["datadog_webhook_token"],
            teams_webhook_url=secret["teams_webhook_url"],
        )
