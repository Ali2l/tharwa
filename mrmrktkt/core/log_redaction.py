"""Redact known secrets at logging output handlers."""

import logging
import re
from collections.abc import Iterable

_PATTERNS = (
    (re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{30,}"), "bot<redacted>"),
    (re.compile(r"(?<![A-Za-z0-9])\d{6,}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])"),
     "<redacted-telegram-token>"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"), "sk-ant-<redacted>"),
    (re.compile(r"xox[a-z]-[A-Za-z0-9-]{10,}"), "xox<redacted>"),
    (re.compile(r"xapp-[A-Za-z0-9-]{10,}"), "xapp-<redacted>"),
)


class SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            for pattern, replacement in _PATTERNS:
                message = pattern.sub(replacement, message)
            record.msg = message
            record.args = None

            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                for pattern, replacement in _PATTERNS:
                    record.exc_text = pattern.sub(replacement, record.exc_text)
            if record.stack_info:
                for pattern, replacement in _PATTERNS:
                    record.stack_info = pattern.sub(replacement, record.stack_info)
        except Exception:  # noqa: BLE001
            # Logging must keep working even if a record cannot be rendered.
            return True
        return True


def install(handlers: Iterable[logging.Handler]) -> None:
    redaction_filter = SecretRedactionFilter()
    for handler in handlers:
        handler.addFilter(redaction_filter)
    for name in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
