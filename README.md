# sales-analytics-api

Idempotent ingestion of sales orders (JSON or CSV) into a normalized
relational schema, with SQL analytics on top: revenue series by day/month,
top products, top customers, an overall summary, and a materialized
daily-revenue table that is rebuilt idempotently.

Built with FastAPI, SQLAlchemy 2.0, Alembic and Pydantic. Runs on SQLite
locally and PostgreSQL in Docker/CI — the same aggregation queries work on
both. Money is integer cents everywhere; order totals are always computed
server-side from the items, never trusted from the payload.

## Why it is built this way

- **Idempotency at two levels.** Each batch carries an `idempotency_key`;
  the payload hash is stored with it. Retrying the same key + same payload
  replays the stored result without touching the data; reusing the key
  with a different payload is a `409`. Independently, each order has a
  unique `external_id`, so re-importing an order in a later batch is
  counted as a skipped duplicate, not an error.
- **Partial failure is normal.** Orders are validated and inserted one by
  one, each in its own SAVEPOINT. A malformed order (bad status, zero
  quantity, an email already registered to another customer, ...) is
  reported in the response's `errors` list while the rest of the batch
  lands.
- **Analytics are SQL, not Python loops.** Revenue series, rankings and
  the summary are `GROUP BY` / `SUM` / conditional-aggregation queries with
  composite indexes on `(status, ordered_at)` and
  `(customer_id, ordered_at)`. Only `paid` orders count as revenue;
  `refunded` is tracked separately; `cancelled` is excluded.
- **Materialized daily summary.** `daily_revenue` is a denormalized
  per-day table rebuilt from scratch by
  `POST /analytics/daily-revenue/rebuild` (or
  `python -m scripts.rebuild_summaries`, e.g. from cron). Rebuilds are
  idempotent and stale days disappear. The trade-off is explicit: the
  materialized table is only as fresh as the last rebuild, while the
  `/analytics/*` live endpoints are always current.

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| GET | `/health` | Liveness check |
| POST | `/imports` | Import a JSON batch (`idempotency_key` + `orders`, max 1000) |
| POST | `/imports/csv?idempotency_key=...` | Import flat CSV (one row per item, grouped by `external_id`) |
| GET | `/orders?status=&limit=&offset=` | Paginated orders, newest first |
| GET | `/orders/{external_id}` | One order with items |
| GET | `/analytics/revenue?granularity=day\|month&from=&to=` | Revenue series |
| GET | `/analytics/top-products?limit=&from=&to=` | Products ranked by paid revenue |
| GET | `/analytics/top-customers?limit=&from=&to=` | Customers ranked by paid revenue |
| GET | `/analytics/summary?from=&to=` | Totals, net revenue, AOV, refund rate |
| POST | `/analytics/daily-revenue/rebuild` | Rebuild the materialized daily table |
| GET | `/analytics/daily-revenue?from=&to=` | Read the materialized daily table |

`from`/`to` are inclusive dates. Interactive docs at `/docs`.

### Import example

```bash
curl -X POST localhost:8000/imports -H 'Content-Type: application/json' -d '{
  "idempotency_key": "erp-export-2026-12-01",
  "orders": [{
    "external_id": "ord-1001",
    "customer": {"external_id": "cust-ana", "name": "Ana Souza",
                 "email": "ana@example.com"},
    "status": "paid",
    "ordered_at": "2026-12-01T10:15:00",
    "items": [{"sku": "KB-001", "name": "Mechanical keyboard",
               "category": "peripherals", "quantity": 1,
               "unit_price_cents": 34990}]
  }]
}'
# {"batch_id":1,"inserted":1,"skipped_duplicates":0,"errors":[],"replayed":false,...}
```

CSV columns: `external_id, customer_external_id, customer_name,
customer_email, ordered_at, status, sku, product_name, category,
quantity, unit_price_cents`.

## Run it

Local (SQLite, zero setup):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m scripts.seed          # deterministic demo data, safe to re-run
uvicorn app.main:app --reload   # http://localhost:8000/docs
```

Docker (API + PostgreSQL 16; migrations run on container start):

```bash
docker compose up --build
```

Configuration is a single environment variable: `DATABASE_URL`
(default `sqlite:///./sales_analytics.db`; for PostgreSQL use
`postgresql+psycopg://user:pass@host:5432/dbname`).

## Tests

```bash
pytest -q        # SQLite in-memory
ruff check app tests scripts migrations
```

The suite covers batch replay/conflict, duplicate skipping, per-row error
reporting, CSV grouping, aggregation correctness (including cancelled
exclusion and refund handling), pagination, and materialized-table
rebuild idempotency. In CI the same suite runs against a real PostgreSQL
16 service container (`TEST_DATABASE_URL`) after `alembic upgrade head`.

## Limitations

- No authentication/authorization — this is an ingestion/analytics
  service meant to sit behind a gateway or on a private network.
- Customer/product identity is first-write-wins: a later import with the
  same `external_id`/`sku` but a different name does not update the row.
- `ordered_at` is stored as naive UTC; timezone-aware inputs are accepted
  and their offset is dropped, so senders should normalize to UTC.
- Batches are capped at 1000 orders and processed synchronously; very
  large exports should be split by the sender (idempotency makes that
  safe) or moved to a queue in a future iteration.
- The daily-revenue table is rebuilt in full each time — fine at this
  scale, incremental upserts would be the next step for millions of rows.
