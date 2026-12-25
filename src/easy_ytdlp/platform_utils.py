import sys
import os
import platform
import shutil
from pathlib import Path

# Enable ANSI and UTF-8 output on Windows
if sys.platform == "win32":
    import ctypes
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        else:
            kernel32.SetConsoleMode(handle, 7)
        kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_COLORS = {"red": "31", "green": "32", "yellow": "33", "cyan": "36"}


def get_platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def get_arch() -> str:
    m = platform.machine().lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def get_tool_dir() -> Path:
    return Path.home() / ".easy-ytdlp"


def colored(text: str, color: str) -> str:
    code = _COLORS.get(color, "0")
    return f"\033[{code}m{text}\033[0m"


def find_executable(name: str) -> str | None:
    # Check tool dir first (ffmpeg/ffprobe placed there by installer)
    tool_dir = get_tool_dir()
    suffix = ".exe" if get_platform() == "windows" else ""
    candidate = tool_dir / (name + suffix)
    if candidate.is_file():
        return str(candidate)
    return shutil.which(name)
