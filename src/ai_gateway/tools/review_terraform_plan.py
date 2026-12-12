"""CI tool: send a Terraform plan to the gateway for review and post the result on the merge request.

Runs inside the ai-gateway image in any repository's pipeline:

    terraform show -json plan.tfplan > plan.json
    python -m ai_gateway.tools.review_terraform_plan plan.json --fail-on critical

Authentication to the gateway uses an EntraID application token with the
Automation.Run app role, obtained either with GitLab workload identity federation
(no stored secret, preferred) or with a client secret.

Environment:
    AI_GATEWAY_URL           Gateway base URL
    ENTRA_TENANT_ID          Tenant id
    ENTRA_CLIENT_ID          Client id of the CI app registration
    ENTRA_GATEWAY_SCOPE      For example api://ai-gateway-test/.default
    ENTRA_FEDERATED_TOKEN    GitLab id_token (federation), or
    ENTRA_CLIENT_SECRET      client secret (fallback)
    GITLAB_REVIEW_TOKEN      Project access token with api scope, to post the comment
    CI_API_V4_URL, CI_PROJECT_ID, CI_MERGE_REQUEST_IID, CI_PROJECT_PATH  set by GitLab
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

RISK_ORDER = ["low", "medium", "high", "critical"]


def get_gateway_token(client: httpx.Client) -> str:
    """Obtain an application token for the gateway with the client credentials flow."""
    tenant_id = os.environ["ENTRA_TENANT_ID"]
    form = {
        "grant_type": "client_credentials",
        "client_id": os.environ["ENTRA_CLIENT_ID"],
        "scope": os.environ["ENTRA_GATEWAY_SCOPE"],
    }
    federated_token = os.environ.get("ENTRA_FEDERATED_TOKEN", "")
    if federated_token:
        form["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        form["client_assertion"] = federated_token
    else:
        form["client_secret"] = os.environ["ENTRA_CLIENT_SECRET"]

    response = client.post(f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token", data=form)
    payload: dict[str, Any] = response.json()
    if response.status_code != 200:
        raise RuntimeError(f"Token request failed: {payload.get('error_description', response.status_code)}")
    return str(payload["access_token"])


def request_review(client: httpx.Client, token: str, project: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Send the plan to the gateway and return the review."""
    response = client.post(
        f"{os.environ['AI_GATEWAY_URL'].rstrip('/')}/api/automation/terraform-plan-review",
        json={"project": project, "plan": plan},
        headers={"Authorization": f"Bearer {token}"},
        timeout=180,
    )
    response.raise_for_status()
    review: dict[str, Any] = response.json()
    return review


def post_merge_request_note(client: httpx.Client, markdown: str) -> None:
    """Post the review as a merge request comment; skipped outside merge request pipelines."""
    merge_request = os.environ.get("CI_MERGE_REQUEST_IID", "")
    if not merge_request:
        print("Not a merge request pipeline; the review is only printed.")
        return
    url = f"{os.environ['CI_API_V4_URL']}/projects/{os.environ['CI_PROJECT_ID']}/merge_requests/{merge_request}/notes"
    response = client.post(url, headers={"PRIVATE-TOKEN": os.environ["GITLAB_REVIEW_TOKEN"]}, json={"body": markdown})
    response.raise_for_status()


def main() -> int:
    """Run the review; exit 1 when the risk reaches --fail-on."""
    parser = argparse.ArgumentParser(description="Review a Terraform plan with the AI gateway.")
    parser.add_argument("plan_file", type=Path, help="Output of `terraform show -json <plan>`")
    parser.add_argument("--project", default=os.environ.get("CI_PROJECT_PATH", "local"))
    parser.add_argument("--fail-on", choices=RISK_ORDER, default=None, help="Fail the job at this risk or above")
    arguments = parser.parse_args()

    plan = json.loads(arguments.plan_file.read_text(encoding="utf-8"))
    with httpx.Client(timeout=30) as client:
        token = get_gateway_token(client)
        review = request_review(client, token, arguments.project, plan)
        print(review["markdown"])
        post_merge_request_note(client, review["markdown"])

    if arguments.fail_on and RISK_ORDER.index(review["risk"]) >= RISK_ORDER.index(arguments.fail_on):
        print(f"Risk {review['risk']} reaches --fail-on {arguments.fail_on}: a reviewer must approve explicitly.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
