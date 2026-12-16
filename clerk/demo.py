"""The public demo: one container, no other services.

Set CLERK_DEMO=1. The store is SQLite, the model is the scripted stand-in (no API key, nothing to pay for), memory
is in-process, and jobs run in a single background thread. At startup it fills itself with simulated history so a
visitor sees a working desk, not an empty one:

- simulated tickets from clerk/traffic.py go through Clerk (all marked as simulated in the timeline);
- a stand-in reviewer approves most approvals, and leaves a few waiting for the visitor;
- the learning loop mines patterns and runs each through the replay gate. The order-status pattern is promoted by the
  stand-in reviewer, so the fast path is visible; the rest are left for the visitor to promote or reject.

Everything resets when the server restarts. Nothing here runs unless CLERK_DEMO is set.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict, deque
from time import monotonic

from sqlalchemy import func, select, update

from . import learning
from .db import Approval, Pattern, Ticket
from .events import emit
from .runner import Runtime, resume_ticket, run_ticket
from .traffic import generate

log = logging.getLogger("clerk.demo")
SETUP_REVIEWER = "demo-setup"
STATE = {"phase": "starting"}           # shown by /health so the app can say "still warming up"


def seed_history(rt: Runtime, n: int = 150, leave_pending: int = 2) -> None:
    from .eval import pick                                   # (eval imports the graph; keep startup light)
    sessions = rt.deps.sessions
    with sessions() as s:
        if s.scalar(select(func.count()).select_from(Ticket)):
            return                                           # restarted on a store that already has history
    STATE["phase"] = "simulating traffic"
    tickets = generate(n, seed=11)
    waiting = 0
    for i, (who, text) in enumerate(tickets):
        with sessions() as s:
            try:
                ph = pick(s, who, nth=i)
            except LookupError:
                continue
            t = Ticket(customer_id=int(ph["customer_id"]), text=text.format(**ph))
            s.add(t)
            s.commit()
            tid = t.id
            emit(s, rt.deps.publisher, tid, "intake", "Simulated ticket, created when the demo started")
        run_ticket(rt, tid)
        with sessions() as s:
            a = s.scalar(select(Approval).where(Approval.ticket_id == tid, Approval.status == "pending"))
        if a is None:
            continue
        if i >= len(tickets) - 40 and waiting < leave_pending:     # keep a few recent ones for the visitor
            waiting += 1
            continue
        with sessions() as s:
            s.execute(update(Approval).where(Approval.id == a.id).values(status="approved", reviewer=SETUP_REVIEWER))
            s.commit()
        resume_ticket(rt, tid)

    STATE["phase"] = "learning"
    from .learn_run import replay_pattern
    with sessions() as s:
        ids = [p.id for p in learning.mine(s, min_support=20)]
    for pid in ids:
        report = replay_pattern(rt, pid)
        with sessions() as s:
            if s.get(Pattern, pid).issue == "order_status" and report["passed"]:
                learning.promote(s, pid, SETUP_REVIEWER)
    STATE["phase"] = "ready"


def start(rt: Runtime) -> None:
    def go():
        try:
            seed_history(rt)
        except Exception:  # noqa: BLE001  the demo still works without history
            log.exception("demo history failed")
        STATE["phase"] = "ready"
    threading.Thread(target=go, name="demo-history", daemon=True).start()


class RateLimit:
    """Writes per visitor in a sliding window, plus a cap on tickets for the whole demo."""

    def __init__(self, per_ip: int = 30, window_s: float = 600, max_tickets: int = 3000):
        self.per_ip, self.window_s, self.max_tickets = per_ip, window_s, max_tickets
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, ip: str) -> bool:
        now = monotonic()
        with self.lock:
            q = self.hits[ip]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.per_ip:
                return False
            q.append(now)
            if len(self.hits) > 10000:                        # forget idle visitors
                for k in [k for k, v in self.hits.items() if not v]:
                    del self.hits[k]
            return True
