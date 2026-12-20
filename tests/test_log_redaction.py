"""Handler output redacts secrets without altering ordinary messages."""

import io
import logging
import sys

import pytest

from mrmrktkt.core.log_redaction import install


@pytest.fixture
def log_output():
    loggers = [logging.getLogger(name) for name in ("httpx", "httpx2", "httpcore")]
    previous_levels = [logger.level for logger in loggers]
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    install([handler])
    try:
        yield handler, output
    finally:
        handler.close()
        for logger, level in zip(loggers, previous_levels):
            logger.setLevel(level)


def test_telegram_token_in_percent_args_is_redacted(log_output):
    handler, output = log_output
    token = "bot123456789:" + "a" * 35
    record = logging.LogRecord(
        "telegram", logging.INFO, __file__, 1,
        "POST https://api.telegram.org/%s/getUpdates", (token,), None,
    )

    handler.handle(record)

    assert output.getvalue() == "POST https://api.telegram.org/bot<redacted>/getUpdates\n"
    assert record.args is None


def test_anthropic_key_is_redacted(log_output):
    handler, output = log_output
    key = "sk-ant-" + "a" * 40
    record = logging.LogRecord(
        "anthropic", logging.WARNING, __file__, 1,
        "API key: %s", (key,), None,
    )

    handler.handle(record)

    assert output.getvalue() == "API key: sk-ant-<redacted>\n"


def test_slack_bot_token_is_redacted(log_output):
    handler, output = log_output
    token = "xoxb-123456-789012-" + "a" * 24
    record = logging.LogRecord(
        "slack", logging.WARNING, __file__, 1,
        "Authorization: Bearer %s", (token,), None,
    )

    handler.handle(record)

    assert output.getvalue() == "Authorization: Bearer xox<redacted>\n"


def test_bare_telegram_token_in_message_is_redacted(log_output):
    handler, output = log_output
    token = "8599054785:" + "a" * 35
    ordinary = "18:54:34 HTTP/1.1 200 OK 12:30"
    record = logging.LogRecord(
        "telegram", logging.INFO, __file__, 1,
        f"Token: {token} {ordinary}", (), None,
    )

    handler.handle(record)

    assert output.getvalue() == f"Token: <redacted-telegram-token> {ordinary}\n"


def test_telegram_token_in_exception_is_redacted(log_output):
    handler, output = log_output
    token = "bot123456789:" + "a" * 35
    try:
        raise ValueError(f"Request failed: https://api.telegram.org/{token}/getUpdates")
    except ValueError:
        record = logging.LogRecord(
            "telegram", logging.ERROR, __file__, 1,
            "Request failed", (), sys.exc_info(),
        )

    handler.handle(record)

    assert "bot<redacted>" in output.getvalue()
    assert token not in output.getvalue()


def test_ordinary_message_is_unchanged(log_output):
    handler, output = log_output
    record = logging.LogRecord(
        "mrmrktkt", logging.INFO, __file__, 1,
        "Processed %d symbols", (12,), None,
    )

    handler.handle(record)

    assert output.getvalue() == "Processed 12 symbols\n"


def test_install_sets_http_loggers_to_warning(log_output):
    for name in ("httpx", "httpx2", "httpcore"):
        assert logging.getLogger(name).level == logging.WARNING
