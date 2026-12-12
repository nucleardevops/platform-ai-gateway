"""Review of Terraform plans for merge requests.

Risky changes are found by deterministic rules, so they are always reported. The
model only writes a readable summary on top. Attribute values are never sent to
the model: only resource addresses, types, actions and the names of changed
attributes, because plan values can contain secrets.
"""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from ai_gateway.aws.bedrock import ChatResult, GuardrailResult

RiskLevel = Literal["low", "medium", "high", "critical"]
RISK_ORDER: dict[RiskLevel, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# Resources whose destruction loses data or breaks access for others.
STATEFUL_TYPE_PREFIXES = (
    "aws_db_",
    "aws_rds_",
    "aws_s3_bucket",
    "aws_dynamodb_table",
    "aws_efs_",
    "aws_msk_",
    "aws_secretsmanager_secret",
    "aws_kms_key",
    "aws_eks_cluster",
    "aws_glue_catalog",
)
IAM_TYPE_PREFIXES = ("aws_iam_", "aws_s3_bucket_policy", "aws_kms_key_policy", "aws_lambda_permission")
NETWORK_TYPE_PREFIXES = ("aws_security_group", "aws_vpc_security_group", "aws_network_acl", "aws_route")

MAX_CHANGES_FOR_MODEL = 300

SUMMARY_PROMPT = """You review Terraform plans for the data platform team.
Write a short Markdown summary for the merge request reviewer:
1. One sentence on what the change does overall.
2. The most important changes, grouped by component.
3. Anything the reviewer should double-check, beyond the findings already listed.
Use only the change list you are given. Do not invent resources or values. Maximum 200 words."""


class TerraformReviewRequest(BaseModel):
    """Body of POST /api/automation/terraform-plan-review: `terraform show -json` output."""

    project: str = Field(min_length=1, max_length=200)
    plan: dict[str, Any]


class TerraformReviewResponse(BaseModel):
    """Markdown ready to post as a merge request comment."""

    risk: RiskLevel
    markdown: str
    findings: list[str]


@dataclass(frozen=True)
class ResourceChange:
    """One planned change, without attribute values."""

    address: str
    resource_type: str
    action: str
    changed_attributes: list[str]


@dataclass
class PlanAnalysis:
    """Result of the deterministic rules."""

    changes: list[ResourceChange] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    risk: RiskLevel = "low"

    def raise_risk(self, level: RiskLevel) -> None:
        """Keep the highest risk level seen."""
        if RISK_ORDER[level] > RISK_ORDER[self.risk]:
            self.risk = level


def _action_name(actions: list[str]) -> str:
    """Turn Terraform's action list into one word."""
    if actions in (["delete", "create"], ["create", "delete"]):
        return "replace"
    if actions == ["no-op"] or actions == ["read"]:
        return "none"
    return actions[0] if actions else "none"


def _changed_attributes(change: dict[str, Any]) -> list[str]:
    """Names of top-level attributes whose value changes (values themselves are not kept)."""
    before = change.get("before") or {}
    after = change.get("after") or {}
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    unknown = change.get("after_unknown") or {}
    names = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    if isinstance(unknown, dict):
        names |= {key for key, value in unknown.items() if value is True}
    return sorted(names)


def analyze_plan(plan: dict[str, Any]) -> PlanAnalysis:
    """Apply the risk rules to every resource change in the plan."""
    analysis = PlanAnalysis()
    for raw in plan.get("resource_changes", []):
        change = raw.get("change", {})
        action = _action_name(change.get("actions", []))
        if action == "none":
            continue
        resource_type = str(raw.get("type", ""))
        address = str(raw.get("address", ""))
        analysis.changes.append(ResourceChange(address, resource_type, action, _changed_attributes(change)))

        stateful = resource_type.startswith(STATEFUL_TYPE_PREFIXES)
        if action in ("delete", "replace") and stateful:
            analysis.findings.append(f"**{action.upper()} of stateful resource** `{address}`: possible data loss")
            analysis.raise_risk("critical")
        elif action in ("delete", "replace"):
            analysis.findings.append(f"{action.capitalize()} of `{address}`")
            analysis.raise_risk("high")

        if resource_type.startswith(IAM_TYPE_PREFIXES):
            analysis.findings.append(f"IAM / access policy change ({action}): `{address}`")
            analysis.raise_risk("high")
        elif resource_type.startswith(NETWORK_TYPE_PREFIXES):
            analysis.findings.append(f"Network access change ({action}): `{address}`")
            analysis.raise_risk("medium")

        if action == "update":
            analysis.raise_risk("medium")
    return analysis


class ReviewModel(Protocol):
    """The Bedrock operations the reviewer needs."""

    def chat(self, system_prompt: str, user_message: str, max_tokens: int | None = None) -> ChatResult: ...

    def check_text_output(self, text: str) -> GuardrailResult: ...


@dataclass(frozen=True)
class ReviewOutcome:
    """The response plus token usage."""

    response: TerraformReviewResponse
    input_tokens: int
    output_tokens: int


class TerraformPlanReviewer:
    """Builds the merge request comment for a Terraform plan."""

    def __init__(self, model: ReviewModel) -> None:
        self._model = model

    def review(self, request: TerraformReviewRequest) -> ReviewOutcome:
        """Analyse the plan and return the comment."""
        analysis = analyze_plan(request.plan)
        if not analysis.changes:
            markdown = f"### Terraform plan review: `{request.project}`\n\nNo changes."
            return ReviewOutcome(TerraformReviewResponse(risk="low", markdown=markdown, findings=[]), 0, 0)

        change_lines = [
            f"- {change.action} {change.address} ({change.resource_type})"
            + (f" attributes: {', '.join(change.changed_attributes[:15])}" if change.changed_attributes else "")
            for change in analysis.changes[:MAX_CHANGES_FOR_MODEL]
        ]
        chat = self._model.chat(SUMMARY_PROMPT, "Planned changes:\n" + "\n".join(change_lines), max_tokens=600)
        summary = chat.text.strip()
        if self._model.check_text_output(summary).intervened:
            summary = "_The automatic summary was withheld by the guardrail. See the findings and the full plan._"

        markdown = self._render(request.project, analysis, summary)
        response = TerraformReviewResponse(risk=analysis.risk, markdown=markdown, findings=analysis.findings)
        return ReviewOutcome(response, chat.input_tokens, chat.output_tokens)

    @staticmethod
    def _render(project: str, analysis: PlanAnalysis, summary: str) -> str:
        """Assemble the comment: counts, rule findings, then the model summary."""
        counts: dict[str, int] = {}
        for change in analysis.changes:
            counts[change.action] = counts.get(change.action, 0) + 1
        count_text = ", ".join(f"{count} to {action}" for action, count in sorted(counts.items()))

        lines = [
            f"### Terraform plan review: `{project}`",
            "",
            f"**Risk: {analysis.risk.upper()}** ({count_text})",
            "",
        ]
        if analysis.findings:
            lines.append("#### Findings (rule-based)")
            lines.extend(f"- {finding}" for finding in analysis.findings)
            lines.append("")
        lines.append("#### Summary (AI-generated, verify against the plan)")
        lines.append(summary)
        return "\n".join(lines)
