# ADR 0005 — Offline ingestion of docs and URLs (no live tool calls)

- **Status:** Accepted
- **Date:** 2026-09-21 (recorded 2026-12-05; this ADR was listed in the index
  from the start but never written)

## Context

Answers must be grounded, auditable and cheap (ADR 0004). Content comes from
curated Markdown in the repo and from external documentation pages. The model
could either fetch content while answering (agentic tool use or live web
search), or work only from content we fetched and indexed beforehand.

Fetching while answering would let text a user or a document controls decide
what the system fetches. That widens the prompt-injection and SSRF surface,
and it makes latency and cost unpredictable.

## Decision

Separate **ingestion** from **answering**:

- **Ingestion** (`POST /api/ingest/*`, `scripts/ingest_docs.py`) reads sources,
  splits them into chunks, embeds them and upserts them into the vector store.
  The sources are the local knowledge base and operator-supplied URLs, plus MCP
  servers since ADR 0006.
- **Answering** (`POST /api/chat`) only embeds the question, retrieves from the
  index and calls the LLM. It makes no tool calls, does no browsing and fetches
  nothing.
- URL fetching at ingest time goes through an SSRF-safe client. It allows
  http(s) only, rejects credentials in URLs, re-checks every redirect hop,
  connects only to IPs validated as public, ignores environment proxies and
  caps response size.

## Consequences

- Predictable latency and cost per question: one embedding call, one vector
  query and one LLM call.
- Every answer traces back to indexed sources, which the API returns.
- Prompt injection inside a document can at most influence the *text* of an
  answer. It cannot make the system act, because no tools are available at
  answer time. Retrieved text is also fenced as untrusted (ADR 0004).
- Freshness depends on re-ingesting. Re-ingestion is idempotent and purges
  stale chunks (ADR 0003), so running it often is cheap and safe.
- Questions about things that aren't indexed get "not documented" rather than
  a live lookup. This is intended.

## Alternatives considered

- **Agentic tool use or live web search at answer time:** fresher, but
  unbounded cost and latency, a larger injection and SSRF surface, and answers
  that are harder to audit.
- **Scheduled crawler:** compatible with this decision. It would automate
  re-ingestion, but isn't needed yet.
