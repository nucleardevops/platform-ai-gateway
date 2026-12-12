# One-time setup of the integrations

Everything here is done once per environment (test, int, prod). Terraform creates the AWS
side; the steps below cover EntraID, Datadog and Teams, which are outside Terraform today.

## 1. EntraID app registrations

Owner: Dhananjay. Admin consent: Philippe.

### Gateway API app (`ai-gateway-<env>`)

- Expose an API: Application ID URI `api://ai-gateway-<env>`, scope `Assistant.Ask`.
- Manifest: `"accessTokenAcceptedVersion": 2`.
- App roles:
  - `Platform.Engineer` (Users/Groups): reads platform-team docs and runbooks.
  - `Automation.Run` (Applications): used by CI jobs for the Terraform plan review.
- Enterprise application → assign security groups to `Platform.Engineer`.
- **For the SQL agent (On-Behalf-Of):**
  - API permissions → add the StarRocks app (`starrocks_<env>`) delegated permission
    (its user_impersonation-style scope) → grant admin consent.
  - Certificates & secrets → new client secret. Store it:
    ```bash
    aws secretsmanager put-secret-value --secret-id ai-gateway-<env>/entra-obo \
      --secret-string '{"client_id":"<api app client id>","client_secret":"<secret>"}'
    ```
  - Set `sqlAgent.starrocksApiScope` to `<StarRocks app ID URI>/.default`.
  - The StarRocks proxy must accept tokens whose `aud` is the StarRocks app (it already does
    for DBeaver users) and allow cleartext MySQL authentication over TLS.

### Web UI app (`ai-gateway-ui-<env>`)

- Platform **Single-page application**, redirect URI `https://assistant.<env>.platform.example.com/`.
- API permissions: delegated `api://ai-gateway-<env>/Assistant.Ask` → admin consent.

### CI app for the Terraform plan review (`ai-gateway-ci`)

- No secret needed: Certificates & secrets → Federated credentials → "Other issuer":
  - Issuer: `https://<gitlab host>`
  - Subject: `project_path:<group>/<repo>:ref_type:branch:ref:*` (one per repository using the review)
  - Audience: `api://AzureADTokenExchange`
- On the gateway API app's enterprise application, assign this app the `Automation.Run` role.
- In the repositories that include `ci/terraform-plan-review.gitlab-ci.yml`, set the CI/CD
  variables `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` and a masked `GITLAB_REVIEW_TOKEN`
  (project access token with `api` scope, Reporter role) to post comments.

## 2. Teams channel webhook

In the platform alerts channel: **Workflows → "Post to a channel when a webhook request is
received"**. Copy the URL.

## 3. Automation secret

```bash
aws secretsmanager put-secret-value --secret-id ai-gateway-<env>/automation --secret-string \
  '{"datadog_webhook_token":"'"$(openssl rand -hex 32)"'","teams_webhook_url":"<workflow URL>"}'
```

Set `automation.secretArn` in the Helm values (Terraform output `automation_secret_arn`).

## 4. Datadog webhook

Integrations → Webhooks → New:

- Name: `ai-gateway-<env>`
- URL: `https://assistant.<env>.platform.example.com/api/automation/datadog-alert`
  (the ALB must be reachable from Datadog: use an internet-facing listener restricted to
  Datadog's webhook IP ranges, or a private route if one exists).
- Custom headers: `{"X-AI-Gateway-Token": "<datadog_webhook_token from the secret>"}`
- Payload:
  ```json
  {"title": "$EVENT_TITLE", "message": "$TEXT_ONLY_MSG", "transition": "$ALERT_TRANSITION",
   "priority": "$PRIORITY", "link": "$LINK", "tags": "$TAGS", "alert_id": "$ALERT_ID"}
  ```

Then add `@webhook-ai-gateway-<env>` to the platform monitors whose alerts should get a summary.

## 5. Datadog monitoring as code

```bash
cd terraform/monitoring
export DD_API_KEY=... DD_APP_KEY=...
terraform init -backend-config=...   # via the Terraform CI component
terraform apply -var-file=envs/<env>.tfvars
```

Creates the dashboard, six monitors and the availability SLO. Metrics come from the API's
`/metrics` port through the Datadog agent's OpenMetrics check (annotation on the pods).
