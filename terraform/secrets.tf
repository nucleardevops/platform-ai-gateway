# Confluence service account token. Terraform creates the secret only; set its value once by hand:
#   Cloud:       {"email": "svc-ai-gateway@example.com", "token": "<api token>"}
#   Data Center: {"token": "<personal access token>"}

resource "aws_secretsmanager_secret" "confluence" {
  name        = "${local.name}/confluence"
  description = "Confluence read-only service account token for the AI gateway ingestion job"
}

# Client id and secret of the gateway API app registration, used for the On-Behalf-Of
# exchange that lets the SQL agent query StarRocks as the user. Set the value once:
#   {"client_id": "<api app client id>", "client_secret": "<secret>"}
resource "aws_secretsmanager_secret" "entra_obo" {
  name        = "${local.name}/entra-obo"
  description = "EntraID credentials of the AI gateway API app for the On-Behalf-Of flow"
}

# Datadog webhook token and Teams incoming-webhook URL for the alert automation. Set once:
#   {"datadog_webhook_token": "<random string>", "teams_webhook_url": "https://..."}
resource "aws_secretsmanager_secret" "automation" {
  name        = "${local.name}/automation"
  description = "Datadog webhook token and Teams webhook URL for AI gateway automations"
}
