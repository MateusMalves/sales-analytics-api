"""Rebuild the materialized daily_revenue table (idempotent).

Usage: python -m scripts.rebuild_summaries
Intended to run from cron / a scheduled job after imports.
"""

from app import services
from app.db import SessionLocal


def main() -> None:
    with SessionLocal() as db:
        days = services.rebuild_daily_revenue(db)
    print(f"daily_revenue rebuilt: {days} day(s)")


if __name__ == "__main__":
    main()
