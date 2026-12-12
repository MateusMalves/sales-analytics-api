"""Seed a small, deterministic demo dataset through the real import path.

Usage: python -m scripts.seed
Safe to re-run: the batch idempotency key makes the second run a replay.
"""

import json

from app import services
from app.db import Base, SessionLocal, engine

ORDERS = [
    {
        "external_id": "ord-1001",
        "customer": {
            "external_id": "cust-ana",
            "name": "Ana Souza",
            "email": "ana@example.com",
        },
        "status": "paid",
        "ordered_at": "2026-12-01T10:15:00",
        "items": [
            {
                "sku": "KB-001",
                "name": "Mechanical keyboard",
                "category": "peripherals",
                "quantity": 1,
                "unit_price_cents": 34990,
            },
            {
                "sku": "MS-002",
                "name": "Wireless mouse",
                "category": "peripherals",
                "quantity": 2,
                "unit_price_cents": 12990,
            },
        ],
    },
    {
        "external_id": "ord-1002",
        "customer": {
            "external_id": "cust-bruno",
            "name": "Bruno Lima",
            "email": "bruno@example.com",
        },
        "status": "paid",
        "ordered_at": "2026-12-01T16:40:00",
        "items": [
            {
                "sku": "MN-003",
                "name": "27in monitor",
                "category": "displays",
                "quantity": 1,
                "unit_price_cents": 149900,
            }
        ],
    },
    {
        "external_id": "ord-1003",
        "customer": {
            "external_id": "cust-ana",
            "name": "Ana Souza",
            "email": "ana@example.com",
        },
        "status": "refunded",
        "ordered_at": "2026-12-02T09:05:00",
        "items": [
            {
                "sku": "MS-002",
                "name": "Wireless mouse",
                "category": "peripherals",
                "quantity": 1,
                "unit_price_cents": 12990,
            }
        ],
    },
]


def main() -> None:
    Base.metadata.create_all(engine)
    payload = {"idempotency_key": "seed-v1", "orders": ORDERS}
    raw = json.dumps(payload).encode()
    with SessionLocal() as db:
        result = services.import_orders(
            db,
            idempotency_key="seed-v1",
            source="json",
            raw_payload=raw,
            orders=ORDERS,
        )
        days = services.rebuild_daily_revenue(db)
    print(
        f"seed: inserted={result.inserted} skipped={result.skipped_duplicates} "
        f"errors={len(result.errors)} replayed={result.replayed} "
        f"daily_revenue_days={days}"
    )


if __name__ == "__main__":
    main()
