# These values go into the Helm values file of the same environment.

output "api_role_arn" {
  description = "IRSA role for the ai-gateway-api service account."
  value       = aws_iam_role.api.arn
}

output "ingestion_role_arn" {
  description = "IRSA role for the ai-gateway-ingestion service account."
  value       = aws_iam_role.ingestion.arn
}

output "db_host" {
  description = "RDS endpoint address."
  value       = aws_db_instance.this.address
}

output "db_secret_arn" {
  description = "RDS-managed master user secret (ingestion job only)."
  value       = local.rds_master_user_secret_arn
}

output "api_db_user" {
  description = "Database user the API connects as with IAM authentication."
  value       = var.api_db_user
}

output "entra_obo_secret_arn" {
  description = "Secret with the API app's client credentials for the On-Behalf-Of flow (value set manually)."
  value       = aws_secretsmanager_secret.entra_obo.arn
}

output "automation_secret_arn" {
  description = "Secret with the Datadog webhook token and Teams webhook URL (value set manually)."
  value       = aws_secretsmanager_secret.automation.arn
}

output "docs_bucket" {
  description = "Bucket the platform-docs CI syncs into."
  value       = aws_s3_bucket.docs.bucket
}

output "confluence_secret_arn" {
  description = "Secret holding the Confluence token (value set manually)."
  value       = aws_secretsmanager_secret.confluence.arn
}

output "guardrail_id" {
  description = "Bedrock guardrail identifier."
  value       = aws_bedrock_guardrail.this.guardrail_id
}

output "guardrail_version" {
  description = "Published guardrail version used by the gateway."
  value       = aws_bedrock_guardrail_version.this.version
}
