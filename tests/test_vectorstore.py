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


# ── S3 Vectors stale-chunk cleanup (boto3 client faked) ─────────────────────
class FakeS3Vectors:
    """In-memory stand-in for the s3vectors client with real paging limits."""

    def __init__(self, page_size: int = 2):
        self.vectors: dict[str, dict] = {}
        self.page_size = page_size
        self.delete_calls = 0

    def put_vectors(self, vectorBucketName, indexName, vectors):  # noqa: N803
        assert len(vectors) <= 500
        for v in vectors:
            self.vectors[v["key"]] = v

    def list_vectors(self, vectorBucketName, indexName, returnMetadata, maxResults, nextToken=None):  # noqa: N803
        keys = sorted(self.vectors)
        start = int(nextToken or 0)
        page = keys[start : start + self.page_size]
        out = {"vectors": [{"key": k, "metadata": self.vectors[k]["metadata"]} for k in page]}
        if start + self.page_size < len(keys):
            out["nextToken"] = str(start + self.page_size)
        return out

    def delete_vectors(self, vectorBucketName, indexName, keys):  # noqa: N803
        assert 1 <= len(keys) <= 500
        self.delete_calls += 1
        for k in keys:
            self.vectors.pop(k, None)


def _s3_store(fake):
    from backend.app.vectorstore import S3VectorsStore

    store = S3VectorsStore.__new__(S3VectorsStore)
    store.bucket, store.index, store.dim = "b", "i", 2
    store._client = fake
    store._ready = True
    return store


def test_s3_reingest_of_shorter_doc_deletes_trailing_chunks():
    fake = FakeS3Vectors(page_size=2)  # forces pagination
    store = _s3_store(fake)
    store.upsert([_chunk("a.md", i) for i in range(4)] + [_chunk("b.md", 0)], [[1, 0]] * 5)
    assert len(fake.vectors) == 5

    store.upsert([_chunk("a.md", 0, "shorter")], [[1, 0]])  # a.md shrank to 1 chunk

    remaining = sorted((v["metadata"]["source"], v["metadata"]["chunk"]) for v in fake.vectors.values())
    assert remaining == [("a.md", 0), ("b.md", 0)]  # b.md untouched


def test_s3_reingest_removes_legacy_random_id_keys():
    fake = FakeS3Vectors()
    fake.vectors["legacy-uuid"] = {"key": "legacy-uuid", "metadata": {"source": "a.md", "chunk": 0}}
    store = _s3_store(fake)
    store.upsert([_chunk("a.md", 0)], [[1, 0]])
    assert "legacy-uuid" not in fake.vectors
    assert len(fake.vectors) == 1


def test_s3_delete_is_batched_at_500():
    fake = FakeS3Vectors(page_size=1000)
    for i in range(1200):
        fake.vectors[f"old{i}"] = {"key": f"old{i}", "metadata": {"source": "a.md", "chunk": i}}
    store = _s3_store(fake)
    assert store.delete_stale({"a.md"}, keep_keys=set()) == 1200
    assert fake.delete_calls == 3 and not fake.vectors
