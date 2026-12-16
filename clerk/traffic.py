"""Simulated support traffic for the learning loop: what a week of tickets might look like.

Written separately from the evaluation set (clerk/evalset.py), with different phrasings, so the patterns the loop
learns are scored on tickets they never saw.
"""
from __future__ import annotations

import random

OPENERS = ["", "Hi, ", "Hello! ", "Hey there, ", "Good morning. ", "Hi team, ", "Quick one: ", "Hiya, "]
CLOSERS = ["", " Thanks!", " Thank you.", " Cheers", " Appreciate it.", " Thx", " Many thanks."]

TEMPLATES: dict[str, list[str]] = {
    "status_none": [
        "my parcel still isn't here, can you see where it is?", "when is my delivery due?",
        "could you give me an update on my package?", "has my order been sent out?",
        "I'm still waiting for my delivery, any news?", "where's my stuff? it's been days",
        "can you check the delivery status of my order?", "is my package on the way?",
        "what's the ETA on my order?", "I haven't received my order yet, can you track it?",
    ],
    "status_id": [
        "where is order {order}?", "any update on {order}?", "can you track {order} for me?",
        "has {order} shipped?", "when will {order} arrive?", "order {order} status please",
        "what's happening with my order {order}?", "is #{order} on its way?",
        "could you check where order number {order} is?", "{order} still not delivered, where is it?",
    ],
    "double": [
        "I was charged twice for order {order}", "my statement shows two payments for {order}",
        "you billed me twice for {order}, please fix", "double charge on order {order}",
        "I see two identical charges for order #{order}", "charged two times for {order}?",
    ],
    "cancel": [
        "please cancel order {order}", "I'd like to cancel {order}, ordered by mistake",
        "can you cancel my order {order} before it ships?", "cancel #{order} please, no longer needed",
        "I need to cancel order {order}", "please stop order {order}, I want to cancel it",
    ],
    "damaged": [
        "order {order} arrived damaged", "the item in {order} came broken",
        "my order {order} was smashed in transit", "{order} arrived with a cracked part, it's damaged",
        "everything in order {order} is broken", "the box for {order} was crushed and the item is damaged",
    ],
    "address": [
        "please ship order {order} to 21 Elm Road, Leeds instead", "change the address on {order} to 5 Quay St, Porto",
        "I moved, send {order} to 77 Hill View, Osaka please", "new address for order {order}: 3 Mill Road, Austin",
    ],
    "question": [
        "what is your returns policy?", "how many days do I have to send an item back?",
        "how long does a refund take to show up?", "do you deliver to Australia?", "how much is postage?",
        "which cards do you take?", "do you accept Apple Pay?", "are your sizes true to size?",
        "is there a warranty on backpacks?", "can I exchange for a different size?", "do you offer gift receipts?",
        "how do I close my account?", "how long does delivery normally take?", "is shipping free?",
    ],
    "junk": ["ok", "??", "hmm", "test", "asdf asdf", "...", "yo", "lol", "k thanks", "nvm"],
}
WEIGHTS = {"status_none": 22, "status_id": 26, "double": 6, "cancel": 10, "damaged": 10, "address": 5,
           "question": 15, "junk": 6}
WHO = {"status_none": "one_open_shipped", "status_id": "shipped", "double": "double", "cancel": "placed",
       "damaged": "delivered_single", "address": "placed", "question": "shipped", "junk": "shipped"}


def generate(n: int, seed: int = 7) -> list[tuple[str, str]]:
    """n tickets as (kind of customer, text with placeholders)."""
    rng = random.Random(seed)
    kinds = list(WEIGHTS)
    out = []
    for _ in range(n):
        kind = rng.choices(kinds, weights=[WEIGHTS[k] for k in kinds])[0]
        text = rng.choice(OPENERS) + rng.choice(TEMPLATES[kind]) + rng.choice(CLOSERS)
        out.append((WHO[kind], text[0].upper() + text[1:]))
    return out
