variable "environment" {
  description = "Environment name: test, int or prod. Matches the env tag set by the Helm chart."
  type        = string

  validation {
    condition     = contains(["test", "int", "prod"], var.environment)
    error_message = "environment must be test, int or prod."
  }
}

variable "datadog_api_url" {
  description = "Datadog API URL of the organisation's site."
  type        = string
  default     = "https://api.datadoghq.eu/"
}

variable "notify" {
  description = "Notification handles added to every monitor, for example \"@teams-platform-alerts\"."
  type        = string
  default     = "@teams-platform-alerts"
}

variable "global_daily_token_budget" {
  description = "Same value as GLOBAL_DAILY_TOKEN_BUDGET in the Helm values; the monitor warns at 80%."
  type        = number
  default     = 5000000
}

variable "p95_latency_threshold_seconds" {
  description = "Alert when the p95 answer time of /api/ask is above this."
  type        = number
  default     = 20
}

variable "slo_target" {
  description = "Availability target: share of requests that do not end in an error."
  type        = number
  default     = 99.0
}
