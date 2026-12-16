"""HTTP API.

POST /tickets               a customer writes in; the ticket is queued and processed in the background
GET  /tickets/{id}          its status, reply, intent, plan and full timeline
GET  /tickets/{id}/events   the timeline live, as server-sent events, until the run ends
GET  /health                database, Redis, Chroma and the gateway
GET  /demo/customers        a few demo customers and their orders, to try things with
"""
from __future__ import annotations

import json
import threading
import time
from typing import Callable, Iterator

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from . import settings as settings_mod
from .db import TERMINAL, Customer, Event, Order, Ticket, customer_by_email
from .events import channel
from .runner import Runtime, make_runtime, run_ticket
from .seed import seed_if_empty


class NewTicket(BaseModel):
    customer_email: str = Field(examples=["asha.shah1@example.com"])
    text: str = Field(min_length=3, max_length=4000, examples=["Hi, where is my order #10023?"])


def _queue_enqueue(ticket_id: str) -> None:
    from .worker import process_ticket
    process_ticket.delay(ticket_id)


def create_app(rt: Runtime | None = None, enqueue: Callable[[str], None] | None = None,
               seed: bool = False) -> FastAPI:
    rt = rt or make_runtime(settings_mod.load())
    cfg = rt.settings
    sessions = rt.deps.sessions
    if seed:
        with sessions() as s:
            seed_if_empty(s)
    if enqueue is None:
        if cfg.redis_url:
            enqueue = _queue_enqueue
        else:  # no queue configured: run in a background thread of this process
            enqueue = lambda tid: threading.Thread(target=_run_quietly, args=(rt, tid), daemon=True).start()  # noqa: E731

    app = FastAPI(title="Clerk", version="0.1.0",
                  description="Multi-agent support system: the LLM translates, code decides.")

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
        enqueue(tid)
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
            }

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
        if checks["database"] != "ok":
            raise HTTPException(503, checks)
        return checks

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


def _run_quietly(rt: Runtime, ticket_id: str) -> None:
    try:
        run_ticket(rt, ticket_id)
    except Exception:  # noqa: BLE001  (already recorded on the ticket)
        pass


def _event(e: Event) -> dict:
    return {"id": e.id, "at": e.at, "step": e.step, "message": e.message, "data": e.data}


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
