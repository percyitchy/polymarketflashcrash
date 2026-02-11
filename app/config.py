"""
Centralized configuration management for Polymarket Alert Bot.
Supports live updates via Telegram commands without restart.
"""
import os
import threading
from dataclasses import dataclass, field
from typing import Optional
import logging

logger = logging.getLogger(__name__)


@dataclass
class Config:
    """
    Runtime configuration with thread-safe updates.
    All numeric thresholds can be modified live via Telegram commands.
    """
    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_ids: set = field(default_factory=set)
    
    # Market Filters
    volume_min_usd: float = 10_000.0     # lowered from 30k
    liquidity_min_usd: float = 2_000.0   # lowered from 10k
    
    # Detection Thresholds
    drop_threshold_pp: float = 100.0     # percentage points - disabled (set very high)
    drop_threshold_rel: float = 30.0     # relative % drop (e.g., 30% → 21% = -30%)
    window_seconds: int = 120            # lookback window for price comparison
    min_price_before_drop: float = 0.10  # minimum YES price before drop (10¢)
    
    # Orderbook Settings
    top_n_levels: int = 50               # depth per side for liquidity calc
    
    # Rate Limiting & Dedup
    cooldown_minutes: int = 30           # min time between alerts per market
    scan_interval_seconds: int = 10      # how often to scan
    
    # API Endpoints
    clob_host: str = "https://clob.polymarket.com"
    gamma_host: str = "https://gamma-api.polymarket.com"
    
    # Builder API Auth (optional)
    builder_api_key: str = ""
    builder_secret: str = ""
    builder_passphrase: str = ""
    
    # Internal
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    
    def update(self, **kwargs) -> dict:
        """
        Thread-safe update of configuration values.
        Returns dict of changed values.
        """
        changed = {}
        with self._lock:
            for key, value in kwargs.items():
                if hasattr(self, key) and not key.startswith('_'):
                    old_value = getattr(self, key)
                    if old_value != value:
                        setattr(self, key, value)
                        changed[key] = {'old': old_value, 'new': value}
                        logger.info(f"Config updated: {key} = {value} (was {old_value})")
        return changed
    
    def get_snapshot(self) -> dict:
        """Return a snapshot of current config values."""
        with self._lock:
            return {
                'volume_min_usd': self.volume_min_usd,
                'liquidity_min_usd': self.liquidity_min_usd,
                'drop_threshold_pp': self.drop_threshold_pp,
                'drop_threshold_rel': self.drop_threshold_rel,
                'window_seconds': self.window_seconds,
                'min_price_before_drop': self.min_price_before_drop,
                'cooldown_minutes': self.cooldown_minutes,
                'scan_interval_seconds': self.scan_interval_seconds,
                'top_n_levels': self.top_n_levels,
            }


def load_config_from_env() -> Config:
    """
    Load configuration from environment variables.
    Falls back to defaults if not set.
    """
    config = Config(
        telegram_bot_token=os.getenv('TELEGRAM_BOT_TOKEN', ''),
        volume_min_usd=float(os.getenv('VOLUME_MIN_USD', '10000')),
        liquidity_min_usd=float(os.getenv('LIQUIDITY_MIN_USD', '2000')),
        drop_threshold_pp=float(os.getenv('DROP_THRESHOLD_PP', '100')),
        drop_threshold_rel=float(os.getenv('DROP_THRESHOLD_REL', '30')),
        window_seconds=int(os.getenv('WINDOW_SECONDS', '120')),
        min_price_before_drop=float(os.getenv('MIN_PRICE_BEFORE_DROP', '0.10')),
        top_n_levels=int(os.getenv('TOP_N_LEVELS', '50')),
        cooldown_minutes=int(os.getenv('COOLDOWN_MINUTES', '30')),
        scan_interval_seconds=int(os.getenv('SCAN_INTERVAL_SECONDS', '10')),
        clob_host=os.getenv('CLOB_HOST', 'https://clob.polymarket.com'),
        gamma_host=os.getenv('GAMMA_HOST', 'https://gamma-api.polymarket.com'),
        builder_api_key=os.getenv('BUILDER_API_KEY', ''),
        builder_secret=os.getenv('BUILDER_SECRET', ''),
        builder_passphrase=os.getenv('BUILDER_PASSPHRASE', ''),
    )
    
    if not config.telegram_bot_token:
        logger.warning("TELEGRAM_BOT_TOKEN not set - bot will not function")
    
    return config


# Global singleton instance
_config: Optional[Config] = None


def get_config() -> Config:
    """Get the global config instance."""
    global _config
    if _config is None:
        _config = load_config_from_env()
    return _config


def reset_config() -> None:
    """Reset config (mainly for testing)."""
    global _config
    _config = None

