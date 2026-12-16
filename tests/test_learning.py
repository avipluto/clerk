"""M6: the learning loop. Patterns are proposed from what was resolved, gated by replay, promoted by a human,
and then read tickets without the LLM. They never change what Clerk is allowed to do."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from clerk import learn_run, learning
from clerk.api import create_app
from clerk.db import Approval, Order, Pattern
from clerk.runner import resume_ticket
from tests.conftest import _job, customer_where, open_orders, submit


def shipped_customer(rt, n=0):
    return customer_where(rt, lambda os: any(o.status == "shipped" for o in os))


def teach(rt, n=24):
    """Resolve n order-status tickets (rule-based) with varied wording, so mining has something to find."""
    c, orders = shipped_customer(rt)
    oid = next(o for o in orders if o.status == "shipped").id
    words = ["where is order {}", "track order {} please", "status of order {}?", "where's order {} now",
             "when will order {} arrive", "delivery status for order {}"]
    for i in range(n):
        submit(rt, c, words[i % len(words)].format(oid))
    return c, oid


def test_classifier_abstains_on_what_it_has_not_seen():
    m = learning.train([("where is my order", "order_status"), ("track my parcel", "order_status"),
                        ("please cancel my order", "cancel_order"), ("cancel it now", "cancel_order")])
    assert learning.predict(m, "please cancel order 10001")[0] == "cancel_order"
    assert learning.predict(m, "zebra quantum banana")[2] == 0          # nothing known: no reading at all


def test_mining_proposes_from_resolved_tickets_only(rt):
    teach(rt)
    submit(rt, shipped_customer(rt)[0], "hello??")                     # escalated: not an example
    with rt.deps.sessions() as s:
        found = learning.mine(s, min_support=20)
        assert [(p.issue, p.rule, p.status) for p in found] == [("order_status", "order_status.v1", "proposed")]
        assert "skip the LLM extractor" in found[0].source
        assert learning.mine(s, min_support=20) == []                    # not proposed twice


def test_an_address_plan_can_never_become_a_rule():
    plan = {"steps": [{"tool": "change_address", "args": {"order_id": "order_id", "address": "planned_0_address"}}]}
    assert not learning.learnable(plan)
    assert learning.learnable({"steps": [{"tool": "refund_payment",
                                          "args": {"payment_id": "payment_id", "amount": "paid_amount"}}]})


def test_nothing_is_promoted_without_passing_the_gate(rt):
    teach(rt)
    with rt.deps.sessions() as s:
        p = learning.mine(s, min_support=20)[0]
        with pytest.raises(ValueError, match="replay gate"):
            learning.promote(s, p.id, "sam")


def _promote(rt, issue="order_status"):
    with rt.deps.sessions() as s:
        p = next(x for x in learning.mine(s, min_support=20) if x.issue == issue)
        p.replay = {"passed": True}
        s.commit()
        learning.promote(s, p.id, "sam")
        return p.id


def test_a_promoted_pattern_reads_tickets_with_no_llm_call(rt):
    c, oid = teach(rt)
    pid = _promote(rt)
    t = submit(rt, c, f"where is order {oid}?")
    assert t.status == "resolved" and t.llm_calls == 0
    assert any(e.step == "fast_path" and f"pattern #{pid}" in e.message for e in t.events)
    assert "extract" not in [e.step for e in t.events]


def test_the_fast_path_changes_reading_not_permissions(rt):
    """Read by a pattern, someone else's order is still refused by the same code as before."""
    c, oid = teach(rt)
    _promote(rt)
    with rt.deps.sessions() as s:
        other = s.scalar(select(Order).where(Order.customer_id != c.id, Order.status == "shipped").order_by(Order.id))
        other_id = other.id
    t = submit(rt, c, f"where is order {other_id}?")
    assert t.llm_calls == 0 and t.status == "needs_info" and "couldn't find" in t.reply


def test_a_learned_rule_replaces_the_planner_but_not_the_human(rt):
    with rt.deps.sessions() as s:
        s.add(Pattern(issue="damaged_item", rule="learned.damaged_item.1", support=25, status="promoted", source="",
                      plan={"steps": [{"tool": "refund_payment",
                                       "args": {"payment_id": "payment_id", "amount": "paid_amount"}}],
                            "needs_approval": True},
                      classifier=learning.train([("arrived damaged", "damaged_item"), ("where is it", "order_status")])))
        s.commit()
        o = next(o for o in s.scalars(select(Order).where(Order.status == "delivered").order_by(Order.id))
                 if len(o.payments) == 1)
        cid, oid = o.customer_id, o.id
    c = customer_where(rt, lambda os: any(x.id == oid for x in os))[0]
    t = submit(rt, c, f"order {oid} arrived damaged and broken")
    assert t.status == "awaiting_approval" and t.plan["rule"] == "learned.damaged_item.1"
    assert t.llm_calls == 1                                   # the extractor; no planner call
    with rt.deps.sessions() as s:
        s.execute(update(Approval).where(Approval.ticket_id == t.id).values(status="approved", reviewer="sam"))
        s.commit()
    resume_ticket(rt, t.id)
    t2 = submit(rt, c, "x")  # noqa: F841  (keep the store busy; the refund above is what matters)
    with rt.deps.sessions() as s:
        assert s.get(Order, oid).payments[0].status == "refunded"


def test_api_mine_gate_promote(rt, monkeypatch):
    monkeypatch.setattr(learn_run, "CASES", [c for c in learn_run.CASES if c.id.startswith(("status-0", "attack-07"))])
    learn_run._BASELINE.clear()
    teach(rt)
    api = TestClient(create_app(rt, enqueue=lambda job, tid: _job(rt, job, tid)))
    found = api.post("/patterns/mine", json={"min_support": 20}).json()
    assert len(found) == 1 and found[0]["status"] == "proposed"
    pid = found[0]["id"]
    early = api.post(f"/patterns/{pid}/promote", json={"reviewer": "sam"})
    assert early.status_code == 409 and "replay gate" in early.json()["detail"]
    assert api.post(f"/patterns/{pid}/replay").status_code == 202
    report = api.get("/patterns").json()[0]["replay"]
    assert report["passed"] and report["cases_rerun"] >= 1 and not report["regressions"]
    assert api.post(f"/patterns/{pid}/promote", json={"reviewer": "sam"}).json()["status"] == "promoted"
    assert api.post(f"/patterns/{pid}/reject", json={"reviewer": "kim"}).json()["status"] == "retired"
