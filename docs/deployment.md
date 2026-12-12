# Deployment and configuration reference

One service on the existing EKS platform that brings AI into the data platform's daily work,
with identity, guardrails, cost limits and observability built in:

| Capability | What it does | Where |
| --- | --- | --- |
| **Platform help assistant** | Answers "how do I…" questions from platform docs (Git + Confluence), with citations, only from documents the user may read | Web UI, `POST /api/ask` |
| **Text-to-SQL agent** | Answers data questions by exploring and querying StarRocks **as the user** (On-Behalf-Of token through the EntraID MySQL proxy), read-only | Web UI "Query data", `POST /api/sql/ask` |
| **Terraform plan review** | Rule-based risk findings plus an AI summary posted on merge requests | CI template, `POST /api/automation/terraform-plan-review` |
| **Alert summaries** | Datadog alert → summary with the matching runbook steps → Teams channel | Datadog webhook, `POST /api/automation/datadog-alert` |
| **MCP server** | Platform doc search and Q&A as tools for Claude, Copilot and IDE agents | `/mcp/` |

All of it runs on Amazon Bedrock in eu-central-1 (EU inference profiles only).

```
Users (UI / MCP)        CI pipelines             Datadog
      │ EntraID user token   │ EntraID app token      │ shared webhook token
      ▼                      ▼                        ▼
┌───────────────────────── ai-gateway-api (FastAPI on EKS, IRSA) ─────────────────────────┐
│ auth & roles → rate limit → daily token budget → input guardrail                       │
│ hybrid retrieval (pgvector + keyword, RRF) → Bedrock rerank → Claude (Converse)        │
│ output guardrail (grounding, PII, secrets) → usage + feedback → Prometheus metrics      │
└──────┬────────────────────┬───────────────────────────┬──────────────────────┬────────────┘
       ▼                    ▼                           ▼                      ▼
  RDS PostgreSQL       Bedrock (eu.* profile,      StarRocks MySQL proxy    Teams webhook
  pgvector, IAM auth   Titan embed, Rerank,        (OBO token = user's
  least-privilege user Guardrails)                 own StarRocks roles)

ai-gateway-ingestion (CronJob + post-deploy hook): Git docs from S3 + Confluence
  → chunk → embed → pgvector; owns the schema and creates the API's DB user
```

## Repository layout

| Path | Contents |
| --- | --- |
| `src/ai_gateway/` | API (`main.py`), assistant, hybrid retriever, auth, usage/budgets, metrics, MCP server, web UI (`static/`) |
| `src/ai_gateway/sql_agent/` | Text-to-SQL agent: tool loop, SQL guard, OBO exchange, StarRocks client |
| `src/ai_gateway/automation/` | Terraform plan review, Datadog alert → Teams |
| `src/ai_gateway/ingestion/` | Docs ingestion job: Git (S3) and Confluence sources, chunking, indexer |
| `src/ai_gateway/tools/` | CI tool shipped in the image: `review_terraform_plan` |
| `test/` | 83 tests; end-to-end tests run against real PostgreSQL + pgvector |
| `terraform/` | RDS (IAM auth), docs bucket, guardrail, IRSA roles, secrets |
| `terraform/monitoring/` | Datadog dashboard, 6 monitors, availability SLO |
| `helm/ai-gateway/` | Deployment, HPA, PDB, NetworkPolicies, CronJob, post-deploy ingestion hook, Ingress |
| `gitops/` | Content of the `platform-gitops` repo: Argo CD AppProject and Applications |
| `ci/` | `platform-docs-sync` job and the reusable `terraform-plan-review` template |
| `evals/` | Evaluation questions and runner for deployed environments |
| `docs/` | User guide, runbook, adoption plan, integration setup |

## Security model

- **Identity:** EntraID everywhere. Users need the `Assistant.Ask` scope; CI uses app tokens
  with the `Automation.Run` app role; Datadog uses a shared token compared in constant time.
- **Document access:** every chunk stores `allowed_roles`; searches filter in SQL by the
  user's app roles. Git docs are deny-by-default (no matching rule = not indexed).
- **Data access:** the SQL agent never uses a service account. It exchanges the user's token
  (On-Behalf-Of) for a StarRocks token, so StarRocks grants decide what the user sees. Model
  SQL is parsed and must be a single SELECT, with a row limit; schema tools accept only plain identifiers.
- **Database:** the API logs in with RDS IAM auth as `ai_gateway_api`, which can read chunks and
  write only usage and feedback rows. Only the ingestion job uses the master secret.
- **Guardrails:** prompt-attack, content, denied-topic, PII/secret and grounding checks on
  input and output (Bedrock Guardrails via ApplyGuardrail).
- **Residency:** only `eu.` inference profiles (validated in Terraform, enforced in IAM).
- **Cost:** per-minute rate limit, per-user and global daily token budgets, token metrics and a budget monitor.
- **Platform:** IRSA roles per workload, NetworkPolicies, non-root read-only containers,
  Trivy image scan and Gitleaks secret scan in CI.

## Deploying

Follow in order. Details for each step are in `docs/setup-integrations.md`.

1. **Bedrock:** in each account, submit the Anthropic use-case form once; check the `eu.`
   model ID exists in eu-central-1: `aws bedrock list-inference-profiles --region eu-central-1`.
2. **EntraID:** API app (scope, app roles, OBO permission to the StarRocks app), UI app (SPA),
   CI app (federated credential for GitLab).
3. **Terraform:** fill `terraform/envs/<env>.tfvars` → apply through the Terraform CI component.
   Set the secret values: `confluence`, `entra-obo`, `automation`.
4. **Helm values:** copy Terraform outputs into `helm/ai-gateway/values-<env>.yaml` (every `REPLACE_WITH_*`).
5. **Docs sync:** add `ci/platform-docs-sync.gitlab-ci.yml` to the platform-docs repo.
6. **Deploy:** push to `develop` → test. Release branches → int (auto) → prod (manual).
   `DEPLOY_MODE=gitops` switches to Argo CD (see `gitops/README.md`).
7. **Monitoring:** apply `terraform/monitoring` with Datadog keys.
8. **Integrations:** Datadog webhook, Teams workflow, Terraform review template in Terraform repos.
9. **Validate:** run the evals (below) and the checks in `docs/runbook.md`.

The SQL agent stays disabled (`sqlAgent.enabled: false`) until the StarRocks proxy is live in
the environment and the OBO consent is granted.

## Evaluating a deployment

```bash
export AI_GATEWAY_URL=https://assistant.test.platform.example.com
export AI_GATEWAY_TOKEN=$(az account get-access-token --scope api://ai-gateway-test/Assistant.Ask --query accessToken -o tsv)
python evals/run_evals.py evals/questions.yaml --min-pass-rate 0.9
```

Replace the example questions with 30–50 real ones from Teams and Jira before relying on the score.

## Local development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-test.txt

docker compose up -d db
TEST_DB_HOST=localhost TEST_DB_PASSWORD=postgres TEST_DB_NAME=ai_gateway python -m pytest
ruff check src test evals && ruff format --check src test evals && mypy
```

Full stack against real Bedrock in the test account (authentication disabled, only with `ENVIRONMENT=local`):

```bash
export AWS_PROFILE=<test account profile> DOCS_BUCKET=ai-gateway-test-docs-222222222222
docker compose up -d db api
docker compose run --rm ingest
open http://localhost:8080          # UI;  http://localhost:9090/metrics for metrics
```

## Configuration reference

| Variable | Used by | Default | Meaning |
| --- | --- | --- | --- |
| `ENVIRONMENT`, `AWS_REGION` | both | required | |
| `BEDROCK_CHAT_MODEL_ID` | both | required | EU inference profile ID |
| `BEDROCK_EMBEDDING_MODEL_ID`, `EMBEDDING_DIMENSIONS` | both | Titan V2, `1024` | Changing them needs a full re-index |
| `BEDROCK_RERANK_MODEL_ID` | api | empty (off) | `amazon.rerank-v1:0` in the Helm values |
| `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION` | api | empty (off) | |
| `MAX_ANSWER_TOKENS` | api | `1024` | |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_SSLMODE` | both | required, `5432`, `ai_gateway`, `require` | |
| `DB_IAM_USER` | api | | IAM-authenticated least-privilege user |
| `DB_SECRET_ARN` | ingestion | | RDS master secret |
| `DB_API_USER` | ingestion | `ai_gateway_api` | User to create and grant for the API |
| `DB_USER`, `DB_PASSWORD` | both | | Local development only |
| `ENTRA_TENANT_ID`, `ENTRA_API_AUDIENCES`, `ENTRA_REQUIRED_SCOPE` | api | required, required, `Assistant.Ask` | Token validation |
| `ENTRA_UI_CLIENT_ID`, `ENTRA_API_SCOPE` | api | required | Served to the web UI |
| `AUTH_DISABLED` | api | `false` | Only with `ENVIRONMENT=local` |
| `RETRIEVAL_TOP_K`, `RETRIEVAL_CANDIDATES`, `RETRIEVAL_MIN_SIMILARITY` | api | `6`, `20`, `0.35` | Hybrid retrieval |
| `REQUESTS_PER_MINUTE_PER_USER` | api | `20` | Per replica |
| `USER_DAILY_TOKEN_BUDGET`, `GLOBAL_DAILY_TOKEN_BUDGET` | api | `200000`, `5000000` | UTC days |
| `SQL_AGENT_ENABLED` | api | `false` | |
| `STARROCKS_PROXY_HOST`, `STARROCKS_PROXY_PORT`, `STARROCKS_PROXY_CA_FILE` | api | required when enabled, `9030`, system CAs | TLS is always on |
| `STARROCKS_CATALOG`, `STARROCKS_API_SCOPE`, `ENTRA_OBO_SECRET_ARN` | api | `iceberg_glue_catalog`, required, required | |
| `SQL_MAX_ROWS`, `SQL_MAX_TOOL_CALLS`, `SQL_QUERY_TIMEOUT_SECONDS` | api | `200`, `8`, `60` | |
| `AUTOMATION_SECRET_ARN` | api | empty (alerts off) | Datadog token + Teams URL |
| `AUTOMATION_APP_ROLE`, `ALERT_RUNBOOK_ROLES` | api | `Automation.Run`, `all,Platform.Engineer` | |
| `MCP_ENABLED`, `METRICS_PORT` | api | `true`, `9090` | |
| `SOURCES_FILE`, `DOCS_BUCKET` | ingestion | `/app/config/sources.yaml`, | |
| `CONFLUENCE_BASE_URL`, `CONFLUENCE_AUTH_TYPE`, `CONFLUENCE_SECRET_ARN` | ingestion | , `basic`, | |
| `CHUNK_MAX_CHARS`, `CHUNK_OVERLAP_CHARS` | ingestion | `3000`, `300` | |

## Known limitations

- Rate limits are per replica (in memory); daily budgets are global (database).
- The SQL agent relies on the StarRocks proxy accepting cleartext MySQL authentication over
  TLS (as for DBeaver). Confirm with the proxy owner before enabling it.
- The Datadog webhook must reach the gateway; the ALB is internal by default (see `docs/setup-integrations.md`).
- No silent token refresh in the web UI: users sign in again after about an hour.
- Confluence page-level restrictions are not mapped; index only spaces fully readable by the mapped roles.
