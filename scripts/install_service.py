"""Cross-platform service installer.

macOS: generates launchd plist, installs to ~/Library/LaunchAgents,
       auto-starts on boot and restarts on crash.
Windows: generates NSSM commands for the user to run (requires admin).

Usage:
    from scripts.install_service import install_service, uninstall_service
    install_service()
"""
from __future__ import annotations

import logging
import platform
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_LABEL = "com.mrmrktkt.trading"
_DEFAULT_SERVICE_NAME = "mrmrktkt"


def detect_os() -> str:
    """Detect the current OS platform.

    Returns: "macos", "windows", or "linux".
    """
    system = platform.system()
    if system == "Darwin":
        return "macos"
    if system == "Windows":
        return "windows"
    return "linux"


def generate_launchd_plist(
    python_path: str,
    script_path: str,
    label: str = _DEFAULT_LABEL,
) -> str:
    """Generate a macOS launchd plist XML string.

    The plist configures the service to:
    - Start on boot (RunAtLoad)
    - Restart on crash (KeepAlive)
    - Log stdout/stderr to a logs/ directory under the script path

    Args:
        python_path: Absolute path to the Python interpreter.
        script_path: Working directory / project root.
        label: Launchd service label (reverse-DNS style).

    Returns:
        XML plist content as a string.
    """
    log_dir = str(Path(script_path) / "logs")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>

    <key>ProgramArguments</key>
    <array>
        <string>{python_path}</string>
        <string>-m</string>
        <string>mrmrktkt</string>
    </array>

    <key>WorkingDirectory</key>
    <string>{script_path}</string>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>{log_dir}/stdout.log</string>

    <key>StandardErrorPath</key>
    <string>{log_dir}/stderr.log</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>
</dict>
</plist>
"""


def generate_nssm_commands(
    python_path: str,
    script_path: str,
    service_name: str = _DEFAULT_SERVICE_NAME,
) -> list[str]:
    """Generate NSSM commands for Windows service installation.

    NSSM (Non-Sucking Service Manager) wraps any executable as a
    Windows service with auto-restart on crash.

    Args:
        python_path: Absolute path to the Python interpreter.
        script_path: Working directory / project root.
        service_name: Windows service name.

    Returns:
        List of commands the user should run as Administrator.
    """
    log_dir = str(Path(script_path) / "logs")
    return [
        f'nssm install {service_name} "{python_path}" "-m mrmrktkt"',
        f'nssm set {service_name} AppDirectory "{script_path}"',
        f'nssm set {service_name} AppStdout "{log_dir}\\stdout.log"',
        f'nssm set {service_name} AppStderr "{log_dir}\\stderr.log"',
        f"nssm set {service_name} AppExit Default Restart",
        f"nssm set {service_name} AppRestartDelay 5000",
        f"nssm start {service_name}",
    ]


def install_service(
    python_path: str | None = None,
    script_path: str | None = None,
    label: str = _DEFAULT_LABEL,
    service_name: str = _DEFAULT_SERVICE_NAME,
) -> dict:
    """Install MrMrktkt as a system service.

    On macOS: writes the plist to ~/Library/LaunchAgents and loads via launchctl.
    On Windows: returns NSSM commands (user must run as Administrator).
    On Linux: returns an unsupported message.

    Args:
        python_path: Path to Python interpreter (defaults to sys.executable).
        script_path: Project root directory (defaults to current working dir).
        label: macOS launchd service label.
        service_name: Windows NSSM service name.

    Returns:
        Dict with installation result including "platform" and "installed" keys.
    """
    python_path = python_path or sys.executable
    script_path = script_path or str(Path.cwd())
    plat = detect_os()

    if plat == "macos":
        return _install_macos(python_path, script_path, label)
    if plat == "windows":
        return _install_windows(python_path, script_path, service_name)

    logger.warning("Unsupported platform for service install: %s", plat)
    return {
        "platform": plat,
        "installed": False,
        "message": f"Unsupported platform: {plat}. Use systemd manually.",
    }


def uninstall_service(label: str = _DEFAULT_LABEL) -> dict:
    """Uninstall the MrMrktkt system service.

    Args:
        label: macOS launchd service label used during install.

    Returns:
        Dict with uninstall result including "uninstalled" key.
    """
    plat = detect_os()

    if plat == "macos":
        return _uninstall_macos(label)
    if plat == "windows":
        return {
            "platform": "windows",
            "uninstalled": False,
            "commands": [
                f"nssm stop {_DEFAULT_SERVICE_NAME}",
                f"nssm remove {_DEFAULT_SERVICE_NAME} confirm",
            ],
            "message": "Run the above commands as Administrator.",
        }

    return {
        "platform": plat,
        "uninstalled": False,
        "message": f"Unsupported platform: {plat}",
    }


def _install_macos(python_path: str, script_path: str, label: str) -> dict:
    """Install launchd plist on macOS."""
    plist_dir = Path.home() / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)

    plist_path = plist_dir / f"{label}.plist"
    plist_content = generate_launchd_plist(python_path, script_path, label)
    plist_path.write_text(plist_content)

    # Ensure log directory exists
    log_dir = Path(script_path) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    try:
        subprocess.run(
            ["launchctl", "load", str(plist_path)],
            check=True,
            capture_output=True,
        )
        logger.info("Service installed and loaded: %s", plist_path)
    except subprocess.CalledProcessError as e:
        logger.warning("launchctl load failed: %s", e.stderr)

    return {
        "platform": "macos",
        "installed": True,
        "plist_path": str(plist_path),
        "message": f"Service installed at {plist_path}",
    }


def _install_windows(python_path: str, script_path: str, service_name: str) -> dict:
    """Generate NSSM commands for Windows."""
    commands = generate_nssm_commands(python_path, script_path, service_name)
    logger.info("Windows service commands generated (run as admin)")
    return {
        "platform": "windows",
        "installed": False,
        "commands": commands,
        "message": "Run the following commands as Administrator:\n"
        + "\n".join(commands),
    }


def _uninstall_macos(label: str) -> dict:
    """Unload and remove launchd plist on macOS."""
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"

    if not plist_path.exists():
        return {
            "platform": "macos",
            "uninstalled": False,
            "message": "Service not installed (plist not found)",
        }

    try:
        subprocess.run(
            ["launchctl", "unload", str(plist_path)],
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        logger.warning("launchctl unload failed: %s", e.stderr)

    plist_path.unlink()
    logger.info("Service uninstalled: %s", plist_path)

    return {
        "platform": "macos",
        "uninstalled": True,
        "message": "Service uninstalled",
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="MrMrktkt service installer")
    parser.add_argument("action", choices=["install", "uninstall"])
    parser.add_argument("--python", help="Python interpreter path")
    parser.add_argument("--dir", help="Project directory")
    args = parser.parse_args()

    if args.action == "install":
        result = install_service(python_path=args.python, script_path=args.dir)
    else:
        result = uninstall_service()

    print(result.get("message", str(result)))
