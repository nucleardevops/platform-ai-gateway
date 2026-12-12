# Data Platform Assistant: user guide

The assistant answers questions about using the data platform and, if enabled for your
environment, about the data itself. Open **https://assistant.<env>.platform.example.com**
and sign in with your company account.

## Two modes

| Mode | Ask about | Answers come from |
| --- | --- | --- |
| **Platform docs** | How to get access, onboard a data product, connect Grafana, use ClickHouse, StarRocks, Iceberg | Platform documentation (Git docs and Confluence) you are allowed to read, with links |
| **Query data (StarRocks)** | Numbers in your data products: "average order value per day last week" | Read-only SQL that runs **with your own StarRocks permissions**; the SQL is shown with every answer |

## Good questions

- Be specific: "How do I give my team read access to the `trading` data product in StarRocks?"
  works better than "access?".
- Follow-up questions work in docs mode ("and for ClickHouse?"). Use **New conversation** when
  you change topic.
- In data mode, name the data product and the time range.

## What it will not do

- Answer from documents you cannot read, or query data you have no grant for. If you get
  "no access", request the grant from the data platform team.
- Change anything: no writes, no grant changes, no deployments.
- Answer questions unrelated to the data platform, give investment advice, or discuss HR matters.
- Guess. If the documentation does not cover a question, it says so.

## Check the answer

- Docs mode: open the linked sources [1], [2] for anything important.
- Data mode: read the SQL shown under the answer. The assistant can misunderstand a column
  or filter; the SQL tells you exactly what was computed.

## Feedback

Click **Helpful** or **Not helpful** under an answer. Every "not helpful" is reviewed weekly
and becomes a test case or a documentation fix. For anything else, write in the data platform
Teams channel.

## Use it from your AI tools (MCP)

The assistant is also an MCP server at `https://assistant.<env>.platform.example.com/mcp/`
with two tools: `search_platform_docs` and `ask_platform_assistant`. Configure your MCP client
with an `Authorization: Bearer <token>` header, for example in VS Code `mcp.json`:

```json
{
  "servers": {
    "data-platform": {
      "type": "http",
      "url": "https://assistant.test.platform.example.com/mcp/",
      "headers": { "Authorization": "Bearer ${input:platformToken}" }
    }
  },
  "inputs": [{ "id": "platformToken", "type": "promptString", "password": true,
               "description": "az account get-access-token --scope api://ai-gateway-test/Assistant.Ask --query accessToken -o tsv" }]
}
```

Tokens last about an hour.

## Limits

Each person has a daily usage allowance and a per-minute request limit. If you hit one, the
assistant tells you; the daily allowance resets at 00:00 UTC.
