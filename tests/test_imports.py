from tests.conftest import import_orders, make_order


def test_import_inserts_and_computes_total_server_side(client):
    order = make_order(
        items=[
            {
                "sku": "KB-001",
                "name": "Keyboard",
                "category": "peripherals",
                "quantity": 2,
                "unit_price_cents": 15000,
            },
            {
                "sku": "MS-002",
                "name": "Mouse",
                "category": "peripherals",
                "quantity": 1,
                "unit_price_cents": 5000,
            },
        ]
    )
    response = import_orders(client, [order])
    assert response.status_code == 201
    body = response.json()
    assert body["inserted"] == 1
    assert body["skipped_duplicates"] == 0
    assert body["errors"] == []
    assert body["replayed"] is False

    fetched = client.get("/orders/ord-1")
    assert fetched.status_code == 200
    assert fetched.json()["total_cents"] == 35000
    assert fetched.json()["items"][0]["line_total_cents"] == 30000


def test_same_key_same_payload_replays_without_duplicates(client):
    payload = {"idempotency_key": "retry-1", "orders": [make_order()]}
    first = client.post("/imports", json=payload)
    second = client.post("/imports", json=payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["replayed"] is True
    assert second.json()["batch_id"] == first.json()["batch_id"]
    assert client.get("/orders").json()["total"] == 1


def test_same_key_different_payload_conflicts(client):
    import_orders(client, [make_order()], key="k-1")
    response = import_orders(client, [make_order("ord-2")], key="k-1")
    assert response.status_code == 409


def test_duplicate_external_id_skipped_in_new_batch(client):
    import_orders(client, [make_order()], key="k-1")
    response = import_orders(client, [make_order()], key="k-2")
    assert response.json()["inserted"] == 0
    assert response.json()["skipped_duplicates"] == 1
    assert client.get("/orders").json()["total"] == 1


def test_invalid_order_reported_but_batch_continues(client):
    bad = make_order("ord-bad", status="pending")  # not an allowed status
    good = make_order("ord-good")
    response = import_orders(client, [bad, good])
    body = response.json()
    assert body["inserted"] == 1
    assert len(body["errors"]) == 1
    assert body["errors"][0]["external_id"] == "ord-bad"
    assert client.get("/orders/ord-good").status_code == 200
    assert client.get("/orders/ord-bad").status_code == 404


def test_negative_quantity_and_empty_items_are_row_errors(client):
    bad_qty = make_order(
        "ord-qty",
        items=[
            {
                "sku": "X-1",
                "name": "X",
                "category": "c",
                "quantity": 0,
                "unit_price_cents": 100,
            }
        ],
    )
    no_items = make_order("ord-empty", items=[])
    response = import_orders(client, [bad_qty, no_items])
    assert response.json()["inserted"] == 0
    assert len(response.json()["errors"]) == 2


def test_email_reused_by_another_customer_is_row_error(client):
    import_orders(client, [make_order()], key="k-1")
    clash = make_order(
        "ord-2", customer_id="cust-2", email="ana@example.com"
    )
    response = import_orders(client, [clash], key="k-2")
    body = response.json()
    assert body["inserted"] == 0
    assert "already registered" in body["errors"][0]["error"]


def test_missing_idempotency_key_and_empty_orders_rejected(client):
    assert client.post("/imports", json={"orders": [make_order()]}).status_code == 422
    assert (
        client.post(
            "/imports", json={"idempotency_key": "k", "orders": []}
        ).status_code
        == 422
    )
    assert client.post("/imports", content=b"not json").status_code == 422


CSV_BODY = "\n".join(
    [
        "external_id,customer_external_id,customer_name,customer_email,"
        "ordered_at,status,sku,product_name,category,quantity,unit_price_cents",
        "ord-c1,cust-1,Ana Souza,ana@example.com,2026-12-01T10:00:00,paid,"
        "KB-001,Keyboard,peripherals,1,10000",
        "ord-c1,cust-1,Ana Souza,ana@example.com,2026-12-01T10:00:00,paid,"
        "MS-002,Mouse,peripherals,2,5000",
        "ord-c2,cust-2,Bruno Lima,bruno@example.com,2026-12-02T11:00:00,paid,"
        "MN-003,Monitor,displays,1,90000",
        "",
    ]
)


def test_csv_import_groups_rows_by_order(client):
    response = client.post(
        "/imports/csv?idempotency_key=csv-1",
        content=CSV_BODY,
        headers={"Content-Type": "text/csv"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["source"] == "csv"
    assert body["row_count"] == 2
    assert body["inserted"] == 2
    order = client.get("/orders/ord-c1").json()
    assert order["total_cents"] == 20000
    assert len(order["items"]) == 2


def test_csv_missing_columns_rejected(client):
    response = client.post(
        "/imports/csv?idempotency_key=csv-bad",
        content="external_id,status\nord-1,paid\n",
        headers={"Content-Type": "text/csv"},
    )
    assert response.status_code == 422
    assert "missing CSV columns" in response.json()["detail"]


def test_csv_bad_number_is_row_error_not_500(client):
    body = CSV_BODY.replace(",1,10000", ",many,10000")
    response = client.post(
        "/imports/csv?idempotency_key=csv-num",
        content=body,
        headers={"Content-Type": "text/csv"},
    )
    assert response.status_code == 201
    result = response.json()
    assert result["inserted"] == 1  # ord-c2 still lands
    assert len(result["errors"]) == 1
    assert result["errors"][0]["external_id"] == "ord-c1"
