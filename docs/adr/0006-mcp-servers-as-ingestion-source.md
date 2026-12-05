# ADR 0006 — MCP servers as an ingestion source, secure by default

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Much onboarding knowledge lives in other systems, such as wikis, runbooks and
internal tools, and these increasingly expose it through the Model Context
Protocol (MCP). Writing a custom connector for each system doesn't scale.
Calling MCP tools while answering would break ADR 0005.

Adding MCP also adds risk. A server URL is an outbound network target (SSRF).
stdio servers spawn processes. Tools can have side effects. Tokens are needed.
And everything a server returns is third-party text that will reach the LLM.

## Decision

Wayfinder acts as an **MCP client at ingest time only**
(`backend/app/mcp_source.py`). It ingests server **resources**, filtered by
URI glob, and the output of configured **read-only tools**. Each document's
source is `mcp://<server>/<uri>`, so re-ingesting replaces it cleanly.

The security model:

| Control | Default |
| --- | --- |
| Servers come only from operator config (`MCP_SERVERS_JSON` / `mcp_servers.json`). The API accepts server *names*, never URLs or commands | always |
| HTTPS only. Connections are pinned to validated public IPs, with no environment proxies | on; `MCP_ALLOW_PRIVATE_NETWORK` exists for local dev only |
| A tool is called only if the server annotates it `readOnlyHint: true` and not `destructiveHint` | always |
| stdio servers | off (`MCP_ALLOW_STDIO`). When enabled, the child process gets `PATH` plus the env vars listed in config, never our AWS credentials |
| `POST /api/ingest/mcp` | off (`MCP_INGEST_API_ENABLED`). Terraform refuses to enable it unless the Function URL uses `AWS_IAM` |
| Secrets | `${ssm:/wayfinder/mcp/...}` or `${ENV}` references, resolved at connect time. The Lambda role may read only that SSM prefix. Terraform rejects inline tokens at plan time |
| Sampling, elicitation and roots | never offered, so a server can't drive our LLM or read our files |
| Limits | 500k characters per document, 5M per server, `max_resources`, `timeout_seconds` |
| Errors | a stable `code` plus an actionable message. No raw exception text, internal IPs or secret values; detail goes to the logs |

## Consequences

- New sources need configuration, not code. Any MCP server with a read-only
  surface can feed the knowledge base.
- Ingested MCP content is still untrusted text. It is fenced at answer time
  (ADR 0004) and can't trigger actions (ADR 0005).
- Servers that don't annotate their tools as read-only can't have their tools
  ingested, only their resources. This is deliberate, and the refusal is
  reported as `tool_not_readonly`.
- Resources that disappear from a server keep their old chunks until that
  source is ingested again. URL ingestion has the same limitation.
- Adds the `mcp` SDK, which brings in `httpx2`, as a dependency. Its HTTP
  status codes are recovered with a response hook, because the SDK collapses
  401, 403 and 429 into one JSON-RPC error.

## Alternatives considered

- **One custom connector per source system:** more code to maintain for each
  system, and no shared security model.
- **Let the model call MCP tools while answering:** rejected by ADR 0005.
- **Accept server URLs or commands in the API request:** rejected; it's SSRF
  and remote code execution by design.
- **Allow any tool the operator lists:** rejected in favour of requiring the
  server's read-only annotation. Ingestion must never change anything on the
  remote side.
