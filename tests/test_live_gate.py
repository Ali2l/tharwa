"""Account safety checks exercise real config objects and the bootstrap entry point."""
from unittest.mock import AsyncMock, patch

import pytest

from mrmrktkt.core.bootstrap import SystemBootstrap
from mrmrktkt.core.config import AppConfig
from mrmrktkt.execution.base import BrokerUnavailableError
from mrmrktkt.strategy.watchlist import WatchlistManager


def live_config(**changes):
    config = AppConfig(
        broker={"alpaca_paper": False}, execution={"mode": "live"},
        v2={"enabled": True, "live_confirmed": True, "flatten_legacy_on_launch": False},
    )
    for path, value in changes.items():
        section, _, field = path.partition("__")
        setattr(getattr(config, section), field, value)
    return config


@pytest.mark.parametrize("config, message", [
    (live_config(execution__mode="paper"), "execution.mode: live and v2.live_confirmed: true"),
    (live_config(v2__live_confirmed=False), "owner's explicit go-live decision"),
    (live_config(v2__flatten_legacy_on_launch=True),
     "Refusing to start: selling existing positions at launch is not allowed on a live account."),
    (AppConfig(execution={"mode": "live"}, v2={"enabled": True}), "a paper account requires execution.mode: paper"),
    (live_config(broker__type="paper"), "a live account requires broker.type: alpaca"),
])
async def test_unsafe_accounts_fail_at_startup_before_any_io(tmp_path, monkeypatch, config, message):
    bootstrap = SystemBootstrap(tmp_path)
    monkeypatch.setattr(bootstrap, "_check_first_run", AsyncMock())
    monkeypatch.setattr("mrmrktkt.core.bootstrap.load_config", lambda _path: config)
    with pytest.raises(SystemExit) as error:
        await bootstrap.initialize()
    assert message in str(error.value)
    assert bootstrap.db is None and bootstrap.broker is None


@pytest.mark.parametrize("paper, mode", [(False, "live"), (False, "paper"), (True, "live")])
async def test_learning_period_refuses_real_money_at_startup(tmp_path, monkeypatch, paper, mode):
    config = AppConfig(
        broker={"alpaca_paper": paper}, execution={"mode": mode},
        v2={"enabled": False, "live_confirmed": True, "flatten_legacy_on_launch": False,
            "hunt": {"enabled": False, "learning_period": True}},
    )
    monkeypatch.setenv("MRMRKTKT_LIVE_TRADING", "yes")
    bootstrap = SystemBootstrap(tmp_path)
    monkeypatch.setattr(bootstrap, "_check_first_run", AsyncMock())
    monkeypatch.setattr("mrmrktkt.core.bootstrap.load_config", lambda _path: config)
    with pytest.raises(SystemExit, match="learning_period is paper-money only"):
        await bootstrap.initialize()
    assert bootstrap.db is None and bootstrap.broker is None


async def test_learning_period_allows_paper_account(tmp_path, monkeypatch):
    monkeypatch.delenv("MRMRKTKT_LIVE_TRADING", raising=False)
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = AppConfig(v2={"enabled": True, "hunt": {"enabled": True, "learning_period": True}})
    await bootstrap._check_live_gate()
    assert bootstrap.config.account_type == "paper"


@pytest.mark.parametrize("mode", ["paper", "alpaca_paper", "live"])
async def test_non_live_crypto_must_be_explicitly_disabled(tmp_path, mode):
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = live_config()
    bootstrap.config.v2.crypto_swing.enabled = True
    bootstrap.config.v2.crypto_swing.mode = mode
    with pytest.raises(SystemExit, match="Simulated or Alpaca paper strategies cannot share a live account's budget"):
        await bootstrap._check_live_gate()


async def test_paper_defaults_pass_without_live_confirmation(tmp_path, monkeypatch):
    monkeypatch.delenv("MRMRKTKT_LIVE_TRADING", raising=False)
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = AppConfig(v2={"enabled": True, "crypto_swing": {"enabled": True}})
    await bootstrap._check_live_gate()
    assert bootstrap.config.account_type == "paper"
    assert not bootstrap.config.v2.live_confirmed
    assert bootstrap.config.v2.flatten_legacy_on_launch


@pytest.mark.parametrize("confirmation", [None, "no", "yes", "YES"])
async def test_confirmed_live_account_still_requires_existing_environment_gate(tmp_path, monkeypatch, confirmation):
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = live_config()
    if confirmation is None:
        monkeypatch.delenv("MRMRKTKT_LIVE_TRADING", raising=False)
    else:
        monkeypatch.setenv("MRMRKTKT_LIVE_TRADING", confirmation)
    if confirmation in ("yes", "YES"):
        with patch("mrmrktkt.core.bootstrap.asyncio.sleep", new=AsyncMock()):
            await bootstrap._check_live_gate()
        assert bootstrap.config.account_type == "live"
    else:
        with pytest.raises(SystemExit, match="MRMRKTKT_LIVE_TRADING=yes"):
            await bootstrap._check_live_gate()


async def test_live_broker_never_falls_back_to_simulated_paper(tmp_path, monkeypatch):
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = live_config(v2__enabled=False)
    monkeypatch.setattr(bootstrap, "_alpaca_credentials", lambda: (None, None))
    with pytest.raises(BrokerUnavailableError):
        await bootstrap._init_broker()
    assert bootstrap.broker is None


@pytest.mark.parametrize("paper", [True, False])
def test_system_state_uses_broker_account_not_free_text_mode(tmp_path, paper):
    bootstrap = SystemBootstrap(tmp_path)
    bootstrap.config = AppConfig(broker={"alpaca_paper": paper},
                                 execution={"mode": "live" if paper else "paper"})
    bootstrap.tf_config = bootstrap.config.timeframe
    bootstrap.watchlist = WatchlistManager()
    bootstrap._init_system_state()
    assert bootstrap.system_state["mode"] == ("paper" if paper else "live")
    assert bootstrap.system_state["info"]["mode"] == bootstrap.system_state["mode"]
