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


def refund_reply(name: str, facts: Facts) -> str:
    return (f"Hi {name.split()[0]}, you're right: order #{facts.value('order_id')} was charged twice. "
            f"We've refunded the extra ${facts.value('duplicate_amount')} to your card ending "
            f"{facts.value('card_last4')}. Banks usually show it within 5–10 business days.")


def cancel_reply(name: str, facts: Facts) -> str:
    card = facts.value("card_last4")
    paid = f" and the payment on your card ending {card} is voided, so you won't be charged" if card else ""
    return f"Hi {name.split()[0]}, order #{facts.value('order_id')} is cancelled{paid}."


RESOLVED = {"order_status": order_status_reply, "double_charge": refund_reply, "cancel_order": cancel_reply}


def done_reply(name: str, facts: Facts, done: list[dict]) -> str:
    """For a plan the planner wrote and a human approved: say exactly what was changed, nothing more."""
    said = []
    for d in done:
        a = d["args"]
        if d["tool"] == "refund_payment":
            said.append(f"refunded ${a['amount']} to your card ending {facts.value('card_last4')}")
        elif d["tool"] == "change_address":
            said.append(f"updated order #{a['order_id']} to ship to {a['address']}")
        elif d["tool"] == "cancel_order":
            said.append(f"cancelled order #{a['order_id']}")
    if not said:
        return escalated_reply(name)
    sorry = "sorry about the trouble. " if any(d["tool"] == "refund_payment" for d in done) else "all done: "
    return f"Hi {name.split()[0]}, {sorry}we've " + " and ".join(said) + "."


def answer_reply(name: str, doc: dict) -> str:
    """The store's own approved answer, word for word, with the article it came from."""
    return f"Hi {name.split()[0]}, {doc['answer'][0].lower()}{doc['answer'][1:]} (From our help centre: \"{doc['title']}\")"
