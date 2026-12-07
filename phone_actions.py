"""Android wake, unlock, and app-launch state machine over ADB."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import time
from typing import Callable

from adb_manager import AdbError, AdbManager
from config import HotkeyAction, UnlockConfig

LOGGER = logging.getLogger(__name__)

_WAKEFULNESS_RE = re.compile(r"mWakefulness=(\w+)")
_SCREEN_STATE_RE = re.compile(r"(?:mScreenState|Display Power:\s*state)=(\w+)")
_LOCK_TRUE_RE = re.compile(
    r"\b(?:mShowingLockscreen|isStatusBarKeyguard|mDreamingLockscreen|"
    r"mKeyguardShowing|isKeyguardShowing|KeyguardShowing|showingAndNotOccluded)=(true|false)\b",
    re.IGNORECASE,
)
_KEYGUARD_DELEGATE_RE = re.compile(
    r"KeyguardServiceDelegate\b[^\r\n]*(?:\r?\n[ \t]+[^\r\n]+){1,12}",
    re.IGNORECASE,
)
_DELEGATE_SHOWING_RE = re.compile(r"\bshowing=(true|false)\b", re.IGNORECASE)
_TRUST_LOCKED_RE = re.compile(r"\bdeviceLocked=(1|0|true|false)\b", re.IGNORECASE)
_WM_OVERRIDE_RE = re.compile(r"Override size:\s*(\d+)x(\d+)")
_WM_PHYSICAL_RE = re.compile(r"Physical size:\s*(\d+)x(\d+)")

PinProvider = Callable[[str, str], str | None]


class UnlockError(RuntimeError):
    """Raised when the device cannot be unlocked as configured."""


@dataclass(frozen=True)
class DeviceStatus:
    """Snapshot of the phone's current power and lockscreen state."""

    target: str
    is_awake: bool
    is_locked: bool


def default_pin_provider(service: str, username: str) -> str | None:
    """Fetch the device unlock PIN from Windows Credential Manager."""
    import keyring

    return keyring.get_password(service, username)


def parse_is_awake(power_output: str, display_output: str = "") -> bool:
    """Determine whether the phone screen is currently awake."""
    match = _WAKEFULNESS_RE.search(power_output)
    if match:
        return match.group(1).lower() == "awake"

    for text in (power_output, display_output):
        state_match = _SCREEN_STATE_RE.search(text)
        if state_match:
            return state_match.group(1).upper() == "ON"

    return False


def parse_is_locked_state(dumpsys_output: str) -> bool | None:
    """Return True/False if a known keyguard state marker is found, else None."""
    matches = _LOCK_TRUE_RE.findall(dumpsys_output)
    if matches:
        return any(val.lower() == "true" for val in matches)

    delegate_block = _KEYGUARD_DELEGATE_RE.search(dumpsys_output)
    if delegate_block:
        showing_match = _DELEGATE_SHOWING_RE.search(delegate_block.group(0))
        if showing_match:
            return showing_match.group(1).lower() == "true"

    trust_match = _TRUST_LOCKED_RE.search(dumpsys_output)
    if trust_match:
        return trust_match.group(1).lower() in ("1", "true")

    return None


def parse_is_locked(window_output: str) -> bool:
    """Determine whether the Android keyguard / lockscreen is currently showing."""
    return bool(parse_is_locked_state(window_output))


def parse_screen_size(wm_size_output: str) -> tuple[int, int]:
    """Parse (width, height) from `adb shell wm size`, preferring Override size."""
    override_match = _WM_OVERRIDE_RE.search(wm_size_output)
    if override_match:
        return int(override_match.group(1)), int(override_match.group(2))

    physical_match = _WM_PHYSICAL_RE.search(wm_size_output)
    if physical_match:
        return int(physical_match.group(1)), int(physical_match.group(2))

    return 1080, 2400


def parse_resolved_component(resolve_output: str) -> str | None:
    """Extract `package/activity` from `cmd package resolve-activity --brief`."""
    for line in reversed(resolve_output.splitlines()):
        candidate = line.strip()
        if "/" in candidate and " " not in candidate:
            return candidate
    return None


class PhoneController:
    """High-level phone automation operations built on AdbManager."""

    def __init__(
        self,
        adb: AdbManager,
        unlock: UnlockConfig,
        pin_provider: PinProvider | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.adb = adb
        self.unlock = unlock
        self._pin_provider = pin_provider or default_pin_provider
        self._sleep = sleep_fn
        self._cached_size: tuple[int, int] | None = None

    def _check_is_locked(self, assume_locked_if_unknown: bool = False) -> bool:
        """Query window, activity KeyguardController, and trust services for lock state."""
        window_out = self.adb.shell(["dumpsys", "window"])
        state = parse_is_locked_state(window_out)
        if state is not None:
            return state

        activity_out = self.adb.shell(["dumpsys", "activity", "activities"])
        state = parse_is_locked_state(activity_out)
        if state is not None:
            return state

        trust_out = self.adb.shell(["dumpsys", "trust"])
        state = parse_is_locked_state(trust_out)
        if state is not None:
            return state

        return assume_locked_if_unknown

    def get_status(self) -> DeviceStatus:
        """Connect if needed and query current wakefulness and lock state."""
        target = self.adb.ensure_connected()
        power_out = self.adb.shell(["dumpsys", "power"])
        is_awake = parse_is_awake(power_out)
        is_locked = self._check_is_locked(assume_locked_if_unknown=False)
        return DeviceStatus(target=target, is_awake=is_awake, is_locked=is_locked)

    def get_screen_size(self) -> tuple[int, int]:
        """Fetch and cache the phone's display resolution."""
        if self._cached_size is None:
            out = self.adb.shell(["wm", "size"])
            self._cached_size = parse_screen_size(out)
        return self._cached_size

    def _swipe_up_to_unlock(self) -> None:
        width, height = self.get_screen_size()
        x = width // 2
        y_start = round(height * 0.82)
        y_end = round(height * 0.22)
        self.adb.shell(
            [
                "input",
                "swipe",
                str(x),
                str(y_start),
                str(x),
                str(y_end),
                str(self.unlock.swipe_duration_ms),
            ]
        )

    def wake_if_needed(self) -> bool:
        """Wake the screen using KEYCODE_WAKEUP only if currently asleep.

        Returns True if a wake command was sent.
        """
        power_out = self.adb.shell(["dumpsys", "power"])
        if parse_is_awake(power_out):
            return False

        LOGGER.info("Waking phone screen...")
        self.adb.shell(["input", "keyevent", "224"])  # KEYCODE_WAKEUP
        if self.unlock.post_wake_delay_ms > 0:
            self._sleep(self.unlock.post_wake_delay_ms / 1000.0)
        return True

    def unlock_if_needed(self, assume_locked_if_unknown: bool = False) -> bool:
        """Unlock the phone according to `unlock.mode` if the lockscreen is active.

        Returns True if an unlock sequence was performed.
        """
        if self.unlock.mode == "none":
            return False

        if not self._check_is_locked(assume_locked_if_unknown=assume_locked_if_unknown):
            return False

        LOGGER.info("Unlocking phone (mode=%s)...", self.unlock.mode)
        self._swipe_up_to_unlock()

        if self.unlock.mode == "pin":
            pin = self._pin_provider(
                self.unlock.pin_keyring_service, self.unlock.pin_keyring_username
            )
            if not pin:
                raise UnlockError(
                    "Unlock mode is 'pin', but no PIN is stored in Windows Credential Manager. "
                    "Run `python setup_device.py --set-pin` first."
                )
            self._sleep(0.30)
            self.adb.shell(["input", "text", pin])
            self.adb.shell(["input", "keyevent", "66"])  # KEYCODE_ENTER

        if self.unlock.post_unlock_delay_ms > 0:
            self._sleep(self.unlock.post_unlock_delay_ms / 1000.0)
        return True

    def launch_app(self, action: HotkeyAction) -> str:
        """Launch the configured Android app or deep-link URI."""
        if action.uri:
            LOGGER.info("Launching URI for %s: %s", action.name, action.uri)
            self.adb.shell(
                ["am", "start", "-a", "android.intent.action.VIEW", "-d", action.uri]
            )
            return action.uri

        component = (
            f"{action.package}/{action.activity}"
            if action.activity
            else self._resolve_component(action.package)
        )
        if component:
            LOGGER.info("Launching component %s", component)
            try:
                self.adb.shell(["am", "start", "-n", component])
                return component
            except AdbError as exc:
                if action.activity:
                    raise
                LOGGER.warning(
                    "Component launch failed (%s); falling back to monkey launcher.", exc
                )

        LOGGER.info("Falling back to monkey launcher for %s", action.package)
        self.adb.shell(
            [
                "monkey",
                "-p",
                action.package,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ]
        )
        return action.package

    def _resolve_component(self, package: str) -> str | None:
        resolved = self.adb.shell(
            ["cmd", "package", "resolve-activity", "--brief", package]
        )
        return parse_resolved_component(resolved)

    def wake_unlock_and_launch(self, action: HotkeyAction) -> dict[str, object]:
        """Connect to the phone, wake & unlock it if needed, and launch the target app."""
        target = self.adb.ensure_connected()
        woke = self.wake_if_needed()
        unlocked = self.unlock_if_needed(assume_locked_if_unknown=woke)
        launched = self.launch_app(action)
        return {
            "target": target,
            "woke": woke,
            "unlocked": unlocked,
            "launched": launched,
            "action": action.name,
        }
