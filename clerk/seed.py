"""Deterministic demo store: customers, orders, shipments, payments.

    python -m clerk.seed            # creates tables and seeds if the store is empty

The same seed always gives the same store, so tests and demos can name real orders.
A few orders get a duplicate payment on purpose: the double-charge case for M2.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import settings as settings_mod
from .db import Customer, Order, Payment, Shipment, address_for, create_schema, make_engine, make_sessionmaker

FIRST = ["Asha", "Ben", "Chen", "Divya", "Elena", "Farid", "Grace", "Hiro", "Isla", "Jonas", "Kavya", "Liam",
         "Maya", "Noah", "Olu", "Priya", "Quinn", "Rahul", "Sara", "Tomas", "Uma", "Vikram", "Wen", "Yusuf", "Zoe"]
LAST = ["Shah", "Kim", "Garcia", "Patel", "Novak", "Okafor", "Silva", "Tanaka", "Muller", "Rossi", "Khan",
        "Larsen", "Mehta", "Dubois", "Nguyen", "Iyer", "Costa", "Ahmed", "Brown", "Singh"]
ITEMS = [("Trail running shoes", "89.00"), ("Wool socks (3 pack)", "18.50"), ("Rain jacket", "129.00"),
         ("Water bottle", "24.00"), ("Headlamp", "39.90"), ("Yoga mat", "45.00"), ("Backpack 28L", "99.00"),
         ("Fleece hoodie", "64.00"), ("Sunglasses", "54.00"), ("Camp mug", "14.00")]
CARRIERS = ["DHL", "UPS", "FedEx", "BlueDart"]


def build(s: Session, *, today: date, customers: int = 200, orders: int = 1000, seed: int = 42) -> None:
    rng = random.Random(seed)
    people = []
    for i in range(1, customers + 1):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        people.append(Customer(id=i, name=f"{first} {last}", email=f"{first}.{last}{i}@example.com".lower()))
    s.add_all(people)

    pay_id = 1
    for n in range(orders):
        oid = 10001 + n
        placed = today - timedelta(days=rng.randint(0, 40))
        picks = rng.sample(ITEMS, rng.randint(1, 3))
        total = sum(Decimal(p) for _, p in picks)
        age = (today - placed).days
        if age <= 1:
            order_status, ship_status, eta, delivered = "placed", "processing", today + timedelta(days=rng.randint(3, 6)), None
        elif age <= 6:
            order_status = "shipped"
            ship_status = "delayed" if rng.random() < 0.15 else "in_transit"
            eta = today + timedelta(days=rng.randint(1, 4) + (3 if ship_status == "delayed" else 0))
            delivered = None
        else:
            order_status, ship_status, eta = "delivered", "delivered", None
            delivered = placed + timedelta(days=rng.randint(3, 6))
        if rng.random() < 0.03:
            order_status, ship_status, eta, delivered = "cancelled", "processing", None, None
        cid = rng.randint(1, customers)
        s.add(Order(id=oid, customer_id=cid, placed_on=placed, status=order_status, ship_to=address_for(cid),
                    total=total, items=", ".join(name for name, _ in picks)))
        s.add(Shipment(id=oid, order_id=oid, carrier=rng.choice(CARRIERS),
                       tracking=f"TRK{rng.randint(10**8, 10**9 - 1)}", status=ship_status, eta=eta,
                       delivered_on=delivered))
        last4 = f"{rng.randint(0, 9999):04d}"
        charges = 2 if rng.random() < 0.02 else 1          # ~2% double charges, for M2
        for _ in range(charges):
            s.add(Payment(id=pay_id, order_id=oid, amount=total, card_last4=last4, status="captured", created_on=placed))
            pay_id += 1
    s.commit()


def seed_if_empty(s: Session, *, today: date | None = None) -> bool:
    if s.scalar(select(func.count()).select_from(Customer)):
        return False
    build(s, today=today or date.today())
    return True


def main() -> None:
    cfg = settings_mod.load()
    engine = make_engine(cfg.database_url)
    create_schema(engine)
    sessions = make_sessionmaker(engine)
    with sessions() as s:
        print("seeded demo store" if seed_if_empty(s) else "store already seeded")
    from .memory import make_memory
    store, _ = make_memory(cfg, sessions)
    print(f"memory: {store.reindex()} memories indexed")


if __name__ == "__main__":
    main()
