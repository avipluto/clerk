"""The system of record: the store's data plus tickets and their event timeline.

SQLAlchemy keeps one schema for Postgres (in Docker) and SQLite (tests, quick local runs).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, create_engine, select, text
from sqlalchemy.types import TypeDecorator
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)



class UTCDateTime(TypeDecorator):
    """A timestamp that always comes back in UTC. Postgres keeps the zone; SQLite drops it, and a naive time would be
    read as local time by the browser (tickets made a minute ago showed as "5h" in India)."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- the store (trusted data)

class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    orders: Mapped[list["Order"]] = relationship(back_populates="customer")


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)       # customer-facing order number
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    placed_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20))                 # placed | shipped | delivered | cancelled
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    items: Mapped[str] = mapped_column(String(300))
    ship_to: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer: Mapped[Customer] = relationship(back_populates="orders")
    shipment: Mapped["Shipment | None"] = relationship(back_populates="order", uselist=False)
    payments: Mapped[list["Payment"]] = relationship(back_populates="order")


class Shipment(Base):
    __tablename__ = "shipments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), unique=True)
    carrier: Mapped[str] = mapped_column(String(40))
    tracking: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))                 # processing | in_transit | delayed | delivered
    eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    delivered_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    order: Mapped[Order] = relationship(back_populates="shipment")


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    card_last4: Mapped[str] = mapped_column(String(4))
    status: Mapped[str] = mapped_column(String(20))                 # captured | refunded | voided
    created_on: Mapped[date] = mapped_column(Date)
    order: Mapped[Order] = relationship(back_populates="payments")


# ---------------------------------------------------------------- tickets and their timeline

class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    # queued | running | awaiting_approval | resolved | needs_info | escalated | failed
    status: Mapped[str] = mapped_column(String(20), default="queued")
    intent: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)  # why it was escalated / asked
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    llm_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
    events: Mapped[list["Event"]] = relationship(back_populates="ticket", order_by="Event.id")


class Event(Base):
    """Append-only timeline of a run: what each step did. Also the audit log."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    step: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ticket: Mapped[Ticket] = relationship(back_populates="events")


class Approval(Base):
    """A plan waiting for a human: the exact diff it will apply, the evidence and any warnings."""
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")   # pending | approved | rejected
    plan: Mapped[dict] = mapped_column(JSON)
    diff: Mapped[dict] = mapped_column(JSON)                             # step index -> diff lines
    evidence: Mapped[list] = mapped_column(JSON)
    warnings: Mapped[list] = mapped_column(JSON)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Action(Base):
    """Every change a tool made, once. The unique idempotency key stops a retried step running twice."""
    __tablename__ = "actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)           # ticket:step:tool
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), index=True)
    tool: Mapped[str] = mapped_column(String(60))
    risk: Mapped[str] = mapped_column(String(20))
    args: Mapped[dict] = mapped_column(JSON)
    diff: Mapped[list] = mapped_column(JSON)
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("approvals.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="done")      # done | undone
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    undone_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class Memory(Base):
    """One memory. Its text and trust live here; Chroma only holds its vector and finds candidates."""
    __tablename__ = "memories"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)        # "doc:refund-time", "case:<ticket id>"
    kind: Mapped[str] = mapped_column(String(10))                        # doc | case
    source: Mapped[str] = mapped_column(String(30))                      # help_centre | resolved_ticket
    trust: Mapped[str] = mapped_column(String(12))                       # store | approved | customer
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)                              # what is embedded and searched
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)      # docs: the only text sent to customers
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)       # cases: issue, rule, tools, outcome
    flagged: Mapped[str | None] = mapped_column(Text, nullable=True)     # why a human should look at it
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Pattern(Base):
    """Something the learning loop found: a way to read a kind of ticket without the LLM, and optionally a
    rule for the plan humans kept approving. Proposed by mining, checked by replay, promoted only by a human."""
    __tablename__ = "patterns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    issue: Mapped[str] = mapped_column(String(30))
    rule: Mapped[str] = mapped_column(String(60))                        # existing rule name, or "learned.<issue>.<n>"
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)       # learned plan shape (None: an existing rule)
    support: Mapped[int] = mapped_column(Integer)                        # approved cases behind it
    classifier: Mapped[dict] = mapped_column(JSON)                       # naive Bayes counts, see learning.py
    source: Mapped[str] = mapped_column(Text)                            # the rule as code, for the reviewer
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed | promoted | rejected | retired
    replay: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # the promotion gate's report
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


TERMINAL = {"resolved", "needs_info", "escalated", "failed"}


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    kwargs = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    if url == "sqlite://" or url.startswith("sqlite:///:memory:"):
        from sqlalchemy.pool import StaticPool
        kwargs["poolclass"] = StaticPool
    return create_engine(url, **kwargs)


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def address_for(customer_id: int) -> str:
    """The demo store's shipping address for a customer (deterministic, no randomness)."""
    streets = ["Maple Street", "Harbour Road", "Station Lane", "Hill View", "Park Avenue", "Mill Road"]
    cities = ["Leeds", "Pune", "Lyon", "Osaka", "Porto", "Austin"]
    return f"{customer_id * 7 % 180 + 1} {streets[customer_id % 6]}, {cities[customer_id * 5 % 6]}"


def create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    if engine.dialect.name == "postgresql":        # stores created before M4 lack orders.ship_to
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE orders ADD COLUMN IF NOT EXISTS ship_to varchar(200)"))
            rows = conn.execute(text("SELECT id, customer_id FROM orders WHERE ship_to IS NULL")).all()
            for oid, cid in rows:
                conn.execute(text("UPDATE orders SET ship_to = :a WHERE id = :i"), {"a": address_for(cid), "i": oid})


def customer_by_email(s: Session, email: str) -> Customer | None:
    return s.scalar(select(Customer).where(Customer.email == email.strip().lower()))
