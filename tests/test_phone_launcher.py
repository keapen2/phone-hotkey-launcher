"""Unit tests for Phone Hotkey Launcher (mocking ADB and system hooks)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from adb_manager import (
    AdbManager,
    AdbOfflineError,
    AdbSecurityError,
    CommandResult,
    parse_connected_targets,
    parse_mdns_services,
)
from config import ConfigError, DeviceConfig, HotkeyAction, UnlockConfig, load_config
from main import DebouncedDispatcher
from phone_actions import (
    PhoneController,
    UnlockError,
    parse_is_awake,
    parse_is_locked,
    parse_is_locked_state,
    parse_resolved_component,
    parse_screen_size,
)
from setup_device import migrate_to_multi_device_dict


class FakeAdbRunner:
    """Deterministic fake subprocess runner for testing AdbManager & PhoneController."""

    def __init__(self, responses: list[CommandResult] | None = None) -> None:
        self.calls: list[list[str]] = []
        self._responses = list(responses or [])

    def queue(self, *results: CommandResult) -> None:
        self._responses.extend(results)

    def __call__(self, cmd, _timeout: float) -> CommandResult:
        self.calls.append(list(cmd))
        if not self._responses:
            return CommandResult(0, "", "")
        return self._responses.pop(0)


class ConfigTests(unittest.TestCase):
    def test_load_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
device:
  ip: "192.168.1.42"
  port: 5555
  use_mdns: true
unlock:
  mode: "pin"
hotkeys:
  - name: "Spotify"
    hotkey: "<ctrl>+<alt>+1"
    package: "com.spotify.music"
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(cfg.device.ip, "192.168.1.42")
            self.assertEqual(cfg.device.target, "192.168.1.42:5555")
            self.assertEqual(cfg.unlock.mode, "pin")
            self.assertEqual(len(cfg.hotkeys), 1)
            self.assertEqual(cfg.hotkeys[0].package, "com.spotify.music")

    def test_duplicate_hotkey_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
device:
  ip: "192.168.1.42"
hotkeys:
  - hotkey: "<ctrl>+<alt>+1"
    package: "com.a"
  - hotkey: "<CTRL>+<ALT>+1"
    package: "com.b"
""",
                encoding="utf-8",
            )
        with self.assertRaises(ConfigError):
            load_config(cfg_path)

    def test_load_multi_device_config_with_per_device_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
devices:
  pixel:
    ip: "192.168.1.40"
    unlock:
      mode: "swipe"
  samsung:
    ip: "192.168.1.55"
    unlock:
      mode: "pin"
hotkeys:
  - name: "YouTube on Pixel"
    hotkey: "<ctrl>+<alt>+1"
    device: "pixel"
    package: "com.google.android.youtube"
  - name: "Spotify on Samsung"
    hotkey: "<ctrl>+<alt>+2"
    device: "samsung"
    package: "com.spotify.music"
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(set(cfg.devices.keys()), {"pixel", "samsung"})
            self.assertEqual(cfg.devices["pixel"].unlock.mode, "swipe")
            self.assertEqual(cfg.devices["samsung"].unlock.mode, "pin")
            self.assertEqual(cfg.devices["samsung"].unlock.pin_keyring_username, "samsung")
            self.assertEqual(cfg.hotkeys[1].device, "samsung")

    def test_unknown_hotkey_device_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
devices:
  pixel:
    ip: "192.168.1.40"
hotkeys:
  - hotkey: "<ctrl>+<alt>+1"
    device: "tablet"
    package: "com.spotify.music"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_migrate_legacy_single_device_dict(self) -> None:
        legacy = {
            "device": {"ip": "192.168.1.40", "port": 5555},
            "unlock": {"mode": "swipe"},
            "hotkeys": [{"name": "YouTube", "hotkey": "<ctrl>+<alt>+1", "package": "com.yt"}],
        }
        migrated = migrate_to_multi_device_dict(legacy)
        self.assertNotIn("device", migrated)
        self.assertIn("default", migrated["devices"])
        self.assertEqual(migrated["devices"]["default"]["ip"], "192.168.1.40")
        self.assertEqual(migrated["hotkeys"][0]["device"], "default")

    def test_invalid_unlock_mode_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
device:
  ip: "192.168.1.42"
unlock:
  mode: "faceid"
hotkeys:
  - hotkey: "<ctrl>+<alt>+1"
    package: "com.a"
""",
                encoding="utf-8",
            )
        with self.assertRaises(ConfigError):
            load_config(cfg_path)

    def test_load_multi_device_config_with_per_device_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
devices:
  pixel:
    ip: "192.168.1.40"
    unlock:
      mode: "swipe"
  samsung:
    ip: "192.168.1.55"
    unlock:
      mode: "pin"
hotkeys:
  - name: "YouTube on Pixel"
    hotkey: "<ctrl>+<alt>+1"
    device: "pixel"
    package: "com.google.android.youtube"
  - name: "Spotify on Samsung"
    hotkey: "<ctrl>+<alt>+2"
    device: "samsung"
    package: "com.spotify.music"
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(set(cfg.devices.keys()), {"pixel", "samsung"})
            self.assertEqual(cfg.devices["pixel"].unlock.mode, "swipe")
            self.assertEqual(cfg.devices["samsung"].unlock.mode, "pin")
            self.assertEqual(cfg.devices["samsung"].unlock.pin_keyring_username, "samsung")
            self.assertEqual(cfg.hotkeys[1].device, "samsung")

    def test_unknown_hotkey_device_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                """
devices:
  pixel:
    ip: "192.168.1.40"
hotkeys:
  - hotkey: "<ctrl>+<alt>+1"
    device: "tablet"
    package: "com.spotify.music"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_migrate_legacy_single_device_dict(self) -> None:
        legacy = {
            "device": {"ip": "192.168.1.40", "port": 5555},
            "unlock": {"mode": "swipe"},
            "hotkeys": [{"name": "YouTube", "hotkey": "<ctrl>+<alt>+1", "package": "com.yt"}],
        }
        migrated = migrate_to_multi_device_dict(legacy)
        self.assertNotIn("device", migrated)
        self.assertIn("default", migrated["devices"])
        self.assertEqual(migrated["devices"]["default"]["ip"], "192.168.1.40")
        self.assertEqual(migrated["hotkeys"][0]["device"], "default")


class AdbManagerTests(unittest.TestCase):
    def test_parse_mdns_and_devices(self) -> None:
        mdns_out = (
            "adb-XYZ123-abc\t_adb-tls-pairing._tcp.\t192.168.1.50:37000\n"
            "adb-XYZ123-abc\t_adb-tls-connect._tcp.\t192.168.1.50:41235\n"
        )
        self.assertEqual(
            parse_mdns_services(mdns_out),
            [("adb-XYZ123-abc", "192.168.1.50:41235")],
        )

        devices_out = (
            "List of devices attached\n"
            "192.168.1.50:41235\tdevice\n"
            "192.168.1.99:5555\toffline\n"
        )
        self.assertEqual(
            parse_connected_targets(devices_out),
            {"192.168.1.50:41235": "device", "192.168.1.99:5555": "offline"},
        )

    def test_ensure_connected_prefers_mdns_port(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n", ""),
                CommandResult(
                    0,
                    "adb-pixel\t_adb-tls-connect._tcp.\t192.168.1.50:43210\n",
                    "",
                ),
                CommandResult(0, "connected to 192.168.1.50:43210", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50", port=5555), "adb", runner=runner)
        target = mgr.ensure_connected()
        self.assertEqual(target, "192.168.1.50:43210")
        self.assertEqual(runner.calls[-1], ["adb", "connect", "192.168.1.50:43210"])

    def test_run_device_retries_when_offline_then_succeeds(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(1, "", "error: device offline"),
                # Reconnect sequence: devices -> mdns -> connect -> retried command
                CommandResult(0, "List of devices attached\n192.168.1.50:5555\toffline\n", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "connected to 192.168.1.50:5555", ""),
                CommandResult(0, "mWakefulness=Awake", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50", port=5555, retries=1), "adb", runner=runner)
        out = mgr.shell(["dumpsys", "power"])
        self.assertEqual(out, "mWakefulness=Awake")

    def test_security_exception_surfaces_helpful_error(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(
                    1,
                    "",
                    "java.lang.SecurityException: Injecting input events requires INJECT_EVENTS",
                )
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50"), "adb", runner=runner)
        with self.assertRaises(AdbSecurityError):
            mgr.shell(["input", "keyevent", "224"])

    def test_offline_raises_after_retries_exhausted(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(1, "", "error: device '192.168.1.50:5555' not found"),
            ]
        )
        mgr = AdbManager(
            DeviceConfig(ip="192.168.1.50", retries=0), "adb", runner=runner
        )
        with self.assertRaises(AdbOfflineError):
            mgr.shell(["dumpsys", "power"])

    def test_pair_starts_server_first_and_explains_protocol_fault(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "", ""),
                CommandResult(0, "Successfully paired to 192.168.1.40:38631", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.40"), "adb", runner=runner)
        out = mgr.pair("192.168.1.40:38631", "256645")
        self.assertIn("Successfully paired", out)
        self.assertEqual(runner.calls[0], ["adb", "start-server"])
        self.assertEqual(runner.calls[1], ["adb", "pair", "192.168.1.40:38631", "256645"])

        fault_runner = FakeAdbRunner(
            [
                CommandResult(0, "", ""),
                CommandResult(
                    1,
                    "",
                    "error: protocol fault (couldn't read status message): No error",
                ),
            ]
        )
        fault_mgr = AdbManager(DeviceConfig(ip="192.168.1.40"), "adb", runner=fault_runner)
        with self.assertRaises(Exception) as ctx:
            fault_mgr.pair("192.168.1.40:38631", "256645")
        self.assertIn("protocol fault", str(ctx.exception).lower())


class PhoneActionsTests(unittest.TestCase):
    def test_parsers(self) -> None:
        self.assertFalse(parse_is_awake("  mWakefulness=Asleep\n"))
        self.assertFalse(parse_is_awake("  mWakefulness=Dozing\n"))
        self.assertTrue(parse_is_awake("  mWakefulness=Awake\n"))
        self.assertTrue(parse_is_awake("Display Power: state=ON"))

        self.assertTrue(parse_is_locked("mShowingLockscreen=true"))
        self.assertTrue(parse_is_locked("isStatusBarKeyguard=true"))
        self.assertFalse(parse_is_locked("mShowingLockscreen=false isStatusBarKeyguard=false"))
        self.assertTrue(
            parse_is_locked(
                "  KeyguardServiceDelegate\n"
                "    showing=true\n"
                "    occluded=false\n"
            )
        )
        self.assertFalse(
            parse_is_locked(
                "  KeyguardServiceDelegate\n"
                "    showing=false\n"
                "    occluded=false\n"
            )
        )
        self.assertTrue(parse_is_locked("  mKeyguardShowing=true"))
        self.assertTrue(parse_is_locked("  isKeyguardShowing=true"))
        self.assertTrue(parse_is_locked("user=0 deviceLocked=1"))
        self.assertIsNone(parse_is_locked_state("unrelated dumpsys output"))

        self.assertEqual(parse_screen_size("Physical size: 1080x2400"), (1080, 2400))
        self.assertEqual(
            parse_screen_size("Physical size: 1440x3120\nOverride size: 1080x2340"),
            (1080, 2340),
        )
        self.assertEqual(
            parse_resolved_component("priority=0\ncom.spotify.music/.MainActivity\n"),
            "com.spotify.music/.MainActivity",
        )

    def test_wake_unlock_pin_and_launch_full_flow(self) -> None:
        runner = FakeAdbRunner(
            [
                # ensure_connected -> already connected
                CommandResult(0, "List of devices attached\n192.168.1.50:5555\tdevice\n", ""),
                # wake_if_needed -> Asleep -> KEYCODE_WAKEUP
                CommandResult(0, "mWakefulness=Asleep", ""),
                CommandResult(0, "", ""),
                # unlock_if_needed -> locked -> wm size -> swipe -> pin -> enter
                CommandResult(0, "mShowingLockscreen=true", ""),
                CommandResult(0, "Physical size: 1080x2400", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                # launch_app -> resolve-activity -> am start
                CommandResult(0, "com.spotify.music/.MainActivity", ""),
                CommandResult(0, "Starting: Intent { cmp=com.spotify.music/.MainActivity }", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50"), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="pin", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            pin_provider=lambda _s, _u: "2468",
            sleep_fn=lambda _sec: None,
        )

        result = controller.wake_unlock_and_launch(
            HotkeyAction(name="Spotify", hotkey="<ctrl>+<alt>+1", package="com.spotify.music")
        )
        self.assertTrue(result["woke"])
        self.assertTrue(result["unlocked"])
        self.assertEqual(result["launched"], "com.spotify.music/.MainActivity")

        shell_cmds = [c[3:] for c in runner.calls if len(c) > 3 and c[3] == "shell"]
        self.assertIn(["shell", "input", "keyevent", "224"], shell_cmds)
        self.assertIn(["shell", "input", "swipe", "540", "1968", "540", "528", "250"], shell_cmds)
        self.assertIn(["shell", "input", "text", "2468"], shell_cmds)
        self.assertIn(["shell", "input", "keyevent", "66"], shell_cmds)
        self.assertIn(["shell", "am", "start", "-n", "com.spotify.music/.MainActivity"], shell_cmds)

    def test_unlock_falls_back_to_activity_keyguard_controller(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n192.168.1.40:41895\tdevice\n", ""),
                CommandResult(0, "mWakefulness=Asleep", ""),
                CommandResult(0, "", ""),
                # dumpsys window lacks mShowingLockscreen on newer Android
                CommandResult(0, "WINDOW MANAGER WINDOWS\n  mCurrentFocus=null\n", ""),
                # dumpsys activity activities has KeyguardController
                CommandResult(0, "KeyguardController:\n  mKeyguardShowing=true\n", ""),
                # wm size -> swipe -> pin -> enter
                CommandResult(0, "Physical size: 1080x2400", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                # launch app
                CommandResult(0, "com.google.android.youtube/.app.honeycomb.Shell$HomeActivity", ""),
                CommandResult(0, "Starting: Intent { ... }", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.40", port=41895), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="pin", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            pin_provider=lambda _s, _u: "1234",
            sleep_fn=lambda _sec: None,
        )
        result = controller.wake_unlock_and_launch(
            HotkeyAction(
                name="YouTube",
                hotkey="<ctrl>+<alt>+1",
                package="com.google.android.youtube",
            )
        )
        self.assertTrue(result["woke"])
        self.assertTrue(result["unlocked"])

    def test_unlock_assumed_when_woken_and_dumpsys_indeterminate(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n192.168.1.40:41895\tdevice\n", ""),
                CommandResult(0, "mWakefulness=Asleep", ""),
                CommandResult(0, "", ""),
                # window, activity, and trust all indeterminate
                CommandResult(0, "no keyguard lines", ""),
                CommandResult(0, "no activity keyguard lines", ""),
                CommandResult(0, "no trust lines", ""),
                # should still swipe+pin because phone was just woken from sleep
                CommandResult(0, "Physical size: 1080x2400", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "", ""),
                CommandResult(0, "com.spotify.music/.MainActivity", ""),
                CommandResult(0, "Starting: Intent { ... }", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.40", port=41895), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="pin", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            pin_provider=lambda _s, _u: "1234",
            sleep_fn=lambda _sec: None,
        )
        result = controller.wake_unlock_and_launch(
            HotkeyAction(name="Spotify", hotkey="<ctrl>+<alt>+1", package="com.spotify.music")
        )
        self.assertTrue(result["woke"])
        self.assertTrue(result["unlocked"])

    def test_component_with_dollar_sign_is_shell_quoted(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n192.168.1.40:41895\tdevice\n", ""),
                CommandResult(0, "mWakefulness=Awake", ""),
                CommandResult(0, "mShowingLockscreen=false", ""),
                CommandResult(
                    0,
                    "priority=0\ncom.google.android.youtube/.app.honeycomb.Shell$HomeActivity\n",
                    "",
                ),
                CommandResult(0, "Starting: Intent { ... }", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.40", port=41895), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="swipe", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            sleep_fn=lambda _sec: None,
        )
        result = controller.wake_unlock_and_launch(
            HotkeyAction(
                name="YouTube",
                hotkey="<ctrl>+<alt>+1",
                package="com.google.android.youtube",
            )
        )
        self.assertEqual(
            result["launched"],
            "com.google.android.youtube/.app.honeycomb.Shell$HomeActivity",
        )
        self.assertEqual(
            runner.calls[-1],
            [
                "adb",
                "-s",
                "192.168.1.40:41895",
                "shell",
                "am",
                "start",
                "-n",
                "'com.google.android.youtube/.app.honeycomb.Shell$HomeActivity'",
            ],
        )

    def test_already_awake_and_unlocked_skips_wake_and_unlock(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n192.168.1.50:5555\tdevice\n", ""),
                CommandResult(0, "mWakefulness=Awake", ""),
                CommandResult(0, "mShowingLockscreen=false", ""),
                # resolve returns nothing -> monkey fallback
                CommandResult(0, "No activity found", ""),
                CommandResult(0, "Events injected: 1", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50"), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="swipe", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            sleep_fn=lambda _sec: None,
        )
        result = controller.wake_unlock_and_launch(
            HotkeyAction(name="App", hotkey="<ctrl>+<alt>+2", package="com.example.app")
        )
        self.assertFalse(result["woke"])
        self.assertFalse(result["unlocked"])
        self.assertEqual(result["launched"], "com.example.app")

    def test_missing_pin_raises_unlock_error(self) -> None:
        runner = FakeAdbRunner(
            [
                CommandResult(0, "List of devices attached\n192.168.1.50:5555\tdevice\n", ""),
                CommandResult(0, "mWakefulness=Awake", ""),
                CommandResult(0, "mShowingLockscreen=true", ""),
                CommandResult(0, "Physical size: 1080x2400", ""),
                CommandResult(0, "", ""),
            ]
        )
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50"), "adb", runner=runner)
        controller = PhoneController(
            adb=mgr,
            unlock=UnlockConfig(mode="pin", post_wake_delay_ms=0, post_unlock_delay_ms=0),
            pin_provider=lambda _s, _u: None,
            sleep_fn=lambda _sec: None,
        )
        with self.assertRaises(UnlockError):
            controller.wake_unlock_and_launch(
                HotkeyAction(name="App", hotkey="<ctrl>+<alt>+1", package="com.example.app")
            )


class DebouncedDispatcherTests(unittest.TestCase):
    def test_debounces_rapid_duplicate_hotkey(self) -> None:
        now = [10.0]
        runner = FakeAdbRunner([])
        mgr = AdbManager(DeviceConfig(ip="192.168.1.50"), "adb", runner=runner)
        controller = PhoneController(mgr, UnlockConfig(mode="none"))
        dispatcher = DebouncedDispatcher(
            controller=controller,
            debounce_seconds=0.8,
            clock_fn=lambda: now[0],
        )
        try:
            self.assertTrue(dispatcher.should_accept("<ctrl>+<alt>+1"))
            now[0] = 10.3
            self.assertFalse(dispatcher.should_accept("<ctrl>+<alt>+1"))
            now[0] = 10.9
            self.assertTrue(dispatcher.should_accept("<ctrl>+<alt>+1"))
        finally:
            dispatcher.shutdown()

    def test_routes_action_to_matching_device_controller(self) -> None:
        runner_a = FakeAdbRunner([])
        runner_b = FakeAdbRunner([])
        ctrl_a = PhoneController(
            AdbManager(DeviceConfig(ip="192.168.1.40"), "adb", runner=runner_a),
            UnlockConfig(mode="none"),
        )
        ctrl_b = PhoneController(
            AdbManager(DeviceConfig(ip="192.168.1.55"), "adb", runner=runner_b),
            UnlockConfig(mode="none"),
        )
        dispatcher = DebouncedDispatcher(
            controller={"phone1": ctrl_a, "phone2": ctrl_b},
            debounce_seconds=0.8,
        )
        try:
            resolved = dispatcher._resolve_controller(
                HotkeyAction(
                    name="Second Phone",
                    hotkey="<ctrl>+<alt>+2",
                    package="com.spotify.music",
                    device="phone2",
                )
            )
            self.assertIs(resolved, ctrl_b)
        finally:
            dispatcher.shutdown()


if __name__ == "__main__":
    unittest.main()
