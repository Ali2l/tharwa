# mrmrktkt/analysis/features.py
"""Feature vector builder for ML models.

Assembles the 27-element feature vector that matches FEATURE_NAMES in
ml_models.py. Elements 0-17 map to technical/fundamental/sentiment/regime
fields from the analysis pipeline. Elements 18-20 are cross-signal and
cross-asset features (sentiment velocity, VIX correlation, BTC correlation).
Elements 21-24 are per-symbol trade outcome features (win rate, avg P&L,
SL hit rate, trade count). Elements 25-26 are options/IV features (IV rank
and IV percentile). None values are replaced with safe defaults.

All features are normalized to roughly [-1, 1] or [0, 1] ranges so that
price-level information (SMA values, VWAP, ATR) is replaced with
price-relative ratios. This ensures models generalize across stocks at
different price levels.
"""
from __future__ import annotations

import numpy as np

from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.regime import MarketRegime
from mrmrktkt.data.base import FundamentalData, EarningsInfo


def compute_correlation(
    closes_a: list[float], closes_b: list[float], window: int = 20,
) -> float:
    """Pearson correlation between tails of two price series.

    Returns 0.0 when either series is shorter than *window* or has
    zero variance (constant prices).
    """
    if len(closes_a) < window or len(closes_b) < window:
        return 0.0
    a = np.array(closes_a[-window:])
    b = np.array(closes_b[-window:])
    if np.std(a) < 1e-9 or np.std(b) < 1e-9:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


# Feature order must match FEATURE_NAMES in ml_models.py
FEATURE_NAMES: list[str] = [
    "rsi_norm", "macd_norm", "mfi_norm", "obv_norm", "cmf",
    "price_vwap_ratio", "atr_pct",
    "bb_percent", "price_sma20_ratio", "price_sma50_ratio",
    "price_sma200_ratio",
    "pe_norm", "revenue_growth", "eps_surprise",
    "debt_equity_norm", "news_sentiment", "social_sentiment",
    "regime_score",
    # Cross-signal and cross-asset features
    "sentiment_velocity", "corr_vix_20d", "corr_btc_20d",
    # Trade outcome features (per-symbol historical performance)
    "symbol_win_rate", "symbol_avg_pnl",
    "symbol_sl_hit_rate", "symbol_trade_count_norm",
    # Options/IV features
    "iv_rank_norm", "iv_percentile_norm",
]


def build_feature_vector(
    technical: TechnicalScore,
    fundamentals: FundamentalData,
    earnings: EarningsInfo | None,
    sentiment: SentimentScore | None,
    regime: MarketRegime,
    current_price: float,
    trade_stats: dict | None = None,
    sentiment_velocity: float = 0.0,
    corr_vix: float = 0.0,
    corr_btc: float = 0.0,
    iv_rank: float | None = None,
    iv_percentile: float | None = None,
) -> np.ndarray:
    """Assemble a 27-element normalized float64 feature vector for ML prediction.

    All price-level features are converted to price-relative ratios so the
    model generalizes across stocks at different price levels.

    Args:
        technical: Output of TechnicalAnalyzer.analyze().
        fundamentals: Raw FundamentalData (not FundamentalScore).
        earnings: EarningsInfo or None if unavailable.
        sentiment: SentimentScore or None if analysis failed.
        regime: Current MarketRegime from RegimeDetector.
        current_price: Current stock price for relative normalization.
        trade_stats: Optional dict with per-symbol trade outcome data.
            Keys: win_rate (0-1), avg_pnl (float), sl_hit_rate (0-1),
            trade_count (int). When None, neutral defaults are used.
        iv_rank: IV Rank (0-100). None defaults to neutral (0.5 normalized).
        iv_percentile: IV Percentile (0-100). None defaults to neutral.

    Returns:
        numpy array of shape (27,) with dtype float64. None fields are
        replaced with the documented safe defaults. All values are
        bounded to roughly [-1, 1] or [0, 1].
    """
    # Sentiment defaults
    news_score: float = 0.0
    social_score: float = 0.0
    if sentiment is not None:
        news_score = sentiment.news_score or 0.0
        social_score = sentiment.social_score or 0.0

    # Earnings default
    eps_surprise: float = 0.0
    if earnings is not None and earnings.last_eps_surprise is not None:
        eps_surprise = earnings.last_eps_surprise

    # --- Raw values with None-safety ---
    rsi = technical.rsi if technical.rsi is not None else 50.0  # neutral midpoint
    macd = technical.macd_value if technical.macd_value is not None else 0.0
    mfi = technical.mfi if technical.mfi is not None else 50.0  # neutral midpoint
    obv = technical.obv if technical.obv is not None else 0.0
    cmf = technical.cmf if technical.cmf is not None else 0.0
    vwap = technical.vwap if technical.vwap is not None else 0.0
    atr = technical.atr if technical.atr is not None else 0.0
    bb_pct = technical.bb_percent if technical.bb_percent is not None else 0.5
    sma_20 = technical.sma_20 if technical.sma_20 is not None else 0.0
    sma_50 = technical.sma_50 if technical.sma_50 is not None else 0.0
    sma_200 = technical.sma_200 if technical.sma_200 is not None else 0.0
    pe = fundamentals.pe_ratio if fundamentals.pe_ratio is not None else 0.0
    rev_growth = fundamentals.revenue_growth if fundamentals.revenue_growth is not None else 0.0
    de = fundamentals.debt_to_equity if fundamentals.debt_to_equity is not None else 0.0
    regime_score = regime.score if regime.score is not None else 0.0

    # Guard against zero/negative price
    safe_price = max(current_price, 1e-9)

    # Volume normalizer for OBV: use 20-period average volume * 20 as scale
    vol_sma = technical.volume_sma_20 if technical.volume_sma_20 else 0.0
    obv_scale = max(vol_sma * 20, 1.0)

    # --- Normalization ---
    features = [
        rsi / 100.0,                                                        # 0: rsi_norm [0, 1]
        float(np.tanh(macd / max(safe_price, 1.0) * 100)),                    # 1: macd_norm [-1, 1]
        mfi / 100.0,                                                        # 2: mfi_norm [0, 1]
        float(np.tanh(obv / obv_scale)),                                    # 3: obv_norm [-1, 1]
        cmf,                                                                # 4: cmf [-1, 1] already
        (safe_price / vwap) if vwap > 0 else 1.0,                          # 5: price_vwap_ratio
        atr / safe_price,                                                   # 6: atr_pct [0, ~0.1]
        bb_pct,                                                             # 7: bb_percent [0, 1] already
        (safe_price / sma_20) if sma_20 > 0 else 1.0,                      # 8: price_sma20_ratio
        (safe_price / sma_50) if sma_50 > 0 else 1.0,                      # 9: price_sma50_ratio
        (safe_price / sma_200) if sma_200 > 0 else 1.0,                    # 10: price_sma200_ratio
        max(-1.0, min(pe, 100.0) / 100.0),                                   # 11: pe_norm [-1, 1]
        max(-1.0, min(1.0, rev_growth)),                                    # 12: revenue_growth [-1, 1]
        max(-1.0, min(1.0, eps_surprise)),                                  # 13: eps_surprise [-1, 1]
        min(de, 5.0) / 5.0,                                                # 14: debt_equity_norm [0, 1]
        news_score,                                                         # 15: news_sentiment [-1, 1]
        social_score,                                                       # 16: social_sentiment [-1, 1]
        regime_score,                                                       # 17: regime_score [-1, 1]
        # Cross-signal and cross-asset features
        max(-2.0, min(2.0, sentiment_velocity)),                            # 18: sentiment_velocity [-2, 2]
        corr_vix,                                                           # 19: corr_vix_20d [-1, 1]
        corr_btc,                                                           # 20: corr_btc_20d [-1, 1]
    ]

    # Trade outcome features (per-symbol historical performance)
    if trade_stats:
        features.extend([
            trade_stats.get('win_rate', 0.5),                               # 21: symbol_win_rate [0, 1]
            max(-1.0, min(1.0, trade_stats.get('avg_pnl', 0.0))),          # 22: symbol_avg_pnl [-1, 1]
            trade_stats.get('sl_hit_rate', 0.5),                            # 23: symbol_sl_hit_rate [0, 1]
            min(1.0, trade_stats.get('trade_count', 0) / 20.0),            # 24: symbol_trade_count_norm [0, 1]
        ])
    else:
        features.extend([0.5, 0.0, 0.5, 0.0])                              # neutral defaults

    # IV features (default to 0.5 = neutral when unavailable)
    features.append(iv_rank / 100.0 if iv_rank is not None else 0.5)       # 25: iv_rank_norm [0, 1]
    features.append(iv_percentile / 100.0 if iv_percentile is not None else 0.5)  # 26: iv_percentile_norm [0, 1]

    return np.array(features, dtype=np.float64)


def normalize_raw_snapshot(
    rsi: float,
    macd: float,
    mfi: float,
    obv: float,
    cmf: float,
    vwap: float,
    atr: float,
    bb_percent: float,
    sma_20: float,
    sma_50: float,
    sma_200: float,
    pe_ratio: float,
    revenue_growth: float,
    eps_surprise: float,
    debt_equity: float,
    news_sentiment: float,
    social_sentiment: float,
    regime_score: float,
    close_price: float | None = None,
    volume: float | None = None,
    volume_sma: float | None = None,
    trade_stats: dict | None = None,
    sentiment_velocity: float = 0.0,
    corr_vix: float = 0.0,
    corr_btc: float = 0.0,
    iv_rank: float | None = None,
    iv_percentile: float | None = None,
) -> list[float]:
    """Normalize raw DB snapshot values to match build_feature_vector() output.

    This applies the same transformations as build_feature_vector() so that
    training data and prediction data are in the same feature space.

    Args:
        Raw indicator values as stored in AnalysisSnapshot columns.
        close_price: Needed to compute price-relative ratios for VWAP, SMA,
            and ATR features. Defaults to 0 (ratios become 1.0).
        volume: Current period volume for OBV normalization. Defaults to None.
        volume_sma: 20-period average volume (same as
            TechnicalScore.volume_sma_20). When provided, OBV is normalized
            by ``max(volume_sma * 20, 1.0)`` -- matching build_feature_vector().
            Falls back to ``volume * 20`` if volume_sma is unavailable, then
            to ``max(abs(obv) / 1000, 1.0)`` as a last resort.
        trade_stats: Optional dict with per-symbol trade outcome data.
            Keys: win_rate (0-1), avg_pnl (float), sl_hit_rate (0-1),
            trade_count (int). When None, neutral defaults are used.
        iv_rank: IV Rank (0-100). None defaults to neutral (0.5 normalized).
        iv_percentile: IV Percentile (0-100). None defaults to neutral.

    Returns:
        List of 27 floats in the same order and scale as FEATURE_NAMES.
    """
    safe_price = max(close_price, 1e-9) if close_price and close_price > 0 else 1e-9

    # OBV normalization: match build_feature_vector() which uses volume_sma * 20
    if volume_sma and volume_sma > 0:
        obv_scale = max(volume_sma * 20, 1.0)
    elif volume and volume > 0:
        obv_scale = max(volume * 20, 1.0)
    else:
        # No volume info available — approximate with a fraction of |OBV|
        obv_scale = max(abs(obv) / 1000, 1.0)

    features = [
        rsi / 100.0,                                                        # rsi_norm [0, 1]
        float(np.tanh(macd / max(safe_price, 1.0) * 100)),                    # macd_norm [-1, 1]
        mfi / 100.0,                                                        # mfi_norm [0, 1]
        float(np.tanh(obv / obv_scale)),                                    # obv_norm [-1, 1]
        cmf,                                                                # cmf [-1, 1] already
        (safe_price / vwap) if vwap > 0 else 1.0,                          # price_vwap_ratio
        atr / safe_price,                                                   # atr_pct [0, ~0.1]
        bb_percent,                                                         # bb_percent [0, 1]
        (safe_price / sma_20) if sma_20 > 0 else 1.0,                      # price_sma20_ratio
        (safe_price / sma_50) if sma_50 > 0 else 1.0,                      # price_sma50_ratio
        (safe_price / sma_200) if sma_200 > 0 else 1.0,                    # price_sma200_ratio
        max(-1.0, min(pe_ratio, 100.0) / 100.0),                              # pe_norm [-1, 1]
        max(-1.0, min(1.0, revenue_growth)),                                # revenue_growth [-1, 1]
        max(-1.0, min(1.0, eps_surprise)),                                  # eps_surprise [-1, 1]
        min(debt_equity, 5.0) / 5.0,                                       # debt_equity_norm [0, 1]
        news_sentiment,                                                     # news_sentiment [-1, 1]
        social_sentiment,                                                   # social_sentiment [-1, 1]
        regime_score,                                                       # regime_score [-1, 1]
        # Cross-signal and cross-asset features
        max(-2.0, min(2.0, sentiment_velocity)),                            # sentiment_velocity [-2, 2]
        corr_vix,                                                           # corr_vix_20d [-1, 1]
        corr_btc,                                                           # corr_btc_20d [-1, 1]
    ]

    # Trade outcome features (per-symbol historical performance)
    if trade_stats:
        features.extend([
            trade_stats.get('win_rate', 0.5),                               # symbol_win_rate [0, 1]
            max(-1.0, min(1.0, trade_stats.get('avg_pnl', 0.0))),          # symbol_avg_pnl [-1, 1]
            trade_stats.get('sl_hit_rate', 0.5),                            # symbol_sl_hit_rate [0, 1]
            min(1.0, trade_stats.get('trade_count', 0) / 20.0),            # symbol_trade_count_norm [0, 1]
        ])
    else:
        features.extend([0.5, 0.0, 0.5, 0.0])                              # neutral defaults

    # IV features (default to 0.5 = neutral when unavailable)
    features.append(iv_rank / 100.0 if iv_rank is not None else 0.5)       # iv_rank_norm [0, 1]
    features.append(iv_percentile / 100.0 if iv_percentile is not None else 0.5)  # iv_percentile_norm [0, 1]

    return features
