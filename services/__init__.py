"""Services module for Nano Banan Pro."""

from services.validator import ImageValidator, ValidationResult
from services.image_processor import ImageProcessor
from services.ai_service import GeminiAIService
from services.storage import StorageService
from services.database import DatabaseService, database
from services.queue import GenerationQueueService, generation_queue, GenerationContext
from services.tracing import (
    TracingService,
    tracing,
    traced,
    trace_context,
    SpanKind,
    SpanStatus,
    get_current_trace,
    get_current_order_id,
    log_with_trace,
)
from services.notifications import (
    NotificationService,
    Alert,
    AlertLevel,
    AlertCategory,
    notify_admins,
    notify_quota_error,
    notify_generation_error,
    notify_payment_error,
    notify_system_error,
    send_alert,
)
from services.sentry import (
    init_sentry,
    capture_exception,
    capture_message,
    set_user_context,
    set_order_context,
    add_breadcrumb,
    traced_transaction,
    is_enabled as sentry_enabled,
    get_status as get_sentry_status,
)
from services.metrics import (
    MetricsService,
    metrics,
    record_handler_execution,
    record_generation,
    record_error,
    get_metrics_summary,
)
from services.health import (
    HealthService,
    health_service,
    check_health,
    get_health_status,
    get_health_message,
    HealthStatus,
)
from services.middleware import (
    ObservabilityMiddleware,
    ErrorHandlerMiddleware,
    get_observability_middleware,
    get_error_handler_middleware,
)

__all__ = [
    # Validation
    "ImageValidator",
    "ValidationResult",
    # Image Processing
    "ImageProcessor",
    # AI Service
    "GeminiAIService",
    # Storage
    "StorageService",
    # Database
    "DatabaseService",
    "database",
    # Queue
    "GenerationQueueService",
    "generation_queue",
    "GenerationContext",
    # Tracing
    "TracingService",
    "tracing",
    "traced",
    "trace_context",
    "SpanKind",
    "SpanStatus",
    "get_current_trace",
    "get_current_order_id",
    "log_with_trace",
    # Notifications
    "NotificationService",
    "Alert",
    "AlertLevel",
    "AlertCategory",
    "notify_admins",
    "notify_quota_error",
    "notify_generation_error",
    "notify_payment_error",
    "notify_system_error",
    "send_alert",
    # Sentry
    "init_sentry",
    "capture_exception",
    "capture_message",
    "set_user_context",
    "set_order_context",
    "add_breadcrumb",
    "traced_transaction",
    "sentry_enabled",
    "get_sentry_status",
    # Metrics
    "MetricsService",
    "metrics",
    "record_handler_execution",
    "record_generation",
    "record_error",
    "get_metrics_summary",
    # Health
    "HealthService",
    "health_service",
    "check_health",
    "get_health_status",
    "get_health_message",
    "HealthStatus",
    # Middleware
    "ObservabilityMiddleware",
    "ErrorHandlerMiddleware",
    "get_observability_middleware",
    "get_error_handler_middleware",
]

