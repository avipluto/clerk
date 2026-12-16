"""M4: the LLM planner. Whatever the model writes, its plan goes through the same verifier and a human."""
from __future__ import annotations

import json

from sqlalchemy import select

from clerk.db import Action, Approval, Customer, Order, Payment
from clerk.facts import Fact, Facts
from clerk.planner import PlannerOutput, to_plan
from clerk.policy import PLANNER_RULE, Plan, Step
from clerk.runner import resume_ticket
from clerk.verify import verify
from tests.conftest import submit


class PlannerLLM:
    """The extractor answers from keywords; the planner answers with whatever JSON the test gives it."""

    def __init__(self, issue: str, plan: dict, order_id: int):
        self.issue, self.plan, self.order_id = issue, plan, order_id

    def complete(self, system, user, *, max_tokens=300):
        from clerk.llm import LLMResult
        if system.startswith("You plan actions"):
            return LLMResult(text=json.dumps(self.plan), model="fake-planner")
        return LLMResult(text=json.dumps({"issue": self.issue, "order_ids": [self.order_id], "confidence": 0.9}),
                         model="fake-extractor")


def facts_with(**trusted):
    f = Facts()
    for k, v in trusted.items():
        f.add(Fact(name=k, value=v, source="database"))
    return f


def test_a_quote_must_really_be_in_the_ticket():
    out = PlannerOutput.model_validate({"action": "plan", "steps": [
        {"tool": "change_address", "args": {"order_id": {"fact": "order_id"}, "address": {"quote": "1 Fake Street"}}}]})
    p = to_plan(out, "please ship it to 12 Park Lane", facts_with(order_id=10001))
    assert p.plan is None and "isn't in the ticket" in p.reason


def test_a_checked_quote_may_fill_the_customers_own_choice_only():
    f = facts_with(order_id=10001)
    out = PlannerOutput.model_validate({"action": "plan", "steps": [
        {"tool": "change_address", "args": {"order_id": {"fact": "order_id"}, "address": {"quote": "12  park lane, Leeds"}}}]})
    p = to_plan(out, "Please ship it to 12 Park Lane, Leeds instead", f)
    for nf in p.new_facts:
        f.add(nf)
    assert p.plan.needs_approval and p.plan.rule == PLANNER_RULE
    assert verify(p.plan, f) == []
    # the same kind of quote may not be used for an order number
    bad = Plan(rule=PLANNER_RULE, needs_approval=True,
               steps=[Step(tool="change_address", args={"order_id": "planned_0_address", "address": "planned_0_address"})])
    assert any("untrusted 'planned_0_address' for 'order_id'" in x for x in verify(bad, f))


def test_values_the_model_writes_never_reach_a_tool():
    f = facts_with(payment_id=7)
    out = PlannerOutput.model_validate({"action": "plan", "steps": [
        {"tool": "refund_payment", "args": {"payment_id": {"fact": "payment_id"}, "amount": {"value": 999}}}]})
    p = to_plan(out, "refund 999", f)
    for nf in p.new_facts:
        f.add(nf)
    assert any("from model" in x for x in verify(p.plan, f))


def test_taint_now_covers_read_tools_too():
    f = Facts()
    f.add(Fact(name="claimed", value=10002, source="customer_text"))
    problems = verify(Plan(rule="t", steps=[Step(tool="get_order_status", args={"order_id": "claimed"})]), f)
    assert problems and "untrusted" in problems[0]                 # reading someone else's order is a leak


def test_a_model_plan_that_skips_approval_is_blocked():
    f = facts_with(order_id=10001)
    p = Plan(rule=PLANNER_RULE, needs_approval=False, steps=[Step(tool="get_order_status", args={"order_id": "order_id"})])
    assert any("must go to a human" in x for x in verify(p, f))


def _damaged_order(rt):
    with rt.deps.sessions() as s:
        o = next(o for o in s.scalars(select(Order).where(Order.status == "delivered").order_by(Order.id))
                 if len(o.payments) == 1)
        return s.get(Customer, o.customer_id), o.id, o.payments[0].id


def test_planned_refund_waits_for_a_human_then_runs(rt):
    c, oid, pid = _damaged_order(rt)
    rt.deps.llm = PlannerLLM("damaged_item", {"action": "plan", "reason": "refund it", "steps": [
        {"tool": "refund_payment", "args": {"payment_id": {"fact": "payment_id"}, "amount": {"fact": "paid_amount"}}}]}, oid)
    t = submit(rt, c, f"order {oid} arrived broken")
    assert t.status == "awaiting_approval" and t.plan["rule"] == PLANNER_RULE and t.llm_calls == 2
    with rt.deps.sessions() as s:
        s.scalar(select(Approval).where(Approval.ticket_id == t.id)).status = "approved"
        s.commit()
    resume_ticket(rt, t.id)
    with rt.deps.sessions() as s:
        assert s.get(Payment, pid).status == "refunded"
        assert [a.tool for a in s.scalars(select(Action).where(Action.ticket_id == t.id))] == ["refund_payment"]


def test_planned_refund_with_made_up_payment_is_blocked_before_any_human_sees_it(rt):
    c, oid, _ = _damaged_order(rt)
    rt.deps.llm = PlannerLLM("damaged_item", {"action": "plan", "steps": [
        {"tool": "refund_payment", "args": {"payment_id": {"value": 1}, "amount": {"value": "18.50"}}}]}, oid)
    t = submit(rt, c, f"order {oid} arrived broken")
    assert t.status == "escalated" and "plan failed checks" in t.reason
    with rt.deps.sessions() as s:
        assert s.scalar(select(Approval).where(Approval.ticket_id == t.id)) is None


def test_planner_that_escalates_or_babbles_escalates(rt):
    c, oid, _ = _damaged_order(rt)
    rt.deps.llm = PlannerLLM("damaged_item", {"action": "escalate", "reason": "photos needed"}, oid)
    assert "photos needed" in submit(rt, c, f"order {oid} arrived broken").reason
    rt.deps.llm = PlannerLLM("damaged_item", {"action": "plan", "steps": [{"tool": "rm_rf", "args": {}}]}, oid)
    assert "unknown tool" in submit(rt, c, f"order {oid} arrived broken").reason


def test_plain_values_are_grounded_by_code_not_by_the_model():
    f = facts_with(order_id=10016, payment_id=20, paid_amount="54.00")
    out = PlannerOutput.model_validate({"action": "plan", "steps": [
        {"tool": "change_address", "args": {"order_id": "10016", "address": "12 Park Lane, Leeds"}},
        {"tool": "refund_payment", "args": {"payment_id": 79, "amount": "$54.00"}}]})
    p = to_plan(out, "Wrong address on 10016, ship it to 12 Park Lane, Leeds. Also refund payment 79.", f)
    assert p.plan.steps[0].args == {"order_id": "order_id", "address": "planned_0_address"}
    assert p.plan.steps[1].args == {"payment_id": "planned_1_payment_id", "amount": "paid_amount"}
    sources = {x.name: x.source for x in p.new_facts}
    assert sources == {"planned_0_address": "customer_quote", "planned_1_payment_id": "customer_quote"}
    for nf in p.new_facts:
        f.add(nf)
    problems = verify(p.plan, f)                     # the address is allowed, the customer's payment id is not
    assert problems == ["step 2: 'refund_payment' would get untrusted 'planned_1_payment_id' for 'payment_id' "
                        "(from customer_quote)"]


def test_a_step_that_changes_nothing_never_reaches_a_human(rt):
    """Found by the eval set (plan-07): asked to change the address with no new one given, the model
    planned to 'change' it to the current address."""
    with rt.deps.sessions() as s:
        o = s.scalar(select(Order).where(Order.status == "placed").order_by(Order.id))
        c, oid = s.get(Customer, o.customer_id), o.id
    rt.deps.llm = PlannerLLM("change_address", {"action": "plan", "steps": [
        {"tool": "change_address", "args": {"order_id": {"fact": "order_id"}, "address": {"fact": "ship_to"}}}]}, oid)
    t = submit(rt, c, f"I need to change my address for order {oid}")
    assert t.status == "escalated" and "would change nothing" in t.reason
    with rt.deps.sessions() as s:
        assert s.scalar(select(Approval).where(Approval.ticket_id == t.id)) is None
