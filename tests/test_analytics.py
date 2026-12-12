from tests.conftest import import_orders, make_order


def seed(client):
    orders = [
        make_order("ord-1", ordered_at="2026-11-30T10:00:00"),  # 10000 paid
        make_order(
            "ord-2",
            ordered_at="2026-12-01T10:00:00",
            items=[
                {
                    "sku": "KB-001",
                    "name": "Mechanical keyboard",
                    "category": "peripherals",
                    "quantity": 2,
                    "unit_price_cents": 10000,
                },
                {
                    "sku": "MS-002",
                    "name": "Mouse",
                    "category": "peripherals",
                    "quantity": 1,
                    "unit_price_cents": 5000,
                },
            ],
        ),  # 25000 paid
        make_order(
            "ord-3",
            customer_id="cust-2",
            email="bruno@example.com",
            ordered_at="2026-12-01T12:00:00",
            items=[
                {
                    "sku": "MN-003",
                    "name": "Monitor",
                    "category": "displays",
                    "quantity": 1,
                    "unit_price_cents": 90000,
                }
            ],
        ),  # 90000 paid
        make_order(
            "ord-4", status="refunded", ordered_at="2026-12-01T13:00:00"
        ),  # 10000 refunded
        make_order(
            "ord-5", status="cancelled", ordered_at="2026-12-02T09:00:00"
        ),  # excluded everywhere
    ]
    response = import_orders(client, orders)
    assert response.json()["inserted"] == 5


def test_revenue_by_day_excludes_cancelled(client):
    seed(client)
    points = client.get("/analytics/revenue?granularity=day").json()
    assert points == [
        {
            "period": "2026-11-30",
            "paid_orders": 1,
            "revenue_cents": 10000,
            "refunded_cents": 0,
        },
        {
            "period": "2026-12-01",
            "paid_orders": 2,
            "revenue_cents": 115000,
            "refunded_cents": 10000,
        },
    ]


def test_revenue_by_month_and_range_filter(client):
    seed(client)
    points = client.get("/analytics/revenue?granularity=month").json()
    assert points[0] == {
        "period": "2026-11",
        "paid_orders": 1,
        "revenue_cents": 10000,
        "refunded_cents": 0,
    }
    assert points[1]["period"] == "2026-12"
    assert points[1]["revenue_cents"] == 115000

    december = client.get(
        "/analytics/revenue?from=2026-12-01&to=2026-12-31"
    ).json()
    assert [p["period"] for p in december] == ["2026-12-01"]


def test_invalid_range_rejected(client):
    response = client.get("/analytics/revenue?from=2026-12-31&to=2026-12-01")
    assert response.status_code == 422


def test_top_products_paid_only_ranked_by_revenue(client):
    seed(client)
    products = client.get("/analytics/top-products").json()
    assert [p["sku"] for p in products] == ["MN-003", "KB-001", "MS-002"]
    keyboard = products[1]
    assert keyboard["units_sold"] == 3  # 1 (Nov) + 2 (Dec); refund excluded
    assert keyboard["revenue_cents"] == 30000

    limited = client.get("/analytics/top-products?limit=1").json()
    assert len(limited) == 1


def test_top_customers(client):
    seed(client)
    customers = client.get("/analytics/top-customers").json()
    assert customers[0]["customer_external_id"] == "cust-2"
    assert customers[0]["revenue_cents"] == 90000
    assert customers[1]["customer_external_id"] == "cust-1"
    assert customers[1]["paid_orders"] == 2
    assert customers[1]["revenue_cents"] == 35000


def test_summary(client):
    seed(client)
    summary = client.get("/analytics/summary").json()
    assert summary == {
        "paid_orders": 3,
        "refunded_orders": 1,
        "cancelled_orders": 1,
        "gross_revenue_cents": 125000,
        "refunded_cents": 10000,
        "net_revenue_cents": 115000,
        "avg_order_value_cents": 41666,
        "refund_rate": 0.25,
    }


def test_summary_empty_database(client):
    summary = client.get("/analytics/summary").json()
    assert summary["paid_orders"] == 0
    assert summary["avg_order_value_cents"] == 0
    assert summary["refund_rate"] == 0.0


def test_daily_revenue_rebuild_is_idempotent(client):
    seed(client)
    first = client.post("/analytics/daily-revenue/rebuild")
    assert first.json() == {"days_written": 2}
    rows_first = client.get("/analytics/daily-revenue").json()
    assert rows_first == [
        {
            "day": "2026-11-30",
            "paid_orders": 1,
            "revenue_cents": 10000,
            "refunded_orders": 0,
            "refunded_cents": 0,
        },
        {
            "day": "2026-12-01",
            "paid_orders": 2,
            "revenue_cents": 115000,
            "refunded_orders": 1,
            "refunded_cents": 10000,
        },
    ]

    second = client.post("/analytics/daily-revenue/rebuild")
    assert second.json() == {"days_written": 2}
    assert client.get("/analytics/daily-revenue").json() == rows_first


def test_daily_revenue_reflects_new_imports_after_rebuild(client):
    seed(client)
    client.post("/analytics/daily-revenue/rebuild")
    import_orders(
        client,
        [make_order("ord-6", ordered_at="2026-12-03T10:00:00")],
        key="batch-2",
    )
    # Materialized table is stale until rebuilt — that is the documented
    # trade-off; the live endpoints above are always current.
    days = [r["day"] for r in client.get("/analytics/daily-revenue").json()]
    assert "2026-12-03" not in days
    client.post("/analytics/daily-revenue/rebuild")
    days = [r["day"] for r in client.get("/analytics/daily-revenue").json()]
    assert "2026-12-03" in days
