# Two IRSA roles with separate, least-privilege permissions:
#   api       - answers questions: chat, embedding and rerank models, guardrail, IAM login to the
#               database as the least-privilege API user, OBO and automation secrets
#   ingestion - indexes docs and owns the schema: embeddings, docs bucket, database master and
#               Confluence secrets

data "aws_iam_openid_connect_provider" "eks" {
  url = data.aws_eks_cluster.this.identity[0].oidc[0].issuer
}

locals {
  # The base model behind the EU inference profile, for example anthropic.claude-sonnet-4-5-20250929-v1:0.
  chat_base_model_id         = trimprefix(var.chat_inference_profile_id, "eu.")
  chat_inference_profile     = "arn:aws:bedrock:${var.aws_region}:${local.account_id}:inference-profile/${var.chat_inference_profile_id}"
  embedding_foundation_arn   = "arn:aws:bedrock:${var.aws_region}::foundation-model/${var.embedding_model_id}"
  rerank_foundation_arn      = "arn:aws:bedrock:${var.aws_region}::foundation-model/${var.rerank_model_id}"
  rds_master_user_secret_arn = aws_db_instance.this.master_user_secret[0].secret_arn
  api_db_user_arn            = "arn:aws:rds-db:${var.aws_region}:${local.account_id}:dbuser:${aws_db_instance.this.resource_id}/${var.api_db_user}"
}

data "aws_iam_policy_document" "assume_api" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.eks.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["system:serviceaccount:${var.kubernetes_namespace}:ai-gateway-api"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "assume_ingestion" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.eks.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["system:serviceaccount:${var.kubernetes_namespace}:ai-gateway-ingestion"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "api" {
  # Calls go to the EU inference profile in our region; Bedrock then routes them to the
  # model in one of the EU Regions. The condition limits model access to calls made
  # through that profile, and the eu-* Region pattern keeps routing inside the EU.
  statement {
    sid       = "InvokeChatThroughEuProfile"
    actions   = ["bedrock:InvokeModel"]
    resources = [local.chat_inference_profile]
  }

  statement {
    sid       = "InvokeChatModelInEuRegions"
    actions   = ["bedrock:InvokeModel"]
    resources = ["arn:aws:bedrock:eu-*::foundation-model/${local.chat_base_model_id}"]

    condition {
      test     = "StringLike"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.chat_inference_profile]
    }
  }

  statement {
    sid       = "InvokeEmbeddingModel"
    actions   = ["bedrock:InvokeModel"]
    resources = [local.embedding_foundation_arn]
  }

  statement {
    sid       = "ApplyGuardrail"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [aws_bedrock_guardrail.this.guardrail_arn]
  }

  # Rerank is an agent-runtime API: it needs bedrock:Rerank, which does not support
  # resource-level permissions, plus InvokeModel on the rerank model itself.
  statement {
    sid       = "Rerank"
    actions   = ["bedrock:Rerank"]
    resources = ["*"]
  }

  statement {
    sid       = "InvokeRerankModel"
    actions   = ["bedrock:InvokeModel"]
    resources = [local.rerank_foundation_arn]
  }

  statement {
    sid       = "ConnectToDatabaseAsApiUser"
    actions   = ["rds-db:connect"]
    resources = [local.api_db_user_arn]
  }

  statement {
    sid       = "ReadApiSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.entra_obo.arn, aws_secretsmanager_secret.automation.arn]
  }
}

data "aws_iam_policy_document" "ingestion" {
  statement {
    sid       = "InvokeEmbeddingModel"
    actions   = ["bedrock:InvokeModel"]
    resources = [local.embedding_foundation_arn]
  }

  statement {
    sid       = "ListDocs"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.docs.arn]
  }

  statement {
    sid       = "ReadDocs"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.docs.arn}/*"]
  }

  statement {
    sid       = "ReadSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.rds_master_user_secret_arn, aws_secretsmanager_secret.confluence.arn]
  }
}

resource "aws_iam_role" "api" {
  name               = "${local.name}-api"
  assume_role_policy = data.aws_iam_policy_document.assume_api.json
}

resource "aws_iam_role_policy" "api" {
  name   = "ai-gateway-api"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

resource "aws_iam_role" "ingestion" {
  name               = "${local.name}-ingestion"
  assume_role_policy = data.aws_iam_policy_document.assume_ingestion.json
}

resource "aws_iam_role_policy" "ingestion" {
  name   = "ai-gateway-ingestion"
  role   = aws_iam_role.ingestion.id
  policy = data.aws_iam_policy_document.ingestion.json
}
