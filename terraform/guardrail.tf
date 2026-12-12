# Bedrock guardrail applied by the gateway with the ApplyGuardrail API:
# on the question (INPUT) and on the answer with the retrieved documents as grounding source (OUTPUT).

resource "aws_bedrock_guardrail" "this" {
  name                      = local.name
  description               = "Data platform help assistant guardrail"
  blocked_input_messaging   = "I can't help with that request. I only answer questions about using the data platform."
  blocked_outputs_messaging = "I couldn't produce a reliable answer from the platform documentation. Please ask the data platform team."

  content_policy_config {
    filters_config {
      type            = "HATE"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "INSULTS"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "SEXUAL"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "VIOLENCE"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "MISCONDUCT"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    # Prompt attack detection only applies to input; output strength must be NONE.
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE"
    }
  }

  topic_policy_config {
    topics_config {
      name       = "Investment and financial advice"
      type       = "DENY"
      definition = "Requests for investment advice, trading recommendations or forecasts of market prices or company results."
      examples   = ["Will power prices go up next week?", "Should we buy forward contracts now?"]
    }
    topics_config {
      name       = "HR and personal matters"
      type       = "DENY"
      definition = "Questions about salaries, performance reviews, hiring decisions or personal information about colleagues."
      examples   = ["What is my colleague's salary?", "Who is going to be fired?"]
    }
  }

  sensitive_information_policy_config {
    pii_entities_config {
      type   = "AWS_ACCESS_KEY"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "AWS_SECRET_KEY"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "PASSWORD"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "CREDIT_DEBIT_CARD_NUMBER"
      action = "BLOCK"
    }

    regexes_config {
      name        = "connection-string-with-password"
      description = "Database URLs that embed a password"
      pattern     = "(?i)[a-z0-9+]+://[^\\s:/@]+:[^\\s@]+@"
      action      = "BLOCK"
    }
    regexes_config {
      name        = "bearer-or-jwt-token"
      description = "JSON Web Tokens"
      pattern     = "eyJ[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}"
      action      = "BLOCK"
    }
  }

  contextual_grounding_policy_config {
    filters_config {
      type      = "GROUNDING"
      threshold = 0.75
    }
    filters_config {
      type      = "RELEVANCE"
      threshold = 0.5
    }
  }
}

# A numbered version is what the gateway uses; DRAFT is only for experiments.
# skip_destroy keeps old versions so a rollback is a config change.
resource "aws_bedrock_guardrail_version" "this" {
  guardrail_arn = aws_bedrock_guardrail.this.guardrail_arn
  description   = "Managed by Terraform"
  skip_destroy  = true

  lifecycle {
    # Publish a new version whenever the guardrail definition changes.
    replace_triggered_by = [aws_bedrock_guardrail.this]
  }
}
