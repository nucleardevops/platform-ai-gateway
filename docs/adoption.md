# Adoption plan and usage reporting

Goal: teams use the assistant every week because it saves them time, not because it exists.

## Rollout

| Step | What | Done when |
| --- | --- | --- |
| 1. Pilot | One data product team, 2 weeks, in int. Weekly 15-minute check-in. | 10+ real questions per week, eval set grown from their questions |
| 2. Champions | One person per data team gets early access and passes on feedback | Every team has a named champion |
| 3. Launch | 20-minute demo per team using their own questions (script below); announcement in Teams | All teams have seen it |
| 4. Office hours | Every second week, 30 minutes: bring a question or a workflow to automate | Running |
| 5. Monthly update | Short Teams post: what shipped, usage numbers, what is next | Posted monthly |

## Demo script (20 minutes)

1. The problem (2 min): questions to the platform team per week, time to an answer today.
2. Docs mode (6 min): three real questions from that team's recent tickets; open a cited source;
   a follow-up question; show "not found" on a question the docs do not cover.
3. Safety (3 min): a question about a data product they cannot read returns nothing from it;
   a prompt attack is blocked.
4. Data mode (5 min): one question about their own data product; read the SQL together.
5. How to give feedback and where to ask (2 min). Questions (2 min).

## Usage reporting (run as the master user, or a read-only reporting user)

Weekly active users and repeat users:

```sql
SELECT date_trunc('week', usage_date) AS week,
       count(DISTINCT user_oid) AS active_users,
       sum(requests) AS requests
FROM usage_daily
GROUP BY week ORDER BY week DESC LIMIT 12;

-- Users active in at least 3 of the last 4 weeks: people who rely on it.
SELECT count(*) FROM (
  SELECT user_oid FROM usage_daily
  WHERE usage_date > current_date - 28
  GROUP BY user_oid
  HAVING count(DISTINCT date_trunc('week', usage_date)) >= 3
) AS regulars;
```

Answer quality from feedback:

```sql
SELECT date_trunc('week', created_at) AS week,
       count(*) FILTER (WHERE rating = 1)  AS helpful,
       count(*) FILTER (WHERE rating = -1) AS not_helpful
FROM feedback GROUP BY week ORDER BY week DESC LIMIT 12;

-- Last week's negative feedback: look up each request_id in the logs.
SELECT request_id, comment, created_at FROM feedback
WHERE rating = -1 AND created_at > now() - interval '7 days' ORDER BY created_at DESC;
```

Cost per week (tokens; multiply by the model's price per 1,000 tokens):

```sql
SELECT date_trunc('week', usage_date) AS week,
       sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens
FROM usage_daily GROUP BY week ORDER BY week DESC LIMIT 12;
```

## Success measures (review quarterly with Arnaud)

| Measure | First target |
| --- | --- |
| Weekly active users | 50% of data product developers by month 3 |
| Regular users (3 of 4 weeks) | 25% of active users |
| Helpful rate | 80% of rated answers |
| How-to questions in the platform Teams channel | Down 30% vs. the month before launch |
| Eval pass rate | 90% or more, every release |
