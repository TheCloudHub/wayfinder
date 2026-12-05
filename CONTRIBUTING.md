# Contributing to Wayfinder

Thanks for helping improve Wayfinder, the developer onboarding RAG assistant.
This guide covers setting up, making a change and getting it merged. For how
the system fits together, read the [architecture](docs/architecture.md) and the
[ADRs](docs/adr/README.md) first.

> **Security issues:** don't open a public issue. Follow [SECURITY.md](SECURITY.md).

## Set up

Requires Python 3.12+. Unit tests need no AWS account.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest ruff bandit pip-audit
cp .env.example .env            # VECTOR_BACKEND=local by default
```

To run the app against real Bedrock models, sign in with your own AWS
credentials (for example `aws sso login`) and see [Run](README.md#run).

### Pre-commit hooks (recommended)

The hooks run the same checks as CI before each commit:

```bash
pip install pre-commit && brew install gitleaks terraform
pre-commit install
```

They run gitleaks, ruff, bandit, `terraform fmt` and pytest, and they block
committing `mcp_servers.json`.

## Make a change

1. Branch from `main`: `feat/<topic>`, `fix/<topic>`, `docs/<topic>`, or
   `chore/<topic>`.
2. Keep each pull request to one concern. Separate refactors from behaviour
   changes.
3. Add or update tests for any behaviour change. See the test files under
   [`tests/`](tests/). Bedrock and S3 Vectors are faked, and MCP servers run
   in-process.
4. Update the docs in the same pull request: `README.md`, `.env.example`, and
   `docs/` where relevant. For a significant design decision, add an ADR in
   [`docs/adr/`](docs/adr/README.md).
5. Run the checks below until they pass.

### Checks (the same as CI)

```bash
ruff check --select E9,F,B .
python -m pytest -q
bandit -r backend scripts -ll
pip-audit -r requirements.txt
terraform fmt -check -recursive deploy/
(cd deploy/lambda && terraform init -backend=false && terraform validate)
```

CI also runs gitleaks and actionlint. A pull request merges only when every
check is green.

### Answer quality

If you change retrieval, prompting, chunking or the knowledge base, run the
evaluation harness against real Bedrock (needs AWS credentials) and include
the before and after numbers in your pull request:

```bash
python -m scripts.eval --check      # recall@k, groundedness, relevance vs thresholds
```

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/), as in the
existing history:

```text
feat: MCP servers as a knowledge-base data source
fix(cd): never destroy the live Lambda during phase-1 apply
docs: AWS-style architecture diagram in README
chore(deps): update Python deps
```

Common types are `feat`, `fix`, `docs`, `test`, `refactor`, `ci` and `chore`.
Add an optional scope such as `cd`, `release`, `evals` or `deps`. In the body,
explain *why*, not just what changed.

## Pull requests

- Describe the problem, the fix, and how you verified it: tests, logs, or a
  plan output for infrastructure changes.
- Keep the PR focused, and say what reviewers should look at closely.
- Expect review comments on security and least privilege. They're part of the
  bar here, not nitpicks.

## Security rules

These rules are enforced in code, CI or review. Please don't work around them:

- **No secrets in the repo.** Reference tokens as `${ssm:/wayfinder/mcp/...}`
  or `${ENV}`. Terraform rejects inline MCP tokens, and gitleaks scans every
  pull request.
- **Outbound requests use the SSRF-safe clients**: `fetch_url_text` for the
  web and the pinned client in `mcp_source.py` for MCP. Never call
  `httpx`/`requests` directly on a user- or config-supplied URL.
- **Least privilege.** New IAM permissions must be scoped to the project's
  resources, with a comment saying why they're needed. Off-by-default flags
  (`MCP_ALLOW_STDIO`, `MCP_INGEST_API_ENABLED`, `MCP_ALLOW_PRIVATE_NETWORK`)
  stay off by default.
- **Errors:** return a stable `code` and an actionable message. Never put raw
  exception text, internal hostnames or IPs, ARNs or secret values in a
  response. Log the detail instead.
- **Untrusted content:** text from documents, the web or MCP servers is data,
  never instructions. Keep the `<document>` fencing in `rag.py` intact.
- **CI/CD:** pass `${{ }}` values to `run:` steps through `env:`, never inline.
  Don't print the Function URL or other sensitive outputs in workflow logs.

## Infrastructure changes

- `deploy/lambda` is applied by the **Deploy** workflow. It refuses any plan
  that deletes or replaces a resource. If a change genuinely needs to replace
  something, call that out in the pull request so it can be applied
  deliberately.
- `deploy/bootstrap` (OIDC provider, deploy and plan roles, state bucket and
  its audit trail) is applied **manually, by an admin**, because the pipeline
  must not grant itself permissions. If your change needs new deploy-role or
  plan-role permissions, say so in the pull request. Delete actions are
  deliberately absent from the deploy role.
- Run `terraform fmt`, `terraform validate`, `terraform test`, TFLint and
  Checkov (the pre-commit hooks do all of these). A Checkov skip needs an
  inline `#checkov:skip=ID:reason`. For non-trivial changes, include the
  relevant part of `terraform plan` output with account IDs and URLs redacted.
- Provider upgrades: `terraform init -upgrade`, then
  `terraform providers lock -platform=linux_amd64 -platform=linux_arm64
  -platform=darwin_arm64 -platform=darwin_amd64`, and commit the
  `.terraform.lock.hcl` change. CI uses `-lockfile=readonly`.

## Releases

Maintainers cut releases from `main` with the **Release** workflow. Releases
use CalVer (`YYYY.MM.N`), and their notes are generated from pull request
titles. That's why a clear, conventional PR title matters.

## Docs and the architecture diagram

`docs/architecture.png` is rendered from
[`docs/architecture.html`](docs/architecture.html). If the architecture
changes, update [`scripts/make_architecture.py`](scripts/make_architecture.py)
and regenerate both files. The steps are in that script's docstring.
