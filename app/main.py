from fastapi import FastAPI

from app.api import router
from app.config import settings

app = FastAPI(
    title=settings.app_name,
    description=(
        "Idempotent sales-order ingestion (JSON/CSV) with SQL analytics: "
        "revenue series, top products/customers, summary and a materialized "
        "daily-revenue table. Money is integer cents."
    ),
    version="0.1.0",
)
app.include_router(router)
