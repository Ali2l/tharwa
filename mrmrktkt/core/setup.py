# mrmrktkt/core/setup.py
"""First-run setup for Tharwa paper trading."""
from __future__ import annotations

import getpass
import logging
from pathlib import Path

import keyring
import yaml

logger = logging.getLogger(__name__)

KEYRING_SERVICE = "mrmrktkt"
DEFAULT_DATA_DIR = Path.home() / ".mrmrktkt"


def is_first_run(data_dir: Path = DEFAULT_DATA_DIR) -> bool:
    """Check if this is the first run by looking for the database file."""
    return not (data_dir / "mrmrktkt.db").exists()


class SetupWizard:
    """Collect credentials and create a paper config on first run."""

    def __init__(self, data_dir: Path = DEFAULT_DATA_DIR) -> None:
        self._data_dir = data_dir

    def _store_credential(self, key: str, value: str) -> None:
        """Store a credential in the OS keychain."""
        keyring.set_password(KEYRING_SERVICE, key, value)
        logger.debug("Stored credential: %s", key)

    def _get_credential(self, key: str) -> str | None:
        """Retrieve a credential from the OS keychain."""
        return keyring.get_password(KEYRING_SERVICE, key)

    def store_alpaca_credentials(
        self,
        api_key: str,
        api_secret: str,
    ) -> None:
        """Store Alpaca API credentials."""
        self._store_credential("alpaca_api_key", api_key)
        self._store_credential("alpaca_api_secret", api_secret)
        logger.info("Alpaca credentials stored in OS keychain")

    def store_telegram_credentials(
        self,
        token: str,
        chat_id: str,
    ) -> None:
        """Store Telegram bot token and chat ID."""
        self._store_credential("telegram_token", token)
        self._store_credential("telegram_chat_id", chat_id)
        logger.info("Telegram credentials stored in OS keychain")

    def create_config(self, telegram_enabled: bool = False) -> Path:
        """Create a new v2 paper config without replacing an existing file."""
        self._data_dir.mkdir(parents=True, exist_ok=True)

        config = {
            "execution": {
                "mode": "paper",
                "live_training_wheels": True,
                "training_wheel_count": 10,
            },
            "risk": {
                "risk_per_trade_pct": 1.0,
                "max_positions": 10,
                "max_capital_pct": 80,
                "max_options_pct": 20,
                "max_sector_pct": 30,
                "daily_loss_pause_pct": 3,
            },
            "options": {
                "enabled": False,
                "compliance_level": "conservative",
            },
            "analysis": {
                "weights": {
                    "technical": 0.50,
                    "fundamental": 0.20,
                    "sentiment": 0.15,
                    "ml": 0.15,
                }
            },
            "broker": {
                "type": "alpaca",
                "alpaca_paper": True,
            },
            "dashboard": {
                "port": 9000,
                "host": "127.0.0.1",
            },
            "telegram": {
                "enabled": telegram_enabled,
            },
            "v2": {
                "enabled": True,
                "flatten_legacy_on_launch": False,
                "hold_share_pct": 60,
                "hunt_share_pct": 25,
                "crypto_share_pct": 15,
                "hold": {"enabled": True},
                "hunt": {"enabled": False},
                "crypto_swing": {"enabled": True, "mode": "paper"},
            },
        }

        config_path = self._data_dir / "config.yaml"
        with config_path.open("x") as file:
            yaml.safe_dump(config, file, sort_keys=False)
        logger.info("Config written to %s", config_path)
        return config_path

    async def run_interactive(self) -> None:
        """Collect paper credentials before startup, even with a prepared config."""
        print("\nTharwa - First Run Setup\n")
        print("Use a new, empty Alpaca paper account. Never use live keys.")
        api_key = getpass.getpass("Alpaca PAPER API key: ").strip()
        api_secret = getpass.getpass("Alpaca PAPER API secret: ").strip() if api_key else ""
        if not api_key or not api_secret:
            raise SystemExit(
                "An Alpaca PAPER API key and secret are required. Nothing was saved. "
                "Run 'python -m mrmrktkt' again when you have both."
            )
        self.store_alpaca_credentials(api_key, api_secret)
        print("Alpaca credentials saved to the OS keychain.\n")

        telegram_enabled = False
        if input("Set up Telegram alerts? [y/N]: ").strip().lower() == "y":
            token = getpass.getpass("Telegram bot token (from @BotFather): ").strip()
            chat_id = getpass.getpass("Telegram chat ID: ").strip()
            if token and chat_id:
                self.store_telegram_credentials(token, chat_id)
                telegram_enabled = True
                print("Telegram credentials saved to the OS keychain.")
            else:
                print("Skipping Telegram because the token or chat ID is missing.")

        try:
            config_path = self.create_config(telegram_enabled=telegram_enabled)
        except FileExistsError:
            print(f"\n{self._data_dir / 'config.yaml'} already exists.")
            print("Tharwa left it unchanged and will use its settings.")
            return

        print("\nSetup complete")
        print(f"Config: {config_path}")
        print("Mode: PAPER")
        print("Strategies: Hold on, Crypto on with simulated money, Hunting off")
        print(f"Telegram: {'Enabled' if telegram_enabled else 'Disabled'}")
        print("Dashboard: http://127.0.0.1:9000")
