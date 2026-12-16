"""Celery worker: runs tickets in the background.

    celery -A clerk.worker worker --loglevel=INFO

acks_late + reject_on_worker_lost: a ticket is only taken off the queue once its run finished,
so a worker that dies mid-run hands the ticket to another worker instead of losing it.
"""
from __future__ import annotations

from celery import Celery

from . import settings as settings_mod
from .runner import Runtime, make_runtime, resume_ticket, run_ticket

cfg = settings_mod.load()
app = Celery("clerk", broker=cfg.redis_url or "memory://")
app.conf.update(task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
                task_ignore_result=True, broker_connection_retry_on_startup=True)

_runtime: Runtime | None = None


def runtime() -> Runtime:
    global _runtime
    if _runtime is None:
        _runtime = make_runtime(cfg)
    return _runtime


@app.task(name="clerk.process_ticket")
def process_ticket(ticket_id: str) -> None:
    run_ticket(runtime(), ticket_id)


@app.task(name="clerk.resume_ticket")
def resume(ticket_id: str) -> None:
    resume_ticket(runtime(), ticket_id)


@app.task(name="clerk.replay_pattern")
def replay(pattern_id: str) -> None:
    from .learn_run import replay_pattern
    replay_pattern(runtime(), int(pattern_id))
