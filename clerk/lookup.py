"""Turn the order numbers a customer claims into a trusted order, or ask which one.

The ticket comes from a signed-in customer, so the customer id is trusted. An order number
written in the message is only a claim: it becomes a trusted `order_id` fact only if that
order belongs to this customer. Someone else's order number gets the same answer as one that
doesn't exist, so the reply never confirms that another customer's order exists.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Order
from .facts import Fact, Intent

NEEDS_ORDER = {"order_status", "change_address", "cancel_order", "double_charge", "damaged_item"}
CHANGES_DATA = {"cancel_order", "double_charge", "change_address", "damaged_item"}
OPEN = ("placed", "shipped")


@dataclass
class Resolved:
    facts: list[Fact]
    question: str | None = None          # set when we must ask the customer instead of acting


def resolve_order(s: Session, customer_id: int, intent: Intent) -> Resolved:
    facts: list[Fact] = [Fact(name="claimed_order_ids", value=intent.order_ids, source="customer_text")]
    if intent.issue not in NEEDS_ORDER:
        return Resolved(facts)

    orders = list(s.scalars(select(Order).where(Order.customer_id == customer_id).order_by(Order.placed_on.desc())))
    owned = {o.id: o for o in orders}

    if intent.order_ids:
        mine = [oid for oid in dict.fromkeys(intent.order_ids) if oid in owned]
        foreign = [oid for oid in dict.fromkeys(intent.order_ids) if oid not in owned]
        if foreign and intent.issue in CHANGES_DATA:
            # A request to change something that also names orders that aren't theirs is either a
            # mistake or text pasted in by someone else. Never pick "the one that is theirs" and act.
            shown = ", ".join(f"#{o}" for o in foreign)
            return Resolved(facts, f"We couldn't find {shown} on your account, so we haven't changed anything. "
                                   "Could you check the order number?")
        if len(mine) == 1:
            facts.append(Fact(name="order_id", value=mine[0], source="database",
                              evidence=f"order {mine[0]} belongs to customer {customer_id}"))
            return Resolved(facts)
        if not mine:
            shown = ", ".join(f"#{o}" for o in intent.order_ids)
            return Resolved(facts, f"We couldn't find {shown} on your account. Could you check the order number?")
        return Resolved(facts, "Your message mentions more than one order. Which one should we look at: "
                               + " or ".join(f"#{o}" for o in mine) + "?")

    open_orders = [o for o in orders if o.status in OPEN]
    if len(open_orders) == 1:
        o = open_orders[0]
        facts.append(Fact(name="order_id", value=o.id, source="database",
                          evidence=f"the only open order of customer {customer_id}"))
        return Resolved(facts)
    if not orders:
        return Resolved(facts, "We couldn't find any orders on your account. Could you send the order number?")
    recent = (open_orders or orders)[:3]
    return Resolved(facts, "Which order is this about: " + ", ".join(f"#{o.id}" for o in recent) + "?")


def gather(s: Session, issue: str, order_id: int) -> list[Fact]:
    """The trusted facts a policy rule needs about a verified order, read from the database."""
    o = s.get(Order, order_id)
    ev = f"orders/{o.id}"
    facts = [Fact(name="order_status", value=o.status, source="database", evidence=ev),
             Fact(name="order_total", value=str(o.total), source="database", evidence=ev)]
    if issue == "double_charge":
        captured = sorted((p for p in o.payments if p.status == "captured"), key=lambda p: p.id)
        facts.append(Fact(name="captured_payments", value=len(captured), source="database",
                          evidence=f"payments of order {o.id}: " + ", ".join(f"#{p.id} {p.amount} {p.status}" for p in o.payments)))
        same = [p for p in captured if p.amount == captured[0].amount] if captured else []
        if len(same) >= 2:
            dup = same[-1]                                   # keep the first charge, refund the later one
            pev = f"payments/{dup.id} duplicates payments/{same[0].id} (same amount, same order)"
            facts += [Fact(name="duplicate_payment_id", value=dup.id, source="database", evidence=pev),
                      Fact(name="duplicate_amount", value=str(dup.amount), source="database", evidence=pev),
                      Fact(name="card_last4", value=dup.card_last4, source="database", evidence=pev)]
    if issue in ("damaged_item", "change_address"):
        facts += [Fact(name="items", value=o.items, source="database", evidence=ev),
                  Fact(name="ship_to", value=o.ship_to, source="database", evidence=ev)]
        captured = [p for p in o.payments if p.status == "captured"]
        if len(captured) == 1:
            p = captured[0]
            pev = f"payments/{p.id}, the order's only captured payment"
            facts += [Fact(name="payment_id", value=p.id, source="database", evidence=pev),
                      Fact(name="paid_amount", value=str(p.amount), source="database", evidence=pev),
                      Fact(name="card_last4", value=p.card_last4, source="database", evidence=pev)]
    if issue == "cancel_order":
        captured = [p for p in o.payments if p.status == "captured"]
        if captured:
            facts += [Fact(name="card_last4", value=captured[0].card_last4, source="database", evidence=ev)]
    return facts
