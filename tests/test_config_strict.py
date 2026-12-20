# tests/test_config_strict.py
"""Regression tests for Pydantic extra='forbid' on all sub-configs.

Worker 1 adds extra='forbid' to every sub-config class and renames the
risk field to risk_per_trade_pct. These tests verify that unknown keys
are rejected and known keys are accepted.
"""
from pathlib import Path

import pytest
from pydantic import ValidationError

from mrmrktkt.core.config import (
    AppConfig,
    BrokerConfig,
    CryptoConfig,
    ExecutionConfig,
    OptionsConfig,
    RiskConfig,
    load_config,
)


# ---------------------------------------------------------------------------
# 1. RiskConfig rejects unknown keys
# ---------------------------------------------------------------------------


def test_risk_config_rejects_unknown_key():
    """RiskConfig with an unknown key raises ValidationError (extra=forbid)."""
    with pytest.raises(ValidationError):
        RiskConfig(risk_per_trade_typo=999)


# ---------------------------------------------------------------------------
# 2. RiskConfig accepts the correct field name
# ---------------------------------------------------------------------------


def test_risk_config_accepts_risk_per_trade_pct():
    """RiskConfig(risk_per_trade_pct=0.5) constructs without error."""
    cfg = RiskConfig(risk_per_trade_pct=0.5)
    assert cfg.risk_per_trade_pct == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# 3. ExecutionConfig rejects unknown keys
# ---------------------------------------------------------------------------


def test_execution_config_rejects_unknown_key():
    """ExecutionConfig with an unknown key raises ValidationError."""
    with pytest.raises(ValidationError):
        ExecutionConfig(nonexistent_field="bad_value")


def test_execution_config_accepts_valid_fields():
    """ExecutionConfig(mode='paper') constructs without error."""
    cfg = ExecutionConfig(mode="paper")
    assert cfg.mode == "paper"


# ---------------------------------------------------------------------------
# 4. OptionsConfig rejects unknown keys
# ---------------------------------------------------------------------------


def test_options_config_rejects_unknown_key():
    """OptionsConfig with a typo'd key raises ValidationError."""
    with pytest.raises(ValidationError):
        OptionsConfig(enable=True)  # correct field is 'enabled'


def test_options_config_accepts_valid_fields():
    """OptionsConfig(enabled=True) constructs without error."""
    cfg = OptionsConfig(enabled=True, compliance_level="moderate")
    assert cfg.enabled is True
    assert cfg.compliance_level == "moderate"


# ---------------------------------------------------------------------------
# 5. BrokerConfig rejects unknown keys
# ---------------------------------------------------------------------------


def test_broker_config_rejects_unknown_key():
    """BrokerConfig with an unknown key raises ValidationError."""
    with pytest.raises(ValidationError):
        BrokerConfig(broker_name="alpaca")  # correct field is 'type'


def test_broker_config_accepts_valid_fields():
    """BrokerConfig(type='alpaca') constructs without error."""
    cfg = BrokerConfig(type="alpaca", alpaca_paper=True)
    assert cfg.type == "alpaca"
    assert cfg.alpaca_paper is True


# ---------------------------------------------------------------------------
# 6. CryptoConfig rejects unknown keys
# ---------------------------------------------------------------------------


def test_crypto_config_rejects_unknown_key():
    """CryptoConfig with an unknown key raises ValidationError."""
    with pytest.raises(ValidationError):
        CryptoConfig(risk_per_trade=0.5)  # correct field is 'risk_per_trade_pct'


def test_crypto_config_accepts_valid_fields():
    """CryptoConfig(risk_per_trade_pct=0.5) constructs without error."""
    cfg = CryptoConfig(risk_per_trade_pct=0.5)
    assert cfg.risk_per_trade_pct == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# 7. AppConfig rejects unknown top-level keys
# ---------------------------------------------------------------------------


def test_app_config_rejects_unknown_key():
    """AppConfig with an unknown top-level key raises ValidationError."""
    with pytest.raises(ValidationError):
        AppConfig(unknown_section={"foo": "bar"})


# ---------------------------------------------------------------------------
# 8. load_config with unknown YAML key raises error
# ---------------------------------------------------------------------------


def test_load_config_rejects_unknown_yaml_key(tmp_path: Path):
    """A config.yaml with an unrecognized risk key raises ValidationError."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "risk:\n"
        "  risk_per_trade_pct: 1.0\n"
        "  totally_made_up_field: 999\n"
    )
    with pytest.raises((ValidationError, Exception)):
        load_config(config_path)


# ---------------------------------------------------------------------------
# 9. load_config succeeds with valid YAML and produces expected values
# ---------------------------------------------------------------------------


def test_load_config_valid_yaml_succeeds(tmp_path: Path):
    """load_config() with a valid config.yaml returns a proper AppConfig."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "execution:\n"
        "  mode: paper\n"
        "risk:\n"
        "  risk_per_trade_pct: 1.5\n"
        "  max_positions: 10\n"
    )
    cfg = load_config(config_path)
    assert cfg.execution.mode == "paper"
    assert cfg.risk.risk_per_trade_pct == pytest.approx(1.5)
    assert cfg.risk.max_positions == 10


# ---------------------------------------------------------------------------
# 10. Default AppConfig has sane values (risk_per_trade_pct > 0, max_positions >= 1)
# ---------------------------------------------------------------------------


def test_default_config_sane_risk_values():
    """Default AppConfig risk values satisfy business constraints."""
    cfg = AppConfig()
    assert cfg.risk.risk_per_trade_pct > 0
    assert cfg.risk.max_positions >= 1
