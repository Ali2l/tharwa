#!/usr/bin/env python3
"""Interactive IBC setup for MrMrktkt.

Guides you through installing IBC (IB Controller) to auto-restart
IB Gateway after the daily 3 AM shutdown.

Prerequisites:
  - IB Gateway OFFLINE version installed at C:\\Jts
  - IBC downloaded and extracted to C:\\IBC
  - IBKR account credentials

Usage:
    python scripts/setup_ibc.py
"""
import os
import re
import shutil
import sys
from pathlib import Path


def main():
    print("=" * 60)
    print("  MrMrktkt — IBC Setup for IB Gateway Auto-Restart")
    print("=" * 60)
    print()

    # Step 1: Check IB Gateway
    jts_path = Path("C:/Jts")
    if not jts_path.exists():
        print("ERROR: IB Gateway not found at C:\\Jts")
        print()
        print("Please install IB Gateway OFFLINE version first:")
        print("  https://www.interactivebrokers.com/en/trading/ibgateway-stable.php")
        print()
        print("IMPORTANT: Use the OFFLINE installer, not the self-updating one.")
        sys.exit(1)
    print("[OK] IB Gateway found at C:\\Jts")

    # Step 2: Check IBC
    ibc_path = Path("C:/IBC")
    if not ibc_path.exists():
        print()
        print("IBC not found at C:\\IBC")
        print()
        print("Please download IBC and extract to C:\\IBC:")
        print("  https://github.com/IbcAlpha/IBC/releases/latest")
        print("  1. Download IBC.zip")
        print("  2. Right-click ZIP > Properties > Unblock > OK")
        print("  3. Extract to C:\\IBC")
        sys.exit(1)
    print("[OK] IBC found at C:\\IBC")

    # Step 3: Create config directory
    config_dir = Path.home() / "Documents" / "IBC"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_file = config_dir / "config.ini"
    print(f"[OK] Config directory: {config_dir}")

    # Step 4: Copy template
    template = Path(__file__).parent / "ibc_config.ini.template"
    if template.exists():
        if config_file.exists():
            overwrite = input(f"\n  config.ini already exists. Overwrite? [y/N]: ").strip().lower()
            if overwrite != "y":
                print("  Keeping existing config.ini")
            else:
                shutil.copy2(template, config_file)
                print(f"  Template copied to {config_file}")
        else:
            shutil.copy2(template, config_file)
            print(f"  Template copied to {config_file}")
    else:
        print(f"  WARNING: Template not found at {template}")
        print(f"  Create config manually at {config_file}")

    # Step 5: Collect credentials
    print()
    print("--- IBKR Credentials ---")
    print("(These will be saved to config.ini)")
    username = input("  IBKR Username: ").strip()
    password = input("  IBKR Password: ").strip()

    if username and password and config_file.exists():
        content = config_file.read_text()
        content = content.replace("IbLoginId=", f"IbLoginId={username}", 1)
        content = content.replace("IbPassword=", f"IbPassword={password}", 1)
        config_file.write_text(content)
        print("  Credentials saved to config.ini")

    # Step 6: Trading mode
    print()
    mode = input("  Trading mode [paper/live] (default: paper): ").strip().lower() or "paper"
    if config_file.exists():
        content = config_file.read_text()
        content = content.replace("TradingMode=paper", f"TradingMode={mode}")
        config_file.write_text(content)

    # Step 7: Detect Gateway version
    print()
    print("--- IB Gateway Version ---")
    version = ""
    for item in sorted(jts_path.iterdir()):
        if item.is_dir() and item.name.startswith("ibgateway"):
            version = item.name.replace("ibgateway", "").strip()

    if not version:
        version = input("  Gateway version (from Help > About, e.g. 1035): ").strip()
    else:
        print(f"  Detected version: {version}")
        confirm = input(f"  Is this correct? [Y/n]: ").strip().lower()
        if confirm == "n":
            version = input("  Enter correct version: ").strip()

    # Step 8: Update StartGateway.bat
    bat_file = ibc_path / "StartGateway.bat"
    if bat_file.exists() and version:
        content = bat_file.read_text()
        content = re.sub(
            r"SET TWS_MAJOR_VRSN=\d+",
            f"SET TWS_MAJOR_VRSN={version}",
            content,
        )
        content = re.sub(
            r"SET TRADING_MODE=.*",
            f"SET TRADING_MODE={mode}",
            content,
        )
        content = re.sub(
            r"SET TWOFA_TIMEOUT_ACTION=.*",
            "SET TWOFA_TIMEOUT_ACTION=restart",
            content,
        )
        bat_file.write_text(content)
        print(f"  Updated StartGateway.bat with version {version}")

    # Step 9: Summary
    print()
    print("=" * 60)
    print("  Setup Complete!")
    print("=" * 60)
    print()
    print("  Next steps:")
    print()
    print("  1. Run C:\\IBC\\StartGateway.bat manually to test")
    print("     - Approve the IBKR Mobile 2FA push notification")
    print("     - Verify Gateway connects and shows the API port")
    print()
    print("  2. Set up Windows Task Scheduler:")
    print("     - Open Task Scheduler (taskschd.msc)")
    print("     - Create Basic Task: 'IBC - IB Gateway'")
    print("     - Trigger: Daily, at 22:30")
    print("     - Action: Start Program")
    print(f"       Program: C:\\IBC\\StartGateway.bat")
    print(f"       Arguments: /INLINE")
    print(f"       Start in: C:\\IBC")
    print("     - In Properties:")
    print("       - Check 'Run with highest privileges'")
    print("       - Uncheck 'Stop task if runs longer than'")
    print("       - Set 'If already running: Do not start new instance'")
    print()
    print("  3. Weekly: Approve IBKR Mobile 2FA on Sunday ~6 AM ET")
    print("     (Mon-Sat restarts are fully automatic)")
    print()
    print(f"  Config: {config_file}")
    print(f"  Logs: C:\\IBC\\Logs\\")


if __name__ == "__main__":
    main()
