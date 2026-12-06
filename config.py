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
class DeviceProfile:
    """Named phone configuration combining connection and unlock settings."""

    name: str
    device: DeviceConfig
    unlock: UnlockConfig


@dataclass(frozen=True)
class HotkeyAction:
    """Mapping from a Windows global hotkey to an Android app launch action."""

    name: str
    hotkey: str
    package: str
    activity: str = ""
    uri: str = ""
    device: str = ""


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    device: DeviceConfig
    unlock: UnlockConfig
    hotkeys: list[HotkeyAction] = field(default_factory=list)
    devices: dict[str, DeviceProfile] = field(default_factory=dict)
    adb_path: str = "adb"
    debounce_seconds: float = 0.8
    tray_icon: bool = True

    def resolve_device_name(self, requested: str = "") -> str:
        """Resolve a hotkey's target device name, defaulting to the primary phone."""
        if requested:
            if requested not in self.devices:
                raise ConfigError(f"Unknown device '{requested}'.")
            return requested
        if "default" in self.devices:
            return "default"
        return next(iter(self.devices))


def _require_non_empty_str(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{field_name}' must be a non-empty string.")
    return value.strip()


def _parse_device(raw_device: object, prefix: str) -> DeviceConfig:
    if not isinstance(raw_device, dict):
        raise ConfigError(f"'{prefix}' section must be a mapping.")

    ip = _require_non_empty_str(raw_device.get("ip"), f"{prefix}.ip")
    port = int(raw_device.get("port", 5555))
    if not (1 <= port <= 65535):
        raise ConfigError(f"'{prefix}.port' must be between 1 and 65535.")

    return DeviceConfig(
        ip=ip,
        port=port,
        use_mdns=bool(raw_device.get("use_mdns", True)),
        mdns_service_name=str(raw_device.get("mdns_service_name", "")).strip(),
        timeout_seconds=max(0.5, float(raw_device.get("timeout_seconds", 4.0))),
        retries=max(0, int(raw_device.get("retries", 1))),
    )


def _parse_unlock(
    raw_unlock: object,
    prefix: str,
    defaults: UnlockConfig | None = None,
    default_username: str = "default",
) -> UnlockConfig:
    if raw_unlock is None:
        raw_unlock = {}
    if not isinstance(raw_unlock, dict):
        raise ConfigError(f"'{prefix}' section must be a mapping.")

    base = defaults or UnlockConfig(pin_keyring_username=default_username)
    mode = str(raw_unlock.get("mode", base.mode)).strip().lower()
    if mode not in ("none", "swipe", "pin"):
        raise ConfigError(f"'{prefix}.mode' must be one of: none, swipe, pin.")

    return UnlockConfig(
        mode=mode,  # type: ignore[arg-type]
        pin_keyring_service=str(
            raw_unlock.get("pin_keyring_service", base.pin_keyring_service)
        ).strip(),
        pin_keyring_username=str(
            raw_unlock.get("pin_keyring_username", base.pin_keyring_username)
        ).strip(),
        swipe_duration_ms=max(
            50, int(raw_unlock.get("swipe_duration_ms", base.swipe_duration_ms))
        ),
        post_wake_delay_ms=max(
            0, int(raw_unlock.get("post_wake_delay_ms", base.post_wake_delay_ms))
        ),
        post_unlock_delay_ms=max(
            0, int(raw_unlock.get("post_unlock_delay_ms", base.post_unlock_delay_ms))
        ),
    )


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

    default_unlock = _parse_unlock(raw.get("unlock"), "unlock")

    devices: dict[str, DeviceProfile] = {}
    raw_devices = raw.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, dict) or not raw_devices:
            raise ConfigError("'devices' must be a non-empty mapping of device names.")
        for dev_name, dev_entry in raw_devices.items():
            key = _require_non_empty_str(str(dev_name), "devices.<name>")
            if not isinstance(dev_entry, dict):
                raise ConfigError(f"'devices.{key}' must be a mapping.")
            dev_cfg = _parse_device(dev_entry, f"devices.{key}")
            dev_unlock = _parse_unlock(
                dev_entry.get("unlock"),
                f"devices.{key}.unlock",
                defaults=UnlockConfig(
                    mode=default_unlock.mode,
                    pin_keyring_service=default_unlock.pin_keyring_service,
                    pin_keyring_username=key,
                    swipe_duration_ms=default_unlock.swipe_duration_ms,
                    post_wake_delay_ms=default_unlock.post_wake_delay_ms,
                    post_unlock_delay_ms=default_unlock.post_unlock_delay_ms,
                ),
                default_username=key,
            )
            devices[key] = DeviceProfile(name=key, device=dev_cfg, unlock=dev_unlock)
    elif "device" in raw:
        dev_cfg = _parse_device(raw.get("device"), "device")
        devices["default"] = DeviceProfile(
            name="default", device=dev_cfg, unlock=default_unlock
        )
    else:
        raise ConfigError("Either 'device' or 'devices' section is required.")

    primary_profile = devices.get("default") or next(iter(devices.values()))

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
        target_device = str(entry.get("device", "")).strip()
        if target_device and target_device not in devices:
            known = ", ".join(devices.keys())
            raise ConfigError(
                f"hotkeys[{idx}].device '{target_device}' not found in devices ({known})."
            )
        if not target_device:
            target_device = primary_profile.name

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
                device=target_device,
            )
        )

    return AppConfig(
        device=primary_profile.device,
        unlock=primary_profile.unlock,
        hotkeys=hotkeys,
        devices=devices,
        adb_path=str(raw.get("adb_path") or "adb").strip(),
        debounce_seconds=max(0.0, float(raw.get("debounce_seconds", 0.8))),
        tray_icon=bool(raw.get("tray_icon", True)),
    )
