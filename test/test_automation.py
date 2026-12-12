"""Tests for the Terraform plan review and the Datadog alert summary."""

import httpx

from ai_gateway.automation.alerts import AlertSummarizer, DatadogAlert, TeamsNotifier
from ai_gateway.automation.terraform_review import TerraformPlanReviewer, TerraformReviewRequest, analyze_plan
from ai_gateway.models import Chunk, SearchResult
from utils.fakes import FakeBedrock


def change(address: str, resource_type: str, actions: list[str], before=None, after=None) -> dict:
    return {
        "address": address,
        "type": resource_type,
        "change": {"actions": actions, "before": before, "after": after, "after_unknown": {}},
    }


def test_plan_analysis_flags_risky_changes() -> None:
    plan = {
        "resource_changes": [
            change("aws_s3_bucket.docs", "aws_s3_bucket", ["delete"]),
            change("aws_iam_role_policy.api", "aws_iam_role_policy", ["update"], {"policy": "a"}, {"policy": "b"}),
            change("aws_security_group.db", "aws_security_group", ["create"]),
            change("helm_release.x", "helm_release", ["delete", "create"]),
            change("aws_ssm_parameter.p", "aws_ssm_parameter", ["no-op"]),
        ]
    }
    analysis = analyze_plan(plan)

    assert analysis.risk == "critical"
    assert len(analysis.changes) == 4
    findings = "\n".join(analysis.findings)
    assert "DELETE of stateful resource** `aws_s3_bucket.docs`" in findings
    assert "IAM / access policy change (update): `aws_iam_role_policy.api`" in findings
    assert "Network access change (create)" in findings
    assert "Replace of `helm_release.x`" in findings
    assert analysis.changes[1].changed_attributes == ["policy"]


def test_review_never_sends_attribute_values_to_the_model() -> None:
    model = FakeBedrock(answer="Adds a password parameter.")
    plan = {
        "resource_changes": [
            change("aws_db_instance.x", "aws_db_instance", ["update"], {"password": "old"}, {"password": "S3cr3t!"})
        ]
    }
    outcome = TerraformPlanReviewer(model).review(TerraformReviewRequest(project="p", plan=plan))

    prompt = model.chat_calls[0][1]
    assert "S3cr3t!" not in prompt and "old" not in prompt
    assert "attributes: password" in prompt
    assert outcome.response.risk == "medium"
    assert "Adds a password parameter." in outcome.response.markdown


def test_empty_plan_skips_the_model() -> None:
    model = FakeBedrock()
    outcome = TerraformPlanReviewer(model).review(TerraformReviewRequest(project="p", plan={"resource_changes": []}))
    assert "No changes." in outcome.response.markdown
    assert model.chat_calls == []


class Runbooks:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def retrieve(self, query: str, readable_roles: list[str]) -> list[SearchResult]:
        self.calls.append(readable_roles)
        chunk = Chunk("git:rb.md", "git", "Disk pressure runbook", "https://gitlab/rb.md", "", 0, "Steps", "h", ["x"])
        return [SearchResult(chunk=chunk, similarity=0.8)]


def notifier(posts: list[dict], status: int = 202) -> TeamsNotifier:
    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(request.read().decode())
        return httpx.Response(status)

    return TeamsNotifier("https://teams/webhook", httpx.Client(transport=httpx.MockTransport(handler)))


def test_alert_summary_uses_runbooks_with_configured_roles() -> None:
    posts: list[dict] = []
    runbooks = Runbooks()
    summarizer = AlertSummarizer(FakeBedrock(answer="Check disk [1]."), runbooks, notifier(posts), ["all", "Ops"])

    summarizer.handle(DatadogAlert(title="Disk 95%", message="node-1", transition="Triggered", link="https://dd/1"))

    assert runbooks.calls == [["all", "Ops"]]
    assert "Check disk [1]." in posts[0]
    assert "Disk pressure runbook" in posts[0]


def test_recovery_is_posted_without_a_model_call() -> None:
    posts: list[dict] = []
    model = FakeBedrock()
    AlertSummarizer(model, Runbooks(), notifier(posts), ["all"]).handle(
        DatadogAlert(title="Disk 95%", transition="Recovered")
    )
    assert model.chat_calls == []
    assert "Recovered: Disk 95%" in posts[0]


def test_teams_failure_is_logged_not_raised() -> None:
    posts: list[dict] = []
    AlertSummarizer(FakeBedrock(), Runbooks(), notifier(posts, status=500), ["all"]).handle(
        DatadogAlert(title="Disk 95%", transition="Triggered")
    )
    assert len(posts) == 1
