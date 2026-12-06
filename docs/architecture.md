# Architecture — Wayfinder

Wayfinder is a retrieval-augmented generation (RAG) assistant that answers
developer onboarding questions from an org knowledge base plus Azure, GCP and
AWS usage guides and AWS FinOps guardrails. Sources are the bundled knowledge
base, web pages and MCP servers. It runs serverless on AWS Lambda with Amazon
Bedrock and Amazon S3 Vectors.

## 1. Goals & non-goals

**Goals**
- Ground answers strictly in curated docs (no hallucinated policy/commands).
- Run locally with zero external vector infrastructure, and scale to a managed
  vector store without code changes.
- Keep the stack cloud-native to AWS (Bedrock for both LLM and embeddings).

**Non-goals**
- No end-user accounts or multi-tenancy (single internal tool). Access is
  controlled by AWS IAM: every request to the Function URL must be SigV4-signed.
- No fine-tuning; retrieval + prompting only.
- No live agentic tool/MCP calls at answer time. MCP servers are an
  *ingestion* source, read ahead of time ([ADR 0006](adr/0006-mcp-servers-as-ingestion-source.md)).

## 2. High-level architecture

![Wayfinder architecture on AWS](architecture.png)

Deployed view (AWS reference-architecture style; source:
[`architecture.html`](architecture.html)). The diagram below shows the
application's internal components.

```mermaid
flowchart LR
    Docs["Knowledge base (md, txt), web URLs, MCP servers"]

    subgraph Client
        UI["Chat UI (HTML/CSS/JS)"]
    end

    subgraph Server["FastAPI app (Lambda via Mangum, or uvicorn locally)"]
        API["REST API"]
        RAG["rag.py (retrieve + generate)"]
        ING["ingest.py (chunk + embed)"]
        MCP["mcp_source.py (MCP client)"]
        VS["vectorstore.py (abstraction)"]
    end

    subgraph AWS["AWS Bedrock"]
        EMB["Titan Embeddings v2"]
        LLM["Amazon Nova 2 Lite"]
    end

    subgraph Store["Vector store"]
        LOCAL[("Local JSON + NumPy")]
        S3V[("Amazon S3 Vectors")]
    end

    Docs --> ING
    Docs --> MCP --> ING
    UI -->|"POST /api/chat"| API --> RAG
    RAG -->|"embed query"| EMB
    RAG -->|"search"| VS
    ING -->|"embed chunks"| EMB
    ING --> VS
    VS --- LOCAL
    VS --- S3V
    RAG -->|"generate"| LLM --> API --> UI
```

## 3. Components

| Component | File | Responsibility |
| --- | --- | --- |
| Config | [backend/app/config.py](../backend/app/config.py) | Env-driven settings (models, region, backend, chunking) |
| Bedrock client | [backend/app/bedrock.py](../backend/app/bedrock.py) | Titan embeddings + Nova chat via Converse API, with retries |
| Vector store | [backend/app/vectorstore.py](../backend/app/vectorstore.py) | Common interface; local + S3 Vectors backends |
| Ingestion | [backend/app/ingest.py](../backend/app/ingest.py) | Read docs/URLs, chunk, embed, upsert |
| RAG chain | [backend/app/rag.py](../backend/app/rag.py) | Embed query, retrieve top-k, grounded generation, cite sources |
| API + UI host | [backend/app/main.py](../backend/app/main.py) | REST endpoints and static chat UI |
| Lambda entry point | [backend/app/lambda_handler.py](../backend/app/lambda_handler.py) | Mangum adapter: Function URL events to the FastAPI app |
| MCP source | [backend/app/mcp_source.py](../backend/app/mcp_source.py) | MCP client: resources and read-only tools, SSRF-pinned and capped |
| Schemas | [backend/app/models.py](../backend/app/models.py) | Pydantic request/response models |
| CLI ingester | [scripts/ingest_docs.py](../scripts/ingest_docs.py) | Ingest a directory, a list of URLs, or MCP servers (`--mcp`) |
| Evaluation | [scripts/eval.py](../scripts/eval.py) | Recall@k, groundedness, relevance and abstention, judged by Amazon Ergo; gated Eval workflow |
| Signed client | [scripts/call_api.sh](../scripts/call_api.sh) | SigV4-signed calls to the deployed Function URL |
| Infrastructure | [deploy/](../deploy) | Terraform stacks (see §10) |
| Chat UI | [frontend/](../frontend) | Claude/Zara-inspired chat interface |

## 4. Data flows

### 4.1 Ingestion (offline / on demand)

```mermaid
sequenceDiagram
    participant Op as Operator/CLI
    participant ING as ingest.py
    participant EMB as Titan v2
    participant VS as Vector store

    Op->>ING: ingest_directory() / ingest_urls() / ingest_mcp()
    ING->>ING: load files, fetch URLs (httpx + BeautifulSoup), or read MCP resources/read-only tools
    ING->>ING: RecursiveCharacterTextSplitter -> chunks
    ING->>EMB: embed_batch(chunk texts)
    EMB-->>ING: 1024-dim vectors
    ING->>VS: upsert(chunks, embeddings)
```

### 4.2 Query (online)

```mermaid
sequenceDiagram
    participant UI
    participant API as FastAPI
    participant RAG as rag.py
    participant EMB as Titan v2
    participant VS as Vector store
    participant LLM as Nova 2 Lite

    UI->>API: POST /api/chat {question}
    API->>RAG: answer(question)
    RAG->>EMB: embed_text(question)
    EMB-->>RAG: query vector
    RAG->>VS: search(vector, top_k)
    VS-->>RAG: hits (text + metadata + score)
    RAG->>LLM: system + context + question (Converse)
    LLM-->>RAG: grounded answer
    RAG-->>API: {answer, sources}
    API-->>UI: JSON
```

## 5. Retrieval design

- **Chunking:** `RecursiveCharacterTextSplitter`, `CHUNK_SIZE=1200`,
  `CHUNK_OVERLAP=150`, markdown-aware separators.
- **Embeddings:** Amazon Titan Text Embeddings v2, 1024 dimensions.
- **Similarity:** cosine. Local backend computes it in NumPy; S3 Vectors uses a
  cosine index.
- **Top-k:** `RETRIEVAL_TOP_K=5` (configurable per request via `top_k`).
- **Metadata:** `source`, `chunk`, `category` (derived from KB subfolder). The
  chunk text is stored as non-filterable metadata under `text`.

## 6. Generation design

- **Model:** Amazon Nova 2 Lite (`us.amazon.nova-2-lite-v1:0`) via the Bedrock
  Converse API.
- **System prompt** enforces: answer only from context, say when undocumented,
  be concise, cite sources. See `SYSTEM_PROMPT` in
  [backend/app/rag.py](../backend/app/rag.py).
- **Params:** `LLM_TEMPERATURE=0.1`, `LLM_MAX_TOKENS=1024`.

## 7. API surface

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Status + active backend/model |
| POST | `/api/chat` | `{question, top_k?}` -> `{answer, sources[]}` |
| POST | `/api/ingest/local` | Ingest `data/knowledge_base/` |
| POST | `/api/ingest/urls` | `{urls[], category}` -> ingest web docs |
| GET | `/api/ingest/mcp/servers` | Configured MCP sources (names, no secrets); 403 unless `MCP_INGEST_API_ENABLED` |
| POST | `/api/ingest/mcp` | `{servers?}` -> ingest MCP sources; 403 unless `MCP_INGEST_API_ENABLED` |
| GET | `/` | Serves the chat UI |

On Lambda every route sits behind the Function URL's `AWS_IAM` auth, so
unsigned requests get 403 before reaching the app. Errors return specific
codes without internals; full detail goes to CloudWatch Logs.

## 8. Configuration (env)

Key settings (see [.env.example](../.env.example)): `AWS_REGION`, `AWS_PROFILE`,
`BEDROCK_LLM_MODEL_ID`, `BEDROCK_EMBED_MODEL_ID`, `BEDROCK_EMBED_DIM`,
`VECTOR_BACKEND` (`local` | `s3vectors`), `S3_VECTOR_BUCKET`, `S3_VECTOR_INDEX`,
`RETRIEVAL_TOP_K`, `CHUNK_SIZE`, `CHUNK_OVERLAP`, `LLM_TEMPERATURE`,
`LLM_MAX_TOKENS`, `HOST`, `PORT`, `CORS_ALLOW_ORIGINS`.

MCP sources: `MCP_SERVERS_JSON` or `MCP_SERVERS_FILE`,
`MCP_INGEST_API_ENABLED` (default off), `MCP_ALLOW_STDIO` (default off; never
set on Lambda), `MCP_ALLOW_PRIVATE_NETWORK` (default off), `MCP_SSM_PREFIX`
(default `/wayfinder/mcp/`).

Evaluation: `EVAL_JUDGE_MODEL_ID` (default `us.amazon.ergo-1.0`),
`EVAL_JUDGE_SAMPLES` (default 3), `EVAL_JUDGE_MAX_TOKENS` (default 4000).

## 9. Quality evaluation

[ADR 0008](adr/0008-llm-judge-evaluation.md), [evals/README.md](../evals/README.md).

| Aspect | Design |
| --- | --- |
| Dataset | 30 questions: 24 answerable with an expected source, 6 not covered by the knowledge base |
| Judge | Amazon Ergo, separate from the generator; anchored 1–5 rubric; inputs fenced as untrusted; median of 3 samples |
| Gates | Recall@k ≥ 80%, groundedness ≥ 4.0, relevance ≥ 4.0, abstention ≥ 80%, false abstention ≤ 15%, zero judge errors |
| Runs | **Eval** workflow: allowlisted users only (`EVAL_ALLOWED_ACTORS`), then reviewer approval, then a Bedrock-only role; about $0.15–0.30 per run |
| Calibration | `--export-labels` / `--calibrate` compare the judge with human labels |

## 10. Deployment view

| Environment | Runtime |
| --- | --- |
| Local | `uvicorn backend.app.main:app`, `VECTOR_BACKEND=local`; needs only Bedrock access. |
| AWS | Lambda `wayfinder-api` (container image from ECR, Python 3.14, x86_64) on alias `live`, behind a Function URL with `AWS_IAM` auth; `VECTOR_BACKEND=s3vectors`. |

**Infrastructure** (Terraform, [ADR 0007](adr/0007-lambda-deployment-and-guarded-cd.md)):

| Stack | Contents | Applied by |
| --- | --- | --- |
| `deploy/lambda` | ECR, execution role, log group, function, alias, URL | Deploy workflow |
| `deploy/bootstrap` | OIDC provider; deploy, plan and eval roles; permissions boundary; state bucket, audit trail and alert; account baseline | Admin, manually |

**Delivery:** GitHub Actions assumes the deploy role via OIDC (15-minute
credentials). The role trusts only the reviewer-gated `production`
environment, which deploys only from `main`. Deploys run in two phases and
refuse any plan that deletes or replaces a resource. A weekly drift check uses
a read-only plan role.

## 11. Security & cost

| Area | Control |
| --- | --- |
| Access | Function URL requires SigV4 (`AWS_IAM`); CORS off by default; no static AWS keys. |
| Untrusted input | Retrieved text fenced as untrusted; outbound fetches HTTPS-only, public-IP pinned (SSRF), size/count/time capped; read-only MCP tools only; MCP secrets as SSM references. |
| Least privilege | Scoped execution role capped by a permissions boundary; deploy role cannot delete, cannot exceed or remove the boundary; separate plan and eval roles. |
| Pipeline | Reviewer-gated deploys; Eval limited to allowlisted users; protected `main` (PR + CI); Actions pinned to SHAs; CI runs ruff, pytest, bandit, pip-audit, gitleaks, actionlint, `terraform test`, TFLint, Checkov. |
| State & audit | Versioned, private, TLS-only state bucket; CloudTrail data events with a tamper alert; account-wide trail and IAM Access Analyzer. |
| Exposure | Function URL masked in public CI logs; a previously leaked URL was retired by replacing the function. |
| Encryption | AWS-managed keys. No customer-managed KMS key or GuardDuty, by decision (zero fixed cost). |
| Cost | ~$0.20/month at current usage, mostly ECR storage. Bulk embedding is the main variable cost. |

## 12. Known limitations / future work

- No re-ranking; pure vector top-k. Could add a reranker or hybrid (keyword +
  vector) search.
- Titan embeds serially — parallelize for large corpora.
- Judge scores are not yet calibrated against human labels
  ([evals/README.md](../evals/README.md)).
- No response caching.
- No ECR lifecycle rule yet; image storage grows with each deploy.
- Live MCP tool calls at answer time are out of scope.

See the Architecture Decision Records in [docs/adr/](adr/) for the rationale
behind these choices.
