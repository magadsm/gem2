"""
Metrics collection service for Nano Banan Pro.

Provides:
- Request/handler timing metrics
- Error rate tracking
- Generation statistics
- Queue metrics
- Prometheus-compatible export (optional)

Metrics are stored in-memory with periodic cleanup.
For production, consider exporting to Prometheus/Grafana.
"""

import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class MetricPoint:
    """Single metric data point."""
    timestamp: datetime
    value: float
    labels: Dict[str, str] = field(default_factory=dict)


@dataclass
class Counter:
    """Counter metric (only increases)."""
    name: str
    description: str
    value: float = 0.0
    labels: Dict[str, float] = field(default_factory=lambda: defaultdict(float))
    
    def inc(self, value: float = 1.0, **labels: str) -> None:
        """Increment counter."""
        self.value += value
        if labels:
            key = self._labels_key(labels)
            self.labels[key] += value
    
    def _labels_key(self, labels: Dict[str, str]) -> str:
        """Create hashable key from labels."""
        return "|".join(f"{k}={v}" for k, v in sorted(labels.items()))
    
    def get(self, **labels: str) -> float:
        """Get counter value."""
        if labels:
            return self.labels.get(self._labels_key(labels), 0.0)
        return self.value


@dataclass
class Histogram:
    """Histogram metric for timing distributions."""
    name: str
    description: str
    # Buckets: upper bounds in ms
    buckets: List[float] = field(default_factory=lambda: [10, 50, 100, 250, 500, 1000, 2500, 5000, 10000])
    bucket_counts: Dict[str, List[int]] = field(default_factory=lambda: defaultdict(list))
    sum_values: Dict[str, float] = field(default_factory=lambda: defaultdict(float))
    count_values: Dict[str, int] = field(default_factory=lambda: defaultdict(int))
    
    def observe(self, value: float, **labels: str) -> None:
        """Record observation."""
        key = self._labels_key(labels) if labels else "_total"
        
        # Initialize buckets if needed
        if key not in self.bucket_counts or not self.bucket_counts[key]:
            self.bucket_counts[key] = [0] * len(self.buckets)
        
        # Update bucket counts
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                self.bucket_counts[key][i] += 1
        
        # Update sum and count
        self.sum_values[key] += value
        self.count_values[key] += 1
    
    def _labels_key(self, labels: Dict[str, str]) -> str:
        """Create hashable key from labels."""
        return "|".join(f"{k}={v}" for k, v in sorted(labels.items()))
    
    def get_percentile(self, percentile: float, **labels: str) -> Optional[float]:
        """Get approximate percentile value."""
        key = self._labels_key(labels) if labels else "_total"
        count = self.count_values.get(key, 0)
        if count == 0:
            return None
        
        target = count * (percentile / 100.0)
        cumulative = 0
        
        bucket_counts = self.bucket_counts.get(key, [])
        for i, bucket_count in enumerate(bucket_counts):
            cumulative += bucket_count
            if cumulative >= target:
                return self.buckets[i]
        
        return self.buckets[-1] if self.buckets else None
    
    def get_average(self, **labels: str) -> Optional[float]:
        """Get average value."""
        key = self._labels_key(labels) if labels else "_total"
        count = self.count_values.get(key, 0)
        if count == 0:
            return None
        return self.sum_values.get(key, 0) / count


class MetricsService:
    """
    Service for collecting and exposing metrics.
    
    Metrics collected:
    - handler_duration_ms: Handler execution time
    - handler_requests_total: Total handler requests
    - handler_errors_total: Total handler errors
    - generation_duration_ms: Image generation time
    - generation_total: Total generations
    - generation_errors_total: Generation errors
    - queue_size: Current queue size
    - queue_wait_time_ms: Queue wait time
    - active_users: Currently active users
    """
    
    _instance: Optional["MetricsService"] = None
    
    def __new__(cls) -> "MetricsService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        if self._initialized:
            return
        
        # Counters
        self.handler_requests = Counter(
            "handler_requests_total",
            "Total number of handler requests"
        )
        self.handler_errors = Counter(
            "handler_errors_total",
            "Total number of handler errors"
        )
        self.generation_total = Counter(
            "generation_total",
            "Total number of image generations"
        )
        self.generation_errors = Counter(
            "generation_errors_total",
            "Total number of generation errors"
        )
        self.quota_errors = Counter(
            "quota_errors_total",
            "Total number of quota exceeded errors"
        )
        
        # Histograms
        self.handler_duration = Histogram(
            "handler_duration_ms",
            "Handler execution duration in milliseconds"
        )
        self.generation_duration = Histogram(
            "generation_duration_ms",
            "Image generation duration in milliseconds",
            buckets=[1000, 5000, 10000, 30000, 60000, 120000, 300000]  # ms
        )
        self.queue_wait_time = Histogram(
            "queue_wait_time_ms",
            "Time spent waiting in queue",
            buckets=[100, 500, 1000, 5000, 10000, 30000, 60000]
        )
        
        # Gauges (current values)
        self._queue_size: int = 0
        self._active_generations: int = 0
        self._active_users: set = set()
        
        # Time series data for recent metrics
        self._recent_errors: List[MetricPoint] = []
        self._recent_generations: List[MetricPoint] = []
        
        self._initialized = True
        logger.info("✅ MetricsService initialized")
    
    # ==================== Recording Methods ====================
    
    def record_handler_execution(
        self,
        handler: str,
        duration_ms: float,
        success: bool,
    ) -> None:
        """Record handler execution metrics."""
        self.handler_requests.inc(handler=handler, status="success" if success else "error")
        self.handler_duration.observe(duration_ms, handler=handler)
        
        if not success:
            self.handler_errors.inc(handler=handler)
    
    def record_generation(
        self,
        duration_ms: float,
        success: bool,
        generation_type: str,
        marketplace: str,
    ) -> None:
        """Record generation metrics."""
        self.generation_total.inc(
            type=generation_type,
            marketplace=marketplace,
            status="success" if success else "error"
        )
        self.generation_duration.observe(
            duration_ms,
            type=generation_type,
            marketplace=marketplace
        )
        
        if not success:
            self.generation_errors.inc(type=generation_type)
        
        # Add to recent history
        self._recent_generations.append(MetricPoint(
            timestamp=datetime.now(),
            value=duration_ms,
            labels={"type": generation_type, "success": str(success)}
        ))
        
        # Cleanup old entries
        self._cleanup_recent_data()
    
    def record_error(
        self,
        error_type: str,
        handler: str,
    ) -> None:
        """Record error occurrence."""
        self.handler_errors.inc(error_type=error_type, handler=handler)
        
        self._recent_errors.append(MetricPoint(
            timestamp=datetime.now(),
            value=1,
            labels={"error_type": error_type, "handler": handler}
        ))
        
        self._cleanup_recent_data()
    
    def record_quota_error(self, model: str) -> None:
        """Record quota exceeded error."""
        self.quota_errors.inc(model=model)
    
    def record_queue_wait(self, wait_time_ms: float) -> None:
        """Record queue wait time."""
        self.queue_wait_time.observe(wait_time_ms)
    
    def set_queue_size(self, size: int) -> None:
        """Set current queue size."""
        self._queue_size = size
    
    def set_active_generations(self, count: int) -> None:
        """Set current active generations count."""
        self._active_generations = count
    
    def record_active_user(self, user_id: int) -> None:
        """Record user activity."""
        self._active_users.add(user_id)
    
    # ==================== Query Methods ====================
    
    def get_summary(self) -> Dict[str, Any]:
        """Get metrics summary."""
        return {
            "handlers": {
                "total_requests": self.handler_requests.value,
                "total_errors": self.handler_errors.value,
                "error_rate": self._calculate_error_rate(),
                "avg_duration_ms": self.handler_duration.get_average(),
                "p95_duration_ms": self.handler_duration.get_percentile(95),
            },
            "generation": {
                "total": self.generation_total.value,
                "errors": self.generation_errors.value,
                "avg_duration_ms": self.generation_duration.get_average(),
                "p95_duration_ms": self.generation_duration.get_percentile(95),
            },
            "queue": {
                "current_size": self._queue_size,
                "active_generations": self._active_generations,
                "avg_wait_time_ms": self.queue_wait_time.get_average(),
            },
            "quota_errors": self.quota_errors.value,
            "active_users_count": len(self._active_users),
            "recent_errors_1h": self._count_recent_errors(hours=1),
            "timestamp": datetime.now().isoformat(),
        }
    
    def get_prometheus_format(self) -> str:
        """Export metrics in Prometheus text format."""
        lines = []
        
        # Handler requests
        lines.append("# HELP handler_requests_total Total handler requests")
        lines.append("# TYPE handler_requests_total counter")
        lines.append(f"handler_requests_total {self.handler_requests.value}")
        
        # Handler errors
        lines.append("# HELP handler_errors_total Total handler errors")
        lines.append("# TYPE handler_errors_total counter")
        lines.append(f"handler_errors_total {self.handler_errors.value}")
        
        # Generation total
        lines.append("# HELP generation_total Total generations")
        lines.append("# TYPE generation_total counter")
        lines.append(f"generation_total {self.generation_total.value}")
        
        # Queue size
        lines.append("# HELP queue_size Current queue size")
        lines.append("# TYPE queue_size gauge")
        lines.append(f"queue_size {self._queue_size}")
        
        # Active generations
        lines.append("# HELP active_generations Current active generations")
        lines.append("# TYPE active_generations gauge")
        lines.append(f"active_generations {self._active_generations}")
        
        # Handler duration histogram
        lines.append("# HELP handler_duration_ms Handler duration in ms")
        lines.append("# TYPE handler_duration_ms histogram")
        for i, bucket in enumerate(self.handler_duration.buckets):
            count = sum(
                bc[i] if i < len(bc) else 0 
                for bc in self.handler_duration.bucket_counts.values()
            )
            lines.append(f'handler_duration_ms_bucket{{le="{bucket}"}} {count}')
        
        return "\n".join(lines)
    
    def _calculate_error_rate(self) -> float:
        """Calculate error rate as percentage."""
        total = self.handler_requests.value
        if total == 0:
            return 0.0
        return (self.handler_errors.value / total) * 100
    
    def _count_recent_errors(self, hours: int = 1) -> int:
        """Count errors in recent time window."""
        cutoff = datetime.now() - timedelta(hours=hours)
        return sum(1 for e in self._recent_errors if e.timestamp > cutoff)
    
    def _cleanup_recent_data(self) -> None:
        """Remove old entries from recent data."""
        cutoff = datetime.now() - timedelta(hours=24)
        self._recent_errors = [e for e in self._recent_errors if e.timestamp > cutoff]
        self._recent_generations = [g for g in self._recent_generations if g.timestamp > cutoff]
        
        # Clear old active users (keep last hour)
        # Note: This is a simplified version; in production you'd track timestamps
        if len(self._active_users) > 1000:
            self._active_users = set(list(self._active_users)[-500:])
    
    def reset(self) -> None:
        """Reset all metrics (for testing)."""
        self.handler_requests = Counter("handler_requests_total", "")
        self.handler_errors = Counter("handler_errors_total", "")
        self.generation_total = Counter("generation_total", "")
        self.generation_errors = Counter("generation_errors_total", "")
        self.quota_errors = Counter("quota_errors_total", "")
        self._queue_size = 0
        self._active_generations = 0
        self._active_users = set()
        self._recent_errors = []
        self._recent_generations = []


# ==================== Singleton Instance ====================

metrics = MetricsService()


# ==================== Convenience Functions ====================

def record_handler_execution(handler: str, duration_ms: float, success: bool) -> None:
    """Record handler execution."""
    metrics.record_handler_execution(handler, duration_ms, success)


def record_generation(
    duration_ms: float,
    success: bool,
    generation_type: str = "unknown",
    marketplace: str = "unknown",
) -> None:
    """Record generation metrics."""
    metrics.record_generation(duration_ms, success, generation_type, marketplace)


def record_error(error_type: str, handler: str = "unknown") -> None:
    """Record error."""
    metrics.record_error(error_type, handler)


def get_metrics_summary() -> Dict[str, Any]:
    """Get metrics summary."""
    return metrics.get_summary()

