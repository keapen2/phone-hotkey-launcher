"""Timeout-safe Wireless ADB connection manager with mDNS discovery."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from typing import Callable, Sequence

from config import DeviceConfig

_MDNS_LINE_RE = re.compile(
    r"^(?P<name>\S+)\s+(?P<service>_adb-tls-connect\._tcp\.?)\s+(?P<endpoint>\S+:\d+)\s*$"
)


class AdbError(RuntimeError):
    """Base error for ADB execution failures."""


class AdbNotFoundError(AdbError):
    """Raised when the adb executable cannot be located."""


class AdbTimeoutError(AdbError):
    """Raised when an ADB command exceeds its timeout."""


class AdbOfflineError(AdbError):
    """Raised when the target phone cannot be reached over Wi-Fi."""


class AdbSecurityError(AdbError):
    """Raised when Android rejects simulated input due to OEM security settings."""


@dataclass(frozen=True)
class CommandResult:
    """Result from executing an ADB subprocess command."""

    returncode: int
    stdout: str
    stderr: str


RunnerFn = Callable[[Sequence[str], float], CommandResult]


def find_adb_executable(configured_path: str = "adb") -> str:
    """Resolve adb.exe from config, PATH, or common Windows installation folders."""
    candidate = (configured_path or "adb").strip()
    if candidate not in ("adb", "adb.exe"):
        explicit = Path(candidate)
        if explicit.is_file():
            return str(explicit)
        raise AdbNotFoundError(f"Configured adb_path does not exist: {candidate}")

    on_path = shutil.which("adb")
    if on_path:
        return on_path

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    common_paths = [
        Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        Path(local_app_data)
        / "Microsoft"
        / "WinGet"
        / "Packages"
        / "Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe"
        / "platform-tools"
        / "adb.exe",
        Path(user_profile) / "scoop" / "shims" / "adb.exe",
        Path(r"C:\platform-tools\adb.exe"),
        Path(program_files) / "Android" / "platform-tools" / "adb.exe",
    ]
    for path in common_paths:
        if path.is_file():
            return str(path)

    # Fallback: scan WinGet packages folder for platform-tools if package ID suffix varies.
    winget_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
    if winget_root.is_dir():
        for match in winget_root.glob("Google.PlatformTools*/platform-tools/adb.exe"):
            if match.is_file():
                return str(match)

    raise AdbNotFoundError(
        "Could not find 'adb.exe'. Install Android Platform-Tools via "
        "`winget install Google.PlatformTools` or set `adb_path` in config.yaml."
    )


def default_subprocess_runner(cmd: Sequence[str], timeout: float) -> CommandResult:
    """Execute a subprocess command without flashing a Windows console window."""
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            creationflags=creation_flags,
        )
    except subprocess.TimeoutExpired as exc:
        raise AdbTimeoutError(
            f"ADB command timed out after {timeout:.1f}s: {' '.join(cmd)}"
        ) from exc
    return CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout.strip(),
        stderr=completed.stderr.strip(),
    )


def parse_mdns_services(output: str) -> list[tuple[str, str]]:
    """Extract (service_name, ip:port) pairs for _adb-tls-connect._tcp services."""
    matches: list[tuple[str, str]] = []
    for line in output.splitlines():
        match = _MDNS_LINE_RE.match(line.strip())
        if match:
            matches.append((match.group("name"), match.group("endpoint")))
    return matches


def parse_connected_targets(devices_output: str) -> dict[str, str]:
    """Parse `adb devices` output into a mapping of {serial: state}."""
    devices: dict[str, str] = {}
    for line in devices_output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("List of devices"):
            continue
        parts = stripped.split()
        if len(parts) >= 2:
            devices[parts[0]] = parts[1]
    return devices


class AdbManager:
    """Manages Wireless ADB connectivity, mDNS port discovery, and shell calls."""

    def __init__(
        self,
        device: DeviceConfig,
        adb_executable: str,
        runner: RunnerFn | None = None,
    ) -> None:
        self.device = device
        self.adb_executable = adb_executable
        self._runner = runner or default_subprocess_runner
        self.active_target: str = device.target

    def run_global(self, args: Sequence[str], timeout: float | None = None) -> CommandResult:
        """Run an ADB command without targeting a specific device serial."""
        cmd = [self.adb_executable, *args]
        return self._runner(cmd, timeout or self.device.timeout_seconds)

    def run_device(self, args: Sequence[str], timeout: float | None = None) -> CommandResult:
        """Run an ADB command against the active target, auto-reconnecting on failure."""
        effective_timeout = timeout or self.device.timeout_seconds
        attempts = 1 + self.device.retries

        last_error: AdbError | None = None
        for attempt in range(attempts):
            if attempt > 0:
                self.ensure_connected(force_reconnect=True)

            cmd = [self.adb_executable, "-s", self.active_target, *args]
            result = self._runner(cmd, effective_timeout)
            combined = f"{result.stdout}\n{result.stderr}".lower()

            if "securityexception" in combined or "inject_events" in combined:
                raise AdbSecurityError(
                    "Android blocked simulated input (SecurityException). "
                    "On Xiaomi/MIUI/HyperOS or similar OEMs, enable 'USB debugging "
                    "(Security settings)' in Developer Options."
                )

            if result.returncode == 0:
                return result

            if any(
                marker in combined
                for marker in ("device offline", "not found", "closed", "cannot connect")
            ):
                last_error = AdbOfflineError(
                    f"Device {self.active_target} is offline or disconnected: {result.stderr}"
                )
                continue

            raise AdbError(
                f"ADB command failed ({result.returncode}): {' '.join(args)} -> {result.stderr or result.stdout}"
            )

        assert last_error is not None
        raise last_error

    def shell(self, shell_args: Sequence[str], timeout: float | None = None) -> str:
        """Execute an `adb shell` command with POSIX-quoted arguments and return stdout."""
        quoted_args = [shlex.quote(arg) for arg in shell_args]
        result = self.run_device(["shell", *quoted_args], timeout=timeout)
        return result.stdout

    def discover_mdns_target(self) -> str | None:
        """Query `adb mdns services` for an active Wireless Debugging endpoint."""
        result = self.run_global(["mdns", "services"])
        if result.returncode != 0:
            return None

        services = parse_mdns_services(result.stdout)
        if not services:
            return None

        if self.device.mdns_service_name:
            needle = self.device.mdns_service_name.lower()
            for name, endpoint in services:
                if needle in name.lower():
                    return endpoint

        for _, endpoint in services:
            host = endpoint.rsplit(":", 1)[0]
            if host == self.device.ip:
                return endpoint

        return services[0][1] if len(services) == 1 else None

    def ensure_connected(self, force_reconnect: bool = False) -> str:
        """Ensure an active ADB connection to the phone over Wi-Fi."""
        devices_res = self.run_global(["devices"])
        devices = parse_connected_targets(devices_res.stdout)

        if not force_reconnect and devices.get(self.active_target) == "device":
            return self.active_target

        # If a matching IP or mDNS target is already online, reuse it immediately.
        if not force_reconnect:
            for serial, state in devices.items():
                if state == "device" and serial.startswith(f"{self.device.ip}:"):
                    self.active_target = serial
                    return self.active_target

        candidates: list[str] = []
        if self.device.use_mdns:
            mdns_endpoint = self.discover_mdns_target()
            if mdns_endpoint:
                candidates.append(mdns_endpoint)
        if self.device.target not in candidates:
            candidates.append(self.device.target)

        errors: list[str] = []
        for candidate in candidates:
            if force_reconnect and candidate in devices:
                self.run_global(["disconnect", candidate])

            res = self.run_global(["connect", candidate])
            combined = f"{res.stdout} {res.stderr}".lower()
            if res.returncode == 0 and (
                "connected to" in combined or "already connected" in combined
            ):
                self.active_target = candidate
                return candidate
            errors.append(f"{candidate}: {res.stdout or res.stderr}")

        raise AdbOfflineError(
            "Unable to connect to phone over Wi-Fi. "
            f"Tried: {'; '.join(errors)}. Ensure Wireless Debugging is enabled and the phone is on the same network."
        )

    def ensure_server_started(self) -> None:
        """Start the local ADB server beforehand to avoid daemon-startup races."""
        res = self.run_global(["start-server"], timeout=10.0)
        if res.returncode != 0:
            raise AdbError(f"Failed to start ADB server: {res.stderr or res.stdout}")

    def pair(self, host_port: str, pairing_code: str) -> str:
        """Pair with an Android 11+ Wireless Debugging pairing code."""
        self.ensure_server_started()
        res = self.run_global(["pair", host_port.strip(), pairing_code.strip()], timeout=15.0)
        combined = f"{res.stdout}\n{res.stderr}".strip()
        if res.returncode != 0:
            if "protocol fault" in combined.lower():
                raise AdbError(
                    "Pairing failed (protocol fault). Common causes:\n"
                    "  1. The phone's 'Pair device with pairing code' dialog closed or the port/code expired.\n"
                    "  2. Windows Firewall or a VPN is blocking adb.exe on the local network.\n"
                    "  3. Wi-Fi client/AP isolation is enabled on your router.\n"
                    f"Raw ADB output: {combined}"
                )
            raise AdbError(f"Pairing failed: {combined}")
        return res.stdout
