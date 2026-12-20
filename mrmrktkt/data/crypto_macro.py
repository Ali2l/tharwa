"""Crypto macro data: Fear & Greed Index and global market metrics."""

import logging
import time
from dataclasses import dataclass

import aiohttp

logger = logging.getLogger(__name__)


@dataclass
class CryptoGlobal:
    """Global crypto market metrics from CoinGecko."""

    btc_dominance: float       # e.g., 52.3 (percent)
    total_market_cap_usd: float
    total_volume_24h_usd: float
    active_cryptocurrencies: int


class CryptoMacroData:
    """Fetches macro crypto data from free APIs."""

    _FEAR_GREED_URL = "https://api.alternative.me/fng/"
    _COINGECKO_GLOBAL_URL = "https://api.coingecko.com/api/v3/global"

    def __init__(self) -> None:
        self._cached_global: CryptoGlobal | None = None
        self._global_cache_time: float = 0.0
        self._cache_ttl: float = 600.0  # 10 minutes

    async def fetch_fear_greed(self) -> float | None:
        """Fetch Crypto Fear & Greed Index (0-100).

        0-25: Extreme Fear
        26-46: Fear
        47-54: Neutral
        55-75: Greed
        76-100: Extreme Greed

        Source: Alternative.me (free, no API key needed).
        """
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    self._FEAR_GREED_URL,
                    params={"limit": "1"},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status != 200:
                        logger.warning(
                            "Fear & Greed API returned HTTP %d", resp.status
                        )
                        return None
                    data = await resp.json(content_type=None)
                    value = float(data["data"][0]["value"])
                    logger.debug("Fear & Greed Index: %.1f", value)
                    return value
        except Exception:
            logger.exception("Failed to fetch Fear & Greed Index")
            return None

    async def fetch_global(self) -> CryptoGlobal | None:
        """Fetch global crypto market data from CoinGecko.

        Cached for 10 minutes (CoinGecko updates every ~10 min).
        Free tier: 30 req/min, 10K/month.
        Returns stale cache on fetch failure rather than None, so callers
        always get the best available data.
        """
        now = time.time()
        if self._cached_global and (now - self._global_cache_time) < self._cache_ttl:
            return self._cached_global

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    self._COINGECKO_GLOBAL_URL,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status != 200:
                        logger.warning(
                            "CoinGecko /global returned HTTP %d", resp.status
                        )
                        return self._cached_global
                    data = await resp.json()
                    market_data = data["data"]
                    result = CryptoGlobal(
                        btc_dominance=market_data["market_cap_percentage"]["btc"],
                        total_market_cap_usd=market_data["total_market_cap"]["usd"],
                        total_volume_24h_usd=market_data["total_volume"]["usd"],
                        active_cryptocurrencies=market_data["active_cryptocurrencies"],
                    )
                    self._cached_global = result
                    self._global_cache_time = now
                    logger.debug(
                        "CoinGecko global: BTC dom=%.1f%%, mcap=$%.2fT",
                        result.btc_dominance,
                        result.total_market_cap_usd / 1e12,
                    )
                    return result
        except Exception:
            logger.exception("Failed to fetch CoinGecko global data")
            return self._cached_global
