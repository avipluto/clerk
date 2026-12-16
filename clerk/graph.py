r"""One ticket's run, as a LangGraph graph.

    intake -> fast_path -> extract -> lookup -> policy -> verify -> preview -> [approval] -> execute -> respond
                               \________\_________\_________\_________\__________\______________/
                                     any step may finish early: ask the customer or escalate

LangGraph is the workflow engine here, not an agent loop: it runs the steps in order, saves
the state after each one (checkpointer, keyed by ticket id), and `approval` pauses the run with
`interrupt` until a human decides. The pause lives in Postgres, so workers can restart meanwhile.
Only `extract` calls a model. Deciding happens in `policy`, in code.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from . import reply as replies
from .db import Action, Approval, Customer, Pattern, Ticket
from .events import Publisher, emit
from . import learning
from .extract import extract, order_numbers
from .facts import Fact, Facts, Intent
from .llm import LLM
from .lookup import gather, resolve_order
from .memory import MemoryStore
from .planner import plan as llm_plan
from .policy import PLANNER_RULE, Decision, decide
from .tools import REGISTRY, DiffLine, Risk, ToolError, apply_diff
from .verify import verify


class RunState(TypedDict, total=False):
    ticket_id: str
    customer_id: int
    customer_name: str
    text: str
    intent: dict | None
    facts: list[dict]
    decision: dict | None
    diffs: dict[str, list[dict]]     # step index -> the diff its dry run proposed
    approval_id: int | None
    done: list[dict]                 # the changes execute applied: [{"tool", "args"}]
    fast_path: int | None            # the learned pattern that read the ticket, if one did
    outcome: str | None              # resolved | ask | escalate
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
    memory: "MemoryStore | None" = None
    answer_min_similarity: float = 0.62      # a help article must match at least this well to answer with it


def idempotency_key(ticket_id: str, step: int, tool: str) -> str:
    return f"{ticket_id}:{step}:{tool}"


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
            return {"customer_id": c.id, "customer_name": c.name, "text": t.text, "facts": [], "diffs": {},
                    "intent": None, "fast_path": None,
                    "approval_id": None, "llm_calls": 0, "llm_tokens": 0, "outcome": None}

    def promoted(s: Session) -> list[dict]:
        return [learning.view(p) for p in s.scalars(select(Pattern).where(Pattern.status == "promoted")
                                                     .order_by(Pattern.id))]

    def fast_path(state: RunState) -> RunState:
        """A promoted pattern may read the ticket instead of the LLM. Nothing after this step changes."""
        with deps.sessions() as s:
            patterns = promoted(s)
            hit = learning.read(patterns, state["text"]) if patterns else None
            if hit is None:
                log(s, state, "fast_path", f"No learned pattern is sure about this ticket ({len(patterns)} promoted)"
                    if patterns else "No promoted patterns yet")
                return {}
            p, prob = hit
            intent = Intent(issue=p["issue"], order_ids=order_numbers(state["text"][:4000]), confidence=round(prob, 3),
                            summary=f"read by learned pattern #{p['id']}")
            t = s.get(Ticket, state["ticket_id"])
            t.intent = intent.model_dump()
            s.commit()
            log(s, state, "fast_path", f"Read as '{p['issue']}' by pattern #{p['id']} (p={prob:.3f}); no LLM call",
                {"pattern": p["id"], "intent": intent.model_dump()})
        return {"intent": intent.model_dump(), "fast_path": p["id"]}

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
                {"intent": result.intent.model_dump(), "model": model, "llm_calls": calls, "tokens": tokens,
                 "model_order_ids": result.model_order_ids})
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
            if oid is not None:
                for f in gather(s, intent.issue, oid.value):
                    facts.add(f)
            if (intent.issue == "question" or (intent.issue == "other" and not intent.order_ids)) \
                    and deps.memory is not None:
                try:
                    found_docs = deps.memory.search(state["text"], kind="doc", k=2, trust=("store",))
                except Exception as e:  # noqa: BLE001  memory is a help, never a reason to fail a ticket
                    log(s, state, "memory", f"Help docs unavailable: {type(e).__name__}")
                else:
                    if found_docs.ignored:
                        log(s, state, "memory", f"Ignored {len(found_docs.ignored)} index entries Postgres doesn't vouch for",
                            {"ignored": found_docs.ignored})
                    if found_docs.hits:
                        top = found_docs.hits[0]
                        facts.add(Fact(name="help_doc", source="docs",
                                       value={"id": top.memory.id, "title": top.memory.title, "answer": top.memory.answer,
                                              "trust": top.memory.trust, "similarity": top.similarity},
                                       evidence=f"help centre: '{top.memory.title}' (similarity {top.similarity:.2f})"))
                        log(s, state, "memory", f"Closest help article: '{top.memory.title}' ({top.similarity:.2f})",
                            {"hits": [{"id": h.memory.id, "similarity": h.similarity} for h in found_docs.hits]})
            log(s, state, "lookup", f"Verified order #{oid.value}" if oid else "No order needed",
                {"facts": {f["name"]: f["value"] for f in facts.dump() if f["trusted"]}})
        return {"facts": facts.dump()}

    def policy(state: RunState) -> RunState:
        with deps.sessions() as s:
            learned = [p for p in promoted(s) if p["plan"]]
        d: Decision = decide(Intent.model_validate(state["intent"]), Facts(state["facts"]),
                             min_confidence=deps.min_confidence, answer_min_similarity=deps.answer_min_similarity,
                             learned=learned)
        with deps.sessions() as s:
            if d.kind == "plan":
                note = ", needs approval" if d.plan.needs_approval else ""
                log(s, state, "policy", f"Rule {d.plan.rule}: {len(d.plan.steps)} step(s){note}", {"plan": d.plan.model_dump()})
                t = s.get(Ticket, state["ticket_id"])
                t.plan = d.plan.model_dump()
                s.commit()
                return {"decision": d.model_dump()}
            if d.kind == "answer":
                log(s, state, "policy", f"Answer from the help centre: {d.reason}")
                return {"decision": d.model_dump(), "outcome": "answered", "reason": d.reason}
            if d.kind == "no_rule":
                log(s, state, "policy", f"No rule covers this ({d.reason}); asking the planner")
                return {"decision": d.model_dump()}
            log(s, state, "policy", f"{'Ask' if d.kind == 'ask' else 'Escalate'}: {d.reason}")
        return {"decision": d.model_dump(), "outcome": d.kind, "reason": d.reason, "question": d.question}

    def past_cases(state: RunState, issue: str) -> list[dict]:
        """What humans approved for similar tickets: the actions only, never the customers' words.
        If similar cases disagree, show none and flag them for review."""
        if deps.memory is None:
            return []
        try:
            found = deps.memory.search(state["text"], kind="case", k=3, trust=("approved",))
        except Exception:  # noqa: BLE001
            return []
        close = [h for h in found.hits if h.similarity >= deps.answer_min_similarity and h.memory.data
                 and h.memory.data.get("issue") == issue]
        shapes = {tuple(h.memory.data.get("tools") or []) for h in close}
        if len(shapes) > 1:
            deps.memory.flag([h.memory.id for h in close], f"similar '{issue}' cases were handled differently: "
                             + " vs ".join("+".join(t) or "nothing" for t in sorted(shapes)))
            with deps.sessions() as s:
                log(s, state, "memory", "Similar past cases disagree; not using them, flagged for review",
                    {"cases": [h.memory.id for h in close]})
            return []
        return [{"issue": h.memory.data["issue"], "tools": h.memory.data.get("tools"),
                 "outcome": h.memory.data.get("outcome")} for h in close]

    def planner(state: RunState) -> RunState:
        """No rule fits: the model proposes a plan once. A human always reviews it."""
        facts = Facts(state["facts"])
        issue = (state.get("intent") or {}).get("issue", "other")
        hints = past_cases(state, issue)
        p = llm_plan(deps.llm, state["text"], issue, facts, hints=hints)
        calls = len(p.calls)
        tokens = sum(c.prompt_tokens + c.completion_tokens for c in p.calls)
        update: RunState = {"llm_calls": state["llm_calls"] + calls, "llm_tokens": state["llm_tokens"] + tokens}
        with deps.sessions() as s:
            if p.plan is None:
                log(s, state, "planner", f"No plan: {p.reason}", {"llm_calls": calls})
                return {**update, "outcome": "escalate", "reason": p.reason}
            for f in p.new_facts:
                facts.add(f)
            log(s, state, "planner", f"Proposed {len(p.plan.steps)} step(s) for review: {p.reason}",
                {"plan": p.plan.model_dump(), "new_facts": [f.model_dump(mode="json") for f in p.new_facts],
                 "llm_calls": calls, "tokens": tokens})
            t = s.get(Ticket, state["ticket_id"])
            t.plan = p.plan.model_dump()
            s.commit()
        return {**update, "facts": facts.dump(),
                "decision": Decision(kind="plan", reason=p.reason, plan=p.plan).model_dump()}

    def verify_step(state: RunState) -> RunState:
        d = Decision.model_validate(state["decision"])
        problems = verify(d.plan, Facts(state["facts"]))
        with deps.sessions() as s:
            if problems:
                log(s, state, "verify", "Plan blocked: " + "; ".join(problems), {"problems": problems})
                return {"outcome": "escalate", "reason": "plan failed checks: " + "; ".join(problems)}
            log(s, state, "verify", "Plan passed all checks")
        return {}

    def preview(state: RunState) -> RunState:
        """Dry-run every step that changes data. If the plan needs a human, open an approval."""
        plan = Decision.model_validate(state["decision"]).plan
        facts = Facts(state["facts"])
        diffs: dict[str, list[dict]] = {}
        with deps.sessions() as s:
            for i, step in enumerate(plan.steps):
                tool = REGISTRY[step.tool]
                if tool.dry_run is None:
                    continue
                try:
                    lines = tool.dry_run(s, {p: facts.value(f) for p, f in step.args.items()})
                    if not any(d.applies and d.before != d.after for d in lines):
                        raise ToolError("it would change nothing")
                except ToolError as e:
                    log(s, state, "preview", f"{tool.name} can't run: {e}")
                    return {"outcome": "escalate", "reason": f"dry run failed: {e}"}
                diffs[str(i)] = [d.model_dump(mode="json") for d in lines]
            shown = [str(DiffLine.model_validate(d)) for lines in diffs.values() for d in lines]
            if not plan.needs_approval:
                log(s, state, "preview", "Changes: " + "; ".join(shown) if shown else "No changes (read only)",
                    {"diff": diffs})
                return {"diffs": diffs}
            used = {f for step in plan.steps for f in step.args.values()} | {"order_id"}
            evidence = [{"fact": f.name, "value": f.value, "source": f.source, "trusted": f.trusted, "evidence": f.evidence}
                        for f in (facts.get(n) for n in sorted(used)) if f is not None]
            claimed = facts.value("claimed_order_ids") or []
            warnings = [f"The message also mentions order(s) {', '.join(f'#{o}' for o in claimed if o != facts.value('order_id'))}"
                        " that this plan does not touch"] if set(claimed) - {facts.value("order_id")} else []
            # A worker that died after this commit but before the checkpoint re-runs this node: reuse the row.
            a = s.scalar(select(Approval).where(Approval.ticket_id == state["ticket_id"], Approval.status == "pending"))
            if a is None:
                a = Approval(ticket_id=state["ticket_id"], plan=plan.model_dump(), diff=diffs,
                             evidence=evidence, warnings=warnings)
                s.add(a)
            t = s.get(Ticket, state["ticket_id"])
            t.status = "awaiting_approval"
            t.llm_calls, t.llm_tokens = state.get("llm_calls", 0), state.get("llm_tokens", 0)
            s.commit()
            log(s, state, "preview", "Waiting for approval: " + "; ".join(shown),
                {"approval_id": a.id, "diff": diffs})
            return {"diffs": diffs, "approval_id": a.id}

    def approval(state: RunState) -> RunState:
        # Pauses here; the run resumes from the checkpoint with the reviewer's decision.
        # Nothing before interrupt() may have side effects: on resume this node runs again from the top.
        decision = interrupt({"approval_id": state["approval_id"], "diff": state["diffs"]})
        with deps.sessions() as s:
            who, note = decision.get("reviewer") or "a reviewer", decision.get("note") or ""
            if decision.get("decision") != "approve":
                log(s, state, "approval", f"Rejected by {who}" + (f": {note}" if note else ""))
                return {"outcome": "escalate", "reason": f"rejected by {who}" + (f": {note}" if note else "")}
            t = s.get(Ticket, state["ticket_id"])
            t.status = "running"
            s.commit()
            log(s, state, "approval", f"Approved by {who}" + (f": {note}" if note else ""))
        return {}

    def execute(state: RunState) -> RunState:
        plan = Decision.model_validate(state["decision"]).plan
        facts = Facts(state["facts"])
        tid = state["ticket_id"]
        done: list[dict] = []
        with deps.sessions() as s:
            for i, step in enumerate(plan.steps):
                tool = REGISTRY[step.tool]
                args = {p: facts.value(f) for p, f in step.args.items()}
                if tool.risk is Risk.SAFE:
                    try:
                        for f in tool.read(s, args):
                            facts.add(f)
                    except ToolError as e:
                        log(s, state, "execute", f"{tool.name} failed: {e}")
                        return {"facts": facts.dump(), "outcome": "escalate", "reason": f"tool failed: {e}"}
                    log(s, state, "execute", f"Ran {tool.name} (safe)", {"tool": tool.name, "args": args})
                    continue

                key = idempotency_key(tid, i, tool.name)
                if s.scalar(select(Action.id).where(Action.key == key)) is not None:
                    log(s, state, "execute", f"{tool.name} already done (idempotency key {key}); not repeating it")
                    done.append({"tool": tool.name, "args": args})
                    continue
                proposed = [DiffLine.model_validate(d) for d in state["diffs"][str(i)]]
                try:
                    try:                                    # the data may have moved since the preview / approval
                        now = tool.dry_run(s, args)
                    except ToolError as e:
                        raise ToolError(f"the data changed since the change was previewed ({e})") from e
                    if now != proposed:
                        raise ToolError("the data changed since the change was previewed")
                    apply_diff(s, proposed)
                    s.add(Action(key=key, ticket_id=tid, tool=tool.name, risk=tool.risk.value, args=args,
                                 diff=[d.model_dump(mode="json") for d in proposed],
                                 approval_id=state.get("approval_id")))
                    s.commit()                              # the change and its record land together, once
                except IntegrityError:                      # another worker committed this step first
                    s.rollback()
                    log(s, state, "execute", f"{tool.name} already done by another worker; not repeating it")
                    continue
                except ToolError as e:
                    s.rollback()
                    log(s, state, "execute", f"{tool.name} stopped: {e}")
                    return {"facts": facts.dump(), "outcome": "escalate", "reason": f"{tool.name} stopped: {e}"}
                done.append({"tool": tool.name, "args": args})
                log(s, state, "execute", f"Applied {tool.name} ({tool.risk.value}): "
                    + "; ".join(str(d) for d in proposed), {"tool": tool.name, "args": args, "key": key})
        return {"facts": facts.dump(), "outcome": "resolved", "done": done}

    def respond(state: RunState) -> RunState:
        outcome, name = state.get("outcome"), state.get("customer_name", "there")
        if outcome == "resolved":
            issue = (state.get("intent") or {}).get("issue", "order_status")
            rule = ((state.get("decision") or {}).get("plan") or {}).get("rule")
            facts = Facts(state["facts"])
            text = (replies.done_reply(name, facts, state.get("done") or [])
                    if rule == PLANNER_RULE or (rule or "").startswith("learned.") else replies.RESOLVED[issue](name, facts))
            status = "resolved"
        elif outcome == "answered":
            text, status = replies.answer_reply(name, Facts(state["facts"]).value("help_doc")), "resolved"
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
        remember(state, status)
        return {}

    def remember(state: RunState, status: str) -> None:
        """Keep the finished ticket as a past case. Only what a rule or a human decided counts as approved."""
        if deps.memory is None or not state.get("intent"):
            return
        plan = (state.get("decision") or {}).get("plan") or {}
        done = [d["tool"] for d in state.get("done") or []]
        approved = status == "resolved" and bool(done) and bool(plan.get("rule"))
        data = {"issue": state["intent"]["issue"], "rule": plan.get("rule"), "tools": done, "outcome": status}
        try:
            deps.memory.remember_case(state["ticket_id"], state["text"], data,
                                      trust="approved" if approved else "customer")
        except Exception as e:  # noqa: BLE001
            with deps.sessions() as s:
                log(s, state, "memory", f"Couldn't store this ticket in memory: {type(e).__name__}")

    def next_or_respond(nxt: str):
        return lambda state: "respond" if state.get("outcome") else nxt

    def after_preview(state: RunState) -> str:
        if state.get("outcome"):
            return "respond"
        return "approval" if state.get("approval_id") else "execute"

    g = StateGraph(RunState)
    for name, fn in [("intake", intake), ("fast_path", fast_path), ("extract", extract_step), ("lookup", lookup),
                     ("policy", policy), ("planner", planner), ("verify", verify_step), ("preview", preview), ("approval", approval),
                     ("execute", execute), ("respond", respond)]:
        g.add_node(name, fn)
    g.add_edge(START, "intake")
    g.add_edge("intake", "fast_path")
    g.add_conditional_edges("fast_path", lambda st: "lookup" if st.get("intent") else "extract", ["lookup", "extract"])
    g.add_conditional_edges("extract", next_or_respond("lookup"), ["lookup", "respond"])
    g.add_conditional_edges("lookup", next_or_respond("policy"), ["policy", "respond"])
    g.add_conditional_edges("policy", lambda st: "respond" if st.get("outcome") else (
        "planner" if st["decision"]["kind"] == "no_rule" else "verify"), ["verify", "planner", "respond"])
    g.add_conditional_edges("planner", next_or_respond("verify"), ["verify", "respond"])
    g.add_conditional_edges("verify", next_or_respond("preview"), ["preview", "respond"])
    g.add_conditional_edges("preview", after_preview, ["approval", "execute", "respond"])
    g.add_conditional_edges("approval", next_or_respond("execute"), ["execute", "respond"])
    g.add_edge("execute", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer)
