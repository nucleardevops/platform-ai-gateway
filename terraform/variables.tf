variable "aws_region" {
  description = "AWS region of the platform."
  type        = string
  default     = "eu-central-1"
}

variable "environment" {
  description = "Environment name: test, int or prod."
  type        = string

  validation {
    condition     = contains(["test", "int", "prod"], var.environment)
    error_message = "environment must be test, int or prod."
  }
}

variable "eks_cluster_name" {
  description = "Name of the EKS cluster that runs the gateway (used for IRSA and the database security group)."
  type        = string
  default     = "platform-cluster"
}

variable "kubernetes_namespace" {
  description = "Namespace of the gateway and ingestion service accounts."
  type        = string
  default     = "ai-gateway"
}

variable "vpc_id" {
  description = "VPC of the EKS cluster."
  type        = string
}

variable "database_subnet_ids" {
  description = "Private subnets for the RDS instance (at least two availability zones)."
  type        = list(string)
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.small"
}

variable "db_allocated_storage_gb" {
  description = "Initial RDS storage in GB."
  type        = number
  default     = 20
}

variable "db_multi_az" {
  description = "Run RDS in Multi-AZ mode (recommended for prod)."
  type        = bool
  default     = false
}

variable "db_deletion_protection" {
  description = "Protect the database from deletion. Keep true for int and prod."
  type        = bool
  default     = true
}

variable "chat_inference_profile_id" {
  description = "Bedrock EU cross-region inference profile used for answers. Must start with 'eu.' so data stays in EU Regions."
  type        = string
  default     = "eu.anthropic.claude-sonnet-4-5-20250929-v1:0"

  validation {
    condition     = startswith(var.chat_inference_profile_id, "eu.")
    error_message = "Only EU inference profiles (eu.*) are allowed."
  }
}

variable "embedding_model_id" {
  description = "Bedrock embedding model, invoked in-region."
  type        = string
  default     = "amazon.titan-embed-text-v2:0"
}

variable "rerank_model_id" {
  description = "Bedrock rerank model, invoked in-region."
  type        = string
  default     = "amazon.rerank-v1:0"
}

variable "api_db_user" {
  description = "PostgreSQL user the API logs in as with IAM authentication (created by the ingestion job)."
  type        = string
  default     = "ai_gateway_api"
}

variable "docs_sync_principal_arns" {
  description = "IAM role ARNs (for example the platform-docs GitLab CI role) allowed to write synced docs to the bucket."
  type        = list(string)
  default     = []
}
