"""
Configuration module for Nano Banan Pro Telegram Bot.
Loads environment variables and provides typed configuration.
"""

import os
from typing import Optional
from pydantic_settings import BaseSettings
from pydantic import Field
from dotenv import load_dotenv

load_dotenv()


class BotConfig(BaseSettings):
    """Telegram Bot configuration."""
    
    token: str = Field(..., env="TELEGRAM_BOT_TOKEN")
    admin_ids: list[int] = Field(default_factory=list, env="ADMIN_IDS")
    
    class Config:
        env_prefix = "BOT_"


class GeminiConfig(BaseSettings):
    """Google Gemini API configuration."""
    
    api_key: str = Field(..., env="GEMINI_API_KEY")
    model_name: str = Field(default="gemini-2.5-flash", env="GEMINI_MODEL")  # Text model
    # Модель для генерации изображений - Nano Banana Pro
    image_model: str = Field(default="gemini-3-pro-image-preview", env="GEMINI_IMAGE_MODEL")
    max_output_tokens: int = Field(default=8192, env="GEMINI_MAX_TOKENS")
    temperature: float = Field(default=0.7, env="GEMINI_TEMPERATURE")
    # Размер генерируемых изображений: 1K или 2K
    image_size: str = Field(default="1K", env="GEMINI_IMAGE_SIZE")
    
    class Config:
        env_prefix = "GEMINI_"


class GenerationConfig(BaseSettings):
    """Generation queue and rate limiting configuration.
    
    Two-level concurrency control:
    1. Queue level: max_concurrent_global - limits how many users can generate at once
    2. API level: max_api_concurrent - limits actual API calls to external AI services
    
    Recommended settings:
    - Development: global=2, api=1 (conservative, avoids rate limits)
    - Production: global=5, api=2-3 (balance throughput vs rate limits)
    - High-load: global=10, api=3-5 (with paid API tier)
    """
    
    # === Queue-level concurrency ===
    # Maximum concurrent generations globally (all users)
    max_concurrent_global: int = Field(default=3, env="GEN_MAX_CONCURRENT_GLOBAL")
    # Maximum concurrent generations per user
    max_concurrent_per_user: int = Field(default=1, env="GEN_MAX_CONCURRENT_PER_USER")
    # Maximum queue size (users waiting)
    max_queue_size: int = Field(default=20, env="GEN_MAX_QUEUE_SIZE")
    # Queue timeout in seconds (how long user waits before timeout)
    queue_timeout_seconds: int = Field(default=300, env="GEN_QUEUE_TIMEOUT")
    # Cooldown between generations for same user (seconds)
    user_cooldown_seconds: int = Field(default=10, env="GEN_USER_COOLDOWN")
    
    # === API-level concurrency ===
    # Maximum concurrent API requests to external AI services
    # This is LOWER than queue limit because each generation makes multiple API calls
    # Setting this too high causes 429 rate limit errors
    max_api_concurrent: int = Field(default=2, env="GEN_MAX_API_CONCURRENT")
    # Delay between API requests within same generation (seconds)
    api_request_delay: float = Field(default=1.0, env="GEN_API_REQUEST_DELAY")
    
    # === Graceful shutdown ===
    # Maximum time to wait for active generations during shutdown (seconds)
    shutdown_timeout_seconds: int = Field(default=60, env="GEN_SHUTDOWN_TIMEOUT")
    
    class Config:
        env_prefix = "GEN_"


class GoogleImageConfig(BaseSettings):
    """Google Image Generation API configuration (Legacy - теперь используется GeminiConfig.image_model)."""
    
    # Можно использовать тот же API ключ что и для Gemini, или отдельный
    api_key: str = Field(default="", env="GOOGLE_API_KEY")
    # Модели: gemini-2.0-flash-exp-image-generation, imagen-3.0-generate-001
    model_id: str = Field(default="gemini-2.0-flash-exp-image-generation", env="GOOGLE_IMAGE_MODEL")
    # Использовать нативную Google генерацию вместо FAL.AI
    use_native: bool = Field(default=True, env="USE_GOOGLE_IMAGE_NATIVE")  # Changed to True by default
    # Настройки безопасности: block_none, block_only_high, block_medium_and_above, block_low_and_above
    safety_filter: str = Field(default="block_only_high", env="GOOGLE_IMAGE_SAFETY")
    
    class Config:
        env_prefix = "GOOGLE_IMAGE_"


class FalAIConfig(BaseSettings):
    """FAL.AI configuration for Nano Banana Pro image generation."""
    
    api_key: str = Field(..., env="FAL_KEY")
    image_model: str = Field(default="fal-ai/nano-banana-pro", env="FAL_IMAGE_MODEL")
    
    class Config:
        env_prefix = "FAL_"


class RedisConfig(BaseSettings):
    """Redis configuration for FSM and sessions.
    
    IMPORTANT: In production, Redis is REQUIRED for FSM persistence.
    Without Redis, bot restarts will lose all user states (mid-flow conversations).
    
    Set USE_REDIS=true and ENVIRONMENT=production for production deployments.
    """
    
    # Whether to use Redis for FSM storage
    # Auto-enabled in production if ENVIRONMENT=production and Redis URL is available
    enabled: bool = Field(default=False, env="USE_REDIS")
    host: str = Field(default="localhost", env="REDIS_HOST")
    port: int = Field(default=6379, env="REDIS_PORT")
    password: Optional[str] = Field(default=None, env="REDIS_PASSWORD")
    db: int = Field(default=0, env="REDIS_DB")
    # TTL for FSM state records (seconds), None = no expiration
    state_ttl: Optional[int] = Field(default=86400, env="REDIS_STATE_TTL")  # 24 hours
    # TTL for FSM data records (seconds), None = no expiration  
    data_ttl: Optional[int] = Field(default=86400, env="REDIS_DATA_TTL")  # 24 hours
    # Full Redis URL (overrides host/port/password/db if provided)
    url_override: Optional[str] = Field(default=None, env="REDIS_URL")
    # Require Redis in production (fail startup if Redis unavailable)
    require_in_production: bool = Field(default=True, env="REDIS_REQUIRE_IN_PRODUCTION")
    # Connection pool settings
    max_connections: int = Field(default=10, env="REDIS_MAX_CONNECTIONS")
    connection_timeout: float = Field(default=5.0, env="REDIS_CONNECTION_TIMEOUT")
    
    @property
    def url(self) -> str:
        """Get Redis connection URL."""
        if self.url_override:
            return self.url_override
        if self.password:
            return f"redis://:{self.password}@{self.host}:{self.port}/{self.db}"
        return f"redis://{self.host}:{self.port}/{self.db}"
    
    class Config:
        env_prefix = "REDIS_"


class S3Config(BaseSettings):
    """AWS S3 compatible storage configuration.
    
    Privacy & Retention:
    - Files are stored in users/{user_id}/ folders
    - Archives auto-deleted after download (delete_after_download_minutes)
    - Regular cleanup removes files older than retention_days
    
    For S3 mode (USE_LOCAL_STORAGE=false):
    - Automatic cleanup is supported but S3 Lifecycle Policies are RECOMMENDED
    - Bot-based cleanup only works when bot is running
    - S3 Lifecycle Policies work 24/7, even when bot is offline
    
    S3 Lifecycle Policy Setup (RECOMMENDED for production):
    1. Go to S3 Console → Your bucket → Management → Lifecycle rules
    2. Create lifecycle rule:
       - Rule name: "auto-cleanup-user-files"
       - Prefix filter: "users/"
       - Expiration: Current versions → X days (match STORAGE_RETENTION_DAYS)
    3. Create second rule for temp files:
       - Rule name: "cleanup-temp-files"  
       - Prefix filter: "temp/"
       - Expiration: 1 day
    4. Set S3_USE_LIFECYCLE_POLICY=true in config
    """
    
    endpoint_url: Optional[str] = Field(default=None, env="S3_ENDPOINT_URL")
    access_key: str = Field(default="", env="S3_ACCESS_KEY")
    secret_key: str = Field(default="", env="S3_SECRET_KEY")
    bucket_name: str = Field(default="nano-banan-images", env="S3_BUCKET")
    region: str = Field(default="us-east-1", env="S3_REGION")
    use_local: bool = Field(default=True, env="USE_LOCAL_STORAGE")
    local_path: str = Field(default="./storage", env="LOCAL_STORAGE_PATH")
    # Retention policy: how many days to keep files before cleanup
    retention_days: int = Field(default=7, env="STORAGE_RETENTION_DAYS")
    # How often to run cleanup task (in hours)
    cleanup_interval_hours: int = Field(default=6, env="STORAGE_CLEANUP_INTERVAL")
    # Enable automatic cleanup (for S3: recommend using S3 Lifecycle Policies instead)
    auto_cleanup: bool = Field(default=True, env="STORAGE_AUTO_CLEANUP")
    # Use S3 Lifecycle Policy for cleanup (skip bot-based cleanup for S3)
    use_lifecycle_policy: bool = Field(default=False, env="S3_USE_LIFECYCLE_POLICY")
    # Delete files X minutes after download (privacy feature, 0 = disabled)
    delete_after_download_minutes: int = Field(default=10, env="STORAGE_DELETE_AFTER_DOWNLOAD")
    
    class Config:
        env_prefix = "S3_"


class PaymentConfig(BaseSettings):
    """Telegram Payments configuration."""
    
    provider_token: str = Field(default="", env="PAYMENT_PROVIDER_TOKEN")
    currency: str = Field(default="RUB", env="PAYMENT_CURRENCY")
    
    class Config:
        env_prefix = "PAYMENT_"


class EnvironmentConfig(BaseSettings):
    """Application environment configuration."""
    
    # Environment name: development, staging, production
    name: str = Field(default="development", env="ENVIRONMENT")
    
    @property
    def is_production(self) -> bool:
        """Check if running in production environment."""
        return self.name.lower() in ("production", "prod")
    
    @property
    def is_development(self) -> bool:
        """Check if running in development environment."""
        return self.name.lower() in ("development", "dev", "local")
    
    class Config:
        env_prefix = "ENV_"


class ObservabilityConfig(BaseSettings):
    """
    Observability configuration for tracing, logging, and error tracking.
    
    Supports:
    - Sentry for centralized error tracking
    - Structured JSON logging
    - Distributed tracing with order_id context
    """
    
    # Sentry configuration
    sentry_dsn: str = Field(default="", env="SENTRY_DSN")
    sentry_environment: str = Field(default="development", env="SENTRY_ENVIRONMENT")
    sentry_release: str = Field(default="nano-banan-pro@1.0.0", env="SENTRY_RELEASE")
    sentry_traces_sample_rate: float = Field(default=0.1, env="SENTRY_TRACES_SAMPLE_RATE")
    sentry_profiles_sample_rate: float = Field(default=0.1, env="SENTRY_PROFILES_SAMPLE_RATE")
    sentry_debug: bool = Field(default=False, env="SENTRY_DEBUG")
    
    # Logging configuration
    log_level: str = Field(default="INFO", env="LOG_LEVEL")
    log_format: str = Field(default="text", env="LOG_FORMAT")  # "text" or "json"
    log_to_file: bool = Field(default=False, env="LOG_TO_FILE")
    log_file_path: str = Field(default="./logs/bot.log", env="LOG_FILE_PATH")
    
    # Tracing configuration
    tracing_enabled: bool = Field(default=True, env="TRACING_ENABLED")
    trace_cleanup_interval_hours: int = Field(default=1, env="TRACE_CLEANUP_INTERVAL")
    trace_max_age_seconds: int = Field(default=3600, env="TRACE_MAX_AGE")
    
    # Alerting thresholds
    alert_quota_threshold: int = Field(default=3, env="ALERT_QUOTA_THRESHOLD")  # Alert after N quota errors
    alert_error_rate_threshold: float = Field(default=0.1, env="ALERT_ERROR_RATE_THRESHOLD")  # 10%
    
    @property
    def sentry_enabled(self) -> bool:
        """Check if Sentry is configured."""
        return bool(self.sentry_dsn)
    
    class Config:
        env_prefix = "OBS_"


class Settings:
    """Main settings aggregator."""
    
    def __init__(self):
        self.environment = EnvironmentConfig()
        self.bot = BotConfig(
            token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            admin_ids=self._parse_admin_ids()
        )
        self.gemini = GeminiConfig(
            api_key=os.getenv("GEMINI_API_KEY", "")
        )
        self.google_image = GoogleImageConfig(
            api_key=os.getenv("GOOGLE_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")
        )
        self.fal = FalAIConfig(
            api_key=os.getenv("FAL_KEY", "")
        )
        self.redis = RedisConfig()
        self.s3 = S3Config()
        self.payment = PaymentConfig()
        self.generation = GenerationConfig()
        self.observability = ObservabilityConfig()
        
        # Auto-enable Redis in production if Redis connection info is available
        if self.environment.is_production:
            has_redis_url = bool(os.getenv("REDIS_URL"))
            has_redis_host = bool(os.getenv("REDIS_HOST"))
            if has_redis_url or has_redis_host:
                self.redis.enabled = True
    
    def _parse_admin_ids(self) -> list[int]:
        """Parse admin IDs from environment variable."""
        admin_ids_str = os.getenv("ADMIN_IDS", "")
        if not admin_ids_str:
            return []
        return [int(id_.strip()) for id_ in admin_ids_str.split(",") if id_.strip()]
    
    def validate_production_config(self) -> list[str]:
        """Validate configuration for production environment.
        
        Returns list of warnings/errors for production deployment.
        """
        warnings = []
        
        if self.environment.is_production:
            # Redis is required in production
            if not self.redis.enabled:
                warnings.append(
                    "CRITICAL: Redis not enabled in production! "
                    "Set USE_REDIS=true or REDIS_URL to persist FSM state."
                )
            
            # Sentry recommended in production
            if not self.observability.sentry_enabled:
                warnings.append(
                    "WARNING: Sentry not configured in production. "
                    "Set SENTRY_DSN for error tracking."
                )
        
        return warnings


# Global settings instance
settings = Settings()

