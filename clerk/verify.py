"""Check a plan before anything runs. Returns the list of problems; empty means it may run.

The taint rule is the important one: a tool that changes anything may only receive trusted
facts. A refund amount or an order number typed by the customer can never reach such a tool,
however the plan was written (by a policy rule now, by the LLM planner from M4).
"""
from __future__ import annotations

from .facts import Facts
from .policy import PLANNER_RULE, Plan
from .tools import REGISTRY, Risk

MAX_STEPS = 5


def verify(plan: Plan, facts: Facts) -> list[str]:
    problems: list[str] = []
    if not plan.steps:
        problems.append("the plan has no steps")
    if len(plan.steps) > MAX_STEPS:
        problems.append(f"the plan has {len(plan.steps)} steps (limit {MAX_STEPS})")
    for i, step in enumerate(plan.steps, 1):
        tool = REGISTRY.get(step.tool)
        if tool is None:
            problems.append(f"step {i}: unknown tool '{step.tool}'")
            continue
        if tool.risk is Risk.IRREVERSIBLE and not plan.needs_approval:
            problems.append(f"step {i}: irreversible tool '{tool.name}' in a plan that skips approval")
        if set(step.args) != set(tool.params):
            problems.append(f"step {i}: {tool.name} takes {sorted(tool.params)}, got {sorted(step.args)}")
        for param, fact_name in step.args.items():
            fact = facts.get(fact_name)
            if fact is None:
                problems.append(f"step {i}: argument '{param}' names a missing fact '{fact_name}'")
            elif fact.trusted:
                continue
            elif param in tool.customer_params and fact.source == "customer_quote":
                continue                                   # the customer may choose their own address
            else:
                problems.append(f"step {i}: '{tool.name}' would get untrusted '{fact_name}' for '{param}' "
                                f"(from {fact.source})")
        if plan.rule == PLANNER_RULE and not plan.needs_approval:
            problems.append(f"step {i}: a plan written by the model must go to a human")
    return problems
