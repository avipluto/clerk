"""Memory: help docs and past tickets, found by meaning, each with its source and trust.

    help_centre      trust "store"     articles the store wrote; the only memories whose text reaches a customer
    resolved_ticket  trust "approved"  what was done on a past ticket (issue, rule, tools), resolved or approved
    resolved_ticket  trust "customer"  the words of a past ticket: used to find similar cases, never shown or quoted

Chroma is a search index, not a source of truth. It returns ids; the text and trust always come from
the Postgres row. A vector planted in Chroma, or a memory written by a customer, can therefore
never become something Clerk says, and no memory is ever a fact a tool can take (see verify.py).
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .db import Memory
from .helpdocs import DOCS


# ------------------------------------------------------------------ embeddings

class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    """OpenAI-compatible /v1/embeddings (Ollama's nomic-embed-text). The gateway has no embeddings route yet."""

    min_similarity = 0.62                    # calibrated on the evaluation set's questions

    def __init__(self, base_url: str, model: str = "nomic-embed-text", timeout_s: float = 60.0):
        self.base_url, self.model = base_url.rstrip("/"), model
        self._client = httpx.Client(timeout=timeout_s)
        self._cache: dict[str, list[float]] = {}

    def embed(self, texts: list[str]) -> list[list[float]]:
        todo = [t for t in dict.fromkeys(texts) if t not in self._cache]
        if todo:
            r = self._client.post(f"{self.base_url}/embeddings", json={"model": self.model, "input": todo})
            r.raise_for_status()
            for t, item in zip(todo, r.json()["data"]):
                self._cache[t] = item["embedding"]
        return [self._cache[t] for t in texts]


_STOP = set("the and you your are for can how what when where why who does did this that with from have has was "
             "there their our any all not but just its it's into out about will would could should".split())


class HashEmbedder:
    """Deterministic bag-of-words vectors, for tests: no model, no network."""

    min_similarity = 0.30

    def __init__(self, dims: int = 4096):
        self.dims = dims

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dims
            for w in re.findall(r"[a-z]{3,}", t.lower()):
                if w in _STOP:
                    continue
                w = w[:5]                                         # crude stemming: "returns" ~ "return"
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dims] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


# ------------------------------------------------------------------ the index

class VectorIndex(Protocol):
    def upsert(self, ids: list[str], vectors: list[list[float]], metas: list[dict]) -> None: ...
    def query(self, vector: list[float], k: int, kind: str) -> list[tuple[str, float]]: ...   # (id, similarity)


class LocalIndex:
    """In-process cosine index (tests, and runs without Chroma)."""

    def __init__(self):
        self.rows: dict[str, tuple[list[float], dict]] = {}

    def upsert(self, ids, vectors, metas):
        for i, v, m in zip(ids, vectors, metas):
            self.rows[i] = (v, m)

    def query(self, vector, k, kind):
        scored = [(i, sum(a * b for a, b in zip(vector, v))) for i, (v, m) in self.rows.items() if m.get("kind") == kind]
        return sorted(scored, key=lambda x: -x[1])[:k]


class ChromaIndex:
    """Chroma over its REST API (v2). Stores vectors and ids only: no documents."""

    def __init__(self, url: str, collection: str = "clerk_memory", timeout_s: float = 15.0):
        self._base = f"{url.rstrip('/')}/api/v2/tenants/default_tenant/databases/default_database/collections"
        self._client = httpx.Client(timeout=timeout_s)
        r = self._client.post(self._base, json={"name": collection, "get_or_create": True,
                                                "metadata": {"hnsw:space": "cosine"}})
        r.raise_for_status()
        self._id = r.json()["id"]

    def upsert(self, ids, vectors, metas):
        r = self._client.post(f"{self._base}/{self._id}/upsert", json={"ids": ids, "embeddings": vectors, "metadatas": metas})
        r.raise_for_status()

    def query(self, vector, k, kind):
        r = self._client.post(f"{self._base}/{self._id}/query", json={
            "query_embeddings": [vector], "n_results": k, "where": {"kind": kind}, "include": ["distances"]})
        r.raise_for_status()
        body = r.json()
        return [(i, 1.0 - d) for i, d in zip(body["ids"][0], body["distances"][0])]


# ------------------------------------------------------------------ the store

@dataclass
class Hit:
    memory: Memory
    similarity: float


@dataclass
class Search:
    hits: list[Hit]
    ignored: list[str]                 # ids the index returned that Postgres doesn't vouch for


class MemoryStore:
    def __init__(self, sessions: sessionmaker[Session], embedder: Embedder, index: VectorIndex):
        self.sessions, self.embedder, self.index = sessions, embedder, index

    def _put(self, s: Session, rows: list[Memory]) -> None:
        for m in rows:
            s.merge(m)
        s.commit()
        vectors = self.embedder.embed([m.text for m in rows])
        self.index.upsert([m.id for m in rows], vectors,
                          [{"kind": m.kind, "trust": m.trust, "source": m.source} for m in rows])

    def seed_docs(self) -> int:
        with self.sessions() as s:
            rows = [Memory(id=f"doc:{d.slug}", kind="doc", source="help_centre", trust="store", title=d.title,
                           text=f"{d.title}\n{d.body}", answer=d.answer) for d in DOCS]
            self._put(s, rows)
        return len(DOCS)

    def reindex(self) -> int:
        """Rebuild the index from Postgres (the index can always be thrown away and rebuilt)."""
        with self.sessions() as s:
            rows = list(s.scalars(select(Memory)))
        if rows:
            self.index.upsert([m.id for m in rows], self.embedder.embed([m.text for m in rows]),
                              [{"kind": m.kind, "trust": m.trust, "source": m.source} for m in rows])
        return len(rows)

    def remember_case(self, ticket_id: str, text: str, data: dict, *, trust: str) -> None:
        """A finished ticket. `trust` is "approved" only if a rule or a human decided what was done."""
        with self.sessions() as s:
            self._put(s, [Memory(id=f"case:{ticket_id}", kind="case", source="resolved_ticket", trust=trust,
                                 title=f"{data.get('issue')} → {data.get('outcome')}", text=text[:2000], data=data)])

    def search(self, text: str, *, kind: str, k: int = 3, trust: tuple[str, ...] = ("store",)) -> Search:
        found = self.index.query(self.embedder.embed([text])[0], k * 3, kind)
        hits, ignored = [], []
        with self.sessions() as s:
            for mid, sim in found:
                m = s.get(Memory, mid)
                if m is None or m.kind != kind:
                    ignored.append(mid)                 # in the index but not vouched for by Postgres
                    continue
                if m.trust in trust:
                    s.expunge(m)
                    hits.append(Hit(m, round(sim, 3)))
        return Search(hits[:k], ignored)

    def flag(self, ids: list[str], why: str) -> None:
        with self.sessions() as s:
            for mid in ids:
                m = s.get(Memory, mid)
                if m is not None and not m.flagged:
                    m.flagged = why
            s.commit()


def make_memory(cfg, sessions: sessionmaker[Session]) -> tuple[MemoryStore, float]:
    """The memory store for these settings, with docs loaded, and the similarity needed to answer."""
    embedder = OllamaEmbedder(cfg.embed_base_url, cfg.embed_model) if cfg.embedder == "ollama" else HashEmbedder()
    index = ChromaIndex(cfg.chroma_url) if cfg.chroma_url else LocalIndex()
    store = MemoryStore(sessions, embedder, index)
    with sessions() as s:
        has_docs = s.scalar(select(Memory.id).where(Memory.kind == "doc").limit(1)) is not None
    if not has_docs:
        store.seed_docs()
    elif isinstance(index, LocalIndex):
        store.reindex()                       # an in-process index starts empty: rebuild it from Postgres
    return store, cfg.answer_min_similarity or embedder.min_similarity
