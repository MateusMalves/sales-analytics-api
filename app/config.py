import os


class Settings:
    """Runtime settings, read from the environment with local defaults."""

    def __init__(self) -> None:
        self.database_url = os.getenv(
            "DATABASE_URL", "sqlite:///./sales_analytics.db"
        )
        self.app_name = os.getenv("APP_NAME", "sales-analytics-api")


settings = Settings()
