"""Pre-scan hard filters to reject stocks before full analysis.

These filters run after candle data is fetched but before the expensive
technical/fundamental/sentiment/ML pipeline. They eliminate penny stocks,
micro-caps, and illiquid symbols to focus analysis cycles on tradeable candidates.
"""
import logging
import math
from dataclasses import dataclass

from mrmrktkt.data.base import FundamentalData, MarketData

logger = logging.getLogger(__name__)


@dataclass
class ScanFilterResult:
    """Result of pre-scan filtering for a symbol."""
    symbol: str
    passed: bool
    reason: str = ""  # empty if passed, explanation if rejected
    price: float = 0.0
    volume: int = 0
    avg_volume: float = 0.0
    relative_volume: float = 0.0
    market_cap: float | None = None


def passes_pre_scan(
    symbol: str,
    candles: list[MarketData],
    fundamentals: FundamentalData | None = None,
    *,
    min_price: float = 2.0,
    min_market_cap: float = 300_000_000.0,
    min_volume: int = 500_000,
    min_avg_volume: float = 1_000_000.0,
    min_relative_volume: float = 1.5,
) -> ScanFilterResult:
    """Check if a symbol passes all pre-scan hard filters.

    Args:
        symbol: Stock ticker.
        candles: Historical OHLCV candles (most recent last).
        fundamentals: Optional fundamental data (for market cap filter).
        min_price: Minimum last close price (F1).
        min_market_cap: Minimum market cap in dollars (F2). Skipped if fundamentals is None or market_cap is None.
        min_volume: Minimum current volume (F3).
        min_avg_volume: Minimum average volume over available history, up to 90 days (F4).
        min_relative_volume: Minimum ratio of current volume to average volume (F5).

    Returns:
        ScanFilterResult with passed=True if all filters pass, or passed=False with reason.
    """
    if not candles:
        return ScanFilterResult(symbol=symbol, passed=False, reason="no candles")

    latest = candles[-1]
    price = latest.close
    current_volume = latest.volume

    # Compute average volume (up to last 90 candles, excluding the most recent)
    # Use candles[:-1] so the "current" candle isn't included in the average
    vol_candles = candles[-91:-1] if len(candles) > 1 else []
    avg_volume = (
        sum(c.volume for c in vol_candles) / len(vol_candles)
        if vol_candles
        else 0.0
    )

    # Relative volume = current / average
    relative_volume = current_volume / avg_volume if avg_volume > 0 else 0.0

    # Market cap from fundamentals (may be None)
    market_cap = fundamentals.market_cap if fundamentals else None

    # Build result with computed values
    result = ScanFilterResult(
        symbol=symbol,
        passed=True,
        price=price,
        volume=current_volume,
        avg_volume=avg_volume,
        relative_volume=relative_volume,
        market_cap=market_cap,
    )

    # F1: Price filter
    if price < min_price:
        result.passed = False
        result.reason = f"price ${price:.2f} < ${min_price:.2f}"
        logger.debug("Pre-scan REJECT %s: %s", symbol, result.reason)
        return result

    # F2: Market cap filter (skip if data unavailable)
    if market_cap is not None and market_cap < min_market_cap:
        result.passed = False
        result.reason = f"market_cap ${market_cap/1e6:.0f}M < ${min_market_cap/1e6:.0f}M"
        logger.debug("Pre-scan REJECT %s: %s", symbol, result.reason)
        return result

    # F3: Current volume filter
    if current_volume < min_volume:
        result.passed = False
        result.reason = f"volume {current_volume:,} < {min_volume:,}"
        logger.debug("Pre-scan REJECT %s: %s", symbol, result.reason)
        return result

    # F4: Average volume filter
    if avg_volume < min_avg_volume:
        result.passed = False
        result.reason = f"avg_volume {avg_volume:,.0f} < {min_avg_volume:,.0f}"
        logger.debug("Pre-scan REJECT %s: %s", symbol, result.reason)
        return result

    # F5: Relative volume filter
    if relative_volume < min_relative_volume:
        result.passed = False
        result.reason = f"rel_volume {relative_volume:.2f}x < {min_relative_volume:.1f}x"
        logger.debug("Pre-scan REJECT %s: %s", symbol, result.reason)
        return result

    logger.debug(
        "Pre-scan PASS %s: price=$%.2f vol=%s avg=%s rel=%.2fx cap=%s",
        symbol, price, f"{current_volume:,}", f"{avg_volume:,.0f}",
        relative_volume,
        f"${market_cap/1e6:.0f}M" if market_cap else "N/A",
    )
    return result


@dataclass
class MomentumFilterResult:
    """Result of post-analysis momentum filtering."""
    symbol: str
    passed: bool
    reason: str = ""
    rsi: float | None = None
    sma_20: float | None = None
    sma_50: float | None = None
    week_return: float | None = None    # 5-day return %
    month_return: float | None = None   # 21-day return %
    weekly_volatility: float | None = None  # weekly std dev %
    gap_pct: float | None = None        # overnight gap %


def passes_momentum_filter(
    symbol: str,
    candles: list[MarketData],
    technical,  # TechnicalScore — use duck typing to avoid circular import
    *,
    require_above_sma20: bool = True,
    require_above_sma50: bool = True,
    min_rsi: float = 60.0,
    require_week_positive: bool = True,
    require_month_positive: bool = True,
    min_weekly_volatility: float = 5.0,
) -> MomentumFilterResult:
    """Check if a symbol passes post-analysis momentum filters.

    Runs AFTER technical analysis and BEFORE strategy evaluation.

    Args:
        symbol: Stock/crypto ticker.
        candles: Historical OHLCV candles (most recent last).
        technical: TechnicalScore object (duck-typed to avoid circular import).
        require_above_sma20: T1 — reject if price below SMA-20.
        require_above_sma50: T2 — reject if price below SMA-50.
        min_rsi: T3 — reject if RSI below this value.
        require_week_positive: T4 — reject if 5-day return is negative.
        require_month_positive: T5 — reject if 21-day return is negative.
        min_weekly_volatility: T6 — reject if weekly volatility (std dev %) is too low.

    Returns:
        MomentumFilterResult with passed=True if all applicable filters pass.
    """
    if not candles:
        return MomentumFilterResult(symbol=symbol, passed=False, reason="no candles")

    price = candles[-1].close

    # Read indicator values from TechnicalScore (duck typing)
    sma_20 = getattr(technical, "sma_20", None)
    sma_50 = getattr(technical, "sma_50", None)
    rsi = getattr(technical, "rsi", None)

    # Pre-compute returns (may be None if not enough candles)
    week_return: float | None = None
    month_return: float | None = None
    weekly_volatility: float | None = None

    if len(candles) >= 6:
        week_return = (candles[-1].close - candles[-6].close) / candles[-6].close * 100

    if len(candles) >= 22:
        month_return = (candles[-1].close - candles[-22].close) / candles[-22].close * 100

    if len(candles) >= 10:
        # Compute weekly returns from ~13 weeks of data (65 trading days)
        chunk_candles = candles[-66:] if len(candles) >= 66 else candles
        weekly_returns = []
        # Step through in 5-day chunks
        i = 0
        while i + 5 < len(chunk_candles):
            start_close = chunk_candles[i].close
            end_close = chunk_candles[i + 5].close
            if start_close > 0:
                weekly_returns.append((end_close - start_close) / start_close * 100)
            i += 5
        if len(weekly_returns) >= 2:
            mean = sum(weekly_returns) / len(weekly_returns)
            variance = sum((r - mean) ** 2 for r in weekly_returns) / len(weekly_returns)
            weekly_volatility = math.sqrt(variance)

    result = MomentumFilterResult(
        symbol=symbol,
        passed=True,
        rsi=rsi,
        sma_20=sma_20,
        sma_50=sma_50,
        week_return=week_return,
        month_return=month_return,
        weekly_volatility=weekly_volatility,
    )

    # T1: Price above SMA-20
    if require_above_sma20 and sma_20 is not None and price < sma_20:
        result.passed = False
        result.reason = f"price ${price:.2f} below SMA-20 ${sma_20:.2f}"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    # T2: Price above SMA-50
    if require_above_sma50 and sma_50 is not None and price < sma_50:
        result.passed = False
        result.reason = f"price ${price:.2f} below SMA-50 ${sma_50:.2f}"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    # T3: RSI > min_rsi (momentum mode)
    if rsi is not None and rsi < min_rsi:
        result.passed = False
        result.reason = f"RSI {rsi:.1f} < {min_rsi:.1f}"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    # T4: 1-week performance positive
    if require_week_positive and week_return is not None and week_return < 0:
        result.passed = False
        result.reason = f"1-week return {week_return:.2f}% negative"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    # T5: 1-month performance positive
    if require_month_positive and month_return is not None and month_return < 0:
        result.passed = False
        result.reason = f"1-month return {month_return:.2f}% negative"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    # T6: Weekly volatility > min_weekly_volatility
    if weekly_volatility is not None and weekly_volatility < min_weekly_volatility:
        result.passed = False
        result.reason = f"weekly volatility {weekly_volatility:.2f}% < {min_weekly_volatility:.1f}%"
        logger.debug("Momentum REJECT %s: %s", symbol, result.reason)
        return result

    logger.debug("Momentum PASS %s: rsi=%.1f sma20=%s sma50=%s week=%.2f%% month=%.2f%%",
                 symbol,
                 rsi if rsi is not None else float("nan"),
                 f"${sma_20:.2f}" if sma_20 is not None else "N/A",
                 f"${sma_50:.2f}" if sma_50 is not None else "N/A",
                 week_return if week_return is not None else float("nan"),
                 month_return if month_return is not None else float("nan"))
    return result


def detect_gap_up(
    symbol: str,
    candles: list[MarketData],
    min_gap_pct: float = 2.0,
) -> float | None:
    """Detect if the most recent candle gapped up from the previous close.

    Returns the gap percentage if it's >= min_gap_pct, else None.
    Requires at least 2 candles.
    """
    if len(candles) < 2:
        return None

    current_open = candles[-1].open
    prev_close = candles[-2].close

    if prev_close <= 0:
        return None

    gap_pct = (current_open - prev_close) / prev_close * 100

    if gap_pct >= min_gap_pct:
        logger.debug(
            "%s: gap UP %.2f%% (prev close $%.2f -> open $%.2f)",
            symbol, gap_pct, prev_close, current_open,
        )
        return gap_pct

    return None
