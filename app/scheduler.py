"""
Async scheduler for market scanning.
Runs the detection loop without blocking Telegram polling.
"""
import asyncio
import logging
from typing import Optional, Callable, Awaitable
from datetime import datetime

from .config import get_config
from .storage import get_storage
from .polymarket_markets import get_markets_client, Market
from .polymarket_clob import get_clob_client, OrderBook
from .detector import get_detector, DropAlert

logger = logging.getLogger(__name__)


class ScanStats:
    """Statistics for a single scan cycle."""
    
    def __init__(self):
        self.start_time: float = 0
        self.end_time: float = 0
        self.markets_fetched: int = 0
        self.markets_filtered_volume: int = 0
        self.markets_filtered_liquidity: int = 0
        self.markets_filtered_orderbook: int = 0
        self.markets_processed: int = 0
        self.alerts_triggered: int = 0
        self.errors: int = 0
    
    @property
    def duration_ms(self) -> int:
        return int((self.end_time - self.start_time) * 1000)
    
    def log_summary(self) -> None:
        logger.info(
            f"Scan complete: {self.markets_processed} processed, "
            f"{self.alerts_triggered} alerts | "
            f"Skipped: {self.markets_filtered_volume} volume, "
            f"{self.markets_filtered_liquidity} liquidity, "
            f"{self.markets_filtered_orderbook} orderbook | "
            f"Errors: {self.errors} | "
            f"Duration: {self.duration_ms}ms"
        )


class MarketScanner:
    """
    Async market scanner that runs detection on a configurable interval.
    
    Flow:
    1. Fetch active markets from Gamma API
    2. Filter by volume threshold
    3. Fetch orderbooks for eligible markets
    4. Filter by liquidity threshold
    5. Run drop detection on each market
    6. Send alerts via callback
    """
    
    def __init__(
        self,
        alert_callback: Optional[Callable[[DropAlert], Awaitable[None]]] = None
    ):
        self.config = get_config()
        self.storage = get_storage()
        self.markets_client = get_markets_client()
        self.clob_client = get_clob_client()
        self.detector = get_detector()
        self.alert_callback = alert_callback
        
        self._running = False
        self._scan_task: Optional[asyncio.Task] = None
        self._last_scan_stats: Optional[ScanStats] = None
    
    async def start(self) -> None:
        """Start the scanning loop."""
        if self._running:
            logger.warning("Scanner already running")
            return
        
        self._running = True
        self._scan_task = asyncio.create_task(self._scan_loop())
        logger.info("Market scanner started")
    
    async def stop(self) -> None:
        """Stop the scanning loop gracefully."""
        self._running = False
        
        if self._scan_task:
            self._scan_task.cancel()
            try:
                await self._scan_task
            except asyncio.CancelledError:
                pass
            self._scan_task = None
        
        logger.info("Market scanner stopped")
    
    async def _scan_loop(self) -> None:
        """Main scanning loop."""
        logger.info(f"Scan loop started, interval={self.config.scan_interval_seconds}s")
        
        while self._running:
            try:
                await self._run_scan_cycle()
                
                # Periodic cleanup
                await self.storage.cleanup_old_data(max_age_hours=24)
                
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception(f"Error in scan cycle: {e}")
            
            # Wait for next scan
            if self._running:
                await asyncio.sleep(self.config.scan_interval_seconds)
    
    async def _run_scan_cycle(self) -> ScanStats:
        """Execute a single scan cycle."""
        stats = ScanStats()
        stats.start_time = datetime.utcnow().timestamp()
        
        config = get_config()
        
        # Step 1: Fetch markets
        try:
            markets = await self.markets_client.fetch_active_markets(
                min_volume_usd=config.volume_min_usd
            )
            stats.markets_fetched = len(markets)
        except Exception as e:
            logger.error(f"Failed to fetch markets: {e}")
            stats.errors += 1
            stats.end_time = datetime.utcnow().timestamp()
            return stats
        
        if not markets:
            logger.info("No eligible markets found")
            stats.end_time = datetime.utcnow().timestamp()
            return stats
        
        # Step 2: Fetch orderbooks in batches
        token_ids = [m.yes_token_id for m in markets if m.yes_token_id]
        token_to_market = {m.yes_token_id: m for m in markets}
        
        try:
            orderbooks = await self.clob_client.fetch_orderbooks_batch(token_ids)
        except Exception as e:
            logger.error(f"Failed to fetch orderbooks: {e}")
            stats.errors += 1
            stats.end_time = datetime.utcnow().timestamp()
            return stats
        
        # Step 3: Process each market
        alerts = []
        
        for token_id, orderbook in orderbooks.items():
            market = token_to_market.get(token_id)
            if not market:
                continue
            
            try:
                alert = await self._process_market(
                    market, orderbook, stats
                )
                if alert:
                    alerts.append(alert)
                    stats.alerts_triggered += 1
                    
            except Exception as e:
                logger.error(f"Error processing market {market.title}: {e}")
                stats.errors += 1
        
        # Step 4: Send alerts
        if alerts and self.alert_callback:
            for alert in alerts:
                try:
                    await self.alert_callback(alert)
                except Exception as e:
                    logger.error(f"Failed to send alert: {e}")
                    stats.errors += 1
        
        stats.end_time = datetime.utcnow().timestamp()
        self._last_scan_stats = stats
        stats.log_summary()
        
        return stats
    
    async def _process_market(
        self,
        market: Market,
        orderbook: OrderBook,
        stats: ScanStats
    ) -> Optional[DropAlert]:
        """Process a single market for drop detection."""
        config = get_config()
        
        # Check orderbook validity
        is_valid, reason = await self.detector.check_orderbook_validity(orderbook)
        if not is_valid:
            logger.debug(f"Skipping {market.title}: {reason}")
            stats.markets_filtered_orderbook += 1
            return None
        
        # Check liquidity filter
        passes_liquidity, liquidity_usd, reason = await self.detector.check_liquidity_filter(
            orderbook
        )
        if not passes_liquidity:
            logger.debug(f"Skipping {market.title}: {reason}")
            stats.markets_filtered_liquidity += 1
            return None
        
        stats.markets_processed += 1
        
        # Run detection
        alert = await self.detector.process_orderbook(
            orderbook=orderbook,
            market_title=market.title,
            market_url=market.url,
            volume_usd=market.volume_usd
        )
        
        return alert
    
    @property
    def last_scan_stats(self) -> Optional[ScanStats]:
        """Get stats from the most recent scan."""
        return self._last_scan_stats
    
    @property
    def is_running(self) -> bool:
        """Check if scanner is running."""
        return self._running


# Module-level scanner instance
_scanner: Optional[MarketScanner] = None


def get_scanner(
    alert_callback: Optional[Callable[[DropAlert], Awaitable[None]]] = None
) -> MarketScanner:
    """Get the global scanner instance."""
    global _scanner
    if _scanner is None:
        _scanner = MarketScanner(alert_callback=alert_callback)
    elif alert_callback and _scanner.alert_callback is None:
        _scanner.alert_callback = alert_callback
    return _scanner


async def close_scanner() -> None:
    """Close the global scanner."""
    global _scanner
    if _scanner:
        await _scanner.stop()
        _scanner = None

