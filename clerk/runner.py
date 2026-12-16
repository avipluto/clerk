"""Wiring: build the dependencies from settings and run one ticket through the graph."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from langgraph.checkpoint.memory import InMemorySaver

from .db import Ticket, create_schema, make_engine, make_sessionmaker
from .events import NullPublisher, RedisPublisher, emit
from .graph import Deps, build_graph
from .llm import GatewayLLM, ScriptedLLM
from .settings import Settings

log = logging.getLogger("clerk.runner")


@dataclass
class Runtime:
    settings: Settings
    deps: Deps
    _memory_saver: InMemorySaver | None = None

    @contextmanager
    def checkpointer(self) -> Iterator[object]:
        if self.settings.checkpointer == "postgres":
            from langgraph.checkpoint.postgres import PostgresSaver
            with PostgresSaver.from_conn_string(self.settings.checkpoint_dsn) as saver:
                saver.setup()
                yield saver
        else:
            if self._memory_saver is None:
                self._memory_saver = InMemorySaver()
            yield self._memory_saver


def make_runtime(cfg: Settings) -> Runtime:
    engine = make_engine(cfg.database_url)
    create_schema(engine)
    llm = (GatewayLLM(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model, cfg.llm_timeout_s)
           if cfg.llm_mode == "gateway" else ScriptedLLM())
    publisher = RedisPublisher(cfg.redis_url) if cfg.redis_url else NullPublisher()
    return Runtime(cfg, Deps(make_sessionmaker(engine), llm, publisher, cfg.min_confidence))


def run_ticket(rt: Runtime, ticket_id: str) -> dict:
    """Run a ticket to the end. Any crash marks it failed (with the error in the timeline)."""
    try:
        with rt.checkpointer() as saver:
            graph = build_graph(rt.deps, saver)
            return graph.invoke({"ticket_id": ticket_id}, {"configurable": {"thread_id": ticket_id}})
    except Exception as e:
        log.exception("ticket %s failed", ticket_id)
        with rt.deps.sessions() as s:
            t = s.get(Ticket, ticket_id)
            if t is not None:
                t.status, t.reason = "failed", f"{type(e).__name__}: {e}"
                s.commit()
                emit(s, rt.deps.publisher, ticket_id, "error", f"Run failed: {type(e).__name__}: {e}")
        raise
