import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app


@pytest.fixture()
def client():
    test_url = os.getenv("TEST_DATABASE_URL")
    if test_url:  # CI runs the same suite against real PostgreSQL
        engine = create_engine(test_url)
        Base.metadata.drop_all(engine)
    else:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine, expire_on_commit=False)

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


def make_order(
    external_id="ord-1",
    *,
    customer_id="cust-1",
    email="ana@example.com",
    status="paid",
    ordered_at="2026-12-01T10:00:00",
    items=None,
):
    return {
        "external_id": external_id,
        "customer": {
            "external_id": customer_id,
            "name": "Ana Souza",
            "email": email,
        },
        "status": status,
        "ordered_at": ordered_at,
        "items": items
        if items is not None
        else [
            {
                "sku": "KB-001",
                "name": "Mechanical keyboard",
                "category": "peripherals",
                "quantity": 1,
                "unit_price_cents": 10000,
            }
        ],
    }


def import_orders(client, orders, key="batch-1"):
    return client.post(
        "/imports", json={"idempotency_key": key, "orders": orders}
    )
