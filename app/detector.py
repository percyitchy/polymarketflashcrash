"""
Drop detection logic for Polymarket price movements.
Analyzes orderbook-derived prices and triggers alerts for sharp negative moves.
"""
import logging
from dataclasses import dataclass
from typing import Optional, List
from datetime import datetime

from .config import get_config
from .storage import Storage, PricePoint, AlertRecord, get_storage
from .polymarket_clob import OrderBook

logger = logging.getLogger(__name__)


@dataclass
class DropAlert:
    """Detected price drop event."""
    token_id: str
    market_title: str
    market_url: str
    from_price: float       # decimal 0-1
    to_price: float         # decimal 0-1
    delta_pp: float         # percentage points change
    delta_rel: float        # relative percentage change
    volume_usd: float
    liquidity_usd: float
    best_bid: float         # best bid price (decimal 0-1)
    best_ask: float         # best ask price (decimal 0-1)
    bid_liquidity_usd: float  # liquidity at best bid
    ask_liquidity_usd: float  # liquidity at best ask
    timestamp: float
    
    @property
    def from_pct(self) -> str:
        """From price as percentage string."""
        return f"{self.from_price * 100:.1f}"
    
    @property
    def to_pct(self) -> str:
        """To price as percentage string."""
        return f"{self.to_price * 100:.1f}"
    
    @property
    def delta_pp_str(self) -> str:
        """Delta in percentage points with sign."""
        return f"{self.delta_pp:+.1f}"
    
    @property
    def delta_rel_str(self) -> str:
        """Relative delta as percentage with sign."""
        return f"{self.delta_rel:+.1f}"
    
    @property
    def best_bid_cents(self) -> str:
        """Best bid in cents."""
        return f"{self.best_bid * 100:.0f}¢"
    
    @property
    def best_ask_cents(self) -> str:
        """Best ask in cents."""
        return f"{self.best_ask * 100:.0f}¢"


class DropDetector:
    """
    Detects sharp negative price movements in Polymarket orderbooks.
    
    Detection logic:
    1. Compare current mid_price to oldest price in window
    2. Alert if either threshold is breached (pp OR relative)
    3. Only negative moves trigger alerts
    4. Respects cooldown to prevent spam
    """
    
    def __init__(self, storage: Optional[Storage] = None):
        self.storage = storage or get_storage()
        
    async def process_orderbook(
        self,
        orderbook: OrderBook,
        market_title: str,
        market_url: str,
        volume_usd: float
    ) -> Optional[DropAlert]:
        """
        Process an orderbook update and check for drop conditions.
        
        Returns DropAlert if conditions are met, None otherwise.
        """
        config = get_config()
        
        # Calculate mid price from orderbook
        mid_price = orderbook.mid_price
        if mid_price is None:
            logger.debug(f"Skipping {market_title}: missing bid or ask")
            return None
        
        # Calculate orderbook liquidity
        liquidity_usd = orderbook.calculate_liquidity_usd(config.top_n_levels)
        
        # Store current price point
        current_point = PricePoint(
            token_id=orderbook.token_id,
            mid_price=mid_price,
            liquidity_usd=liquidity_usd,
            timestamp=orderbook.timestamp
        )
        await self.storage.store_price(current_point)
        
        # Get comparison price (oldest in window)
        previous_point = await self.storage.get_oldest_price_in_window(
            orderbook.token_id,
            config.window_seconds
        )
        
        if previous_point is None:
            logger.debug(f"No historical price for {market_title}, first observation")
            return None
        
        # Calculate price changes
        delta_pp = (mid_price - previous_point.mid_price) * 100
        
        # Avoid division by zero
        if previous_point.mid_price > 0:
            delta_rel = ((mid_price - previous_point.mid_price) / previous_point.mid_price) * 100
        else:
            delta_rel = 0.0
        
        # CRITICAL: Only process NEGATIVE moves
        if delta_pp >= 0:
            return None
        
        # Check minimum price before drop (ignore low-probability markets)
        if previous_point.mid_price < config.min_price_before_drop:
            logger.debug(
                f"Skipping {market_title}: price before drop {previous_point.mid_price:.1%} "
                f"< min {config.min_price_before_drop:.0%}"
            )
            return None
        
        # Check if drop exceeds thresholds
        # Note: thresholds are positive numbers, deltas are negative
        pp_triggered = delta_pp <= -config.drop_threshold_pp
        rel_triggered = delta_rel <= -config.drop_threshold_rel
        
        if not (pp_triggered or rel_triggered):
            return None
        
        # Check cooldown
        in_cooldown = await self.storage.check_cooldown(
            orderbook.token_id,
            config.cooldown_minutes
        )
        
        if in_cooldown:
            logger.info(
                f"Drop detected for {market_title} but in cooldown: "
                f"{delta_pp:+.1f}pp ({delta_rel:+.1f}%)"
            )
            return None
        
        # Create alert with orderbook data
        alert = DropAlert(
            token_id=orderbook.token_id,
            market_title=market_title,
            market_url=market_url,
            from_price=previous_point.mid_price,
            to_price=mid_price,
            delta_pp=delta_pp,
            delta_rel=delta_rel,
            volume_usd=volume_usd,
            liquidity_usd=liquidity_usd,
            best_bid=orderbook.best_bid or 0.0,
            best_ask=orderbook.best_ask or 0.0,
            bid_liquidity_usd=orderbook.best_bid_liquidity_usd,
            ask_liquidity_usd=orderbook.best_ask_liquidity_usd,
            timestamp=orderbook.timestamp
        )
        
        logger.warning(
            f"🔻 DROP DETECTED: {market_title} | "
            f"{alert.from_pct}% → {alert.to_pct}% | "
            f"{delta_pp:+.1f}pp ({delta_rel:+.1f}%)"
        )
        
        # Record alert to prevent duplicates
        await self.storage.record_alert(AlertRecord(
            token_id=orderbook.token_id,
            market_title=market_title,
            from_price=previous_point.mid_price,
            to_price=mid_price,
            delta_pp=delta_pp,
            delta_rel=delta_rel,
            timestamp=orderbook.timestamp
        ))
        
        return alert
    
    async def check_liquidity_filter(
        self, 
        orderbook: OrderBook
    ) -> tuple[bool, float, str]:
        """
        Check if orderbook meets minimum liquidity requirement.
        
        Returns (passes_filter, liquidity_usd, reason).
        """
        config = get_config()
        liquidity_usd = orderbook.calculate_liquidity_usd(config.top_n_levels)
        
        if liquidity_usd < config.liquidity_min_usd:
            return (
                False, 
                liquidity_usd, 
                f"Low liquidity: ${liquidity_usd:,.0f} < ${config.liquidity_min_usd:,.0f}"
            )
        
        return True, liquidity_usd, ""
    
    async def check_orderbook_validity(
        self, 
        orderbook: OrderBook
    ) -> tuple[bool, str]:
        """
        Check if orderbook has valid bid/ask for mid-price calculation.
        
        Returns (is_valid, reason).
        """
        if orderbook.best_bid is None:
            return False, "No bids in orderbook"
        if orderbook.best_ask is None:
            return False, "No asks in orderbook"
        if orderbook.best_bid >= orderbook.best_ask:
            return False, f"Crossed book: bid {orderbook.best_bid} >= ask {orderbook.best_ask}"
        return True, ""


# Module-level detector instance
_detector: Optional[DropDetector] = None


def get_detector() -> DropDetector:
    """Get the global detector instance."""
    global _detector
    if _detector is None:
        _detector = DropDetector()
    return _detector


def reset_detector() -> None:
    """Reset detector (mainly for testing)."""
    global _detector
    _detector = None

