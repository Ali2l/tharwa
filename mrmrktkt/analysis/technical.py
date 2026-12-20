"""Technical analysis: standard indicators + money flow.

Uses pandas and the `ta` library to compute RSI, MACD, Bollinger Bands,
Moving Averages, ATR, Support/Resistance, MFI, OBV, CMF, and VWAP from
OHLCV candle data.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import pandas as pd
import ta

from mrmrktkt.data.base import MarketData

logger = logging.getLogger(__name__)

# Minimum candles needed for 200-period SMA
_MIN_CANDLES = 50


@dataclass
class TechnicalParams:
    """Configurable indicator windows. Defaults match standard daily chart settings."""

    rsi_window: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    bb_window: int = 20
    sma_short: int = 20
    sma_mid: int = 50
    sma_long: int = 200
    atr_window: int = 14
    mfi_window: int = 14
    volume_sma: int = 20
    cmf_window: int = 20


@dataclass
class TechnicalScore:
    """All technical indicator values plus a normalized composite score."""

    # Standard indicators
    rsi: float | None = None
    macd_value: float | None = None
    macd_signal: float | None = None
    macd_histogram: float | None = None
    bb_upper: float | None = None
    bb_middle: float | None = None
    bb_lower: float | None = None
    bb_percent: float | None = None  # %B: (price - lower) / (upper - lower)
    sma_20: float | None = None
    sma_50: float | None = None
    sma_200: float | None = None
    atr: float | None = None
    volume_sma_20: float | None = None
    volume_ratio: float | None = None  # current volume / 20-day avg

    # Support / Resistance
    support: float | None = None
    resistance: float | None = None

    # Money flow indicators
    mfi: float | None = None
    obv: float | None = None
    cmf: float | None = None
    vwap: float | None = None

    # Composite score: -1.0 (strong sell) to +1.0 (strong buy)
    score: float = 0.0

    # Indicator agreement counts
    bullish_count: int = 0  # Number of sub-signals > +0.05
    bearish_count: int = 0  # Number of sub-signals < -0.05


class TechnicalAnalyzer:
    """Computes technical indicators and a composite score from OHLCV data."""

    # Signal weights — primary trend indicators get higher weight
    _SIGNAL_WEIGHTS: dict[str, float] = {
        "rsi": 1.5,
        "macd": 1.5,
        "bollinger": 1.0,
        "sma": 2.0,      # Price vs SMAs is the most important trend signal
        "mfi": 0.8,
        "cmf": 0.6,
        "vwap": 0.5,
    }

    def __init__(self, params: TechnicalParams | None = None) -> None:
        self._params = params or TechnicalParams()

    @property
    def min_candles(self) -> int:
        """Minimum candles for basic analysis (some indicators may be unavailable)."""
        return 50

    @property
    def recommended_candles(self) -> int:
        """Recommended candles for full analysis including long-period SMA."""
        return self._params.sma_long

    def analyze(self, candles: list[MarketData]) -> TechnicalScore:
        """Analyze a list of OHLCV candles and return a TechnicalScore.

        Returns a neutral score (0.0) if there are fewer than min_candles.
        """
        if len(candles) < self.min_candles:
            logger.warning(
                "Only %d candles provided, need >= %d for reliable analysis",
                len(candles),
                self.min_candles,
            )
            return TechnicalScore(score=0.0)

        df = self._to_dataframe(candles)
        result = TechnicalScore()

        self._compute_rsi(df, result)
        self._compute_macd(df, result)
        self._compute_bollinger(df, result)
        self._compute_moving_averages(df, result)
        self._compute_atr(df, result)
        self._compute_volume(df, result)
        self._compute_support_resistance(df, result)
        self._compute_mfi(df, result)
        self._compute_obv(df, result)
        self._compute_cmf(df, result)
        self._compute_vwap(df, result)
        self._compute_composite_score(df, result)

        return result

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _to_dataframe(candles: list[MarketData]) -> pd.DataFrame:
        df = pd.DataFrame([
            {
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": float(c.volume),
                "timestamp": c.timestamp,
            }
            for c in candles
        ])
        df.sort_values("timestamp", inplace=True)
        df.reset_index(drop=True, inplace=True)
        return df

    def _compute_rsi(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        rsi = ta.momentum.RSIIndicator(close=df["close"], window=self._params.rsi_window)
        series = rsi.rsi()
        result.rsi = _last_valid(series)

    def _compute_macd(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        macd = ta.trend.MACD(
            close=df["close"],
            window_slow=self._params.macd_slow,
            window_fast=self._params.macd_fast,
            window_sign=self._params.macd_signal,
        )
        result.macd_value = _last_valid(macd.macd())
        result.macd_signal = _last_valid(macd.macd_signal())
        result.macd_histogram = _last_valid(macd.macd_diff())

    def _compute_bollinger(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        bb = ta.volatility.BollingerBands(
            close=df["close"], window=self._params.bb_window, window_dev=2
        )
        result.bb_upper = _last_valid(bb.bollinger_hband())
        result.bb_middle = _last_valid(bb.bollinger_mavg())
        result.bb_lower = _last_valid(bb.bollinger_lband())
        result.bb_percent = _last_valid(bb.bollinger_pband())

    def _compute_moving_averages(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        result.sma_20 = _last_valid(df["close"].rolling(window=self._params.sma_short).mean())
        result.sma_50 = _last_valid(df["close"].rolling(window=self._params.sma_mid).mean())
        result.sma_200 = _last_valid(df["close"].rolling(window=self._params.sma_long).mean())

    def _compute_atr(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        atr = ta.volatility.AverageTrueRange(
            high=df["high"], low=df["low"], close=df["close"], window=self._params.atr_window
        )
        result.atr = _last_valid(atr.average_true_range())

    def _compute_volume(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        vol_sma = df["volume"].rolling(window=self._params.volume_sma).mean()
        result.volume_sma_20 = _last_valid(vol_sma)
        last_vol = df["volume"].iloc[-1]
        if result.volume_sma_20 and result.volume_sma_20 > 0:
            result.volume_ratio = round(last_vol / result.volume_sma_20, 2)

    def _compute_support_resistance(
        self, df: pd.DataFrame, result: TechnicalScore
    ) -> None:
        """Detect support/resistance from recent pivot highs and lows.

        Uses a simple rolling-window pivot detection: a bar is a pivot low
        if its low is the minimum in a window of 2*n+1 bars centered on it,
        and a pivot high is the maximum.
        """
        n = 10  # lookback on each side
        if len(df) < 2 * n + 1:
            return

        current_price = df["close"].iloc[-1]
        pivot_lows: list[float] = []
        pivot_highs: list[float] = []

        lows = df["low"].values
        highs = df["high"].values

        for i in range(n, len(df) - n):
            window_low = lows[i - n : i + n + 1]
            if lows[i] == window_low.min():
                pivot_lows.append(float(lows[i]))
            window_high = highs[i - n : i + n + 1]
            if highs[i] == window_high.max():
                pivot_highs.append(float(highs[i]))

        supports = [p for p in pivot_lows if p < current_price]
        resistances = [p for p in pivot_highs if p > current_price]

        if supports:
            result.support = max(supports)  # nearest support below
        if resistances:
            result.resistance = min(resistances)  # nearest resistance above

    def _compute_mfi(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        mfi = ta.volume.MFIIndicator(
            high=df["high"],
            low=df["low"],
            close=df["close"],
            volume=df["volume"],
            window=self._params.mfi_window,
        )
        result.mfi = _last_valid(mfi.money_flow_index())

    def _compute_obv(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        obv = ta.volume.OnBalanceVolumeIndicator(
            close=df["close"], volume=df["volume"]
        )
        result.obv = _last_valid(obv.on_balance_volume())

    def _compute_cmf(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        cmf = ta.volume.ChaikinMoneyFlowIndicator(
            high=df["high"],
            low=df["low"],
            close=df["close"],
            volume=df["volume"],
            window=self._params.cmf_window,
        )
        result.cmf = _last_valid(cmf.chaikin_money_flow())

    def _compute_vwap(self, df: pd.DataFrame, result: TechnicalScore) -> None:
        """Compute VWAP as cumulative(price*volume) / cumulative(volume).

        Note: VWAP is computed cumulatively from the first candle in the
        provided data, not reset per session. This is acceptable for daily
        candles where each row already represents a full session. For
        intraday data spanning multiple days, VWAP would ideally reset at
        each session boundary (session-reset VWAP is future work).
        """
        typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
        cum_tp_vol = (typical_price * df["volume"]).cumsum()
        cum_vol = df["volume"].cumsum()
        vwap_series = cum_tp_vol / cum_vol
        result.vwap = _last_valid(vwap_series)

    def _compute_composite_score(
        self, df: pd.DataFrame, result: TechnicalScore
    ) -> None:
        """Combine all indicators into a single normalized score.

        Uses importance-weighted averaging so primary trend indicators
        (SMA, RSI, MACD) dominate over secondary ones (CMF, VWAP).
        An agreement bonus amplifies the score when most indicators
        point the same direction.

        Sub-signals (each in [-1, +1]):
          1. RSI: < 30 = +1 (oversold buy), > 70 = -1 (overbought sell), else linear
          2. MACD histogram: positive = +0.5, negative = -0.5 (sign only, simplified)
          3. Bollinger %B: < 0 = +1 (below lower), > 1 = -1 (above upper), else linear
          4. Price vs SMAs: above all = +1, below all = -1, mixed = 0
          5. Volume ratio: > 1.5 amplifies trend direction (multiplier, not a signal)
          6. MFI: same logic as RSI (< 20 = buy, > 80 = sell)
          7. CMF: positive = bullish, negative = bearish (clamped to [-1, 1])
          8. VWAP: price above VWAP = +0.5, below = -0.5
        """
        # Collect (signal_value, weight) tuples
        signal_pairs: list[tuple[float, float]] = []
        current_price = df["close"].iloc[-1]
        w = self._SIGNAL_WEIGHTS

        # 1. RSI signal
        if result.rsi is not None:
            if result.rsi < 30:
                signal_pairs.append((1.0, w["rsi"]))
            elif result.rsi > 70:
                signal_pairs.append((-1.0, w["rsi"]))
            else:
                # Linear interpolation: 30->+1, 50->0, 70->-1
                signal_pairs.append(((50.0 - result.rsi) / 20.0, w["rsi"]))

        # 2. MACD histogram signal — continuous via tanh compression
        if result.macd_histogram is not None:
            # Normalize histogram relative to price for cross-stock comparability
            if current_price > 0:
                normalized_hist = result.macd_histogram / current_price * 100
            else:
                normalized_hist = result.macd_histogram
            # tanh gives smooth compression: near-zero histogram -> near-zero signal,
            # strong histogram -> saturates toward +/-1. Multiplier 10 means ~0.3%
            # of price produces a signal of ~0.29, ~1% produces ~0.76.
            macd_signal_val = math.tanh(normalized_hist * 10)
            signal_pairs.append((macd_signal_val, w["macd"]))

        # 3. Bollinger %B signal
        if result.bb_percent is not None:
            if result.bb_percent < 0:
                signal_pairs.append((1.0, w["bollinger"]))
            elif result.bb_percent > 1:
                signal_pairs.append((-1.0, w["bollinger"]))
            else:
                # Linear: 0 -> +1, 0.5 -> 0, 1.0 -> -1
                signal_pairs.append((1.0 - 2.0 * result.bb_percent, w["bollinger"]))

        # 4. Price vs SMAs
        sma_signals: list[float] = []
        for sma_val in [result.sma_20, result.sma_50, result.sma_200]:
            if sma_val is not None and sma_val > 0:
                if current_price > sma_val:
                    sma_signals.append(1.0)
                else:
                    sma_signals.append(-1.0)
        if sma_signals:
            signal_pairs.append(
                (sum(sma_signals) / len(sma_signals), w["sma"])
            )

        # 5. Volume confirmation -- amplifies the current trend direction
        #    but does not itself generate a signal
        # (applied as multiplier below)

        # 6. MFI signal
        if result.mfi is not None:
            if result.mfi < 20:
                signal_pairs.append((1.0, w["mfi"]))
            elif result.mfi > 80:
                signal_pairs.append((-1.0, w["mfi"]))
            else:
                signal_pairs.append(((50.0 - result.mfi) / 30.0, w["mfi"]))

        # 7. CMF signal — tanh compression avoids hard clipping at common CMF values
        # CMF=0.10 -> ~0.66, CMF=0.20 -> ~0.92, CMF=0.30 -> ~0.98
        if result.cmf is not None:
            signal_pairs.append(
                (math.tanh(result.cmf * 8.0), w["cmf"])
            )

        # 8. VWAP signal
        if result.vwap is not None and result.vwap > 0:
            if current_price > result.vwap:
                signal_pairs.append((0.5, w["vwap"]))
            else:
                signal_pairs.append((-0.5, w["vwap"]))

        if not signal_pairs:
            result.score = 0.0
            return

        # Indicator agreement counts
        result.bullish_count = sum(1 for s, _ in signal_pairs if s > 0.05)
        result.bearish_count = sum(1 for s, _ in signal_pairs if s < -0.05)

        # Weighted average
        weighted_sum = sum(s * wt for s, wt in signal_pairs)
        total_weight = sum(wt for _, wt in signal_pairs)
        raw_score = weighted_sum / total_weight if total_weight > 0 else 0.0

        # Agreement bonus: amplify when most indicators point the same way
        total_directional = result.bullish_count + result.bearish_count
        if total_directional > 0:
            agreement_ratio = (
                max(result.bullish_count, result.bearish_count)
                / total_directional
            )
            # agreement_ratio is 0.5 (split) to 1.0 (unanimous)
            # Scale from 1.0 (50% agreement) to 1.5 (100% agreement)
            agreement_multiplier = 1.0 + (agreement_ratio - 0.5) * 1.0
            raw_score *= agreement_multiplier

        # Volume amplification: if volume ratio > 1.5, amplify by up to 20%
        if result.volume_ratio is not None and result.volume_ratio > 1.5:
            amplifier = min(1.2, 1.0 + (result.volume_ratio - 1.5) * 0.2)
            raw_score *= amplifier

        result.score = round(max(-1.0, min(1.0, raw_score)), 4)


def _last_valid(series: pd.Series) -> float | None:
    """Return the last non-NaN value from a pandas Series, or None."""
    valid = series.dropna()
    if valid.empty:
        return None
    return round(float(valid.iloc[-1]), 4)
