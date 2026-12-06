"""Configuration schema and YAML loader for Phone Hotkey Launcher."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
import yaml

UnlockMode = Literal["none", "swipe", "pin"]


class ConfigError(ValueError):
    """Raised when the YAML configuration is missing or invalid."""


@dataclass(frozen=True)
class DeviceConfig:
    """Connection settings for the target Android phone."""

    ip: str
    port: int = 5555
    use_mdns: bool = True
    mdns_service_name: str = ""
    timeout_seconds: float = 4.0
    retries: int = 1

    @property
    def target(self) -> str:
        return f"{self.ip}:{self.port}"


@dataclass(frozen=True)
class UnlockConfig:
    """Screen unlock behavior after waking the device."""

    mode: UnlockMode = "swipe"
    pin_keyring_service: str = "phone-hotkey-launcher"
    pin_keyring_username: str = "default"
    swipe_duration_ms: int = 250
    post_wake_delay_ms: int = 350
    post_unlock_delay_ms: int = 350


@dataclass(frozen=True)
class HotkeyAction:
    """Mapping from a Windows global hotkey to an Android app launch action."""

    name: str
    hotkey: str
    package: str
    activity: str = ""
    uri: str = ""


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    device: DeviceConfig
    unlock: UnlockConfig
    hotkeys: list[HotkeyAction] = field(default_factory=list)
    adb_path: str = "adb"
    debounce_seconds: float = 0.8
    tray_icon: bool = True


def _require_non_empty_str(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{field_name}' must be a non-empty string.")
    return value.strip()


def load_config(path: str | Path) -> AppConfig:
    """Load and validate configuration from a YAML file."""
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(
            f"Configuration file not found: {config_path}. "
            "Copy config.example.yaml to config.yaml or run setup_device.py."
        )

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError("Configuration root must be a YAML mapping.")

    raw_device = raw.get("device")
    if not isinstance(raw_device, dict):
        raise ConfigError("'device' section is required.")

    ip = _require_non_empty_str(raw_device.get("ip"), "device.ip")
    port = int(raw_device.get("port", 5555))
    if not (1 <= port <= 65535):
        raise ConfigError("'device.port' must be between 1 and 65535.")

    device = DeviceConfig(
        ip=ip,
        port=port,
        use_mdns=bool(raw_device.get("use_mdns", True)),
        mdns_service_name=str(raw_device.get("mdns_service_name", "")).strip(),
        timeout_seconds=max(0.5, float(raw_device.get("timeout_seconds", 4.0))),
        retries=max(0, int(raw_device.get("retries", 1))),
    )

    raw_unlock = raw.get("unlock", {}) or {}
    if not isinstance(raw_unlock, dict):
        raise ConfigError("'unlock' section must be a mapping.")

    mode = str(raw_unlock.get("mode", "swipe")).strip().lower()
    if mode not in ("none", "swipe", "pin"):
        raise ConfigError("'unlock.mode' must be one of: none, swipe, pin.")

    unlock = UnlockConfig(
        mode=mode,  # type: ignore[arg-type]
        pin_keyring_service=str(
            raw_unlock.get("pin_keyring_service", "phone-hotkey-launcher")
        ).strip(),
        pin_keyring_username=str(raw_unlock.get("pin_keyring_username", "default")).strip(),
        swipe_duration_ms=max(50, int(raw_unlock.get("swipe_duration_ms", 250))),
        post_wake_delay_ms=max(0, int(raw_unlock.get("post_wake_delay_ms", 350))),
        post_unlock_delay_ms=max(0, int(raw_unlock.get("post_unlock_delay_ms", 350))),
    )

    raw_hotkeys = raw.get("hotkeys", [])
    if not isinstance(raw_hotkeys, list) or not raw_hotkeys:
        raise ConfigError("'hotkeys' must be a non-empty list of hotkey entries.")

    hotkeys: list[HotkeyAction] = []
    seen_hotkeys: set[str] = set()
    for idx, entry in enumerate(raw_hotkeys):
        if not isinstance(entry, dict):
            raise ConfigError(f"hotkeys[{idx}] must be a mapping.")
        hotkey = _require_non_empty_str(entry.get("hotkey"), f"hotkeys[{idx}].hotkey")
        package = _require_non_empty_str(entry.get("package"), f"hotkeys[{idx}].package")
        name = str(entry.get("name") or package).strip()
        normalized = hotkey.lower()
        if normalized in seen_hotkeys:
            raise ConfigError(f"Duplicate hotkey binding: '{hotkey}'.")
        seen_hotkeys.add(normalized)
        hotkeys.append(
            HotkeyAction(
                name=name,
                hotkey=hotkey,
                package=package,
                activity=str(entry.get("activity", "")).strip(),
                uri=str(entry.get("uri", "")).strip(),
            )
        )

    return AppConfig(
        device=device,
        unlock=unlock,
        hotkeys=hotkeys,
        adb_path=str(raw.get("adb_path") or "adb").strip(),
        debounce_seconds=max(0.0, float(raw.get("debounce_seconds", 0.8))),
        tray_icon=bool(raw.get("tray_icon", True)),
    )
