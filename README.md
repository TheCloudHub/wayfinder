# Developer Onboarding RAG

A retrieval-augmented generation (RAG) assistant for developer onboarding. It
answers questions from your org-wide knowledge base plus Azure, GCP, AWS usage
guides and AWS FinOps guardrails.

- **Stack:** Python 3.14, FastAPI, LangChain text splitters
- **LLM + embeddings:** AWS Bedrock (Amazon Nova 2 Lite via Converse + Titan Text Embeddings v2)
- **Vector store:** Amazon S3 Vectors, with a local JSON/numpy fallback for dev
- **UI:** REST API + a Claude/Zara-inspired chat interface

## Architecture

```
frontend/ (chat UI)  ──▶  FastAPI  ──▶  rag.py ──▶ Bedrock (Nova 2 Lite)
                                          │
                             embed (Titan)│
                                          ▼
                              vector store (S3 Vectors | local)
                                          ▲
                              ingest.py (docs + live URLs)
```

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # edit as needed
```

By default `VECTOR_BACKEND=local`, so you can run everything without any AWS
vector setup. Bedrock (LLM + embeddings) still requires AWS credentials with
Bedrock model access.

### AWS credentials

Use the standard AWS credential chain (SSO, profile, env vars, or role):

```bash
aws sso login --profile dev
export AWS_PROFILE=dev          # or set AWS_PROFILE in .env
```

Ensure the Nova and Titan models are enabled in the Bedrock console for your
region.

## Ingest the knowledge base

```bash
# ingest the seed docs under data/knowledge_base/
python scripts/ingest_docs.py

# ingest live tool documentation from URLs
python scripts/ingest_docs.py --url https://docs.aws.amazon.com/... --category aws
```

You can also trigger ingestion via the API (`POST /api/ingest/local`,
`POST /api/ingest/urls`).

### Re-ingesting is safe (stable chunk IDs)

Each chunk's ID is derived from its source and position
(`sha256("<source>#<chunk index>")`), not a random UUID. Re-running ingestion
therefore **overwrites** a document's vectors instead of duplicating them, so
you can re-ingest whenever docs change:

- Re-ingesting a source first writes its new chunks, then deletes any of its
  old chunks that no longer exist (e.g. the document got shorter). This works
  on both backends: the local store, and S3 Vectors via `ListVectors` +
  `DeleteVectors`.
- The local JSON store also merges any duplicates left by older versions when
  it loads.

### URL ingestion limits (SSRF protection)

`POST /api/ingest/urls` and `--url` only fetch public web pages:

| Rule | Limit |
| --- | --- |
| Schemes | `http` and `https` only; no credentials in the URL |
| Destinations | Every resolved IP must be public. Loopback, private (RFC 1918), link-local (incl. `169.254.169.254`), CGNAT, multicast, etc. are refused |
| DNS rebinding | The host is resolved and checked **at connect time**, and the socket is opened to that checked IP. TLS still verifies the certificate against the real hostname |
| Redirects | Followed manually, at most 5, and each hop is re-checked |
| Size / time | 5 MiB response cap, 30 s timeout |
| Proxies | `HTTP(S)_PROXY` env vars are ignored for doc fetching, since a proxy would do its own unchecked DNS lookup |
| Request | At most 20 URLs per call; `category` must match `[A-Za-z0-9_-]{1,40}` |

Refused URLs are reported per URL in the response's `errors` list.

## Run

```bash
uvicorn backend.app.main:app --reload
# open http://localhost:8000
```

## API

| Method | Path                | Description                          |
| ------ | ------------------- | ------------------------------------ |
| GET    | `/api/health`       | Health + active backend/model        |
| POST   | `/api/chat`         | `{ "question": "...", "top_k": 5 }`  |
| POST   | `/api/ingest/local` | Ingest `data/knowledge_base/`        |
| POST   | `/api/ingest/urls`  | `{ "urls": [...], "category": "..." }` |

### Input limits

- `question`: 1–2000 characters after trimming whitespace (whitespace-only is
  rejected). The UI enforces the same `maxlength`.
- `top_k`: 1–20.
- Invalid input returns `422`. If generation fails, the API returns `502`
  with a generic message; the full error is logged on the server only, so
  ARNs and account IDs never reach the client.

## Switching to Amazon S3 Vectors

Set in `.env`:

```
VECTOR_BACKEND=s3vectors
S3_VECTOR_BUCKET=devonboarding-rag
S3_VECTOR_INDEX=knowledge-base
```

The bucket and index are created automatically on first ingest. The IAM
principal needs `bedrock:InvokeModel` plus `s3vectors:CreateVectorBucket`,
`GetVectorBucket`, `CreateIndex`, `GetIndex`, `ListIndexes`, `PutVectors`,
`QueryVectors`, `GetVectors`, `ListVectors` and `DeleteVectors`.

### One-time cleanup of indexes built before stable IDs

Indexes populated by older versions hold random-ID duplicates. Clean them up
**once**, with either option:

1. **Re-ingest everything** (simplest): stale-chunk cleanup deletes every
   vector of each re-ingested source whose key isn't a current chunk ID, which
   includes the old random-ID copies.
   ```bash
   VECTOR_BACKEND=s3vectors python scripts/ingest_docs.py
   ```
   Re-ingest any URL sources you added too. Sources you no longer ingest are
   not touched.
2. **Rebuild the index from scratch** (also drops sources you no longer use):
   ```bash
   aws s3vectors delete-index --vector-bucket-name "$S3_VECTOR_BUCKET" --index-name "$S3_VECTOR_INDEX"
   VECTOR_BACKEND=s3vectors python scripts/ingest_docs.py   # recreates the index
   ```
   Answers come back empty between the delete and the re-ingest.

For the local backend, delete `data/vector_store.json` and re-ingest, or just
re-ingest.

## Deploying (Lambda)

`deploy/lambda` (Terraform) runs the API as a container-image Lambda behind a
Function URL. Security-relevant settings:

- **Auth:** `function_url_auth_type = "AWS_IAM"` (default). Requests must be
  SigV4-signed; see `scripts/call_api.sh`.
- **CORS:** `function_url_cors_allow_origins` defaults to `[]`, which sends no
  CORS headers, so browsers on other origins can't read responses. The bundled
  UI is same-origin and needs none. List exact origins (e.g.
  `["https://wayfinder.example.com"]`) only if a UI on another origin must call
  the API; `*`, wildcards and paths are rejected. CORS is set on the Function
  URL only, as AWS recommends, so leave the app's `CORS_ALLOW_ORIGINS` empty
  on Lambda.
- **Optional VPC egress restriction:** set `vpc_id` and `vpc_subnet_ids`
  (private subnets with a NAT gateway, or VPC endpoints for Bedrock and S3
  Vectors). The function then runs behind a security group with no ingress
  and egress only on 443 (plus 80 if `allow_http_egress = true`) to
  `egress_allowed_cidrs`. Also set `enable_lambda_vpc = true` in
  `deploy/bootstrap` so the deploy role can manage the security group.
  Security groups can only allow, not deny, so to block traffic to private
  ranges at the network layer, narrow `egress_allowed_cidrs` or add AWS
  Network Firewall. The app-level SSRF guard applies either way.

## Knowledge base layout

```
data/knowledge_base/
  org/      engineering standards, security, onboarding overview
  azure/    Azure usage & guardrails
  gcp/      GCP usage & guardrails
  aws/      AWS usage & guardrails
  finops/   AWS FinOps cost guardrails
```

Drop in your own `.md` / `.txt` files under these folders (or new ones) and
re-run ingestion. The subfolder name becomes the `category` tag.

## Notes

- Answers are grounded strictly in retrieved context; the assistant is
  instructed to say when something isn't documented rather than guess.
- For live tool docs, prefer official documentation URLs and re-ingest
  periodically to keep answers current.

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q      # Bedrock and S3 Vectors are faked; no AWS credentials needed
```

| File | Covers |
| --- | --- |
| `tests/test_vectorstore.py` | Stable chunk IDs, idempotent re-ingest, dropping a shrunk document's chunks (local + S3 Vectors with paging and 500-key delete batches), legacy random-ID cleanup, cosine ranking |
| `tests/test_ssrf.py` | Blocked schemes and addresses, per-hop redirect checks, connect-time IP pinning (a loopback server that passed the pre-check is never reached), env proxies ignored |
| `tests/test_api.py` | End-to-end API: idempotent ingest, chat, input validation, no internal details in errors, SSRF refusals |

**CI:** the `python` job in `.github/workflows/ci.yml` runs
`python -m pytest -q` on every push to `main` and every pull request, after
ruff and before the import smoke test. Infrastructure changes are checked by
the `terraform` job (`fmt -check` + `validate`).
