"""
Notification service for sending alerts to admins.
Handles error notifications, quota alerts, and system messages.

Enhanced with:
- Structured alert data for observability
- Integration with Sentry for error tracking
- Order-based context propagation
- Alert deduplication and throttling
"""

import asyncio
import hashlib
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Optional

from aiogram import Bot

from config import settings

logger = logging.getLogger(__name__)


class AlertLevel(str, Enum):
    """Alert severity levels."""
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class AlertCategory(str, Enum):
    """Alert categories for routing and filtering."""
    QUOTA = "quota"
    GENERATION = "generation"
    PAYMENT = "payment"
    STORAGE = "storage"
    DATABASE = "database"
    SYSTEM = "system"
    USER = "user"


@dataclass
class Alert:
    """Structured alert data."""
    
    level: AlertLevel
    category: AlertCategory
    message: str
    title: Optional[str] = None
    order_id: Optional[str] = None
    user_id: Optional[int] = None
    trace_id: Optional[str] = None
    error: Optional[Exception] = None
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    dedupe_key: Optional[str] = None
    
    def to_dict(self) -> dict:
        """Convert to dictionary for logging/serialization."""
        return {
            "level": self.level.value,
            "category": self.category.value,
            "message": self.message,
            "title": self.title,
            "order_id": self.order_id,
            "user_id": self.user_id,
            "trace_id": self.trace_id,
            "error_type": type(self.error).__name__ if self.error else None,
            "error_message": str(self.error) if self.error else None,
            "details": self.details,
            "timestamp": self.timestamp.isoformat(),
        }
    
    def format_telegram_message(self) -> str:
        """Format alert for Telegram message."""
        # Emoji mapping
        emoji_map = {
            AlertLevel.DEBUG: "🔍",
            AlertLevel.INFO: "ℹ️",
            AlertLevel.WARNING: "⚠️",
            AlertLevel.ERROR: "🚨",
            AlertLevel.CRITICAL: "🔴",
        }
        emoji = emoji_map.get(self.level, "📢")
        
        # Category emoji
        category_emoji = {
            AlertCategory.QUOTA: "💳",
            AlertCategory.GENERATION: "🎨",
            AlertCategory.PAYMENT: "💰",
            AlertCategory.STORAGE: "📁",
            AlertCategory.DATABASE: "🗄️",
            AlertCategory.SYSTEM: "⚙️",
            AlertCategory.USER: "👤",
        }
        cat_emoji = category_emoji.get(self.category, "")
        
        # Build message
        parts = [
            f"{emoji} <b>{self.level.value.upper()}</b> {cat_emoji}",
        ]
        
        if self.title:
            parts.append(f"\n<b>{self.title}</b>")
        
        parts.append(f"\n\n{self.message}")
        
        # Add context
        context_parts = []
        if self.order_id:
            context_parts.append(f"<b>Order:</b> <code>{self.order_id}</code>")
        if self.user_id:
            context_parts.append(f"<b>User:</b> <code>{self.user_id}</code>")
        if self.trace_id:
            context_parts.append(f"<b>Trace:</b> <code>{self.trace_id[:12]}...</code>")
        
        if context_parts:
            parts.append("\n\n" + "\n".join(context_parts))
        
        # Add error details
        if self.error:
            error_str = str(self.error)
            if len(error_str) > 300:
                error_str = error_str[:300] + "..."
            parts.append(f"\n\n<b>Ошибка:</b>\n<code>{error_str}</code>")
        
        # Add extra details
        if self.details:
            detail_lines = []
            for key, value in self.details.items():
                detail_lines.append(f"• <b>{key}:</b> {value}")
            if detail_lines:
                parts.append("\n\n" + "\n".join(detail_lines))
        
        # Timestamp
        parts.append(f"\n\n<i>🕐 {self.timestamp.strftime('%Y-%m-%d %H:%M:%S')}</i>")
        
        return "".join(parts)


class NotificationService:
    """
    Service for sending notifications to admins.
    
    Features:
    - Multi-level alerting (debug → critical)
    - Alert deduplication with throttling
    - Structured data for log aggregation
    - Integration with Sentry
    - Order/trace context propagation
    """
    
    _instance: Optional["NotificationService"] = None
    _bot: Optional[Bot] = None
    
    # Throttling configuration: max alerts per dedupe_key per time window
    THROTTLE_WINDOW = timedelta(minutes=5)
    THROTTLE_MAX_ALERTS = 3
    
    def __new__(cls) -> "NotificationService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._alert_counts: dict[str, list[datetime]] = defaultdict(list)
        return cls._instance
    
    @classmethod
    def set_bot(cls, bot: Bot) -> None:
        """Set the bot instance for sending notifications."""
        cls._bot = bot
        logger.info("✅ NotificationService: Bot instance set")
    
    @classmethod
    def get_bot(cls) -> Optional[Bot]:
        """Get the bot instance."""
        return cls._bot
    
    @classmethod
    def _get_dedupe_key(cls, alert: Alert) -> str:
        """Generate deduplication key for alert."""
        if alert.dedupe_key:
            return alert.dedupe_key
        
        # Generate key from alert content
        key_parts = [
            alert.level.value,
            alert.category.value,
            alert.message[:100],
        ]
        key_string = "|".join(key_parts)
        return hashlib.md5(key_string.encode()).hexdigest()[:16]
    
    @classmethod
    def _should_throttle(cls, dedupe_key: str) -> bool:
        """Check if alert should be throttled."""
        now = datetime.now()
        window_start = now - cls.THROTTLE_WINDOW
        
        # Clean old entries
        cls._instance._alert_counts[dedupe_key] = [
            ts for ts in cls._instance._alert_counts[dedupe_key]
            if ts > window_start
        ]
        
        # Check count
        count = len(cls._instance._alert_counts[dedupe_key])
        if count >= cls.THROTTLE_MAX_ALERTS:
            return True
        
        # Record this alert
        cls._instance._alert_counts[dedupe_key].append(now)
        return False
    
    @classmethod
    async def send_alert(cls, alert: Alert) -> bool:
        """
        Send structured alert to admins.
        
        Args:
            alert: Alert object with all context
            
        Returns:
            True if alert was sent, False if throttled or failed
        """
        # Log structured data
        log_level = {
            AlertLevel.DEBUG: logging.DEBUG,
            AlertLevel.INFO: logging.INFO,
            AlertLevel.WARNING: logging.WARNING,
            AlertLevel.ERROR: logging.ERROR,
            AlertLevel.CRITICAL: logging.CRITICAL,
        }.get(alert.level, logging.INFO)
        
        logger.log(
            log_level,
            f"[ALERT] {alert.category.value}: {alert.message}",
            extra={"alert_data": alert.to_dict()},
        )
        
        # Report to Sentry for errors
        if alert.level in (AlertLevel.ERROR, AlertLevel.CRITICAL) and alert.error:
            try:
                from services.sentry import capture_exception
                capture_exception(
                    alert.error,
                    category=alert.category.value,
                    order_id=alert.order_id,
                    user_id=alert.user_id,
                )
            except ImportError:
                pass
            except Exception as e:
                logger.debug(f"Failed to report to Sentry: {e}")
        
        # Check throttling
        dedupe_key = cls._get_dedupe_key(alert)
        if cls._should_throttle(dedupe_key):
            logger.debug(f"Alert throttled: {dedupe_key}")
            return False
        
        # Send to Telegram
        if not cls._bot:
            logger.warning("NotificationService: Bot not set, cannot send notifications")
            return False
        
        admin_ids = settings.bot.admin_ids
        if not admin_ids:
            logger.warning("NotificationService: No admin IDs configured")
            return False
        
        # Format message
        message = alert.format_telegram_message()
        
        # Send to all admins
        success = False
        for admin_id in admin_ids:
            try:
                await cls._bot.send_message(
                    chat_id=admin_id,
                    text=message,
                    parse_mode="HTML",
                )
                success = True
            except Exception as e:
                logger.error(f"Failed to notify admin {admin_id}: {e}")
        
        return success
    
    # ==================== Legacy API (backward compatible) ====================
    
    @classmethod
    async def notify_admins(
        cls,
        message: str,
        error_type: str = "error",
        parse_mode: str = "HTML",
    ) -> int:
        """
        Send notification to all admin users (legacy API).
        
        Args:
            message: Message text to send
            error_type: Type of notification (error, warning, info)
            parse_mode: Parse mode for the message
            
        Returns:
            Number of admins successfully notified
        """
        # Map legacy error_type to AlertLevel
        level_map = {
            "error": AlertLevel.ERROR,
            "warning": AlertLevel.WARNING,
            "info": AlertLevel.INFO,
            "quota": AlertLevel.WARNING,
            "success": AlertLevel.INFO,
        }
        level = level_map.get(error_type, AlertLevel.INFO)
        
        # Create alert
        alert = Alert(
            level=level,
            category=AlertCategory.SYSTEM,
            message=message,
        )
        
        result = await cls.send_alert(alert)
        return len(settings.bot.admin_ids) if result else 0
    
    @classmethod
    async def notify_quota_error(
        cls,
        model: str,
        retry_delay: float,
        error_message: str,
        user_id: Optional[int] = None,
        order_id: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> None:
        """Send quota exceeded notification to admins."""
        details = {
            "Модель": f"<code>{model}</code>",
            "Повторить через": f"{retry_delay:.1f} сек",
        }
        
        # Parse quota details
        recommendations = []
        if "quota" in error_message.lower():
            if "GenerateRequestsPerDayPerProjectPerModel" in error_message:
                recommendations.append("• Дневной лимит запросов исчерпан")
            if "GenerateRequestsPerMinutePerProjectPerModel" in error_message:
                recommendations.append("• Минутный лимит запросов исчерпан")
            if "InputTokensPerModelPerMinute" in error_message:
                recommendations.append("• Лимит входящих токенов исчерпан")
        
        message = "Превышена квота API"
        if recommendations:
            message += "\n\n" + "\n".join(recommendations)
        
        message += "\n\n<b>Рекомендации:</b>"
        message += "\n• <a href='https://ai.google.dev/gemini-api/docs/rate-limits'>Проверить план</a>"
        message += "\n• <a href='https://ai.dev/usage?tab=rate-limit'>Мониторинг</a>"
        
        alert = Alert(
            level=AlertLevel.WARNING,
            category=AlertCategory.QUOTA,
            title="API Quota Exceeded",
            message=message,
            user_id=user_id,
            order_id=order_id,
            trace_id=trace_id,
            details=details,
            dedupe_key=f"quota_{model}",  # Dedupe by model
        )
        
        await cls.send_alert(alert)
    
    @classmethod
    async def notify_generation_error(
        cls,
        error: Exception,
        generation_type: str,
        user_id: Optional[int] = None,
        order_id: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> None:
        """Send generation error notification to admins."""
        alert = Alert(
            level=AlertLevel.ERROR,
            category=AlertCategory.GENERATION,
            title="Generation Failed",
            message=f"Ошибка генерации изображений ({generation_type})",
            user_id=user_id,
            order_id=order_id,
            trace_id=trace_id,
            error=error,
            details={"Тип генерации": generation_type},
        )
        
        await cls.send_alert(alert)
    
    @classmethod
    async def notify_payment_error(
        cls,
        error: Exception,
        payment_id: str,
        user_id: int,
        amount: Optional[int] = None,
        order_id: Optional[str] = None,
    ) -> None:
        """Send payment error notification to admins."""
        details = {"Payment ID": payment_id}
        if amount:
            details["Сумма"] = f"{amount / 100:.2f} RUB"
        
        alert = Alert(
            level=AlertLevel.CRITICAL,
            category=AlertCategory.PAYMENT,
            title="Payment Error",
            message="Ошибка при обработке платежа",
            user_id=user_id,
            order_id=order_id,
            error=error,
            details=details,
        )
        
        await cls.send_alert(alert)
    
    @classmethod
    async def notify_system_error(
        cls,
        error: Exception,
        component: str,
        context: Optional[dict] = None,
    ) -> None:
        """Send system error notification to admins."""
        alert = Alert(
            level=AlertLevel.ERROR,
            category=AlertCategory.SYSTEM,
            title=f"System Error: {component}",
            message=f"Системная ошибка в компоненте {component}",
            error=error,
            details=context or {},
        )
        
        await cls.send_alert(alert)
    
    @classmethod
    async def notify_order_status(
        cls,
        order_id: str,
        status: str,
        user_id: int,
        marketplace: Optional[str] = None,
        package: Optional[str] = None,
    ) -> None:
        """Send order status notification (info level, not sent to Telegram)."""
        status_emoji = {
            "created": "📝",
            "paid": "💰",
            "generating": "🎨",
            "completed": "✅",
            "failed": "❌",
            "cancelled": "🚫",
        }
        
        alert = Alert(
            level=AlertLevel.INFO,
            category=AlertCategory.USER,
            title=f"Order Status: {status}",
            message=f"{status_emoji.get(status, '📋')} Заказ {order_id}: {status}",
            order_id=order_id,
            user_id=user_id,
            details={
                "Marketplace": marketplace,
                "Package": package,
            } if marketplace or package else {},
        )
        
        # Log only, don't send to Telegram
        logger.info(
            f"[ORDER] {order_id} -> {status}",
            extra={"alert_data": alert.to_dict()},
        )


# ==================== Convenience functions ====================

async def notify_admins(message: str, error_type: str = "error") -> int:
    """Send notification to all admins."""
    return await NotificationService.notify_admins(message, error_type)


async def notify_quota_error(
    model: str,
    retry_delay: float,
    error_message: str,
    user_id: Optional[int] = None,
    order_id: Optional[str] = None,
    trace_id: Optional[str] = None,
) -> None:
    """Send quota error notification to admins."""
    await NotificationService.notify_quota_error(
        model, retry_delay, error_message, user_id, order_id, trace_id
    )


async def notify_generation_error(
    error: Exception,
    generation_type: str,
    user_id: Optional[int] = None,
    order_id: Optional[str] = None,
    trace_id: Optional[str] = None,
) -> None:
    """Send generation error notification to admins."""
    await NotificationService.notify_generation_error(
        error, generation_type, user_id, order_id, trace_id
    )


async def notify_payment_error(
    error: Exception,
    payment_id: str,
    user_id: int,
    amount: Optional[int] = None,
    order_id: Optional[str] = None,
) -> None:
    """Send payment error notification to admins."""
    await NotificationService.notify_payment_error(
        error, payment_id, user_id, amount, order_id
    )


async def notify_system_error(
    error: Exception,
    component: str,
    context: Optional[dict] = None,
) -> None:
    """Send system error notification to admins."""
    await NotificationService.notify_system_error(error, component, context)


async def send_alert(alert: Alert) -> bool:
    """Send structured alert."""
    return await NotificationService.send_alert(alert)
