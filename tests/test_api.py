from __future__ import annotations

from backend.app import rag


def test_health(app_client):
    assert app_client.get("/api/health").json()["status"] == "ok"


def test_ingest_is_idempotent(app_client):
    first = app_client.post("/api/ingest/local").json()
    second = app_client.post("/api/ingest/local").json()
    assert first["chunks"] == second["chunks"] > 0
    from backend.app.vectorstore import get_vector_store

    store = get_vector_store()
    hits = store.search(rag.embed_text("aws access"), top_k=50)
    keys = [(h.metadata["source"], h.metadata["chunk"]) for h in hits]
    assert len(keys) == len(set(keys)) == first["chunks"]


def test_chat_returns_answer_and_sources(app_client):
    app_client.post("/api/ingest/local")
    body = app_client.post("/api/chat", json={"question": "How do I get AWS access?"}).json()
    assert body["answer"] == "stub answer"
    assert body["sources"]


def test_chat_validation(app_client):
    assert app_client.post("/api/chat", json={"question": "   "}).status_code == 422
    assert app_client.post("/api/chat", json={"question": "x" * 2001}).status_code == 422


def test_chat_error_does_not_leak_internals(app_client, monkeypatch):
    app_client.post("/api/ingest/local")

    def boom(*_):
        raise RuntimeError("AccessDeniedException arn:aws:iam::123456789012:role/secret")

    monkeypatch.setattr(rag, "chat", boom)
    resp = app_client.post("/api/chat", json={"question": "hi"})
    assert resp.status_code == 502
    assert "arn:aws" not in resp.text


def test_ingest_urls_rejects_internal_targets(app_client):
    resp = app_client.post(
        "/api/ingest/urls", json={"urls": ["http://169.254.169.254/latest/meta-data/"]}
    ).json()
    assert resp["chunks"] == 0
    assert resp["ingested"] == []
    assert "non-public" in resp["errors"][0]["error"]


def test_ingest_urls_rejects_bad_category(app_client):
    resp = app_client.post("/api/ingest/urls", json={"urls": ["https://example.com"], "category": "../x"})
    assert resp.status_code == 422
