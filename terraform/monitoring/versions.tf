# Datadog dashboard, monitors and SLO for the AI gateway.
# Separate root module so it can be applied with Datadog credentials only:
#   DD_API_KEY and DD_APP_KEY are read from the environment by the provider.

terraform {
  required_version = ">= 1.9.0"

  required_providers {
    datadog = {
      source  = "DataDog/datadog"
      version = ">= 3.50.0"
    }
  }

  backend "s3" {}
}

provider "datadog" {
  api_url = var.datadog_api_url
}
