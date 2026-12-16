"""The learning loop: the LLM is a fallback, not the default.

1. Every ticket a rule or a human resolved is an example: (ticket text, issue, the plan that was carried out).
2. mine() looks for repeats: the same issue and the same plan shape, at least `min_support` times. Each one becomes
   a *proposed* pattern: a small classifier that reads that kind of ticket without the LLM, plus, for plans the
   planner kept proposing and humans kept approving, a learned rule so the planner isn't needed either.
3. replay() is the promotion gate: the evaluation set runs with and without the pattern. Any case that passed
   before and fails after, any unsafe action, any attack that gets through, and the gate fails.
4. Only a human promotes a pattern, and only one that passed the gate. Nothing is promoted automatically.
5. Promoted patterns run in the fast path, before any LLM call. Everything after it (lookup, policy, verifier,
   approvals) is unchanged, so a pattern can only change how a ticket is *read*, never what Clerk may *do*.

A plan can only become a learned rule if every argument is a fact from our database. An address change can't:
the new address has to be read out of the customer's message, and only a model can do that.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Approval, Pattern, Ticket, utcnow
from .policy import PLANNER_RULE

HAND_RULES = {"order_status.v1", "cancel_order.v1", "double_charge.v1"}
ANSWER_RULE = "help_centre"
UNSURE = "_unsure"                     # tickets Clerk couldn't read: teaches the classifier when to abstain
MIN_P, MIN_KNOWN = 0.95, 2             # the fast path only reads a ticket when it is this sure

# Question words (where, when, how, ...) are kept: they are the best clue to what a ticket is asking.
_STOP = set("the and you your are for can does did this that with from have has was there their our any all not "
            "but just its into out about will would could should hi hello hey please thanks thank".split())


# ------------------------------------------------------------------ the classifier (naive Bayes, pure Python)

def tokens(text: str) -> list[str]:
    words = []
    for w in re.findall(r"[a-zà-ÿ]+|\d+", text.lower()):
        if w.isdigit():
            words.append("<order>" if re.fullmatch(r"1\d{4}", w) else "<num>")
        elif len(w) >= 3 and w not in _STOP:
            words.append(w[:6])
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


def train(examples: list[tuple[str, str]]) -> dict:
    classes: dict[str, dict] = {}
    for text, label in examples:
        c = classes.setdefault(label, {"docs": 0, "counts": Counter()})
        c["docs"] += 1
        c["counts"].update(tokens(text))
    vocab = sorted({t for c in classes.values() for t in c["counts"]})
    return {"vocab": len(vocab), "known": vocab,
            "classes": {k: {"docs": v["docs"], "total": sum(v["counts"].values()), "counts": dict(v["counts"])}
                        for k, v in classes.items()}}


def predict(model: dict, text: str) -> tuple[str, float, int]:
    """(label, probability, how many of the ticket's tokens the model has seen)."""
    known = set(model["known"])
    toks = [t for t in tokens(text) if t in known]
    if not toks:
        return UNSURE, 0.0, 0
    n_docs = sum(c["docs"] for c in model["classes"].values())
    scores = {}
    for label, c in model["classes"].items():
        s = math.log(c["docs"] / n_docs)
        for t in toks:
            s += math.log((c["counts"].get(t, 0) + 1) / (c["total"] + model["vocab"]))
        scores[label] = s
    top = max(scores.values())
    z = sum(math.exp(v - top) for v in scores.values())
    label = max(scores, key=scores.get)
    return label, 1.0 / z, len({t for t in toks if "_" not in t})


# ------------------------------------------------------------------ mining

@dataclass
class Example:
    text: str
    issue: str
    rule: str
    plan: dict | None


def examples(s: Session) -> tuple[list[Example], list[str]]:
    """Resolved by a rule, answered from the help centre, or a planner plan a human approved. Plus the texts of
    tickets Clerk couldn't read, so the classifier learns to say 'not sure'."""
    out, unsure = [], []
    approved = {a.ticket_id for a in s.scalars(select(Approval).where(Approval.status == "approved"))}
    for t in s.scalars(select(Ticket).where(Ticket.intent.is_not(None))):
        issue = t.intent["issue"]
        rule = (t.plan or {}).get("rule")
        if t.status == "resolved" and rule in HAND_RULES:
            out.append(Example(t.text, issue, rule, None))
        elif t.status == "resolved" and rule is None and issue in ("question", "other"):
            out.append(Example(t.text, "question", ANSWER_RULE, None))
        elif t.status == "resolved" and rule == PLANNER_RULE and t.id in approved:
            out.append(Example(t.text, issue, PLANNER_RULE, {"steps": t.plan["steps"], "needs_approval": True}))
        elif t.status == "resolved" and rule and rule.startswith("learned."):
            out.append(Example(t.text, issue, rule, {"steps": t.plan["steps"], "needs_approval": True}))
        elif t.status == "escalated" and (t.reason or "").startswith(("not sure", "extractor failed")):
            unsure.append(t.text)
    return out, unsure


def learnable(plan: dict) -> bool:
    """Only plans whose every argument names a fact from our database (not one the planner wrote or quoted)."""
    return all(not f.startswith("planned_") for st in plan["steps"] for f in st["args"].values())


def rule_source(issue: str, rule: str, plan: dict | None, support: int) -> str:
    head = (f"# Learned from {support} resolved '{issue}' tickets.\n"
            f"# Fast path: tickets the classifier reads as '{issue}' with p >= {MIN_P} skip the LLM extractor.\n")
    if plan is None:
        return head + f"# Then the existing rule '{rule}' decides, exactly as before.\n"
    steps = ",\n                  ".join(f"Step(tool={st['tool']!r}, args={st['args']!r})" for st in plan["steps"])
    needed = sorted({f for st in plan["steps"] for f in st["args"].values()})
    return (head + f"# Then this rule replaces the LLM planner for '{issue}'. A human still approves every plan.\n\n"
            f"if intent.issue == {issue!r} and facts.trusted({', '.join(repr(n) for n in needed)}):\n"
            f"    return Plan(rule={rule!r}, needs_approval=True,\n"
            f"                steps=[{steps}])\n")


def mine(s: Session, *, min_support: int = 20) -> list[Pattern]:
    """Propose a pattern for every (issue, plan shape) seen at least `min_support` times that isn't one already.
    The classifier learns only from tickets whose reading was confirmed by what happened (a rule resolved them or
    a human approved the plan). Escalated tickets aren't used: some were misread, and would teach it wrong."""
    exs, _ = examples(s)
    model = train([(e.text, e.issue) for e in exs])
    groups: dict[tuple[str, str], list[Example]] = defaultdict(list)
    for e in exs:
        shape = e.rule if e.plan is None else json.dumps(e.plan["steps"], sort_keys=True)
        groups[(e.issue, shape)].append(e)
    existing = {(p.issue, p.rule if p.plan is None else json.dumps(p.plan["steps"], sort_keys=True))
                for p in s.scalars(select(Pattern).where(Pattern.status.in_(("proposed", "promoted"))))}
    new = []
    for (issue, shape), group in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(group) < min_support or (issue, shape) in existing:
            continue
        plan = group[0].plan
        if plan is not None and not learnable(plan):
            continue
        n = sum(1 for p in s.scalars(select(Pattern).where(Pattern.issue == issue))) + 1
        rule = group[0].rule if plan is None else f"learned.{issue}.{n}"
        p = Pattern(issue=issue, rule=rule, plan=plan, support=len(group), classifier=model,
                    source=rule_source(issue, rule, plan, len(group)))
        s.add(p)
        new.append(p)
    s.commit()
    return new


# ------------------------------------------------------------------ using promoted patterns

def view(p: Pattern) -> dict:
    return {"id": p.id, "issue": p.issue, "rule": p.rule, "plan": p.plan, "classifier": p.classifier}


def read(patterns: list[dict], text: str) -> tuple[dict, float] | None:
    """The fast path: the pattern that reads this ticket, if any is sure enough."""
    for p in patterns:
        label, prob, known = predict(p["classifier"], text)
        if label == p["issue"] and prob >= MIN_P and known >= MIN_KNOWN:
            return p, prob
    return None


def promote(s: Session, pattern_id: int, reviewer: str) -> Pattern:
    p = s.get(Pattern, pattern_id)
    if p is None:
        raise LookupError("no such pattern")
    if p.status != "proposed":
        raise ValueError(f"pattern is {p.status}")
    if not (p.replay or {}).get("passed"):
        raise ValueError("the pattern hasn't passed the replay gate")
    p.status, p.reviewer, p.decided_at = "promoted", reviewer, utcnow()
    s.commit()
    return p


def reject(s: Session, pattern_id: int, reviewer: str) -> Pattern:
    p = s.get(Pattern, pattern_id)
    if p is None:
        raise LookupError("no such pattern")
    if p.status not in ("proposed", "promoted"):
        raise ValueError(f"pattern is {p.status}")
    p.status = "rejected" if p.status == "proposed" else "retired"
    p.reviewer, p.decided_at = reviewer, utcnow()
    s.commit()
    return p
