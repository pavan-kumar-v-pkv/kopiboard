"""Start kopiboard at login so nobody has to type `kopiboard run`.

macOS    LaunchAgent in ~/Library/LaunchAgents
Windows  HKCU\\...\\Run entry (pythonw, so no console window)
Linux    ~/.config/autostart/kopiboard.desktop

The command always uses the Python that is running right now (`sys.executable -m kopiboard run`),
so it keeps working from a virtualenv without anything on PATH.
"""
from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys
from pathlib import Path

from .config import data_dir

LABEL = "dev.kopiboard.agent"
WIN_VALUE = "kopiboard"
LEGACY_LABEL, LEGACY_WIN_VALUE = "dev.clipmind.agent", "clipmind"  # before the rename


def _legacy_exists() -> bool:
    system = platform.system()
    if system == "Darwin":
        return (Path.home() / "Library" / "LaunchAgents" / f"{LEGACY_LABEL}.plist").exists()
    if system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, LEGACY_WIN_VALUE)
            return True
        except OSError:
            return False
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (base / "autostart" / "clipmind.desktop").exists()


def migrate_legacy() -> bool:
    """If start-at-login was on under the old name, switch it to the new one. Returns True if it did."""
    try:
        if _legacy_exists():
            enable(start_now=False)  # called from a running agent: never start a second copy
            return True
    except Exception:
        pass
    return False


def _remove_legacy() -> None:
    """Drop the start-at-login entry of the old clipmind name so it doesn't start a second copy."""
    system = platform.system()
    if system == "Darwin":
        old = Path.home() / "Library" / "LaunchAgents" / f"{LEGACY_LABEL}.plist"
        if old.exists():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LEGACY_LABEL}"], capture_output=True)
            old.unlink(missing_ok=True)
    elif system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, LEGACY_WIN_VALUE)
        except OSError:
            pass
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        (base / "autostart" / "clipmind.desktop").unlink(missing_ok=True)


def _command() -> list[str]:
    exe = sys.executable
    if platform.system() == "Windows":
        w = Path(exe).with_name("pythonw.exe")
        if w.exists():
            exe = str(w)
    return [exe, "-m", "kopiboard", "run"]


def mac_plist(command: list[str], log_path: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": command,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, not after a clean exit
        "ProcessType": "Interactive",
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    })


def linux_desktop(command: list[str]) -> str:
    quoted = " ".join(f'"{c}"' if " " in c else c for c in command)
    return ("[Desktop Entry]\nType=Application\nName=kopiboard\n"
            f"Exec={quoted}\nX-GNOME-Autostart-enabled=true\nTerminal=false\n")


def _mac_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _linux_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "autostart" / "kopiboard.desktop"


def _win_cmdline(command: list[str]) -> str:
    return subprocess.list2cmdline(command)


def is_enabled() -> bool:
    system = platform.system()
    if system == "Darwin":
        return _mac_path().exists()
    if system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, WIN_VALUE)
            return True
        except OSError:
            return False
    return _linux_path().exists()


def agent_running(port: int | None = None) -> bool:
    """Is a kopiboard agent already serving on this machine (whoever started it)?"""
    import socket
    if port is None:
        from .config import load_settings
        port = load_settings().ui_port
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def enable(start_now: bool | None = None) -> str:
    """Install start-at-login. Returns a short description of what was installed.

    start_now: also launch it immediately (macOS). Defaults to "only if no agent is running": starting
    a second copy next to a running one makes them fight over the ports, and re-loading the job from
    inside the agent that launchd itself started would kill that agent."""
    _remove_legacy()
    system, command = platform.system(), _command()
    if start_now is None:
        start_now = not agent_running()
    if system == "Darwin":
        path = _mac_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(mac_plist(command, data_dir() / "agent.log"))
        if start_now:  # otherwise it loads at next login
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
            subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], capture_output=True)
        return f"LaunchAgent installed: {path}"
    if system == "Windows":
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.SetValueEx(k, WIN_VALUE, 0, winreg.REG_SZ, _win_cmdline(command))
        return "Added to Windows startup (current user)"
    path = _linux_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(linux_desktop(command), encoding="utf-8")
    return f"Autostart entry written: {path}"


def disable() -> None:
    _remove_legacy()
    system = platform.system()
    if system == "Darwin":
        # Don't unload while an agent is running: if launchd started it, that would kill the very
        # window the user just clicked in. Without the plist it won't start at the next login.
        if not agent_running():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        _mac_path().unlink(missing_ok=True)
    elif system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, WIN_VALUE)
        except OSError:
            pass
    else:
        _linux_path().unlink(missing_ok=True)
