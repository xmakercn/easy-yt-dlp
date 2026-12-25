"""Terminal rendering helpers and interactive input prompts for Easy yt-dlp."""
import os
import re
import sys
from pathlib import Path

from . import __version__
from .config import (
    get_active_profile_id,
    list_profiles,
    read_browser,
    read_meta,
    read_output_path,
    read_proxy,
    set_active_profile_id,
)
from .i18n import t
from .platform_utils import colored
from .queue_models import DownloadTask, QueueSummary, TaskKind, TaskStatus

_STATUS_META = {
    TaskStatus.DOWNLOADING: ("status_downloading", "cyan"),
    TaskStatus.PREFETCHING: ("status_prefetching", "yellow"),
    TaskStatus.QUEUED: ("status_queued", "yellow"),
    TaskStatus.PAUSED: ("status_paused", "yellow"),
    TaskStatus.STOPPED: ("status_stopped", "red"),
    TaskStatus.COMPLETED: ("status_completed", "green"),
    TaskStatus.FAILED: ("status_failed", "red"),
}

_KIND_KEYS = {
    TaskKind.SINGLE: "kind_single",
    TaskKind.PLAYLIST: "kind_playlist",
    TaskKind.PLAYLIST_RANGE: "kind_playlist_range",
    TaskKind.PLAYLIST_ITEMS: "kind_playlist_items",
}


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def render_progress_bar(percent: float, width: int = 20) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = int(round(width * clamped / 100.0))
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower()
    use_unicode = "utf" in encoding
    full_ch, empty_ch = ("█", "░") if use_unicode else ("#", "-")
    return f"[{full_ch * filled}{empty_ch * (width - filled)}]"


def _format_active_line(task: DownloadTask | None) -> str:
    if task is None:
        return t("queue_idle")
    name = task.active_file_name
    if len(name) > 38:
        name = name[:35] + "..."
    item_tag = f" ({task.current_item})" if task.current_item else ""
    bar = render_progress_bar(task.progress_percent, width=18)
    pct = f"{task.progress_percent:5.1f}%"
    if task.stage == "postprocessing":
        detail = t("stage_postprocessing")
    else:
        extras = []
        if task.speed:
            extras.append(task.speed)
        if task.eta:
            extras.append(f"ETA {task.eta}")
        detail = "  ".join(extras)
    suffix = f"  {detail}" if detail else ""
    return f"{name}{item_tag}  {bar} {pct}{suffix}"


def _format_summary_counts(summary: QueueSummary) -> str:
    pending = summary.queued + summary.prefetching
    line = t(
        "queue_summary_counts",
        total=summary.total,
        completed=summary.completed,
        downloading=summary.downloading,
        pending=pending,
        paused=summary.paused,
    )
    if summary.failed > 0:
        line += f" | {t('queue_summary_failed', failed=summary.failed)}"
    return line


def show_main_header(keep_audio: bool, summary: QueueSummary, ytdlp_ver: str) -> None:
    pid = get_active_profile_id()
    meta = read_meta()
    name = meta.get("name", pid)
    desc = meta.get("desc", "")
    output_path = read_output_path()
    proxy = read_proxy()
    browser = read_browser()

    clear_screen()
    print(t("app_description"))
    print("-" * 68)
    print(f"Easy yt-dlp: v{__version__}    yt-dlp: v{ytdlp_ver}")
    print(colored(f"  ◆ {t('current_profile')}: {name}", "cyan"))
    if desc:
        print(f"    {desc}")
    print("-" * 68)
    print(f"  • {t('config_output_path')}: {colored(output_path or 'N/A', 'yellow')}")
    print(f"  • {t('config_proxy')}: {colored(proxy or t('config_none'), 'yellow')}")
    print(f"  • {t('config_browser')}: {colored(browser or t('config_none'), 'yellow')}")
    audio_line = colored(t("keep_audio_on"), "cyan") if keep_audio else t("keep_audio_off")
    print(f"  • {audio_line}")
    print("-" * 68)
    print(colored(f"  {_format_summary_counts(summary)}", "cyan"))
    print(f"  {t('queue_current_file')}: {_format_active_line(summary.active_task)}")
    print("-" * 68)
    print()


def show_sub_header(
    title: str,
    summary: QueueSummary,
    notice: tuple[str, str] | None = None,
) -> None:
    clear_screen()
    print(colored(f"=== {title} ===", "cyan"))
    print(f"  {_format_summary_counts(summary)}")
    print(f"  {t('queue_current_file')}: {_format_active_line(summary.active_task)}")
    print("-" * 68)
    if notice:
        msg, color = notice
        print(colored(f"  >> {msg}", color))
        print("-" * 68)
    print()


def _format_task_detail(task: DownloadTask) -> str:
    if task.status == TaskStatus.DOWNLOADING:
        bar = render_progress_bar(task.progress_percent, width=14)
        if task.stage == "postprocessing":
            return f"{bar} {task.progress_percent:5.1f}%  {t('stage_postprocessing')}"
        parts = [f"{bar} {task.progress_percent:5.1f}%"]
        if task.current_item:
            parts.append(f"[{task.current_item}]")
        if task.speed:
            parts.append(task.speed)
        if task.eta:
            parts.append(f"ETA {task.eta}")
        return "  ".join(parts)
    if task.status == TaskStatus.PAUSED:
        return f"{t('queue_saved_progress', pct=f'{task.progress_percent:.1f}%')}"
    if task.status == TaskStatus.PREFETCHING:
        return t("queue_prefetch_hint")
    if task.status == TaskStatus.COMPLETED:
        return "100.0%"
    if task.status == TaskStatus.FAILED and task.error_message:
        err = task.error_message
        return err[:48] + "..." if len(err) > 51 else err
    return ""


def render_queue_table(tasks: list[DownloadTask]) -> None:
    if not tasks:
        print(colored(f"  {t('queue_empty')}", "yellow"))
        print()
        return
    for pos, task in enumerate(tasks, 1):
        status_key, status_color = _STATUS_META[task.status]
        badge = colored(f"[{t(status_key)}]", status_color)
        kind_label = t(_KIND_KEYS[task.kind])
        audio_mark = " ♪" if task.keep_audio else ""
        print(f"  #{pos:<2d} {badge} {task.display_name}  ({kind_label}{audio_mark})")
        detail = _format_task_detail(task)
        if detail:
            print(f"      {detail}")
    print()


# ── interactive inputs (empty Enter cancels and returns None) ────────────────

def input_url() -> str | None:
    raw = input(t("input_url_or_cancel")).strip()
    if not raw:
        return None
    return raw


def input_playlist_range() -> tuple[int, int] | None:
    while True:
        start_raw = input(t("input_start_index")).strip()
        if not start_raw:
            return None
        end_raw = input(t("input_end_index")).strip()
        if not end_raw:
            return None
        try:
            start = int(start_raw)
            end = int(end_raw)
            if start < 1 or end < 1:
                print(colored(t("id_gte_1", part=f"{start}:{end}"), "red"))
                continue
            if start > end:
                print(colored(t("start_gt_end"), "red"))
                continue
            return start, end
        except ValueError:
            print(colored(t("index_must_number"), "red"))


def _validate_items_spec(s: str) -> set[int] | None:
    if not re.match(r"^\d+(?::\d+)?(?:,\d+(?::\d+)?)*$", s):
        print(colored(t("items_format_error"), "red"))
        return None
    seen: set[int] = set()
    for part in s.split(","):
        if ":" in part:
            a, b = (int(x) for x in part.split(":", 1))
            if a < 1 or b < 1:
                print(colored(t("range_id_gte_1", part=part), "red"))
                return None
            if a >= b:
                print(colored(t("range_start_lt_end", part=part), "red"))
                return None
            for i in range(a, b + 1):
                if i in seen:
                    print(colored(t("duplicate_id", i=i), "red"))
                    return None
                seen.add(i)
        else:
            i = int(part)
            if i < 1:
                print(colored(t("id_gte_1", part=part), "red"))
                return None
            if i in seen:
                print(colored(t("duplicate_id", i=i), "red"))
                return None
            seen.add(i)
    return seen


def input_playlist_items() -> str | None:
    while True:
        raw = input(t("input_items")).strip()
        if not raw:
            return None
        s = raw.replace("，", ",").replace("：", ":")
        seen = _validate_items_spec(s)
        if seen is not None:
            ids_str = ",".join(str(i) for i in sorted(seen))
            print(colored(t("items_valid", ids=ids_str), "green"))
            return s


def input_directory() -> str | None:
    while True:
        path = input(t("input_path")).strip()
        if not path:
            return None
        p = Path(path).expanduser()
        if p.is_file():
            print(colored(t("path_is_file"), "red"))
            continue
        if not p.exists():
            try:
                p.mkdir(parents=True)
                print(colored(t("dir_created", path=p), "green"))
            except Exception as e:
                print(colored(t("dir_create_failed", error=e), "red"))
                continue
        else:
            print(colored(t("dir_confirmed", path=p), "green"))
        return str(p)


def switch_profile() -> tuple[str, str] | None:
    profiles = list_profiles()
    if not profiles:
        return (t("no_profiles"), "red")
    active = get_active_profile_id()
    print(f"\n{t('available_profiles')}：")
    for i, p in enumerate(profiles, 1):
        marker = colored("●", "cyan") if p["id"] == active else " "
        print(f"  {marker} [{i}] {p['name']}")
        if p["desc"]:
            print(f"         {p['desc']}")
    choice = input(f"\n{t('input_profile_number')}: ").strip()
    if not choice:
        return None
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(profiles):
            new_id = profiles[idx]["id"]
            set_active_profile_id(new_id)
            meta = read_meta(new_id)
            return (t("profile_switched", name=meta.get("name", new_id)), "cyan")
        return (t("number_out_of_range"), "red")
    except ValueError:
        return (t("invalid_input"), "red")
