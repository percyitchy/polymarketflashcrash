"""
Tests for the drop detection logic.
"""
import pytest
import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.detector import DropDetector, DropAlert
from app.storage import Storage, PricePoint
from app.polymarket_clob import OrderBook, OrderBookLevel
from app.config import Config


@pytest.fixture
def mock_storage():
    """Create a mock storage instance."""
    storage = AsyncMock(spec=Storage)
    storage.store_price = AsyncMock()
    storage.get_oldest_price_in_window = AsyncMock()
    storage.check_cooldown = AsyncMock(return_value=False)
    storage.record_alert = AsyncMock()
    return storage


@pytest.fixture
def mock_config():
    """Create a mock config."""
    config = MagicMock(spec=Config)
    config.drop_threshold_pp = 10.0
    config.drop_threshold_rel = 20.0
    config.window_seconds = 60
    config.cooldown_minutes = 30
    config.top_n_levels = 50
    return config


@pytest.fixture
def sample_orderbook():
    """Create a sample orderbook."""
    return OrderBook(
        token_id="test_token_123",
        bids=[
            OrderBookLevel(price=0.60, size=100),
            OrderBookLevel(price=0.59, size=200),
            OrderBookLevel(price=0.58, size=300),
        ],
        asks=[
            OrderBookLevel(price=0.62, size=100),
            OrderBookLevel(price=0.63, size=200),
            OrderBookLevel(price=0.64, size=300),
        ],
        timestamp=time.time()
    )


class TestOrderBook:
    """Tests for OrderBook dataclass methods."""
    
    def test_mid_price_calculation(self, sample_orderbook):
        """Mid price should be average of best bid and best ask."""
        # best_bid = 0.60, best_ask = 0.62
        assert sample_orderbook.mid_price == pytest.approx(0.61, rel=1e-6)
    
    def test_best_bid(self, sample_orderbook):
        """Best bid should be highest bid price."""
        assert sample_orderbook.best_bid == 0.60
    
    def test_best_ask(self, sample_orderbook):
        """Best ask should be lowest ask price."""
        assert sample_orderbook.best_ask == 0.62
    
    def test_liquidity_calculation(self, sample_orderbook):
        """Liquidity should be sum of price * size for all levels."""
        # Bids: 0.60*100 + 0.59*200 + 0.58*300 = 60 + 118 + 174 = 352
        # Asks: 0.62*100 + 0.63*200 + 0.64*300 = 62 + 126 + 192 = 380
        # Total: 732
        expected = 352 + 380
        assert sample_orderbook.calculate_liquidity_usd(top_n=50) == pytest.approx(expected, rel=1e-6)
    
    def test_empty_orderbook_mid_price(self):
        """Mid price should be None for empty orderbook."""
        ob = OrderBook(token_id="test", bids=[], asks=[], timestamp=time.time())
        assert ob.mid_price is None
        assert ob.best_bid is None
        assert ob.best_ask is None


class TestDropDetector:
    """Tests for DropDetector class."""
    
    @pytest.mark.asyncio
    async def test_no_alert_on_price_increase(self, mock_storage, mock_config, sample_orderbook):
        """Should NOT alert when price increases."""
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            # Previous price was lower (50%), current is 61%
            mock_storage.get_oldest_price_in_window.return_value = PricePoint(
                token_id="test_token_123",
                mid_price=0.50,  # 50%
                liquidity_usd=50000,
                timestamp=time.time() - 30
            )
            
            result = await detector.process_orderbook(
                orderbook=sample_orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            # Should NOT trigger alert (price went UP)
            assert result is None
    
    @pytest.mark.asyncio
    async def test_alert_on_significant_drop_pp(self, mock_storage, mock_config, sample_orderbook):
        """Should alert when percentage point drop exceeds threshold."""
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            # Previous price was 75%, current is 61% → -14pp (> 10pp threshold)
            mock_storage.get_oldest_price_in_window.return_value = PricePoint(
                token_id="test_token_123",
                mid_price=0.75,
                liquidity_usd=50000,
                timestamp=time.time() - 30
            )
            
            result = await detector.process_orderbook(
                orderbook=sample_orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            assert result is not None
            assert isinstance(result, DropAlert)
            assert result.delta_pp < -10  # -14pp
    
    @pytest.mark.asyncio
    async def test_alert_on_significant_drop_rel(self, mock_storage, mock_config):
        """Should alert when relative drop exceeds threshold."""
        # Create orderbook with lower price
        orderbook = OrderBook(
            token_id="test_token_456",
            bids=[OrderBookLevel(price=0.40, size=100)],
            asks=[OrderBookLevel(price=0.42, size=100)],
            timestamp=time.time()
        )
        # Mid price = 0.41 (41%)
        
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            # Previous price was 52%, current is 41% → -21% relative (> 20% threshold)
            mock_storage.get_oldest_price_in_window.return_value = PricePoint(
                token_id="test_token_456",
                mid_price=0.52,
                liquidity_usd=50000,
                timestamp=time.time() - 30
            )
            
            result = await detector.process_orderbook(
                orderbook=orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            assert result is not None
            assert result.delta_rel < -20
    
    @pytest.mark.asyncio
    async def test_no_alert_below_threshold(self, mock_storage, mock_config, sample_orderbook):
        """Should NOT alert when drop is below both thresholds."""
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            # Previous price was 65%, current is 61% → -4pp, ~-6% relative
            mock_storage.get_oldest_price_in_window.return_value = PricePoint(
                token_id="test_token_123",
                mid_price=0.65,
                liquidity_usd=50000,
                timestamp=time.time() - 30
            )
            
            result = await detector.process_orderbook(
                orderbook=sample_orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            # Should NOT trigger (below both thresholds)
            assert result is None
    
    @pytest.mark.asyncio
    async def test_cooldown_prevents_alert(self, mock_storage, mock_config, sample_orderbook):
        """Should NOT alert when in cooldown period."""
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            # Big drop but in cooldown
            mock_storage.get_oldest_price_in_window.return_value = PricePoint(
                token_id="test_token_123",
                mid_price=0.80,  # 80% → 61% = big drop
                liquidity_usd=50000,
                timestamp=time.time() - 30
            )
            mock_storage.check_cooldown.return_value = True  # IN COOLDOWN
            
            result = await detector.process_orderbook(
                orderbook=sample_orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            # Should NOT trigger (in cooldown)
            assert result is None
    
    @pytest.mark.asyncio
    async def test_no_history_no_alert(self, mock_storage, mock_config, sample_orderbook):
        """Should NOT alert when no historical price exists."""
        with patch('app.detector.get_config', return_value=mock_config):
            detector = DropDetector(storage=mock_storage)
            
            mock_storage.get_oldest_price_in_window.return_value = None
            
            result = await detector.process_orderbook(
                orderbook=sample_orderbook,
                market_title="Test Market",
                market_url="https://polymarket.com/test",
                volume_usd=100000
            )
            
            # Should NOT trigger (first observation)
            assert result is None


class TestDropAlert:
    """Tests for DropAlert dataclass."""
    
    def test_percentage_formatting(self):
        """Test percentage formatting properties."""
        alert = DropAlert(
            token_id="test",
            market_title="Test",
            market_url="https://test.com",
            from_price=0.75,
            to_price=0.61,
            delta_pp=-14.0,
            delta_rel=-18.67,
            volume_usd=100000,
            liquidity_usd=50000,
            timestamp=time.time()
        )
        
        assert alert.from_pct == "75.0"
        assert alert.to_pct == "61.0"
        assert alert.delta_pp_str == "-14.0"
        assert alert.delta_rel_str == "-18.7"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

