"""Tests for service installer (launchd / NSSM)."""
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from scripts.install_service import (
    detect_os,
    generate_launchd_plist,
    generate_nssm_commands,
    install_service,
    uninstall_service,
)


class TestDetectOs:
    @patch("platform.system", return_value="Darwin")
    def test_detects_macos(self, _):
        assert detect_os() == "macos"

    @patch("platform.system", return_value="Windows")
    def test_detects_windows(self, _):
        assert detect_os() == "windows"

    @patch("platform.system", return_value="Linux")
    def test_detects_linux(self, _):
        assert detect_os() == "linux"


class TestGenerateLaunchdPlist:
    def test_generates_valid_xml(self):
        plist = generate_launchd_plist(
            python_path="/usr/bin/python3",
            script_path="/Users/test/mrmrktkt",
        )
        assert "<?xml version" in plist
        assert "com.mrmrktkt.trading" in plist
        assert "/usr/bin/python3" in plist
        assert "KeepAlive" in plist
        assert "RunAtLoad" in plist

    def test_custom_label(self):
        plist = generate_launchd_plist(
            python_path="/usr/bin/python3",
            script_path="/Users/test/mrmrktkt",
            label="com.custom.service",
        )
        assert "com.custom.service" in plist

    def test_includes_script_path(self):
        plist = generate_launchd_plist(
            python_path="/usr/bin/python3",
            script_path="/home/user/mrmrktkt",
        )
        assert "/home/user/mrmrktkt" in plist

    def test_includes_log_paths(self):
        plist = generate_launchd_plist(
            python_path="/usr/bin/python3",
            script_path="/home/user/mrmrktkt",
        )
        assert "stdout.log" in plist
        assert "stderr.log" in plist


class TestGenerateNssmCommands:
    def test_generates_install_command(self):
        commands = generate_nssm_commands(
            python_path="C:\\Python312\\python.exe",
            script_path="C:\\Users\\test\\mrmrktkt",
        )
        assert any("nssm install" in c for c in commands)
        assert any("mrmrktkt" in c for c in commands)

    def test_custom_service_name(self):
        commands = generate_nssm_commands(
            python_path="C:\\Python312\\python.exe",
            script_path="C:\\mrmrktkt",
            service_name="mytrader",
        )
        assert any("mytrader" in c for c in commands)

    def test_includes_auto_restart(self):
        commands = generate_nssm_commands(
            python_path="C:\\Python312\\python.exe",
            script_path="C:\\mrmrktkt",
        )
        assert any("AppExit" in c for c in commands)

    def test_returns_list(self):
        commands = generate_nssm_commands(
            python_path="C:\\Python312\\python.exe",
            script_path="C:\\mrmrktkt",
        )
        assert isinstance(commands, list)
        assert len(commands) > 0


class TestInstallService:
    @patch("scripts.install_service.detect_os", return_value="macos")
    @patch("pathlib.Path.write_text")
    @patch("pathlib.Path.mkdir")
    @patch("subprocess.run")
    def test_install_macos_writes_plist(self, mock_run, mock_mkdir, mock_write, _):
        result = install_service()
        assert result["platform"] == "macos"
        assert result["installed"]
        mock_write.assert_called_once()

    @patch("scripts.install_service.detect_os", return_value="windows")
    def test_install_windows_returns_commands(self, _):
        result = install_service()
        assert result["platform"] == "windows"
        assert "commands" in result

    @patch("scripts.install_service.detect_os", return_value="linux")
    def test_install_linux_unsupported(self, _):
        result = install_service()
        assert result["platform"] == "linux"
        assert not result["installed"]


class TestUninstallService:
    @patch("scripts.install_service.detect_os", return_value="macos")
    @patch("pathlib.Path.exists", return_value=True)
    @patch("pathlib.Path.unlink")
    @patch("subprocess.run")
    def test_uninstall_macos(self, mock_run, mock_unlink, mock_exists, _):
        result = uninstall_service()
        assert result["uninstalled"]
        mock_run.assert_called()

    @patch("scripts.install_service.detect_os", return_value="macos")
    @patch("pathlib.Path.exists", return_value=False)
    def test_uninstall_macos_not_installed(self, mock_exists, _):
        result = uninstall_service()
        assert not result["uninstalled"]
