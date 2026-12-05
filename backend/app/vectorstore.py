"""Vector store abstraction.

Two backends are supported:

* ``s3vectors`` – Amazon S3 Vectors (native AWS vector storage).
* ``local``     – a JSON file + numpy cosine similarity, for dev without AWS.

Both expose the same small interface: ``ensure_ready``, ``upsert`` and
``search``.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import boto3
import numpy as np
from botocore.exceptions import ClientError

from .config import settings


@dataclass
class Chunk:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    id: str = ""

    def __post_init__(self) -> None:
        # Deterministic id from (source, chunk index) so re-ingesting the same
        # document overwrites its previous vectors instead of duplicating them.
        # S3 Vectors PutVectors overwrites on key collision; the local store
        # upserts by id. Falls back to a random id when no source is known.
        if not self.id:
            source = self.metadata.get("source")
            if source is not None:
                raw = f"{source}#{self.metadata.get('chunk', 0)}"
                self.id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
            else:
                self.id = uuid.uuid4().hex


@dataclass
class SearchHit:
    text: str
    score: float
    metadata: dict[str, Any]


class VectorStore(Protocol):
    def ensure_ready(self) -> None: ...
    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None: ...
    def search(self, embedding: list[float], top_k: int) -> list[SearchHit]: ...


# ── Local JSON / numpy fallback ──────────────────────────────────────────────
class LocalVectorStore:
    def __init__(self, path: Path):
        self.path = path
        self._records: dict[str, dict[str, Any]] = {}
        self._matrix: np.ndarray | None = None  # cached, row-normalized
        self._loaded = False

    def ensure_ready(self) -> None:
        if self._loaded:
            return
        if self.path.exists():
            raw = json.loads(self.path.read_text() or "[]")
            for rec in raw:
                # Re-key by deterministic id: collapses duplicates left behind by
                # older versions that assigned a random id on every ingest.
                key = Chunk(text=rec["text"], metadata=rec.get("metadata", {})).id
                rec["id"] = key
                self._records[key] = rec
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._loaded = True

    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError(f"{len(chunks)} chunks but {len(embeddings)} embeddings")
        self.ensure_ready()
        # Drop stale chunks of any re-ingested source (e.g. a doc that shrank).
        sources = {c.metadata.get("source") for c in chunks} - {None}
        if sources:
            self._records = {
                k: r for k, r in self._records.items() if r["metadata"].get("source") not in sources
            }
        for chunk, vector in zip(chunks, embeddings, strict=True):
            self._records[chunk.id] = {
                "id": chunk.id,
                "vector": vector,
                "text": chunk.text,
                "metadata": chunk.metadata,
            }
        self._matrix = None
        # Atomic write: never leave a half-written store if the process dies.
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(list(self._records.values())))
        tmp.replace(self.path)

    def search(self, embedding: list[float], top_k: int) -> list[SearchHit]:
        self.ensure_ready()
        if not self._records:
            return []
        records = list(self._records.values())
        if self._matrix is None:
            m = np.asarray([r["vector"] for r in records], dtype=np.float32)
            norms = np.linalg.norm(m, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            self._matrix = m / norms
        q = np.asarray(embedding, dtype=np.float32)
        qn = np.linalg.norm(q)
        if qn == 0:
            return []
        scores = self._matrix @ (q / qn)
        k = min(top_k, len(records))
        idx = np.argpartition(-scores, k - 1)[:k]
        idx = idx[np.argsort(-scores[idx])]
        return [
            SearchHit(text=records[i]["text"], score=float(scores[i]), metadata=records[i]["metadata"])
            for i in idx
        ]


# ── Amazon S3 Vectors backend ────────────────────────────────────────────────
class S3VectorsStore:
    def __init__(self, bucket: str, index: str, dim: int):
        self.bucket = bucket
        self.index = index
        self.dim = dim
        session = boto3.Session(
            profile_name=settings.aws_profile or None,
            region_name=settings.aws_region,
        )
        self._client = session.client("s3vectors")
        self._ready = False

    def ensure_ready(self) -> None:
        # Idempotent create calls are only needed once per execution
        # environment; doing them on every chat request adds two control-plane
        # round trips (and IAM create permissions) to the hot path.
        if self._ready:
            return
        try:
            self._client.create_vector_bucket(vectorBucketName=self.bucket)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("ConflictException", "BucketAlreadyOwnedByYou"):
                raise
        try:
            self._client.create_index(
                vectorBucketName=self.bucket,
                indexName=self.index,
                dataType="float32",
                dimension=self.dim,
                distanceMetric="cosine",
                metadataConfiguration={"nonFilterableMetadataKeys": ["text"]},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConflictException":
                raise
        self._ready = True

    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        self.ensure_ready()
        vectors = [
            {
                "key": chunk.id,
                "data": {"float32": [float(x) for x in vector]},
                "metadata": {**chunk.metadata, "text": chunk.text},
            }
            for chunk, vector in zip(chunks, embeddings, strict=True)
        ]
        # S3 Vectors accepts up to 500 vectors per PutVectors call.
        for i in range(0, len(vectors), 500):
            self._client.put_vectors(
                vectorBucketName=self.bucket,
                indexName=self.index,
                vectors=vectors[i : i + 500],
            )
        # New vectors are written first, then stale ones removed, so a source
        # is never missing from the index mid-ingest.
        sources = {c.metadata.get("source") for c in chunks} - {None}
        self.delete_stale(sources, keep_keys={c.id for c in chunks})

    def delete_stale(self, sources: set[str], keep_keys: set[str]) -> int:
        """Delete vectors of ``sources`` whose key is not in ``keep_keys``.

        PutVectors overwrites matching keys, but when a document shrinks its
        old trailing chunks (and any random-uuid keys written by older
        versions) would otherwise stay searchable forever.
        """
        if not sources:
            return 0
        stale: list[str] = []
        kwargs: dict[str, Any] = {
            "vectorBucketName": self.bucket,
            "indexName": self.index,
            "returnMetadata": True,
            "maxResults": 1000,
        }
        while True:
            page = self._client.list_vectors(**kwargs)
            for item in page.get("vectors", []):
                source = (item.get("metadata") or {}).get("source")
                if source in sources and item["key"] not in keep_keys:
                    stale.append(item["key"])
            token = page.get("nextToken")
            if not token:
                break
            kwargs["nextToken"] = token
        # DeleteVectors accepts up to 500 keys per call.
        for i in range(0, len(stale), 500):
            self._client.delete_vectors(
                vectorBucketName=self.bucket, indexName=self.index, keys=stale[i : i + 500]
            )
        return len(stale)

    def search(self, embedding: list[float], top_k: int) -> list[SearchHit]:
        resp = self._client.query_vectors(
            vectorBucketName=self.bucket,
            indexName=self.index,
            queryVector={"float32": [float(x) for x in embedding]},
            topK=top_k,
            returnMetadata=True,
            returnDistance=True,
        )
        hits: list[SearchHit] = []
        for item in resp.get("vectors", []):
            meta = dict(item.get("metadata", {}))
            text = meta.pop("text", "")
            distance = item.get("distance", 1.0)
            hits.append(SearchHit(text=text, score=1.0 - distance, metadata=meta))
        return hits


@lru_cache(maxsize=1)
def get_vector_store() -> VectorStore:
    if settings.vector_backend == "s3vectors":
        return S3VectorsStore(
            bucket=settings.s3_vector_bucket,
            index=settings.s3_vector_index,
            dim=settings.bedrock_embed_dim,
        )
    return LocalVectorStore(settings.local_store_abspath)
