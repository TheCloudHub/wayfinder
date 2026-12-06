# Prompts

These are the prompts used to build and harden Wayfinder, rewritten so each
one can be reused as it stands. They are grouped by task, in the order they
were used.

## Infrastructure

1. **Best-practice review.** Review `deploy/` against AWS and HashiCorp
   guidance for production Terraform: state, locking, provider pinning, IAM,
   testing, scanning and drift. Report the gaps in a table with severity,
   effort and monthly cost.
2. **Fix the gaps.** Fix every small and medium gap from the review. Add a
   `terraform test` for each control. Open one PR.
3. **Cost check.** What does this change add to the monthly bill? List every
   new resource with its price.
4. **No KMS.** Use SSE-S3 everywhere. Do not create a customer-managed KMS
   key.
5. **Apply.** Apply bootstrap and set the repo variables it outputs. Then run
   Deploy through GitHub Actions and confirm the health check passes.
6. **Total cost.** What does the stack cost per month right now? Use Cost
   Explorer and the resource inventory, and break it down by service.

## Security

7. **Posture review.** Is the stack secure and hardened? Assess IAM
   escalation paths, the CI supply chain, state tampering, audit coverage and
   exposed endpoints. Rank the findings.
8. **Fix them.** Fix every finding:
   - add a permissions boundary to the Lambda role;
   - add a ruleset on `main`;
   - add an account trail and IAM Access Analyzer;
   - pin Actions to SHAs;
   - give the eval role its own Bedrock-only scope.

   Prove the escalation path is closed with the IAM policy simulator.
9. **Rotate a leaked URL.** A Function URL appeared in public CI logs. Create
   a new function under a new name, move traffic to it and delete the old one.
   Do not delete or replace anything else.
10. **Limit Eval.** Running Eval costs money. Only allowlisted users may start
    or re-run it, and the check must fail before any AWS call.

## Evaluation

11. **LLM-as-judge.** Rebuild `scripts/eval.py` around these practices:
    - an independent judge model;
    - an anchored rubric;
    - fenced, untrusted inputs;
    - repeated samples;
    - judge errors that fail the gate;
    - abstention cases;
    - calibration against human labels.
12. **Judge model.** Use Amazon Ergo as the judge. Check the AWS docs for
    its model ID, supported parameters and response format first.
13. **Compare judges.** Run Ergo and Nova Pro on the same answers, adding
    planted cases (an injection, a wrong refusal and a contradiction).
    Compare accuracy, stability, latency and cost.
14. **Run cost.** What did that Eval run cost? Use the CloudWatch
    `AWS/Bedrock` token metrics for each model.

## Docs and releases

15. **Docs.** Update the architecture doc, the ADRs and the READMEs for this
    change. Keep them professional and short, and prefer tables.
16. **Animated diagram.** Make the architecture diagram an animated GIF for
    the README: an overview frame, then one frame per step with that step's
    path highlighted.
17. **Release.** Create a release with notes grouped by area. Include
    commits pushed straight to `main` under "Also included".
18. **Release rule.** Create a release every time a new feature is merged
    to `main`.
