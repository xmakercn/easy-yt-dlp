"""Two-level interactive menu and queue controller for Easy yt-dlp."""
import subprocess
import sys

from .config import get_active_profile_id, read_output_path, update_output_path
from .downloader import get_ytdlp_cmd, update_ytdlp
from .i18n import t
from .live_display import print_tracked_lines, prompt_with_live_updates
from .menu_views import (
    input_directory,
    input_playlist_items,
    input_playlist_range,
    input_url,
    make_header_live_rows,
    make_queue_live_rows,
    render_queue_table,
    show_main_header,
    show_sub_header,
    switch_profile,
)
from .platform_utils import colored
from .queue_manager import DownloadQueueManager
from .queue_models import TaskKind, TaskStatus
from .updater import restart_app, update_self


def _ytdlp_version() -> str:
    try:
        r = subprocess.run([get_ytdlp_cmd(), "--version"], capture_output=True, text=True)
        return r.stdout.strip() or "未知"
    except Exception:
        return "未知"


def _confirm_yes(prompt: str) -> bool:
    ans = input(prompt).strip().lower()
    return ans in ("y", "yes")


def _show_main_menu(start_row: int) -> int:
    lines = [t("menu_main_prompt")] + [
        f"[{num}] {t(key)}"
        for num, key in (
            ("1", "menu_main_1"),
            ("2", "menu_main_2"),
            ("3", "menu_main_3"),
            ("4", "menu_main_4"),
        )
    ]
    return print_tracked_lines(lines, start_row)


def _enqueue_from_choice(
    choice: str,
    queue_manager: DownloadQueueManager,
    keep_audio: bool,
) -> tuple[str, str] | None:
    url = input_url()
    if not url:
        return None
    start = end = None
    items = None
    if choice == "1":
        kind = TaskKind.SINGLE
    elif choice == "2":
        kind = TaskKind.PLAYLIST
    elif choice == "3":
        rng = input_playlist_range()
        if rng is None:
            return None
        start, end = rng
        kind = TaskKind.PLAYLIST_RANGE
    else:
        items = input_playlist_items()
        if not items:
            return None
        kind = TaskKind.PLAYLIST_ITEMS

    task = queue_manager.enqueue(
        url=url,
        kind=kind,
        keep_audio=keep_audio,
        start_index=start,
        end_index=end,
        items_spec=items,
        profile_id=get_active_profile_id(),
        output_root=read_output_path(),
    )
    msg_key = (
        "task_added_prefetching"
        if task.status == TaskStatus.PREFETCHING
        else "task_added_downloading"
    )
    return (t(msg_key, id=task.id), "green")


def _run_download_menu(queue_manager: DownloadQueueManager, state: dict) -> None:
    notice: tuple[str, str] | None = None
    while True:
        layout = show_sub_header(t("download_menu_title"), queue_manager.get_summary(), notice)
        notice = None
        lines = [
            f"[{num}] {t(key)}"
            for num, key in (
                ("1", "menu_1"),
                ("2", "menu_2"),
                ("3", "menu_3"),
                ("4", "menu_4"),
                ("0", "menu_back"),
            )
        ]
        end_row = print_tracked_lines(lines, layout["end_row"])
        choice = prompt_with_live_updates(
            f"\n{t('input_sub_choice', max_opt='4')}: ",
            make_header_live_rows(queue_manager.get_summary, layout, colorize_summary=False),
            end_row + 1,
        ).strip()
        if choice == "":
            continue
        if choice == "0":
            return
        if choice in ("1", "2", "3", "4"):
            notice = _enqueue_from_choice(choice, queue_manager, state["keep_audio"])
        else:
            notice = (t("invalid_choice"), "red")


def _handle_self_update(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    if queue_manager.has_unfinished_tasks():
        if not _confirm_yes(t("warn_update_unfinished")):
            return None
    print(colored(t("updating_self"), "yellow"))
    if update_self():
        print(colored(t("update_self_complete"), "green"))
        print(colored(t("restarting_app"), "cyan"))
        input(t("press_enter"))
        queue_manager.shutdown()
        restart_app()
        return None
    input(t("press_enter"))
    return None


def _run_settings_menu(queue_manager: DownloadQueueManager, state: dict) -> None:
    notice: tuple[str, str] | None = None
    while True:
        audio_tag = (
            colored(f"[{t('on')}]", "cyan") if state["keep_audio"] else f"[{t('off')}]"
        )
        layout = show_sub_header(t("settings_menu_title"), queue_manager.get_summary(), notice)
        notice = None
        lines = [
            f"[1] {t('settings_1', audio_tag=audio_tag)}",
            f"[2] {t('settings_2')}",
            f"[3] {t('settings_3')}",
            f"[4] {t('settings_4')}",
            f"[5] {t('settings_5')}",
            f"[0] {t('menu_back')}",
        ]
        end_row = print_tracked_lines(lines, layout["end_row"])
        choice = prompt_with_live_updates(
            f"\n{t('input_sub_choice', max_opt='5')}: ",
            make_header_live_rows(queue_manager.get_summary, layout, colorize_summary=False),
            end_row + 1,
        ).strip()
        if choice == "":
            continue
        if choice == "0":
            return
        if choice == "1":
            state["keep_audio"] = not state["keep_audio"]
            status = t("audio_on") if state["keep_audio"] else t("audio_off")
            color = "cyan" if state["keep_audio"] else "yellow"
            notice = (t("keep_audio_status", status=status), color)
        elif choice == "2":
            notice = switch_profile()
        elif choice == "3":
            path = input_directory()
            if path:
                update_output_path(path)
                notice = (t("path_updated", path=path), "green")
        elif choice == "4":
            print(colored(t("updating"), "yellow"))
            ok = update_ytdlp()
            print(colored(t("update_complete") if ok else t("update_failed"), "green" if ok else "red"))
            state["ytdlp_ver"] = _ytdlp_version()
            input(t("press_enter"))
        elif choice == "5":
            notice = _handle_self_update(queue_manager)
        else:
            notice = (t("invalid_choice"), "red")


def _handle_reorder(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    tasks = queue_manager.list_tasks()
    if len(tasks) < 2:
        return (t("queue_invalid_pos"), "yellow")
    from_raw = input(t("queue_prompt_reorder_from")).strip()
    if not from_raw:
        return None
    try:
        from_pos = int(from_raw)
    except ValueError:
        return (t("queue_invalid_input"), "red")
    if not (1 <= from_pos <= len(tasks)):
        return (t("queue_invalid_pos"), "red")
    to_raw = input(t("queue_prompt_reorder_to", max_pos=len(tasks))).strip().lower()
    if not to_raw:
        return None
    if to_raw == "t":
        to_pos = 1
    elif to_raw == "u":
        to_pos = max(1, from_pos - 1)
    elif to_raw == "d":
        to_pos = min(len(tasks), from_pos + 1)
    else:
        try:
            to_pos = int(to_raw)
        except ValueError:
            return (t("queue_invalid_input"), "red")
    ok, msg = queue_manager.move_task(from_pos, to_pos)
    return (msg, "green" if ok else "red")


def _handle_pause(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    raw = input(t("queue_prompt_pause")).strip().lower()
    if not raw:
        return None
    if raw == "all":
        count = queue_manager.pause_all()
        if count == 0:
            return (t("queue_none_paused"), "yellow")
        return (t("queue_paused_all", count=count), "yellow")
    try:
        pos = int(raw)
    except ValueError:
        return (t("queue_invalid_input"), "red")
    ok, msg = queue_manager.pause_task(pos)
    return (msg, "yellow" if ok else "red")


def _handle_resume(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    raw = input(t("queue_prompt_resume")).strip().lower()
    if not raw:
        return None
    if raw == "all":
        count = queue_manager.resume_all()
        if count == 0:
            return (t("queue_none_resumable"), "yellow")
        return (t("queue_resumed_all", count=count), "green")
    try:
        pos = int(raw)
    except ValueError:
        return (t("queue_invalid_input"), "red")
    ok, msg = queue_manager.resume_task(pos)
    return (msg, "green" if ok else "red")


def _handle_stop(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    raw = input(t("queue_prompt_stop")).strip()
    if not raw:
        return None
    try:
        pos = int(raw)
    except ValueError:
        return (t("queue_invalid_input"), "red")
    ok, msg = queue_manager.stop_task(pos)
    return (msg, "yellow" if ok else "red")


def _handle_delete(queue_manager: DownloadQueueManager) -> tuple[str, str] | None:
    raw = input(t("queue_prompt_delete")).strip().lower()
    if not raw:
        return None
    if raw == "done":
        count = queue_manager.clear_completed()
        if count == 0:
            return (t("queue_none_completed"), "yellow")
        return (t("queue_cleared_completed", count=count), "green")
    try:
        pos = int(raw)
    except ValueError:
        return (t("queue_invalid_input"), "red")
    ok, msg = queue_manager.delete_task(pos)
    return (msg, "green" if ok else "red")


def _run_queue_menu(queue_manager: DownloadQueueManager) -> None:
    notice: tuple[str, str] | None = None
    handlers = {
        "1": _handle_reorder,
        "2": _handle_pause,
        "3": _handle_resume,
        "4": _handle_stop,
        "5": _handle_delete,
    }
    while True:
        header_layout = show_sub_header(t("queue_menu_title"), queue_manager.get_summary(), notice)
        notice = None
        table_layout = render_queue_table(queue_manager.list_tasks(), start_row=header_layout["end_row"])
        lines = [
            f"[{num}] {t(key)}"
            for num, key in (
                ("1", "queue_opt_1"),
                ("2", "queue_opt_2"),
                ("3", "queue_opt_3"),
                ("4", "queue_opt_4"),
                ("5", "queue_opt_5"),
                ("0", "menu_back"),
            )
        ]
        end_row = print_tracked_lines(lines, table_layout["end_row"])
        choice = prompt_with_live_updates(
            f"\n{t('input_sub_choice', max_opt='5')}: ",
            make_queue_live_rows(
                queue_manager.get_summary, queue_manager.list_tasks, header_layout, table_layout
            ),
            end_row + 1,
        ).strip()
        if choice == "":
            continue
        if choice == "0":
            return
        handler = handlers.get(choice)
        if handler is not None:
            notice = handler(queue_manager)
        else:
            notice = (t("invalid_choice"), "red")


def run_menu(queue_manager: DownloadQueueManager | None = None) -> None:
    own_manager = queue_manager is None
    manager = queue_manager if queue_manager is not None else DownloadQueueManager()
    state = {"keep_audio": False, "ytdlp_ver": _ytdlp_version()}
    try:
        while True:
            layout = show_main_header(state["keep_audio"], manager.get_summary(), state["ytdlp_ver"])
            end_row = _show_main_menu(layout["end_row"])
            try:
                choice = prompt_with_live_updates(
                    f"\n{t('input_main_choice')}: ",
                    make_header_live_rows(manager.get_summary, layout, colorize_summary=True),
                    end_row + 1,
                ).strip()
                if choice == "":
                    continue
                if choice == "1":
                    _run_download_menu(manager, state)
                elif choice == "2":
                    _run_settings_menu(manager, state)
                elif choice == "3":
                    _run_queue_menu(manager)
                elif choice == "4":
                    if manager.has_unfinished_tasks():
                        if not _confirm_yes(t("confirm_exit_unfinished")):
                            continue
                    print(colored(t("exiting"), "yellow"))
                    sys.exit(0)
                else:
                    print(colored(t("invalid_choice"), "red"))
            except KeyboardInterrupt:
                print("\n")
                sys.exit(0)
            except FileNotFoundError as e:
                print(colored(t("error_msg", error=e), "red"))
                sys.exit(1)
            except Exception as e:
                print(colored(t("error_return_menu", error=e), "red"))
    finally:
        if own_manager:
            manager.shutdown()
