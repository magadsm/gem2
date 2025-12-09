"""
Aiogram middleware for automatic observability.

Provides:
- Automatic tracing for all handlers
- Sentry context propagation
- Request/response timing
- Error capture with full context
"""

import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery, Update, TelegramObject

from services.tracing import (
    tracing,
    trace_context,
    SpanKind,
    SpanStatus,
    TraceContext,
)
from services.sentry import (
    set_user_context,
    set_order_context,
    clear_context,
    add_breadcrumb,
    capture_exception,
    is_enabled as sentry_enabled,
)
from services.metrics import metrics

logger = logging.getLogger(__name__)


class ObservabilityMiddleware(BaseMiddleware):
    """
    Middleware that automatically adds tracing and metrics to all handlers.
    
    Features:
    - Creates trace context for each request
    - Propagates user context to Sentry
    - Records timing metrics
    - Captures errors with full context
    """
    
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        """Process update with observability instrumentation."""
        start_time = time.time()
        
        # Extract user info
        user_id: Optional[int] = None
        username: Optional[str] = None
        chat_id: Optional[int] = None
        handler_name = "unknown"
        
        if isinstance(event, Message):
            user_id = event.from_user.id if event.from_user else None
            username = event.from_user.username if event.from_user else None
            chat_id = event.chat.id
            handler_name = self._get_message_handler_name(event)
        elif isinstance(event, CallbackQuery):
            user_id = event.from_user.id if event.from_user else None
            username = event.from_user.username if event.from_user else None
            chat_id = event.message.chat.id if event.message else None
            handler_name = f"callback:{event.data[:20] if event.data else 'unknown'}"
        
        # Get order_id from FSM state if available
        order_id: Optional[str] = None
        state = data.get("state")
        if state:
            try:
                state_data = await state.get_data()
                order_id = state_data.get("order_id")
            except Exception:
                pass
        
        # Set Sentry user context
        if sentry_enabled() and user_id:
            set_user_context(user_id, username)
            if order_id:
                set_order_context(order_id)
        
        # Add breadcrumb
        add_breadcrumb(
            message=f"Handler: {handler_name}",
            category="handler",
            level="info",
            data={
                "user_id": user_id,
                "chat_id": chat_id,
                "handler": handler_name,
            },
        )
        
        # Start span for this handler
        span = tracing.start_span(
            f"handler:{handler_name}",
            SpanKind.USER_ACTION,
            user_id=user_id,
            chat_id=chat_id,
            order_id=order_id,
        )
        
        # Inject trace context into handler data
        trace = tracing.get_trace()
        if trace:
            data["trace_context"] = trace
            data["trace_id"] = trace.trace_id
        
        try:
            # Execute handler
            result = await handler(event, data)
            
            # Record success
            duration_ms = (time.time() - start_time) * 1000
            tracing.finish_span(SpanStatus.OK)
            
            # Record metrics
            metrics.record_handler_execution(handler_name, duration_ms, success=True)
            
            return result
            
        except Exception as e:
            # Record error
            duration_ms = (time.time() - start_time) * 1000
            tracing.finish_span(SpanStatus.ERROR, str(e))
            
            # Capture in Sentry
            capture_exception(
                e,
                handler=handler_name,
                user_id=user_id,
                order_id=order_id,
            )
            
            # Record metrics
            metrics.record_handler_execution(handler_name, duration_ms, success=False)
            metrics.record_error(type(e).__name__, handler_name)
            
            # Log with trace context
            logger.error(
                f"Handler {handler_name} failed: {e}",
                extra={
                    "trace_data": {
                        "handler": handler_name,
                        "user_id": user_id,
                        "order_id": order_id,
                        "trace_id": trace.trace_id if trace else None,
                        "error": str(e),
                    }
                },
            )
            
            raise
            
        finally:
            # Clear Sentry context
            if sentry_enabled():
                clear_context()
    
    def _get_message_handler_name(self, message: Message) -> str:
        """Extract handler name from message type."""
        if message.text:
            if message.text.startswith("/"):
                # Command
                cmd = message.text.split()[0].split("@")[0]
                return f"cmd:{cmd}"
            return "message:text"
        elif message.photo:
            return "message:photo"
        elif message.document:
            return "message:document"
        elif message.successful_payment:
            return "message:payment"
        else:
            return "message:other"


class ErrorHandlerMiddleware(BaseMiddleware):
    """
    Middleware for centralized error handling and reporting.
    
    Catches unhandled exceptions and:
    - Reports to Sentry with full context
    - Notifies admins for critical errors
    - Logs structured error data
    """
    
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        """Wrap handler with error handling."""
        try:
            return await handler(event, data)
        except Exception as e:
            # Get context from data
            trace_context = data.get("trace_context")
            user_id = None
            
            if isinstance(event, Message):
                user_id = event.from_user.id if event.from_user else None
            elif isinstance(event, CallbackQuery):
                user_id = event.from_user.id if event.from_user else None
            
            # Log error
            logger.error(
                f"Unhandled error: {e}",
                exc_info=True,
                extra={
                    "trace_data": {
                        "trace_id": trace_context.trace_id if trace_context else None,
                        "order_id": trace_context.order_id if trace_context else None,
                        "user_id": user_id,
                        "error_type": type(e).__name__,
                        "error_message": str(e),
                    }
                },
            )
            
            # Check if this is a critical error that needs admin notification
            if self._is_critical_error(e):
                await self._notify_admins_critical(e, user_id, trace_context)
            
            # Re-raise to let aiogram handle it
            raise
    
    def _is_critical_error(self, error: Exception) -> bool:
        """Check if error is critical and needs immediate attention."""
        critical_types = (
            "DatabaseError",
            "ConnectionError",
            "PaymentError",
            "QuotaExceededError",
        )
        return type(error).__name__ in critical_types
    
    async def _notify_admins_critical(
        self,
        error: Exception,
        user_id: Optional[int],
        trace: Optional[TraceContext],
    ) -> None:
        """Send critical error notification to admins."""
        try:
            from services.notifications import Alert, AlertLevel, AlertCategory, send_alert
            
            alert = Alert(
                level=AlertLevel.CRITICAL,
                category=AlertCategory.SYSTEM,
                title="Critical Error",
                message=f"Критическая ошибка в боте: {type(error).__name__}",
                error=error,
                user_id=user_id,
                order_id=trace.order_id if trace else None,
                trace_id=trace.trace_id if trace else None,
            )
            
            await send_alert(alert)
        except Exception as notify_err:
            logger.error(f"Failed to send critical error notification: {notify_err}")


# ==================== Factory Functions ====================

def get_observability_middleware() -> ObservabilityMiddleware:
    """Get observability middleware instance."""
    return ObservabilityMiddleware()


def get_error_handler_middleware() -> ErrorHandlerMiddleware:
    """Get error handler middleware instance."""
    return ErrorHandlerMiddleware()

