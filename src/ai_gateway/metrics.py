"""Prometheus metrics, scraped by the Datadog agent (OpenMetrics check) from a separate port.

Names are short because Datadog adds the ai_gateway namespace: requests_total becomes
ai_gateway.requests.count in Datadog.
"""

from prometheus_client import Counter, Histogram

REQUESTS = Counter(
    "requests_total",
    "Requests by endpoint and outcome (answered, no_context, blocked, error, rate_limited, over_budget)",
    ["endpoint", "outcome"],
)
REQUEST_DURATION = Histogram(
    "request_duration_seconds",
    "End-to-end request duration",
    ["endpoint"],
    buckets=(0.5, 1, 2, 4, 8, 15, 30, 60),
)
TOKENS = Counter("tokens_total", "Bedrock tokens used", ["direction"])
GUARDRAIL_BLOCKS = Counter("guardrail_blocks_total", "Guardrail interventions", ["stage"])
RETRIEVAL_TOP_SIMILARITY = Histogram(
    "retrieval_top_similarity",
    "Cosine similarity of the best retrieved chunk",
    buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9),
)
FEEDBACK = Counter("feedback_total", "User feedback on answers", ["rating"])
AUTOMATION_RUNS = Counter("automation_runs_total", "Automation runs by type and outcome", ["automation", "outcome"])
