"""
Telegram bot for alerts and configuration management.
Uses python-telegram-bot v22+ with async support.
"""
import logging
import asyncio
from typing import Optional, Callable

from telegram import Update, Bot
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)
from telegram.constants import ParseMode

from .config import get_config
from .storage import get_storage
from .detector import DropAlert
from .utils import (
    format_usd,
    validate_positive_number,
    validate_positive_int,
)

logger = logging.getLogger(__name__)


# Alert message template
ALERT_TEMPLATE = """🔻 <b>Polymarket Drop Alert</b>

<b>Market:</b> {market_title}
<b>YES price:</b> {from_pct}% → {to_pct}%
<b>Δ:</b> {delta_pp}pp ({delta_rel}%)

<b>Best Ask:</b> {best_ask} ({ask_liquidity})
<b>Best Bid:</b> {best_bid} ({bid_liquidity})

<b>Volume:</b> {volume_usd}
<b>Liquidity:</b> {liquidity_usd}

<b>Link:</b>
{market_url}
"""


class TelegramBot:
    """
    Telegram bot for Polymarket drop alerts.
    
    Commands:
    - /start: Subscribe to alerts
    - /stop: Unsubscribe from alerts
    - /status: Show current config and stats
    - /set_threshold_pp X: Set percentage point threshold
    - /set_threshold_rel X: Set relative % threshold
    - /set_window X: Set lookback window in seconds
    - /set_volume_min X: Set minimum volume filter
    - /set_liquidity_min X: Set minimum liquidity filter
    - /set_cooldown X: Set cooldown in minutes
    """
    
    def __init__(self):
        self.config = get_config()
        self.storage = get_storage()
        self.application: Optional[Application] = None
        self._bot: Optional[Bot] = None
        self._running = False
        
    async def initialize(self) -> bool:
        """Initialize the bot application."""
        if not self.config.telegram_bot_token:
            logger.error("TELEGRAM_BOT_TOKEN not configured")
            return False
        
        try:
            # Build application using ApplicationBuilder
            builder = ApplicationBuilder()
            builder.token(self.config.telegram_bot_token)
            self.application = builder.build()
            
            # Register command handlers
            self._register_handlers()
            
            # Store bot reference for sending messages
            self._bot = self.application.bot
            
            logger.info("Telegram bot initialized successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to initialize Telegram bot: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def _register_handlers(self) -> None:
        """Register command handlers."""
        handlers = [
            CommandHandler("start", self._cmd_start),
            CommandHandler("stop", self._cmd_stop),
            CommandHandler("status", self._cmd_status),
            CommandHandler("set_threshold_pp", self._cmd_set_threshold_pp),
            CommandHandler("set_threshold_rel", self._cmd_set_threshold_rel),
            CommandHandler("set_window", self._cmd_set_window),
            CommandHandler("set_volume_min", self._cmd_set_volume_min),
            CommandHandler("set_liquidity_min", self._cmd_set_liquidity_min),
            CommandHandler("set_cooldown", self._cmd_set_cooldown),
            CommandHandler("help", self._cmd_help),
        ]
        
        for handler in handlers:
            self.application.add_handler(handler)
    
    async def start_polling(self) -> None:
        """Start the bot polling loop."""
        if not self.application:
            logger.error("Bot not initialized, call initialize() first")
            return
        
        self._running = True
        
        # Initialize and start the application
        await self.application.initialize()
        await self.application.start()
        
        # Start polling for updates
        if self.application.updater:
            await self.application.updater.start_polling(
                drop_pending_updates=True,
                allowed_updates=Update.ALL_TYPES
            )
        
        logger.info("Telegram bot polling started")
    
    async def stop(self) -> None:
        """Stop the bot gracefully."""
        self._running = False
        if self.application:
            try:
                if self.application.updater and self.application.updater.running:
                    await self.application.updater.stop()
                if self.application.running:
                    await self.application.stop()
                await self.application.shutdown()
                logger.info("Telegram bot stopped")
            except Exception as e:
                logger.warning(f"Error during bot shutdown: {e}")
    
    async def send_alert(self, alert: DropAlert) -> int:
        """
        Send a drop alert to all subscribed chats.
        Returns number of successful sends.
        """
        if not self._bot:
            logger.error("Bot not initialized")
            return 0
        
        message = ALERT_TEMPLATE.format(
            market_title=self._escape_html(alert.market_title),
            from_pct=alert.from_pct,
            to_pct=alert.to_pct,
            delta_pp=alert.delta_pp_str,
            delta_rel=alert.delta_rel_str,
            best_ask=alert.best_ask_cents,
            ask_liquidity=format_usd(alert.ask_liquidity_usd),
            best_bid=alert.best_bid_cents,
            bid_liquidity=format_usd(alert.bid_liquidity_usd),
            volume_usd=format_usd(alert.volume_usd),
            liquidity_usd=format_usd(alert.liquidity_usd),
            market_url=alert.market_url,
        )
        
        chat_ids = await self.storage.get_subscribed_chats()
        
        if not chat_ids:
            logger.warning("No subscribed chats to send alert to")
            return 0
        
        success_count = 0
        
        for chat_id in chat_ids:
            try:
                await self._bot.send_message(
                    chat_id=chat_id,
                    text=message,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=False,
                )
                success_count += 1
                logger.debug(f"Alert sent to chat {chat_id}")
                
            except Exception as e:
                logger.error(f"Failed to send alert to chat {chat_id}: {e}")
        
        logger.info(f"Alert sent to {success_count}/{len(chat_ids)} chats")
        return success_count
    
    @staticmethod
    def _escape_html(text: str) -> str:
        """Escape HTML special characters."""
        return (
            text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
    
    # Command Handlers
    
    async def _cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /start command - subscribe to alerts."""
        chat_id = update.effective_chat.id
        
        is_new = await self.storage.add_chat_id(chat_id)
        
        if is_new:
            message = (
                "✅ <b>Subscribed to Polymarket Drop Alerts!</b>\n\n"
                "You'll receive notifications when sharp price drops are detected.\n\n"
                "Commands:\n"
                "/status - View current settings\n"
                "/stop - Unsubscribe\n"
                "/help - Show all commands"
            )
            logger.info(f"New subscription: chat_id={chat_id}")
        else:
            message = "ℹ️ You're already subscribed. Use /status to view settings."
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def _cmd_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /stop command - unsubscribe from alerts."""
        chat_id = update.effective_chat.id
        
        removed = await self.storage.remove_chat_id(chat_id)
        
        if removed:
            message = "🛑 <b>Unsubscribed from alerts.</b>\nUse /start to subscribe again."
            logger.info(f"Unsubscribed: chat_id={chat_id}")
        else:
            message = "ℹ️ You weren't subscribed."
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def _cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /status command - show current config and stats."""
        config = get_config()
        stats = await self.storage.get_stats()
        
        message = (
            "📊 <b>Polymarket Alert Bot Status</b>\n\n"
            f"<b>Detection Settings:</b>\n"
            f"• Drop threshold: {config.drop_threshold_rel}% relative\n"
            f"• Min price before drop: {config.min_price_before_drop:.0%}\n"
            f"• Window: {config.window_seconds}s\n"
            f"• Cooldown: {config.cooldown_minutes}min\n\n"
            f"<b>Filters:</b>\n"
            f"• Min volume: {format_usd(config.volume_min_usd)}\n"
            f"• Min liquidity: {format_usd(config.liquidity_min_usd)}\n"
            f"• Orderbook depth: {config.top_n_levels} levels\n\n"
            f"<b>Stats:</b>\n"
            f"• Price records: {stats['price_records']:,}\n"
            f"• Alerts sent: {stats['alert_records']:,}\n"
            f"• Markets tracked: {stats['unique_tokens']:,}\n"
            f"• Subscribed chats: {stats['subscribed_chats']}"
        )
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)
    
    async def _cmd_set_threshold_pp(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_threshold_pp X command."""
        await self._handle_set_command(
            update, context,
            param_name="drop_threshold_pp",
            display_name="Drop threshold (pp)",
            validator=validate_positive_number,
            unit="pp"
        )
    
    async def _cmd_set_threshold_rel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_threshold_rel X command."""
        await self._handle_set_command(
            update, context,
            param_name="drop_threshold_rel",
            display_name="Drop threshold (relative)",
            validator=validate_positive_number,
            unit="%"
        )
    
    async def _cmd_set_window(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_window X command."""
        await self._handle_set_command(
            update, context,
            param_name="window_seconds",
            display_name="Lookback window",
            validator=validate_positive_int,
            unit="s"
        )
    
    async def _cmd_set_volume_min(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_volume_min X command."""
        await self._handle_set_command(
            update, context,
            param_name="volume_min_usd",
            display_name="Min volume",
            validator=validate_positive_number,
            unit="USD"
        )
    
    async def _cmd_set_liquidity_min(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_liquidity_min X command."""
        await self._handle_set_command(
            update, context,
            param_name="liquidity_min_usd",
            display_name="Min liquidity",
            validator=validate_positive_number,
            unit="USD"
        )
    
    async def _cmd_set_cooldown(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /set_cooldown X command."""
        await self._handle_set_command(
            update, context,
            param_name="cooldown_minutes",
            display_name="Cooldown",
            validator=validate_positive_int,
            unit="min"
        )
    
    async def _handle_set_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        param_name: str,
        display_name: str,
        validator: Callable,
        unit: str
    ) -> None:
        """Generic handler for set commands."""
        config = get_config()
        
        if not context.args:
            current = getattr(config, param_name)
            await update.message.reply_text(
                f"ℹ️ Current {display_name}: {current}{unit}\n"
                f"Usage: /set_{param_name.replace('_', '_')} <value>"
            )
            return
        
        value_str = context.args[0]
        success, parsed_value, error = validator(value_str, display_name)
        
        if not success:
            await update.message.reply_text(f"❌ {error}")
            return
        
        old_value = getattr(config, param_name)
        config.update(**{param_name: parsed_value})
        
        await update.message.reply_text(
            f"✅ {display_name} updated: {old_value}{unit} → {parsed_value}{unit}"
        )
        logger.info(f"Config updated via Telegram: {param_name}={parsed_value}")
    
    async def _cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle /help command."""
        message = (
            "📖 <b>Polymarket Alert Bot Commands</b>\n\n"
            "<b>Subscription:</b>\n"
            "/start - Subscribe to alerts\n"
            "/stop - Unsubscribe\n"
            "/status - View settings and stats\n\n"
            "<b>Configuration:</b>\n"
            "/set_threshold_pp X - Set drop threshold in percentage points\n"
            "/set_threshold_rel X - Set relative drop threshold (%)\n"
            "/set_window X - Set lookback window (seconds)\n"
            "/set_volume_min X - Set minimum market volume (USD)\n"
            "/set_liquidity_min X - Set minimum liquidity (USD)\n"
            "/set_cooldown X - Set alert cooldown (minutes)\n\n"
            "<b>Detection Logic:</b>\n"
            "Alerts trigger when YES price drops by:\n"
            "• ≥ threshold_pp percentage points, OR\n"
            "• ≥ threshold_rel% relative change\n\n"
            "Only <b>downward</b> moves trigger alerts."
        )
        
        await update.message.reply_text(message, parse_mode=ParseMode.HTML)


# Module-level bot instance
_bot: Optional[TelegramBot] = None


def get_telegram_bot() -> TelegramBot:
    """Get the global Telegram bot instance."""
    global _bot
    if _bot is None:
        _bot = TelegramBot()
    return _bot


async def close_telegram_bot() -> None:
    """Close the global Telegram bot."""
    global _bot
    if _bot:
        await _bot.stop()
        _bot = None
