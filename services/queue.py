"""
Generation queue and rate limiting service for Nano Banan Pro.
Manages concurrent generation limits and user queuing.

Features:
- Global concurrency limit for generation workers
- Per-user concurrency limit
- Priority queue (paid users, retries, etc.)
- User cooldown between generations
- Queue metrics and statistics
- Graceful shutdown support
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from typing import Optional, Callable, Awaitable
from collections import defaultdict
import heapq

from config import settings

logger = logging.getLogger(__name__)


class QueuePriority(IntEnum):
    """Priority levels for queue entries. Lower value = higher priority."""
    CRITICAL = 0      # System retries, admin requests
    HIGH = 10         # Paid premium users
    NORMAL = 50       # Standard paid users
    LOW = 90          # Free tier (if exists)
    BACKGROUND = 100  # Background tasks


@dataclass
class QueueEntry:
    """Entry in the generation queue."""
    
    user_id: int
    order_id: str
    priority: QueuePriority = QueuePriority.NORMAL
    enqueued_at: float = field(default_factory=time.time)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    position: int = 0
    cancelled: bool = False
    retry_count: int = 0
    metadata: dict = field(default_factory=dict)  # Additional context
    
    def __lt__(self, other: "QueueEntry") -> bool:
        """Compare for priority queue (heapq). Lower priority value = higher priority."""
        if self.priority != other.priority:
            return self.priority < other.priority
        # Same priority: FIFO (earlier enqueue time first)
        return self.enqueued_at < other.enqueued_at


@dataclass
class GenerationSlot:
    """Active generation slot."""
    
    user_id: int
    order_id: str
    started_at: float = field(default_factory=time.time)
    priority: QueuePriority = QueuePriority.NORMAL


@dataclass
class QueueMetrics:
    """Metrics for queue monitoring."""
    
    # Counters (since startup)
    total_processed: int = 0
    total_queued: int = 0
    total_rejected: int = 0
    total_timeouts: int = 0
    total_cancelled: int = 0
    
    # Timing metrics
    total_wait_time_ms: float = 0
    total_processing_time_ms: float = 0
    max_wait_time_ms: float = 0
    max_processing_time_ms: float = 0
    
    # Priority breakdown
    processed_by_priority: dict = field(default_factory=lambda: defaultdict(int))
    
    def to_dict(self) -> dict:
        """Convert to dictionary for reporting."""
        avg_wait = (self.total_wait_time_ms / self.total_processed) if self.total_processed > 0 else 0
        avg_proc = (self.total_processing_time_ms / self.total_processed) if self.total_processed > 0 else 0
        
        return {
            "total_processed": self.total_processed,
            "total_queued": self.total_queued,
            "total_rejected": self.total_rejected,
            "total_timeouts": self.total_timeouts,
            "total_cancelled": self.total_cancelled,
            "avg_wait_time_ms": round(avg_wait, 1),
            "avg_processing_time_ms": round(avg_proc, 1),
            "max_wait_time_ms": round(self.max_wait_time_ms, 1),
            "max_processing_time_ms": round(self.max_processing_time_ms, 1),
            "processed_by_priority": dict(self.processed_by_priority),
        }


class GenerationQueueService:
    """
    Manages generation queue and rate limiting.
    
    Features:
    - Global concurrency limit (max_concurrent_global)
    - Per-user concurrency limit (max_concurrent_per_user)
    - Priority queue with heapq (paid users, retries get priority)
    - Queue with max size and timeout
    - User cooldown between generations
    - Position tracking for waiting users
    - Metrics and statistics
    - Graceful shutdown support
    """
    
    def __init__(self):
        # Configuration
        self.max_concurrent_global = settings.generation.max_concurrent_global
        self.max_concurrent_per_user = settings.generation.max_concurrent_per_user
        self.max_queue_size = settings.generation.max_queue_size
        self.queue_timeout = settings.generation.queue_timeout_seconds
        self.user_cooldown = settings.generation.user_cooldown_seconds
        
        # State
        self._active_slots: dict[str, GenerationSlot] = {}  # order_id -> slot
        self._user_active_count: dict[int, int] = defaultdict(int)
        self._user_last_completion: dict[int, float] = {}
        self._queue: list[QueueEntry] = []  # Priority queue (heapq)
        self._queue_by_order: dict[str, QueueEntry] = {}  # For O(1) lookup
        
        # Locks
        self._lock = asyncio.Lock()
        
        # Graceful shutdown
        self._shutting_down = False
        self._shutdown_event = asyncio.Event()
        
        # Metrics
        self._metrics = QueueMetrics()
        
        # Legacy stats (for backward compatibility)
        self._stats = {
            "total_processed": 0,
            "total_queued": 0,
            "total_rejected": 0,
            "total_timeouts": 0,
        }
        
        logger.info(
            f"🚦 Generation queue initialized: "
            f"max_global={self.max_concurrent_global}, "
            f"max_per_user={self.max_concurrent_per_user}, "
            f"queue_size={self.max_queue_size}"
        )
    
    async def acquire(
        self,
        user_id: int,
        order_id: str,
        priority: QueuePriority = QueuePriority.NORMAL,
        on_position_update: Optional[Callable[[int, int], Awaitable[None]]] = None,
        metadata: Optional[dict] = None,
    ) -> tuple[bool, str]:
        """
        Acquire a generation slot.
        
        Args:
            user_id: User ID requesting generation
            order_id: Order ID for this generation
            priority: Queue priority (default NORMAL)
            on_position_update: Optional async callback(position, total) for queue updates
            metadata: Optional metadata dict for tracking
            
        Returns:
            Tuple of (success, message)
            - (True, "") if slot acquired
            - (False, reason) if failed (queue full, timeout, etc.)
        """
        async with self._lock:
            # Check if shutting down
            if self._shutting_down:
                return False, "Сервис временно недоступен. Попробуйте позже."
            
            # Check if already has active generation (per-user limit)
            if self._user_active_count[user_id] >= self.max_concurrent_per_user:
                return False, "У вас уже есть активная генерация. Дождитесь завершения."
            
            # Check cooldown (skip for high priority retries)
            if priority > QueuePriority.CRITICAL:
                last_completion = self._user_last_completion.get(user_id)
                if last_completion:
                    elapsed = time.time() - last_completion
                    if elapsed < self.user_cooldown:
                        wait_time = int(self.user_cooldown - elapsed)
                        return False, f"Подождите {wait_time} сек. перед следующей генерацией."
            
            # Check if can start immediately
            if len(self._active_slots) < self.max_concurrent_global:
                self._start_generation(user_id, order_id, priority)
                return True, ""
            
            # Need to queue
            if len(self._queue) >= self.max_queue_size:
                self._stats["total_rejected"] += 1
                self._metrics.total_rejected += 1
                return False, "Очередь переполнена. Попробуйте позже."
            
            # Add to priority queue
            entry = QueueEntry(
                user_id=user_id,
                order_id=order_id,
                priority=priority,
                position=len(self._queue) + 1,
                metadata=metadata or {},
            )
            heapq.heappush(self._queue, entry)
            self._queue_by_order[order_id] = entry
            self._stats["total_queued"] += 1
            self._metrics.total_queued += 1
            
            # Recalculate positions after adding
            self._recalculate_positions()
            
            logger.info(
                f"🚦 User {user_id} queued at position {entry.position} "
                f"(order: {order_id}, priority: {priority.name})"
            )
        
        # Wait outside the lock
        try:
            # Notify initial position
            if on_position_update:
                try:
                    await on_position_update(entry.position, len(self._queue))
                except Exception as e:
                    logger.warning(f"Position update callback failed: {e}")
            
            # Wait for slot with timeout
            start_wait = time.time()
            while True:
                try:
                    # Wait with smaller intervals to update position
                    await asyncio.wait_for(entry.event.wait(), timeout=10)
                    break
                except asyncio.TimeoutError:
                    # Check total timeout
                    if time.time() - start_wait > self.queue_timeout:
                        async with self._lock:
                            self._remove_from_queue(entry)
                            self._stats["total_timeouts"] += 1
                        return False, "Время ожидания в очереди истекло. Попробуйте позже."
                    
                    # Update position
                    async with self._lock:
                        new_position = self._get_queue_position(entry)
                        if new_position != entry.position:
                            entry.position = new_position
                            if on_position_update:
                                try:
                                    await on_position_update(new_position, len(self._queue))
                                except Exception as e:
                                    logger.warning(f"Position update callback failed: {e}")
                    
                    # Check if cancelled
                    if entry.cancelled:
                        return False, "Генерация отменена."
            
            # Got the signal, check if we should proceed
            if entry.cancelled:
                return False, "Генерация отменена."
            
            return True, ""
            
        except asyncio.CancelledError:
            async with self._lock:
                self._remove_from_queue(entry)
            raise
    
    async def release(self, order_id: str, success: bool = True) -> None:
        """
        Release a generation slot after completion.
        
        Args:
            order_id: Order ID of completed generation
            success: Whether generation was successful (for metrics)
        """
        async with self._lock:
            slot = self._active_slots.pop(order_id, None)
            if slot:
                self._user_active_count[slot.user_id] -= 1
                self._user_last_completion[slot.user_id] = time.time()
                self._stats["total_processed"] += 1
                
                # Update metrics
                duration_ms = (time.time() - slot.started_at) * 1000
                self._metrics.total_processed += 1
                self._metrics.total_processing_time_ms += duration_ms
                if duration_ms > self._metrics.max_processing_time_ms:
                    self._metrics.max_processing_time_ms = duration_ms
                self._metrics.processed_by_priority[slot.priority.name] += 1
                
                logger.info(
                    f"🚦 Generation slot released: user={slot.user_id}, "
                    f"order={order_id}, duration={duration_ms/1000:.1f}s, success={success}"
                )
                
                # Start next in queue if any
                self._process_queue()
    
    async def cancel(self, order_id: str) -> bool:
        """
        Cancel a queued or active generation.
        
        Args:
            order_id: Order ID to cancel
            
        Returns:
            True if found and cancelled
        """
        async with self._lock:
            # Check active
            if order_id in self._active_slots:
                # Can't cancel active generation, but mark for cleanup
                logger.warning(f"Cannot cancel active generation: {order_id}")
                return False
            
            # Check queue by order_id (O(1) lookup)
            entry = self._queue_by_order.get(order_id)
            if entry and not entry.cancelled:
                entry.cancelled = True
                entry.event.set()
                self._remove_from_queue(entry)
                self._metrics.total_cancelled += 1
                logger.info(f"🚦 Cancelled queued generation: {order_id}")
                return True
            
            return False
    
    async def shutdown(self, timeout: float = 30.0) -> dict:
        """
        Graceful shutdown: stop accepting new requests and wait for active to complete.
        
        Args:
            timeout: Maximum time to wait for active generations (seconds)
            
        Returns:
            Dict with shutdown stats
        """
        logger.warning("🚦 Generation queue starting graceful shutdown...")
        
        async with self._lock:
            self._shutting_down = True
            
            # Cancel all queued entries
            cancelled_count = 0
            for entry in self._queue:
                if not entry.cancelled:
                    entry.cancelled = True
                    entry.event.set()
                    cancelled_count += 1
            
            active_count = len(self._active_slots)
            self._queue.clear()
            self._queue_by_order.clear()
        
        logger.info(f"🚦 Cancelled {cancelled_count} queued entries, waiting for {active_count} active...")
        
        # Wait for active generations to complete
        start_wait = time.time()
        while True:
            async with self._lock:
                if len(self._active_slots) == 0:
                    break
            
            if time.time() - start_wait > timeout:
                logger.warning(f"🚦 Shutdown timeout: {len(self._active_slots)} generations still active")
                break
            
            await asyncio.sleep(1)
        
        wait_time = time.time() - start_wait
        logger.info(f"🚦 Graceful shutdown complete in {wait_time:.1f}s")
        
        return {
            "cancelled_queued": cancelled_count,
            "active_at_shutdown": active_count,
            "remaining_active": len(self._active_slots),
            "shutdown_time_seconds": round(wait_time, 1),
        }
    
    def is_shutting_down(self) -> bool:
        """Check if queue is in shutdown mode."""
        return self._shutting_down
    
    def _start_generation(
        self,
        user_id: int,
        order_id: str,
        priority: QueuePriority = QueuePriority.NORMAL,
    ) -> None:
        """Start generation (must be called under lock)."""
        slot = GenerationSlot(
            user_id=user_id,
            order_id=order_id,
            priority=priority,
        )
        self._active_slots[order_id] = slot
        self._user_active_count[user_id] += 1
        
        logger.info(
            f"🚦 Generation started: user={user_id}, order={order_id}, "
            f"priority={priority.name}, active={len(self._active_slots)}/{self.max_concurrent_global}"
        )
    
    def _process_queue(self) -> None:
        """Process priority queue and start next generation if possible (must be called under lock)."""
        if self._shutting_down:
            return
        
        # Track entries we need to re-add (user limit hit)
        requeue_entries = []
        
        while self._queue and len(self._active_slots) < self.max_concurrent_global:
            # Pop highest priority entry
            entry = heapq.heappop(self._queue)
            self._queue_by_order.pop(entry.order_id, None)
            
            # Skip cancelled entries
            if entry.cancelled:
                continue
            
            # Check per-user limit
            if self._user_active_count[entry.user_id] >= self.max_concurrent_per_user:
                # Save for re-queueing after this loop
                requeue_entries.append(entry)
                continue
            
            # Calculate wait time for metrics
            wait_time_ms = (time.time() - entry.enqueued_at) * 1000
            self._metrics.total_wait_time_ms += wait_time_ms
            if wait_time_ms > self._metrics.max_wait_time_ms:
                self._metrics.max_wait_time_ms = wait_time_ms
            
            # Start this entry
            self._start_generation(entry.user_id, entry.order_id, entry.priority)
            entry.event.set()
            
            logger.info(
                f"🚦 Dequeued user {entry.user_id}, priority={entry.priority.name}, "
                f"waited {wait_time_ms/1000:.1f}s"
            )
            break
        
        # Re-add entries where user limit was hit
        for entry in requeue_entries:
            heapq.heappush(self._queue, entry)
            self._queue_by_order[entry.order_id] = entry
        
        # Recalculate positions
        self._recalculate_positions()
    
    def _recalculate_positions(self) -> None:
        """Recalculate queue positions (must be called under lock)."""
        # Sort to get correct order for position display
        sorted_queue = sorted(self._queue)
        for i, entry in enumerate(sorted_queue):
            entry.position = i + 1
    
    def _remove_from_queue(self, entry: QueueEntry) -> None:
        """Remove entry from queue (must be called under lock)."""
        try:
            self._queue.remove(entry)
            self._queue_by_order.pop(entry.order_id, None)
            # Re-heapify after removal
            heapq.heapify(self._queue)
        except ValueError:
            pass
    
    def _get_queue_position(self, entry: QueueEntry) -> int:
        """Get current position in queue (must be called under lock)."""
        # For priority queue, position is based on sorted order
        sorted_queue = sorted(self._queue)
        try:
            return sorted_queue.index(entry) + 1
        except ValueError:
            return 0
    
    def get_status(self) -> dict:
        """Get current queue status."""
        # Count by priority
        priority_counts = defaultdict(int)
        for entry in self._queue:
            priority_counts[entry.priority.name] += 1
        
        return {
            "active_generations": len(self._active_slots),
            "max_concurrent": self.max_concurrent_global,
            "queue_length": len(self._queue),
            "max_queue_size": self.max_queue_size,
            "queue_by_priority": dict(priority_counts),
            "stats": self._stats.copy(),
            "metrics": self._metrics.to_dict(),
            "active_users": list(set(
                slot.user_id for slot in self._active_slots.values()
            )),
            "shutting_down": self._shutting_down,
        }
    
    def get_metrics(self) -> QueueMetrics:
        """Get queue metrics object."""
        return self._metrics
    
    def reset_metrics(self) -> None:
        """Reset metrics counters (useful for interval reporting)."""
        self._metrics = QueueMetrics()
    
    def get_user_status(self, user_id: int) -> dict:
        """Get queue status for specific user."""
        active_orders = [
            order_id for order_id, slot in self._active_slots.items()
            if slot.user_id == user_id
        ]
        
        # Find user's position in priority queue
        queue_position = None
        sorted_queue = sorted(self._queue)
        for i, entry in enumerate(sorted_queue):
            if entry.user_id == user_id and not entry.cancelled:
                queue_position = i + 1
                break
        
        return {
            "active_count": self._user_active_count.get(user_id, 0),
            "active_orders": active_orders,
            "queue_position": queue_position,
            "can_start": (
                self._user_active_count.get(user_id, 0) < self.max_concurrent_per_user
                and len(self._active_slots) < self.max_concurrent_global
            ),
        }


# Singleton instance
generation_queue = GenerationQueueService()


# Context manager for convenient usage
class GenerationContext:
    """
    Context manager for generation slot acquisition.
    
    Usage:
        async with GenerationContext(user_id, order_id) as ctx:
            if ctx.acquired:
                # Do generation
                pass
            else:
                # Handle rejection (ctx.message has reason)
                pass
    """
    
    def __init__(
        self,
        user_id: int,
        order_id: str,
        priority: QueuePriority = QueuePriority.NORMAL,
        on_position_update: Optional[Callable[[int, int], Awaitable[None]]] = None,
        metadata: Optional[dict] = None,
    ):
        self.user_id = user_id
        self.order_id = order_id
        self.priority = priority
        self.on_position_update = on_position_update
        self.metadata = metadata
        self.acquired = False
        self.message = ""
        self._success = True  # Track if generation was successful
    
    async def __aenter__(self):
        self.acquired, self.message = await generation_queue.acquire(
            self.user_id,
            self.order_id,
            priority=self.priority,
            on_position_update=self.on_position_update,
            metadata=self.metadata,
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.acquired:
            # Track success/failure based on exception
            success = exc_type is None
            await generation_queue.release(self.order_id, success=success)
        return False
    
    def mark_failed(self) -> None:
        """Mark this generation as failed (for metrics)."""
        self._success = False


# Helper function to get API concurrency stats (from ai_service)
def get_full_concurrency_status() -> dict:
    """
    Get combined status of both queue and API concurrency.
    
    Returns dict with:
    - queue: GenerationQueueService status
    - api: APIConcurrencyController stats (if available)
    """
    status = {
        "queue": generation_queue.get_status(),
        "api": None,
    }
    
    try:
        from services.ai_service import api_concurrency
        import asyncio
        
        # Get API stats (need to run async in sync context carefully)
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # Can't await, return cached/sync version
            status["api"] = {
                "max_concurrent": api_concurrency.max_concurrent,
                "note": "Full stats require async context",
            }
        else:
            status["api"] = loop.run_until_complete(api_concurrency.get_stats())
    except ImportError:
        pass
    except Exception as e:
        status["api"] = {"error": str(e)}
    
    return status

