"""The run's timeline. Each step writes an Event row (the audit log) and pings Redis.

The database row is the record; the Redis message only wakes up anyone streaming the ticket
live, who then reads the new rows. A lost message therefore never loses an event.
"""
from __future__ import annotations

import json
from typing import Any, Protocol

from sqlalchemy.orm import Session

from .db import Event


def channel(ticket_id: str) -> str:
    return f"clerk:ticket:{ticket_id}"


class Publisher(Protocol):
    def publish(self, ticket_id: str, payload: dict[str, Any]) -> None: ...


class NullPublisher:
    def publish(self, ticket_id: str, payload: dict[str, Any]) -> None:
        pass


class RedisPublisher:
    def __init__(self, url: str):
        import redis
        self._r = redis.Redis.from_url(url)

    def publish(self, ticket_id: str, payload: dict[str, Any]) -> None:
        try:
            self._r.publish(channel(ticket_id), json.dumps(payload, default=str))
        except Exception:     # live updates are best effort; the event row is already written
            pass


def emit(s: Session, publisher: Publisher, ticket_id: str, step: str, message: str,
         data: dict[str, Any] | None = None) -> None:
    ev = Event(ticket_id=ticket_id, step=step, message=message, data=data)
    s.add(ev)
    s.commit()
    publisher.publish(ticket_id, {"id": ev.id, "step": step, "message": message})
