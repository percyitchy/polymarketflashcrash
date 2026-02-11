"""
Polymarket Gamma API client for fetching market metadata.
"""
import asyncio
import json
import logging
from dataclasses import dataclass
from typing import List, Optional, Dict, Any
import httpx

from .config import get_config

logger = logging.getLogger(__name__)


@dataclass
class Market:
    """Parsed market data from Gamma API."""
    condition_id: str
    question_id: str
    title: str
    slug: str
    volume_usd: float
    yes_token_id: str
    no_token_id: str
    active: bool
    closed: bool
    
    @property
    def url(self) -> str:
        return f"https://polymarket.com/event/{self.slug}"


class MarketsClient:
    """
    Client for Polymarket Gamma API.
    Fetches active markets with their metadata.
    """
    
    def __init__(self):
        self.config = get_config()
        self._client: Optional[httpx.AsyncClient] = None
        
    async def _get_client(self) -> httpx.AsyncClient:
        """Lazy init HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.config.gamma_host,
                timeout=30.0,
                limits=httpx.Limits(max_connections=20)
            )
        return self._client
    
    async def close(self) -> None:
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
    
    async def fetch_active_markets(
        self, 
        min_volume_usd: Optional[float] = None
    ) -> List[Market]:
        """
        Fetch all active markets from Gamma API.
        Includes both regular markets AND multi-outcome (negRisk) event markets.
        """
        config = get_config()
        min_volume = min_volume_usd or config.volume_min_usd
        
        # Fetch from both endpoints
        regular_markets = await self._fetch_from_markets_endpoint(min_volume)
        event_markets = await self._fetch_from_events_endpoint(min_volume)
        
        # Merge and deduplicate by token_id
        seen_tokens = set()
        all_markets = []
        
        for market in regular_markets + event_markets:
            if market.yes_token_id not in seen_tokens:
                seen_tokens.add(market.yes_token_id)
                all_markets.append(market)
        
        logger.info(f"Fetched {len(all_markets)} total markets ({len(regular_markets)} regular + {len(event_markets)} from events)")
        return all_markets
    
    async def _fetch_from_markets_endpoint(self, min_volume: float) -> List[Market]:
        """Fetch regular markets from /markets endpoint."""
        markets = []
        next_cursor = None
        page = 0
        
        client = await self._get_client()
        
        while True:
            page += 1
            params = {
                "active": "true",
                "closed": "false",
                "limit": 100,
            }
            if next_cursor:
                params["next_cursor"] = next_cursor
                
            try:
                response = await client.get("/markets", params=params)
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPError as e:
                logger.error(f"HTTP error fetching markets page {page}: {e}")
                break
            except Exception as e:
                logger.error(f"Error fetching markets page {page}: {e}")
                break
            
            if isinstance(data, list):
                items = data
                next_cursor = None
            else:
                items = data.get("data", data.get("markets", []))
                next_cursor = data.get("next_cursor")
            
            if not items:
                break
                
            for item in items:
                market = self._parse_market(item)
                if market and market.volume_usd >= min_volume:
                    markets.append(market)
            
            if not next_cursor:
                break
                
            await asyncio.sleep(0.1)
        
        return markets
    
    async def _fetch_from_events_endpoint(self, min_volume: float) -> List[Market]:
        """
        Fetch multi-outcome (negRisk) markets from /events endpoint.
        These include markets like "What day will X happen?" with multiple outcomes.
        """
        markets = []
        client = await self._get_client()
        
        try:
            # Fetch all active events (500 max per API call)
            response = await client.get("/events", params={
                "active": "true",
                "closed": "false",
                "limit": 500,  # Fetch all events
            })
            response.raise_for_status()
            events = response.json()
            
            if not isinstance(events, list):
                events = events.get("data", [])
            
            for event in events:
                event_markets = event.get("markets", [])
                
                if not event_markets:
                    continue
                
                # Skip events with low total volume
                event_volume = float(event.get("volume", 0) or 0)
                if event_volume < min_volume:
                    continue
                
                event_slug = event.get("slug", "")
                
                for market_data in event_markets:
                    # Skip resolved/closed markets within the event
                    if market_data.get("closed") or market_data.get("resolved"):
                        continue
                    
                    # Add event slug for URL generation
                    market_data["_event_slug"] = event_slug
                    market = self._parse_market(market_data, event_slug=event_slug)
                    if market and market.volume_usd >= min_volume:
                        markets.append(market)
            
            logger.debug(f"Fetched {len(markets)} markets from events endpoint")
            
        except Exception as e:
            logger.error(f"Error fetching events: {e}")
        
        return markets
    
    def _parse_market(self, data: Dict[str, Any], event_slug: Optional[str] = None) -> Optional[Market]:
        """Parse raw API response into Market object."""
        try:
            # Extract token IDs from outcomes/tokens
            tokens = data.get("tokens", [])
            outcomes = data.get("outcomes", [])
            
            yes_token_id = None
            no_token_id = None
            
            # Try tokens array first (newer API format)
            for token in tokens:
                outcome = token.get("outcome", "").upper()
                if outcome == "YES":
                    yes_token_id = token.get("token_id")
                elif outcome == "NO":
                    no_token_id = token.get("token_id")
            
            # Fallback to clobTokenIds if available
            if not yes_token_id:
                clob_ids_raw = data.get("clobTokenIds", "[]")
                # clobTokenIds is often a JSON-encoded string, not an array
                if isinstance(clob_ids_raw, str):
                    try:
                        clob_ids = json.loads(clob_ids_raw)
                    except json.JSONDecodeError:
                        clob_ids = []
                else:
                    clob_ids = clob_ids_raw if clob_ids_raw else []
                
                if len(clob_ids) >= 1:
                    yes_token_id = clob_ids[0]
                if len(clob_ids) >= 2:
                    no_token_id = clob_ids[1]
            
            if not yes_token_id:
                logger.debug(f"No YES token found for market: {data.get('question', 'unknown')}")
                return None
            
            # Parse volume
            volume_str = data.get("volume", data.get("volumeNum", "0"))
            try:
                volume_usd = float(volume_str) if volume_str else 0.0
            except (ValueError, TypeError):
                volume_usd = 0.0
            
            # Get event slug (preferred) or market slug
            # Event slug is the correct one for URLs like polymarket.com/event/{slug}
            slug = event_slug  # Use provided event_slug first
            
            if not slug:
                events = data.get("events", [])
                if events and isinstance(events, list) and len(events) > 0:
                    slug = events[0].get("slug")
            
            # Fallback to market slug, but try to clean it (remove numeric suffix like -411)
            if not slug:
                market_slug = data.get("slug", data.get("marketSlug", ""))
                if market_slug:
                    import re
                    slug = re.sub(r'-\d+$', '', market_slug)
            
            slug = slug or ""
            
            return Market(
                condition_id=data.get("conditionId", data.get("condition_id", "")),
                question_id=data.get("questionId", data.get("question_id", "")),
                title=data.get("question", data.get("title", "Unknown Market")),
                slug=slug,
                volume_usd=volume_usd,
                yes_token_id=yes_token_id,
                no_token_id=no_token_id or "",
                active=data.get("active", True),
                closed=data.get("closed", False),
            )
            
        except Exception as e:
            logger.warning(f"Failed to parse market: {e}")
            return None


# Module-level client instance
_client: Optional[MarketsClient] = None


def get_markets_client() -> MarketsClient:
    """Get the global markets client instance."""
    global _client
    if _client is None:
        _client = MarketsClient()
    return _client


async def close_markets_client() -> None:
    """Close the global markets client."""
    global _client
    if _client:
        await _client.close()
        _client = None

