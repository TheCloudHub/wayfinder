# ADR 0007 — Serverless deployment on Lambda with a guarded CD pipeline

- **Status:** Accepted
- **Date:** 2026-09-21 (updated 2026-12-05)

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
- **Known gap:** the GitHub `production` environment currently has no required
  reviewers, although the Deploy workflow's comments assume one. Add
  reviewers in the repository settings to enforce approval before AWS is
  touched.
- The deploy role still holds `lambda:DeleteFunction`, which a routine deploy
  never needs. Consider removing it in bootstrap.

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
