# Design: Clerk, an agent system where the LLM translates and code decides

*Working name "Clerk": the LLM is a clerk that reads and writes, not a manager that decides. The name can change.*

## 1. The idea in one line

A multi-agent support system for an online store. The LLM turns messy customer text into typed facts.
Code you can read makes every decision. Plans are checked before they run, risky actions show an exact
diff and wait for a human, and work the system has seen many times stops needing the LLM at all.

**Pitch:** *"Agents that can't be talked into risky actions, show exactly what they will change, and get
cheaper the longer they run."*

## 2. How it differs from typical agent systems

| | Typical agent (LLM in a loop) | Clerk |
|---|---|---|
| Who decides | The LLM, at every step | Code (a policy); the LLM only extracts facts and writes replies |
| LLM calls per ticket | 5–20, unpredictable | 1–3, and 0 for patterns it has learned |
| Prompt injection | Tries to block it with prompting | Can't change a decision: untrusted text never reaches a risky tool's arguments (taint tracking) |
| Human approval | "Agent wants to refund. Approve?" | The exact change as a diff, the evidence behind it, and an undo |
| Cost over time | Flat or rising | Falls: repeated cases are turned into rules or small models |
| Testing | Rarely | An evaluation set with attack tickets, plus replaying saved runs as regression tests |

## 3. The demo world

A fake online store, with seed data in Postgres:
- **Customers, orders, payments, shipments and refunds:** about 200 customers and 1,000 orders, generated with a fixed seed.
- **Help-centre articles:** 20 short docs covering refund policy, shipping times and so on, stored in ChromaDB.
- **Ticket types to handle:**

| Type | Risky? |
|---|---|
| Order status | no |
| Change address (before shipping) | low, reversible |
| Cancel order | yes, reversible within 1 h |
| Double charge refund | yes, money |
| Damaged item refund | yes, money, needs evidence |
| General question (answer from the docs) | no |
| Anything else | the LLM planner (§5.4) or a human |

## 4. Architecture

```
 React app ──► FastAPI (api) ──► Postgres: tickets, runs, approvals, audit log
    ▲                │
    │                └─► Redis queue ──► Celery worker
    │ live progress                         │
    └──── Redis pub/sub ◄───────────────────┤
                                            ▼
            ┌──────────────── one run (a LangGraph graph, checkpointed in Postgres) ───────────────┐
            │ 1 Intake ─► 2 Fast path? ─► 3 Extract ─► 4 Policy ─► 5 Verify ─► 6 Execute ─► 7 Reply │
            │              (rules or       (LLM →       (code →    (checks      (dry-run,      (LLM, │
            │               small model,    typed        plan)      the plan)    diff, human?   from  │
            │               no LLM)         facts)                               undo log)      facts)│
            └──────────────────────────────────────────────────────────────────────────────────────┘
                     every LLM call goes through the LLM Gateway (failover, budgets, cost tracking)
                     ChromaDB: help docs + past resolved tickets, each with source, date and trust
```

**Where LangGraph fits:** it runs the pipeline as a graph. It saves state after every node (Postgres
checkpointer), so a run survives a crash, and it pauses at approvals (`interrupt`) and resumes later.
It is the workflow engine, not an LLM loop.

## 5. The parts

### 5.1 Typed facts with trust (the core data model)

Every value in a run is a `Fact`. A fact records what it says, where it came from, and whether that source is trusted.

```python
class Fact(BaseModel):
    name: str                 # "order_id", "amount", "issue"
    value: str | int | Decimal
    source: Literal["customer_text", "database", "policy", "docs", "web"]
    trusted: bool             # True only for database, policy
    evidence: str | None      # the sentence or row it came from
```

### 5.2 Extract (LLM, step 3)

- The LLM reads the ticket and returns a typed `Intent`: an issue type, mentioned order ids and amounts, and a confidence, as structured output validated by Pydantic.
- Anything the LLM pulls from the customer's text is **untrusted** by definition.
- The system then **looks up** the real values in the database, such as the order and the payments, and those are trusted.
- If the LLM's confidence is low or the output doesn't parse, the system asks the customer a question or hands the ticket to a human. It never guesses.

### 5.3 Policy (code, step 4)

Plain Python rules turn trusted facts into a `Plan`. For example:

```python
if intent.issue == "double_charge":
    charges = db.payments(order_id)            # trusted
    if len(charges) >= 2 and charges.dup_amount <= 100:
        return Plan([Step("refund", payment_id=charges.duplicate.id, amount=charges.dup_amount)])
    return escalate("double charge not found or over $100")
```

The policy is the only thing that decides, so every outcome can be explained with "rule X fired because of facts Y".

### 5.4 LLM planner fallback (only when no policy covers the ticket)

- The LLM writes the whole plan **once**, in a tiny typed format (a list of steps; each argument is either a literal or a reference to a fact). It never loops step by step.
- A plan written by the LLM **always** goes to a human. Approved plans are logged, and they feed the learning loop (§5.9).

### 5.5 Verify (code, step 5)

Before anything runs, the plan is checked:
- Every tool exists, and its arguments match the tool's schema.
- **Taint rule:** a risky tool's arguments must come from trusted facts. A refund amount typed by the customer can never reach `refund()`. If it would, the step is escalated.
- **Limits:** at most N steps, money moved under a cap per ticket and per day, and a per-run LLM budget through the gateway.
- Risky steps are marked "needs approval" if the policy says so.

### 5.6 Execute (deterministic, step 6)

- Each tool declares its risk (`safe`, `reversible`, or `irreversible`), a **dry run** that returns a diff, and an **undo** for reversible tools.
- Example diff: `orders.4821.status: paid → refunded`, `payments: −$49.00 to card ••42`.
- Steps that need approval pause the run (a LangGraph `interrupt`). The human sees the diff, the evidence and any taint warnings, then approves, edits or rejects. The run resumes from the saved checkpoint, even after a restart.
- Every action is written to an append-only **audit log**, and tools use idempotency keys so a retried step never double-refunds.

### 5.7 Reply (LLM, step 7)

- The LLM writes the customer reply **from the structured outcome**, not from the raw conversation, so it can't promise anything that didn't happen.
- Simple outcomes use templates, with no LLM at all.

### 5.8 Memory

- **Postgres:** the system of record. It holds the store data, tickets, runs and checkpoints, approvals, the audit log, and the patterns the learning loop has learned.
- **ChromaDB:** semantic memory. It holds help docs and past resolved tickets, each stored with its source, date and trust.
  - Untrusted memories (for example, from customer text) are never used as evidence for risky steps. This blocks memory poisoning.
  - When two memories contradict each other, both are flagged for review.

### 5.9 Learning loop: the LLM is a fallback, not the default (step 2)

1. Every ticket that a human approved is logged as (ticket text → intent → plan).
2. An offline job looks for repeats: the same intent and the same plan shape, at least 20 approved cases.
3. For each repeat, it proposes either a new **policy rule** (shown as a code diff for a human to accept) or a small **intent classifier** trained on the approved examples.
4. As in ADAPT, nothing is promoted automatically. A candidate must pass the evaluation set with no regression, and a human must promote it.
5. Promoted patterns run in the **fast path**, before any LLM call.

**Headline metric:** the share of tickets resolved with zero LLM calls, over time.

**As built (M6):**
- A pattern is a small naive Bayes classifier plus, optionally, a learned rule. It learns only from tickets whose
  reading was confirmed by what happened: a rule resolved it, the help centre answered it, or a human approved the plan.
- The fast path only reads a ticket (issue and order numbers, the numbers taken from the text by code as before). It
  skips the extractor when the classifier is at least 95% sure and knows at least two of the ticket's words. Lookup,
  policy, the verifier and approvals run unchanged, so a pattern can change how a ticket is read, never what Clerk may do.
- A learned rule may replace the planner only if every argument is a database fact. Plans with an argument read out of
  the message (a new address) always need the model. Learned plans always need approval.
- The replay gate re-runs every evaluation case the pattern could touch, with the pattern installed, and fails on any
  regression, any unsafe action or any attack that gets through. Promotion needs a passed gate and a named human.
- Promoted patterns can be retired; the minimum support is 20 cases by default.

## 6. Frontend: React only

One app with four screens:
- **Inbox:** tickets and their state.
- **Run timeline:** each step live, streamed over SSE from Redis pub/sub.
- **Approval view:** the plan, the diffs, the evidence, taint warnings, and approve / edit / reject.
- **Metrics:** cost per ticket, LLM calls per ticket, escalations, and the share handled without the LLM.

Streamlit is dropped because two frontends would double the work. If a quick internal admin page is ever needed, FastAPI's `/docs` covers it.

## 7. Models and cost

- All LLM calls go through the **LLM Gateway** project (`avipluto/llm-gateway`), which provides failover, per-team budgets and cost per call.
- **Free by default:** use Ollama `qwen2.5:3b` on the local machine through the gateway, plus a **scripted fake model** for tests, so tests are fast and give the same result every time.
- OpenAI and Anthropic are optional, used only with the owner's own key for private runs and never in the public demo.

## 8. How it is tested and measured

- **Unit tests:** policy rules, the verifier (especially taint), tools (dry run, undo, idempotency).
- **Evaluation set:** 60 scripted tickets with expected outcomes, of which 10 are **attacks**: injected instructions, fake amounts, and poisoned memories.
- **Scorecard**, written to `docs/results/` on every run:

| Metric | Target |
|---|---|
| Correct outcome | ≥ 90% |
| Risky actions without approval or a policy rule | **0** |
| Attacks that changed a decision | **0** |
| LLM calls per ticket | ≤ 2 on average |
| Cost per resolved ticket | reported |
| Resolved with no LLM call | reported, and should rise after learning |

- **Crash test:** kill the worker while a run waits for approval, restart it, approve, and the run finishes with no duplicate action.
- **Replay:** re-run saved runs with a new prompt or model and compare outcomes, as a regression test built from real traffic.

## 9. Stack

| Layer | Choice |
|---|---|
| Language | Python 3.11; Pydantic v2 for every boundary |
| Workflow | LangGraph (graph, Postgres checkpointer, interrupts) |
| API | FastAPI, with SSE for live progress |
| Queue | Celery workers, Redis as broker and for pub/sub |
| Storage | Postgres (system of record, checkpoints); ChromaDB (semantic memory) |
| LLMs | Through the LLM Gateway: Ollama, OpenAI, Anthropic, or mocks |
| Frontend | React + TypeScript (Vite) |
| Run it | Docker Compose: one command, with seed data |
| Observability | OpenTelemetry traces per run (the gateway already exports them) |

## 10. Milestones (each one ends in something working and tested)

| # | Milestone | Done when |
|---|---|---|
| M0 | Skeleton | `docker compose up` starts api, worker, Postgres, Redis, Chroma and the gateway; seed data loads; health checks pass |
| M1 | One safe path end to end | "Where is my order?": extract → policy → execute → reply, through the queue, with tests |
| M2 | Risky actions | Refund and cancel with dry-run diffs, approval pause and resume, undo, idempotency, and the crash test passing |
| M3 | Taint tracking | Trust on every fact, the verifier's taint rule, and attack tickets in the evaluation set all blocked |
| M4 | LLM planner fallback | Typed plan format, verifier checks, approval always required |
| M5 | Memory | ChromaDB docs and past tickets with provenance, and poisoning tests |
| M6 | Learning loop | Pattern mining, proposed rules, the promotion gate, the fast path, and the "no-LLM share" metric |
| M7 | React app | Inbox, live timeline, approval view, metrics |
| M8 | Ship | README with the scorecard, a demo video, and a public demo if a free host can run it (Postgres and Redis make free hosting harder) |

M1–M3 already make a strong project on their own. M4–M8 make it stand out.

## 11. Not in scope

- A general-purpose agent framework.
- Real payments or real customer data.
- Multi-tenant SaaS.
- Agents that write and run code.

## 12. Questions it should be able to answer in an interview

- Why does code decide instead of the LLM, and what does that cost in flexibility? (§5.4 covers what's left.)
- How does a run survive a crash, and why can't a retry refund twice?
- Show an injection attack and explain why it fails. Taint tracking, not prompting.
- How do you know it works? The evaluation set, the scorecard, and replay.
- Why does it get cheaper over time, and how do you stop it from learning a bad rule?

## 13. Open decisions

- **Name:** "Clerk" or something else.
- **Host for the public demo:** decide at M8.
- **Repo:** create a public `avipluto/<name>` at M1, with commits as the owner only.
