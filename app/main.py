"""
Main entry point for the Polymarket Alert Bot.
Orchestrates all components and handles graceful shutdown.
"""
import asyncio
import signal
import sys
import logging
from typing import Optional

from dotenv import load_dotenv

from .utils import setup_logging
from .config import get_config
from .storage import get_storage
from .telegram_bot import get_telegram_bot
from .scheduler import get_scanner
from .detector import DropAlert
from .polymarket_markets import close_markets_client
from .polymarket_clob import close_clob_client

logger = logging.getLogger(__name__)


class Application:
    """
    Main application orchestrator.
    
    Manages:
    - Telegram bot polling
    - Market scanning loop
    - Graceful shutdown
    """
    
    def __init__(self):
        self.bot = get_telegram_bot()
        self.scanner: Optional[object] = None
        self._shutdown_event = asyncio.Event()
        self._tasks: list = []
    
    async def start(self) -> None:
        """Start all application components."""
        logger.info("=" * 60)
        logger.info("Polymarket Alert Bot starting...")
        logger.info("=" * 60)
        
        config = get_config()
        logger.info(f"Config: drop_threshold_pp={config.drop_threshold_pp}, "
                   f"drop_threshold_rel={config.drop_threshold_rel}, "
                   f"window={config.window_seconds}s, "
                   f"volume_min=${config.volume_min_usd:,.0f}, "
                   f"liquidity_min=${config.liquidity_min_usd:,.0f}")
        
        # Initialize storage
        storage = get_storage()
        stats = await storage.get_stats()
        logger.info(f"Storage initialized: {stats['price_records']} price records, "
                   f"{stats['alert_records']} alerts, "
                   f"{stats['subscribed_chats']} subscribers")
        
        # Initialize Telegram bot
        if not await self.bot.initialize():
            logger.error("Failed to initialize Telegram bot. Check TELEGRAM_BOT_TOKEN.")
            return
        
        # Create scanner with alert callback
        self.scanner = get_scanner(alert_callback=self._on_alert)
        
        # Start components
        await self.bot.start_polling()
        await self.scanner.start()
        
        logger.info("All components started successfully")
        logger.info("=" * 60)
        
        # Wait for shutdown signal
        await self._shutdown_event.wait()
    
    async def _on_alert(self, alert: DropAlert) -> None:
        """Handle detected drop alerts."""
        await self.bot.send_alert(alert)
    
    async def shutdown(self) -> None:
        """Graceful shutdown of all components."""
        logger.info("Initiating graceful shutdown...")
        
        # Stop scanner first
        if self.scanner:
            await self.scanner.stop()
        
        # Stop bot
        await self.bot.stop()
        
        # Close HTTP clients
        await close_markets_client()
        await close_clob_client()
        
        logger.info("Shutdown complete")
    
    def trigger_shutdown(self) -> None:
        """Trigger the shutdown event."""
        self._shutdown_event.set()


def setup_signal_handlers(app: Application, loop: asyncio.AbstractEventLoop) -> None:
    """Set up signal handlers for graceful shutdown."""
    
    def signal_handler(sig: signal.Signals) -> None:
        logger.info(f"Received signal {sig.name}, shutting down...")
        app.trigger_shutdown()
    
    # Handle SIGINT (Ctrl+C) and SIGTERM
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda s=sig: signal_handler(s))
        except NotImplementedError:
            # Windows doesn't support add_signal_handler
            signal.signal(sig, lambda s, f: signal_handler(signal.Signals(s)))


async def main() -> None:
    """Main async entry point."""
    # Load environment variables
    load_dotenv()
    
    # Set up logging
    setup_logging(level="INFO")
    
    # Create application
    app = Application()
    
    # Set up signal handlers
    loop = asyncio.get_event_loop()
    setup_signal_handlers(app, loop)
    
    try:
        await app.start()
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received")
    except Exception as e:
        logger.exception(f"Fatal error: {e}")
    finally:
        await app.shutdown()


def run() -> None:
    """Synchronous entry point."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    sys.exit(0)


if __name__ == "__main__":
    run()

