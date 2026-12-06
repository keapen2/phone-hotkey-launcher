"""Interactive setup wizard for pairing Android, storing PINs, and managing config.yaml."""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import yaml

from adb_manager import AdbError, AdbManager, find_adb_executable
from config import DeviceConfig, load_config

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def store_pin_in_keyring(
    service: str = "phone-hotkey-launcher", username: str = "default"
) -> None:
    """Prompt for a lockscreen PIN and store it in Windows Credential Manager."""
    import keyring

    pin = getpass.getpass(f"Enter lockscreen PIN/password for '{username}' (hidden): ")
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


def _prompt_phone_setup(
    adb_exe: str, device_name: str, default_hotkey: str
) -> tuple[dict, dict]:
    """Interactively pair a phone and collect its device + hotkey config."""
    ip = input("Enter the phone's local Wi-Fi IP (e.g. 192.168.1.50): ").strip()
    if not ip:
        raise SystemExit("Phone IP is required.")

    use_pair = (
        input("Pair this Android 11+ Wireless Debugging device now? [y/N]: ")
        .strip()
        .lower()
    )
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
            raise SystemExit(1)

    port_raw = input(
        "Enter connection port (press Enter for 5555 / mDNS auto-discovery): "
    ).strip()
    port = int(port_raw) if port_raw else 5555

    unlock_mode = (
        input("Unlock mode? [swipe / pin / none] (default: swipe): ").strip().lower()
        or "swipe"
    )
    if unlock_mode not in ("swipe", "pin", "none"):
        raise SystemExit("Invalid unlock mode. Choose swipe, pin, or none.")

    if unlock_mode == "pin":
        store_pin_in_keyring(username=device_name)

    hotkey = (
        input(f"Hotkey combination (default: {default_hotkey}): ").strip()
        or default_hotkey
    )
    package = (
        input("Android package name to launch (default: com.spotify.music): ").strip()
        or "com.spotify.music"
    )
    action_name = input("Friendly action name (default: Launch App): ").strip() or "Launch App"

    device_entry = {
        "ip": ip,
        "port": port,
        "use_mdns": True,
        "mdns_service_name": "",
        "timeout_seconds": 4.0,
        "retries": 1,
        "unlock": {
            "mode": unlock_mode,
            "pin_keyring_service": "phone-hotkey-launcher",
            "pin_keyring_username": device_name,
        },
    }
    hotkey_entry = {
        "name": action_name,
        "hotkey": hotkey,
        "device": device_name,
        "package": package,
        "activity": "",
        "uri": "",
    }
    return device_entry, hotkey_entry


def migrate_to_multi_device_dict(raw: dict) -> dict:
    """Convert a single-device config dictionary to multi-device `devices:` format."""
    updated = dict(raw)
    if "devices" not in updated and "device" in updated:
        legacy_device = dict(updated.pop("device"))
        if "unlock" in updated and isinstance(updated["unlock"], dict):
            legacy_device.setdefault("unlock", dict(updated["unlock"]))
        updated["devices"] = {"default": legacy_device}
        for hk in updated.get("hotkeys", []) or []:
            if isinstance(hk, dict) and not hk.get("device"):
                hk["device"] = "default"
    return updated


def add_phone_to_config(config_path: Path = CONFIG_PATH) -> int:
    """Pair another phone and append it + a new hotkey to an existing config.yaml."""
    if not config_path.exists():
        return run_fresh_wizard(config_path)

    adb_exe = find_adb_executable()
    print(f"Found ADB: {adb_exe}")

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    data = migrate_to_multi_device_dict(raw)
    devices = data.setdefault("devices", {})
    hotkeys = data.setdefault("hotkeys", [])

    suggested_name = f"phone{len(devices) + 1}"
    device_name = (
        input(f"Nickname for this new phone (default: {suggested_name}): ").strip()
        or suggested_name
    )
    if device_name in devices:
        raise SystemExit(f"A phone named '{device_name}' already exists in {config_path.name}.")

    used_hotkeys = {str(h.get("hotkey", "")).lower() for h in hotkeys if isinstance(h, dict)}
    idx = len(hotkeys) + 1
    while f"<ctrl>+<alt>+{idx}" in used_hotkeys:
        idx += 1
    default_hotkey = f"<ctrl>+<alt>+{idx}"

    device_entry, hotkey_entry = _prompt_phone_setup(adb_exe, device_name, default_hotkey)
    devices[device_name] = device_entry
    hotkeys.append(hotkey_entry)

    config_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    print(f"\nAdded phone '{device_name}' and hotkey '{hotkey_entry['hotkey']}' to {config_path}")
    print("Test it now with:")
    print("  .venv\\Scripts\\python.exe main.py status")
    print(f'  .venv\\Scripts\\python.exe main.py trigger "{hotkey_entry["name"]}"')
    return 0


def run_fresh_wizard(config_path: Path = CONFIG_PATH) -> int:
    """Walk the user through pairing their first phone and creating config.yaml."""
    print("=== Phone Hotkey Launcher Setup ===")
    try:
        adb_exe = find_adb_executable()
        print(f"Found ADB: {adb_exe}")
    except AdbError as exc:
        print(f"\n[!] {exc}")
        print("Install it first in PowerShell: winget install Google.PlatformTools")
        return 1

    device_entry, hotkey_entry = _prompt_phone_setup(adb_exe, "default", "<ctrl>+<alt>+1")
    unlock_block = device_entry.pop("unlock")
    config_data = {
        "adb_path": adb_exe,
        "debounce_seconds": 0.8,
        "tray_icon": True,
        "devices": {
            "default": {
                **device_entry,
                "unlock": unlock_block,
            }
        },
        "unlock": {
            "mode": unlock_block["mode"],
            "pin_keyring_service": "phone-hotkey-launcher",
            "pin_keyring_username": "default",
            "swipe_duration_ms": 250,
            "post_wake_delay_ms": 350,
            "post_unlock_delay_ms": 350,
        },
        "hotkeys": [hotkey_entry],
    }

    config_path.write_text(yaml.safe_dump(config_data, sort_keys=False), encoding="utf-8")
    print(f"\nSaved configuration to {config_path}")
    print("Test it now with:")
    print("  .venv\\Scripts\\python.exe main.py status")
    print(f'  .venv\\Scripts\\python.exe main.py trigger "{hotkey_entry["name"]}"')
    return 0


def run_wizard() -> int:
    """Run interactive setup, offering to add a phone if config.yaml already exists."""
    if CONFIG_PATH.exists():
        print(f"Found existing configuration: {CONFIG_PATH}")
        choice = (
            input("Choose: [a]dd another phone (keeps existing setup), or [o]verwrite? [A/o]: ")
            .strip()
            .lower()
        )
        if choice != "o":
            return add_phone_to_config(CONFIG_PATH)
    return run_fresh_wizard(CONFIG_PATH)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Setup helper for Phone Hotkey Launcher.")
    parser.add_argument(
        "--add-phone",
        action="store_true",
        help="Pair and add another phone to existing config.yaml",
    )
    parser.add_argument(
        "--set-pin",
        action="store_true",
        help="Store unlock PIN in Windows Credential Manager",
    )
    parser.add_argument(
        "--device",
        default="default",
        help="Device nickname in config.yaml (used with --set-pin or --list-apps)",
    )
    parser.add_argument(
        "--pair",
        nargs=2,
        metavar=("IP:PORT", "CODE"),
        help="Pair via Android Wireless Debugging",
    )
    parser.add_argument(
        "--list-apps",
        nargs="?",
        const="",
        metavar="FILTER",
        help="List installed user apps on connected phone",
    )
    parser.add_argument("--ip", default="", help="Phone IP override used with --list-apps")
    parser.add_argument(
        "--enable-tcpip",
        action="store_true",
        help="Switch a USB-connected phone to ADB TCP/IP port 5555",
    )

    args = parser.parse_args(argv)

    if args.set_pin:
        store_pin_in_keyring(username=args.device)
        return 0

    if args.add_phone:
        return add_phone_to_config(CONFIG_PATH)

    adb_exe = find_adb_executable()
    target_ip = args.ip
    if not target_ip and CONFIG_PATH.exists():
        cfg = load_config(CONFIG_PATH)
        if args.device in cfg.devices:
            target_ip = cfg.devices[args.device].device.ip
        else:
            target_ip = cfg.device.ip
    adb = AdbManager(DeviceConfig(ip=target_ip or "192.168.1.50"), adb_executable=adb_exe)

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
