import sys
import traceback

from .config import get_conf_path
from .i18n import t
from .platform_utils import colored, get_tool_dir
from .updater import ensure_modules_complete


def _pause_if_interactive() -> None:
    if sys.stdin and sys.stdin.isatty():
        try:
            input(t("press_enter"))
        except (EOFError, KeyboardInterrupt):
            pass


def main() -> None:
    tool_dir = get_tool_dir()
    conf_path = get_conf_path()
    if not tool_dir.exists() or not conf_path.exists():
        print("错误：工具未安装，请先运行 install.py")
        _pause_if_interactive()
        sys.exit(1)

    if not ensure_modules_complete():
        _pause_if_interactive()
        sys.exit(1)

    try:
        from .menu import run_menu
        run_menu()
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        print(colored(t("startup_failed", error=exc), "red"))
        traceback.print_exc()
        _pause_if_interactive()
        sys.exit(1)


if __name__ == "__main__":
    main()
