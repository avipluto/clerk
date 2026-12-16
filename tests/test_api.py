from __future__ import annotations

from fastapi.testclient import TestClient

from clerk.api import create_app
from clerk.runner import resume_ticket, run_ticket
from tests.conftest import customer_where


def make_client(rt):
    return TestClient(create_app(rt, enqueue=lambda job, tid: (run_ticket if job == "run" else resume_ticket)(rt, tid)))


def test_ticket_round_trip(rt):
    c, orders = customer_where(rt, lambda os: any(o.status == "shipped" for o in os))
    oid = next(o for o in orders if o.status == "shipped").id
    client = make_client(rt)
    r = client.post("/tickets", json={"customer_email": c.email.upper(), "text": f"where is #{oid}"})
    assert r.status_code == 202
    tid = r.json()["id"]
    t = client.get(f"/tickets/{tid}").json()
    assert t["status"] == "resolved" and f"#{oid}" in t["reply"]
    assert [e["step"] for e in t["events"]][-1] == "respond"


def test_event_stream_replays_the_timeline(rt):
    c, orders = customer_where(rt, lambda os: len(os) >= 1)
    client = make_client(rt)
    tid = client.post("/tickets", json={"customer_email": c.email, "text": "hello??"}).json()["id"]
    body = client.get(f"/tickets/{tid}/events").text
    assert body.count("event: step") >= 4 and "event: done" in body and '"escalated"' in body


def test_unknown_customer_and_ticket(rt):
    client = make_client(rt)
    assert client.post("/tickets", json={"customer_email": "nobody@example.com", "text": "hi there"}).status_code == 404
    assert client.get("/tickets/nope").status_code == 404


def test_health_and_demo_customers(rt):
    client = make_client(rt)
    assert client.get("/health").json()["database"] == "ok"
    people = client.get("/demo/customers?limit=3").json()
    assert len(people) == 3 and "orders" in people[0]
