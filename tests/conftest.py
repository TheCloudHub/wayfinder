"""Shared fixtures: Bedrock is faked, the local vector store lives in tmp_path."""
from __future__ import annotations

import hashlib
import re

import pytest


def fake_embed(text: str) -> list[float]:
    """Deterministic bag-of-words embedding: no AWS calls in tests."""
    vec = [0.0] * 64
    for word in re.findall(r"\w+", text.lower()):
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1.0  # noqa: S324
    return vec


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app import ingest, main, rag, vectorstore
    from backend.app.config import settings

    monkeypatch.setattr(settings, "vector_backend", "local")
    monkeypatch.setattr(settings, "local_store_path", str(tmp_path / "store.json"))
    vectorstore.get_vector_store.cache_clear()
    monkeypatch.setattr(ingest, "embed_batch", lambda ts: [fake_embed(t) for t in ts])
    monkeypatch.setattr(rag, "embed_text", fake_embed)
    monkeypatch.setattr(rag, "chat", lambda system, user: "stub answer")
    yield TestClient(main.app)
    vectorstore.get_vector_store.cache_clear()
