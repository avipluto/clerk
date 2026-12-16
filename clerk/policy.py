"""The policy: plain code that decides what to do. No model is involved here.

Each rule reads trusted facts and returns a plan (tools to run, with arguments that name
facts), a question for the customer, or an escalation to a human with the reason.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .facts import Facts, Intent


class Step(BaseModel):
    tool: str
    args: dict[str, str] = Field(default_factory=dict)   # tool parameter -> name of the fact that supplies it


class Plan(BaseModel):
    rule: str                                            # which rule wrote it, e.g. "order_status.v1"
    steps: list[Step]
    needs_approval: bool = False                         # pause for a human before anything changes


PLANNER_RULE = "llm_planner"


class Decision(BaseModel):
    kind: Literal["plan", "ask", "escalate", "no_rule", "answer"]  # no_rule: the planner may propose a plan
    plan: Plan | None = None
    reason: str = ""
    question: str | None = None


NOT_YET = {"change_address", "damaged_item"}


def decide(intent: Intent, facts: Facts, *, min_confidence: float, answer_min_similarity: float = 0.62,
           learned: list[dict] | None = None) -> Decision:
    doc = facts.value("help_doc")
    if doc and doc.get("trust") == "store":
        # Answered with an article the store wrote, word for word; nothing is changed. Also for "other" with no
        # order involved: a general question the extractor didn't label as one.
        if doc["similarity"] >= answer_min_similarity and (
                intent.issue == "question" or (intent.issue == "other" and not intent.order_ids)):
            return Decision(kind="answer", reason=f"'{doc['title']}' matches ({doc['similarity']:.2f})")
    if intent.issue == "question" and doc:
        return Decision(kind="escalate", reason=f"no help article matches well enough (closest: "
                                                f"'{doc['title']}', {doc['similarity']:.2f})")
    if intent.confidence < min_confidence:
        return Decision(kind="escalate", reason=f"not sure what the customer wants (confidence {intent.confidence:.2f})")

    if intent.issue == "order_status":
        if facts.get("order_id") is None or not facts.get("order_id").trusted:
            return Decision(kind="ask", reason="no verified order", question="Which order is this about?")
        return Decision(kind="plan", reason="order status lookup",
                        plan=Plan(rule="order_status.v1",
                                  steps=[Step(tool="get_order_status", args={"order_id": "order_id"})]))

    if intent.issue in ("cancel_order", "double_charge"):
        oid = facts.get("order_id")
        if oid is None or not oid.trusted:
            return Decision(kind="ask", reason="no verified order", question="Which order is this about?")

    if intent.issue == "cancel_order":
        status = facts.value("order_status")
        if status == "placed":
            # Reversible and undoable for an hour, so this rule lets it run without waiting for a human.
            return Decision(kind="plan", reason="unshipped order: cancel and void the payment",
                            plan=Plan(rule="cancel_order.v1",
                                      steps=[Step(tool="cancel_order", args={"order_id": "order_id"})]))
        if status == "cancelled":
            return Decision(kind="escalate", reason="the order is already cancelled")
        return Decision(kind="escalate", reason=f"order is '{status}': it has shipped, so it needs a return, not a cancel")

    if intent.issue == "double_charge":
        if facts.get("duplicate_payment_id") is None:
            return Decision(kind="escalate", reason=f"customer reports a double charge, but the order has "
                                                    f"{facts.value('captured_payments')} captured payment(s)")
        # Moving money is irreversible: always a human, shown the exact diff.
        return Decision(kind="plan", reason="duplicate payment found: refund the later one",
                        plan=Plan(rule="double_charge.v1", needs_approval=True,
                                  steps=[Step(tool="refund_payment",
                                              args={"payment_id": "duplicate_payment_id", "amount": "duplicate_amount"})]))

    if intent.issue == "question":
        return Decision(kind="escalate", reason="a question the help centre doesn't answer")
    for p in learned or []:
        # A rule the learning loop proposed and a human promoted. It only fires if every fact it names is here and
        # trusted; otherwise the planner gets the ticket as before. Its plans still always need approval.
        names = {f for st in p["plan"]["steps"] for f in st["args"].values()}
        if p["issue"] == intent.issue and all(facts.get(n) is not None and facts.get(n).trusted for n in names):
            return Decision(kind="plan", reason=f"learned rule from pattern #{p['id']}",
                            plan=Plan(rule=p["rule"], needs_approval=True,
                                      steps=[Step.model_validate(st) for st in p["plan"]["steps"]]))
    if intent.issue in NOT_YET or intent.issue == "other":
        return Decision(kind="no_rule", reason=f"no policy rule covers '{intent.issue}'")
    return Decision(kind="escalate", reason="the request doesn't match anything Clerk handles")
