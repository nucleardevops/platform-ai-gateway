data "aws_caller_identity" "current" {}

data "aws_eks_cluster" "this" {
  name = var.eks_cluster_name
}

locals {
  name       = "ai-gateway-${var.environment}"
  account_id = data.aws_caller_identity.current.account_id
  oidc_host  = replace(data.aws_eks_cluster.this.identity[0].oidc[0].issuer, "https://", "")
}
