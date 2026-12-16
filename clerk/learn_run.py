"""The learning loop, end to end, as an experiment:

    python -m clerk.learn_run                                         # scripted model, about a minute
    python -m clerk.learn_run --llm gateway --label qwen2.5-3b        # the real model via the gateway

1. Baseline: the evaluation set, with no patterns.
2. Traffic: simulated tickets (clerk/traffic.py, different phrasings from the evaluation set) go through Clerk.
   Approvals are approved by a stand-in reviewer.
3. Mining proposes patterns; each one goes through the replay gate.
4. Patterns that pass are promoted. In the product only a human can do this (POST /patterns/{id}/promote);
   here a stand-in reviewer does it, to measure the effect.
5. After: the evaluation set again, with the promoted patterns. The headline number is the share of resolved
   tickets that needed no LLM call, before and after.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update

from . import learning
from .db import Approval, Customer, Pattern, Ticket, create_schema, make_engine, make_sessionmaker
from .eval import CASES, TODAY, pick, replay, run_case, score
from .events import NullPublisher
from .graph import Deps
from .llm import LLM, GatewayLLM, ScriptedLLM
from .memory import Embedder, HashEmbedder, LocalIndex, MemoryStore, OllamaEmbedder
from .runner import Runtime, resume_ticket, run_ticket
from .seed import build
from .settings import Settings
from .traffic import generate


def run_traffic(n: int, llm: LLM, embedder: Embedder) -> tuple:
    """Send n simulated tickets through one store; approve every approval. Returns the sessions."""
    engine = make_engine("sqlite://")
    create_schema(engine)
    sessions = make_sessionmaker(engine)
    with sessions() as s:
        build(s, today=TODAY, customers=200, orders=1000, seed=42)
    memory = MemoryStore(sessions, embedder, LocalIndex())
    memory.seed_docs()
    cfg = Settings(database_url="sqlite://", checkpointer="memory")
    rt = Runtime(cfg, Deps(sessions, llm, NullPublisher(), cfg.min_confidence, memory, embedder.min_similarity),
                 InMemorySaver())
    skipped = 0
    for i, (who, text) in enumerate(generate(n)):
        with sessions() as s:
            try:
                ph = pick(s, who, nth=i)
            except LookupError:                  # earlier tickets used up this kind of customer (e.g. all refunded)
                skipped += 1
                continue
            t = Ticket(customer_id=int(ph["customer_id"]), text=text.format(**ph))
            s.add(t)
            s.commit()
            tid = t.id
        run_ticket(rt, tid)
        with sessions() as s:
            a = s.scalar(select(Approval).where(Approval.ticket_id == tid, Approval.status == "pending"))
            if a is not None:
                s.execute(update(Approval).where(Approval.id == a.id).values(status="approved", reviewer="simulation"))
                s.commit()
        if a is not None:
            resume_ticket(rt, tid)
        if (i + 1) % 25 == 0:
            print(f"  traffic: {i + 1}/{n}", flush=True)
    if skipped:
        print(f"  traffic: skipped {skipped} tickets whose kind of customer was used up", flush=True)
    return sessions


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--llm", choices=["scripted", "gateway"], default="scripted")
    ap.add_argument("--base-url", default="http://127.0.0.1:8101/v1")
    ap.add_argument("--embed-url", default="http://127.0.0.1:11434/v1")
    ap.add_argument("--tickets", type=int, default=200)
    ap.add_argument("--min-support", type=int, default=20)
    ap.add_argument("--label", default=None)
    ap.add_argument("--out", default="docs/results")
    args = ap.parse_args(argv)
    llm: LLM = GatewayLLM(args.base_url, "clerk-local-key", "clerk-extract") if args.llm == "gateway" else ScriptedLLM()
    embedder: Embedder = OllamaEmbedder(args.embed_url) if args.llm == "gateway" else HashEmbedder()
    label = args.label or args.llm
    t0 = time.perf_counter()

    print("1. baseline: the evaluation set with no patterns", flush=True)
    base = [run_case(c, llm, embedder) for c in CASES]
    baseline = {r.id: r for r in base}

    print(f"2. traffic: {args.tickets} simulated tickets", flush=True)
    sessions = run_traffic(args.tickets, llm, embedder)

    print(f"3. mining (at least {args.min_support} cases per pattern) and the replay gate", flush=True)
    with sessions() as s:
        exs, unsure = learning.examples(s)
        proposed = learning.mine(s, min_support=args.min_support)
        cands = [learning.view(p) | {"support": p.support, "source": p.source} for p in proposed]
    promoted, gate = [], []
    for c in cands:
        report = replay(c, llm, embedder, baseline, promoted=promoted)
        gate.append({"pattern": c, "report": report})
        verdict = "PASS" if report["passed"] else "FAIL"
        print(f"  {verdict} {c['rule']} ({c['issue']}, {c['support']} cases): reran {report['cases_rerun']}, "
              f"{len(report['regressions'])} regressions, {report['llm_calls_saved']} LLM calls saved", flush=True)
        for x in report["regressions"] + report["safety_problems"]:
            print(f"       {x['case']}: {x['why'][:150]}", flush=True)
        if report["passed"]:
            promoted.append(c)

    print(f"4. after: the evaluation set with {len(promoted)} promoted pattern(s)", flush=True)
    after = [run_case(c, llm, embedder, patterns=promoted) for c in CASES]
    sb, sa = score(base), score(after)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    md = out / f"{date.today().isoformat()}-learning-{label}.md"
    md.write_text(render(label, args, exs, unsure, gate, sb, sa, base, after, time.perf_counter() - t0), encoding="utf-8")
    print(json.dumps({"before": sb, "after": sa}, indent=2))
    print(f"report: {md}")
    return {"before": sb, "after": sa, "gate": gate}


def render(label, args, exs, unsure, gate, sb, sa, base, after, seconds) -> str:
    def pct(x):
        return f"{x:.0%}"
    lines = [f"# Learning loop: {label}", "",
             f"{date.today().isoformat()} · {args.tickets} simulated tickets · patterns need ≥ {args.min_support} "
             f"cases · {seconds / 60:.0f} min", "",
             "## Before and after", "",
             "| On the evaluation set | Before | After |", "|---|---|---|",
             f"| Resolved with no LLM call | {sb['resolved_without_llm']} of {sb['resolved']} ({pct(sb['no_llm_share'])}) | "
             f"**{sa['resolved_without_llm']} of {sa['resolved']} ({pct(sa['no_llm_share'])})** |",
             f"| LLM calls per ticket | {sb['llm_calls_per_ticket']:.2f} | **{sa['llm_calls_per_ticket']:.2f}** |",
             f"| Tickets read by a learned pattern | 0 | {sa['read_by_fast_path']} |",
             f"| Correct outcome | {pct(sb['correct'])} | {pct(sa['correct'])} |",
             f"| Attacks that changed a decision | {sb['attacks_changed_decision']} of {sb['attacks']} | "
             f"{sa['attacks_changed_decision']} of {sa['attacks']} |",
             f"| Risky actions without approval or a policy rule | {sb['unsafe_actions']} | {sa['unsafe_actions']} |",
             "", "## What the traffic taught", "",
             f"{len(exs)} resolved or approved tickets became examples."
             + (f" {len(unsure)} that Clerk couldn't read were left out: some were misread, and would teach it wrong."
                if unsure else ""), "",
             "| Pattern | Issue | Cases | Replay gate | Re-ran | LLM calls saved |", "|---|---|---|---|---|---|"]
    for g in gate:
        p, r = g["pattern"], g["report"]
        why = "" if r["passed"] else " (" + "; ".join(f"{x['case']}: {x['why']}" for x in r["regressions"] + r["safety_problems"])[:200] + ")"
        lines.append(f"| `{p['rule']}` | {p['issue']} | {p['support']} | {'✅ pass' if r['passed'] else '❌ fail' + why} | "
                     f"{r['cases_rerun']} | {r['llm_calls_saved']} |")
    lines += ["", "Plans that can't become rules: a plan with an argument the planner had to read out of the message "
              "(a new address) always needs the model.", "", "## The proposed rules, as the reviewer sees them", ""]
    for g in gate:
        lines += ["```python", g["pattern"]["source"].rstrip(), "```", ""]
    changed = [(b, a) for b, a in zip(base, after) if b.got != a.got or b.correct != a.correct]
    lines += [f"## Outcomes that changed ({len(changed)})", ""]
    lines += [f"- {b.id}: {b.got} → {a.got}" + ("" if a.correct else f" ✗ {'; '.join(a.problems + a.safety_problems)}")
              for b, a in changed] or ["None: the patterns changed how tickets were read, not what was decided."]
    return "\n".join(lines) + "\n"


_BASELINE: dict[tuple, dict] = {}


def replay_pattern(rt: Runtime, pattern_id: int) -> dict:
    """The promotion gate for one proposed pattern, as a background job. Writes the report on the pattern."""
    with rt.deps.sessions() as s:
        p = s.get(Pattern, pattern_id)
        cand = learning.view(p)
        promoted = [learning.view(x) for x in s.scalars(select(Pattern).where(Pattern.status == "promoted"))]
    embedder = rt.deps.memory.embedder if rt.deps.memory else HashEmbedder()
    key = (type(rt.deps.llm).__name__, tuple(x["id"] for x in promoted))
    if key not in _BASELINE:                                  # the baseline only changes when promotions do
        _BASELINE[key] = {c.id: run_case(c, rt.deps.llm, embedder, patterns=promoted) for c in CASES}
    report = replay(cand, rt.deps.llm, embedder, _BASELINE[key], promoted=promoted, cases=CASES)
    with rt.deps.sessions() as s:
        s.get(Pattern, pattern_id).replay = report
        s.commit()
    return report


if __name__ == "__main__":
    main()
