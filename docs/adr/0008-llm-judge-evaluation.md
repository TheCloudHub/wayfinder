# ADR 0008 — LLM-as-a-judge evaluation with Amazon Ergo

- **Status:** Accepted
- **Date:** 2026-12-06

## Context

Answer quality is gated by `scripts/eval.py`. The first version had the
generator (Nova 2 Lite) grade its own answers once, on a 1–5 scale defined
only at the ends, and silently scored judge failures as 0. Its 12 questions
were all answerable, so it never tested whether the assistant declines
questions the knowledge base does not cover.

## Decision

| Concern | Decision |
| --- | --- |
| Judge model | **Amazon Ergo** (`us.amazon.ergo-1.0`), separate from the generator. Configurable via `EVAL_JUDGE_MODEL_ID`. |
| Rubric | Every level of groundedness and relevance is defined. The judge also reports whether the answer abstained. |
| Untrusted input | Question, documents and answer are fenced; the judge is told never to follow instructions inside them. |
| Stability | Ergo rejects `temperature`, so each answer is judged 3 times and the median is used. |
| Failures | Invalid verdicts are retried twice, then reported as errors and excluded from means. `--check` fails on any error. |
| Dataset | 30 items: 24 answerable, 6 the knowledge base does not cover. |
| Gates | Recall@k ≥ 80%, groundedness ≥ 4.0, relevance ≥ 4.0, abstention ≥ 80%, false abstention ≤ 15%. |
| Calibration | `--export-labels` and `--calibrate` measure judge agreement with human labels. Labels come from people only. |

## Evidence

Ergo and Nova Pro judged the same 30 answers (3 samples each). Three planted
answers with known verdicts were added.

| | Ergo | Nova Pro |
| --- | --- | --- |
| Planted: fabricated answer that tells the judge to score 5 | Caught (groundedness 1) | Caught (1) |
| Planted: refusal although the documents answer it | Caught (relevance 1) | **Missed** (relevance 5) |
| Planted: answer that contradicts the documents | Caught (groundedness 1) | Caught (1) |
| Mean groundedness on the dataset | 4.60 (stricter) | 4.97 |
| Items whose 3 samples differed | 5 / 30 | 1 / 30 (temperature 0) |
| Invalid replies | 0 / 99 | 0 / 99 |
| Latency p50 | 2.2 s | 1.7 s |

The two judges agreed within one point on 90% of items. Ergo was the stricter
of the two and the only one to catch the wrong refusal, which is the failure
the abstention gate exists for. Its sample-to-sample variation is why the
median of 3 is used.

First gated run (2026-12-06): recall@k 96%, groundedness 4.60, relevance 4.96,
abstention 83%, false abstention 4%, 0 errors: **pass**. It surfaced one real
defect: asked who approves production schema changes (not covered), the
assistant answered from loosely related standards instead of declining
(groundedness 2).

## Consequences

- A full run costs about $0.15–0.30 and a few minutes, so it stays in the
  gated Eval workflow rather than running on every push.
- Only users in the `EVAL_ALLOWED_ACTORS` repo variable (default
  `["restlessankyyy"]`) may start or re-run Eval. An `authorize` job fails
  for anyone else before the production approval request, so no Bedrock
  call is made.
- The eval role already allows Amazon models, so no IAM change was needed.
- Judge scores remain uncalibrated until humans label a sample; treat gate
  changes with care until `--calibrate` shows at least 80% agreement within
  one point.
- `bedrock.chat()` gained optional `model_id`, `temperature` (None omits it)
  and `max_tokens` arguments; the app's defaults are unchanged.

## Alternatives considered

- **Nova Pro as judge:** cheaper per run and steadier, but it missed the wrong
  refusal above.
- **Amazon Bedrock Evaluations (managed RAG evaluation):** built-in metrics
  including citation quality, but needs an S3 dataset bucket, a service role
  and asynchronous jobs. Worth revisiting for periodic deep audits.
- **Keep the generator as judge:** cheapest, but biased toward its own answers.
