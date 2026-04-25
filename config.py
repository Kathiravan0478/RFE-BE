from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # Database
    DATABASE_URL: str = "mongodb://localhost:27017"
    DATABASE_NAME: str = "rfq_system"
    
    # JWT Configuration
    JWT_SECRET_KEY: str = "your-secret-key-change-in-production-min-32-chars"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRY_HOURS: int = 24
    
    # Redis (Celery broker / optional event queue)
    REDIS_URL: str = "redis://localhost:6379/0"
    EVENT_QUEUE_ENABLED: bool = True

    # SMTP (open-source / self-hosted friendly — same idea as Nodemailer's SMTP transport)
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM_EMAIL: str = "noreply@auction.example.com"
    SMTP_STARTTLS: bool = True
    SMTP_USE_SSL: bool = False  # set True for implicit TLS (e.g. port 465)
    
    # Scheduler Configuration
    AUCTION_CHECK_INTERVAL_SECONDS: int = 30
    TRIGGER_WINDOW_SECONDS: int = 300  # 5 minutes
    EXTENSION_DURATION_SECONDS: int = 600  # 10 minutes
    CLOSING_SOON_THRESHOLD_MINUTES: int = 5
    
    # Email Configuration
    EMAIL_TEMPLATES_DIR: str = "services/notifications/templates"
    SUPPORT_EMAIL: str = "support@auction.example.com"
    
    # Environment
    ENVIRONMENT: str = "development"  # development, staging, production
    DEBUG: bool = True
    
    # CORS (browser origins for the separate rfq Vite app + static previews)
    # Includes local dev, docker compose, and preview builds
    CORS_ORIGINS: list = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://rfq_stack_web",
        "http://web",
    ]

    # TrustedHostMiddleware: add hostnames the API may see in Host header
    ALLOWED_HOSTS: list = ["localhost", "127.0.0.1", "*.localhost", "*.auction.example.com", "api", "web"]

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        extra="ignore",  # ignore legacy e.g. AWS_* vars until removed from .env
    )


settings = Settings()
