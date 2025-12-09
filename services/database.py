"""
Database service for Nano Banan Pro.
SQLite-backed storage for users, orders, and statistics.
"""

import asyncio
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import settings

logger = logging.getLogger(__name__)


@dataclass
class User:
    """User data model."""
    
    user_id: int
    username: Optional[str]
    first_name: Optional[str]
    last_name: Optional[str]
    registered_at: str
    last_active: str
    is_blocked: bool = False


@dataclass
class Order:
    """Order data model."""
    
    order_id: str
    user_id: int
    marketplace: str
    package: str
    photo_count: int
    price: int
    status: str  # pending, paid, generating, completed, cancelled
    created_at: str
    completed_at: Optional[str] = None
    idempotency_key: Optional[str] = None  # Unique key to prevent duplicate orders
    generation_status: Optional[str] = None  # none, in_progress, completed, failed
    archive_storage_key: Optional[str] = None  # Storage key for the generated archive


@dataclass
class Statistics:
    """Bot statistics."""
    
    total_users: int
    active_users_today: int
    total_orders: int
    completed_orders: int
    total_revenue: int
    marketplace_stats: dict


class DatabaseService:
    """
    SQLite-based database service for storing bot data.
    
    Stores:
    - Users (telegram users who interacted with the bot)
    - Orders (all orders with their status)
    - Statistics aggregates
    """
    
    def __init__(self, db_path: Optional[str] = None):
        """
        Initialize database service.
        
        Args:
            db_path: Path to database directory
        """
        self.db_path = Path(db_path or settings.s3.local_path) / "database"
        self.db_path.mkdir(parents=True, exist_ok=True)
        
        self.db_file = self.db_path / "database.sqlite3"
        
        # Legacy JSON files (kept for one-time migration)
        self.users_file = self.db_path / "users.json"
        self.orders_file = self.db_path / "orders.json"
        
        self._init_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._initialized = False
    
    async def _init_db(self) -> None:
        """Ensure the SQLite schema exists."""
        if self._initialized:
            return
        
        async with self._init_lock:
            if self._initialized:
                return
            
            await asyncio.to_thread(self._ensure_schema)
            self._initialized = True
    
    def _ensure_schema(self) -> None:
        """Create tables if they do not exist and run one-time migrations."""
        conn = sqlite3.connect(self.db_file)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    last_name TEXT,
                    registered_at TEXT NOT NULL,
                    last_active TEXT NOT NULL,
                    is_blocked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    marketplace TEXT NOT NULL,
                    package TEXT NOT NULL,
                    photo_count INTEGER NOT NULL,
                    price INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    idempotency_key TEXT,
                    generation_status TEXT DEFAULT 'none',
                    archive_storage_key TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
                """
            )
            
            conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_idempotency ON orders(idempotency_key) WHERE idempotency_key IS NOT NULL;")
            
            # Migrate existing schema if needed (add new columns)
            self._maybe_add_idempotency_columns(conn)
            
            self._maybe_migrate_from_json(conn)
            conn.commit()
        finally:
            conn.close()
    
    def _maybe_add_idempotency_columns(self, conn: sqlite3.Connection) -> None:
        """Add idempotency columns to existing orders table if they don't exist."""
        cursor = conn.execute("PRAGMA table_info(orders)")
        columns = {row[1] for row in cursor.fetchall()}
        
        if "idempotency_key" not in columns:
            conn.execute("ALTER TABLE orders ADD COLUMN idempotency_key TEXT")
            logger.info("Added idempotency_key column to orders table")
        
        if "generation_status" not in columns:
            conn.execute("ALTER TABLE orders ADD COLUMN generation_status TEXT DEFAULT 'none'")
            logger.info("Added generation_status column to orders table")
        
        if "archive_storage_key" not in columns:
            conn.execute("ALTER TABLE orders ADD COLUMN archive_storage_key TEXT")
            logger.info("Added archive_storage_key column to orders table")
    
    def _maybe_migrate_from_json(self, conn: sqlite3.Connection) -> None:
        """
        Migrate legacy JSON data into SQLite if tables are empty.
        Safe to call multiple times; migration runs only when tables are empty.
        """
        if not self.users_file.exists() and not self.orders_file.exists():
            return
        
        cur = conn.cursor()
        user_count = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        order_count = cur.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        
        if user_count > 0 or order_count > 0:
            return
        
        try:
            if self.users_file.exists():
                content = self.users_file.read_text(encoding="utf-8")
                users_data = json.loads(content) if content else {}
                for user in users_data.values():
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO users (
                            user_id, username, first_name, last_name,
                            registered_at, last_active, is_blocked
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user.get("user_id"),
                            user.get("username"),
                            user.get("first_name"),
                            user.get("last_name"),
                            user.get("registered_at"),
                            user.get("last_active"),
                            1 if user.get("is_blocked") else 0,
                        ),
                    )
            
            if self.orders_file.exists():
                content = self.orders_file.read_text(encoding="utf-8")
                orders_data = json.loads(content) if content else {}
                for order in orders_data.values():
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO orders (
                            order_id, user_id, marketplace, package,
                            photo_count, price, status, created_at, completed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            order.get("order_id"),
                            order.get("user_id"),
                            order.get("marketplace"),
                            order.get("package"),
                            order.get("photo_count"),
                            order.get("price"),
                            order.get("status"),
                            order.get("created_at"),
                            order.get("completed_at"),
                        ),
                    )
            
            logger.info("Migrated data from JSON storage to SQLite")
        except Exception as e:
            conn.rollback()
            logger.error("Failed to migrate JSON data to SQLite: %s", e)
    
    async def _with_conn(self, func, commit: bool = False):
        """
        Execute a sync DB operation in a thread with a fresh connection.
        
        Args:
            func: Callable that receives a sqlite3.Connection
            commit: Whether to commit after execution
        """
        await self._init_db()
        
        def run():
            conn = sqlite3.connect(self.db_file)
            conn.row_factory = sqlite3.Row
            try:
                result = func(conn)
                if commit:
                    conn.commit()
                return result
            finally:
                conn.close()
        
        return await asyncio.to_thread(run)
    
    @staticmethod
    def _row_to_user(row: sqlite3.Row | None) -> Optional[dict]:
        if not row:
            return None
        data = dict(row)
        data["is_blocked"] = bool(data.get("is_blocked"))
        return data
    
    @staticmethod
    def _row_to_order(row: sqlite3.Row | None) -> Optional[dict]:
        if not row:
            return None
        return dict(row)
    
    # ==================== User Operations ====================
    
    async def register_user(
        self,
        user_id: int,
        username: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
    ) -> bool:
        """
        Register a new user or update existing user.
        
        Returns:
            True if new user, False if existing
        """
        async with self._write_lock:
            def op(conn):
                now = datetime.now().isoformat()
                cur = conn.execute(
                    "SELECT user_id FROM users WHERE user_id = ?",
                    (user_id,),
                )
                exists = cur.fetchone() is not None
                
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO users (
                            user_id, username, first_name, last_name,
                            registered_at, last_active, is_blocked
                        ) VALUES (?, ?, ?, ?, ?, ?, 0)
                        """,
                        (user_id, username, first_name, last_name, now, now),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET username = ?, first_name = ?, last_name = ?, last_active = ?
                        WHERE user_id = ?
                        """,
                        (username, first_name, last_name, now, user_id),
                    )
                
                return not exists
            
            is_new = await self._with_conn(op, commit=True)
        
        if is_new:
            logger.info("New user registered: %s (@%s)", user_id, username)
        
        return is_new
    
    async def get_user(self, user_id: int) -> Optional[dict]:
        """Get user by ID."""
        row = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        )
        return self._row_to_user(row)
    
    async def get_all_users(self) -> list[dict]:
        """Get all users."""
        rows = await self._with_conn(
            lambda conn: conn.execute("SELECT * FROM users").fetchall()
        )
        return [self._row_to_user(row) for row in rows if row]
    
    async def get_active_user_ids(self) -> list[int]:
        """Get IDs of all non-blocked users."""
        rows = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT user_id FROM users WHERE is_blocked = 0"
            ).fetchall()
        )
        return [row["user_id"] for row in rows if row]
    
    async def set_user_blocked(self, user_id: int, blocked: bool = True) -> None:
        """Mark user as blocked (e.g., when bot is blocked by user)."""
        async with self._write_lock:
            await self._with_conn(
                lambda conn: conn.execute(
                    "UPDATE users SET is_blocked = ? WHERE user_id = ?",
                    (1 if blocked else 0, user_id),
                ),
                commit=True,
            )
    
    async def delete_user_data(self, user_id: int) -> dict:
        """
        Delete all data for a user (GDPR compliance).
        
        Args:
            user_id: User ID to delete
            
        Returns:
            Dictionary with deletion stats
        """
        async with self._write_lock:
            def op(conn):
                # Count records before deletion
                order_count = conn.execute(
                    "SELECT COUNT(*) FROM orders WHERE user_id = ?",
                    (user_id,),
                ).fetchone()[0]
                
                user_exists = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ?",
                    (user_id,),
                ).fetchone() is not None
                
                # Delete orders first (due to foreign key)
                conn.execute(
                    "DELETE FROM orders WHERE user_id = ?",
                    (user_id,),
                )
                
                # Delete user
                conn.execute(
                    "DELETE FROM users WHERE user_id = ?",
                    (user_id,),
                )
                
                return {
                    "user_deleted": user_exists,
                    "orders_deleted": order_count,
                }
            
            result = await self._with_conn(op, commit=True)
        
        logger.info(
            "User data deleted: user_id=%s, user=%s, orders=%s",
            user_id,
            result["user_deleted"],
            result["orders_deleted"],
        )
        return result
    
    # ==================== Order Operations ====================
    
    async def create_order(
        self,
        user_id: int,
        marketplace: str,
        package: str,
        photo_count: int,
        price: int,
        idempotency_key: Optional[str] = None,
    ) -> str:
        """
        Create a new order.
        
        Args:
            user_id: User ID
            marketplace: Marketplace name
            package: Package key
            photo_count: Number of photos
            price: Price in rubles
            idempotency_key: Optional unique key to prevent duplicate orders
        
        Returns:
            Order ID
        """
        async with self._write_lock:
            def op(conn):
                now = datetime.now()
                order_id = f"{user_id}_{now.strftime('%Y%m%d_%H%M%S')}"
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, user_id, marketplace, package,
                        photo_count, price, status, created_at, completed_at,
                        idempotency_key, generation_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        user_id,
                        marketplace,
                        package,
                        photo_count,
                        price,
                        "paid",  # Created after payment
                        now.isoformat(),
                        None,
                        idempotency_key,
                        "none",
                    ),
                )
                return order_id
            
            order_id = await self._with_conn(op, commit=True)
        
        logger.info("Order created: %s (idempotency_key=%s)", order_id, idempotency_key)
        return order_id
    
    async def get_order_by_idempotency_key(self, idempotency_key: str) -> Optional[dict]:
        """
        Get order by idempotency key.
        Used to check for duplicate order attempts.
        
        Args:
            idempotency_key: Unique session key
            
        Returns:
            Order dict if found, None otherwise
        """
        row = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT * FROM orders WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        )
        return self._row_to_order(row)
    
    async def get_active_order_for_user(self, user_id: int) -> Optional[dict]:
        """
        Get active (non-completed, non-cancelled) order for a user.
        Used to prevent creating duplicate orders.
        
        Args:
            user_id: User ID
            
        Returns:
            Active order dict if found, None otherwise
        """
        row = await self._with_conn(
            lambda conn: conn.execute(
                """
                SELECT * FROM orders 
                WHERE user_id = ? 
                AND status NOT IN ('completed', 'cancelled')
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        )
        return self._row_to_order(row)
    
    async def acquire_generation_lock(self, order_id: str) -> bool:
        """
        Try to acquire generation lock for an order.
        Uses database-level check to prevent race conditions.
        
        Args:
            order_id: Order ID
            
        Returns:
            True if lock acquired, False if generation already in progress
        """
        async with self._write_lock:
            def op(conn):
                # Check current status
                cur = conn.execute(
                    "SELECT generation_status, status FROM orders WHERE order_id = ?",
                    (order_id,),
                )
                row = cur.fetchone()
                
                if not row:
                    return False
                
                generation_status = row["generation_status"]
                order_status = row["status"]
                
                # Already generating or completed - can't acquire lock
                if generation_status in ("in_progress", "completed"):
                    return False
                
                # Order already completed or cancelled
                if order_status in ("completed", "cancelled"):
                    return False
                
                # Acquire lock by setting generation_status
                conn.execute(
                    """
                    UPDATE orders 
                    SET generation_status = 'in_progress', status = 'generating'
                    WHERE order_id = ?
                    """,
                    (order_id,),
                )
                return True
            
            return await self._with_conn(op, commit=True)
    
    async def release_generation_lock(
        self,
        order_id: str,
        success: bool,
        archive_storage_key: Optional[str] = None,
    ) -> None:
        """
        Release generation lock and update order status.
        
        Args:
            order_id: Order ID
            success: Whether generation was successful
            archive_storage_key: Storage key for generated archive (if successful)
        """
        async with self._write_lock:
            def op(conn):
                if success:
                    conn.execute(
                        """
                        UPDATE orders 
                        SET generation_status = 'completed',
                            status = 'completed',
                            completed_at = ?,
                            archive_storage_key = ?
                        WHERE order_id = ?
                        """,
                        (datetime.now().isoformat(), archive_storage_key, order_id),
                    )
                else:
                    # On failure, reset to allow retry
                    conn.execute(
                        """
                        UPDATE orders 
                        SET generation_status = 'failed',
                            status = 'paid'
                        WHERE order_id = ?
                        """,
                        (order_id,),
                    )
            
            await self._with_conn(op, commit=True)
    
    async def get_order_archive_key(self, order_id: str) -> Optional[str]:
        """
        Get archive storage key for a completed order.
        Used to return existing archive instead of regenerating.
        
        Args:
            order_id: Order ID
            
        Returns:
            Storage key if archive exists, None otherwise
        """
        row = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT archive_storage_key FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        )
        if row and row["archive_storage_key"]:
            return row["archive_storage_key"]
        return None
    
    async def is_generation_in_progress(self, order_id: str) -> bool:
        """
        Check if generation is currently in progress for an order.
        
        Args:
            order_id: Order ID
            
        Returns:
            True if generation is in progress
        """
        row = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT generation_status FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        )
        return row is not None and row["generation_status"] == "in_progress"
    
    async def update_order_status(self, order_id: str, status: str) -> None:
        """Update order status."""
        async with self._write_lock:
            def op(conn):
                cur = conn.execute(
                    "SELECT completed_at FROM orders WHERE order_id = ?",
                    (order_id,),
                )
                row = cur.fetchone()
                if not row:
                    return
                
                completed_at = row["completed_at"]
                if status == "completed":
                    completed_at = datetime.now().isoformat()
                
                conn.execute(
                    """
                    UPDATE orders
                    SET status = ?, completed_at = ?
                    WHERE order_id = ?
                    """,
                    (status, completed_at, order_id),
                )
            
            await self._with_conn(op, commit=True)
    
    async def get_order(self, order_id: str) -> Optional[dict]:
        """Get order by ID."""
        row = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT * FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        )
        return self._row_to_order(row)
    
    async def get_user_orders(self, user_id: int) -> list[dict]:
        """Get all orders for a user."""
        rows = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
        )
        return [self._row_to_order(row) for row in rows if row]
    
    # ==================== Statistics ====================
    
    async def get_statistics(self) -> Statistics:
        """
        Get comprehensive bot statistics.
        
        Returns:
            Statistics object with all metrics
        """
        def op(conn):
            total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            
            today_prefix = f"{datetime.now().date().isoformat()}%"
            active_today = conn.execute(
                "SELECT COUNT(*) FROM users WHERE last_active LIKE ? AND is_blocked = 0",
                (today_prefix,),
            ).fetchone()[0]
            
            total_orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            
            completed_orders, total_revenue = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(price), 0) FROM orders WHERE status = 'completed'"
            ).fetchone()
            
            marketplace_stats_rows = conn.execute(
                "SELECT marketplace, COUNT(*) FROM orders GROUP BY marketplace"
            ).fetchall()
            marketplace_stats = {
                row["marketplace"] or "unknown": row[1] for row in marketplace_stats_rows
            }
            
            return Statistics(
                total_users=total_users,
                active_users_today=active_today,
                total_orders=total_orders,
                completed_orders=completed_orders,
                total_revenue=total_revenue or 0,
                marketplace_stats=marketplace_stats,
            )
        
        return await self._with_conn(op)
    
    async def get_recent_orders(self, limit: int = 10) -> list[dict]:
        """Get recent orders."""
        rows = await self._with_conn(
            lambda conn: conn.execute(
                "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return [self._row_to_order(row) for row in rows if row]


# Singleton instance
database = DatabaseService()


# Convenience functions
async def register_user(
    user_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
) -> bool:
    """Convenience function to register user."""
    return await database.register_user(user_id, username, first_name, last_name)


async def create_order(
    user_id: int,
    marketplace: str,
    package: str,
    photo_count: int,
    price: int,
    idempotency_key: Optional[str] = None,
) -> str:
    """Convenience function to create order."""
    return await database.create_order(
        user_id, marketplace, package, photo_count, price, idempotency_key
    )


async def get_order_by_idempotency_key(idempotency_key: str) -> Optional[dict]:
    """Convenience function to get order by idempotency key."""
    return await database.get_order_by_idempotency_key(idempotency_key)


async def get_active_order_for_user(user_id: int) -> Optional[dict]:
    """Convenience function to get active order for user."""
    return await database.get_active_order_for_user(user_id)


async def acquire_generation_lock(order_id: str) -> bool:
    """Convenience function to acquire generation lock."""
    return await database.acquire_generation_lock(order_id)


async def release_generation_lock(
    order_id: str,
    success: bool,
    archive_storage_key: Optional[str] = None,
) -> None:
    """Convenience function to release generation lock."""
    await database.release_generation_lock(order_id, success, archive_storage_key)


async def get_order_archive_key(order_id: str) -> Optional[str]:
    """Convenience function to get order archive key."""
    return await database.get_order_archive_key(order_id)


async def is_generation_in_progress(order_id: str) -> bool:
    """Convenience function to check if generation is in progress."""
    return await database.is_generation_in_progress(order_id)


async def update_order_status(order_id: str, status: str) -> None:
    """Convenience function to update order status."""
    await database.update_order_status(order_id, status)


async def get_statistics() -> Statistics:
    """Convenience function to get statistics."""
    return await database.get_statistics()


async def get_all_user_ids() -> list[int]:
    """Convenience function to get all active user IDs."""
    return await database.get_active_user_ids()

