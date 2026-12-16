"""Wiring: build the dependencies from settings and run one ticket through the graph."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from .db import Approval, Ticket, create_schema, make_engine, make_sessionmaker
from .events import NullPublisher, RedisPublisher, emit
from .graph import Deps, build_graph
from .llm import GatewayLLM, ScriptedLLM
from .memory import make_memory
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
    sessions = make_sessionmaker(engine)
    try:
        memory, threshold = make_memory(cfg, sessions)
    except Exception:  # noqa: BLE001  no embeddings or Chroma: run without memory rather than not at all
        log.exception("memory unavailable; running without it")
        memory, threshold = None, 0.62
    return Runtime(cfg, Deps(sessions, llm, publisher, cfg.min_confidence, memory, threshold))


def run_ticket(rt: Runtime, ticket_id: str) -> dict:
    """Run a ticket, or carry on with it. Safe to call again for the same ticket (a queue redelivery):

    - never started            -> start from the beginning
    - stopped half way (crash) -> continue from the last saved step
    - paused for approval      -> nothing to do until a human decides
    - finished                 -> nothing to do
    """
    return _guarded(rt, ticket_id, lambda graph, cfg: _run(graph, cfg, ticket_id))


def resume_ticket(rt: Runtime, ticket_id: str) -> dict | None:
    """Continue a paused run with the decision recorded on its approval. Also safe to call twice."""
    def go(graph, cfg):
        snap = graph.get_state(cfg)
        if "approval" not in (snap.next or ()):
            return None                                   # not waiting (already resumed, or never paused)
        with rt.deps.sessions() as s:
            a = s.scalar(select(Approval).where(Approval.ticket_id == ticket_id).order_by(Approval.id.desc()))
            if a is None or a.status == "pending":
                return None
            decision = {"decision": "approve" if a.status == "approved" else "reject",
                        "reviewer": a.reviewer, "note": a.note}
        return graph.invoke(Command(resume=decision), cfg)
    return _guarded(rt, ticket_id, go)


def _run(graph, cfg, ticket_id: str) -> dict:
    snap = graph.get_state(cfg)
    if snap.next:
        if "approval" in snap.next:
            return snap.values                            # paused; resume_ticket continues it
        log.info("ticket %s: continuing from the last checkpoint before %s", ticket_id, snap.next)
        return graph.invoke(None, cfg)
    if snap.values:
        return snap.values                                # already finished
    return graph.invoke({"ticket_id": ticket_id}, cfg)


def _guarded(rt: Runtime, ticket_id: str, fn):
    """Any crash marks the ticket failed, with the error in the timeline, and re-raises."""
    try:
        with rt.checkpointer() as saver:
            graph = build_graph(rt.deps, saver)
            return fn(graph, {"configurable": {"thread_id": ticket_id}})
    except Exception as e:
        log.exception("ticket %s failed", ticket_id)
        with rt.deps.sessions() as s:
            t = s.get(Ticket, ticket_id)
            if t is not None:
                t.status, t.reason = "failed", f"{type(e).__name__}: {e}"
                s.commit()
                emit(s, rt.deps.publisher, ticket_id, "error", f"Run failed: {type(e).__name__}: {e}")
        raise
