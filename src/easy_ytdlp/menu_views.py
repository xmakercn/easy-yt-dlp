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
from .live_display import (
    display_width,
    get_terminal_size,
    truncate_display,
    visual_row_count,
)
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


def format_summary_banner(summary: QueueSummary, cols: int, colorize: bool = True) -> str:
    """Format single-row queue summary clamped to terminal width."""
    max_cols = max(20, cols - 1)
    plain = truncate_display(f"  {_format_summary_counts(summary)}", max_cols)
    return colored(plain, "cyan") if colorize else plain


def format_active_banner(summary: QueueSummary, cols: int) -> str:
    """Format single-row active file progress line clamped to terminal width."""
    max_cols = max(20, cols - 1)
    plain = f"  {t('queue_current_file')}: {_format_active_line(summary.active_task)}"
    return truncate_display(plain, max_cols)


def _print_row(line: str, row: int, cols: int) -> int:
    print(line)
    return row + visual_row_count(line, cols)


def show_main_header(keep_audio: bool, summary: QueueSummary, ytdlp_ver: str) -> dict:
    pid = get_active_profile_id()
    meta = read_meta()
    name = meta.get("name", pid)
    desc = meta.get("desc", "")
    output_path = read_output_path()
    proxy = read_proxy()
    browser = read_browser()
    cols, _ = get_terminal_size()

    clear_screen()
    row = 1
    row = _print_row(t("app_description"), row, cols)
    row = _print_row("-" * 68, row, cols)
    row = _print_row(f"Easy yt-dlp: v{__version__}    yt-dlp: v{ytdlp_ver}", row, cols)
    row = _print_row(colored(f"  ◆ {t('current_profile')}: {name}", "cyan"), row, cols)
    if desc:
        row = _print_row(f"    {desc}", row, cols)
    row = _print_row("-" * 68, row, cols)
    row = _print_row(f"  • {t('config_output_path')}: {colored(output_path or 'N/A', 'yellow')}", row, cols)
    row = _print_row(f"  • {t('config_proxy')}: {colored(proxy or t('config_none'), 'yellow')}", row, cols)
    row = _print_row(f"  • {t('config_browser')}: {colored(browser or t('config_none'), 'yellow')}", row, cols)
    audio_line = colored(t("keep_audio_on"), "cyan") if keep_audio else t("keep_audio_off")
    row = _print_row(f"  • {audio_line}", row, cols)
    row = _print_row("-" * 68, row, cols)
    summary_row = row
    row = _print_row(format_summary_banner(summary, cols, colorize=True), row, cols)
    active_row = row
    row = _print_row(format_active_banner(summary, cols), row, cols)
    row = _print_row("-" * 68, row, cols)
    row = _print_row("", row, cols)
    return {"summary_row": summary_row, "active_row": active_row, "end_row": row}


def show_sub_header(
    title: str,
    summary: QueueSummary,
    notice: tuple[str, str] | None = None,
) -> dict:
    cols, _ = get_terminal_size()
    clear_screen()
    row = 1
    row = _print_row(colored(f"=== {title} ===", "cyan"), row, cols)
    summary_row = row
    row = _print_row(format_summary_banner(summary, cols, colorize=False), row, cols)
    active_row = row
    row = _print_row(format_active_banner(summary, cols), row, cols)
    row = _print_row("-" * 68, row, cols)
    if notice:
        msg, color = notice
        row = _print_row(colored(f"  >> {msg}", color), row, cols)
        row = _print_row("-" * 68, row, cols)
    row = _print_row("", row, cols)
    return {"summary_row": summary_row, "active_row": active_row, "end_row": row}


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


def format_queue_task_lines(pos: int, task: DownloadTask, cols: int) -> tuple[str, str]:
    """Return fixed 2-row rendering for one queue task clamped to terminal width."""
    max_cols = max(20, cols - 1)
    status_key, status_color = _STATUS_META[task.status]
    status_text = f"[{t(status_key)}]"
    prefix = f"  #{pos:<2d} {status_text} "
    kind_label = t(_KIND_KEYS[task.kind])
    audio_mark = " ♪" if task.keep_audio else ""
    suffix = f"  ({kind_label}{audio_mark})"
    name_budget = max(8, max_cols - display_width(prefix) - display_width(suffix))
    short_name = truncate_display(task.display_name, name_budget)
    line1 = f"  #{pos:<2d} {colored(status_text, status_color)} {short_name}{suffix}"
    detail = _format_task_detail(task)
    line2 = truncate_display(f"      {detail}", max_cols) if detail else ""
    return line1, line2


def render_queue_table(tasks: list[DownloadTask], start_row: int = 1) -> dict:
    cols, _ = get_terminal_size()
    row = start_row
    if not tasks:
        row = _print_row(colored(f"  {t('queue_empty')}", "yellow"), row, cols)
        row = _print_row("", row, cols)
        return {"task_slots": [], "end_row": row}
    task_slots: list[tuple[int, int, int, int]] = []
    for pos, task in enumerate(tasks, 1):
        line1, line2 = format_queue_task_lines(pos, task, cols)
        row1 = row
        row = _print_row(line1, row, cols)
        row2 = row
        row = _print_row(line2, row, cols)
        task_slots.append((pos, task.id, row1, row2))
    row = _print_row("", row, cols)
    return {"task_slots": task_slots, "end_row": row}


def make_header_live_rows(get_summary, layout: dict, colorize_summary: bool):
    """Build callback returning live summary and active-file banner rows."""
    def _build(cols: int) -> list[tuple[int, str]]:
        summary = get_summary()
        return [
            (layout["summary_row"], format_summary_banner(summary, cols, colorize=colorize_summary)),
            (layout["active_row"], format_active_banner(summary, cols)),
        ]
    return _build


def make_queue_live_rows(get_summary, list_tasks, header_layout: dict, table_layout: dict):
    """Build callback returning live banner and fixed-slot queue table rows."""
    slots = table_layout["task_slots"]

    def _build(cols: int) -> list[tuple[int, str]]:
        summary = get_summary()
        rows = [
            (header_layout["summary_row"], format_summary_banner(summary, cols, colorize=False)),
            (header_layout["active_row"], format_active_banner(summary, cols)),
        ]
        if not slots:
            return rows
        by_id = {task.id: task for task in list_tasks()}
        for pos, task_id, row1, row2 in slots:
            task = by_id.get(task_id)
            if task is None:
                rows.extend(((row1, ""), (row2, "")))
            else:
                line1, line2 = format_queue_task_lines(pos, task, cols)
                rows.extend(((row1, line1), (row2, line2)))
        return rows
    return _build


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
