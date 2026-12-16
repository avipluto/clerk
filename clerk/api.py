"""HTTP API.

POST /tickets               a customer writes in; the ticket is queued and processed in the background
GET  /tickets               the inbox: newest first, filter by status
GET  /tickets/{id}          its status, reply, intent, plan and full timeline
GET  /tickets/{id}/events   the timeline live, as server-sent events, until the run ends
GET  /approvals              plans waiting for a human: the exact diff, the evidence, warnings
POST /approvals/{id}/decision   approve or reject; the paused run resumes from its checkpoint
POST /actions/{id}/undo     undo a reversible change (within the undo window)
GET  /patterns              what the learning loop found; POST /patterns/mine looks for new ones
POST /patterns/{id}/replay  the promotion gate (background); then /promote or /reject, by a human
GET  /metrics               LLM calls and tokens per ticket, escalations, the share resolved with no LLM call, by day
GET  /health                database, Redis, Chroma and the gateway
/                           the React app (web/), when it has been built
GET  /demo/customers        a few demo customers and their orders, to try things with
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from typing import Callable, Iterator, Literal

from collections import defaultdict
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update

from . import settings as settings_mod
from . import learning
from .db import TERMINAL, Action, Approval, Customer, Event, Order, Pattern, Ticket, customer_by_email, utcnow
from .events import emit
from .events import channel
from .runner import Runtime, make_runtime, resume_ticket, run_ticket
from .seed import seed_if_empty
from .tools import DiffLine, Risk, ToolError, undo_diff


class NewTicket(BaseModel):
    customer_email: str = Field(examples=["asha.shah1@example.com"])
    text: str = Field(min_length=3, max_length=4000, examples=["Hi, where is my order #10023?"])


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=120)
    note: str = Field(default="", max_length=1000)


class Undo(BaseModel):
    reviewer: str = Field(min_length=1, max_length=120)


class Mine(BaseModel):
    min_support: int = Field(default=20, ge=3, le=10000)


Enqueue = Callable[[str, str], None]          # (job, ticket_id); job is "run" or "resume"


def _queue_enqueue(job: str, ticket_id: str) -> None:
    from .worker import process_ticket, replay, resume
    {"run": process_ticket, "resume": resume, "replay": replay}[job].delay(ticket_id)


def create_app(rt: Runtime | None = None, enqueue: Enqueue | None = None,
               seed: bool = False) -> FastAPI:
    rt = rt or make_runtime(settings_mod.load())
    cfg = rt.settings
    sessions = rt.deps.sessions
    if seed or cfg.demo:
        with sessions() as s:
            seed_if_empty(s)
    if enqueue is None:
        if cfg.redis_url:
            enqueue = _queue_enqueue
        else:  # no queue configured: one background thread runs the jobs in order (SQLite has one writer anyway)
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clerk-job")
            enqueue = lambda job, tid: pool.submit(_run_quietly, rt, job, tid)  # noqa: E731

    app = FastAPI(title="Clerk", version="0.1.0",
                  description="Multi-agent support system: the LLM translates, code decides.")

    if cfg.demo:
        from . import demo
        limit = demo.RateLimit()

        @app.middleware("http")
        async def rate_limit(request: Request, call_next):
            if request.method == "POST":
                ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?"))
                if not limit.allow(ip.split(",")[0].strip()):
                    return JSONResponse({"detail": "This public demo allows 30 actions per 10 minutes per visitor. "
                                                   "Please try again shortly."}, status_code=429)
                if request.url.path == "/tickets":
                    with sessions() as s:
                        if s.scalar(select(func.count()).select_from(Ticket)) >= limit.max_tickets:
                            return JSONResponse({"detail": "The demo is full until it restarts."}, status_code=503)
            return await call_next(request)

        demo.start(rt)

    @app.get("/tickets")
    def tickets(status: str | None = None, limit: int = 100) -> list[dict]:
        with sessions() as s:
            q = select(Ticket).order_by(Ticket.created_at.desc()).limit(max(1, min(limit, 500)))
            if status:
                q = q.where(Ticket.status == status)
            rows = list(s.scalars(q))
            fast = _fast_path_ids(s, [t.id for t in rows])
            names = {c.id: c for c in s.scalars(select(Customer).where(Customer.id.in_({t.customer_id for t in rows})))}
            return [{"id": t.id, "status": t.status, "text": t.text, "reason": t.reason,
                     "issue": (t.intent or {}).get("issue"), "rule": (t.plan or {}).get("rule"),
                     "customer": {"name": names[t.customer_id].name, "email": names[t.customer_id].email},
                     "llm_calls": t.llm_calls, "llm_tokens": t.llm_tokens, "fast_path": t.id in fast,
                     "created_at": t.created_at, "updated_at": t.updated_at} for t in rows]

    @app.get("/metrics")
    def metrics() -> dict:
        with sessions() as s:
            rows = list(s.execute(select(Ticket.id, Ticket.status, Ticket.llm_calls, Ticket.llm_tokens,
                                         Ticket.created_at)))
            fast = _fast_path_ids(s, None)
            pending = s.scalar(select(func.count()).select_from(Approval).where(Approval.status == "pending"))
            actions = dict(s.execute(select(Action.status, func.count()).group_by(Action.status)).all())
            promoted = s.scalar(select(func.count()).select_from(Pattern).where(Pattern.status == "promoted"))
        days: dict[str, list] = defaultdict(list)
        for r in rows:
            days[r.created_at.date().isoformat()].append(r)
        return {**_summary(rows, fast), "pending_approvals": pending, "actions": actions, "promoted_patterns": promoted,
                "by_day": [{"day": d, **_summary(rs, fast)} for d, rs in sorted(days.items())]}

    @app.post("/tickets", status_code=202)
    def new_ticket(body: NewTicket) -> dict:
        with sessions() as s:
            c = customer_by_email(s, body.customer_email)
            if c is None:
                raise HTTPException(404, "no customer with that email")
            t = Ticket(customer_id=c.id, text=body.text)
            s.add(t)
            s.commit()
            tid = t.id
        enqueue("run", tid)
        return {"id": tid, "status": "queued", "events": f"/tickets/{tid}/events"}

    @app.get("/tickets/{ticket_id}")
    def get_ticket(ticket_id: str) -> dict:
        with sessions() as s:
            t = s.get(Ticket, ticket_id)
            if t is None:
                raise HTTPException(404, "no such ticket")
            return {
                "id": t.id, "status": t.status, "text": t.text, "reply": t.reply, "reason": t.reason,
                "intent": t.intent, "plan": t.plan, "llm_calls": t.llm_calls, "llm_tokens": t.llm_tokens,
                "created_at": t.created_at, "updated_at": t.updated_at,
                "events": [_event(e) for e in t.events],
                "approvals": [_approval(a) for a in s.scalars(select(Approval).where(Approval.ticket_id == t.id))],
                "actions": [_action(a) for a in s.scalars(select(Action).where(Action.ticket_id == t.id))],
            }

    @app.get("/approvals")
    def approvals(status: str = "pending", limit: int = 50) -> list[dict]:
        with sessions() as s:
            rows = s.scalars(select(Approval).where(Approval.status == status)
                             .order_by(Approval.id.desc()).limit(max(1, min(limit, 200))))
            out = []
            for a in rows:
                t = s.get(Ticket, a.ticket_id)
                out.append({**_approval(a), "ticket": {"id": t.id, "text": t.text, "status": t.status,
                                                       "customer": s.get(Customer, t.customer_id).email}})
            return out

    @app.post("/approvals/{approval_id}/decision", status_code=202)
    def decide(approval_id: int, body: Decision) -> dict:
        with sessions() as s:
            # Conditional update: of two reviewers clicking at once, exactly one wins.
            won = s.execute(update(Approval).where(Approval.id == approval_id, Approval.status == "pending")
                            .values(status="approved" if body.decision == "approve" else "rejected",
                                    reviewer=body.reviewer, note=body.note or None, decided_at=utcnow())).rowcount
            s.commit()
            a = s.get(Approval, approval_id)
            if a is None:
                raise HTTPException(404, "no such approval")
            if not won:
                raise HTTPException(409, f"already {a.status} by {a.reviewer}")
            tid = a.ticket_id
            emit(s, rt.deps.publisher, tid, "decision", f"Decision recorded ({a.status}); queued the run to resume")
        enqueue("resume", tid)
        return {"approval": approval_id, "status": a.status, "ticket": tid}

    @app.post("/actions/{action_id}/undo")
    def undo(action_id: int, body: Undo) -> dict:
        with sessions() as s:
            a = s.get(Action, action_id)
            if a is None:
                raise HTTPException(404, "no such action")
            if a.risk != Risk.REVERSIBLE.value:
                raise HTTPException(409, f"{a.tool} is {a.risk}: it can't be undone")
            if a.status == "undone":
                raise HTTPException(409, f"already undone by {a.undone_by}")
            ran = a.created_at if a.created_at.tzinfo else a.created_at.replace(tzinfo=timezone.utc)
            if (utcnow() - ran).total_seconds() > cfg.undo_window_s:
                raise HTTPException(409, f"the undo window ({cfg.undo_window_s // 60} min) has passed")
            try:
                undo_diff(s, [DiffLine.model_validate(d) for d in a.diff])
            except ToolError as e:
                s.rollback()
                raise HTTPException(409, f"can't undo: {e}")
            a.status, a.undone_at, a.undone_by = "undone", utcnow(), body.reviewer
            s.commit()
            emit(s, rt.deps.publisher, a.ticket_id, "undo", f"{body.reviewer} undid {a.tool}",
                 {"action": a.id, "diff": a.diff})
            return _action(a)

    @app.get("/tickets/{ticket_id}/events")
    def stream(ticket_id: str, timeout_s: float = 180.0) -> StreamingResponse:
        with sessions() as s:
            if s.get(Ticket, ticket_id) is None:
                raise HTTPException(404, "no such ticket")
        return StreamingResponse(_sse(ticket_id, timeout_s), media_type="text/event-stream")

    def _sse(ticket_id: str, timeout_s: float) -> Iterator[str]:
        """Send new timeline rows as they appear. Redis messages only wake us up; rows are the record."""
        pubsub = None
        if cfg.redis_url:
            import redis
            pubsub = redis.Redis.from_url(cfg.redis_url).pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(channel(ticket_id))
        last, deadline = 0, time.monotonic() + timeout_s
        try:
            while time.monotonic() < deadline:
                with sessions() as s:
                    rows = list(s.scalars(select(Event).where(Event.ticket_id == ticket_id, Event.id > last)
                                          .order_by(Event.id)))
                    status = s.get(Ticket, ticket_id).status
                for e in rows:
                    last = e.id
                    yield f"event: step\ndata: {json.dumps(_event(e), default=str)}\n\n"
                if status in TERMINAL:
                    yield f"event: done\ndata: {json.dumps({'status': status})}\n\n"
                    return
                if pubsub is not None:
                    pubsub.get_message(timeout=1.0)
                else:
                    time.sleep(0.3)
            yield "event: timeout\ndata: {}\n\n"
        finally:
            if pubsub is not None:
                pubsub.close()

    @app.get("/patterns")
    def patterns(status: str | None = None) -> list[dict]:
        with sessions() as s:
            q = select(Pattern).order_by(Pattern.id.desc())
            if status:
                q = q.where(Pattern.status == status)
            return [_pattern(p) for p in s.scalars(q)]

    @app.post("/patterns/mine")
    def mine(body: Mine) -> list[dict]:
        with sessions() as s:
            return [_pattern(p) for p in learning.mine(s, min_support=body.min_support)]

    @app.post("/patterns/{pattern_id}/replay", status_code=202)
    def replay(pattern_id: int) -> dict:
        with sessions() as s:
            p = s.get(Pattern, pattern_id)
            if p is None:
                raise HTTPException(404, "no such pattern")
            if p.status != "proposed":
                raise HTTPException(409, f"pattern is {p.status}")
        enqueue("replay", str(pattern_id))
        return {"pattern": pattern_id, "status": "replaying the evaluation set; see GET /patterns"}

    @app.post("/patterns/{pattern_id}/promote")
    def promote(pattern_id: int, body: Undo) -> dict:
        with sessions() as s:
            try:
                return _pattern(learning.promote(s, pattern_id, body.reviewer))
            except LookupError as e:
                raise HTTPException(404, str(e))
            except ValueError as e:
                raise HTTPException(409, str(e))

    @app.post("/patterns/{pattern_id}/reject")
    def reject(pattern_id: int, body: Undo) -> dict:
        with sessions() as s:
            try:
                return _pattern(learning.reject(s, pattern_id, body.reviewer))
            except LookupError as e:
                raise HTTPException(404, str(e))
            except ValueError as e:
                raise HTTPException(409, str(e))

    @app.get("/health")
    def health() -> dict:
        checks: dict[str, str] = {}
        try:
            with sessions() as s:
                s.execute(text("select 1"))
            checks["database"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error: {e}"
        if cfg.redis_url:
            try:
                import redis
                redis.Redis.from_url(cfg.redis_url).ping()
                checks["redis"] = "ok"
            except Exception as e:  # noqa: BLE001
                checks["redis"] = f"error: {e}"
        if cfg.chroma_url:
            checks["chroma"] = _http_ok(f"{cfg.chroma_url}/api/v2/heartbeat")
        if cfg.llm_mode == "gateway":
            checks["gateway"] = _http_ok(cfg.llm_base_url.removesuffix("/v1") + "/healthz")
        checks["llm_mode"] = cfg.llm_mode
        if cfg.demo:
            from .demo import STATE
            checks["demo"] = STATE["phase"]
        if checks["database"] != "ok":
            raise HTTPException(503, checks)
        return checks

    web = Path(cfg.web_dir) if cfg.web_dir else Path(__file__).resolve().parent.parent / "web" / "dist"
    if (web / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            # Always revalidated, so a new build is picked up at once; the hashed assets it names can be cached.
            return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/demo/customers")
    def demo_customers(limit: int = 5) -> list[dict]:
        with sessions() as s:
            out = []
            for c in s.scalars(select(Customer).order_by(Customer.id).limit(max(1, min(limit, 50)))):
                orders = s.scalars(select(Order).where(Order.customer_id == c.id).order_by(Order.placed_on.desc()))
                out.append({"name": c.name, "email": c.email,
                            "orders": [{"id": o.id, "status": o.status, "placed_on": o.placed_on} for o in orders]})
            return out

    return app


def _run_quietly(rt: Runtime, job: str, ticket_id: str) -> None:
    try:
        if job == "replay":
            from .learn_run import replay_pattern
            replay_pattern(rt, int(ticket_id))
            return
        (run_ticket if job == "run" else resume_ticket)(rt, ticket_id)
    except Exception:  # noqa: BLE001  (already recorded on the ticket)
        pass


def _fast_path_ids(s, ids: list[str] | None) -> set[str]:
    """Tickets a promoted pattern read instead of the LLM."""
    q = select(Event.ticket_id).where(Event.step == "fast_path", Event.message.like("Read as%"))
    if ids is not None:
        q = q.where(Event.ticket_id.in_(ids))
    return set(s.scalars(q))


def _summary(rows, fast: set[str]) -> dict:
    n = len(rows)
    resolved = [r for r in rows if r.status == "resolved"]
    by_status: dict[str, int] = defaultdict(int)
    for r in rows:
        by_status[r.status] += 1
    return {"tickets": n, "by_status": dict(by_status),
            "llm_calls_per_ticket": round(sum(r.llm_calls for r in rows) / n, 2) if n else 0,
            "tokens_per_ticket": round(sum(r.llm_tokens for r in rows) / n) if n else 0,
            "escalation_rate": round(by_status["escalated"] / n, 3) if n else 0,
            "resolved": len(resolved), "resolved_without_llm": sum(r.llm_calls == 0 for r in resolved),
            "no_llm_share": round(sum(r.llm_calls == 0 for r in resolved) / len(resolved), 3) if resolved else 0,
            "read_by_fast_path": sum(r.id in fast for r in rows)}


def _event(e: Event) -> dict:
    return {"id": e.id, "at": e.at, "step": e.step, "message": e.message, "data": e.data}


def _approval(a: Approval) -> dict:
    return {"id": a.id, "ticket_id": a.ticket_id, "status": a.status, "plan": a.plan,
            "diff": {i: [str(DiffLine.model_validate(d)) for d in lines] for i, lines in a.diff.items()},
            "evidence": a.evidence, "warnings": a.warnings, "reviewer": a.reviewer, "note": a.note,
            "created_at": a.created_at, "decided_at": a.decided_at}


def _pattern(p: Pattern) -> dict:
    return {"id": p.id, "issue": p.issue, "rule": p.rule, "plan": p.plan, "support": p.support, "status": p.status,
            "source": p.source, "replay": p.replay, "reviewer": p.reviewer, "created_at": p.created_at,
            "decided_at": p.decided_at}


def _action(a: Action) -> dict:
    return {"id": a.id, "tool": a.tool, "risk": a.risk, "args": a.args, "status": a.status,
            "diff": [str(DiffLine.model_validate(d)) for d in a.diff], "key": a.key,
            "created_at": a.created_at, "undone_by": a.undone_by,
            "undoable": a.risk == Risk.REVERSIBLE.value and a.status == "done"}


def _http_ok(url: str) -> str:
    try:
        r = httpx.get(url, timeout=3)
        return "ok" if r.status_code == 200 else f"error: HTTP {r.status_code}"
    except httpx.HTTPError as e:
        return f"error: {e.__class__.__name__}"


def __getattr__(name: str):  # `uvicorn clerk.api:app` builds the app on first access
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
