; Optional AutoHotkey v2 script for reliable global hotkeys even over fullscreen games/apps.
; Copy to hotkeys.ahk, update PYTHON_EXE and PROJECT_DIR, and double-click to run.

#Requires AutoHotkey v2.0
#SingleInstance Force

PROJECT_DIR := A_ScriptDir
PYTHON_EXE := PROJECT_DIR "\.venv\Scripts\pythonw.exe"
MAIN_SCRIPT := PROJECT_DIR "\main.py"

; Ctrl+Alt+1 -> Launch Spotify
^!1:: {
    Run('"' PYTHON_EXE '" "' MAIN_SCRIPT '" trigger "Launch Spotify"', PROJECT_DIR, "Hide")
}

; Ctrl+Alt+2 -> Launch Chrome
^!2:: {
    Run('"' PYTHON_EXE '" "' MAIN_SCRIPT '" trigger "Open Chrome"', PROJECT_DIR, "Hide")
}
