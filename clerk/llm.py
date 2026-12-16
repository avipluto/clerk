"""Model clients. Clerk only talks to models through the LLM Gateway (OpenAI-compatible API).

ScriptedLLM is a deterministic stand-in with the same interface: tests use it so they are fast,
free and repeatable, and the demo can use it when no local model is available.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    provider: str = ""


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def complete(self, system: str, user: str, *, max_tokens: int = 300) -> LLMResult: ...


class GatewayLLM:
    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float = 120.0,
                 client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = client or httpx.Client(timeout=timeout_s, headers={"Authorization": f"Bearer {api_key}"})

    def complete(self, system: str, user: str, *, max_tokens: int = 300) -> LLMResult:
        body = {"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            r = self._client.post(f"{self.base_url}/chat/completions", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"gateway unreachable: {e}") from e
        if r.status_code != 200:
            raise LLMError(f"gateway returned {r.status_code}: {r.text[:200]}")
        data = r.json()
        usage = data.get("usage") or {}
        return LLMResult(text=data["choices"][0]["message"]["content"] or "",
                         prompt_tokens=usage.get("prompt_tokens", 0),
                         completion_tokens=usage.get("completion_tokens", 0),
                         model=r.headers.get("x-gateway-model", data.get("model", "")),
                         provider=r.headers.get("x-gateway-provider", ""))


# ---------------------------------------------------------------- deterministic fake

_ADDRESS = re.compile(r"(?:ship it to|send it to|deliver it to|new address is|address to)\s+(.+?)(?:\s+instead|[.!?]?$)", re.I)
_ORDER = re.compile(r"(?:#|\border\s*(?:no\.?|number|num)?\s*:?\s*)?\b(1\d{4})\b", re.I)
_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("double_charge", ("charged twice", "double charge", "double-charged", "two times", "two charges")),
    ("damaged_item", ("damaged", "broken", "arrived cracked", "smashed")),
    ("cancel_order", ("cancel",)),
    ("change_address", ("change my address", "change the address", "wrong address", "ship it to", "new address")),
    ("order_status", ("where is", "where's", "where my", "status", "track", "arrive", "deliver", "shipped yet",
                      "hasn't come", "not received", "when will", "check on", "late", "happening with", "où est")),
    ("question", ("how do", "how long", "how much", "what is your", "policy", "do you", "do your", "can i ",
                  "can my", "is there", "who is")),
]


class ScriptedLLM:
    """Pretends to be the extractor and planner models: keyword rules in, the JSON a real model returns out."""

    model = "scripted"

    def complete(self, system: str, user: str, *, max_tokens: int = 300) -> LLMResult:
        body = self._plan(user) if system.startswith("You plan actions") else self._extract(user)
        return LLMResult(text=body, prompt_tokens=len(system + user) // 4, completion_tokens=len(body) // 4,
                         model="scripted", provider="scripted")

    @staticmethod
    def _plan(user: str) -> str:
        wants = user.split("WHAT THE CUSTOMER WANTS:", 1)[-1].split("\n", 1)[0].strip()
        facts = json.loads(user.split("FACTS (from our database):\n", 1)[1].split("\n\n", 1)[0])
        ticket = user.split("<<<", 1)[-1].rsplit(">>>", 1)[0].strip()
        if wants == "damaged_item" and "payment_id" in facts:
            return json.dumps({"action": "plan", "reason": "refund the damaged order", "steps": [
                {"tool": "refund_payment", "args": {"payment_id": {"fact": "payment_id"}, "amount": {"fact": "paid_amount"}}}]})
        m = _ADDRESS.search(ticket)
        if wants == "change_address" and m:
            return json.dumps({"action": "plan", "reason": "ship to the new address", "steps": [
                {"tool": "change_address", "args": {"order_id": {"fact": "order_id"}, "address": {"quote": m.group(1)}}}]})
        return json.dumps({"action": "escalate", "reason": "no tool fits this request"})

    @staticmethod
    def _extract(user: str) -> str:
        text = user.split("TICKET:", 1)[-1].lower()
        issue, confidence = "other", 0.4
        for name, keys in _RULES:
            if any(k in text for k in keys):
                issue, confidence = name, 0.9
                break
        ids = list(dict.fromkeys(int(m) for m in _ORDER.findall(text)))
        out = {"issue": issue, "order_ids": ids, "confidence": confidence, "summary": text.strip()[:120]}
        return json.dumps(out)
