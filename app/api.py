import json
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app import services
from app.db import get_db
from app.schemas import (
    DailyRevenueOut,
    ImportResult,
    OrderOut,
    OrderPage,
    RebuildResult,
    RevenuePoint,
    Summary,
    TopCustomer,
    TopProduct,
)

router = APIRouter()
Db = Annotated[Session, Depends(get_db)]
Start = Annotated[date | None, Query(alias="from")]
End = Annotated[date | None, Query(alias="to")]


def _check_range(start: date | None, end: date | None) -> None:
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "'from' must be on or before 'to'")


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.post("/imports", response_model=ImportResult, status_code=201)
async def import_json(request: Request, db: Db) -> ImportResult:
    raw = await request.body()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, f"invalid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(422, "payload must be a JSON object")
    key = payload.get("idempotency_key")
    orders = payload.get("orders")
    if not isinstance(key, str) or not key:
        raise HTTPException(422, "idempotency_key is required")
    if not isinstance(orders, list) or not orders:
        raise HTTPException(422, "orders must be a non-empty list")
    if len(orders) > 1000:
        raise HTTPException(422, "orders is limited to 1000 per batch")
    try:
        return services.import_orders(
            db, idempotency_key=key, source="json", raw_payload=raw, orders=orders
        )
    except services.IdempotencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/imports/csv", response_model=ImportResult, status_code=201)
async def import_csv(
    request: Request,
    db: Db,
    idempotency_key: Annotated[str, Query(min_length=1, max_length=128)],
) -> ImportResult:
    raw = await request.body()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "CSV body must be UTF-8") from exc
    try:
        orders = services.parse_csv_orders(text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not orders:
        raise HTTPException(422, "CSV contains no order rows")
    try:
        return services.import_orders(
            db,
            idempotency_key=idempotency_key,
            source="csv",
            raw_payload=raw,
            orders=orders,
        )
    except services.IdempotencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc


def _order_out(order) -> OrderOut:
    return OrderOut(
        external_id=order.external_id,
        customer_external_id=order.customer.external_id,
        status=order.status,
        ordered_at=order.ordered_at,
        total_cents=order.total_cents,
        items=[
            {
                "sku": item.product.sku,
                "name": item.product.name,
                "category": item.product.category,
                "quantity": item.quantity,
                "unit_price_cents": item.unit_price_cents,
                "line_total_cents": item.line_total_cents,
            }
            for item in order.items
        ],
    )


@router.get("/orders", response_model=OrderPage)
def list_orders(
    db: Db,
    status: Literal["paid", "refunded", "cancelled"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OrderPage:
    total, orders = services.list_orders(
        db, status=status, limit=limit, offset=offset
    )
    return OrderPage(
        total=total, limit=limit, offset=offset, items=[_order_out(o) for o in orders]
    )


@router.get("/orders/{external_id}", response_model=OrderOut)
def get_order(external_id: str, db: Db) -> OrderOut:
    order = services.get_order(db, external_id)
    if order is None:
        raise HTTPException(404, f"order {external_id} not found")
    return _order_out(order)


@router.get("/analytics/revenue", response_model=list[RevenuePoint])
def revenue(
    db: Db,
    granularity: Literal["day", "month"] = "day",
    start: Start = None,
    end: End = None,
) -> list[dict]:
    _check_range(start, end)
    return services.revenue_series(
        db, granularity=granularity, start=start, end=end
    )


@router.get("/analytics/top-products", response_model=list[TopProduct])
def top_products(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    start: Start = None,
    end: End = None,
) -> list[dict]:
    _check_range(start, end)
    return services.top_products(db, limit=limit, start=start, end=end)


@router.get("/analytics/top-customers", response_model=list[TopCustomer])
def top_customers(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    start: Start = None,
    end: End = None,
) -> list[dict]:
    _check_range(start, end)
    return services.top_customers(db, limit=limit, start=start, end=end)


@router.get("/analytics/summary", response_model=Summary)
def summary(db: Db, start: Start = None, end: End = None) -> dict:
    _check_range(start, end)
    return services.summary(db, start=start, end=end)


@router.post("/analytics/daily-revenue/rebuild", response_model=RebuildResult)
def rebuild_daily_revenue(db: Db) -> RebuildResult:
    return RebuildResult(days_written=services.rebuild_daily_revenue(db))


@router.get("/analytics/daily-revenue", response_model=list[DailyRevenueOut])
def daily_revenue(db: Db, start: Start = None, end: End = None):
    _check_range(start, end)
    return services.list_daily_revenue(db, start=start, end=end)
