"""
Polymarket CLOB API client for fetching order books.
"""
import asyncio
import hashlib
import hmac
import time
import logging
from dataclasses import dataclass
from typing import List, Optional, Dict, Any, Tuple
import httpx

from .config import get_config

logger = logging.getLogger(__name__)


@dataclass
class OrderBookLevel:
    """Single price level in the order book."""
    price: float      # 0-1
    size: float       # quantity


@dataclass  
class OrderBook:
    """Parsed order book data."""
    token_id: str
    bids: List[OrderBookLevel]   # sorted high to low
    asks: List[OrderBookLevel]   # sorted low to high
    timestamp: float
    
    @property
    def best_bid(self) -> Optional[float]:
        """Highest bid price."""
        return self.bids[0].price if self.bids else None
    
    @property
    def best_ask(self) -> Optional[float]:
        """Lowest ask price."""
        return self.asks[0].price if self.asks else None
    
    @property
    def mid_price(self) -> Optional[float]:
        """Mid-price from best bid and ask."""
        if self.best_bid is not None and self.best_ask is not None:
            return (self.best_bid + self.best_ask) / 2
        return None
    
    def calculate_liquidity_usd(self, top_n: int = 50) -> float:
        """
        Calculate total orderbook liquidity in USD.
        liquidity = sum(price * size) for top N levels on each side.
        """
        bid_liquidity = sum(
            level.price * level.size 
            for level in self.bids[:top_n]
        )
        ask_liquidity = sum(
            level.price * level.size 
            for level in self.asks[:top_n]
        )
        return bid_liquidity + ask_liquidity
    
    @property
    def best_bid_liquidity_usd(self) -> float:
        """USD liquidity at best bid level."""
        if self.bids:
            return self.bids[0].price * self.bids[0].size
        return 0.0
    
    @property
    def best_ask_liquidity_usd(self) -> float:
        """USD liquidity at best ask level."""
        if self.asks:
            return self.asks[0].price * self.asks[0].size
        return 0.0


class ClobClient:
    """
    Client for Polymarket CLOB API.
    Supports both public and authenticated requests.
    """
    
    def __init__(self):
        self.config = get_config()
        self._client: Optional[httpx.AsyncClient] = None
        self._semaphore = asyncio.Semaphore(10)  # Rate limit concurrent requests
        
    async def _get_client(self) -> httpx.AsyncClient:
        """Lazy init HTTP client with optional auth headers."""
        if self._client is None or self._client.is_closed:
            headers = {}
            config = get_config()
            
            # Add Builder API auth if configured
            if config.builder_api_key:
                headers["POLY_API_KEY"] = config.builder_api_key
            if config.builder_secret:
                headers["POLY_SECRET"] = config.builder_secret  
            if config.builder_passphrase:
                headers["POLY_PASSPHRASE"] = config.builder_passphrase
            
            self._client = httpx.AsyncClient(
                base_url=config.clob_host,
                headers=headers,
                timeout=30.0,
                limits=httpx.Limits(max_connections=20)
            )
        return self._client
    
    async def close(self) -> None:
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
    
    async def fetch_orderbook(self, token_id: str) -> Optional[OrderBook]:
        """Fetch order book for a single token."""
        async with self._semaphore:
            client = await self._get_client()
            
            try:
                response = await client.get("/book", params={"token_id": token_id})
                response.raise_for_status()
                data = response.json()
                return self._parse_orderbook(token_id, data)
                
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 429:
                    logger.warning(f"Rate limited fetching orderbook for {token_id}")
                    await asyncio.sleep(1.0)  # Back off
                else:
                    logger.error(f"HTTP {e.response.status_code} fetching orderbook for {token_id}")
                return None
                
            except Exception as e:
                logger.error(f"Error fetching orderbook for {token_id}: {e}")
                return None
    
    async def fetch_orderbooks_batch(
        self, 
        token_ids: List[str],
        batch_size: int = 20
    ) -> Dict[str, OrderBook]:
        """
        Fetch order books for multiple tokens using batch endpoint.
        Falls back to individual requests if batch fails.
        """
        if not token_ids:
            return {}
        
        result = {}
        
        # Try batch endpoint first
        for i in range(0, len(token_ids), batch_size):
            batch = token_ids[i:i + batch_size]
            batch_result = await self._fetch_batch(batch)
            
            if batch_result:
                result.update(batch_result)
            else:
                # Fallback to individual requests
                logger.debug(f"Batch failed, falling back to individual requests for {len(batch)} tokens")
                individual_results = await asyncio.gather(
                    *[self.fetch_orderbook(tid) for tid in batch],
                    return_exceptions=True
                )
                for tid, ob in zip(batch, individual_results):
                    if isinstance(ob, OrderBook):
                        result[tid] = ob
            
            # Small delay between batches
            if i + batch_size < len(token_ids):
                await asyncio.sleep(0.2)
        
        logger.debug(f"Fetched {len(result)}/{len(token_ids)} orderbooks")
        return result
    
    async def _fetch_batch(self, token_ids: List[str]) -> Optional[Dict[str, OrderBook]]:
        """Fetch multiple order books using POST /books endpoint."""
        async with self._semaphore:
            client = await self._get_client()
            
            try:
                response = await client.post(
                    "/books",
                    json=token_ids
                )
                response.raise_for_status()
                data = response.json()
                
                result = {}
                
                # Handle response format variations
                if isinstance(data, list):
                    for item in data:
                        token_id = item.get("asset_id", item.get("token_id"))
                        if token_id:
                            ob = self._parse_orderbook(token_id, item)
                            if ob:
                                result[token_id] = ob
                elif isinstance(data, dict):
                    for token_id, book_data in data.items():
                        ob = self._parse_orderbook(token_id, book_data)
                        if ob:
                            result[token_id] = ob
                
                return result if result else None
                
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 429:
                    logger.warning("Rate limited on batch orderbook request")
                    await asyncio.sleep(1.0)
                else:
                    logger.debug(f"Batch endpoint returned {e.response.status_code}, will use fallback")
                return None
                
            except Exception as e:
                logger.debug(f"Batch request failed: {e}")
                return None
    
    def _parse_orderbook(self, token_id: str, data: Dict[str, Any]) -> Optional[OrderBook]:
        """Parse raw API response into OrderBook object."""
        try:
            # Parse bids (buy orders) - sorted high to low
            raw_bids = data.get("bids", [])
            bids = []
            for bid in raw_bids:
                price = float(bid.get("price", bid.get("p", 0)))
                size = float(bid.get("size", bid.get("s", 0)))
                if price > 0 and size > 0:
                    bids.append(OrderBookLevel(price=price, size=size))
            bids.sort(key=lambda x: x.price, reverse=True)
            
            # Parse asks (sell orders) - sorted low to high
            raw_asks = data.get("asks", [])
            asks = []
            for ask in raw_asks:
                price = float(ask.get("price", ask.get("p", 0)))
                size = float(ask.get("size", ask.get("s", 0)))
                if price > 0 and size > 0:
                    asks.append(OrderBookLevel(price=price, size=size))
            asks.sort(key=lambda x: x.price)
            
            return OrderBook(
                token_id=token_id,
                bids=bids,
                asks=asks,
                timestamp=time.time()
            )
            
        except Exception as e:
            logger.warning(f"Failed to parse orderbook for {token_id}: {e}")
            return None


# Module-level client instance
_client: Optional[ClobClient] = None


def get_clob_client() -> ClobClient:
    """Get the global CLOB client instance."""
    global _client
    if _client is None:
        _client = ClobClient()
    return _client


async def close_clob_client() -> None:
    """Close the global CLOB client."""
    global _client
    if _client:
        await _client.close()
        _client = None

