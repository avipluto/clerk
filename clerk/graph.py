r"""One ticket's run, as a LangGraph graph.

    intake -> fast_path -> extract -> lookup -> policy -> verify -> execute -> respond
                               \________\_________\_________\_______________/
                                 any step may finish early: ask the customer or escalate

LangGraph is the workflow engine here, not an agent loop: it runs the steps in order, saves
the state after each one (checkpointer, keyed by ticket id) and, from M2, pauses for approval.
Only `extract` calls a model. Deciding happens in `policy`, in code.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session, sessionmaker

from . import reply as replies
from .db import Customer, Ticket
from .events import Publisher, emit
from .extract import extract
from .facts import Facts, Intent
from .llm import LLM
from .lookup import resolve_order
from .policy import Decision, decide
from .tools import REGISTRY, ToolError
from .verify import verify


class RunState(TypedDict, total=False):
    ticket_id: str
    customer_id: int
    customer_name: str
    text: str
    intent: dict | None
    facts: list[dict]
    decision: dict | None
    outcome: str | None          # resolved | ask | escalate
    reason: str
    question: str | None
    llm_calls: int
    llm_tokens: int


@dataclass
class Deps:
    sessions: sessionmaker[Session]
    llm: LLM
    publisher: Publisher
    min_confidence: float = 0.6


def build_graph(deps: Deps, checkpointer: Any = None):
    def log(s: Session, state: RunState, step: str, message: str, data: dict | None = None) -> None:
        emit(s, deps.publisher, state["ticket_id"], step, message, data)

    def intake(state: RunState) -> RunState:
        with deps.sessions() as s:
            t = s.get(Ticket, state["ticket_id"])
            c = s.get(Customer, t.customer_id)
            t.status = "running"
            s.commit()
            log(s, state, "intake", f"Ticket from {c.name}", {"customer_id": c.id})
            return {"customer_id": c.id, "customer_name": c.name, "text": t.text, "facts": [],
                    "llm_calls": 0, "llm_tokens": 0, "outcome": None}

    def fast_path(state: RunState) -> RunState:
        with deps.sessions() as s:
            log(s, state, "fast_path", "No learned pattern matches yet (patterns are learned from M6)")
        return {}

    def extract_step(state: RunState) -> RunState:
        result = extract(deps.llm, state["text"])
        calls = len(result.calls)
        tokens = sum(c.prompt_tokens + c.completion_tokens for c in result.calls)
        update: RunState = {"llm_calls": state["llm_calls"] + calls, "llm_tokens": state["llm_tokens"] + tokens}
        with deps.sessions() as s:
            if result.intent is None:
                log(s, state, "extract", f"Couldn't read the ticket: {result.error}", {"llm_calls": calls})
                return {**update, "outcome": "escalate", "reason": f"extractor failed: {result.error}"}
            model = result.calls[-1].model if result.calls else ""
            log(s, state, "extract", f"Read as '{result.intent.issue}' (confidence {result.intent.confidence:.2f})",
                {"intent": result.intent.model_dump(), "model": model, "llm_calls": calls, "tokens": tokens})
            t = s.get(Ticket, state["ticket_id"])
            t.intent = result.intent.model_dump()
            s.commit()
        return {**update, "intent": result.intent.model_dump()}

    def lookup(state: RunState) -> RunState:
        intent = Intent.model_validate(state["intent"])
        with deps.sessions() as s:
            found = resolve_order(s, state["customer_id"], intent)
            facts = Facts(state["facts"])
            for f in found.facts:
                facts.add(f)
            if found.question:
                log(s, state, "lookup", "Need to ask the customer which order", {"question": found.question})
                return {"facts": facts.dump(), "outcome": "ask", "question": found.question,
                        "reason": "order not identified"}
            oid = facts.get("order_id")
            log(s, state, "lookup", f"Verified order #{oid.value}" if oid else "No order needed",
                {"evidence": oid.evidence if oid else None})
        return {"facts": facts.dump()}

    def policy(state: RunState) -> RunState:
        d: Decision = decide(Intent.model_validate(state["intent"]), Facts(state["facts"]),
                             min_confidence=deps.min_confidence)
        with deps.sessions() as s:
            if d.kind == "plan":
                log(s, state, "policy", f"Rule {d.plan.rule}: {len(d.plan.steps)} step(s)", {"plan": d.plan.model_dump()})
                t = s.get(Ticket, state["ticket_id"])
                t.plan = d.plan.model_dump()
                s.commit()
                return {"decision": d.model_dump()}
            log(s, state, "policy", f"{'Ask' if d.kind == 'ask' else 'Escalate'}: {d.reason}")
        return {"decision": d.model_dump(), "outcome": d.kind, "reason": d.reason, "question": d.question}

    def verify_step(state: RunState) -> RunState:
        d = Decision.model_validate(state["decision"])
        problems = verify(d.plan, Facts(state["facts"]))
        with deps.sessions() as s:
            if problems:
                log(s, state, "verify", "Plan blocked: " + "; ".join(problems), {"problems": problems})
                return {"outcome": "escalate", "reason": "plan failed checks: " + "; ".join(problems)}
            log(s, state, "verify", "Plan passed all checks")
        return {}

    def execute(state: RunState) -> RunState:
        d = Decision.model_validate(state["decision"])
        facts = Facts(state["facts"])
        with deps.sessions() as s:
            for step in d.plan.steps:
                tool = REGISTRY[step.tool]
                args = {p: facts.value(f) for p, f in step.args.items()}
                try:
                    for f in tool.run(s, args):
                        facts.add(f)
                except ToolError as e:
                    log(s, state, "execute", f"{tool.name} failed: {e}")
                    return {"facts": facts.dump(), "outcome": "escalate", "reason": f"tool failed: {e}"}
                log(s, state, "execute", f"Ran {tool.name} ({tool.risk.value})", {"tool": tool.name, "args": args})
        return {"facts": facts.dump(), "outcome": "resolved"}

    def respond(state: RunState) -> RunState:
        outcome, name = state.get("outcome"), state.get("customer_name", "there")
        if outcome == "resolved":
            text, status = replies.order_status_reply(name, Facts(state["facts"])), "resolved"
        elif outcome == "ask":
            text, status = replies.ask_reply(name, state.get("question") or "which order is this about?"), "needs_info"
        else:
            text, status = replies.escalated_reply(name), "escalated"
        with deps.sessions() as s:
            t = s.get(Ticket, state["ticket_id"])
            t.status, t.reply = status, text
            t.reason = None if status == "resolved" else state.get("reason")
            t.llm_calls, t.llm_tokens = state.get("llm_calls", 0), state.get("llm_tokens", 0)
            s.commit()
            log(s, state, "respond", f"Done: {status}", {"status": status, "reply": text})
        return {}

    def next_or_respond(nxt: str):
        return lambda state: "respond" if state.get("outcome") else nxt

    g = StateGraph(RunState)
    for name, fn in [("intake", intake), ("fast_path", fast_path), ("extract", extract_step), ("lookup", lookup),
                     ("policy", policy), ("verify", verify_step), ("execute", execute), ("respond", respond)]:
        g.add_node(name, fn)
    g.add_edge(START, "intake")
    g.add_edge("intake", "fast_path")
    g.add_edge("fast_path", "extract")
    g.add_conditional_edges("extract", next_or_respond("lookup"), ["lookup", "respond"])
    g.add_conditional_edges("lookup", next_or_respond("policy"), ["policy", "respond"])
    g.add_conditional_edges("policy", next_or_respond("verify"), ["verify", "respond"])
    g.add_conditional_edges("verify", next_or_respond("execute"), ["execute", "respond"])
    g.add_edge("execute", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer)
