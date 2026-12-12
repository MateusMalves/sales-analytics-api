from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

OrderStatus = Literal["paid", "refunded", "cancelled"]


class CustomerIn(BaseModel):
    external_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)
    unit_price_cents: int = Field(ge=0)


class OrderIn(BaseModel):
    external_id: str = Field(min_length=1, max_length=64)
    customer: CustomerIn
    status: OrderStatus
    ordered_at: datetime
    items: list[ItemIn] = Field(min_length=1)


class ImportIn(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=128)
    orders: list[OrderIn] = Field(min_length=1, max_length=1000)


class RowError(BaseModel):
    external_id: str | None
    error: str


class ImportResult(BaseModel):
    batch_id: int
    idempotency_key: str
    source: str
    row_count: int
    inserted: int
    skipped_duplicates: int
    errors: list[RowError]
    replayed: bool = False


class OrderItemOut(BaseModel):
    sku: str
    name: str
    category: str
    quantity: int
    unit_price_cents: int
    line_total_cents: int


class OrderOut(BaseModel):
    external_id: str
    customer_external_id: str
    status: str
    ordered_at: datetime
    total_cents: int
    items: list[OrderItemOut]


class OrderPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[OrderOut]


class RevenuePoint(BaseModel):
    period: str  # "2026-12-01" (day) or "2026-12" (month)
    paid_orders: int
    revenue_cents: int
    refunded_cents: int


class TopProduct(BaseModel):
    sku: str
    name: str
    category: str
    units_sold: int
    revenue_cents: int


class TopCustomer(BaseModel):
    customer_external_id: str
    name: str
    paid_orders: int
    revenue_cents: int


class Summary(BaseModel):
    paid_orders: int
    refunded_orders: int
    cancelled_orders: int
    gross_revenue_cents: int
    refunded_cents: int
    net_revenue_cents: int
    avg_order_value_cents: int
    refund_rate: float


class DailyRevenueOut(BaseModel):
    day: date
    paid_orders: int
    revenue_cents: int
    refunded_orders: int
    refunded_cents: int


class RebuildResult(BaseModel):
    days_written: int
