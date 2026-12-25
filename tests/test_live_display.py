"""Unit tests for ANSI live in-place progress display and terminal width helpers."""
import io
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from easy_ytdlp import live_display, menu_views
from easy_ytdlp.i18n import load_language
from easy_ytdlp.queue_models import DownloadTask, QueueSummary, TaskKind, TaskStatus


class TestLiveDisplayHelpers(unittest.TestCase):
    def test_display_width_and_ansi_stripping(self) -> None:
        self.assertEqual(live_display.display_width("abc"), 3)
        self.assertEqual(live_display.display_width("中文"), 4)
        self.assertEqual(live_display.display_width("\x1b[36m中文ab\x1b[0m"), 6)

    def test_truncate_display_ascii_and_cjk(self) -> None:
        self.assertEqual(live_display.truncate_display("hello", 10), "hello")
        self.assertEqual(live_display.truncate_display("abcdefghij", 7), "abcd...")
        truncated = live_display.truncate_display("非常长的中文视频标题测试", 12)
        self.assertTrue(truncated.endswith("..."))
        self.assertLessEqual(live_display.display_width(truncated), 12)

    def test_visual_row_count(self) -> None:
        self.assertEqual(live_display.visual_row_count("", 80), 1)
        self.assertEqual(live_display.visual_row_count("a" * 80, 80), 1)
        self.assertEqual(live_display.visual_row_count("a" * 81, 80), 2)
        self.assertEqual(live_display.visual_row_count("中" * 5, 6), 2)


class TestLiveRegionUpdater(unittest.TestCase):
    def test_no_output_when_unchanged_and_atomic_ansi_on_change(self) -> None:
        buf = io.StringIO()
        state = {"line": "Progress: 25.0%"}

        def get_rows(_cols: int) -> list[tuple[int, str]]:
            return [(5, state["line"])]

        with patch.object(live_display, "get_terminal_size", return_value=(80, 24)):
            with live_display.LiveRegionUpdater(
                get_rows=get_rows,
                total_lines=20,
                interval=0.03,
                stream=buf,
                force_tty=True,
            ):
                time.sleep(0.08)
                self.assertEqual(buf.getvalue(), "")
                state["line"] = "Progress: 75.0%"
                time.sleep(0.08)

        out = buf.getvalue()
        self.assertIn("\033[?25l\0337", out)
        self.assertIn("\033[5;1H\033[2KProgress: 75.0%", out)
        self.assertIn("\0338\033[?25h", out)

    def test_scroll_offset_applied_when_total_lines_exceed_height(self) -> None:
        buf = io.StringIO()
        state = {"text": "old"}

        def get_rows(_cols: int) -> list[tuple[int, str]]:
            return [(2, "scrolled-off"), (10, state["text"])]

        with patch.object(live_display, "get_terminal_size", return_value=(80, 10)):
            with live_display.LiveRegionUpdater(
                get_rows=get_rows,
                total_lines=15,
                interval=0.03,
                stream=buf,
                force_tty=True,
            ):
                state["text"] = "new"
                time.sleep(0.08)

        out = buf.getvalue()
        # scroll = 15 - 10 = 5, so row 10 maps to visual row 5; row 2 is skipped
        self.assertIn("\033[5;1H\033[2Knew", out)
        self.assertNotIn("scrolled-off", out)

    def test_noop_on_non_tty_stream(self) -> None:
        buf = io.StringIO()
        state = {"text": "initial"}

        with live_display.LiveRegionUpdater(
            get_rows=lambda _cols: [(1, state["text"])],
            total_lines=5,
            interval=0.02,
            stream=buf,
            force_tty=False,
        ):
            state["text"] = "changed"
            time.sleep(0.06)

        self.assertEqual(buf.getvalue(), "")


class TestNarrowBannerClamping(unittest.TestCase):
    def test_banners_and_queue_lines_fit_narrow_terminal(self) -> None:
        load_language("zh_CN")
        task = DownloadTask(
            id=1,
            url="https://example.com/very-long-url",
            kind=TaskKind.PLAYLIST,
            keep_audio=True,
            title="这是一个非常非常长的中文播放列表标题用于测试窄终端单行截断效果",
            current_file_title="这是正在下载的非常长的中文子视频文件名测试",
            status=TaskStatus.DOWNLOADING,
            progress_percent=66.6,
            speed="3.45MiB/s",
            eta="01:23",
            current_item="2/10",
        )
        summary = QueueSummary(
            total=5,
            completed=1,
            downloading=1,
            prefetching=1,
            queued=1,
            paused=1,
            stopped=0,
            failed=1,
            active_task=task,
        )
        cols = 60
        sum_line = menu_views.format_summary_banner(summary, cols, colorize=True)
        act_line = menu_views.format_active_banner(summary, cols)
        line1, line2 = menu_views.format_queue_task_lines(1, task, cols)
        for rendered in (sum_line, act_line, line1, line2):
            self.assertLessEqual(live_display.display_width(rendered), cols - 1)


if __name__ == "__main__":
    unittest.main()
