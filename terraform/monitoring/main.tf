locals {
  tags     = ["service:ai-gateway", "env:${var.environment}", "team:platform"]
  scope    = "service:ai-gateway,env:${var.environment}"
  runbook  = "Runbook: docs/runbook.md in the ai-gateway repository."
  is_prod  = var.environment == "prod"
  priority = local.is_prod ? 2 : 4
}

resource "datadog_monitor" "error_rate" {
  name     = "[ai-gateway ${var.environment}] Error rate above 10%"
  type     = "query alert"
  priority = local.priority
  query    = "sum(last_15m):sum:ai_gateway.requests.count{${local.scope},outcome:error}.as_count() / sum:ai_gateway.requests.count{${local.scope}}.as_count() > 0.1"
  message  = <<-EOT
    More than 10% of AI gateway requests failed in the last 15 minutes.
    Usually Bedrock errors or throttling, the database, or the StarRocks proxy.
    ${local.runbook} Section: "Error rate".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = 0.1
    warning  = 0.05
  }

  require_full_window = false
  notify_no_data      = false
  tags                = local.tags
}

resource "datadog_monitor" "latency" {
  name     = "[ai-gateway ${var.environment}] Slow answers (p95)"
  type     = "query alert"
  priority = local.priority
  query    = "percentile(last_15m):p95:ai_gateway.request_duration_seconds{${local.scope},endpoint:ask} > ${var.p95_latency_threshold_seconds}"
  message  = <<-EOT
    The 95th percentile answer time is above ${var.p95_latency_threshold_seconds}s.
    ${local.runbook} Section: "Slow answers".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = var.p95_latency_threshold_seconds
  }

  require_full_window = false
  tags                = local.tags
}

resource "datadog_monitor" "token_budget" {
  name     = "[ai-gateway ${var.environment}] Daily token usage at 80% of budget"
  type     = "query alert"
  priority = local.priority
  query    = "sum(last_1d):sum:ai_gateway.tokens.count{${local.scope}}.as_count() > ${var.global_daily_token_budget * 0.8}"
  message  = <<-EOT
    Bedrock token usage in the last 24 hours reached 80% of the global daily budget.
    At 100% the gateway refuses new questions until the next UTC day.
    ${local.runbook} Section: "Token budget".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = var.global_daily_token_budget * 0.8
  }

  require_full_window = false
  tags                = local.tags
}

resource "datadog_monitor" "guardrail_spike" {
  name     = "[ai-gateway ${var.environment}] Unusual number of guardrail blocks"
  type     = "query alert"
  priority = 3
  query    = "sum(last_1h):sum:ai_gateway.guardrail_blocks.count{${local.scope}}.as_count() > 25"
  message  = <<-EOT
    The guardrail blocked more than 25 requests in one hour. This can be someone probing the
    assistant with prompt attacks, or a guardrail setting that is too strict after a change.
    ${local.runbook} Section: "Guardrail blocks".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = 25
  }

  require_full_window = false
  tags                = local.tags
}

resource "datadog_monitor" "api_unavailable" {
  name     = "[ai-gateway ${var.environment}] No API pod available"
  type     = "query alert"
  priority = local.is_prod ? 1 : 4
  query    = "max(last_5m):sum:kubernetes_state.deployment.replicas_available{kube_namespace:ai-gateway,kube_deployment:ai-gateway-api,env:${var.environment}} < 1"
  message  = <<-EOT
    No ai-gateway-api pod is available.
    ${local.runbook} Section: "API down".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = 1
  }

  tags = local.tags
}

resource "datadog_monitor" "ingestion_failed" {
  name     = "[ai-gateway ${var.environment}] Docs ingestion job failed"
  type     = "query alert"
  priority = 3
  query    = "max(last_1h):sum:kubernetes_state.job.failed{kube_namespace:ai-gateway,kube_cronjob:ai-gateway-ingestion,env:${var.environment}} > 0"
  message  = <<-EOT
    The docs ingestion CronJob failed. Answers keep working on the previous index, but new or
    changed documents are not picked up.
    ${local.runbook} Section: "Ingestion failed".
    ${var.notify}
  EOT

  monitor_thresholds {
    critical = 0
  }

  tags = local.tags
}

resource "datadog_service_level_objective" "availability" {
  name        = "[ai-gateway ${var.environment}] Requests without errors"
  type        = "metric"
  description = "Share of assistant, SQL and automation requests that do not fail with a server-side error."

  query {
    numerator   = "sum:ai_gateway.requests.count{${local.scope},!outcome:error}.as_count()"
    denominator = "sum:ai_gateway.requests.count{${local.scope}}.as_count()"
  }

  thresholds {
    timeframe = "7d"
    target    = var.slo_target
  }

  thresholds {
    timeframe = "30d"
    target    = var.slo_target
  }

  tags = local.tags
}

resource "datadog_dashboard_json" "ai_gateway" {
  dashboard = templatefile("${path.module}/dashboard.json.tftpl", {
    environment = var.environment
    scope       = local.scope
  })
}
