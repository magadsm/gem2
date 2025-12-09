"""
Tracing and observability service for Nano Banan Pro.
Provides structured logging, distributed tracing, and context propagation.

Features:
- Order-based tracing with unique trace IDs
- Structured JSON logging for log aggregation
- Context propagation across async operations
- Integration with Sentry for error tracking
- Performance metrics collection
"""

import asyncio
import functools
import json
import logging
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Optional, TypeVar, ParamSpec

logger = logging.getLogger(__name__)

# Context variables for distributed tracing
_trace_context: ContextVar[Optional["TraceContext"]] = ContextVar("trace_context", default=None)

P = ParamSpec("P")
R = TypeVar("R")


class SpanStatus(str, Enum):
    """Status of a tracing span."""
    OK = "ok"
    ERROR = "error"
    CANCELLED = "cancelled"
    IN_PROGRESS = "in_progress"


class SpanKind(str, Enum):
    """Kind of operation being traced."""
    GENERATION = "generation"
    PAYMENT = "payment"
    UPLOAD = "upload"
    STORAGE = "storage"
    DATABASE = "database"
    AI_REQUEST = "ai_request"
    NOTIFICATION = "notification"
    USER_ACTION = "user_action"
    SYSTEM = "system"


@dataclass
class SpanContext:
    """Context for a single span/operation."""
    
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    name: str = ""
    kind: SpanKind = SpanKind.SYSTEM
    status: SpanStatus = SpanStatus.IN_PROGRESS
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    duration_ms: Optional[float] = None
    attributes: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    parent_span_id: Optional[str] = None
    
    def finish(self, status: SpanStatus = SpanStatus.OK, error: Optional[str] = None) -> None:
        """Mark span as finished."""
        self.end_time = time.time()
        self.duration_ms = (self.end_time - self.start_time) * 1000
        self.status = status
        self.error = error
    
    def set_attribute(self, key: str, value: Any) -> None:
        """Add attribute to span."""
        self.attributes[key] = value
    
    def to_dict(self) -> dict:
        """Convert to dictionary for logging."""
        return {
            "span_id": self.span_id,
            "name": self.name,
            "kind": self.kind.value,
            "status": self.status.value,
            "start_time": datetime.fromtimestamp(self.start_time).isoformat(),
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
            "error": self.error,
            "parent_span_id": self.parent_span_id,
        }


@dataclass
class TraceContext:
    """
    Distributed trace context that propagates across operations.
    Groups all operations for a single order/request.
    """
    
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    order_id: Optional[str] = None
    user_id: Optional[int] = None
    session_id: Optional[str] = None
    marketplace: Optional[str] = None
    package: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    spans: list[SpanContext] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    _current_span: Optional[SpanContext] = field(default=None, repr=False)
    
    def start_span(
        self,
        name: str,
        kind: SpanKind = SpanKind.SYSTEM,
        **attributes: Any,
    ) -> SpanContext:
        """Create and start a new span."""
        span = SpanContext(
            name=name,
            kind=kind,
            attributes=attributes,
            parent_span_id=self._current_span.span_id if self._current_span else None,
        )
        self.spans.append(span)
        self._current_span = span
        return span
    
    def finish_span(
        self,
        status: SpanStatus = SpanStatus.OK,
        error: Optional[str] = None,
    ) -> None:
        """Finish the current span."""
        if self._current_span:
            self._current_span.finish(status, error)
            # Find parent span
            if self._current_span.parent_span_id:
                for span in reversed(self.spans):
                    if span.span_id == self._current_span.parent_span_id:
                        self._current_span = span
                        break
            else:
                self._current_span = None
    
    def set_attribute(self, key: str, value: Any) -> None:
        """Set trace-level attribute."""
        self.attributes[key] = value
    
    def to_dict(self) -> dict:
        """Convert to dictionary for logging."""
        return {
            "trace_id": self.trace_id,
            "order_id": self.order_id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "marketplace": self.marketplace,
            "package": self.package,
            "created_at": self.created_at,
            "spans": [s.to_dict() for s in self.spans],
            "attributes": self.attributes,
        }
    
    def get_summary(self) -> dict:
        """Get summary without full span details."""
        return {
            "trace_id": self.trace_id,
            "order_id": self.order_id,
            "user_id": self.user_id,
            "marketplace": self.marketplace,
            "span_count": len(self.spans),
            "has_errors": any(s.status == SpanStatus.ERROR for s in self.spans),
            "total_duration_ms": sum(s.duration_ms or 0 for s in self.spans),
        }


class TracingService:
    """
    Service for distributed tracing and observability.
    
    Provides:
    - Trace context management
    - Structured logging
    - Error tracking integration
    - Performance metrics
    """
    
    _instance: Optional["TracingService"] = None
    
    def __new__(cls) -> "TracingService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        if self._initialized:
            return
        
        self._traces: dict[str, TraceContext] = {}
        self._order_traces: dict[str, str] = {}  # order_id -> trace_id mapping
        self._sentry_enabled = False
        self._initialized = True
        
        logger.info("✅ TracingService initialized")
    
    def enable_sentry(self) -> None:
        """Mark Sentry as enabled for enhanced error tracking."""
        self._sentry_enabled = True
    
    # ==================== Context Management ====================
    
    def create_trace(
        self,
        order_id: Optional[str] = None,
        user_id: Optional[int] = None,
        marketplace: Optional[str] = None,
        package: Optional[str] = None,
        **attributes: Any,
    ) -> TraceContext:
        """
        Create a new trace context.
        
        Args:
            order_id: Order identifier for grouping
            user_id: Telegram user ID
            marketplace: Target marketplace
            package: Selected package
            **attributes: Additional trace attributes
            
        Returns:
            New TraceContext
        """
        ctx = TraceContext(
            order_id=order_id,
            user_id=user_id,
            marketplace=marketplace,
            package=package,
            attributes=attributes,
        )
        
        self._traces[ctx.trace_id] = ctx
        if order_id:
            self._order_traces[order_id] = ctx.trace_id
        
        # Set as current context
        _trace_context.set(ctx)
        
        self._log_trace_event("trace_started", ctx)
        return ctx
    
    def get_trace(self, trace_id: Optional[str] = None) -> Optional[TraceContext]:
        """Get trace by ID or current context."""
        if trace_id:
            return self._traces.get(trace_id)
        return _trace_context.get()
    
    def get_trace_by_order(self, order_id: str) -> Optional[TraceContext]:
        """Get trace by order ID."""
        trace_id = self._order_traces.get(order_id)
        if trace_id:
            return self._traces.get(trace_id)
        return None
    
    def set_current_trace(self, ctx: TraceContext) -> None:
        """Set current trace context."""
        _trace_context.set(ctx)
    
    def clear_current_trace(self) -> None:
        """Clear current trace context."""
        _trace_context.set(None)
    
    # ==================== Span Operations ====================
    
    def start_span(
        self,
        name: str,
        kind: SpanKind = SpanKind.SYSTEM,
        trace: Optional[TraceContext] = None,
        **attributes: Any,
    ) -> SpanContext:
        """
        Start a new span in the current or specified trace.
        
        Args:
            name: Span name (e.g., "generate_image", "upload_photo")
            kind: Type of operation
            trace: Specific trace context (uses current if None)
            **attributes: Span attributes
            
        Returns:
            New SpanContext
        """
        ctx = trace or _trace_context.get()
        if not ctx:
            ctx = self.create_trace()
        
        span = ctx.start_span(name, kind, **attributes)
        
        # Log span start
        self._log_span_event("span_started", ctx, span)
        
        # Set Sentry breadcrumb if enabled
        if self._sentry_enabled:
            self._add_sentry_breadcrumb(name, kind, attributes)
        
        return span
    
    def finish_span(
        self,
        status: SpanStatus = SpanStatus.OK,
        error: Optional[str] = None,
        trace: Optional[TraceContext] = None,
    ) -> None:
        """Finish current span."""
        ctx = trace or _trace_context.get()
        if ctx and ctx._current_span:
            span = ctx._current_span
            ctx.finish_span(status, error)
            self._log_span_event("span_finished", ctx, span)
    
    # ==================== Error Recording ====================
    
    def record_error(
        self,
        error: Exception,
        operation: str,
        trace: Optional[TraceContext] = None,
        **context: Any,
    ) -> None:
        """
        Record an error with full context.
        
        Args:
            error: The exception
            operation: Operation that failed
            trace: Trace context
            **context: Additional context
        """
        ctx = trace or _trace_context.get()
        
        # Finish current span with error
        if ctx and ctx._current_span:
            ctx.finish_span(SpanStatus.ERROR, str(error))
        
        # Build error context
        error_data = {
            "error_type": type(error).__name__,
            "error_message": str(error),
            "operation": operation,
            "timestamp": datetime.now().isoformat(),
            **context,
        }
        
        if ctx:
            error_data.update({
                "trace_id": ctx.trace_id,
                "order_id": ctx.order_id,
                "user_id": ctx.user_id,
            })
        
        # Log structured error
        logger.error(
            f"Error in {operation}: {error}",
            extra={"trace_data": error_data},
        )
        
        # Report to Sentry if enabled
        if self._sentry_enabled:
            self._report_to_sentry(error, error_data)
    
    # ==================== Logging Helpers ====================
    
    def _log_trace_event(self, event: str, ctx: TraceContext) -> None:
        """Log trace-level event."""
        log_data = {
            "event": event,
            "trace_id": ctx.trace_id,
            "order_id": ctx.order_id,
            "user_id": ctx.user_id,
            "timestamp": datetime.now().isoformat(),
        }
        logger.info(
            f"[TRACE] {event} | trace={ctx.trace_id[:8]} order={ctx.order_id}",
            extra={"trace_data": log_data},
        )
    
    def _log_span_event(
        self,
        event: str,
        ctx: TraceContext,
        span: SpanContext,
    ) -> None:
        """Log span-level event."""
        log_data = {
            "event": event,
            "trace_id": ctx.trace_id,
            "order_id": ctx.order_id,
            "user_id": ctx.user_id,
            "span": span.to_dict(),
        }
        
        duration_str = f" ({span.duration_ms:.0f}ms)" if span.duration_ms else ""
        status_str = f" [{span.status.value}]" if event == "span_finished" else ""
        
        logger.info(
            f"[SPAN] {span.name}{status_str}{duration_str} | "
            f"trace={ctx.trace_id[:8]} order={ctx.order_id}",
            extra={"trace_data": log_data},
        )
    
    def _add_sentry_breadcrumb(
        self,
        name: str,
        kind: SpanKind,
        data: dict,
    ) -> None:
        """Add Sentry breadcrumb."""
        try:
            import sentry_sdk
            sentry_sdk.add_breadcrumb(
                category=kind.value,
                message=name,
                data=data,
                level="info",
            )
        except ImportError:
            pass
        except Exception as e:
            logger.debug(f"Failed to add Sentry breadcrumb: {e}")
    
    def _report_to_sentry(self, error: Exception, context: dict) -> None:
        """Report error to Sentry."""
        try:
            import sentry_sdk
            with sentry_sdk.push_scope() as scope:
                scope.set_extra("trace_context", context)
                if context.get("order_id"):
                    scope.set_tag("order_id", context["order_id"])
                if context.get("user_id"):
                    scope.set_user({"id": str(context["user_id"])})
                sentry_sdk.capture_exception(error)
        except ImportError:
            pass
        except Exception as e:
            logger.debug(f"Failed to report to Sentry: {e}")
    
    # ==================== Cleanup ====================
    
    def cleanup_trace(self, trace_id: str) -> None:
        """Remove completed trace from memory."""
        if trace_id in self._traces:
            ctx = self._traces[trace_id]
            if ctx.order_id and ctx.order_id in self._order_traces:
                del self._order_traces[ctx.order_id]
            del self._traces[trace_id]
    
    def cleanup_old_traces(self, max_age_seconds: int = 3600) -> int:
        """Remove traces older than max_age_seconds."""
        now = datetime.now()
        to_remove = []
        
        for trace_id, ctx in self._traces.items():
            created = datetime.fromisoformat(ctx.created_at)
            if (now - created).total_seconds() > max_age_seconds:
                to_remove.append(trace_id)
        
        for trace_id in to_remove:
            self.cleanup_trace(trace_id)
        
        return len(to_remove)


# ==================== Singleton Instance ====================

tracing = TracingService()


# ==================== Decorators ====================

def traced(
    name: Optional[str] = None,
    kind: SpanKind = SpanKind.SYSTEM,
    capture_args: bool = False,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """
    Decorator for automatic span creation.
    
    Usage:
        @traced("process_payment", SpanKind.PAYMENT)
        async def process_payment(order_id: str, amount: int):
            ...
    """
    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        span_name = name or func.__name__
        
        @functools.wraps(func)
        async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            attrs = {}
            if capture_args:
                attrs["args"] = str(args)[:200]
                attrs["kwargs"] = str(kwargs)[:200]
            
            span = tracing.start_span(span_name, kind, **attrs)
            try:
                result = await func(*args, **kwargs)
                tracing.finish_span(SpanStatus.OK)
                return result
            except Exception as e:
                tracing.finish_span(SpanStatus.ERROR, str(e))
                raise
        
        @functools.wraps(func)
        def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            attrs = {}
            if capture_args:
                attrs["args"] = str(args)[:200]
                attrs["kwargs"] = str(kwargs)[:200]
            
            span = tracing.start_span(span_name, kind, **attrs)
            try:
                result = func(*args, **kwargs)
                tracing.finish_span(SpanStatus.OK)
                return result
            except Exception as e:
                tracing.finish_span(SpanStatus.ERROR, str(e))
                raise
        
        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        return sync_wrapper
    
    return decorator


# ==================== Context Manager ====================

class trace_context:
    """
    Context manager for trace operations.
    
    Usage:
        async with trace_context(order_id="123", user_id=456) as ctx:
            # All operations here are traced
            await process_order()
    """
    
    def __init__(
        self,
        order_id: Optional[str] = None,
        user_id: Optional[int] = None,
        marketplace: Optional[str] = None,
        package: Optional[str] = None,
        **attributes: Any,
    ):
        self.order_id = order_id
        self.user_id = user_id
        self.marketplace = marketplace
        self.package = package
        self.attributes = attributes
        self._ctx: Optional[TraceContext] = None
        self._token = None
    
    async def __aenter__(self) -> TraceContext:
        self._ctx = tracing.create_trace(
            order_id=self.order_id,
            user_id=self.user_id,
            marketplace=self.marketplace,
            package=self.package,
            **self.attributes,
        )
        return self._ctx
    
    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_val and self._ctx:
            tracing.record_error(exc_val, "trace_context", self._ctx)
        
        if self._ctx:
            # Log trace summary on completion
            logger.info(
                f"[TRACE] completed | {json.dumps(self._ctx.get_summary())}",
            )
        
        tracing.clear_current_trace()
        return False  # Don't suppress exceptions
    
    def __enter__(self) -> TraceContext:
        self._ctx = tracing.create_trace(
            order_id=self.order_id,
            user_id=self.user_id,
            marketplace=self.marketplace,
            package=self.package,
            **self.attributes,
        )
        return self._ctx
    
    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_val and self._ctx:
            tracing.record_error(exc_val, "trace_context", self._ctx)
        
        tracing.clear_current_trace()
        return False


# ==================== Convenience Functions ====================

def get_current_trace() -> Optional[TraceContext]:
    """Get current trace context."""
    return tracing.get_trace()


def get_current_order_id() -> Optional[str]:
    """Get current order ID from trace context."""
    ctx = tracing.get_trace()
    return ctx.order_id if ctx else None


def log_with_trace(
    level: str,
    message: str,
    **extra: Any,
) -> None:
    """
    Log message with trace context automatically attached.
    
    Args:
        level: Log level (debug, info, warning, error)
        message: Log message
        **extra: Additional data to log
    """
    ctx = tracing.get_trace()
    
    log_data = {
        "message": message,
        **extra,
    }
    
    if ctx:
        log_data["trace_id"] = ctx.trace_id
        log_data["order_id"] = ctx.order_id
        log_data["user_id"] = ctx.user_id
    
    log_func = getattr(logger, level, logger.info)
    
    # Format message with context
    ctx_str = ""
    if ctx:
        ctx_str = f" [order={ctx.order_id} user={ctx.user_id}]"
    
    log_func(f"{message}{ctx_str}", extra={"trace_data": log_data})

