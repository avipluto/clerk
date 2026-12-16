"""Tools the executor can run. Each one declares how risky it is.

safe          reads only; runs without approval
reversible    changes data and can be undone for a while (cancel an unshipped order)
irreversible  moves money; never runs without a human approving the exact change (refund)

A tool that changes data never writes anything itself. Its dry run proposes a diff:

    orders.10045.status      placed   -> cancelled
    payments.812.status      captured -> voided

and the executor applies exactly that diff (apply_diff). So the change a reviewer approves is
the change that happens, undo is the same diff backwards, and if the data moved since the dry
run (someone else refunded it already) the diff no longer applies and the step stops.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Order, Payment, Shipment
from .facts import Fact


class Risk(str, Enum):
    SAFE = "safe"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


class DiffLine(BaseModel):
    target: str                  # "table.id.field", or a label for an effect outside our database
    before: Any = None
    after: Any = None
    applies: bool = True         # False: shown to the reviewer only (e.g. "money back to card ••4242")

    def __str__(self) -> str:
        return f"{self.target}: {self.before} → {self.after}" if self.applies else f"{self.target}: {self.after}"


class ToolError(RuntimeError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    risk: Risk
    params: tuple[str, ...]
    description: str
    read: Callable[[Session, dict[str, Any]], list[Fact]] | None = None        # safe tools
    customer_params: tuple[str, ...] = ()       # the customer's own choice (an address): may come from a verified quote
    dry_run: Callable[[Session, dict[str, Any]], list[DiffLine]] | None = None  # tools that change data


# ------------------------------------------------------------------ applying a diff

TABLES = {"orders": Order, "payments": Payment, "shipments": Shipment}


def _row_field(s: Session, target: str):
    table, row_id, field = target.split(".")
    row = s.get(TABLES[table], int(row_id))
    if row is None:
        raise ToolError(f"{table} {row_id} no longer exists")
    return row, field


def apply_diff(s: Session, diff: list[DiffLine]) -> None:
    """Apply in the caller's transaction. Every field must still hold its 'before' value."""
    for line in diff:
        if not line.applies:
            continue
        row, field = _row_field(s, line.target)
        if getattr(row, field) != line.before:
            raise ToolError(f"{line.target} is now '{getattr(row, field)}', expected '{line.before}'")
        setattr(row, field, line.after)


def undo_diff(s: Session, diff: list[DiffLine]) -> None:
    """The same diff backwards. Refuses if anything was changed again since."""
    apply_diff(s, [DiffLine(target=d.target, before=d.after, after=d.before, applies=d.applies) for d in diff])


# ------------------------------------------------------------------ the tools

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


def _refund_payment(s: Session, args: dict[str, Any]) -> list[DiffLine]:
    p = s.get(Payment, int(args["payment_id"]))
    if p is None:
        raise ToolError(f"payment {args['payment_id']} not found")
    if p.status != "captured":
        raise ToolError(f"payment {p.id} is '{p.status}', not captured")
    if Decimal(str(args["amount"])) != p.amount:
        raise ToolError(f"refund {args['amount']} must equal the payment ({p.amount}); partial refunds aren't supported")
    return [DiffLine(target=f"payments.{p.id}.status", before="captured", after="refunded"),
            DiffLine(target=f"card ••{p.card_last4}", after=f"${p.amount} refunded", applies=False)]


def _cancel_order(s: Session, args: dict[str, Any]) -> list[DiffLine]:
    o = s.get(Order, int(args["order_id"]))
    if o is None:
        raise ToolError(f"order {args['order_id']} not found")
    if o.status != "placed":
        raise ToolError(f"order {o.id} is '{o.status}'; only orders that haven't shipped can be cancelled")
    lines = [DiffLine(target=f"orders.{o.id}.status", before="placed", after="cancelled")]
    for p in s.scalars(select(Payment).where(Payment.order_id == o.id, Payment.status == "captured")):
        lines.append(DiffLine(target=f"payments.{p.id}.status", before="captured", after="voided"))
    return lines


def _change_address(s: Session, args: dict[str, Any]) -> list[DiffLine]:
    o = s.get(Order, int(args["order_id"]))
    if o is None:
        raise ToolError(f"order {args['order_id']} not found")
    if o.status != "placed":
        raise ToolError(f"order {o.id} is '{o.status}'; the address can only change before it ships")
    address = " ".join(str(args["address"]).split())
    if not 8 <= len(address) <= 200 or not any(ch.isdigit() for ch in address):
        raise ToolError(f"'{address}' doesn't look like a street address")
    return [DiffLine(target=f"orders.{o.id}.ship_to", before=o.ship_to, after=address)]


REGISTRY: dict[str, Tool] = {
    t.name: t for t in [
        Tool("get_order_status", Risk.SAFE, ("order_id",),
             "Order and shipment status, carrier, tracking number and ETA.", read=_get_order_status),
        Tool("refund_payment", Risk.IRREVERSIBLE, ("payment_id", "amount"),
             "Refund one captured payment in full to the card it came from: for a duplicate charge, or a "
             "delivered item that arrived damaged or broken.", dry_run=_refund_payment),
        Tool("cancel_order", Risk.REVERSIBLE, ("order_id",),
             "Cancel an order that hasn't shipped and void its payment.", dry_run=_cancel_order),
        Tool("change_address", Risk.REVERSIBLE, ("order_id", "address"),
             "Change where an order that hasn't shipped will be delivered.", dry_run=_change_address,
             customer_params=("address",)),
    ]
}
