# tests/test_config.py
from pathlib import Path

import pytest

from mrmrktkt.core.config import AppConfig, HuntSleeveConfig, load_config


def test_load_config_from_file(sample_config: Path):
    config = load_config(sample_config)
    assert config.execution.mode == "paper"
    assert config.risk.risk_per_trade_pct == 1.0
    assert config.risk.max_positions == 50
    assert config.options.enabled is False
    assert config.options.compliance_level == "conservative"


def test_load_config_defaults(tmp_data_dir: Path):
    """Config with missing keys should use defaults."""
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text("execution:\n  mode: paper\n")
    config = load_config(config_path)
    assert config.risk.risk_per_trade_pct == 1.0
    assert config.risk.max_positions == 50
    assert config.risk.max_capital_pct == 100
    assert config.risk.max_options_pct == 20
    assert config.risk.max_sector_pct == 100
    assert config.risk.daily_loss_pause_pct == 3


def test_load_config_missing_file_uses_defaults():
    config = load_config(Path("/nonexistent/config.yaml"))
    assert config.execution.mode == "paper"
    assert config.risk.risk_per_trade_pct == 1.0


def test_config_validation_rejects_invalid_mode(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text("execution:\n  mode: turbo\n")
    with pytest.raises(ValueError):
        load_config(config_path)


def test_slack_channels_validate_topics():
    with pytest.raises(ValueError, match="Unknown Slack topic"):
        AppConfig(slack={"channels": {"unknown": "C123456"}})

    channels = {"alerts": "C123456", "daily": "GABC1234"}
    assert AppConfig(slack={"channels": channels}).slack.channels == channels


def test_config_analysis_weights_sum_to_one(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text(
        """
analysis:
  weights:
    technical: 0.50
    fundamental: 0.20
    sentiment: 0.15
    ml: 0.15
"""
    )
    config = load_config(config_path)
    total = (
        config.analysis.weights.technical
        + config.analysis.weights.fundamental
        + config.analysis.weights.sentiment
        + config.analysis.weights.ml
    )
    assert abs(total - 1.0) < 0.001


def test_config_analysis_weights_reject_bad_sum(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text(
        """
analysis:
  weights:
    technical: 0.50
    fundamental: 0.50
    sentiment: 0.50
    ml: 0.50
"""
    )
    with pytest.raises(ValueError):
        load_config(config_path)


def test_hunt_learning_period_defaults_and_target_bounds():
    config = AppConfig()
    assert config.v2.hunt.learning_period is False
    assert config.v2.hunt.learning_target_open == 5
    for target in (1, 8):
        config = HuntSleeveConfig(learning_period=True, learning_target_open=target)
        assert config.learning_target_open == target


def test_hunt_lower_open_limit_loads_with_learning_disabled(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text("v2:\n  hunt:\n    max_open_theses: 4\n")

    config = load_config(config_path)

    assert config.v2.hunt.learning_period is False
    assert config.v2.hunt.learning_target_open == 5
    assert config.v2.hunt.max_open_theses == 4


def test_hunt_learning_target_exceeding_open_limit_is_rejected(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text(
        "v2:\n  hunt:\n    learning_period: true\n    max_open_theses: 4\n"
    )

    with pytest.raises(
        ValueError,
        match=(
            r"learning_target_open \(5\) must not exceed max_open_theses \(4\) "
            r"when learning_period is true"
        ),
    ):
        load_config(config_path)


def test_hunt_learning_target_at_open_limit_loads(tmp_data_dir: Path):
    config_path = tmp_data_dir / "config.yaml"
    config_path.write_text(
        "v2:\n  hunt:\n    learning_period: true\n"
        "    learning_target_open: 4\n    max_open_theses: 4\n"
    )

    config = load_config(config_path)

    assert config.v2.hunt.learning_period is True
    assert config.v2.hunt.learning_target_open == config.v2.hunt.max_open_theses == 4


@pytest.mark.parametrize("learning_period", [False, True])
def test_hunt_learning_target_zero_is_rejected(learning_period):
    with pytest.raises(ValueError, match="learning_target_open"):
        HuntSleeveConfig(learning_period=learning_period, learning_target_open=0)
