"""
Nano Banan Pro - Telegram Bot for E-commerce Image Generation

Main entry point for the bot application.
Uses aiogram 3.x with FSM for state management.

Features:
- Distributed tracing with order_id context
- Centralized error handling with Sentry
- Structured JSON logging for observability
"""

import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import BaseStorage

# Try to import Redis storage, fall back to memory
try:
    from aiogram.fsm.storage.redis import RedisStorage
    from redis.asyncio import ConnectionPool, Redis
    from redis.exceptions import ConnectionError as RedisConnectionError
    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False
    RedisStorage = None
    ConnectionPool = None
    Redis = None
    RedisConnectionError = Exception

from config import settings
from handlers import (
    start_router,
    marketplace_router,
    package_router,
    payment_router,
    upload_router,
    generation_router,
    feedback_router,
    admin_router,
)
from services.notifications import NotificationService
from services.storage import storage as storage_service
from services.middleware import get_observability_middleware, get_error_handler_middleware
from services.metrics import metrics


# Global cleanup task reference
_cleanup_task: asyncio.Task | None = None
_trace_cleanup_task: asyncio.Task | None = None


class JSONFormatter(logging.Formatter):
    """JSON log formatter for structured logging."""
    
    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }
        
        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
        
        # Add trace data if present
        if hasattr(record, "trace_data"):
            log_data["trace"] = record.trace_data
        
        # Add alert data if present
        if hasattr(record, "alert_data"):
            log_data["alert"] = record.alert_data
        
        # Add any extra fields
        for key, value in record.__dict__.items():
            if key not in (
                "name", "msg", "args", "created", "filename", "funcName",
                "levelname", "levelno", "lineno", "module", "msecs",
                "pathname", "process", "processName", "relativeCreated",
                "stack_info", "exc_info", "exc_text", "thread", "threadName",
                "trace_data", "alert_data", "message", "taskName",
            ):
                log_data[key] = value
        
        return json.dumps(log_data, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """Enhanced text formatter with trace context."""
    
    def format(self, record: logging.LogRecord) -> str:
        # Add trace context to message if available
        trace_suffix = ""
        if hasattr(record, "trace_data"):
            trace = record.trace_data
            parts = []
            if trace.get("order_id"):
                parts.append(f"order={trace['order_id']}")
            if trace.get("user_id"):
                parts.append(f"user={trace['user_id']}")
            if trace.get("trace_id"):
                parts.append(f"trace={trace['trace_id'][:8]}")
            if parts:
                trace_suffix = f" [{', '.join(parts)}]"
        
        # Format with timestamp
        timestamp = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S")
        
        base_msg = f"{timestamp} | {record.levelname:<8} | {record.name}:{record.lineno} | {record.getMessage()}{trace_suffix}"
        
        if record.exc_info:
            base_msg += "\n" + self.formatException(record.exc_info)
        
        return base_msg


def setup_logging() -> None:
    """Configure application logging with optional JSON format."""
    log_level = getattr(logging, settings.observability.log_level.upper(), logging.INFO)
    log_format = settings.observability.log_format
    
    # Create handlers
    handlers: list[logging.Handler] = []
    
    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    if log_format == "json":
        console_handler.setFormatter(JSONFormatter())
    else:
        console_handler.setFormatter(TextFormatter())
    handlers.append(console_handler)
    
    # File handler (optional)
    if settings.observability.log_to_file:
        log_path = Path(settings.observability.log_file_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        # Always use JSON for file logging
        file_handler.setFormatter(JSONFormatter())
        handlers.append(file_handler)
    
    # Configure root logger
    logging.basicConfig(
        level=log_level,
        handlers=handlers,
        force=True,
    )
    
    # Reduce noise from libraries
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


async def verify_redis_connection(redis_url: str, timeout: float = 5.0) -> bool:
    """
    Verify Redis connection is working.
    
    Args:
        redis_url: Redis connection URL
        timeout: Connection timeout in seconds
        
    Returns:
        True if connection successful, False otherwise
    """
    if not REDIS_AVAILABLE:
        return False
        
    try:
        redis = Redis.from_url(
            redis_url,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
        )
        await redis.ping()
        await redis.aclose()
        return True
    except Exception as e:
        logging.warning(f"Redis connection check failed: {e}")
        return False


async def get_storage() -> BaseStorage:
    """
    Get FSM storage (Redis if enabled and available, otherwise memory).
    
    IMPORTANT: In production, Redis is REQUIRED to persist FSM state across restarts.
    Without Redis, users will lose their conversation state when the bot restarts.
    
    Enable with:
    - USE_REDIS=true (explicit)
    - ENVIRONMENT=production + REDIS_URL (auto-enable)
    
    Raises:
        RuntimeError: In production if Redis is required but unavailable
    """
    logger = logging.getLogger(__name__)
    is_production = settings.environment.is_production
    
    if settings.redis.enabled:
        if not REDIS_AVAILABLE:
            error_msg = (
                "USE_REDIS=true but 'redis' package not installed. "
                "Install with: pip install redis>=5.0"
            )
            if is_production and settings.redis.require_in_production:
                logger.error(f"🚨 FATAL: {error_msg}")
                raise RuntimeError(error_msg)
            logger.warning(f"⚠️ {error_msg}, falling back to memory storage")
            return MemoryStorage()
        
        # Verify Redis is actually reachable
        redis_url = settings.redis.url
        logger.info(f"Connecting to Redis: {redis_url.replace(settings.redis.password or '', '***')}")
        
        is_connected = await verify_redis_connection(
            redis_url, 
            timeout=settings.redis.connection_timeout
        )
        
        if not is_connected:
            error_msg = (
                f"Cannot connect to Redis at {settings.redis.host}:{settings.redis.port}. "
                "Ensure Redis is running and accessible."
            )
            if is_production and settings.redis.require_in_production:
                logger.error(f"🚨 FATAL: {error_msg}")
                raise RuntimeError(error_msg)
            logger.warning(f"⚠️ {error_msg}, falling back to memory storage")
            return MemoryStorage()
        
        # Create Redis storage with connection pool
        try:
            storage = RedisStorage.from_url(
                redis_url,
                state_ttl=settings.redis.state_ttl,
                data_ttl=settings.redis.data_ttl,
                connection_kwargs={
                    "max_connections": settings.redis.max_connections,
                    "socket_connect_timeout": settings.redis.connection_timeout,
                }
            )
            logger.info(
                f"✅ Using Redis FSM storage "
                f"(state_ttl={settings.redis.state_ttl}s, data_ttl={settings.redis.data_ttl}s)"
            )
            return storage
        except Exception as e:
            error_msg = f"Failed to initialize Redis storage: {e}"
            if is_production and settings.redis.require_in_production:
                logger.error(f"🚨 FATAL: {error_msg}")
                raise RuntimeError(error_msg)
            logger.warning(f"⚠️ {error_msg}, falling back to memory storage")
            return MemoryStorage()
    
    # Not using Redis
    if is_production:
        if settings.redis.require_in_production:
            error_msg = (
                "FATAL: Redis is REQUIRED in production but not enabled! "
                "Bot restarts will lose all user states. "
                "Set REDIS_URL or USE_REDIS=true with REDIS_HOST to enable. "
                "Or set REDIS_REQUIRE_IN_PRODUCTION=false to bypass (not recommended)."
            )
            logger.error(f"🚨 {error_msg}")
            raise RuntimeError(error_msg)
        else:
            logger.warning(
                "⚠️ WARNING: Running in PRODUCTION without Redis FSM storage! "
                "Bot restarts will lose all user conversation states. "
                "Set USE_REDIS=true or REDIS_URL to enable persistence."
            )
    else:
        logger.info("ℹ️ Using in-memory FSM storage (development mode)")
    
    return MemoryStorage()


def create_bot() -> Bot:
    """Create and configure the bot instance."""
    if not settings.bot.token:
        raise ValueError(
            "TELEGRAM_BOT_TOKEN not configured. "
            "Set it in your .env file or environment variables."
        )
    
    return Bot(
        token=settings.bot.token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
        ),
    )


async def create_dispatcher() -> Dispatcher:
    """Create and configure the dispatcher with all routers."""
    storage = await get_storage()
    dp = Dispatcher(storage=storage)
    
    # Register observability middleware (must be first)
    dp.message.middleware(get_observability_middleware())
    dp.callback_query.middleware(get_observability_middleware())
    
    # Register error handler middleware
    dp.message.middleware(get_error_handler_middleware())
    dp.callback_query.middleware(get_error_handler_middleware())
    
    # Register routers in order of priority
    dp.include_router(admin_router)  # Admin first for /admin command
    dp.include_router(start_router)
    dp.include_router(marketplace_router)
    dp.include_router(package_router)
    dp.include_router(payment_router)
    dp.include_router(upload_router)
    dp.include_router(generation_router)
    dp.include_router(feedback_router)
    
    return dp


async def cleanup_storage_task() -> None:
    """
    Background task that periodically cleans up old files from storage.
    Runs every STORAGE_CLEANUP_INTERVAL hours.
    """
    logger = logging.getLogger(__name__)
    interval_hours = settings.s3.cleanup_interval_hours
    retention_days = settings.s3.retention_days
    
    logger.info(
        f"🗑️ Storage cleanup task started "
        f"(interval: {interval_hours}h, retention: {retention_days} days)"
    )
    
    while True:
        try:
            # Wait for the interval
            await asyncio.sleep(interval_hours * 3600)
            
            # Run cleanup
            logger.info("🗑️ Running scheduled storage cleanup...")
            results = await storage_service.run_cleanup()
            
            if results["deleted_files"] > 0:
                logger.info(
                    f"🗑️ Cleanup completed: {results['deleted_files']} files deleted "
                    f"(older than {retention_days} days)"
                )
            else:
                logger.debug("🗑️ Cleanup completed: no old files to delete")
                
            if results["errors"]:
                for error in results["errors"]:
                    logger.error(f"🗑️ Cleanup error: {error}")
                    
        except asyncio.CancelledError:
            logger.info("🗑️ Storage cleanup task cancelled")
            break
        except Exception as e:
            logger.error(f"🗑️ Storage cleanup task error: {e}")
            # Continue running even if there's an error
            await asyncio.sleep(60)  # Wait a bit before retrying


async def run_initial_cleanup() -> None:
    """Run cleanup once at startup to remove old files."""
    logger = logging.getLogger(__name__)
    
    try:
        logger.info("🗑️ Running initial storage cleanup...")
        results = await storage_service.run_cleanup()
        
        if results["deleted_files"] > 0:
            logger.info(
                f"🗑️ Initial cleanup: {results['deleted_files']} old files deleted"
            )
        else:
            logger.info("🗑️ Initial cleanup: no old files found")
            
        # Log storage stats
        stats = await storage_service.get_storage_stats()
        logger.info(
            f"📊 Storage stats: {stats['total_files']} files, "
            f"{stats['total_size_mb']} MB, {stats['users_count']} users"
        )
    except Exception as e:
        logger.error(f"🗑️ Initial cleanup failed: {e}")


async def trace_cleanup_task() -> None:
    """
    Background task that periodically cleans up old traces from memory.
    Runs every TRACE_CLEANUP_INTERVAL hours.
    """
    logger = logging.getLogger(__name__)
    interval_hours = settings.observability.trace_cleanup_interval_hours
    max_age = settings.observability.trace_max_age_seconds
    
    logger.info(
        f"🔍 Trace cleanup task started "
        f"(interval: {interval_hours}h, max_age: {max_age}s)"
    )
    
    while True:
        try:
            await asyncio.sleep(interval_hours * 3600)
            
            from services.tracing import tracing
            cleaned = tracing.cleanup_old_traces(max_age)
            
            if cleaned > 0:
                logger.info(f"🔍 Trace cleanup: removed {cleaned} old traces")
                
        except asyncio.CancelledError:
            logger.info("🔍 Trace cleanup task cancelled")
            break
        except Exception as e:
            logger.error(f"🔍 Trace cleanup error: {e}")
            await asyncio.sleep(60)


async def on_startup(bot: Bot) -> None:
    """Callback for bot startup."""
    global _cleanup_task, _trace_cleanup_task
    logger = logging.getLogger(__name__)
    
    # Initialize Sentry for error tracking
    try:
        from services.sentry import init_sentry, get_status
        if init_sentry():
            status = get_status()
            logger.info(
                f"🛡️ Sentry initialized | env={status['environment']}"
            )
        else:
            logger.info("ℹ️ Sentry not configured (SENTRY_DSN not set)")
    except ImportError:
        logger.info("ℹ️ Sentry SDK not installed")
    except Exception as e:
        logger.warning(f"⚠️ Sentry initialization failed: {e}")
    
    # Get bot info
    bot_info = await bot.get_me()
    logger.info(f"Bot started: @{bot_info.username} (ID: {bot_info.id})")
    
    # Initialize notification service with bot instance
    NotificationService.set_bot(bot)
    admin_count = len(settings.bot.admin_ids)
    logger.info(f"📢 Notification service initialized ({admin_count} admin(s) configured)")
    
    # Initialize tracing service
    if settings.observability.tracing_enabled:
        try:
            from services.tracing import tracing
            logger.info("🔍 Tracing service initialized")
        except ImportError:
            logger.warning("⚠️ Tracing service not available")
    
    # Ensure storage directory exists
    storage_path = Path(settings.s3.local_path)
    storage_path.mkdir(parents=True, exist_ok=True)
    logger.info(f"Storage path: {storage_path.absolute()}")
    
    # Log configuration
    logger.info(f"File storage: {'local' if settings.s3.use_local else 'S3'}")
    
    # FSM storage status (important for production)
    if settings.redis.enabled:
        logger.info(
            f"FSM storage: Redis ✅ "
            f"(host={settings.redis.host}, ttl={settings.redis.state_ttl}s)"
        )
    else:
        storage_warning = " ⚠️ NOT RECOMMENDED FOR PRODUCTION" if settings.environment.is_production else ""
        logger.info(f"FSM storage: memory{storage_warning}")
    
    logger.info(f"Payment provider configured: {bool(settings.payment.provider_token)}")
    logger.info(f"Gemini API configured: {bool(settings.gemini.api_key)}")
    
    # Log observability configuration
    logger.info(
        f"📊 Observability: log_format={settings.observability.log_format}, "
        f"tracing={'enabled' if settings.observability.tracing_enabled else 'disabled'}, "
        f"sentry={'enabled' if settings.observability.sentry_enabled else 'disabled'}"
    )
    logger.info("📊 Observability middleware: enabled (auto-tracing all handlers)")
    
    # Storage retention policy
    if settings.s3.use_local:
        logger.info(
            f"📁 Storage retention: {settings.s3.retention_days} days, "
            f"auto-cleanup: {'enabled' if settings.s3.auto_cleanup else 'disabled'}"
        )
    else:
        # S3 mode - provide guidance on cleanup
        if settings.s3.use_lifecycle_policy:
            logger.info(
                f"📁 Storage: S3 (bucket: {settings.s3.bucket_name}), "
                f"cleanup via S3 Lifecycle Policy (recommended)"
            )
        else:
            logger.info(
                f"📁 Storage: S3 (bucket: {settings.s3.bucket_name}), "
                f"retention: {settings.s3.retention_days} days, "
                f"auto-cleanup: {'enabled' if settings.s3.auto_cleanup else 'disabled'}"
            )
            if settings.environment.is_production:
                logger.warning(
                    "⚠️ S3 cleanup via bot task is NOT recommended for production! "
                    "Set S3_USE_LIFECYCLE_POLICY=true and configure S3 Lifecycle Rules "
                    "for reliable cleanup that works even when bot is offline."
                )
    
    # Run initial cleanup and start background cleanup task
    should_run_cleanup = settings.s3.auto_cleanup and not (
        not settings.s3.use_local and settings.s3.use_lifecycle_policy
    )
    
    if should_run_cleanup:
        await run_initial_cleanup()
        _cleanup_task = asyncio.create_task(cleanup_storage_task())
        logger.info("🗑️ Background cleanup task started")
    
    # Start trace cleanup task
    if settings.observability.tracing_enabled:
        _trace_cleanup_task = asyncio.create_task(trace_cleanup_task())
        logger.info("🔍 Background trace cleanup task started")


async def on_shutdown(bot: Bot) -> None:
    """Callback for bot shutdown."""
    global _cleanup_task, _trace_cleanup_task
    logger = logging.getLogger(__name__)
    logger.info("Bot shutting down...")
    
    # Cancel storage cleanup task
    if _cleanup_task and not _cleanup_task.done():
        _cleanup_task.cancel()
        try:
            await _cleanup_task
        except asyncio.CancelledError:
            pass
        logger.info("🗑️ Storage cleanup task stopped")
    
    # Cancel trace cleanup task
    if _trace_cleanup_task and not _trace_cleanup_task.done():
        _trace_cleanup_task.cancel()
        try:
            await _trace_cleanup_task
        except asyncio.CancelledError:
            pass
        logger.info("🔍 Trace cleanup task stopped")
    
    # Flush Sentry events before shutdown
    try:
        import sentry_sdk
        sentry_sdk.flush(timeout=2.0)
        logger.info("🛡️ Sentry events flushed")
    except ImportError:
        pass
    except Exception as e:
        logger.debug(f"Sentry flush error: {e}")
    
    # Close bot session
    await bot.session.close()


async def main() -> None:
    """Main entry point."""
    setup_logging()
    logger = logging.getLogger(__name__)
    
    logger.info("=" * 50)
    logger.info("Nano Banan Pro - Starting...")
    logger.info(f"Environment: {settings.environment.name}")
    logger.info("=" * 50)
    
    # Validate production configuration
    config_warnings = settings.validate_production_config()
    critical_errors = []
    for warning in config_warnings:
        if warning.startswith("CRITICAL"):
            logger.error(f"🚨 {warning}")
            critical_errors.append(warning)
        else:
            logger.warning(f"⚠️ {warning}")
    
    # In production, critical errors must stop startup
    if critical_errors and settings.environment.is_production:
        raise RuntimeError(
            f"Cannot start in production: {len(critical_errors)} critical error(s). "
            "Fix configuration or set ENVIRONMENT=development to bypass."
        )
    
    # Create bot and dispatcher
    bot = create_bot()
    dp = await create_dispatcher()
    
    # Register startup/shutdown callbacks
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    
    try:
        # Start polling
        logger.info("Starting polling...")
        await dp.start_polling(
            bot,
            allowed_updates=[
                "message",
                "callback_query",
                "pre_checkout_query",
            ],
        )
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Bot stopped by user")
    except Exception as e:
        logging.error(f"Bot crashed: {e}")
        raise

