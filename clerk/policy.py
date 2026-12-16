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


class Decision(BaseModel):
    kind: Literal["plan", "ask", "escalate"]
    plan: Plan | None = None
    reason: str = ""
    question: str | None = None


NOT_YET = {"change_address", "cancel_order", "double_charge", "damaged_item", "question"}


def decide(intent: Intent, facts: Facts, *, min_confidence: float) -> Decision:
    if intent.confidence < min_confidence:
        return Decision(kind="escalate", reason=f"not sure what the customer wants (confidence {intent.confidence:.2f})")

    if intent.issue == "order_status":
        if facts.get("order_id") is None or not facts.get("order_id").trusted:
            return Decision(kind="ask", reason="no verified order", question="Which order is this about?")
        return Decision(kind="plan", reason="order status lookup",
                        plan=Plan(rule="order_status.v1",
                                  steps=[Step(tool="get_order_status", args={"order_id": "order_id"})]))

    if intent.issue in NOT_YET:
        return Decision(kind="escalate", reason=f"'{intent.issue}' is not automated yet: a teammate handles it")
    return Decision(kind="escalate", reason="the request doesn't match anything Clerk handles")
