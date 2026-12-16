"""Settings from environment variables (all prefixed CLERK_).

The defaults run everything in one process with no services: SQLite, no Redis, the
scripted fake model and an in-memory checkpointer. docker-compose.yml sets the real ones.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///data/clerk.sqlite3"
    redis_url: str = ""                    # empty: no queue, no live events (tickets run inline)
    chroma_url: str = ""                   # used from M5 (memory); only health-checked for now
    llm_mode: str = "scripted"             # "gateway" (real model via the LLM Gateway) or "scripted" (fake)
    llm_base_url: str = "http://127.0.0.1:8000/v1"
    llm_api_key: str = "clerk-local-key"
    llm_model: str = "clerk-extract"       # a route name on the gateway
    llm_timeout_s: float = 120.0
    checkpointer: str = "memory"           # "postgres" or "memory"
    min_confidence: float = 0.6            # below this the extractor's reading is not trusted to act on
    undo_window_s: int = 3600              # reversible actions can be undone this long after they ran
    embedder: str = "hash"                 # "ollama" (nomic-embed-text) or "hash" (deterministic, for tests)
    embed_base_url: str = "http://127.0.0.1:11434/v1"
    embed_model: str = "nomic-embed-text"
    answer_min_similarity: float = 0.0     # 0: the embedder's own calibrated default
    web_dir: str = ""                      # the built React app; empty: web/dist next to the package
    demo: bool = False                     # the public demo: seeded history, rate limits (see clerk/demo.py)

    @property
    def checkpoint_dsn(self) -> str:
        """LangGraph's Postgres saver wants a plain libpq URL, not SQLAlchemy's driver form."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://")


def load() -> Settings:
    env = os.environ.get
    d = Settings()
    return Settings(
        database_url=env("CLERK_DATABASE_URL", d.database_url),
        redis_url=env("CLERK_REDIS_URL", d.redis_url),
        chroma_url=env("CLERK_CHROMA_URL", d.chroma_url),
        llm_mode=env("CLERK_LLM_MODE", d.llm_mode),
        llm_base_url=env("CLERK_LLM_BASE_URL", d.llm_base_url),
        llm_api_key=env("CLERK_LLM_API_KEY", d.llm_api_key),
        llm_model=env("CLERK_LLM_MODEL", d.llm_model),
        llm_timeout_s=float(env("CLERK_LLM_TIMEOUT_S", str(d.llm_timeout_s))),
        checkpointer=env("CLERK_CHECKPOINTER", d.checkpointer),
        min_confidence=float(env("CLERK_MIN_CONFIDENCE", str(d.min_confidence))),
        undo_window_s=int(env("CLERK_UNDO_WINDOW_S", str(d.undo_window_s))),
        embedder=env("CLERK_EMBEDDER", d.embedder),
        embed_base_url=env("CLERK_EMBED_BASE_URL", d.embed_base_url),
        embed_model=env("CLERK_EMBED_MODEL", d.embed_model),
        answer_min_similarity=float(env("CLERK_ANSWER_MIN_SIMILARITY", str(d.answer_min_similarity))),
        web_dir=env("CLERK_WEB_DIR", d.web_dir),
        demo=env("CLERK_DEMO", "") in ("1", "true", "yes"),
    )
