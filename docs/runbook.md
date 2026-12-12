# AI gateway runbook

Each section matches a Datadog monitor (terraform/monitoring). Logs: Datadog, `service:ai-gateway env:<env>`.
Every log line of a request carries `request_id`; users see it under each answer.

## Error rate

Monitor: more than 10% of requests end with `outcome:error`.

1. Find the cause in logs: `service:ai-gateway @event:(bedrock_error OR bedrock_unreachable OR obo_exchange_failed)`.
2. `bedrock_error` with `error_code:ThrottlingException`: Bedrock quota reached. Check
   Service Quotas for the model in eu-central-1; request an increase or lower
   `limits.globalDailyTokenBudget` temporarily.
3. `error_code:AccessDeniedException`: IAM policy or model access changed. Compare the
   `ai-gateway-<env>-api` role policy with `terraform/iam.tf`; check the model is still
   available through the `eu.` inference profile.
4. `obo_exchange_failed`: EntraID refused the On-Behalf-Of exchange (expired client secret in
   `ai-gateway-<env>/entra-obo`, or missing admin consent for the StarRocks permission).
5. Database errors (`readiness_failed`): see "API down".

## Slow answers

Monitor: p95 of `/api/ask` above the threshold.

1. Dashboard: is it all endpoints or only `sql`? The SQL agent is slower by design (several
   tool calls); raise its threshold if needed.
2. Bedrock latency: logs `ask_answered` → `duration_ms`. If high across the board, it is usually
   Bedrock load; the EU inference profile spreads load, nothing to do but wait or switch model.
3. Database: slow `vector_search` is rare at our size. Check RDS Performance Insights.

## Token budget

Monitor: tokens in the last 24 hours reached 80% of `GLOBAL_DAILY_TOKEN_BUDGET`.

1. Who uses most today:
   ```sql
   SELECT user_oid, requests, input_tokens + output_tokens AS tokens
   FROM usage_daily WHERE usage_date = current_date ORDER BY tokens DESC LIMIT 10;
   ```
2. A single user or automation far above others: check for a script looping on the API
   (logs by `user_oid`). Contact them, or lower `limits.userDailyTokenBudget`.
3. Real growth: agree a new budget with Arnaud and update the Helm values and the monitor variable.

## Guardrail blocks

Monitor: more than 25 blocks in one hour.

1. `@event:ask_blocked` grouped by `stage` and `user_oid`.
2. Many `input` blocks from one user: likely probing with prompt attacks. Inform security;
   the guardrail already blocked them.
3. Many `output` blocks across users right after a docs or guardrail change: the grounding
   threshold may be too strict for the new content. Test with the eval set, then adjust
   `contextual_grounding_policy_config` in `terraform/guardrail.tf` (new version, then Helm values).

## API down

Monitor: no `ai-gateway-api` pod available.

1. `kubectl -n ai-gateway get pods,events`.
2. Readiness failing: `/ready` checks the database. Logs `readiness_failed`.
   - `PAM authentication failed` for `ai_gateway_api`: the IAM role lacks `rds-db:connect`, or
     the ingestion job has never run (it creates the user). Run a job (see below).
   - Connection timeout: RDS security group or NetworkPolicy (`networkPolicy.vpcCidr`).
3. CrashLoop at start: missing environment variable (the message names it) or a secret that
   cannot be read (`AUTOMATION_SECRET_ARN`, `ENTRA_OBO_SECRET_ARN`).
4. Roll back: `helm rollback ai-gateway -n ai-gateway` (Helm mode) or revert the promotion in
   platform-gitops (GitOps mode).

## Ingestion failed

Monitor: the docs ingestion CronJob failed. Answers still work on the previous index.

1. `kubectl -n ai-gateway logs job/<failed job>`; look for `source_load_failed` and `document_index_failed`.
2. `source_load_failed` for `confluence`: token expired or service account lost access. Update
   the `ai-gateway-<env>/confluence` secret. Existing Confluence documents are kept.
3. `source_load_failed` for `git`: docs bucket permissions or the platform-docs sync job.
4. `document_index_failed`: usually Bedrock throttling on embeddings; the next run retries.
5. Run now: `kubectl -n ai-gateway create job reindex-$(date +%s) --from=cronjob/ai-gateway-ingestion`.

## Wrong or harmful answer reported

1. Get the `request_id` from the user.
2. Logs for it show which documents were used (`chunks_used`, `top_similarity`), whether it was reranked and blocked.
3. Fix the source document if it is wrong or ambiguous; re-index.
4. Add the question to `evals/questions.yaml` with the expected result, so it cannot regress.
5. If an answer exposed something the user should not see, treat it as a security incident:
   check the document's `allowed_roles` in `sources.yaml` / the Helm values first.

## Routine tasks

| Task | How |
| --- | --- |
| Rotate the OBO client secret | New secret on the API app registration → update `ai-gateway-<env>/entra-obo` → restart: `kubectl -n ai-gateway rollout restart deploy/ai-gateway-api` |
| Rotate the Datadog webhook token | Update `ai-gateway-<env>/automation` and the Datadog webhook header → restart the API |
| Change the chat model | `bedrock.chatModelId` in Helm values and `chat_inference_profile_id` in Terraform (IAM). Run the evals first |
| Full re-index | `TRUNCATE doc_chunks;` as the master user, then run an ingestion job |
| Weekly quality review | Feedback query in `docs/adoption.md`; add failures to the eval set |
