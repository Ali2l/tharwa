"""Crypto trading universe: dynamic top coins by market cap.

Primary source: CoinPaprika (no key needed, no rate limit on /tickers)
Fallback source: CoinGecko (free API, 30 req/min)
Falls back to a static curated list if both APIs are unavailable.
Caches results for 24 hours to minimize API calls.
"""
import logging
import time

import aiohttp

logger = logging.getLogger(__name__)

# CoinPaprika — no key needed, returns all coins sorted by rank
_COINPAPRIKA_TICKERS_URL = "https://api.coinpaprika.com/v1/tickers"

# CoinGecko free API — no key needed, 30 req/min
_COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"

# Cache
_cached_universe: tuple[list[str], list[str]] | None = None
_cache_time: float = 0
_CACHE_TTL: float = 86400  # 24 hours
# The strict asset-class gate must never consume the legacy/static universe cache.
_market_cap_bases_cache: dict[int, tuple[float, list[str]]] = {}

# Stablecoins and wrapped tokens to exclude (not tradeable for profit)
_EXCLUDE_SYMBOLS = {
    # USD stablecoins — major
    "USDT", "USDC", "DAI", "BUSD", "TUSD", "USDP", "FDUSD", "USDD",
    "USDS", "PYUSD", "GUSD", "FRAX", "LUSD", "CRVUSD",
    "USD1", "USDE", "USDY", "USDX", "USDJ", "UST", "USTC",
    "SUSD", "MUSD", "BFUSD", "FIRST",
    # USD stablecoins — additional / niche
    "GHO", "ALUSD", "MIM", "RAI", "FEI", "BEAN",
    "USDB", "ZUSD", "OUSD", "HUSD",
    # Staked stablecoin derivatives
    "SUSDE", "SUSDS", "SDAI",
    # EUR / other fiat stablecoins
    "EURC", "EURT", "EURS",
    # Gold-backed tokens
    "XAUT", "PAXG",
    # Wrapped BTC variants
    "WBTC", "BTCB", "CBBTC", "LBTC",
    # Wrapped/staked ETH variants
    "WETH", "STETH", "WSTETH", "CBETH", "RETH", "WBETH", "METH",
    "WEETH", "RSETH", "LSETH", "EETH", "SWETH",
    # Wrapped/staked SOL variants
    "JITOSOL", "MSOL", "BNSOL", "WSOL",
    # Wrapped BNB / MATIC / AVAX / FTM / TRX
    "WBNB", "WMATIC", "WAVAX", "WFTM", "WTRX",
    # Staked AVAX / MATIC
    "SAVAX", "STMATIC",
    # LP / vault tokens
    "JLP",
    # Exchange tokens (not standard crypto, CEX-internal)
    "LEO", "WBT", "OKB", "BGB", "KCS", "GT",
}

# Patterns that identify wrapped/staked/LP tokens by name prefix/suffix.
# Applied to the CoinGecko/CoinPaprika `id` field (lowercase).
_EXCLUDE_ID_PATTERNS = (
    "wrapped-", "staked-", "liquid-staked-", "bridged-",
    "-lp-token", "-vault",
)

# Static fallback if all APIs are unavailable
_STATIC_TIER1 = [
    "BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT",
    "ADA/USDT", "AVAX/USDT", "DOT/USDT", "LINK/USDT", "POL/USDT",
    "UNI/USDT", "ATOM/USDT", "LTC/USDT", "NEAR/USDT", "APT/USDT",
    "DOGE/USDT", "SHIB/USDT", "ARB/USDT", "OP/USDT", "SUI/USDT",
]
_STATIC_TIER2 = [
    "FTM/USDT", "ALGO/USDT", "ICP/USDT", "FIL/USDT", "AAVE/USDT",
    "GRT/USDT", "INJ/USDT", "SEI/USDT", "TIA/USDT", "RENDER/USDT",
    "FET/USDT", "IMX/USDT", "PEPE/USDT", "WIF/USDT", "BONK/USDT",
    "FLOKI/USDT", "JASMY/USDT", "ENS/USDT", "CRV/USDT", "SAND/USDT",
]


def _ranked_coins(coins: list[dict], rank_field: str) -> list[dict]:
    """Keep positively ranked coins in market-cap order, regardless of API order."""
    return sorted(
        (
            coin for coin in coins
            if type(coin.get(rank_field)) is int and coin[rank_field] > 0
        ),
        key=lambda coin: coin[rank_field],
    )


async def _fetch_from_coinpaprika(
    tier1_count: int,
    tier2_count: int,
) -> tuple[list[str], list[str]] | None:
    """Fetch top coins from CoinPaprika /v1/tickers (sorted by rank).

    Returns (tier1, tier2) on success, None on any failure.
    """
    try:
        async with aiohttp.ClientSession() as session, session.get(
            _COINPAPRIKA_TICKERS_URL,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                logger.warning("CoinPaprika tickers API returned %d", resp.status)
                return None

            coins = await resp.json()

        symbols: list[str] = []
        for coin in _ranked_coins(coins, "rank"):
            symbol = (coin.get("symbol") or "").upper()
            if not symbol:
                continue
            if symbol in _EXCLUDE_SYMBOLS:
                continue
            coin_id = (coin.get("id") or "").lower()
            # Pattern-based exclusion for wrapped/staked/LP tokens
            if any(coin_id.startswith(p) or coin_id.endswith(p) for p in _EXCLUDE_ID_PATTERNS):
                logger.debug("Excluding wrapped/staked token: %s (%s)", symbol, coin_id)
                continue
            # Runtime stablecoin detection: skip USD-pegged tokens not in hardcoded list
            try:
                price = coin["quotes"]["USD"]["price"]
            except (KeyError, TypeError):
                price = None
            if (
                price is not None and 0.95 <= price <= 1.05
                and ("usd" in symbol.lower() or "usd" in coin_id or "stablecoin" in coin_id)
            ):
                logger.debug("Excluding probable stablecoin: %s (price=$%.4f)", symbol, price)
                continue
            pair = f"{symbol}/USDT"
            symbols.append(pair)
            # Over-fetch to compensate for exclusions + exchange validation
            if len(symbols) >= (tier1_count + tier2_count) * 4:
                break

        logger.info("CoinPaprika: fetched top %d coins by market cap", len(symbols))
        # Return all symbols; fetch_crypto_universe splits after exchange validation
        tier1 = symbols[:tier1_count]
        tier2 = symbols[tier1_count:]
        return tier1, tier2

    except Exception:
        logger.warning("Failed to fetch crypto universe from CoinPaprika", exc_info=True)
        return None


async def _fetch_from_coingecko(
    tier1_count: int,
    tier2_count: int,
) -> tuple[list[str], list[str]] | None:
    """Fetch top coins from CoinGecko /coins/markets (sorted by market cap).

    Returns (tier1, tier2) on success, None on any failure.
    """
    total_needed = (tier1_count + tier2_count) * 4  # over-fetch for exchange validation
    per_page = min(250, total_needed)

    try:
        async with aiohttp.ClientSession() as session, session.get(
            _COINGECKO_MARKETS_URL,
            params={
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": str(per_page),
                "page": "1",
                "sparkline": "false",
            },
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                logger.warning("CoinGecko markets API returned %d", resp.status)
                return None

            coins = await resp.json()

        symbols: list[str] = []
        for coin in _ranked_coins(coins, "market_cap_rank"):
            symbol = (coin.get("symbol") or "").upper()
            if not symbol:
                continue
            if symbol in _EXCLUDE_SYMBOLS:
                continue
            coin_id = (coin.get("id") or "").lower()
            # Pattern-based exclusion for wrapped/staked/LP tokens
            if any(coin_id.startswith(p) or coin_id.endswith(p) for p in _EXCLUDE_ID_PATTERNS):
                logger.debug("Excluding wrapped/staked token: %s (%s)", symbol, coin_id)
                continue
            # Runtime stablecoin detection: skip USD-pegged tokens not in hardcoded list
            price = coin.get("current_price")
            if (
                price is not None and 0.95 <= price <= 1.05
                and ("usd" in symbol.lower() or "usd" in coin_id or "stablecoin" in coin_id)
            ):
                logger.debug("Excluding probable stablecoin: %s (price=$%.4f)", symbol, price)
                continue
            pair = f"{symbol}/USDT"
            symbols.append(pair)
            # Over-fetch to compensate for exclusions + exchange validation
            if len(symbols) >= (tier1_count + tier2_count) * 4:
                break

        # Return all symbols; fetch_crypto_universe splits after exchange validation
        tier1 = symbols[:tier1_count]
        tier2 = symbols[tier1_count:]
        return tier1, tier2

    except Exception:
        logger.warning("Failed to fetch crypto universe from CoinGecko", exc_info=True)
        return None


async def fetch_crypto_market_cap_bases(limit: int = 200) -> list[str]:
    """Return independently ranked crypto bases, without static or stale fallback.

    Reuse provider exclusions and accept a partial pool only when it contains at
    least 100 distinct bases. Successful pools are cached separately per limit
    for 24 hours; callers receive copies so they cannot mutate the cache.
    """
    if type(limit) is not int or limit < 100:
        raise ValueError("Crypto market-value list limit must be an integer >= 100")

    now = time.time()
    cached = _market_cap_bases_cache.get(limit)
    if cached is not None and 0 <= now - cached[0] < _CACHE_TTL:
        return cached[1].copy()

    for source, fetch in (
        ("CoinPaprika", _fetch_from_coinpaprika),
        ("CoinGecko", _fetch_from_coingecko),
    ):
        result = await fetch(limit, 0)
        if result is None:
            continue
        bases: list[str] = []
        seen: set[str] = set()
        for pair in result[0] + result[1]:
            base, separator, quote = pair.strip().upper().partition("/")
            if not base or not separator or quote != "USDT":
                continue
            if base in _EXCLUDE_SYMBOLS or base in seen:
                continue
            bases.append(base)
            seen.add(base)
            if len(bases) >= limit:
                break
        if len(bases) < 100:
            logger.warning(
                "%s market-value list returned too few distinct crypto coins: %d < 100",
                source, len(bases),
            )
            continue
        _market_cap_bases_cache[limit] = (time.time(), bases.copy())
        logger.info(
            "Crypto market-value list updated from %s: %d/%d bases",
            source, len(bases), limit,
        )
        return bases

    raise OSError(
        "Crypto market-value list unavailable: CoinPaprika and CoinGecko "
        "failed to return at least 100 distinct crypto coins"
    )


async def fetch_crypto_universe(
    tier1_count: int = 30,
    tier2_count: int = 30,
    exchange_markets: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Fetch top coins by market cap and split into tiers.

    Tries CoinPaprika first, falls back to CoinGecko, then to static list.

    Tier 1: Top N by market cap (actively scanned every cycle)
    Tier 2: Next N (watchlist, promoted on signal)

    Results cached for 24 hours. Falls back to static list on failure.
    """
    global _cached_universe, _cache_time

    now = time.time()
    if _cached_universe and (now - _cache_time) < _CACHE_TTL:
        return _cached_universe

    # Try CoinPaprika first (primary source)
    result = await _fetch_from_coinpaprika(tier1_count, tier2_count)
    source = "CoinPaprika"

    # Fall back to CoinGecko if CoinPaprika failed
    if result is None:
        result = await _fetch_from_coingecko(tier1_count, tier2_count)
        source = "CoinGecko"

    # Fall back to static list if both APIs failed
    if result is None:
        logger.warning("Both CoinPaprika and CoinGecko failed, using static universe")
        return _cached_universe or get_crypto_universe()

    tier1, tier2 = result
    symbols = tier1 + tier2

    # Validate against exchange markets if provided
    if exchange_markets is not None:
        before = len(symbols)
        filtered_out = [s for s in symbols if s not in exchange_markets]
        symbols = [s for s in symbols if s in exchange_markets]
        if filtered_out:
            logger.warning(
                "Filtered %d symbols not on exchange: %s",
                len(filtered_out),
                ", ".join(filtered_out[:10]) + ("..." if len(filtered_out) > 10 else ""),
            )
        logger.info("Exchange validation: %d/%d symbols available", len(symbols), before)
        # Re-split after exchange filtering
        tier1 = symbols[:tier1_count]
        tier2 = symbols[tier1_count:tier1_count + tier2_count]

    if len(tier1) + len(tier2) < 10:
        logger.warning("%s returned too few valid coins (%d), using static", source, len(tier1) + len(tier2))
        return _cached_universe or get_crypto_universe()

    _cached_universe = (tier1, tier2)
    _cache_time = now
    logger.info(
        "Crypto universe updated from %s: %d tier1, %d tier2",
        source, len(tier1), len(tier2),
    )
    return tier1, tier2


def get_crypto_universe() -> tuple[list[str], list[str]]:
    """Static fallback universe. Used when all APIs are unavailable."""
    return _STATIC_TIER1.copy(), _STATIC_TIER2.copy()
