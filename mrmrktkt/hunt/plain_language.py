"""Pure, advisory shorthand checks for owner-facing Hunting idea text."""

import re
from collections.abc import Iterable, Mapping

PLAIN_LANGUAGE_TERMS = (
    "rsi", "macd", "pct_b", "bollinger", "ut bot", "beta", "multiple",
    "re-rate", "de-rate", "print", "guide", "capex", "bp", "bps",
    "mean-revert", "capitulation", "overhang", "oversold",
)
_PATTERNS = tuple(
    re.compile(
        r"(?<!\w)" + (r"(?:\d+(?:\.\d+)?)?" if term in {"bp", "bps"} else "")
        + re.escape(term).replace(r"\ ", r"\s+") + r"(?!\w)",
        re.IGNORECASE,
    )
    for term in PLAIN_LANGUAGE_TERMS
)


def plain_language_flags(texts: Iterable[str]) -> list[str]:
    """Return unique lowercase terms in fixed-list order without changing text.

    Matches use whole words, ignoring case; the phrase UT Bot allows whitespace.
    The units bp/bps also match a numeric prefix, such as 50bp or 25bps.
    An explained term is still flagged: this is a lexical audit, never a verdict.
    """
    texts = tuple(texts)
    return [term for term, pattern in zip(PLAIN_LANGUAGE_TERMS, _PATTERNS, strict=True)
            if any(pattern.search(text) for text in texts)]


def idea_plain_language_flags(proposal: Mapping) -> list[str]:
    """Check display prose only, excluding symbols and private research notes."""
    texts = [proposal.get(key, "") for key in ("title", "story", "trigger", "proven_wrong_if")]
    for scenario in proposal.get("scenarios", []):
        texts.extend((scenario.get("name", ""), scenario.get("description", "")))
        texts.extend(pick.get("reason", "") for pick in scenario.get("picks", []))
    return plain_language_flags(texts)
