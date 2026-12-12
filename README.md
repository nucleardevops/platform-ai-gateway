# Platform AI Gateway

[![CI](https://github.com/YOUR_GITHUB_USER/platform-ai-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/YOUR_GITHUB_USER/platform-ai-gateway/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A secure, cost-controlled AI gateway for an internal data platform, running on Kubernetes (EKS)
and Amazon Bedrock. Most of the work here is around the model: identity, guardrails, budgets,
observability and delivery, which are the parts that make an AI tool safe to give to a whole company.

> **Status:** a reference implementation with 83 automated tests, including end-to-end tests
> against real PostgreSQL + pgvector. All infrastructure, Helm and CI code is included.
> The Bedrock calls are faked in tests; there is no public hosted demo.

## What it does

| Capability | What it does |
| --- | --- |
| **Platform help assistant (RAG)** | Answers "how do I…" questions from Git and Confluence docs, with citations, **only from documents the user is allowed to read** |
| **Text-to-SQL agent** | Answers data questions by exploring and querying the warehouse **as the user** (OAuth On-Behalf-Of), read-only, with a SQL guard |
| **MCP server** | Exposes doc search and Q&A as tools for Claude, Copilot and IDE agents |
| **Terraform plan review** | Rule-based risk findings plus an AI summary posted on merge requests |
| **Alert summaries** | Datadog alert → short summary with the matching runbook steps → Teams channel |

## Architecture

```mermaid
flowchart TD
    U["Users: web UI / MCP clients"] -->|"EntraID user token"| API
    CI["CI pipelines"] -->|"EntraID app token"| API
    DD["Datadog webhook"] -->|"shared token"| API

    subgraph EKS["EKS (IRSA, NetworkPolicies, HPA, PDB)"]
        API["ai-gateway-api (FastAPI)<br/>auth → rate limit → token budget → guardrails"]
        ING["ai-gateway-ingestion<br/>CronJob + post-deploy hook"]
    end

    API -->|"hybrid search"| PG[("RDS PostgreSQL + pgvector<br/>IAM auth, least privilege")]
    API -->|"Converse, embed, rerank, guardrails"| BR["Amazon Bedrock<br/>EU inference profiles"]
    API -->|"user's own token (OBO)"| WH[("Data warehouse<br/>via SQL proxy")]
    API --> TM["Teams"]
    ING -->|"chunk + embed"| PG
    S3["Git docs (S3)"] --> ING
    CF["Confluence"] --> ING
```

**Request flow for a question:** validate the EntraID token → per-user rate limit → daily token
budget → input guardrail → rewrite follow-up questions → hybrid retrieval (vector + keyword,
fused with RRF) filtered by the user's roles → rerank → Claude on Bedrock → output guardrail
with grounding check → record usage → return the answer with sources.

## Engineering highlights

**Security**
- Document-level access control: every chunk stores `allowed_roles`, and the SQL filters on the
  user's EntraID app roles. Git docs are **deny by default**.
- The SQL agent never uses a service account. It exchanges the user's token (On-Behalf-Of), so the
  warehouse's own grants decide what the user can see. Model-written SQL is parsed (sqlglot) and
  must be a single read-only `SELECT` with a row limit.
- The API connects to PostgreSQL with **RDS IAM auth** as a user that can only read chunks and
  write usage and feedback rows. Only the ingestion job has schema rights.
- Bedrock Guardrails on input and output: prompt attacks, denied topics, PII and secrets, grounding.
- IRSA roles per workload, non-root read-only containers, NetworkPolicies, Gitleaks and Trivy in CI.

**Cost control**
- Per-user rate limits, per-user and global daily token budgets, token metrics, and a budget monitor.
- The agent loop has a hard step limit and sends at most 50 result rows to the model, so cost
  doesn't snowball.

**Retrieval quality**
- Markdown chunking by heading, hybrid search (pgvector HNSW + PostgreSQL full-text) with
  Reciprocal Rank Fusion. Exact identifiers like ticket keys or table names are still found.
- Optional Bedrock reranking with a safe fallback, plus an evaluation runner (`evals/`) for
  deployed environments.

**Delivery and operations**
- Terraform: RDS, S3, Bedrock guardrail, IAM/IRSA, Secrets Manager, plus Datadog monitors, SLO
  and dashboard as code.
- Helm chart with HPA, PDB, NetworkPolicy, CronJob and a post-deploy ingestion hook.
- GitOps with Argo CD (AppProject + per-environment Applications), or direct Helm deploys.
- Pipeline: lint → tests with pgvector → image build → image scan → test → int → prod (manual).
  A GitLab CI version is in `.gitlab-ci.yml`; GitHub Actions runs lint and tests here.

## Tech stack

Python 3.12 · FastAPI · Amazon Bedrock (Claude, Titan Embeddings V2, Rerank, Guardrails) ·
PostgreSQL + pgvector · Microsoft EntraID (OIDC, OAuth 2.0 OBO) · MCP · Kubernetes (EKS) · Helm ·
Argo CD · Terraform · Datadog · Prometheus · GitLab CI / GitHub Actions · pytest · ruff · mypy (strict)

## Quick start

Run the tests locally (Docker is only used for PostgreSQL with pgvector):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-test.txt

docker compose up -d db
TEST_DB_HOST=localhost TEST_DB_PASSWORD=postgres TEST_DB_NAME=ai_gateway python -m pytest
ruff check src test evals && mypy
```

To run the full stack against your own AWS account and Bedrock access, see
[docs/deployment.md](docs/deployment.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `src/ai_gateway/` | API, assistant, hybrid retriever, auth, budgets, metrics, MCP server, web UI |
| `src/ai_gateway/sql_agent/` | Text-to-SQL agent: tool loop, SQL guard, On-Behalf-Of exchange, warehouse client |
| `src/ai_gateway/automation/` | Terraform plan review, Datadog alert summaries |
| `src/ai_gateway/ingestion/` | Docs ingestion: Git (S3) and Confluence sources, chunking, indexer |
| `test/` | 83 tests; end-to-end tests run against real PostgreSQL + pgvector |
| `terraform/` | AWS infrastructure and `monitoring/` (Datadog) |
| `helm/ai-gateway/` | Helm chart |
| `gitops/` | Argo CD AppProject and Applications |
| `ci/` | Reusable CI templates (docs sync, Terraform plan review) |
| `evals/` | Evaluation questions and runner |
| `docs/` | Deployment, user guide, runbook, adoption plan, integration setup |

## Design decisions

- **pgvector instead of a separate vector database:** one managed database for vectors,
  full-text search, usage and feedback. That means less to run and secure at this scale.
- **Managed Bedrock instead of self-hosted GPUs:** no idle GPU cost, EU data residency through
  inference profiles, and guardrails as a managed service.
- **The user's identity end to end:** access control stays in the systems that already own it
  (EntraID roles, warehouse grants). The AI layer never gets broader access than the person asking.

## License

[MIT](LICENSE)
