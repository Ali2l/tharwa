# tests/test_setup.py
"""Tests for first-run setup with temporary files and an in-memory keyring."""
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

import pytest
import yaml
from keyring.errors import NoKeyringError

from mrmrktkt.core.bootstrap import SystemBootstrap
from mrmrktkt.core.config import load_config
from mrmrktkt.core.setup import SetupWizard, is_first_run


@pytest.fixture
def data_dir(tmp_path):
    """Use a temp directory instead of ~/.mrmrktkt."""
    return tmp_path / ".mrmrktkt"


@pytest.fixture
def credentials():
    saved = {}

    def store(service, name, value):
        saved[service, name] = value

    with patch("mrmrktkt.core.setup.keyring") as keyring:
        keyring.set_password.side_effect = store
        yield saved


def test_is_first_run_no_db(data_dir):
    """First run when database file does not exist."""
    assert is_first_run(data_dir) is True


def test_is_first_run_db_exists(data_dir):
    """Not first run when database exists."""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "mrmrktkt.db").touch()
    assert is_first_run(data_dir) is False


@pytest.mark.parametrize("contents", [
    pytest.param(None, id="missing"),
    pytest.param("", id="empty"),
    pytest.param("execution: {mode: paper}", id="no-v2"),
    pytest.param("v2: {flatten_legacy_on_launch: false}", id="no-enabled"),
])
async def test_startup_rejects_implicit_legacy_engine(data_dir, contents):
    data_dir.mkdir()
    (data_dir / "mrmrktkt.db").touch()
    path = data_dir / "config.yaml"
    if contents is not None:
        path.write_text(contents)
    bootstrap = SystemBootstrap(data_dir)

    with (
        patch("mrmrktkt.core.bootstrap.Database", side_effect=AssertionError("opened database")),
        pytest.raises(SystemExit) as error,
    ):
        await bootstrap.initialize()

    message = str(error.value)
    assert str(path) in message and "config.example.yaml" in message
    assert "rename" in message and "python -m mrmrktkt" in message
    assert bootstrap.db is None and bootstrap.broker is None
    assert bootstrap.yahoo is None and bootstrap.news is None and bootstrap.social is None


@pytest.mark.parametrize("enabled", [False, True])
async def test_headless_startup_accepts_explicit_engine_choice(data_dir, enabled):
    data_dir.mkdir()
    (data_dir / "config.yaml").write_text(yaml.safe_dump({"v2": {"enabled": enabled}}))
    bootstrap = SystemBootstrap(data_dir)

    with (
        patch("sys.stdin", None),
        patch("mrmrktkt.core.bootstrap.Database", side_effect=RuntimeError("reached database")),
        pytest.raises(RuntimeError, match="reached database"),
    ):
        await bootstrap.initialize()

    assert bootstrap.config.v2.enabled is enabled


async def test_keyring_failure_allows_manual_setup_on_retry(data_dir, monkeypatch):
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("getpass.getpass", side_effect=["paper-key", "paper-secret"]),
        patch("mrmrktkt.core.setup.keyring.set_password",
              side_effect=[None, NoKeyringError("paper-secret")]),
        pytest.raises(SystemExit, match="Setup did not finish") as error,
    ):
        await SystemBootstrap(data_dir).initialize()

    message = str(error.value)
    assert "paper-secret" not in message and "paper-key" not in message
    assert "terminal" in message and "config.example.yaml" in message
    assert "MRMRKTKT_ALPACA_API_KEY" in message and "MRMRKTKT_ALPACA_API_SECRET" in message
    assert is_first_run(data_dir)
    assert not (data_dir / "config.yaml").exists()

    copyfile(Path(__file__).resolve().parents[1] / "config.example.yaml", data_dir / "config.yaml")
    monkeypatch.setenv("MRMRKTKT_ALPACA_API_KEY", "paper-key")
    monkeypatch.setenv("MRMRKTKT_ALPACA_API_SECRET", "paper-secret")
    bootstrap = SystemBootstrap(data_dir)
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch.object(SetupWizard, "run_interactive", side_effect=AssertionError("ran setup wizard")),
        patch("mrmrktkt.core.bootstrap.Database", side_effect=RuntimeError("reached database")),
        pytest.raises(RuntimeError, match="reached database"),
    ):
        await bootstrap.initialize()

    assert bootstrap.config.v2.enabled is True


@pytest.mark.parametrize("missing", ["secret", "config"])
async def test_incomplete_manual_setup_runs_wizard(data_dir, credentials, monkeypatch, missing):
    data_dir.mkdir()
    monkeypatch.setenv("MRMRKTKT_ALPACA_API_KEY", "paper-key")
    if missing == "secret":
        (data_dir / "config.yaml").write_text("v2: {enabled: true}")
        monkeypatch.delenv("MRMRKTKT_ALPACA_API_SECRET", raising=False)
    else:
        monkeypatch.setenv("MRMRKTKT_ALPACA_API_SECRET", "paper-secret")

    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("getpass.getpass", side_effect=["new-key", "new-secret"]),
        patch("builtins.input", return_value=""),
    ):
        await SystemBootstrap(data_dir)._check_first_run()

    assert credentials["mrmrktkt", "alpaca_api_secret"] == "new-secret"
    assert load_config(data_dir / "config.yaml").v2.enabled is True


def test_create_config_yaml(data_dir):
    """Create the data directory and enable Telegram when requested."""
    assert not data_dir.exists()
    path = SetupWizard(data_dir).create_config(telegram_enabled=True)
    assert path == data_dir / "config.yaml"
    config = yaml.safe_load(path.read_text())
    assert config["telegram"]["enabled"] is True
    assert config["risk"]["risk_per_trade_pct"] == 1.0
    assert config["risk"]["max_positions"] == 10


async def test_first_run_creates_v2_paper_config(data_dir, credentials):
    with (
        patch("getpass.getpass", side_effect=["paper-key", "paper-secret"]),
        patch("builtins.input", return_value=""),
    ):
        await SetupWizard(data_dir).run_interactive()

    config = load_config(data_dir / "config.yaml")
    assert config.execution.mode == "paper"
    assert config.broker.type == "alpaca"
    assert config.broker.alpaca_paper is True
    assert (config.dashboard.host, config.dashboard.port) == ("127.0.0.1", 9000)
    assert config.telegram.enabled is False
    assert config.v2.enabled is True
    assert config.v2.flatten_legacy_on_launch is False
    assert (config.v2.hold_share_pct, config.v2.hunt_share_pct, config.v2.crypto_share_pct) == (60, 25, 15)
    assert config.v2.hold.enabled is True
    assert config.v2.hunt.enabled is False
    assert config.v2.crypto_swing.enabled is True
    assert config.v2.crypto_swing.mode == "paper"
    assert credentials == {
        ("mrmrktkt", "alpaca_api_key"): "paper-key",
        ("mrmrktkt", "alpaca_api_secret"): "paper-secret",
    }


@pytest.mark.parametrize("key,secret", [("", "paper-secret"), ("paper-key", "  ")])
async def test_blank_keys_exit_without_saving(data_dir, credentials, key, secret):
    with (
        patch("getpass.getpass", side_effect=[key, secret]),
        patch("builtins.input", return_value=""),
        pytest.raises(SystemExit, match="python -m mrmrktkt.*again"),
    ):
        await SetupWizard(data_dir).run_interactive()

    assert credentials == {}
    assert not (data_dir / "config.yaml").exists()


async def test_first_run_preserves_existing_config(data_dir, credentials, capsys):
    data_dir.mkdir()
    path = data_dir / "config.yaml"
    original = b"# Keep my settings\r\ndashboard:\r\n  port: 9100\r\n"
    path.write_bytes(original)
    assert is_first_run(data_dir)
    with (
        patch("getpass.getpass", side_effect=["paper-key", "paper-secret", "token", "123"]),
        patch("builtins.input", return_value="y"),
    ):
        await SetupWizard(data_dir).run_interactive()

    assert path.read_bytes() == original
    assert "unchanged" in capsys.readouterr().out
    assert credentials == {
        ("mrmrktkt", "alpaca_api_key"): "paper-key",
        ("mrmrktkt", "alpaca_api_secret"): "paper-secret",
        ("mrmrktkt", "telegram_token"): "token",
        ("mrmrktkt", "telegram_chat_id"): "123",
    }


def test_example_config_uses_v2_paper_mode():
    config = load_config(Path(__file__).resolve().parents[1] / "config.example.yaml")
    assert config.v2.enabled is True
    assert config.execution.mode == "paper"
    assert config.broker.alpaca_paper is True
    assert config.v2.flatten_legacy_on_launch is False
    assert config.v2.hunt.enabled is False
    assert config.v2.crypto_swing.enabled is True
    assert config.v2.crypto_swing.mode == "paper"
