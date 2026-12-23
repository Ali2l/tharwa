"""Judge output contract; semantic rejection belongs to the per-thesis limits."""

import re
import unicodedata
from datetime import date
from html import unescape
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator


def clean_text(value: str) -> str:
    """Remove control and formatting characters, including bidirectional overrides."""
    return "".join(char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Cs"})


def _line_text(value: str, *, multiline: bool = False) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "\n".join(clean_text(line) for line in value.split("\n")) if multiline else clean_text(
        value.replace("\n", " "),
    )


def bounded_text(value: str, limit: int, *, multiline: bool = False) -> str:
    value = _line_text(value, multiline=multiline)
    marker = "… [truncated]"
    return value if len(value) <= limit else value[:limit - len(marker)] + marker


class _TextModel(BaseModel):
    _display_fields: ClassVar[set[str]] = set()
    _multiline_fields: ClassVar[set[str]] = set()
    _literal_angle_fields: ClassVar[set[str]] = set()

    @field_validator("expected_gain_pct", "max_loss_pct", mode="before", check_fields=False)
    @classmethod
    def gain_is_number(cls, value, info):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError(f"{info.field_name} must be a number")
        return value

    @field_validator("*")
    @classmethod
    def strip_controls(cls, value, info):
        if not isinstance(value, str):
            return value
        if info.field_name in cls._display_fields | cls._multiline_fields:
            return _plain_text(value, multiline=info.field_name in cls._multiline_fields,
                               literal_angles=info.field_name in cls._literal_angle_fields)
        return clean_text(value)


class Pick(_TextModel):
    _display_fields = {"reason"}
    symbol: str
    reason: str


class Scenario(_TextModel):
    _multiline_fields = {"description"}
    name: str
    description: str
    picks: list[Pick]


class ThesisProposal(_TextModel):
    _display_fields = {"title"}
    _multiline_fields = {"story", "trigger", "proven_wrong_if"}
    _literal_angle_fields = {"title"}
    kind: Literal["enter_now", "wait_for_trigger"]
    title: str
    story: str
    scenarios: list[Scenario]
    trigger: str
    deadline: date
    proven_wrong_if: str
    conviction: Literal["low", "medium", "high"]
    holding_days: int
    expected_gain_pct: float = Field(gt=0, le=300, allow_inf_nan=False)
    max_loss_pct: float = Field(gt=0, le=50, allow_inf_nan=False)


class ThesisReview(_TextModel):
    _multiline_fields = {"reason"}
    thesis_id: int
    verdict: Literal["keep", "trigger_not_yet", "scenario_happened", "proven_wrong", "close_other", "renew"]
    scenario: str | None = None
    reason: str
    expected_gain_pct: float | None = Field(default=None, gt=0, le=300, allow_inf_nan=False)

    @model_validator(mode="after")
    def happened_requires_scenario(self) -> "ThesisReview":
        if self.verdict == "scenario_happened" and (self.scenario is None or not self.scenario.strip()):
            raise ValueError("scenario_happened requires a scenario")
        return self


def _plain_text(
    value: str, limit: int | None = None, *, multiline: bool = False, literal_angles: bool = False,
) -> str:
    """Keep display copy readable while removing formatting and link destinations."""
    value = unescape(value).replace("\r\n", "\n").replace("\r", "\n")
    value = "".join(char for char in value
                    if char in "\n\r\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"})
    value = re.sub(r"(?m)^[ \t]*\[[^]\n]+\]:[ \t]*\S+.*$", "", value)
    value = re.sub(r"!?\[([^]\n]*)\]\([^\n)]*\)", r"\1", value)
    value = re.sub(r"\[([^]\n]+)\]\[[^]\n]*\]", r"\1", value)
    value = re.sub(r"<!--[\s\S]*?-->|<!DOCTYPE[^>]*>", "", value, flags=re.IGNORECASE)
    if literal_angles:
        # Idea titles historically permit literal prose such as <Grid & "power">.
        # Prompt delimiters, declarations and malformed slash tags are still markup.
        value = re.sub(r"<(?:[!?|][^>]*|/?[A-Za-z][A-Za-z0-9:_-]*/[^>]*)>", "", value)
        value = re.sub(
            r"</?[A-Za-z][A-Za-z0-9:_-]*(?:\s+[A-Za-z_:][A-Za-z0-9_:.-]*"
            r'''(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*\s*/?>''', "", value,
        )
    else:
        value = re.sub(r"<[^>]*>", "", value)
    value = re.sub(r"(?m)^[ \t]*(?:={2,}|-{2,}|(?:[-*_][ \t]*){3,})[ \t]*$", "", value)
    value = re.sub(r"(?m)^[ \t]*(?:#{1,6}[ \t]*|>[ \t]*|[-+*][ \t]+|\d+[.)][ \t]+)", "", value)
    value = re.sub(r"[*`~]|(?<!\w)_+|_+(?!\w)", "", value)
    # Removing formatting can reveal a URL (for example https**://example.test).
    value = re.sub(r"<?(?:[a-z][a-z0-9+.-]*://|www\.|mailto:)[^\s<>]+>?", "", value, flags=re.IGNORECASE)
    lines = [" ".join(line.split()) for line in value.split("\n")]
    value = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() if multiline else " ".join(
        line for line in lines if line
    )
    return bounded_text(value, limit, multiline=multiline) if limit is not None else value


class _BriefingTextModel(_TextModel):
    _text_limits: ClassVar[dict[str, int]] = {}

    @field_validator("*", mode="before")
    @classmethod
    def clean_display_text(cls, value, info):
        if isinstance(value, str) and info.field_name in cls._text_limits:
            return _plain_text(value, cls._text_limits[info.field_name],
                               multiline=info.field_name in cls._multiline_fields)
        return value


_PLAIN_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,4})?$")


class BriefingTicker(_TextModel):
    symbol: str = Field(pattern=_PLAIN_TICKER.pattern)
    listed: bool = False


def _briefing_symbols(values: list, limit: int) -> list[dict]:
    """Use the same plain ticker pattern as context.valid_symbol; ignore model flags."""
    result, seen = [], set()
    for value in values:
        symbol = value.get("symbol") if isinstance(value, dict) else value
        if isinstance(value, BriefingTicker):
            symbol = value.symbol
        if not isinstance(symbol, str):
            continue
        symbol = symbol.strip().upper()
        if _PLAIN_TICKER.fullmatch(symbol) and symbol not in seen:
            result.append({"symbol": symbol, "listed": False})
            seen.add(symbol)
    return result[:limit]


class BriefingMoving(_BriefingTextModel):
    _text_limits = {"why": 200}
    _multiline_fields = {"why"}
    symbols: list[BriefingTicker] = Field(min_length=1, max_length=4)
    direction: Literal["up", "down"]
    why: str = Field(min_length=1, max_length=200)

    @field_validator("symbols", mode="before")
    @classmethod
    def clean_symbols(cls, value):
        return _briefing_symbols(value, 4) if isinstance(value, list) else value


class BriefingEvent(_BriefingTextModel):
    _text_limits = {"event": 80, "if_good": 160, "if_bad": 160}
    _multiline_fields = {"if_good", "if_bad"}
    date: date
    event: str = Field(min_length=1, max_length=80)
    if_good: str = Field(min_length=1, max_length=160)
    if_bad: str = Field(min_length=1, max_length=160)

    @field_validator("date", mode="before")
    @classmethod
    def iso_date_only(cls, value):
        if type(value) is date:
            return value
        if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
            raise ValueError("date must use YYYY-MM-DD")
        return date.fromisoformat(value)


class BriefingStory(_BriefingTextModel):
    _text_limits = {"title": 80, "note": 240}
    _multiline_fields = {"note"}
    title: str = Field(min_length=1, max_length=80)
    symbols: list[BriefingTicker] = Field(max_length=6)
    stance: Literal["candidate", "watch", "avoid"]
    note: str = Field(min_length=1, max_length=240)

    @field_validator("symbols", mode="before")
    @classmethod
    def clean_symbols(cls, value):
        return _briefing_symbols(value, 6) if isinstance(value, list) else value


def _clean_caveat(value):
    return _plain_text(value, 160, multiline=True) if isinstance(value, str) else value


class Briefing(_BriefingTextModel):
    _text_limits = {"headline": 160}
    headline: str = Field(min_length=1, max_length=160)
    mood: Literal["calm", "mixed", "nervous"]
    moving: list[BriefingMoving] = Field(max_length=6)
    calendar: list[BriefingEvent] = Field(max_length=6)
    watching: list[BriefingStory] = Field(max_length=8)
    caveats: list[Annotated[str, BeforeValidator(_clean_caveat), Field(min_length=1, max_length=160)]] = Field(
        max_length=4,
    )

    @field_validator("moving", mode="before")
    @classmethod
    def omit_empty_moves(cls, value):
        if not isinstance(value, list):
            return value
        return [item for item in value if not (
            isinstance(item, dict) and isinstance(item.get("symbols"), list)
            and not _briefing_symbols(item["symbols"], 4)
        )]

    @field_validator("calendar")
    @classmethod
    def soonest_first(cls, value):
        return sorted(value, key=lambda event: event.date)


class MarketCall(_BriefingTextModel):
    _text_limits = {"reason": 240}
    _multiline_fields = {"reason"}
    direction: Literal["up", "flat", "down"]
    reason: str = Field(min_length=1, max_length=240)


class StockRanks(BaseModel):
    best: list[str]
    worst: list[str]

    @classmethod
    def from_text(cls, best: str, worst: str) -> "StockRanks":
        return cls(best=re.split(r"[,;\s]+", best), worst=re.split(r"[,;\s]+", worst))

    @field_validator("best", "worst", mode="before")
    @classmethod
    def clean_symbols(cls, value):
        if not isinstance(value, list):
            return value
        symbols = (item.strip().upper() for item in value if isinstance(item, str))
        return list(dict.fromkeys(symbol for symbol in symbols if _PLAIN_TICKER.fullmatch(symbol)))


class TradingDecision(_TextModel):
    _multiline_fields = {"market_view"}
    market_view: str
    new_theses: list[ThesisProposal]
    reviews: list[ThesisReview]


class JudgeDecision(TradingDecision):
    briefing: Briefing
    market_call: MarketCall
    # The output grammar is at the API size limit. List fields are rejected
    # ("compiled grammar is too large"), so ranks are comma-separated strings.
    # Test any new output field against the real API before shipping.
    rank_best: str
    rank_worst: str


class ValidatedJudgeDecision(JudgeDecision):
    """A valid trading decision can survive missing or malformed display copy."""

    briefing: Briefing | None = None
    market_call: MarketCall | None = None
    rank_best: str | None = None
    rank_worst: str | None = None
    stock_ranks: StockRanks | None = None
