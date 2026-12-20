"""Shared Anthropic credential handling and safe error categories.

Never expose SDK exception messages: they may include request or credential data.
"""
import re

import anthropic


class Unavailable(Exception):
    def __init__(self, reason: str, error_class: str | None = None):
        super().__init__(reason)
        self.error_class = error_class


def field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def api_error_class(exc: anthropic.APIError) -> str:
    body = field(exc, "body")
    detail = field(body, "error", body)
    kind = field(exc, "type") or field(detail, "type")
    status = field(exc, "status_code")
    message = (field(exc, "api_message") or field(detail, "message")
               or field(exc, "message", ""))
    low_credit = isinstance(message, str) and re.search(
        r"\b(?:credit(?:s)?(?: balance)? (?:is |are )?(?:too low|insufficient|exhausted|depleted)"
        r"|insufficient credit(?:s)?(?: balance)?|(?:no|not enough) credit(?:s)?)\b",
        message, re.IGNORECASE,
    )
    if kind == "billing_error" or (status in (400, 402, 403) and low_credit):
        return "credit"
    if isinstance(exc, anthropic.AuthenticationError) or status == 401 or kind == "authentication_error":
        return "authentication"
    if (isinstance(exc, (anthropic.RateLimitError, anthropic.InternalServerError))
            or status == 429 or (isinstance(status, int) and 500 <= status < 600)):
        return "temporary"
    return "other"



def create_client():
    try:
        client = anthropic.AsyncAnthropic()
    except (anthropic.CredentialsError, TypeError, ValueError) as exc:
        raise Unavailable("no_credentials", "authentication") from exc
    # The SDK supports environment, profile and federation credentials.
    if not any((client.api_key, client.auth_token, client.credentials)):
        raise Unavailable("no_credentials", "authentication")
    return client
