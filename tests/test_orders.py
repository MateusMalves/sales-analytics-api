from tests.conftest import import_orders, make_order


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_list_orders_pagination_and_status_filter(client):
    orders = [
        make_order(f"ord-{i}", ordered_at=f"2026-12-0{i}T10:00:00")
        for i in range(1, 6)
    ]
    orders.append(
        make_order("ord-r", status="refunded", ordered_at="2026-12-06T10:00:00")
    )
    import_orders(client, orders)

    page = client.get("/orders?limit=2&offset=0").json()
    assert page["total"] == 6
    assert [o["external_id"] for o in page["items"]] == ["ord-r", "ord-5"]

    page2 = client.get("/orders?limit=2&offset=2").json()
    assert [o["external_id"] for o in page2["items"]] == ["ord-4", "ord-3"]

    refunded = client.get("/orders?status=refunded").json()
    assert refunded["total"] == 1
    assert refunded["items"][0]["external_id"] == "ord-r"


def test_list_orders_rejects_bad_pagination(client):
    assert client.get("/orders?limit=0").status_code == 422
    assert client.get("/orders?limit=201").status_code == 422
    assert client.get("/orders?status=pending").status_code == 422


def test_get_missing_order_404(client):
    response = client.get("/orders/nope")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"]
