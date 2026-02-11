"""
Storage layer using SQLite for price history and alert deduplication.
Thread-safe and async-compatible.
"""
import sqlite3
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, List, Tuple
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class PricePoint:
    """A single price observation."""
    token_id: str
    mid_price: float          # decimal 0-1
    liquidity_usd: float
    timestamp: float          # Unix timestamp
    

@dataclass
class AlertRecord:
    """Record of a sent alert for deduplication."""
    token_id: str
    market_title: str
    from_price: float
    to_price: float
    delta_pp: float
    delta_rel: float
    timestamp: float


class Storage:
    """
    SQLite-based storage for price history and alert tracking.
    Uses write-ahead logging for better concurrent access.
    """
    
    def __init__(self, db_path: str = "polymarket_alerts.db"):
        self.db_path = db_path
        self._local = None
        self._init_db()
        
    def _get_connection(self) -> sqlite3.Connection:
        """Get a thread-local database connection."""
        # Create new connection for each call (simpler thread safety)
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
    
    @contextmanager
    def _conn(self):
        """Context manager for database connections."""
        conn = self._get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    
    def _init_db(self) -> None:
        """Initialize database schema."""
        with self._conn() as conn:
            # Price history table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_id TEXT NOT NULL,
                    mid_price REAL NOT NULL,
                    liquidity_usd REAL NOT NULL,
                    timestamp REAL NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Index for efficient lookups
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_price_history_token_ts 
                ON price_history(token_id, timestamp DESC)
            """)
            
            # Alert history table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_id TEXT NOT NULL,
                    market_title TEXT NOT NULL,
                    from_price REAL NOT NULL,
                    to_price REAL NOT NULL,
                    delta_pp REAL NOT NULL,
                    delta_rel REAL NOT NULL,
                    timestamp REAL NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Index for cooldown checks
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_alert_history_token_ts 
                ON alert_history(token_id, timestamp DESC)
            """)
            
            # Subscribed chat IDs
            conn.execute("""
                CREATE TABLE IF NOT EXISTS subscribed_chats (
                    chat_id INTEGER PRIMARY KEY,
                    subscribed_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            logger.info(f"Database initialized at {self.db_path}")
    
    async def store_price(self, price_point: PricePoint) -> None:
        """Store a price observation."""
        def _store():
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO price_history (token_id, mid_price, liquidity_usd, timestamp)
                    VALUES (?, ?, ?, ?)
                    """,
                    (price_point.token_id, price_point.mid_price, 
                     price_point.liquidity_usd, price_point.timestamp)
                )
        
        await asyncio.get_event_loop().run_in_executor(None, _store)
    
    async def store_prices_batch(self, price_points: List[PricePoint]) -> None:
        """Store multiple price observations in a single transaction."""
        if not price_points:
            return
            
        def _store_batch():
            with self._conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO price_history (token_id, mid_price, liquidity_usd, timestamp)
                    VALUES (?, ?, ?, ?)
                    """,
                    [(p.token_id, p.mid_price, p.liquidity_usd, p.timestamp) 
                     for p in price_points]
                )
        
        await asyncio.get_event_loop().run_in_executor(None, _store_batch)
        logger.debug(f"Stored {len(price_points)} price points")
    
    async def get_price_history(
        self, 
        token_id: str, 
        window_seconds: int
    ) -> List[PricePoint]:
        """Get price history for a token within the time window."""
        def _get():
            cutoff = datetime.utcnow().timestamp() - window_seconds
            with self._conn() as conn:
                cursor = conn.execute(
                    """
                    SELECT token_id, mid_price, liquidity_usd, timestamp
                    FROM price_history
                    WHERE token_id = ? AND timestamp >= ?
                    ORDER BY timestamp ASC
                    """,
                    (token_id, cutoff)
                )
                return [
                    PricePoint(
                        token_id=row['token_id'],
                        mid_price=row['mid_price'],
                        liquidity_usd=row['liquidity_usd'],
                        timestamp=row['timestamp']
                    )
                    for row in cursor.fetchall()
                ]
        
        return await asyncio.get_event_loop().run_in_executor(None, _get)
    
    async def get_oldest_price_in_window(
        self, 
        token_id: str, 
        window_seconds: int
    ) -> Optional[PricePoint]:
        """Get the oldest price point within the window for comparison."""
        def _get():
            cutoff = datetime.utcnow().timestamp() - window_seconds
            with self._conn() as conn:
                cursor = conn.execute(
                    """
                    SELECT token_id, mid_price, liquidity_usd, timestamp
                    FROM price_history
                    WHERE token_id = ? AND timestamp >= ?
                    ORDER BY timestamp ASC
                    LIMIT 1
                    """,
                    (token_id, cutoff)
                )
                row = cursor.fetchone()
                if row:
                    return PricePoint(
                        token_id=row['token_id'],
                        mid_price=row['mid_price'],
                        liquidity_usd=row['liquidity_usd'],
                        timestamp=row['timestamp']
                    )
                return None
        
        return await asyncio.get_event_loop().run_in_executor(None, _get)
    
    async def record_alert(self, alert: AlertRecord) -> None:
        """Record that an alert was sent."""
        def _record():
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO alert_history 
                    (token_id, market_title, from_price, to_price, delta_pp, delta_rel, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (alert.token_id, alert.market_title, alert.from_price, 
                     alert.to_price, alert.delta_pp, alert.delta_rel, alert.timestamp)
                )
        
        await asyncio.get_event_loop().run_in_executor(None, _record)
        logger.info(f"Recorded alert for {alert.market_title}")
    
    async def check_cooldown(self, token_id: str, cooldown_minutes: int) -> bool:
        """
        Check if we're still in cooldown for this token.
        Returns True if alert should be suppressed.
        """
        def _check():
            cutoff = datetime.utcnow().timestamp() - (cooldown_minutes * 60)
            with self._conn() as conn:
                cursor = conn.execute(
                    """
                    SELECT COUNT(*) as cnt
                    FROM alert_history
                    WHERE token_id = ? AND timestamp >= ?
                    """,
                    (token_id, cutoff)
                )
                row = cursor.fetchone()
                return row['cnt'] > 0
        
        return await asyncio.get_event_loop().run_in_executor(None, _check)
    
    async def get_last_alert(self, token_id: str) -> Optional[AlertRecord]:
        """Get the most recent alert for a token."""
        def _get():
            with self._conn() as conn:
                cursor = conn.execute(
                    """
                    SELECT token_id, market_title, from_price, to_price, 
                           delta_pp, delta_rel, timestamp
                    FROM alert_history
                    WHERE token_id = ?
                    ORDER BY timestamp DESC
                    LIMIT 1
                    """,
                    (token_id,)
                )
                row = cursor.fetchone()
                if row:
                    return AlertRecord(
                        token_id=row['token_id'],
                        market_title=row['market_title'],
                        from_price=row['from_price'],
                        to_price=row['to_price'],
                        delta_pp=row['delta_pp'],
                        delta_rel=row['delta_rel'],
                        timestamp=row['timestamp']
                    )
                return None
        
        return await asyncio.get_event_loop().run_in_executor(None, _get)
    
    async def add_chat_id(self, chat_id: int) -> bool:
        """Add a chat ID to subscriptions. Returns True if newly added."""
        def _add():
            with self._conn() as conn:
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO subscribed_chats (chat_id) VALUES (?)",
                        (chat_id,)
                    )
                    return conn.total_changes > 0
                except Exception:
                    return False
        
        return await asyncio.get_event_loop().run_in_executor(None, _add)
    
    async def remove_chat_id(self, chat_id: int) -> bool:
        """Remove a chat ID from subscriptions."""
        def _remove():
            with self._conn() as conn:
                conn.execute(
                    "DELETE FROM subscribed_chats WHERE chat_id = ?",
                    (chat_id,)
                )
                return conn.total_changes > 0
        
        return await asyncio.get_event_loop().run_in_executor(None, _remove)
    
    async def get_subscribed_chats(self) -> List[int]:
        """Get all subscribed chat IDs."""
        def _get():
            with self._conn() as conn:
                cursor = conn.execute("SELECT chat_id FROM subscribed_chats")
                return [row['chat_id'] for row in cursor.fetchall()]
        
        return await asyncio.get_event_loop().run_in_executor(None, _get)
    
    async def cleanup_old_data(self, max_age_hours: int = 24) -> int:
        """Remove price history older than max_age_hours. Returns rows deleted."""
        def _cleanup():
            cutoff = datetime.utcnow().timestamp() - (max_age_hours * 3600)
            with self._conn() as conn:
                conn.execute(
                    "DELETE FROM price_history WHERE timestamp < ?",
                    (cutoff,)
                )
                return conn.total_changes
        
        deleted = await asyncio.get_event_loop().run_in_executor(None, _cleanup)
        if deleted > 0:
            logger.info(f"Cleaned up {deleted} old price records")
        return deleted
    
    async def get_stats(self) -> dict:
        """Get storage statistics."""
        def _stats():
            with self._conn() as conn:
                price_count = conn.execute(
                    "SELECT COUNT(*) FROM price_history"
                ).fetchone()[0]
                
                alert_count = conn.execute(
                    "SELECT COUNT(*) FROM alert_history"
                ).fetchone()[0]
                
                unique_tokens = conn.execute(
                    "SELECT COUNT(DISTINCT token_id) FROM price_history"
                ).fetchone()[0]
                
                chat_count = conn.execute(
                    "SELECT COUNT(*) FROM subscribed_chats"
                ).fetchone()[0]
                
                return {
                    'price_records': price_count,
                    'alert_records': alert_count,
                    'unique_tokens': unique_tokens,
                    'subscribed_chats': chat_count,
                }
        
        return await asyncio.get_event_loop().run_in_executor(None, _stats)


# Global storage instance
_storage: Optional[Storage] = None


def get_storage(db_path: str = "polymarket_alerts.db") -> Storage:
    """Get the global storage instance."""
    global _storage
    if _storage is None:
        _storage = Storage(db_path)
    return _storage


def reset_storage() -> None:
    """Reset storage (mainly for testing)."""
    global _storage
    _storage = None

