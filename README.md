# Phone Hotkey Launcher

Wake and unlock an Android phone over your local Wi-Fi network and launch any app using a global hotkey from your Windows PC.

## Features
- **Wireless Control:** Uses Android Debug Bridge (ADB) over Wi-Fi with automatic Android 11+ mDNS port discovery and connection retries.
- **Safe Wake:** Checks `dumpsys power` first and sends `KEYCODE_WAKEUP` only when asleep (never accidentally turns the screen off if already awake).
- **Flexible Unlock:** Supports no lockscreen (`none`), swipe-to-unlock (`swipe`, great with Android Extend Unlock / Smart Lock), or PIN unlock (`pin`, stored securely in Windows Credential Manager via `keyring`).
- **Smart App Launch:** Automatically resolves the app's main activity (`cmd package resolve-activity`), supports explicit activities or deep-link URIs, and falls back to `monkey` launcher intents.
- **Windows Tray & AutoHotkey v2 Support:** Run directly as a Python background daemon with a system tray icon (`main.py run`), or bind AutoHotkey v2 (`hotkeys.example.ahk`) to `main.py trigger` for reliable hotkeys over fullscreen apps.

---

## 1. Prerequisites

### Windows PC
1. **Install Android Platform-Tools (`adb.exe`):**
   ```powershell
   winget install Google.PlatformTools
   ```
2. **Create a Python virtual environment and install dependencies** (with `uv` or `python`):
   ```powershell
   cd C:\Users\kiran\.gemini\antigravity\scratch\phone-hotkey-launcher
   uv venv
   uv pip install -r requirements.txt
   ```

### Android Phone
1. Enable **Developer Options**: `Settings > About phone > Tap Build number 7 times`.
2. In **Developer Options**, enable:
   - **USB debugging**
   - **Wireless debugging** (Android 11+)
   - *(Xiaomi / MIUI / HyperOS only)*: **USB debugging (Security settings)** so remote swipe/PIN injection works.
3. Reserve a **static DHCP IP** for your phone in your Wi-Fi router settings.
4. *(Recommended)* Set up **Extend Unlock (Smart Lock)** on your phone for your home/PC Bluetooth so a simple swipe unlocks it without needing a PIN.

---

## 2. Setup & Pairing

Run the interactive setup wizard:
```powershell
.venv\Scripts\python.exe setup_device.py
```

Or configure manually:
1. Copy `config.example.yaml` to `config.yaml` and update `device.ip` and `hotkeys`.
2. Pair your phone once via Wireless Debugging (`Settings > Developer Options > Wireless debugging > Pair device with pairing code`):
   ```powershell
   .venv\Scripts\python.exe setup_device.py --pair 192.168.1.50:37123 482910
   ```
3. Find the package ID of any app installed on your phone:
   ```powershell
   .venv\Scripts\python.exe setup_device.py --list-apps spotify
   ```
4. If using `unlock.mode: "pin"`, save your PIN securely in Windows Credential Manager:
   ```powershell
   .venv\Scripts\python.exe setup_device.py --set-pin --device default
   ```
5. **Adding another phone:** Run `--add-phone` to pair a second Android device and bind a hotkey to it without overwriting your existing setup:
   ```powershell
   .venv\Scripts\python.exe setup_device.py --add-phone
   ```

---

## 3. Usage

- **Check phone connection & screen state:**
  ```powershell
  .venv\Scripts\python.exe main.py status
  ```
- **Test triggering an app directly:**
  ```powershell
  .venv\Scripts\python.exe main.py trigger "Launch Spotify"
  ```
- **Start the background hotkey listener + Windows tray icon:**
  ```powershell
  .venv\Scripts\pythonw.exe main.py run
  ```

### Optional: AutoHotkey v2
If you want hotkeys to trigger even inside fullscreen games or elevated Windows apps, install AutoHotkey v2, copy `hotkeys.example.ahk` to `hotkeys.ahk`, and double-click it.

---

## 4. Running Unit Tests
```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
