"""Typed values that flow through a run, each one knowing where it came from.

Trust is decided by the source, never by the value: anything read out of the customer's
message is untrusted, however plausible; anything read from our own database or written by
our own policy code is trusted. Risky tools only ever receive trusted facts (see verify.py).
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field

# customer_quote: text the planner quoted from the ticket, checked by code to appear there word for word.
# model: a value the planner wrote itself. Both untrusted; only a quote may fill a parameter that a tool
# declares as the customer's own choice (a new address), and nothing may take a model-written value.
Source = Literal["customer_text", "customer_quote", "model", "database", "policy", "docs", "web"]
TRUSTED_SOURCES: frozenset[str] = frozenset({"database", "policy"})

IssueType = Literal[
    "order_status",     # where is my order / when will it arrive            (automated in M1)
    "change_address",   # ship it somewhere else                              (M2)
    "cancel_order",     # cancel it                                           (M2)
    "double_charge",    # charged twice                                       (M2)
    "damaged_item",     # arrived broken                                      (M2)
    "question",         # a general question the help docs can answer        (M5)
    "other",
]


class Fact(BaseModel):
    name: str
    value: Any
    source: Source
    evidence: str | None = None          # the sentence or the row it came from

    @computed_field  # type: ignore[prop-decorator]
    @property
    def trusted(self) -> bool:
        return self.source in TRUSTED_SOURCES


class Intent(BaseModel):
    """What the extractor read from the ticket. Every field here is untrusted."""
    issue: IssueType
    order_ids: list[int] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(default="", max_length=300)


class Facts:
    """The facts of one run, by name. Later facts with the same name replace earlier ones."""

    def __init__(self, items: list[dict] | None = None):
        self._by_name: dict[str, Fact] = {}
        for item in items or []:
            self.add(Fact.model_validate(item))

    def add(self, fact: Fact) -> None:
        self._by_name[fact.name] = fact

    def get(self, name: str) -> Fact | None:
        return self._by_name.get(name)

    def value(self, name: str, default: Any = None) -> Any:
        f = self._by_name.get(name)
        return default if f is None else f.value

    def dump(self) -> list[dict]:
        return [f.model_dump(mode="json") for f in self._by_name.values()]
