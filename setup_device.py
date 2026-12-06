"""Interactive setup wizard for pairing Android, storing PINs, and generating config.yaml."""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import yaml

from adb_manager import AdbError, AdbManager, find_adb_executable
from config import DeviceConfig

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def store_pin_in_keyring(
    service: str = "phone-hotkey-launcher", username: str = "default"
) -> None:
    """Prompt for a lockscreen PIN and store it in Windows Credential Manager."""
    import keyring

    pin = getpass.getpass("Enter your Android lockscreen PIN/password (hidden): ")
    if not pin:
        raise SystemExit("PIN cannot be empty.")
    confirm = getpass.getpass("Confirm PIN/password: ")
    if pin != confirm:
        raise SystemExit("PINs did not match.")
    keyring.set_password(service, username, pin)
    print(f"PIN saved securely in Windows Credential Manager ({service}/{username}).")


def list_installed_packages(adb: AdbManager, filter_text: str = "") -> list[str]:
    """Return sorted third-party Android package IDs installed on the phone."""
    adb.ensure_connected()
    output = adb.shell(["pm", "list", "packages", "-3"])
    packages: list[str] = []
    needle = filter_text.strip().lower()
    for line in output.splitlines():
        pkg = line.removeprefix("package:").strip()
        if pkg and (not needle or needle in pkg.lower()):
            packages.append(pkg)
    return sorted(packages)


def run_wizard() -> int:
    """Walk the user through pairing their phone and creating config.yaml."""
    print("=== Phone Hotkey Launcher Setup ===")
    try:
        adb_exe = find_adb_executable()
        print(f"Found ADB: {adb_exe}")
    except AdbError as exc:
        print(f"\n[!] {exc}")
        print("Install it first in PowerShell: winget install Google.PlatformTools")
        return 1

    ip = input("Enter your phone's local Wi-Fi IP (e.g. 192.168.1.50): ").strip()
    if not ip:
        raise SystemExit("Phone IP is required.")

    use_pair = input("Pair a new Android 11+ Wireless Debugging device now? [y/N]: ").strip().lower()
    temp_adb = AdbManager(DeviceConfig(ip=ip), adb_executable=adb_exe)
    while use_pair == "y":
        print("Keep the 'Pair device with pairing code' dialog open on your phone.")
        pair_port = input("Enter the Wireless Debugging *pairing* port: ").strip()
        pair_code = input("Enter the 6-digit pairing code: ").strip()
        try:
            print(temp_adb.pair(f"{ip}:{pair_port}", pair_code))
            break
        except AdbError as exc:
            print(f"\n[!] {exc}\n")
            choice = (
                input("Choose: [r]etry with a new code, [s]kip pairing, or [q]uit? [r/s/q]: ")
                .strip()
                .lower()
            )
            if choice == "r":
                continue
            if choice == "s":
                break
            return 1

    port_raw = input("Enter connection port (press Enter for 5555 / mDNS auto-discovery): ").strip()
    port = int(port_raw) if port_raw else 5555

    unlock_mode = input("Unlock mode? [swipe / pin / none] (default: swipe): ").strip().lower() or "swipe"
    if unlock_mode not in ("swipe", "pin", "none"):
        raise SystemExit("Invalid unlock mode. Choose swipe, pin, or none.")

    if unlock_mode == "pin":
        store_pin_in_keyring()

    hotkey = input("Hotkey combination (default: <ctrl>+<alt>+1): ").strip() or "<ctrl>+<alt>+1"
    package = input("Android package name to launch (default: com.spotify.music): ").strip() or "com.spotify.music"
    name = input("Friendly action name (default: Launch App): ").strip() or "Launch App"

    config_data = {
        "adb_path": adb_exe,
        "debounce_seconds": 0.8,
        "tray_icon": True,
        "device": {
            "ip": ip,
            "port": port,
            "use_mdns": True,
            "mdns_service_name": "",
            "timeout_seconds": 4.0,
            "retries": 1,
        },
        "unlock": {
            "mode": unlock_mode,
            "pin_keyring_service": "phone-hotkey-launcher",
            "pin_keyring_username": "default",
            "swipe_duration_ms": 250,
            "post_wake_delay_ms": 350,
            "post_unlock_delay_ms": 350,
        },
        "hotkeys": [
            {
                "name": name,
                "hotkey": hotkey,
                "package": package,
                "activity": "",
                "uri": "",
            }
        ],
    }

    CONFIG_PATH.write_text(yaml.safe_dump(config_data, sort_keys=False), encoding="utf-8")
    print(f"\nSaved configuration to {CONFIG_PATH}")
    print("Test it now with:")
    print("  python main.py status")
    print(f'  python main.py trigger "{name}"')
    return 0


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Setup helper for Phone Hotkey Launcher.")
    parser.add_argument("--set-pin", action="store_true", help="Store unlock PIN in Windows Credential Manager")
    parser.add_argument("--pair", nargs=2, metavar=("IP:PORT", "CODE"), help="Pair via Android Wireless Debugging")
    parser.add_argument("--list-apps", nargs="?", const="", metavar="FILTER", help="List installed user apps on connected phone")
    parser.add_argument("--ip", default="192.168.1.50", help="Phone IP used with --list-apps")
    parser.add_argument("--enable-tcpip", action="store_true", help="Switch a USB-connected phone to ADB TCP/IP port 5555")

    args = parser.parse_args(argv)

    if args.set_pin:
        store_pin_in_keyring()
        return 0

    adb_exe = find_adb_executable()
    adb = AdbManager(DeviceConfig(ip=args.ip), adb_executable=adb_exe)

    if args.pair:
        print(adb.pair(args.pair[0], args.pair[1]))
        return 0

    if args.enable_tcpip:
        res = adb.run_global(["tcpip", "5555"], timeout=10.0)
        print(res.stdout or res.stderr)
        return res.returncode

    if args.list_apps is not None:
        for pkg in list_installed_packages(adb, args.list_apps):
            print(pkg)
        return 0

    return run_wizard()


if __name__ == "__main__":
    raise SystemExit(cli())
