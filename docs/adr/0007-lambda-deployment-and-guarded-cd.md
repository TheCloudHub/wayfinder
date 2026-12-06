# ADR 0007 — Serverless deployment on Lambda with a guarded CD pipeline

- **Status:** Accepted
- **Date:** 2026-09-21 (updated 2026-12-06)

## Context

Wayfinder is a low-traffic internal tool. It should cost close to nothing when
idle, have no servers to patch, and be deployable from GitHub without
long-lived AWS keys. Its dependencies exceed the Lambda zip limit. The
pipeline must not be able to grant itself more permissions or damage
production through a bad plan.

## Decision

**Runtime**

- AWS Lambda running a **container image** from Amazon ECR (Python 3.14,
  x86_64, 1024 MB, 60 s timeout, no provisioned concurrency by default). The
  FastAPI app is adapted to Lambda with **Mangum**.
- A **Lambda Function URL** on the `live` alias, with `AWS_IAM` auth by
  default, so callers must send SigV4-signed requests. CORS is off unless
  specific origins are configured.
- A least-privilege execution role: Amazon foundation models plus this
  account's inference profiles, this project's vector bucket, and the MCP SSM
  prefix only when MCP is configured.

**Delivery**

- GitHub Actions assumes an **IAM deploy role via OIDC**, with 15-minute
  credentials and no stored keys.
- The deploy role and the OIDC provider live in `deploy/bootstrap`, which an
  **admin applies manually**. The pipeline therefore can't change its own
  permissions.
- `deploy/lambda` is applied in two phases: infrastructure first, then a new
  image build and the function update.
- **Terraform state** for both stacks is in one versioned, encrypted S3 bucket
  with native lockfiles (no DynamoDB). `deploy/lambda` uses
  `wayfinder/lambda.tfstate`. `deploy/bootstrap` uses
  `bootstrap/terraform.tfstate` (moved from local state on 2026-12-05). The
  deploy role can read and write **only** the Lambda key and its lockfile.
  The bootstrap key is admin-only, and the role can't add a bucket policy to
  change that. So the pipeline can't tamper with the state of its own
  permissions either.
- **Guardrails** (added 2026-12 after a near miss):
  - Phase 1 passes the image that is already deployed. An empty image used to
    plan the destruction of the function, its alias and its URL.
  - Both phases refuse to apply any plan that deletes or replaces a resource.
  - Images are built for `linux/amd64` without provenance or SBOM
    attestations, because Lambda rejects multi-manifest indexes.
  - The Function URL is masked in logs and marked as a sensitive Terraform
    output, because the repository and its Actions logs are public.
- Releases use CalVer (`YYYY.MM.N`) and are cut by the Release workflow.

## Consequences

- Costs almost nothing when idle. Cold starts are the trade-off; set
  `provisioned_concurrency` if they matter.
- No public unauthenticated endpoint. Browser use needs a signing proxy or a
  deliberate switch to `NONE`, and the MCP ingest API can't be enabled with
  `NONE`.
- A deploy that would delete or replace infrastructure fails loudly instead of
  taking production down. A deliberate replacement needs a manual apply.
- Changing deploy-role permissions takes an admin bootstrap run, which is
  intentional friction.
- **Hardening (2026-12-06), following AWS Prescriptive Guidance for
  Terraform:**
  - The deploy role trusts only the `production` environment's OIDC subject,
    and that environment requires a reviewer. It holds no `Delete*`,
    `Detach*` or `Revoke*` actions, so IAM enforces the no-destroy guard too.
  - A separate read-only **plan role**, assumable only from `main`, runs a
    weekly drift check (`plan -detailed-exitcode`).
  - Bootstrap now owns the state bucket: versioning, a TLS-only bucket policy,
    Block Public Access, bucket-owner-enforced ownership and a 90-day
    noncurrent-version lifecycle. The pipeline can no longer create or
    reconfigure it.
  - A CloudTrail data-events trail logs state object access; an EventBridge
    rule alerts (SNS) when anyone but the pipeline roles writes or deletes
    the Lambda state or its lock.
  - Both providers set `allowed_account_ids` and `default_tags`; Terraform
    `>= 1.11`; provider lock files are committed and CI inits with
    `-lockfile=readonly`. CI adds `terraform test`, TFLint and Checkov.
  - ECR tags are immutable; a redeploy of an existing tag reuses the image.
  - The deploy role can create or change the Lambda execution role only
    while it carries the `wayfinder-lambda-boundary` permissions boundary,
    may attach only the two Lambda execution managed policies, may pass the
    role only to Lambda, and is explicitly denied removing or editing the
    boundary. This closes the escalation path "write an admin policy onto
    the Lambda role, then run code with it".
  - The Eval workflow uses its own Bedrock-only role; the deploy role lost
    its Bedrock permissions. Only allowlisted users (`EVAL_ALLOWED_ACTORS`)
    may start it.
  - Account baseline (zero cost): a multi-Region management-events trail and
    an IAM Access Analyzer. GuardDuty is **not** enabled, to stay at zero
    fixed cost (about $1-4/month at this size); enable it if the account
    grows.
  - GitHub: Actions pinned to commit SHAs (Dependabot keeps them current),
    `main` protected by a ruleset (pull request, required CI checks, no force
    push or deletion), and the `production` environment deploys only from
    `main` after a reviewer approves.
- **URL rotation (2026-12-06).** The Function URL appeared in three public
  Deploy logs from before masking. It was retired by renaming the function to
  `wayfinder-api` (Terraform `function_name`, repo variable `FUNCTION_NAME`),
  applied once by an admin because Deploy refuses deletes. Repeat this
  procedure if a URL leaks again.
- **Decision: no customer-managed KMS key.** State, audit logs, ECR and logs
  use AWS-managed encryption (SSE-S3 / service defaults), keeping fixed cost
  at zero. A CMK (about $1/month) would add key-level access control and KMS
  audit records; revisit if the state ever holds secrets. The alert topic is
  therefore unencrypted (EventBridge cannot publish to an `aws/sns`-encrypted
  topic); alerts carry only event metadata.

## Alternatives considered

- **ECS Fargate or App Runner:** always-on cost and more to operate for a
  low-traffic tool.
- **API Gateway in front of Lambda:** adds routing, throttling and auth
  options that aren't needed yet. A Function URL with `AWS_IAM` is simpler
  and cheaper. API Gateway can be added later without code changes, because
  Mangum supports both.
- **Long-lived access keys in GitHub secrets:** rejected in favour of OIDC.
- **Pipeline-managed bootstrap:** rejected. The pipeline would be able to
  escalate its own permissions.
