"""
Health check service for Nano Banan Pro bot.

Provides:
- System health checks (Redis, Storage, API)
- Component status monitoring
- Uptime tracking
- Admin-friendly status reports
"""

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

from config import settings

logger = logging.getLogger(__name__)


class HealthStatus(str, Enum):
    """Health check status."""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass
class ComponentHealth:
    """Health status of a single component."""
    name: str
    status: HealthStatus
    message: str = ""
    latency_ms: Optional[float] = None
    details: Dict[str, Any] = field(default_factory=dict)
    checked_at: datetime = field(default_factory=datetime.now)


@dataclass
class SystemHealth:
    """Overall system health."""
    status: HealthStatus
    components: List[ComponentHealth]
    uptime_seconds: float
    version: str
    environment: str
    checked_at: datetime = field(default_factory=datetime.now)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "status": self.status.value,
            "uptime_seconds": self.uptime_seconds,
            "uptime_human": self._format_uptime(),
            "version": self.version,
            "environment": self.environment,
            "components": [
                {
                    "name": c.name,
                    "status": c.status.value,
                    "message": c.message,
                    "latency_ms": c.latency_ms,
                    "details": c.details,
                }
                for c in self.components
            ],
            "checked_at": self.checked_at.isoformat(),
        }
    
    def _format_uptime(self) -> str:
        """Format uptime as human-readable string."""
        delta = timedelta(seconds=int(self.uptime_seconds))
        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        if minutes:
            parts.append(f"{minutes}m")
        parts.append(f"{seconds}s")
        
        return " ".join(parts)
    
    def format_telegram_message(self) -> str:
        """Format as Telegram message."""
        status_emoji = {
            HealthStatus.HEALTHY: "✅",
            HealthStatus.DEGRADED: "⚠️",
            HealthStatus.UNHEALTHY: "🔴",
            HealthStatus.UNKNOWN: "❓",
        }
        
        lines = [
            f"{status_emoji[self.status]} <b>System Status: {self.status.value.upper()}</b>",
            "",
            f"⏱ <b>Uptime:</b> {self._format_uptime()}",
            f"🌍 <b>Environment:</b> {self.environment}",
            f"📦 <b>Version:</b> {self.version}",
            "",
            "<b>Components:</b>",
        ]
        
        for component in self.components:
            emoji = status_emoji[component.status]
            latency = f" ({component.latency_ms:.0f}ms)" if component.latency_ms else ""
            lines.append(f"{emoji} {component.name}{latency}")
            if component.message and component.status != HealthStatus.HEALTHY:
                lines.append(f"   └ {component.message}")
        
        return "\n".join(lines)


class HealthService:
    """
    Service for system health monitoring.
    
    Checks:
    - Redis connectivity (if enabled)
    - Storage availability
    - Gemini API accessibility
    - Sentry status
    - Memory usage
    """
    
    _instance: Optional["HealthService"] = None
    _start_time: float = time.time()
    
    def __new__(cls) -> "HealthService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    @classmethod
    def get_uptime(cls) -> float:
        """Get uptime in seconds."""
        return time.time() - cls._start_time
    
    async def check_all(self) -> SystemHealth:
        """Run all health checks."""
        components = await asyncio.gather(
            self.check_redis(),
            self.check_storage(),
            self.check_gemini_api(),
            self.check_sentry(),
            self.check_memory(),
            return_exceptions=True,
        )
        
        # Convert exceptions to unhealthy status
        processed_components = []
        for result in components:
            if isinstance(result, Exception):
                processed_components.append(ComponentHealth(
                    name="unknown",
                    status=HealthStatus.UNHEALTHY,
                    message=str(result),
                ))
            else:
                processed_components.append(result)
        
        # Determine overall status
        statuses = [c.status for c in processed_components]
        if all(s == HealthStatus.HEALTHY for s in statuses):
            overall = HealthStatus.HEALTHY
        elif any(s == HealthStatus.UNHEALTHY for s in statuses):
            overall = HealthStatus.UNHEALTHY
        elif any(s == HealthStatus.DEGRADED for s in statuses):
            overall = HealthStatus.DEGRADED
        else:
            overall = HealthStatus.UNKNOWN
        
        return SystemHealth(
            status=overall,
            components=processed_components,
            uptime_seconds=self.get_uptime(),
            version=settings.observability.sentry_release,
            environment=settings.environment.name,
        )
    
    async def check_redis(self) -> ComponentHealth:
        """Check Redis connectivity."""
        if not settings.redis.enabled:
            return ComponentHealth(
                name="Redis",
                status=HealthStatus.HEALTHY,
                message="Disabled (using memory storage)",
                details={"enabled": False},
            )
        
        try:
            from redis.asyncio import Redis
            
            start = time.time()
            redis = Redis.from_url(
                settings.redis.url,
                socket_connect_timeout=5.0,
            )
            await redis.ping()
            await redis.aclose()
            latency = (time.time() - start) * 1000
            
            return ComponentHealth(
                name="Redis",
                status=HealthStatus.HEALTHY,
                message="Connected",
                latency_ms=latency,
                details={"host": settings.redis.host},
            )
        except ImportError:
            return ComponentHealth(
                name="Redis",
                status=HealthStatus.DEGRADED,
                message="redis package not installed",
            )
        except Exception as e:
            return ComponentHealth(
                name="Redis",
                status=HealthStatus.UNHEALTHY,
                message=str(e),
            )
    
    async def check_storage(self) -> ComponentHealth:
        """Check storage availability."""
        if settings.s3.use_local:
            # Check local storage
            storage_path = settings.s3.local_path
            try:
                exists = os.path.exists(storage_path)
                writable = os.access(storage_path, os.W_OK) if exists else False
                
                if exists and writable:
                    # Get disk usage
                    import shutil
                    total, used, free = shutil.disk_usage(storage_path)
                    free_gb = free / (1024**3)
                    
                    if free_gb < 1:
                        return ComponentHealth(
                            name="Storage",
                            status=HealthStatus.DEGRADED,
                            message=f"Low disk space: {free_gb:.1f}GB free",
                            details={"path": storage_path, "free_gb": free_gb},
                        )
                    
                    return ComponentHealth(
                        name="Storage",
                        status=HealthStatus.HEALTHY,
                        message=f"Local storage OK ({free_gb:.1f}GB free)",
                        details={"path": storage_path, "free_gb": free_gb},
                    )
                else:
                    return ComponentHealth(
                        name="Storage",
                        status=HealthStatus.UNHEALTHY,
                        message="Storage directory not accessible",
                        details={"path": storage_path},
                    )
            except Exception as e:
                return ComponentHealth(
                    name="Storage",
                    status=HealthStatus.UNHEALTHY,
                    message=str(e),
                )
        else:
            # S3 storage - basic check
            return ComponentHealth(
                name="Storage",
                status=HealthStatus.HEALTHY,
                message=f"S3 bucket: {settings.s3.bucket_name}",
                details={"bucket": settings.s3.bucket_name},
            )
    
    async def check_gemini_api(self) -> ComponentHealth:
        """Check Gemini API accessibility."""
        if not settings.gemini.api_key:
            return ComponentHealth(
                name="Gemini API",
                status=HealthStatus.UNHEALTHY,
                message="API key not configured",
            )
        
        try:
            from google import genai
            from google.genai import types
            
            start = time.time()
            client = genai.Client(api_key=settings.gemini.api_key)
            
            # Quick model list call to verify API access
            models = await asyncio.to_thread(
                lambda: list(client.models.list())
            )
            latency = (time.time() - start) * 1000
            
            return ComponentHealth(
                name="Gemini API",
                status=HealthStatus.HEALTHY,
                message=f"Connected ({len(models)} models)",
                latency_ms=latency,
                details={"model": settings.gemini.image_model},
            )
        except ImportError:
            return ComponentHealth(
                name="Gemini API",
                status=HealthStatus.UNHEALTHY,
                message="google-genai package not installed",
            )
        except Exception as e:
            error_str = str(e)
            if "429" in error_str or "quota" in error_str.lower():
                return ComponentHealth(
                    name="Gemini API",
                    status=HealthStatus.DEGRADED,
                    message="Quota exceeded",
                )
            return ComponentHealth(
                name="Gemini API",
                status=HealthStatus.UNHEALTHY,
                message=error_str[:100],
            )
    
    async def check_sentry(self) -> ComponentHealth:
        """Check Sentry status."""
        try:
            from services.sentry import get_status
            status = get_status()
            
            if status["enabled"]:
                return ComponentHealth(
                    name="Sentry",
                    status=HealthStatus.HEALTHY,
                    message=f"Enabled ({status['environment']})",
                    details=status,
                )
            else:
                return ComponentHealth(
                    name="Sentry",
                    status=HealthStatus.DEGRADED,
                    message="Not configured",
                    details=status,
                )
        except Exception as e:
            return ComponentHealth(
                name="Sentry",
                status=HealthStatus.UNKNOWN,
                message=str(e),
            )
    
    async def check_memory(self) -> ComponentHealth:
        """Check memory usage."""
        try:
            import psutil
            
            process = psutil.Process()
            memory_info = process.memory_info()
            memory_mb = memory_info.rss / (1024 * 1024)
            
            # Warning if using more than 500MB
            if memory_mb > 500:
                return ComponentHealth(
                    name="Memory",
                    status=HealthStatus.DEGRADED,
                    message=f"High memory usage: {memory_mb:.0f}MB",
                    details={"rss_mb": memory_mb},
                )
            
            return ComponentHealth(
                name="Memory",
                status=HealthStatus.HEALTHY,
                message=f"{memory_mb:.0f}MB",
                details={"rss_mb": memory_mb},
            )
        except ImportError:
            return ComponentHealth(
                name="Memory",
                status=HealthStatus.UNKNOWN,
                message="psutil not installed",
            )
        except Exception as e:
            return ComponentHealth(
                name="Memory",
                status=HealthStatus.UNKNOWN,
                message=str(e),
            )


# ==================== Singleton Instance ====================

health_service = HealthService()


# ==================== Convenience Functions ====================

async def check_health() -> SystemHealth:
    """Run health check."""
    return await health_service.check_all()


async def get_health_status() -> Dict[str, Any]:
    """Get health status as dictionary."""
    health = await health_service.check_all()
    return health.to_dict()


async def get_health_message() -> str:
    """Get health status formatted for Telegram."""
    health = await health_service.check_all()
    return health.format_telegram_message()

