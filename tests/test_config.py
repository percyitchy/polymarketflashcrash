"""
Tests for configuration management.
"""
import pytest
import os
from unittest.mock import patch

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config, load_config_from_env, get_config, reset_config


class TestConfig:
    """Tests for Config dataclass."""
    
    def setup_method(self):
        """Reset config before each test."""
        reset_config()
    
    def test_default_values(self):
        """Config should have sensible defaults."""
        config = Config()
        
        assert config.volume_min_usd == 30_000.0
        assert config.liquidity_min_usd == 10_000.0
        assert config.drop_threshold_pp == 10.0
        assert config.drop_threshold_rel == 20.0
        assert config.window_seconds == 60
        assert config.cooldown_minutes == 30
        assert config.top_n_levels == 50
    
    def test_thread_safe_update(self):
        """Update should be thread-safe and return changed values."""
        config = Config()
        
        changed = config.update(
            drop_threshold_pp=15.0,
            volume_min_usd=50000.0
        )
        
        assert config.drop_threshold_pp == 15.0
        assert config.volume_min_usd == 50000.0
        assert 'drop_threshold_pp' in changed
        assert 'volume_min_usd' in changed
    
    def test_update_ignores_private_attrs(self):
        """Update should not modify private attributes."""
        config = Config()
        
        changed = config.update(_lock="bad")
        
        assert len(changed) == 0
    
    def test_get_snapshot(self):
        """Snapshot should return current config values."""
        config = Config()
        config.update(drop_threshold_pp=25.0)
        
        snapshot = config.get_snapshot()
        
        assert snapshot['drop_threshold_pp'] == 25.0
        assert 'volume_min_usd' in snapshot
        assert 'liquidity_min_usd' in snapshot


class TestLoadConfigFromEnv:
    """Tests for environment variable loading."""
    
    def setup_method(self):
        reset_config()
    
    def test_loads_from_env(self):
        """Should load values from environment variables."""
        env_vars = {
            'TELEGRAM_BOT_TOKEN': 'test_token_123',
            'VOLUME_MIN_USD': '50000',
            'DROP_THRESHOLD_PP': '15',
            'DROP_THRESHOLD_REL': '25',
            'WINDOW_SECONDS': '120',
        }
        
        with patch.dict(os.environ, env_vars, clear=False):
            config = load_config_from_env()
        
        assert config.telegram_bot_token == 'test_token_123'
        assert config.volume_min_usd == 50000.0
        assert config.drop_threshold_pp == 15.0
        assert config.drop_threshold_rel == 25.0
        assert config.window_seconds == 120
    
    def test_defaults_when_env_missing(self):
        """Should use defaults when env vars are not set."""
        with patch.dict(os.environ, {}, clear=True):
            config = load_config_from_env()
        
        assert config.volume_min_usd == 30000.0
        assert config.drop_threshold_pp == 10.0


class TestGetConfig:
    """Tests for global config singleton."""
    
    def setup_method(self):
        reset_config()
    
    def test_returns_singleton(self):
        """Should return the same instance on multiple calls."""
        config1 = get_config()
        config2 = get_config()
        
        assert config1 is config2
    
    def test_reset_clears_singleton(self):
        """Reset should clear the singleton."""
        config1 = get_config()
        reset_config()
        config2 = get_config()
        
        assert config1 is not config2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

