# Developer Onboarding RAG

A retrieval-augmented generation (RAG) assistant for developer onboarding. It
answers questions from your org-wide knowledge base plus Azure, GCP, AWS usage
guides and AWS FinOps guardrails.

- **Stack:** Python 3.14, FastAPI, LangChain text splitters
- **LLM + embeddings:** AWS Bedrock (Amazon Nova 2 Lite via Converse + Titan Text Embeddings v2)
- **Vector store:** Amazon S3 Vectors, with a local JSON/numpy fallback for dev
- **UI:** REST API + a Claude/Zara-inspired chat interface

## Architecture

![Animated Wayfinder architecture on AWS: a developer calls a Lambda Function URL (AWS_IAM); Lambda embeds with Titan, retrieves from S3 Vectors, answers with Amazon Nova 2 Lite, ingests from the seed knowledge base, web docs and MCP servers, reads MCP secrets from Parameter Store and logs to CloudWatch; GitHub Actions builds to ECR and Terraform deploys through an OIDC role; CloudTrail audits the Terraform state; the gated Eval workflow uses the eval role to have Amazon Ergo judge answer quality](docs/architecture.gif)

Animated walkthrough of the eleven steps. Static version: [`docs/architecture.png`](docs/architecture.png). Source: [`docs/architecture.html`](docs/architecture.html) (self-contained; open it in a browser).
Design notes and the component-level view: [`docs/architecture.md`](docs/architecture.md).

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

### MCP servers as a data source

Wayfinder can act as an MCP client and ingest content from any number of MCP
servers: their **resources** (filtered by URI glob) and the output of
configured **read-only tools**. Each server's documents get sources like
`mcp://<server>/<resource-uri>`, so re-ingesting replaces them cleanly.

1. Copy `mcp_servers.example.json` to `mcp_servers.json` (gitignored) and
   edit it, or put the same JSON in `MCP_SERVERS_JSON` (this is how the Lambda
   gets it).
2. Ingest:

```bash
python scripts/ingest_docs.py --mcp               # all configured servers
python scripts/ingest_docs.py --mcp confluence    # just these
```

`POST /api/ingest/mcp` (`{"servers": ["confluence"]}`, empty for all) and
`GET /api/ingest/mcp/servers` exist too, but are **disabled by default**
(`MCP_INGEST_API_ENABLED=false`).

**Security model** (OWASP API Top 10, SSRF Prevention, LLM Top 10):

| Control | Default | Why |
| --- | --- | --- |
| Targets come only from operator config; the API takes server *names* | always | no caller-supplied URLs or commands (SSRF, injection) |
| HTTPS only; every connection pinned to validated public IPs; no env proxies | on | SSRF / DNS rebinding; `MCP_ALLOW_PRIVATE_NETWORK=true` is for local dev only |
| Only tools annotated `readOnlyHint: true` (and not destructive) are called | always | least privilege: ingestion never changes anything on the server |
| stdio servers (spawn a local process) | **off** (`MCP_ALLOW_STDIO`) | least privilege; off in Lambda. When on, the child gets only `PATH` + the env you list, never our AWS credentials |
| Ingest API endpoints | **off** (`MCP_INGEST_API_ENABLED`) | Terraform refuses to enable them unless the Function URL uses `AWS_IAM` |
| Secrets as `${ssm:/wayfinder/mcp/...}` or `${ENV}` references | required in Terraform | tokens never sit in config, Lambda env vars, Terraform state, logs or responses. The Lambda can read only `/wayfinder/mcp/*` |
| No sampling / elicitation / roots offered to servers | always | a server cannot drive our model or read our files |
| Caps: 500k chars/document, 5M chars/server, `max_resources`, `timeout_seconds` | on | bounded cost (API4) |
| Retrieved text is fenced in `<document>` tags and treated as untrusted | always | indirect prompt injection (LLM01) |

Store a token for the Lambda:

```bash
aws ssm put-parameter --type SecureString \
  --name /wayfinder/mcp/confluence-token --value '<token>'
```

then reference it in the config as
`"Authorization": "Bearer ${ssm:/wayfinder/mcp/confluence-token}"` and set the
`MCP_SERVERS_JSON` repository variable (Settings → Variables) before running
the Deploy workflow.

**Errors are specific.** Every failure has a stable `code` and an actionable
message, without echoing raw exception text, internal IPs or secret values
(full detail goes to the server log):

| code | meaning |
| --- | --- |
| `config_invalid` | the server config failed validation |
| `secret_missing` / `secret_forbidden` / `secret_unreadable` | a `${...}` reference is unset, outside `MCP_SSM_PREFIX`, or access was denied |
| `stdio_disabled` / `command_not_found` | stdio is off, or its command isn't on `PATH` |
| `url_not_https` / `url_not_public` / `dns_failed` | URL rejected by the SSRF guard, or the host doesn't resolve |
| `tls_failed` / `connect_failed` / `timeout` | network-level failures |
| `auth_failed` (401) / `forbidden` (403) / `endpoint_not_found` (404/405) / `rate_limited` (429) / `server_http_error` | HTTP status from the server |
| `protocol_error` | malformed response, or an MCP error from the server |
| `resource_not_found` / `resource_read_failed` | one resource could not be read (the rest continue) |
| `tool_not_found` / `tool_not_readonly` / `tool_error` / `tool_call_failed` | tool missing, refused for least privilege, or it failed |
| `doc_too_large` / `budget_exhausted` | size caps hit |
| `unknown_server` | the request named a server that isn't configured |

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
Function URL. The **Deploy** workflow applies it, assuming the deploy role
through GitHub OIDC.

**One-time bootstrap (admin only).** `deploy/bootstrap` owns everything the
pipeline must not change itself:

- the GitHub OIDC provider;
- the **deploy (apply) role**, which only jobs in the `production`
  environment can assume, and which holds no `Delete*`, `Detach*` or
  `Revoke*` actions. It can write the Lambda role only while that role
  carries the **permissions boundary** `wayfinder-lambda-boundary`, so it
  cannot escalate through the app's role;
- a Bedrock-only **eval role** for the Eval workflow, which only users in
  `EVAL_ALLOWED_ACTORS` may start;
- the read-only **plan role**, which only `main` can assume (weekly drift
  check);
- the **state bucket** (versioned, SSE-S3, TLS-only policy, public access
  blocked, old versions expired after 90 days);
- a CloudTrail **data-events trail** on the state objects and an alert when
  anyone other than the pipeline roles writes or deletes the Lambda state or
  its lock;
- a zero-cost **account baseline**: a multi-Region management-events trail
  and an IAM Access Analyzer (`enable_account_baseline = false` if your
  organization already provides them).

Its own state lives in the state bucket under `bootstrap/`, a key neither
pipeline role can read or write:

```bash
# Fresh account only: the bucket must exist before Terraform can store state
# in it; bootstrap then imports and hardens it.
aws s3api create-bucket --bucket wayfinder-tfstate-<account-id>

cd deploy/bootstrap
cp backend.hcl.example backend.hcl          # set your account ID
cp terraform.tfvars.example terraform.tfvars
terraform init -backend-config=backend.hcl
terraform plan && terraform apply           # with admin credentials
```

Then set these repository variables from the outputs and settings:
`AWS_ACCOUNT_ID`, `AWS_DEPLOY_ROLE_ARN`, `AWS_PLAN_ROLE_ARN`,
`AWS_EVAL_ROLE_ARN`, `TF_STATE_BUCKET`. Give the `production` environment a
required reviewer, and protect `main` (pull request and green CI required).
To get tamper alerts by email, set `alert_email` and confirm the subscription.

**Checks.** CI runs `terraform fmt`, `validate`, `terraform test` (mocked
provider), TFLint and Checkov on both stacks, and requires providers to match
the committed `.terraform.lock.hcl`. The **Drift check** workflow plans
`deploy/lambda` weekly with the plan role and fails if AWS differs from
`main`.

Security-relevant settings:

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
| `tests/test_mcp_source.py` | MCP ingestion: resource filters, read-only tool enforcement, specific error codes (HTTP status, timeout, SSRF, secrets), API gating, prompt fencing |
| `tests/test_eval.py` | Eval judge: verdict validation, retries and error reporting, fencing, median aggregation, abstention metrics, gates, calibration agreement |

**CI:** the `python` job in `.github/workflows/ci.yml` runs
`python -m pytest -q` on every push to `main` and every pull request, after
ruff and before the import smoke test. Infrastructure changes are checked by
the `terraform` jobs (fmt, validate, `terraform test`, TFLint) and Checkov.

**Answer quality:** `python -m scripts.eval --check` scores retrieval,
groundedness, relevance and abstention with an Amazon Ergo judge; see
[evals/README.md](evals/README.md). It uses Bedrock, so it runs in the gated
**Eval** workflow, not on every push.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, checks, commit conventions and the security rules. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
