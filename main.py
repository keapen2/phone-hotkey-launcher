"""Global hotkey daemon, tray icon, and CLI runner for Phone Hotkey Launcher."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time
from typing import Callable

from adb_manager import AdbError, AdbManager, find_adb_executable
from config import AppConfig, HotkeyAction, load_config
from phone_actions import PhoneController, UnlockError

LOGGER = logging.getLogger("phone_hotkey_launcher")
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"
DEFAULT_LOG_DIR = Path(__file__).resolve().parent / "logs"


def _pid_file(log_dir: Path = DEFAULT_LOG_DIR) -> Path:
    return log_dir / "daemon.pid"


def _stop_existing_daemon(log_dir: Path = DEFAULT_LOG_DIR) -> bool:
    """Stop any running Phone Hotkey Launcher daemon tracked by daemon.pid."""
    pid_path = _pid_file(log_dir)
    if not pid_path.exists():
        return False

    try:
        old_pid = int(pid_path.read_text(encoding="utf-8").strip())
    except ValueError:
        pid_path.unlink(missing_ok=True)
        return False

    if old_pid == os.getpid():
        return False

    stopped = False
    try:
        probe = subprocess.run(
            ["tasklist", "/FI", f"PID eq {old_pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=3.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if "python" in probe.stdout.lower():
            os.kill(old_pid, signal.SIGTERM)
            stopped = True
            LOGGER.info("Stopped previous daemon instance (PID %d).", old_pid)
    except Exception:
        pass

    pid_path.unlink(missing_ok=True)
    return stopped


def configure_logging(log_dir: Path, verbose: bool = False) -> None:
    """Configure console and rotating file logging."""
    log_dir.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_dir / "launcher.log", maxBytes=512_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)


class DebouncedDispatcher:
    """Debounces rapid hotkey presses and executes actions serially in a background worker."""

    def __init__(
        self,
        controller: PhoneController | dict[str, PhoneController],
        debounce_seconds: float = 0.8,
        notify_fn: Callable[[str, str], None] | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(controller, dict):
            self.controllers = controller
            self.controller = next(iter(controller.values()))
        else:
            self.controllers = {"default": controller}
            self.controller = controller
        self.debounce_seconds = debounce_seconds
        self._notify = notify_fn
        self._clock = clock_fn
        self._lock = threading.Lock()
        self._last_triggered: dict[str, float] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="adb-worker")

    def should_accept(self, hotkey: str) -> bool:
        """Return True if the hotkey has passed the debounce cooldown."""
        now = self._clock()
        with self._lock:
            last = self._last_triggered.get(hotkey)
            if last is not None and (now - last) < self.debounce_seconds:
                return False
            self._last_triggered[hotkey] = now
            return True

    def submit(self, action: HotkeyAction) -> bool:
        """Queue an action for background execution if not debounced."""
        if not self.should_accept(action.hotkey):
            LOGGER.debug("Debounced repeated press for %s", action.hotkey)
            return False

        self._executor.submit(self._execute_safe, action)
        return True

    def _resolve_controller(self, action: HotkeyAction) -> PhoneController:
        if action.device and action.device in self.controllers:
            return self.controllers[action.device]
        return self.controller

    def _execute_safe(self, action: HotkeyAction) -> None:
        try:
            target_controller = self._resolve_controller(action)
            result = target_controller.wake_unlock_and_launch(action)
            LOGGER.info(
                "Completed '%s' on %s (woke=%s, unlocked=%s, launched=%s)",
                action.name,
                result["target"],
                result["woke"],
                result["unlocked"],
                result["launched"],
            )
            if self._notify:
                self._notify("Phone Hotkey Launcher", f"Launched {action.name}")
        except (AdbError, UnlockError) as exc:
            LOGGER.error("Action '%s' failed: %s", action.name, exc)
            if self._notify:
                self._notify("Phone Hotkey Error", str(exc))
        except Exception as exc:  # pragma: no cover - defensive guard for daemon thread
            LOGGER.exception("Unexpected error running '%s': %s", action.name, exc)
            if self._notify:
                self._notify("Phone Hotkey Error", str(exc))

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


def _create_tray_image():
    """Generate a simple high-contrast phone icon for the Windows system tray."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([14, 6, 50, 58], radius=8, fill=(37, 99, 235, 255))
    draw.rounded_rectangle([18, 12, 46, 48], radius=3, fill=(248, 250, 252, 255))
    draw.ellipse([29, 50, 35, 55], fill=(248, 250, 252, 255))
    return img


def build_controllers(config: AppConfig) -> dict[str, PhoneController]:
    """Construct one PhoneController per configured phone profile."""
    adb_exe = find_adb_executable(config.adb_path)
    if not config.devices:
        adb = AdbManager(device=config.device, adb_executable=adb_exe)
        return {"default": PhoneController(adb=adb, unlock=config.unlock)}
    return {
        name: PhoneController(
            adb=AdbManager(device=profile.device, adb_executable=adb_exe),
            unlock=profile.unlock,
        )
        for name, profile in config.devices.items()
    }


def build_controller(config: AppConfig) -> PhoneController:
    """Construct the primary PhoneController from loaded configuration."""
    return next(iter(build_controllers(config).values()))


def find_action(config: AppConfig, selector: str) -> HotkeyAction:
    """Look up a configured HotkeyAction by name, hotkey, or package ID."""
    needle = selector.strip().lower()
    for action in config.hotkeys:
        if needle in (
            action.name.lower(),
            action.package.lower(),
            action.hotkey.lower(),
        ):
            return action
    available = ", ".join(f"{a.name} ({a.package})" for a in config.hotkeys)
    raise SystemExit(f"No configured action matching '{selector}'. Available: {available}")


def run_daemon(config: AppConfig) -> int:
    """Start the global hotkey listener and optional Windows tray icon."""
    from pynput import keyboard

    controllers = build_controllers(config)
    multi_device = len(controllers) > 1
    tray_icon_ref: list[object] = []
    notify_queue: queue.Queue[tuple[str, str]] = queue.Queue()

    def enqueue_notice(title: str, msg: str) -> None:
        notify_queue.put((title, msg))

    dispatcher = DebouncedDispatcher(
        controller=controllers,
        debounce_seconds=config.debounce_seconds,
        notify_fn=enqueue_notice if config.tray_icon else None,
    )

    bindings = {
        action.hotkey: (lambda act=action: dispatcher.submit(act))
        for action in config.hotkeys
    }

    listener = keyboard.GlobalHotKeys(bindings)
    listener.start()
    LOGGER.info(
        "Listening for %d hotkey(s) across %d device(s):",
        len(config.hotkeys),
        len(controllers),
    )
    for action in config.hotkeys:
        dev_label = action.device or next(iter(controllers))
        LOGGER.info("  [%s] %s -> %s (%s)", dev_label, action.hotkey, action.name, action.package)

    stop_event = threading.Event()

    _stop_existing_daemon()
    pid_path = _pid_file()
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")

    try:
        if config.tray_icon:
            import pystray

            def on_quit(icon, _item):
                stop_event.set()
                icon.stop()

            def make_menu_callback(act: HotkeyAction):
                return lambda _icon, _item: dispatcher.submit(act)

            def format_label(act: HotkeyAction) -> str:
                prefix = f"[{act.device}] " if multi_device and act.device else ""
                return f"{prefix}{act.name} ({act.hotkey})"

            action_items = [
                pystray.MenuItem(format_label(act), make_menu_callback(act))
                for act in config.hotkeys
            ]
            menu = pystray.Menu(
                *action_items,
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", on_quit),
            )
            icon = pystray.Icon(
                "phone_hotkey_launcher",
                _create_tray_image(),
                "Phone Hotkey Launcher",
                menu,
            )
            tray_icon_ref.append(icon)

            def notify_pump() -> None:
                while not stop_event.is_set():
                    try:
                        title, message = notify_queue.get(timeout=0.5)
                        icon.notify(message, title)
                    except queue.Empty:
                        continue
                    except Exception:
                        continue

            threading.Thread(target=notify_pump, daemon=True).start()
            icon.run_detached()
            try:
                while not stop_event.is_set():
                    time.sleep(0.25)
            except KeyboardInterrupt:
                stop_event.set()
                icon.stop()
        else:
            try:
                while not stop_event.is_set():
                    time.sleep(0.25)
            except KeyboardInterrupt:
                stop_event.set()
    finally:
        listener.stop()
        dispatcher.shutdown()
        if pid_path.exists() and pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_path.unlink(missing_ok=True)
    return 0


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wake an Android phone over Wi-Fi and launch an app via Windows hotkeys."
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to config.yaml (default: ./config.yaml)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logs")

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("run", help="Run the background global hotkey listener")
    subparsers.add_parser("stop", help="Stop any running background hotkey listener")
    subparsers.add_parser("status", help="Check Wireless ADB connection and screen state")

    trigger_parser = subparsers.add_parser(
        "trigger", help="Immediately wake, unlock, and launch a configured app"
    )
    trigger_parser.add_argument(
        "selector", help="Action name, package name, or hotkey string from config.yaml"
    )

    args = parser.parse_args(argv)
    configure_logging(DEFAULT_LOG_DIR, verbose=args.verbose)

    if args.command == "stop":
        if _stop_existing_daemon():
            print("Stopped running Phone Hotkey Launcher daemon.")
        else:
            print("No tracked daemon PID found.")
        return 0

    config = load_config(args.config)

    if args.command == "run":
        return run_daemon(config)

    controllers = build_controllers(config)
    if args.command == "status":
        had_error = False
        for name, controller in controllers.items():
            try:
                status = controller.get_status()
                print(
                    f"[{name}] Connected: {status.target} | Awake: {status.is_awake} | Locked: {status.is_locked}"
                )
            except AdbError as exc:
                had_error = True
                print(f"[{name}] Error: {exc}")
        return 1 if had_error else 0

    if args.command == "trigger":
        action = find_action(config, args.selector)
        dev_name = config.resolve_device_name(action.device)
        result = controllers[dev_name].wake_unlock_and_launch(action)
        print(
            f"[{dev_name}] Launched '{result['action']}' ({result['launched']}) on {result['target']} "
            f"[woke={result['woke']}, unlocked={result['unlocked']}]"
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(cli())
