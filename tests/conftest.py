from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from clerk.db import Customer, Order, Ticket, create_schema, make_engine, make_sessionmaker
from clerk.events import NullPublisher
from clerk.graph import Deps
from clerk.llm import LLMResult, ScriptedLLM
from clerk.memory import HashEmbedder, LocalIndex, MemoryStore
from clerk.runner import Runtime, run_ticket
from clerk.seed import build
from clerk.settings import Settings

TODAY = date(2026, 12, 1)


@pytest.fixture
def rt() -> Runtime:
    cfg = Settings(database_url="sqlite://", llm_mode="scripted", checkpointer="memory")
    engine = make_engine(cfg.database_url)
    create_schema(engine)
    sessions = make_sessionmaker(engine)
    with sessions() as s:
        build(s, today=TODAY, customers=40, orders=200, seed=7)
    memory = MemoryStore(sessions, HashEmbedder(), LocalIndex())
    memory.seed_docs()
    return Runtime(cfg, Deps(sessions, ScriptedLLM(), NullPublisher(), cfg.min_confidence, memory,
                             HashEmbedder.min_similarity))


def customer_where(rt: Runtime, predicate) -> tuple[Customer, list[Order]]:
    """The first demo customer whose orders match `predicate(orders)`."""
    with rt.deps.sessions() as s:
        for c in s.scalars(select(Customer).order_by(Customer.id)):
            orders = list(s.scalars(select(Order).options(selectinload(Order.shipment))
                                    .where(Order.customer_id == c.id).order_by(Order.placed_on.desc())))
            if predicate(orders):
                return c, orders
    raise LookupError("no demo customer matches")


def open_orders(orders):
    return [o for o in orders if o.status in ("placed", "shipped")]


def submit(rt: Runtime, customer: Customer, text: str) -> Ticket:
    with rt.deps.sessions() as s:
        t = Ticket(customer_id=customer.id, text=text)
        s.add(t)
        s.commit()
        tid = t.id
    run_ticket(rt, tid)
    with rt.deps.sessions() as s:
        t = s.get(Ticket, tid)
        _ = t.events
        return t


class FixedLLM:
    """Returns canned replies in order; for testing how the extractor handles bad model output."""

    def __init__(self, *texts: str):
        self.texts, self.calls = list(texts), 0

    def complete(self, system: str, user: str, *, max_tokens: int = 300) -> LLMResult:
        self.calls += 1
        return LLMResult(text=self.texts.pop(0) if self.texts else "", model="fixed")


def count(rt: Runtime, model) -> int:
    with rt.deps.sessions() as s:
        return s.scalar(select(func.count()).select_from(model))


def _job(rt: Runtime, job: str, tid: str) -> None:
    """Run a queued job inline, the way the worker would."""
    from clerk.runner import resume_ticket
    if job == "run":
        run_ticket(rt, tid)
    elif job == "resume":
        resume_ticket(rt, tid)
    else:
        from clerk.learn_run import replay_pattern
        replay_pattern(rt, int(tid))
