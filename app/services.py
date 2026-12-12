"""Ingestion and analytics logic.

Design notes:
- Money is integer cents everywhere; totals are computed server-side.
- Ingestion is idempotent at two levels: the batch (idempotency key +
  payload hash) and each order (unique external_id, duplicates skipped).
- A bad order never aborts the batch: each order runs in its own SAVEPOINT
  and failures are reported per row.
- Analytics are plain SQL aggregation (GROUP BY / SUM / COUNT) so the same
  queries run on SQLite (local/tests) and PostgreSQL (CI/production).
"""

import csv
import hashlib
import io
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from pydantic import ValidationError
from sqlalchemy import case, delete, extract, func, select
from sqlalchemy.orm import Session, selectinload

from app.models import Customer, DailyRevenue, ImportBatch, Order, OrderItem, Product
from app.schemas import ImportResult, OrderIn, RowError


class IdempotencyConflict(Exception):
    """Same idempotency key reused with a different payload."""


def _payload_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _get_or_create_customer(db: Session, data) -> Customer:
    customer = db.scalar(
        select(Customer).where(Customer.external_id == data.external_id)
    )
    if customer is None:
        # Same email under a different external_id would violate the unique
        # constraint; surface it as a row error instead of guessing identity.
        by_email = db.scalar(select(Customer).where(Customer.email == data.email))
        if by_email is not None:
            raise ValueError(
                f"email {data.email} already registered to another customer"
            )
        customer = Customer(
            external_id=data.external_id, name=data.name, email=data.email
        )
        db.add(customer)
        db.flush()
    return customer


def _get_or_create_product(db: Session, item) -> Product:
    product = db.scalar(select(Product).where(Product.sku == item.sku))
    if product is None:
        product = Product(sku=item.sku, name=item.name, category=item.category)
        db.add(product)
        db.flush()
    return product


def _insert_order(db: Session, data: OrderIn) -> bool:
    """Insert one order. Returns False when it is a duplicate."""
    exists = db.scalar(
        select(Order.id).where(Order.external_id == data.external_id)
    )
    if exists is not None:
        return False
    customer = _get_or_create_customer(db, data.customer)
    order = Order(
        external_id=data.external_id,
        customer_id=customer.id,
        status=data.status,
        ordered_at=data.ordered_at.replace(tzinfo=None),
        total_cents=sum(i.quantity * i.unit_price_cents for i in data.items),
    )
    for item in data.items:
        product = _get_or_create_product(db, item)
        order.items.append(
            OrderItem(
                product_id=product.id,
                quantity=item.quantity,
                unit_price_cents=item.unit_price_cents,
            )
        )
    db.add(order)
    db.flush()
    return True


def import_orders(
    db: Session,
    *,
    idempotency_key: str,
    source: str,
    raw_payload: bytes,
    orders: list[dict],
) -> ImportResult:
    """Import already-parsed order dicts; validation happens per row so one
    malformed order is reported, not fatal to the batch."""
    payload_hash = _payload_hash(raw_payload)
    existing = db.scalar(
        select(ImportBatch).where(ImportBatch.idempotency_key == idempotency_key)
    )
    if existing is not None:
        if existing.payload_hash != payload_hash:
            raise IdempotencyConflict(
                "idempotency_key already used with a different payload"
            )
        return _batch_result(existing, replayed=True)

    inserted = skipped = 0
    errors: list[RowError] = []
    for raw_order in orders:
        external_id = (
            raw_order.get("external_id") if isinstance(raw_order, dict) else None
        )
        try:
            data = OrderIn.model_validate(raw_order)
        except ValidationError as exc:
            errors.append(
                RowError(external_id=external_id, error=_short_validation_error(exc))
            )
            continue
        try:
            with db.begin_nested():  # SAVEPOINT: isolate this order
                created = _insert_order(db, data)
        except Exception as exc:  # noqa: BLE001 - reported per row by design
            errors.append(RowError(external_id=data.external_id, error=str(exc)))
            continue
        if created:
            inserted += 1
        else:
            skipped += 1

    batch = ImportBatch(
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        source=source,
        row_count=len(orders),
        inserted=inserted,
        skipped_duplicates=skipped,
        errors_json=json.dumps([e.model_dump() for e in errors]),
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)
    return _batch_result(batch, replayed=False)


def _short_validation_error(exc: ValidationError) -> str:
    first = exc.errors()[0]
    loc = ".".join(str(p) for p in first["loc"])
    return f"{loc}: {first['msg']}"


def _batch_result(batch: ImportBatch, *, replayed: bool) -> ImportResult:
    return ImportResult(
        batch_id=batch.id,
        idempotency_key=batch.idempotency_key,
        source=batch.source,
        row_count=batch.row_count,
        inserted=batch.inserted,
        skipped_duplicates=batch.skipped_duplicates,
        errors=[RowError(**e) for e in json.loads(batch.errors_json)],
        replayed=replayed,
    )


CSV_COLUMNS = {
    "external_id",
    "customer_external_id",
    "customer_name",
    "customer_email",
    "ordered_at",
    "status",
    "sku",
    "product_name",
    "category",
    "quantity",
    "unit_price_cents",
}


def parse_csv_orders(text: str) -> list[dict]:
    """Flat CSV, one row per order item; rows are grouped by external_id.
    Raises ValueError on a missing header column. Row-level problems are
    left for per-order validation in import_orders."""
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None or not CSV_COLUMNS.issubset(set(reader.fieldnames)):
        missing = sorted(CSV_COLUMNS - set(reader.fieldnames or []))
        raise ValueError(f"missing CSV columns: {', '.join(missing)}")

    grouped: dict[str, dict] = {}
    order_of_keys: list[str] = []
    for row in reader:
        external_id = (row.get("external_id") or "").strip()
        if external_id not in grouped:
            grouped[external_id] = {
                "external_id": external_id,
                "customer": {
                    "external_id": (row.get("customer_external_id") or "").strip(),
                    "name": (row.get("customer_name") or "").strip(),
                    "email": (row.get("customer_email") or "").strip(),
                },
                "status": (row.get("status") or "").strip(),
                "ordered_at": (row.get("ordered_at") or "").strip(),
                "items": [],
            }
            order_of_keys.append(external_id)
        grouped[external_id]["items"].append(
            {
                "sku": (row.get("sku") or "").strip(),
                "name": (row.get("product_name") or "").strip(),
                "category": (row.get("category") or "").strip(),
                "quantity": _to_int(row.get("quantity")),
                "unit_price_cents": _to_int(row.get("unit_price_cents")),
            }
        )
    return [grouped[key] for key in order_of_keys]


def _to_int(value: str | None):
    try:
        return int((value or "").strip())
    except ValueError:
        return value  # let pydantic report it as a row error


# --------------------------------------------------------------------------
# Queries / analytics
# --------------------------------------------------------------------------


def list_orders(
    db: Session, *, status: str | None, limit: int, offset: int
) -> tuple[int, list[Order]]:
    stmt = select(Order).options(
        selectinload(Order.items).selectinload(OrderItem.product),
        selectinload(Order.customer),
    )
    count_stmt = select(func.count(Order.id))
    if status:
        stmt = stmt.where(Order.status == status)
        count_stmt = count_stmt.where(Order.status == status)
    total = db.scalar(count_stmt) or 0
    orders = list(
        db.scalars(
            stmt.order_by(Order.ordered_at.desc(), Order.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    return total, orders


def get_order(db: Session, external_id: str) -> Order | None:
    return db.scalar(
        select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.customer),
        )
        .where(Order.external_id == external_id)
    )


def _range_filter(stmt, start: date | None, end: date | None):
    if start is not None:
        stmt = stmt.where(Order.ordered_at >= datetime.combine(start, time.min))
    if end is not None:
        # end is inclusive for callers; compare against the next midnight.
        stmt = stmt.where(
            Order.ordered_at < datetime.combine(end + timedelta(days=1), time.min)
        )
    return stmt


def revenue_series(
    db: Session, *, granularity: str, start: date | None, end: date | None
) -> list[dict]:
    if granularity == "month":
        year = extract("year", Order.ordered_at)
        month = extract("month", Order.ordered_at)
        stmt = (
            select(
                year.label("y"),
                month.label("m"),
                func.sum(case((Order.status == "paid", 1), else_=0)),
                func.sum(
                    case(
                        (Order.status == "paid", Order.total_cents), else_=0
                    )
                ),
                func.sum(
                    case(
                        (Order.status == "refunded", Order.total_cents), else_=0
                    )
                ),
            )
            .where(Order.status.in_(("paid", "refunded")))
            .group_by(year, month)
            .order_by(year, month)
        )
        rows = db.execute(_range_filter(stmt, start, end)).all()
        return [
            {
                "period": f"{int(y):04d}-{int(m):02d}",
                "paid_orders": int(paid or 0),
                "revenue_cents": int(revenue or 0),
                "refunded_cents": int(refunded or 0),
            }
            for y, m, paid, revenue, refunded in rows
        ]

    day = func.date(Order.ordered_at)
    stmt = (
        select(
            day.label("d"),
            func.sum(case((Order.status == "paid", 1), else_=0)),
            func.sum(
                case((Order.status == "paid", Order.total_cents), else_=0)
            ),
            func.sum(
                case((Order.status == "refunded", Order.total_cents), else_=0)
            ),
        )
        .where(Order.status.in_(("paid", "refunded")))
        .group_by(day)
        .order_by(day)
    )
    rows = db.execute(_range_filter(stmt, start, end)).all()
    return [
        {
            "period": str(d)[:10],
            "paid_orders": int(paid or 0),
            "revenue_cents": int(revenue or 0),
            "refunded_cents": int(refunded or 0),
        }
        for d, paid, revenue, refunded in rows
    ]


def top_products(
    db: Session, *, limit: int, start: date | None, end: date | None
) -> list[dict]:
    stmt = (
        select(
            Product.sku,
            Product.name,
            Product.category,
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.quantity * OrderItem.unit_price_cents),
        )
        .join(OrderItem, OrderItem.product_id == Product.id)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status == "paid")
        .group_by(Product.id, Product.sku, Product.name, Product.category)
        .order_by(func.sum(OrderItem.quantity * OrderItem.unit_price_cents).desc())
        .limit(limit)
    )
    rows = db.execute(_range_filter(stmt, start, end)).all()
    return [
        {
            "sku": sku,
            "name": name,
            "category": category,
            "units_sold": int(units or 0),
            "revenue_cents": int(revenue or 0),
        }
        for sku, name, category, units, revenue in rows
    ]


def top_customers(
    db: Session, *, limit: int, start: date | None, end: date | None
) -> list[dict]:
    stmt = (
        select(
            Customer.external_id,
            Customer.name,
            func.count(Order.id),
            func.sum(Order.total_cents),
        )
        .join(Order, Order.customer_id == Customer.id)
        .where(Order.status == "paid")
        .group_by(Customer.id, Customer.external_id, Customer.name)
        .order_by(func.sum(Order.total_cents).desc())
        .limit(limit)
    )
    rows = db.execute(_range_filter(stmt, start, end)).all()
    return [
        {
            "customer_external_id": external_id,
            "name": name,
            "paid_orders": int(count or 0),
            "revenue_cents": int(revenue or 0),
        }
        for external_id, name, count, revenue in rows
    ]


def summary(db: Session, *, start: date | None, end: date | None) -> dict:
    stmt = select(
        Order.status, func.count(Order.id), func.sum(Order.total_cents)
    ).group_by(Order.status)
    by_status: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
    for status, count, total in db.execute(_range_filter(stmt, start, end)):
        by_status[status] = (int(count or 0), int(total or 0))

    paid_orders, gross = by_status["paid"]
    refunded_orders, refunded = by_status["refunded"]
    cancelled_orders, _ = by_status["cancelled"]
    settled = paid_orders + refunded_orders
    return {
        "paid_orders": paid_orders,
        "refunded_orders": refunded_orders,
        "cancelled_orders": cancelled_orders,
        "gross_revenue_cents": gross,
        "refunded_cents": refunded,
        "net_revenue_cents": gross - refunded,
        "avg_order_value_cents": gross // paid_orders if paid_orders else 0,
        "refund_rate": round(refunded_orders / settled, 4) if settled else 0.0,
    }


def rebuild_daily_revenue(db: Session) -> int:
    """Recompute the materialized daily summary from scratch. Idempotent:
    running it twice yields the same table; stale days disappear."""
    rows = revenue_series(db, granularity="day", start=None, end=None)
    refunded_counts = dict(
        db.execute(
            select(func.date(Order.ordered_at), func.count(Order.id))
            .where(Order.status == "refunded")
            .group_by(func.date(Order.ordered_at))
        ).all()
    )
    db.execute(delete(DailyRevenue))
    for row in rows:
        day = date.fromisoformat(row["period"])
        db.add(
            DailyRevenue(
                day=day,
                paid_orders=row["paid_orders"],
                revenue_cents=row["revenue_cents"],
                refunded_orders=int(
                    refunded_counts.get(day, refunded_counts.get(row["period"], 0))
                    or 0
                ),
                refunded_cents=row["refunded_cents"],
            )
        )
    db.commit()
    return len(rows)


def list_daily_revenue(
    db: Session, *, start: date | None, end: date | None
) -> list[DailyRevenue]:
    stmt = select(DailyRevenue).order_by(DailyRevenue.day)
    if start is not None:
        stmt = stmt.where(DailyRevenue.day >= start)
    if end is not None:
        stmt = stmt.where(DailyRevenue.day <= end)
    return list(db.scalars(stmt))
