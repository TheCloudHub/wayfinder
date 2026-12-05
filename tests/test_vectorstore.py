from __future__ import annotations

import json

from backend.app.vectorstore import Chunk, LocalVectorStore


def _chunk(source: str, i: int, text: str = "t") -> Chunk:
    return Chunk(text=text, metadata={"source": source, "chunk": i})


def test_chunk_id_is_deterministic():
    assert _chunk("a.md", 0).id == _chunk("a.md", 0).id
    assert _chunk("a.md", 0).id != _chunk("a.md", 1).id
    assert _chunk("a.md", 0).id != _chunk("b.md", 0).id


def test_reingest_does_not_duplicate(tmp_path):
    store = LocalVectorStore(tmp_path / "s.json")
    chunks = [_chunk("a.md", 0), _chunk("a.md", 1)]
    store.upsert(chunks, [[1.0, 0.0], [0.0, 1.0]])
    store.upsert(chunks, [[1.0, 0.0], [0.0, 1.0]])
    assert len(json.loads((tmp_path / "s.json").read_text())) == 2


def test_reingest_drops_stale_chunks_of_same_source(tmp_path):
    store = LocalVectorStore(tmp_path / "s.json")
    store.upsert([_chunk("a.md", 0), _chunk("a.md", 1), _chunk("b.md", 0)], [[1, 0], [0, 1], [1, 1]])
    store.upsert([_chunk("a.md", 0, "new")], [[1, 0]])  # a.md shrank to 1 chunk
    sources = sorted((h.metadata["source"], h.metadata["chunk"]) for h in store.search([1, 1], 10))
    assert sources == [("a.md", 0), ("b.md", 0)]


def test_legacy_duplicate_records_are_collapsed_on_load(tmp_path):
    rec = {"vector": [1.0, 0.0], "text": "t", "metadata": {"source": "a.md", "chunk": 0}}
    path = tmp_path / "s.json"
    path.write_text(json.dumps([{**rec, "id": "r1"}, {**rec, "id": "r2"}]))
    store = LocalVectorStore(path)
    assert len(store.search([1.0, 0.0], 10)) == 1


def test_search_ranks_by_cosine(tmp_path):
    store = LocalVectorStore(tmp_path / "s.json")
    store.upsert(
        [_chunk("x", 0), _chunk("y", 0), _chunk("z", 0)],
        [[1.0, 0.0], [0.7, 0.7], [0.0, 1.0]],
    )
    hits = store.search([1.0, 0.1], top_k=2)
    assert [h.metadata["source"] for h in hits] == ["x", "y"]
    assert hits[0].score > hits[1].score
    assert store.search([0.0, 0.0], 2) == []


def test_search_empty_store(tmp_path):
    assert LocalVectorStore(tmp_path / "none.json").search([1.0], 5) == []
