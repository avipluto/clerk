"""Tools the executor can run. Each one declares how risky it is.

safe          reads only; runs without approval
reversible    changes data but has an undo (M2: change address, cancel within 1 h)
irreversible  moves money or contacts people (M2: refund); always needs a human or a policy rule

A tool takes named arguments and returns trusted facts (they come from our own database).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from sqlalchemy.orm import Session

from .db import Order
from .facts import Fact


class Risk(str, Enum):
    SAFE = "safe"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


@dataclass(frozen=True)
class Tool:
    name: str
    risk: Risk
    params: tuple[str, ...]
    run: Callable[[Session, dict[str, Any]], list[Fact]]
    description: str


class ToolError(RuntimeError):
    pass


def _get_order_status(s: Session, args: dict[str, Any]) -> list[Fact]:
    order = s.get(Order, int(args["order_id"]))
    if order is None or order.shipment is None:
        raise ToolError(f"order {args['order_id']} has no shipment record")
    sh = order.shipment
    ev = f"orders/{order.id}, shipments/{sh.id}"
    values = {
        "order_status": order.status, "shipment_status": sh.status, "carrier": sh.carrier,
        "tracking": sh.tracking, "eta": sh.eta.isoformat() if sh.eta else None,
        "delivered_on": sh.delivered_on.isoformat() if sh.delivered_on else None, "items": order.items,
    }
    return [Fact(name=k, value=v, source="database", evidence=ev) for k, v in values.items()]


REGISTRY: dict[str, Tool] = {
    t.name: t for t in [
        Tool("get_order_status", Risk.SAFE, ("order_id",), _get_order_status,
             "Order and shipment status, carrier, tracking number and ETA."),
    ]
}
