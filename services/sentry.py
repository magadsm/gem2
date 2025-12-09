"""
Sentry integration for centralized error tracking in Nano Banan Pro.

Features:
- Automatic error capture with context
- Performance monitoring
- User tracking
- Custom tags and breadcrumbs
- Environment-aware configuration
"""

import logging
from typing import Any, Callable, Optional
from functools import wraps

from config import settings

logger = logging.getLogger(__name__)

# Sentry SDK availability flag
SENTRY_AVAILABLE = False
sentry_sdk = None

try:
    import sentry_sdk as _sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.aiohttp import AioHttpIntegration
    
    sentry_sdk = _sentry_sdk
    SENTRY_AVAILABLE = True
except ImportError:
    logger.debug("sentry-sdk not installed, Sentry integration disabled")


class SentryConfig:
    """Sentry configuration from environment."""
    
    def __init__(self):
        import os
        self.dsn = os.getenv("SENTRY_DSN", "")
        self.environment = os.getenv("SENTRY_ENVIRONMENT", "development")
        self.release = os.getenv("SENTRY_RELEASE", "nano-banan-pro@1.0.0")
        self.traces_sample_rate = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1"))
        self.profiles_sample_rate = float(os.getenv("SENTRY_PROFILES_SAMPLE_RATE", "0.1"))
        self.debug = os.getenv("SENTRY_DEBUG", "").lower() == "true"
        self.send_default_pii = os.getenv("SENTRY_SEND_PII", "").lower() == "true"


_sentry_config = SentryConfig()
_initialized = False


def init_sentry() -> bool:
    """
    Initialize Sentry SDK with configuration.
    
    Returns:
        True if Sentry was initialized, False otherwise
    """
    global _initialized
    
    if _initialized:
        return True
    
    if not SENTRY_AVAILABLE:
        logger.warning("⚠️ Sentry SDK not available. Install with: pip install sentry-sdk")
        return False
    
    if not _sentry_config.dsn:
        logger.info("ℹ️ SENTRY_DSN not configured, Sentry disabled")
        return False
    
    try:
        # Configure logging integration
        logging_integration = LoggingIntegration(
            level=logging.INFO,        # Capture INFO and above as breadcrumbs
            event_level=logging.ERROR  # Send ERROR and above as events
        )
        
        # Initialize Sentry
        sentry_sdk.init(
            dsn=_sentry_config.dsn,
            environment=_sentry_config.environment,
            release=_sentry_config.release,
            traces_sample_rate=_sentry_config.traces_sample_rate,
            profiles_sample_rate=_sentry_config.profiles_sample_rate,
            debug=_sentry_config.debug,
            send_default_pii=_sentry_config.send_default_pii,
            integrations=[
                logging_integration,
                AioHttpIntegration(),
            ],
            # Filter out sensitive data
            before_send=_before_send,
            before_breadcrumb=_before_breadcrumb,
        )
        
        _initialized = True
        
        logger.info(
            f"✅ Sentry initialized | env={_sentry_config.environment} "
            f"traces={_sentry_config.traces_sample_rate}"
        )
        
        # Enable tracing service integration
        try:
            from services.tracing import tracing
            tracing.enable_sentry()
        except ImportError:
            pass
        
        return True
        
    except Exception as e:
        logger.error(f"❌ Failed to initialize Sentry: {e}")
        return False


def _before_send(event: dict, hint: dict) -> Optional[dict]:
    """
    Filter/modify events before sending to Sentry.
    
    - Removes sensitive data
    - Adds custom context
    """
    # Remove sensitive headers if present
    if "request" in event:
        headers = event["request"].get("headers", {})
        sensitive_keys = ["authorization", "x-api-key", "cookie", "x-token"]
        for key in sensitive_keys:
            headers.pop(key, None)
            headers.pop(key.upper(), None)
    
    # Add bot context
    event.setdefault("tags", {})
    event["tags"]["bot_name"] = "nano_banan_pro"
    
    return event


def _before_breadcrumb(breadcrumb: dict, hint: dict) -> Optional[dict]:
    """Filter breadcrumbs before adding."""
    # Skip noisy breadcrumbs
    if breadcrumb.get("category") == "httpx":
        url = breadcrumb.get("data", {}).get("url", "")
        # Skip Telegram polling requests
        if "api.telegram.org" in url and "getUpdates" in url:
            return None
    
    return breadcrumb


# ==================== Context Management ====================

def set_user_context(
    user_id: int,
    username: Optional[str] = None,
    **extra: Any,
) -> None:
    """
    Set Sentry user context for current request.
    
    Args:
        user_id: Telegram user ID
        username: Telegram username
        **extra: Additional user data
    """
    if not _initialized or not sentry_sdk:
        return
    
    sentry_sdk.set_user({
        "id": str(user_id),
        "username": username,
        **extra,
    })


def set_order_context(
    order_id: str,
    marketplace: Optional[str] = None,
    package: Optional[str] = None,
    **extra: Any,
) -> None:
    """
    Set order context as Sentry tags.
    
    Args:
        order_id: Order identifier
        marketplace: Target marketplace
        package: Selected package
        **extra: Additional context
    """
    if not _initialized or not sentry_sdk:
        return
    
    sentry_sdk.set_tag("order_id", order_id)
    if marketplace:
        sentry_sdk.set_tag("marketplace", marketplace)
    if package:
        sentry_sdk.set_tag("package", package)
    
    for key, value in extra.items():
        sentry_sdk.set_tag(key, str(value))


def clear_context() -> None:
    """Clear all Sentry context."""
    if not _initialized or not sentry_sdk:
        return
    
    sentry_sdk.set_user(None)
    with sentry_sdk.configure_scope() as scope:
        scope.clear()


# ==================== Error Capture ====================

def capture_exception(
    error: Exception,
    **context: Any,
) -> Optional[str]:
    """
    Capture exception with additional context.
    
    Args:
        error: Exception to capture
        **context: Additional context data
        
    Returns:
        Sentry event ID if captured, None otherwise
    """
    if not _initialized or not sentry_sdk:
        return None
    
    with sentry_sdk.push_scope() as scope:
        for key, value in context.items():
            scope.set_extra(key, value)
        
        event_id = sentry_sdk.capture_exception(error)
        
        if event_id:
            logger.debug(f"Sentry event captured: {event_id}")
        
        return event_id


def capture_message(
    message: str,
    level: str = "info",
    **context: Any,
) -> Optional[str]:
    """
    Capture message/alert with context.
    
    Args:
        message: Message to capture
        level: Severity level (debug, info, warning, error, fatal)
        **context: Additional context data
        
    Returns:
        Sentry event ID if captured, None otherwise
    """
    if not _initialized or not sentry_sdk:
        return None
    
    with sentry_sdk.push_scope() as scope:
        for key, value in context.items():
            scope.set_extra(key, value)
        
        event_id = sentry_sdk.capture_message(message, level=level)
        return event_id


# ==================== Breadcrumbs ====================

def add_breadcrumb(
    message: str,
    category: str = "custom",
    level: str = "info",
    data: Optional[dict] = None,
) -> None:
    """
    Add breadcrumb for debugging.
    
    Args:
        message: Breadcrumb message
        category: Category (e.g., "generation", "payment")
        level: Severity level
        data: Additional data
    """
    if not _initialized or not sentry_sdk:
        return
    
    sentry_sdk.add_breadcrumb(
        message=message,
        category=category,
        level=level,
        data=data or {},
    )


# ==================== Performance Monitoring ====================

def start_transaction(
    name: str,
    op: str = "task",
    **kwargs: Any,
):
    """
    Start a Sentry transaction for performance monitoring.
    
    Args:
        name: Transaction name
        op: Operation type
        **kwargs: Additional transaction data
        
    Returns:
        Transaction context manager or None
    """
    if not _initialized or not sentry_sdk:
        return _DummyTransaction()
    
    return sentry_sdk.start_transaction(name=name, op=op, **kwargs)


class _DummyTransaction:
    """Dummy transaction when Sentry is not available."""
    
    def __enter__(self):
        return self
    
    def __exit__(self, *args):
        pass
    
    def set_tag(self, *args, **kwargs):
        pass
    
    def set_data(self, *args, **kwargs):
        pass
    
    def finish(self, *args, **kwargs):
        pass
    
    def start_child(self, *args, **kwargs):
        return self


class TracedTransaction:
    """
    Context manager that creates both Sentry transaction and tracing span.
    Integrates distributed tracing with Sentry performance monitoring.
    
    Usage:
        async with TracedTransaction(
            "process_order",
            op="generation",
            order_id="123",
            user_id=456,
        ) as txn:
            await do_work()
    """
    
    def __init__(
        self,
        name: str,
        op: str = "task",
        order_id: Optional[str] = None,
        user_id: Optional[int] = None,
        marketplace: Optional[str] = None,
        **kwargs: Any,
    ):
        self.name = name
        self.op = op
        self.order_id = order_id
        self.user_id = user_id
        self.marketplace = marketplace
        self.kwargs = kwargs
        self._transaction = None
        self._trace_ctx = None
    
    async def __aenter__(self):
        # Start Sentry transaction
        if _initialized and sentry_sdk:
            self._transaction = sentry_sdk.start_transaction(
                name=self.name,
                op=self.op,
                **self.kwargs,
            )
            self._transaction.__enter__()
            
            # Set context
            if self.order_id:
                self._transaction.set_tag("order_id", self.order_id)
            if self.user_id:
                self._transaction.set_tag("user_id", str(self.user_id))
                sentry_sdk.set_user({"id": str(self.user_id)})
            if self.marketplace:
                self._transaction.set_tag("marketplace", self.marketplace)
        
        # Start tracing context
        try:
            from services.tracing import trace_context
            self._trace_ctx = trace_context(
                order_id=self.order_id,
                user_id=self.user_id,
                marketplace=self.marketplace,
            )
            await self._trace_ctx.__aenter__()
        except ImportError:
            pass
        
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        # Finish tracing context
        if self._trace_ctx:
            await self._trace_ctx.__aexit__(exc_type, exc_val, exc_tb)
        
        # Finish Sentry transaction
        if self._transaction:
            if exc_val:
                self._transaction.set_status("internal_error")
            else:
                self._transaction.set_status("ok")
            self._transaction.__exit__(exc_type, exc_val, exc_tb)
        
        return False
    
    def start_span(self, name: str, op: str = "task") -> Any:
        """Start a child span within this transaction."""
        if self._transaction:
            return self._transaction.start_child(op=op, description=name)
        return _DummyTransaction()
    
    def set_data(self, key: str, value: Any) -> None:
        """Set transaction data."""
        if self._transaction:
            self._transaction.set_data(key, value)


def traced_transaction(
    name: str,
    op: str = "task",
    order_id: Optional[str] = None,
    user_id: Optional[int] = None,
    marketplace: Optional[str] = None,
    **kwargs: Any,
) -> TracedTransaction:
    """
    Create a traced transaction context manager.
    
    Usage:
        async with traced_transaction("generate_images", order_id="123") as txn:
            await generate()
    """
    return TracedTransaction(
        name=name,
        op=op,
        order_id=order_id,
        user_id=user_id,
        marketplace=marketplace,
        **kwargs,
    )


# ==================== Decorators ====================

def capture_errors(func: Callable) -> Callable:
    """
    Decorator to automatically capture exceptions.
    
    Usage:
        @capture_errors
        async def process_order(order_id: str):
            ...
    """
    @wraps(func)
    async def async_wrapper(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            capture_exception(e, function=func.__name__)
            raise
    
    @wraps(func)
    def sync_wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            capture_exception(e, function=func.__name__)
            raise
    
    import asyncio
    if asyncio.iscoroutinefunction(func):
        return async_wrapper
    return sync_wrapper


# ==================== Alert Helpers ====================

def alert_quota_exceeded(
    model: str,
    retry_delay: float,
    user_id: Optional[int] = None,
) -> None:
    """Send quota exceeded alert to Sentry."""
    capture_message(
        f"API Quota Exceeded: {model}",
        level="warning",
        model=model,
        retry_delay=retry_delay,
        user_id=user_id,
    )


def alert_generation_failed(
    error: Exception,
    generation_type: str,
    user_id: Optional[int] = None,
    order_id: Optional[str] = None,
) -> None:
    """Send generation failure alert to Sentry."""
    capture_exception(
        error,
        generation_type=generation_type,
        user_id=user_id,
        order_id=order_id,
    )


def alert_payment_issue(
    issue: str,
    user_id: int,
    order_id: Optional[str] = None,
    amount: Optional[int] = None,
) -> None:
    """Send payment issue alert to Sentry."""
    capture_message(
        f"Payment Issue: {issue}",
        level="error",
        user_id=user_id,
        order_id=order_id,
        amount=amount,
    )


# ==================== Health Check ====================

def is_enabled() -> bool:
    """Check if Sentry is enabled and initialized."""
    return _initialized


def get_status() -> dict:
    """Get Sentry integration status."""
    return {
        "enabled": _initialized,
        "available": SENTRY_AVAILABLE,
        "dsn_configured": bool(_sentry_config.dsn),
        "environment": _sentry_config.environment,
        "release": _sentry_config.release,
    }

