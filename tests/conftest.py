from pathlib import Path

import pytest


@pytest.fixture
def dashboard_client_options():
    """Dashboard tests use an explicit socket peer and an allowed Host."""
    return {"base_url": "http://localhost:9000", "client": ("127.0.0.1", 1234)}


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    """Provides a temporary directory for test data (config, DB, etc.)."""
    return tmp_path


@pytest.fixture
def sample_config(tmp_data_dir: Path) -> Path:
    """Creates a minimal config.yaml for tests."""
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text(
        """
execution:
  mode: paper
risk:
  risk_per_trade_pct: 1.0
  max_positions: 50
  max_capital_pct: 100
  max_options_pct: 20
  max_sector_pct: 100
  daily_loss_pause_pct: 3
options:
  enabled: false
  compliance_level: conservative
"""
    )
    return config_path
