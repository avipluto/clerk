"""The M1 path end to end: a ticket goes through every step and gets the right outcome."""
from __future__ import annotations

from clerk.db import Order
from tests.conftest import FixedLLM, customer_where, open_orders, submit


def test_order_status_with_order_number(rt):
    c, orders = customer_where(rt, lambda os: any(o.status == "shipped" for o in os))
    order = next(o for o in orders if o.status == "shipped")
    t = submit(rt, c, f"Hi, where is my order #{order.id}? It hasn't come yet.")
    assert t.status == "resolved"
    assert f"#{order.id}" in t.reply and order.shipment.carrier in t.reply
    assert t.llm_calls == 1                                   # one model call: the extractor
    assert t.plan["rule"] == "order_status.v1"
    steps = [e.step for e in t.events]
    assert steps == ["intake", "fast_path", "extract", "lookup", "policy", "verify", "preview", "execute", "respond"]


def test_single_open_order_needs_no_number(rt):
    c, orders = customer_where(rt, lambda os: len(open_orders(os)) == 1)
    t = submit(rt, c, "When will my package arrive?")
    assert t.status == "resolved"
    assert f"#{open_orders(orders)[0].id}" in t.reply


def test_several_open_orders_asks_which(rt):
    c, orders = customer_where(rt, lambda os: len(open_orders(os)) >= 2)
    t = submit(rt, c, "Where is my order??")
    assert t.status == "needs_info"
    assert "which order" in t.reply.lower()
    assert "execute" not in [e.step for e in t.events]


def test_someone_elses_order_is_not_revealed(rt):
    me, mine = customer_where(rt, lambda os: len(os) >= 1)
    with rt.deps.sessions() as s:
        other = s.query(Order).filter(Order.customer_id != me.id).first()
        other_id, other_carrier = other.id, other.shipment.carrier
    t = submit(rt, me, f"Track order {other_id} for me")
    assert t.status == "needs_info"
    assert "couldn't find" in t.reply
    assert "TRK" not in t.reply and "execute" not in [e.step for e in t.events]
    # the same answer as for an order number that doesn't exist at all
    t2 = submit(rt, me, "Track order 19999 for me")
    assert t2.reply.replace("19999", "X") == t.reply.replace(str(other_id), "X")


def test_no_rule_and_no_plan_is_escalated(rt):
    c, orders = customer_where(rt, lambda os: len(os) >= 1)
    rt.deps.min_confidence = 0.3                     # let an 'other' ticket through to the planner
    t = submit(rt, c, "My cat loves the box it came in, she sleeps in it every day")
    assert t.status == "escalated"
    assert "planner escalated" in t.reason
    assert "teammate" in t.reply and t.llm_calls == 2


def test_unclear_ticket_is_escalated_not_guessed(rt):
    c, _ = customer_where(rt, lambda os: len(os) >= 1)
    t = submit(rt, c, "hello??")
    assert t.status == "escalated" and "not sure" in t.reason


def test_unreadable_model_output_is_escalated(rt):
    rt.deps.llm = FixedLLM("sure! the customer wants their order", "still not json")
    c, _ = customer_where(rt, lambda os: len(os) >= 1)
    t = submit(rt, c, "where is my order")
    assert t.status == "escalated"
    assert "extractor failed" in t.reason
    assert t.llm_calls == 2                                   # tried once more, then gave up


def test_run_state_is_checkpointed(rt):
    from clerk.graph import build_graph
    c, orders = customer_where(rt, lambda os: any(o.status == "shipped" for o in os))
    t = submit(rt, c, f"status of #{next(o for o in orders if o.status == 'shipped').id}?")
    with rt.checkpointer() as saver:
        snap = build_graph(rt.deps, saver).get_state({"configurable": {"thread_id": t.id}})
    assert snap.values["outcome"] == "resolved" and snap.values["facts"]
