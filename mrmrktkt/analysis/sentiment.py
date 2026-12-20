"""Sentiment analysis: FinBERT / Ollama for financial text, VADER for social media.

FinBERT (ProsusAI/finbert) is purpose-built for financial text and
understands phrases like "beat expectations" as positive. VADER is
rule-based and handles slang, emojis, and informal social media text.
OllamaSentimentAnalyzer uses a local LLM for superior financial context
understanding when Ollama is available.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer as VaderAnalyzer

from mrmrktkt.data.base import NewsEvent

logger = logging.getLogger(__name__)

# Event types classified as "news" (use FinBERT/Ollama) vs "social" (use VADER)
_NEWS_TYPES = {"news", "filing", "high_impact"}
_SOCIAL_TYPES = {"social"}


@dataclass
class SourceSentiment:
    """Sentiment aggregated for a single source."""

    source: str
    score: float  # -1.0 to +1.0
    count: int


@dataclass
class SentimentScore:
    """Aggregate sentiment output."""

    news_score: float = 0.0  # FinBERT aggregate for news/filings
    social_score: float = 0.0  # VADER aggregate for social media
    score: float = 0.0  # Weighted composite: -1.0 to +1.0
    source_scores: list[SourceSentiment] = field(default_factory=list)


class SentimentAnalyzer:
    """Analyzes sentiment from news events using FinBERT / Ollama and VADER.

    Args:
        use_finbert: If True, loads FinBERT for news analysis. If False,
                     uses VADER for news text (faster, no model download).
        use_ollama: If True, use Ollama LLM for news analysis instead of
                    FinBERT or VADER. Falls back to VADER if Ollama is not
                    available at startup.
        ollama_model: Primary Ollama model tag (finance-tuned, tried first).
        ollama_reasoning_model: Reasoning model for deep analysis.
        ollama_fallback_models: Ordered fallback model tags tried when primary
                                is unavailable.
    """

    def __init__(
        self,
        use_finbert: bool = True,
        use_ollama: bool = False,
        ollama_model: str = "martain7r/finance-llama-8b",
        ollama_reasoning_model: str = "mychen76/Fin-R1",
        ollama_fallback_models: list[str] | None = None,
    ) -> None:
        self._use_finbert = use_finbert
        self._vader = VaderAnalyzer()
        self._finbert_pipeline = None
        self._use_ollama = False  # resolved after availability check
        self._ollama: "OllamaSentimentAnalyzer | None" = None  # type: ignore[name-defined]

        if use_ollama:
            self._init_ollama(
                primary_model=ollama_model,
                reasoning_model=ollama_reasoning_model,
                fallback_models=ollama_fallback_models,
            )
        elif use_finbert:
            self._load_finbert()

    @property
    def ollama_analyzer(self) -> "OllamaSentimentAnalyzer | None":  # type: ignore[name-defined]
        """Public accessor for the Ollama analyzer instance."""
        return self._ollama

    def _init_ollama(
        self,
        primary_model: str,
        reasoning_model: str,
        fallback_models: list[str] | None,
    ) -> None:
        """Initialise Ollama multi-model analyzer; fall back to VADER on failure."""
        try:
            from mrmrktkt.analysis.ollama_sentiment import OllamaSentimentAnalyzer

            analyzer = OllamaSentimentAnalyzer(
                primary_model=primary_model,
                reasoning_model=reasoning_model,
                fallback_models=fallback_models,
            )

            # Synchronous availability check — run in a new event loop if
            # called from a non-async context (e.g. module-level init).
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    # Schedule the check; will confirm on first real use.
                    # We optimistically enable Ollama and disable if needed.
                    self._use_ollama = True
                    self._ollama = analyzer
                    logger.info(
                        "Ollama sentiment enabled (primary=%s, reasoning=%s); "
                        "availability confirmed on first request",
                        primary_model,
                        reasoning_model,
                    )
                    return
                available = loop.run_until_complete(analyzer.is_available())
            except RuntimeError:
                available = asyncio.run(analyzer.is_available())

            if available:
                self._use_ollama = True
                self._ollama = analyzer
                logger.info(
                    "Ollama sentiment analyzer ready (primary=%s, reasoning=%s)",
                    primary_model,
                    reasoning_model,
                )
            else:
                logger.warning(
                    "Ollama not available (primary=%s not found or service down). "
                    "Falling back to VADER for news analysis.",
                    primary_model,
                )
        except ImportError as exc:
            logger.warning(
                "Could not import OllamaSentimentAnalyzer (%s). "
                "Falling back to VADER.",
                exc,
            )

    def _load_finbert(self) -> None:
        """Lazy-load FinBERT pipeline. Logs warning if unavailable."""
        try:
            from transformers import pipeline  # type: ignore[import-untyped]

            self._finbert_pipeline = pipeline(
                "sentiment-analysis",
                model="ProsusAI/finbert",
                tokenizer="ProsusAI/finbert",
                top_k=None,
            )
            logger.info("FinBERT model loaded successfully")
        except Exception:
            logger.warning(
                "Failed to load FinBERT; falling back to VADER for all text"
            )
            self._use_finbert = False

    async def analyze(self, events: list[NewsEvent]) -> SentimentScore:
        """Analyze a list of news/social events and return SentimentScore."""
        if not events:
            return SentimentScore()

        news_events = [e for e in events if e.event_type in _NEWS_TYPES]
        social_events = [e for e in events if e.event_type in _SOCIAL_TYPES]

        # Score news
        news_scores = await self._analyze_news(news_events)
        social_scores = self._analyze_social(social_events)

        # Aggregate per source
        source_map: dict[str, list[float]] = defaultdict(list)
        for evt, sc in news_scores:
            source_map[evt.source].append(sc)
        for evt, sc in social_scores:
            source_map[evt.source].append(sc)

        source_sentiments = [
            SourceSentiment(
                source=src,
                score=round(sum(scores) / len(scores), 4),
                count=len(scores),
            )
            for src, scores in source_map.items()
        ]

        # Compute aggregate news and social scores
        news_agg = (
            sum(s for _, s in news_scores) / len(news_scores)
            if news_scores
            else 0.0
        )
        social_agg = (
            sum(s for _, s in social_scores) / len(social_scores)
            if social_scores
            else 0.0
        )

        # Weighted composite: news 60%, social 40%
        if news_scores and social_scores:
            composite = news_agg * 0.6 + social_agg * 0.4
        elif news_scores:
            composite = news_agg
        elif social_scores:
            composite = social_agg
        else:
            composite = 0.0

        return SentimentScore(
            news_score=round(_clamp(news_agg), 4),
            social_score=round(_clamp(social_agg), 4),
            score=round(_clamp(composite), 4),
            source_scores=source_sentiments,
        )

    # ------------------------------------------------------------------ #
    # Internal scoring
    # ------------------------------------------------------------------ #

    async def _analyze_news(
        self, events: list[NewsEvent]
    ) -> list[tuple[NewsEvent, float]]:
        """Score news events using Ollama, FinBERT, or VADER (in priority order).

        Limited to 5 headlines per call to avoid timeout cascades when using
        Ollama — each headline is a separate LLM request.
        """
        # Cap at 5 most recent headlines to prevent timeout cascade
        events = events[:5]
        results: list[tuple[NewsEvent, float]] = []
        for event in events:
            text = self._event_text(event)
            if self._use_ollama and self._ollama is not None:
                score = await self._ollama_score(text)
            elif self._use_finbert and self._finbert_pipeline is not None:
                score = self._finbert_score(text)
            else:
                score = self._vader_score(text)
            results.append((event, score))
        return results

    async def _ollama_score(self, text: str) -> float:
        """Score text via Ollama LLM; falls back to VADER when unavailable."""
        if self._ollama is None:
            return self._vader_score(text)
        # If all Ollama model circuits are open, skip directly to VADER
        if self._ollama.all_circuits_open:
            return self._vader_score(text)
        try:
            score = await self._ollama.analyze_text(text)
            # analyze_text returns None on failure/parse error (Worker 3 change).
            # Genuine 0.0 (neutral) passes through; only actual failures fall back.
            if score is None:
                return self._vader_score(text)
            return score
        except Exception as exc:
            logger.warning("Ollama scoring failed (%s), falling back to VADER", exc)
            return self._vader_score(text)

    def _analyze_social(
        self, events: list[NewsEvent]
    ) -> list[tuple[NewsEvent, float]]:
        """Score social events using VADER."""
        results: list[tuple[NewsEvent, float]] = []
        for event in events:
            text = self._event_text(event)
            score = self._vader_score(text)
            results.append((event, score))
        return results

    def _finbert_score(self, text: str) -> float:
        """Score text using FinBERT.

        FinBERT returns labels: 'positive', 'negative', 'neutral'
        with confidence scores. We map to [-1.0, +1.0].
        """
        if self._finbert_pipeline is None:
            return self._vader_score(text)

        try:
            # Truncate to 512 tokens (FinBERT max)
            truncated = text[:512]
            outputs = self._finbert_pipeline(truncated)
            # outputs is a list of list of dicts:
            # [[{'label': 'positive', 'score': 0.9}, ...]]
            if not outputs:
                return 0.0

            label_scores = outputs[0] if isinstance(outputs[0], list) else outputs
            score_map: dict[str, float] = {}
            for item in label_scores:
                score_map[item["label"]] = item["score"]

            positive = score_map.get("positive", 0.0)
            negative = score_map.get("negative", 0.0)
            neutral = score_map.get("neutral", 0.0)
            # Attenuate by non-neutral confidence: a headline scored 60% neutral
            # should not contribute a strong directional signal.
            raw = positive - negative
            return round(_clamp(raw * (1.0 - neutral)), 4)

        except Exception:
            logger.warning("FinBERT scoring failed, falling back to VADER")
            return self._vader_score(text)

    def _vader_score(self, text: str) -> float:
        """Score text using VADER.

        VADER's compound score is already in [-1.0, +1.0].
        """
        scores = self._vader.polarity_scores(text)
        return round(scores["compound"], 4)

    @staticmethod
    def _event_text(event: NewsEvent) -> str:
        """Combine headline and snippet for analysis."""
        parts = [event.headline]
        if event.content_snippet:
            parts.append(event.content_snippet)
        return " ".join(parts)


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, value))
