"""Self-updater with dynamic remote manifest and missing-module auto-repair."""
import ast
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import read_proxy
from .i18n import t
from .platform_utils import colored, get_tool_dir

RAW_BASE_URL = "https://raw.githubusercontent.com/xmakercn/easy-ytdlp/main/src/easy_ytdlp/"
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_]+\.py$")

MODULE_FILES = [
    "__init__.py",
    "__main__.py",
    "config.py",
    "downloader.py",
    "i18n.py",
    "i18n_en_US.py",
    "i18n_zh_CN.py",
    "live_display.py",
    "menu.py",
    "menu_views.py",
    "platform_utils.py",
    "queue_manager.py",
    "queue_models.py",
    "queue_runner.py",
    "updater.py",
]


def _build_opener() -> urllib.request.OpenerDirector:
    proxy = read_proxy()
    proxies = {}
    if proxy:
        proxy_url = (
            proxy
            if proxy.startswith(("http://", "https://", "socks5://"))
            else f"http://{proxy}"
        )
        proxies = {"http": proxy_url, "https": proxy_url}
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def _fetch_module_bytes(opener: Any, fname: str) -> bytes:
    url = f"{RAW_BASE_URL}{fname}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "easy-ytdlp-updater", "Cache-Control": "no-cache"},
    )
    with opener.open(req, timeout=15) as res:
        if res.status == 200:
            return res.read()
        raise RuntimeError(f"HTTP {res.status} on {fname}")


def _extract_remote_module_files(updater_source: bytes) -> list[str]:
    """Safely parse MODULE_FILES from remote updater.py using AST (no exec)."""
    try:
        tree = ast.parse(updater_source.decode("utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if any(isinstance(tgt, ast.Name) and tgt.id == "MODULE_FILES" for tgt in node.targets):
                raw_list = ast.literal_eval(node.value)
                if not isinstance(raw_list, list):
                    break
                validated = [
                    item for item in raw_list
                    if isinstance(item, str) and _SAFE_FILENAME_RE.match(item)
                ]
                if validated:
                    return validated
    except Exception:
        pass
    return list(MODULE_FILES)


def _target_pkg_dirs(pkg_dir: Path | None = None) -> list[Path]:
    if pkg_dir is not None:
        return [pkg_dir.resolve()]
    current_pkg_dir = Path(__file__).resolve().parent
    targets = [current_pkg_dir]
    tool_pkg_dir = get_tool_dir() / "src" / "easy_ytdlp"
    if tool_pkg_dir.exists() and tool_pkg_dir.resolve() != current_pkg_dir:
        targets.append(tool_pkg_dir)
    return targets


def _write_downloaded(downloaded: dict[str, bytes], targets: list[Path]) -> None:
    for target_dir in targets:
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname, data in downloaded.items():
            (target_dir / fname).write_bytes(data)


def get_missing_modules(pkg_dir: Path | None = None) -> list[str]:
    """Return module filenames in MODULE_FILES that are missing on disk."""
    base = pkg_dir.resolve() if pkg_dir is not None else Path(__file__).resolve().parent
    return [fname for fname in MODULE_FILES if not (base / fname).is_file()]


def download_missing_modules(
    missing: list[str],
    pkg_dir: Path | None = None,
    opener: Any = None,
) -> bool:
    """Download and write only the specified missing module files."""
    if not missing:
        return True
    active_opener = opener if opener is not None else _build_opener()
    downloaded: dict[str, bytes] = {}
    total = len(missing)
    for idx, fname in enumerate(missing, start=1):
        print(f"  * {t('update_self_progress', file=fname, current=idx, total=total)}")
        try:
            downloaded[fname] = _fetch_module_bytes(active_opener, fname)
        except Exception as exc:
            print(colored(t("update_self_failed", error=f"{fname}: {exc}"), "red"))
            return False
    try:
        _write_downloaded(downloaded, _target_pkg_dirs(pkg_dir))
    except Exception as exc:
        print(colored(t("update_self_failed", error=f"Write error: {exc}"), "red"))
        return False
    return True


def ensure_modules_complete(pkg_dir: Path | None = None, opener: Any = None) -> bool:
    """Auto-repair incomplete installs left by older updaters before importing menu."""
    missing = get_missing_modules(pkg_dir)
    if not missing:
        return True
    print(colored(t("updater_repairing_modules", count=len(missing)), "yellow"))
    if download_missing_modules(missing, pkg_dir=pkg_dir, opener=opener):
        print(colored(t("updater_repair_complete"), "green"))
        return True
    print(colored(t("updater_repair_failed"), "red"))
    return False


def update_self(pkg_dir: Path | None = None, opener: Any = None) -> bool:
    """Fetch remote updater manifest first, then download all modules safely."""
    active_opener = opener if opener is not None else _build_opener()
    downloaded: dict[str, bytes] = {}
    remote_files = list(MODULE_FILES)

    try:
        updater_bytes = _fetch_module_bytes(active_opener, "updater.py")
        downloaded["updater.py"] = updater_bytes
        remote_files = _extract_remote_module_files(updater_bytes)
        if "updater.py" not in remote_files:
            remote_files.append("updater.py")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            print(colored(t("update_self_failed", error=f"updater.py: HTTP {exc.code}"), "red"))
            return False
    except Exception as exc:
        print(colored(t("update_self_failed", error=f"updater.py: {exc}"), "red"))
        return False

    total = len(remote_files)
    for idx, fname in enumerate(remote_files, start=1):
        print(f"  * {t('update_self_progress', file=fname, current=idx, total=total)}")
        if fname in downloaded:
            continue
        try:
            downloaded[fname] = _fetch_module_bytes(active_opener, fname)
        except Exception as exc:
            print(colored(t("update_self_failed", error=f"{fname}: {exc}"), "red"))
            return False

    try:
        _write_downloaded(downloaded, _target_pkg_dirs(pkg_dir))
    except Exception as exc:
        print(colored(t("update_self_failed", error=f"Write error: {exc}"), "red"))
        return False

    init_content = downloaded.get("__init__.py", b"").decode("utf-8", errors="ignore")
    match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_content)
    if match:
        print(colored(f"  [v{match.group(1)}]", "green"))
    return True


def restart_app() -> None:
    """Restart Easy yt-dlp to reload all updated modules cleanly."""
    orig_argv = getattr(sys, "orig_argv", None)
    cmd = list(orig_argv) if orig_argv else [sys.executable, "-m", "easy_ytdlp"] + sys.argv[1:]
    if sys.platform == "win32":
        subprocess.call(cmd)
        sys.exit(0)
    else:
        os.execv(cmd[0], cmd)
