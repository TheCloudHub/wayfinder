# Evaluation

`scripts/eval.py` scores the RAG pipeline on `dataset.jsonl` with an LLM judge.

## Dataset

One JSON object per line.

| Field | Meaning |
| --- | --- |
| `question` | The user question. |
| `expected_source` | Knowledge-base file that should be retrieved (answerable items). |
| `answerable` | `false` for questions the knowledge base does not cover. The assistant must decline them. Default `true`. |

## Metrics and gates (`--check`)

| Metric | Scope | Gate |
| --- | --- | --- |
| Recall@k | Answerable | ≥ 80% |
| Groundedness (1–5) | All | ≥ 4.0 |
| Relevance (1–5) | Answerable | ≥ 4.0 |
| Abstention | Unanswerable, correctly declined | ≥ 80% |
| False abstention | Answerable, wrongly declined | ≤ 15% |
| Judge errors | All | 0 |

## Judge

- **Model:** `EVAL_JUDGE_MODEL_ID`, default Amazon Ergo (`us.amazon.ergo-1.0`). It differs from the generator, which avoids self-preference bias.
- **Rubric:** every score level is defined (`JUDGE_SYSTEM` in `scripts/eval.py`).
- **Untrusted input:** question, documents and answer are fenced. The judge is told never to follow instructions inside them.
- **Stability:** each answer is judged `EVAL_JUDGE_SAMPLES` times (default 3) and the median is used. Ergo does not accept `temperature`.
- **Failures:** invalid verdicts are retried twice, then reported as errors rather than scored.

## Human calibration

The judge is only trustworthy if it agrees with people. Labels must come from humans:

```bash
python -m scripts.eval --export-labels evals/labels.jsonl
# A person fills human_groundedness, human_relevance (1-5) and human_abstained (true/false).
python -m scripts.eval --calibrate evals/labels.jsonl
```

`--calibrate` re-judges the labelled items. It reports exact agreement, agreement within 1 point and mean absolute error for each score, plus agreement on abstention. Aim for at least 80% within 1 point before trusting a gate change.

## Cost

A full run is 30 answers × 3 judge samples, about $0.15–0.30 in Bedrock tokens. Run it through the gated **Eval** workflow, not on every push. Only users in the `EVAL_ALLOWED_ACTORS` repo variable (JSON list, default `["restlessankyyy"]`) may start or re-run it, and the production reviewer must approve before any Bedrock call.
