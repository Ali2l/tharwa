"""Ollama-powered sentiment analyzer for financial text.

Uses a local Ollama instance (http://localhost:11434) to score news headlines
and social media posts. Provides much better financial context understanding
than rule-based VADER by leveraging an LLM that understands phrases like
"beat earnings expectations", "Fed signals hawkish pivot", etc.

Supports multiple models with role-based routing:
- Primary model: finance-tuned fast model for routine scoring
- Reasoning model: deeper model for ambiguous/high-impact analysis
- Fallback chain: tried in order when primary is unavailable

Falls back gracefully to 0.0 (neutral) on any error so it never disrupts
the analysis pipeline.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

import httpx

from mrmrktkt.core.circuit_breaker import CircuitBreaker

logger = logging.getLogger(__name__)

_SCORE_CACHE: dict[str, tuple[float, float]] = {}  # hash -> (score, timestamp)
_CACHE_TTL = 3600.0  # 1 hour

_SYSTEM_PROMPT = """\
You are a financial sentiment analyzer. Score the financial sentiment of the given text.
Return ONLY a JSON object: {"score": X} where X is a number from -1.0 to +1.0.

Scoring guide with examples:
- {"score": -0.85} extremely bearish: bankruptcy, fraud charges, massive losses
- {"score": -0.55} bearish: earnings miss, downgrades, rate hikes, layoffs
- {"score": -0.25} slightly bearish: slowing growth, cautious outlook, minor dip
- {"score": 0.0} neutral: routine events, index listings, scheduled meetings
- {"score": 0.25} slightly bullish: meets expectations, stable growth, minor upgrade
- {"score": 0.55} bullish: earnings beat, strong revenue, new product launch
- {"score": 0.85} extremely bullish: record revenue, FDA approval, massive deal

Important: Financial news tends to sound positive. Be critical — routine good news \
(analyst maintains rating, stock in index) deserves only +0.1 to +0.2. Reserve +0.5 \
and above for genuinely surprising positive events. Use the FULL range with two decimal \
places of precision.

If the text has no financial sentiment (price quotes, data tables, listings), return {"score": 0.0}.
Return ONLY the JSON, nothing else.\
"""

_FIRST_REQUEST_TIMEOUT = 90.0  # Model cold load can take 30-60s
_REQUEST_TIMEOUT = 45.0  # Normal requests (30B models need more than 15s)


class OllamaSentimentAnalyzer:
    """LLM-backed sentiment analyzer using a local Ollama instance.

    Routes requests to the best available model:
    - ``primary_model`` is tried first (finance-tuned, fast)
    - ``fallback_models`` are tried in order if primary is unavailable
    - ``reasoning_model`` is used by :meth:`deep_analyze` for complex analysis

    Args:
        primary_model: Finance-tuned model tag, tried first for routine scoring.
        reasoning_model: Deeper model for :meth:`deep_analyze` calls.
        fallback_models: Ordered list of fallback model tags.
        base_url: Base URL of the running Ollama service.
    """

    def __init__(
        self,
        primary_model: str = "gemma3:12b",
        reasoning_model: str = "deepseek-r1:14b",
        fallback_models: list[str] | None = None,
        base_url: str = "http://localhost:11434",
    ) -> None:
        self._primary = primary_model
        self._reasoning = reasoning_model
        self._fallbacks = fallback_models if fallback_models is not None else ["llama3.1:8b"]
        self._base_url = base_url.rstrip("/")
        self._generate_url = self._base_url + "/api/generate"
        self._health_url = self._base_url + "/api/tags"
        self._available_models: set[str] = set()
        self._warmed_up: bool = False
        self._enabled: bool = True
        # Per-model circuit breakers so one failing model doesn't block others.
        # Local service: open after 3 failures, recover after 60s.
        self._model_circuits: dict[str, CircuitBreaker] = {}
        self._circuit_open_logged: set[str] = set()  # suppress repeated warnings
        # Limit concurrent Ollama inference requests — a 30B model on a single
        # GPU handles 2-3 parallel requests efficiently; more causes queueing
        # and timeouts when 49 symbols are scanned simultaneously.
        self._semaphore = asyncio.Semaphore(3)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value
        logger.info("Ollama sentiment %s (GPU kill switch)", "enabled" if value else "disabled")

    async def check_available_models(self) -> None:
        """Query Ollama and populate ``_available_models`` with installed models."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(self._health_url)
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
                self._available_models = {m.get("name", "") for m in data.get("models", [])}
                logger.debug(
                    "Ollama available models: %s",
                    sorted(self._available_models),
                )
        except Exception as exc:
            logger.warning("Ollama model discovery failed: %s", exc)
            self._available_models = set()

    def _model_available(self, model: str) -> bool:
        """Check if a model is in the known available set (prefix-match aware)."""
        if model in self._available_models:
            return True
        # Accept prefix match e.g. "llama3.1" matches "llama3.1:8b"
        prefix = model.split(":")[0]
        return any(m == model or m.startswith(prefix) for m in self._available_models)

    async def is_available(self) -> bool:
        """Return True if Ollama is reachable and at least one usable model is available."""
        await self.check_available_models()
        if not self._available_models:
            return False
        # Available if primary or any fallback is present
        all_models = [self._primary] + list(self._fallbacks)
        available = any(self._model_available(m) for m in all_models)
        if not available:
            logger.warning(
                "Ollama is running but none of the configured models found. "
                "Run: ollama pull %s",
                self._primary,
            )
        return available

    async def warm_up(self) -> None:
        """Pre-load the primary model by sending a trivial request.

        Cold-loading a large model (e.g. qwen3:30b) can take 30-60 seconds.
        Calling this once at startup avoids timeout cascades during the first
        analysis cycle.
        """
        if not self._available_models:
            await self.check_available_models()

        for model in [self._primary] + self._fallbacks:
            if self._model_available(model):
                try:
                    logger.info("Warming up Ollama model: %s", model)
                    async with httpx.AsyncClient(timeout=_FIRST_REQUEST_TIMEOUT) as client:
                        resp = await client.post(
                            self._generate_url,
                            json={
                                "model": model,
                                "prompt": "test",
                                "stream": False,
                                "options": {"num_predict": 1},
                            },
                        )
                        if resp.status_code == 200:
                            logger.info("Model %s warmed up successfully", model)
                            self._warmed_up = True
                            return
                except Exception:
                    logger.warning("Failed to warm up %s", model)

        logger.warning("No Ollama models could be warmed up")

    def _get_circuit(self, model: str) -> CircuitBreaker:
        """Get or create a per-model circuit breaker."""
        if model not in self._model_circuits:
            self._model_circuits[model] = CircuitBreaker(failure_threshold=3, recovery_timeout=60.0)
        return self._model_circuits[model]

    @property
    def all_circuits_open(self) -> bool:
        """True if all configured models have open circuit breakers."""
        all_models = [self._primary] + list(self._fallbacks)
        return all(
            not self._get_circuit(m).is_available()
            for m in all_models
            if self._model_available(m)
        )

    async def analyze_text(self, text: str) -> float | None:
        """Score text using the best available model.

        Tries primary model first, then fallbacks in order.

        Returns:
            float in [-1.0, +1.0], or None when no model is available or all
            models fail so the caller can distinguish "Ollama unavailable" from
            a genuine neutral score of 0.0.
        """
        if not self._enabled:
            return None

        # Check headline cache
        cache_key = hashlib.md5(text.encode()).hexdigest()
        cached = _SCORE_CACHE.get(cache_key)
        if cached is not None:
            score, ts = cached
            if time.monotonic() - ts < _CACHE_TTL:
                return score
            else:
                del _SCORE_CACHE[cache_key]

        # Periodic cleanup: cap cache at 10000 entries
        if len(_SCORE_CACHE) > 10000:
            now = time.monotonic()
            expired = [k for k, (_, ts) in _SCORE_CACHE.items() if now - ts > _CACHE_TTL]
            for k in expired:
                del _SCORE_CACHE[k]

        if not self._available_models:
            await self.check_available_models()

        # Try primary
        if self._model_available(self._primary):
            score = await self._query_model(self._primary, text)
            if score is not None:
                _SCORE_CACHE[cache_key] = (score, time.monotonic())
                return score

        # Try fallbacks in order
        for model in self._fallbacks:
            if self._model_available(model):
                score = await self._query_model(model, text)
                if score is not None:
                    _SCORE_CACHE[cache_key] = (score, time.monotonic())
                    return score

        # Only log once when all models become unavailable
        if "all_unavailable" not in self._circuit_open_logged:
            self._circuit_open_logged.add("all_unavailable")
            logger.warning("No Ollama model available for sentiment scoring (suppressing repeats)")
        return None  # all models exhausted — caller should use fallback

    async def deep_analyze(self, text: str) -> dict[str, Any]:
        """Deep financial analysis using the reasoning model.

        Produces a structured result with score, confidence, and reasoning.
        Suitable for high-impact news or ambiguous sentiment where a simple
        score is insufficient.

        Returns:
            dict with keys: ``score`` (float), ``confidence`` (float),
            ``reasoning`` (str).  Falls back gracefully on any error.
        """
        if not self._enabled:
            return {"score": 0.0, "confidence": 0.0, "reasoning": "ollama disabled"}

        if not self._available_models:
            await self.check_available_models()

        model = (
            self._reasoning
            if self._model_available(self._reasoning)
            else self._primary
        )
        # If neither reasoning nor primary available, try first available fallback
        if not self._model_available(model):
            for fb in self._fallbacks:
                if self._model_available(fb):
                    model = fb
                    break
            else:
                return {"score": 0.0, "confidence": 0.0, "reasoning": "no model available"}

        prompt = (
            "You are a financial analyst. Analyze this text and provide:\n"
            "1. Sentiment score (-1.0 bearish to +1.0 bullish)\n"
            "2. Confidence (0.0 to 1.0)\n"
            "3. Key reasoning (1-2 sentences)\n\n"
            'Return ONLY JSON: {"score": 0.5, "confidence": 0.8, "reasoning": "..."}\n\n'
            f"Text: {text}"
        )

        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1},
        }

        deep_timeout = (_REQUEST_TIMEOUT if self._warmed_up else _FIRST_REQUEST_TIMEOUT) * 2

        try:
            async with httpx.AsyncClient(timeout=deep_timeout) as client:
                resp = await client.post(self._generate_url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw: str = data.get("response", "")
                return self._parse_deep_response(raw, text)
        except httpx.TimeoutException:
            logger.warning("Ollama deep_analyze timed out for text: %.60s", text)
        except Exception as exc:
            logger.warning("Ollama deep_analyze failed (%s): %.60s", exc, text)

        return {"score": 0.0, "confidence": 0.0, "reasoning": "analysis failed"}

    async def analyze_batch(self, texts: list[str]) -> list[float | None]:
        """Score a list of texts sequentially.

        Ollama doesn't have a native batch endpoint; requests are sent one at
        a time. Returns a list of scores parallel to the input list. Entries
        are None when a model is unavailable (mirrors analyze_text semantics).
        """
        if not self._enabled:
            return [None] * len(texts)

        scores: list[float | None] = []
        for text in texts:
            score = await self.analyze_text(text)
            scores.append(score)
        return scores

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    async def _query_model(self, model: str, text: str) -> float | None:
        """Send a single request to Ollama and return parsed score.

        Returns None on timeout or HTTP error so callers can try the next model.
        Returns 0.0 (parse failure) when the model responded but produced
        unparseable output.
        """
        circuit = self._get_circuit(model)
        if not circuit.is_available():
            # Log once per model when circuit opens, not every call
            if model not in self._circuit_open_logged:
                self._circuit_open_logged.add(model)
                logger.warning("Ollama circuit breaker OPEN for model %s (will retry after recovery)", model)
            return None

        payload = {
            "model": model,
            "system": _SYSTEM_PROMPT,
            "prompt": text,
            "stream": False,
            "options": {"temperature": 0.1},
        }

        timeout = _REQUEST_TIMEOUT if self._warmed_up else _FIRST_REQUEST_TIMEOUT

        async with self._semaphore:
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(self._generate_url, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    raw_response: str = data.get("response", "")
                    # First successful response means model is loaded
                    self._warmed_up = True
                    circuit.record_success()
                    # Clear suppression flags on recovery
                    self._circuit_open_logged.discard(model)
                    self._circuit_open_logged.discard("all_unavailable")
                    score = self._parse_score(raw_response, text)
                    logger.debug(
                        "Ollama scored '%.60s' as %.2f (model=%s, %.1fs)",
                        text, score, model,
                        data.get("total_duration", 0) / 1e9,
                    )
                    return score
            except httpx.TimeoutException:
                circuit.record_failure()
                logger.warning("Ollama request timed out (model=%s, timeout=%.0fs) for text: %.60s", model, timeout, text)
                return None
            except Exception as exc:
                circuit.record_failure()
                logger.warning("Ollama request failed (model=%s, error=%s): %.60s", model, exc, text)
                return None

    def _parse_score(self, response: str, original_text: str) -> float:
        """Extract the score float from the LLM JSON response."""
        response = response.strip()

        # Try direct JSON parse first
        try:
            parsed = json.loads(response)
            return _clamp(float(parsed["score"]))
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            pass

        # Fallback: find the first {...} block in the response
        start = response.find("{")
        end = response.rfind("}") + 1
        if start != -1 and end > start:
            try:
                parsed = json.loads(response[start:end])
                return _clamp(float(parsed["score"]))
            except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                pass

        logger.warning(
            "Could not parse Ollama score from response %r for text: %.60s",
            response[:100],
            original_text,
        )
        return 0.0

    def _parse_deep_response(self, response: str, original_text: str) -> dict[str, Any]:
        """Parse deep_analyze JSON response into a structured dict."""
        response = response.strip()

        for attempt in (response, response[response.find("{"):response.rfind("}") + 1]):
            if not attempt or attempt == response[1:0]:  # guard empty slice
                continue
            try:
                parsed = json.loads(attempt)
                return {
                    "score": _clamp(float(parsed.get("score", 0.0))),
                    "confidence": max(0.0, min(1.0, float(parsed.get("confidence", 0.5)))),
                    "reasoning": str(parsed.get("reasoning", "")),
                }
            except (json.JSONDecodeError, ValueError, TypeError):
                continue

        logger.warning(
            "Could not parse Ollama deep response %r for text: %.60s",
            response[:100],
            original_text,
        )
        return {"score": 0.0, "confidence": 0.0, "reasoning": "parse failed"}


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, value))
