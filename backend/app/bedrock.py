"""AWS Bedrock clients for embeddings and chat generation.

Uses the boto3 ``bedrock-runtime`` client directly so the system works even
when higher-level LangChain integrations lag behind new model versions.

Retries are delegated to botocore's built-in retry handler (``adaptive`` mode),
which only retries transient/throttling errors and applies client-side rate
limiting. Stacking an extra retry decorator on top would multiply attempts and
also retry non-retryable errors such as ``AccessDeniedException`` or
``ValidationException``.
"""
from __future__ import annotations

import json
from functools import lru_cache

import boto3
from botocore.config import Config

from .config import settings


@lru_cache(maxsize=1)
def _bedrock_runtime():
    session = boto3.Session(
        profile_name=settings.aws_profile or None,
        region_name=settings.aws_region,
    )
    return session.client(
        "bedrock-runtime",
        config=Config(
            retries={"max_attempts": 5, "mode": "adaptive"},
            connect_timeout=5,
            read_timeout=60,
        ),
    )


def embed_text(text: str) -> list[float]:
    """Return an embedding vector for a single piece of text (Titan v2)."""
    body = json.dumps(
        {
            "inputText": text,
            "dimensions": settings.bedrock_embed_dim,
            # Unit-length vectors; AWS recommends normalized output for RAG /
            # cosine similarity. Explicit so queries and docs always match.
            "normalize": True,
        }
    )
    resp = _bedrock_runtime().invoke_model(
        modelId=settings.bedrock_embed_model_id,
        body=body,
        accept="application/json",
        contentType="application/json",
    )
    payload = json.loads(resp["body"].read())
    return payload["embedding"]


def embed_batch(texts: list[str]) -> list[list[float]]:
    """Embed a list of texts. Titan embeds one input at a time."""
    return [embed_text(t) for t in texts]


_UNSET = object()


def chat(
    system_prompt: str,
    user_prompt: str,
    *,
    model_id: str | None = None,
    temperature: float | None | object = _UNSET,
    max_tokens: int | None = None,
) -> str:
    """Generate text with the Bedrock Converse API.

    Defaults to the app's generation model and settings. ``temperature=None``
    omits the field, for models that reject it (e.g. reasoning models such as
    Amazon Ergo). Reasoning blocks are ignored; only text parts are returned.
    """
    config: dict = {"maxTokens": max_tokens or settings.llm_max_tokens}
    temp = settings.llm_temperature if temperature is _UNSET else temperature
    if temp is not None:
        config["temperature"] = temp
    resp = _bedrock_runtime().converse(
        modelId=model_id or settings.bedrock_llm_model_id,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": user_prompt}]}],
        inferenceConfig=config,
    )
    parts = resp["output"]["message"]["content"]
    return "".join(p.get("text", "") for p in parts).strip()
