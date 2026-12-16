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
