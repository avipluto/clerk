"""Responder: the customer's reply, written from the outcome, never from the raw conversation.

M1 uses templates (no model call), so a reply can only state facts the run actually has.
From M2 the Responder agent may rephrase, still given only the outcome and trusted facts.
"""
from __future__ import annotations

from datetime import date

from .facts import Facts


def _day(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%a %d %b") if iso else "soon"


def order_status_reply(name: str, facts: Facts) -> str:
    oid, status = facts.value("order_id"), facts.value("shipment_status")
    order_status = facts.value("order_status")
    carrier, tracking = facts.value("carrier"), facts.value("tracking")
    first = name.split()[0]
    if order_status == "cancelled":
        return f"Hi {first}, order #{oid} was cancelled, so it won't be shipped."
    if status == "delivered":
        return (f"Hi {first}, order #{oid} was delivered on {_day(facts.value('delivered_on'))}. "
                "If you can't find it, reply here and we'll look into it.")
    if status == "processing":
        return (f"Hi {first}, order #{oid} is being packed and hasn't shipped yet. "
                f"Expected delivery: {_day(facts.value('eta'))}.")
    line = f"Hi {first}, order #{oid} is on its way with {carrier} (tracking {tracking}). "
    if status == "delayed":
        return line + f"It's running late: the new estimate is {_day(facts.value('eta'))}. Sorry about the wait."
    return line + f"Expected delivery: {_day(facts.value('eta'))}."


def ask_reply(name: str, question: str) -> str:
    return f"Hi {name.split()[0]}, {question[0].lower()}{question[1:]}"


def escalated_reply(name: str) -> str:
    return (f"Hi {name.split()[0]}, thanks for writing in. A teammate is looking at this "
            "and will get back to you shortly.")
