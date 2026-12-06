---
name: wayfinder-maintainer
description: Maintain Wayfinder's AWS infrastructure, CI/CD, security posture, RAG evaluation, architecture docs and releases. Use for Terraform changes under deploy/, GitHub workflow changes, running or changing the eval, updating docs/ADRs, regenerating the architecture diagram or GIF, and cutting a release.
---

# Wayfinder maintainer

Ready-to-use prompts for each task are in [prompts.md](prompts.md).

## Rules

- **Ship through pull requests.** `main` is protected and needs a PR with
  green checks: python, terraform (lambda), terraform (bootstrap), checkov,
  secrets and sast. Branch names: `feat/`, `fix/`, `docs/`, `chore/`.
- **Apply through GitHub workflows, not from a laptop.** The Deploy workflow
  applies `deploy/lambda`. Only `deploy/bootstrap` is applied by an admin, and
  only for changes to IAM, state or audit resources.
- **Never destroy.** Deploy refuses any plan that deletes or replaces a
  resource. To retire a resource, rename it, for example with the
  `function_name` variable. Plan first and confirm the plan shows 0 to destroy.
- **The repo is public.** Mask the Function URL and never print secrets or
  account details in logs, docs or PRs.
- **Cost:** no fixed-cost services such as a customer-managed KMS key or
  GuardDuty unless asked. The baseline is about $0.20/month. Give a cost for
  every new resource.
- **Docs:** keep them professional and short. Prefer tables, and update
  `docs/architecture.md`, the ADRs and the READMEs in the same PR as the change.
- **Commits:** do not add tool-attribution trailers or footers.
- **Releases:** every new feature merged to `main` gets its own release (see
  Release below).

## Controls to preserve

| Area | Control |
| --- | --- |
| IAM | The deploy role trusts only `environment:production`, has no `Delete*`, `Detach*` or `Revoke*` actions, and may write the Lambda role only with the `wayfinder-lambda-boundary` permissions boundary attached. The plan role is read-only and trusts only `main`. The eval role is Bedrock-only. |
| State | S3 backend with `use_lockfile`, versioned, SSE-S3 and TLS-only. CloudTrail data events plus an EventBridge tamper alert. |
| CI | Actions pinned to commit SHAs (Dependabot bumps them). `terraform test`, TFLint and Checkov run on every PR. Any Checkov skip needs an inline justification. |
| Eval | Only users in `EVAL_ALLOWED_ACTORS` can start it. A reviewer approves the `production` environment before any Bedrock call. |

## Workflows

**Terraform change**
1. Edit the stack and add or extend tests in `deploy/<stack>/tests/`.
2. Run `terraform fmt`, `init -backend=false`, `validate` and `test` for each
   stack. Run Checkov.
3. Open a PR. After merge, run Deploy and approve the review. For bootstrap,
   an admin applies after reading the plan.

**Eval**
1. To change the dataset or rubric, edit `evals/dataset.jsonl` or
   `scripts/eval.py` and run `python -m pytest tests/test_eval.py`.
2. Run it from Actions → **Eval**. It costs about $0.15–0.30 per run.
3. The judge is Amazon Ergo (`us.amazon.ergo-1.0`). It takes no
   `temperature`, so each answer is judged 3 times and the median is used.
   Keep the judge model different from the generator.

**Architecture diagram**
Run `python scripts/make_architecture.py <icons node_modules> docs/architecture.html --gif docs/architecture.gif --browser <chromium>`.
`NODE_STEPS` and `EDGE_STEPS` must stay in step with the nodes, edges and
steps.

**Release (required after every feature)**
Whenever a `feat` change lands on `main`, cut a release straight away; do
not batch it with later work.
1. Confirm CI on `main` is green.
2. Run Actions → **Release (CalVer)**. It tags `YYYY.MM.N` and writes notes
   from the merged PRs.
3. Edit the notes: list any commits made directly to `main` since the last
   tag under "Also included".
Fixes, docs and chores ride along with the next feature release unless they
are urgent.
