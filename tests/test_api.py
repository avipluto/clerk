from __future__ import annotations

from fastapi.testclient import TestClient

from clerk.api import create_app
from clerk.runner import resume_ticket, run_ticket
from tests.conftest import _job, customer_where


def make_client(rt):
    return TestClient(create_app(rt, enqueue=lambda job, tid: _job(rt, job, tid)))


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


def test_inbox_and_metrics(rt):
    api = make_client(rt)
    c, orders = customer_where(rt, lambda os: any(o.status == "shipped" for o in os))
    oid = next(o for o in orders if o.status == "shipped").id
    api.post("/tickets", json={"customer_email": c.email, "text": f"where is order {oid}?"})
    api.post("/tickets", json={"customer_email": c.email, "text": "hello??"})
    inbox = api.get("/tickets").json()
    assert len(inbox) == 2 and {t["status"] for t in inbox} == {"resolved", "escalated"}
    assert inbox[0]["customer"]["email"] == c.email and "fast_path" in inbox[0]
    assert [t["status"] for t in api.get("/tickets", params={"status": "resolved"}).json()] == ["resolved"]
    m = api.get("/metrics").json()
    assert m["tickets"] == 2 and m["by_status"] == {"resolved": 1, "escalated": 1}
    assert m["escalation_rate"] == 0.5 and m["resolved"] == 1 and m["no_llm_share"] == 0
    assert m["by_day"][0]["tickets"] == 2 and m["pending_approvals"] == 0


def test_serves_the_react_app(rt, tmp_path):
    import dataclasses
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Clerk</title>", encoding="utf-8")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    rt2 = dataclasses.replace(rt, settings=dataclasses.replace(rt.settings, web_dir=str(tmp_path)))
    api = TestClient(create_app(rt2, enqueue=lambda job, tid: None))
    page = api.get("/")
    assert page.status_code == 200 and "<title>Clerk</title>" in page.text
    assert page.headers["cache-control"] == "no-cache"          # a new build is picked up at once
    assert api.get("/assets/app.js").status_code == 200
    assert api.get("/tickets").status_code == 200               # the API is still the API
