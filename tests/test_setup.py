# tests/test_setup.py
"""Tests for first-run setup with temporary files and an in-memory keyring."""
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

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
