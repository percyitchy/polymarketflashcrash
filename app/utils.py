"""
Utility functions for the Polymarket Alert Bot.
"""
import logging
import sys
from datetime import datetime
from typing import Optional


def setup_logging(level: str = "INFO") -> None:
    """
    Configure structured logging for the application.
    """
    log_level = getattr(logging, level.upper(), logging.INFO)
    
    # Create formatter with structured output
    formatter = logging.Formatter(
        fmt='%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    
    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(log_level)
    
    # Root logger config
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.handlers.clear()
    root_logger.addHandler(console_handler)
    
    # Reduce noise from third-party libraries
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    logging.getLogger('telegram').setLevel(logging.WARNING)
    logging.getLogger('apscheduler').setLevel(logging.WARNING)


def format_usd(value: float) -> str:
    """Format a number as USD with commas."""
    if value >= 1_000_000:
        return f"${value/1_000_000:.2f}M"
    elif value >= 1_000:
        return f"${value/1_000:.1f}K"
    else:
        return f"${value:.2f}"


def format_percent(value: float, decimals: int = 2) -> str:
    """Format a decimal (0-1) as percentage string."""
    return f"{value * 100:.{decimals}f}%"


def format_pp(value: float, decimals: int = 1) -> str:
    """Format percentage points with sign."""
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.{decimals}f}pp"


def format_rel_percent(value: float, decimals: int = 1) -> str:
    """Format relative percentage change with sign."""
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.{decimals}f}%"


def truncate_string(s: str, max_length: int = 50) -> str:
    """Truncate string with ellipsis if too long."""
    if len(s) <= max_length:
        return s
    return s[:max_length - 3] + "..."


def safe_divide(numerator: float, denominator: float, default: float = 0.0) -> float:
    """Safe division with default for zero denominator."""
    if denominator == 0:
        return default
    return numerator / denominator


def timestamp_now() -> float:
    """Get current Unix timestamp."""
    return datetime.utcnow().timestamp()


def timestamp_to_iso(ts: float) -> str:
    """Convert Unix timestamp to ISO format string."""
    return datetime.utcfromtimestamp(ts).isoformat() + "Z"


def polymarket_url(slug: str) -> str:
    """Generate Polymarket market URL from slug."""
    if slug.startswith('http'):
        return slug
    return f"https://polymarket.com/event/{slug}"


def validate_positive_number(value: str, name: str) -> tuple[bool, Optional[float], str]:
    """
    Validate that a string can be converted to a positive number.
    Returns (success, parsed_value, error_message).
    """
    try:
        parsed = float(value)
        if parsed <= 0:
            return False, None, f"{name} must be positive (got {value})"
        return True, parsed, ""
    except ValueError:
        return False, None, f"{name} must be a number (got '{value}')"


def validate_positive_int(value: str, name: str) -> tuple[bool, Optional[int], str]:
    """
    Validate that a string can be converted to a positive integer.
    Returns (success, parsed_value, error_message).
    """
    try:
        parsed = int(value)
        if parsed <= 0:
            return False, None, f"{name} must be positive (got {value})"
        return True, parsed, ""
    except ValueError:
        return False, None, f"{name} must be an integer (got '{value}')"

