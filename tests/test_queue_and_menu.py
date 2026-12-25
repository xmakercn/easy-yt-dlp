"""Unit tests for download queue, pre-download title recognition, and two-level menu."""
import io
import queue
import sys
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from easy_ytdlp import downloader, menu, menu_views
from easy_ytdlp.i18n import load_language, t
from easy_ytdlp.i18n_en_US import translations as EN
from easy_ytdlp.i18n_zh_CN import translations as ZH
from easy_ytdlp.queue_manager import DownloadQueueManager
from easy_ytdlp.queue_models import TaskKind, TaskStatus, parse_ytdlp_line
from easy_ytdlp.updater import MODULE_FILES


class _FakeStdout:
    def __init__(self, line_queue: "queue.Queue[str | None]") -> None:
        self._q = line_queue

    def __iter__(self):
        while True:
            item = self._q.get()
            if item is None:
                break
            yield item


class FakeProc:
    """Controllable fake subprocess.Popen for queue tests."""

    _pid_counter = 1000
    _pid_lock = threading.Lock()

    def __init__(self, cmd: list[str]) -> None:
        with FakeProc._pid_lock:
            FakeProc._pid_counter += 1
            self.pid = FakeProc._pid_counter
        self.cmd = cmd
        self._lines: "queue.Queue[str | None]" = queue.Queue()
        self.stdout = _FakeStdout(self._lines)
        self._rc: int | None = None
        self._done = threading.Event()
        self.terminated = False

    def emit(self, line: str) -> None:
        self._lines.put(line + "\n")

    def finish(self, returncode: int = 0) -> None:
        if self._rc is None:
            self._rc = returncode
        self._lines.put(None)
        self._done.set()

    def terminate_now(self) -> None:
        self.terminated = True
        self.finish(returncode=-9)

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout=timeout):
            raise TimeoutError("FakeProc.wait timed out")
        return 0 if self._rc is None else self._rc


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class TestParserAndCommands(unittest.TestCase):
    def test_parse_custom_progress_and_ansi(self) -> None:
        line = "\x1b[32m__EASY_PROG__| 42.5%|2.30MiB/s|00:12|My Video Title\x1b[0m"
        parsed = parse_ytdlp_line(line)
        self.assertEqual(parsed["percent"], 42.5)
        self.assertEqual(parsed["speed"], "2.30MiB/s")
        self.assertEqual(parsed["eta"], "00:12")
        self.assertEqual(parsed["title"], "My Video Title")
        self.assertEqual(parsed["stage"], "downloading")

    def test_parse_custom_progress_ignores_na(self) -> None:
        parsed = parse_ytdlp_line("__EASY_PROG__|10.0%|NA|Unknown|N/A")
        self.assertEqual(parsed["percent"], 10.0)
        self.assertNotIn("speed", parsed)
        self.assertNotIn("eta", parsed)
        self.assertNotIn("title", parsed)

    def test_parse_postprocess(self) -> None:
        parsed = parse_ytdlp_line("__EASY_POST__|finished|Cool Clip")
        self.assertEqual(parsed["stage"], "postprocessing")
        self.assertEqual(parsed["percent"], 100.0)
        self.assertEqual(parsed["title"], "Cool Clip")

    def test_parse_fallback_standard_progress(self) -> None:
        parsed = parse_ytdlp_line("[download]  75.3% of  12.0MiB at  1.50MiB/s ETA 00:05")
        self.assertEqual(parsed["percent"], 75.3)
        self.assertEqual(parsed["speed"], "1.50MiB/s")
        self.assertEqual(parsed["eta"], "00:05")

    def test_parse_playlist_item_and_title(self) -> None:
        self.assertEqual(
            parse_ytdlp_line("[download] Downloading item 2 of 5"),
            {"current_item": "2/5"},
        )
        self.assertEqual(
            parse_ytdlp_line("[download] Downloading video 3 of 10"),
            {"current_item": "3/10"},
        )
        self.assertEqual(
            parse_ytdlp_line("[download] Downloading playlist: Python Course"),
            {"playlist_title": "Python Course"},
        )

    def test_parse_destination_strips_format_suffix(self) -> None:
        parsed = parse_ytdlp_line("[download] Destination: D:/Videos/Lesson One.f137.mp4")
        self.assertEqual(parsed["title"], "Lesson One")

    def test_parse_already_downloaded_and_error(self) -> None:
        already = parse_ytdlp_line("[download] D:/Videos/Demo.mp4 has already been downloaded")
        self.assertTrue(already["already_downloaded"])
        self.assertEqual(already["percent"], 100.0)
        self.assertEqual(already["title"], "Demo")
        self.assertEqual(
            parse_ytdlp_line("ERROR: Video unavailable"),
            {"error": "Video unavailable"},
        )

    def test_build_commands_for_all_kinds(self) -> None:
        with patch.object(downloader, "get_ytdlp_cmd", return_value="yt-dlp"):
            c_single = downloader.build_download_cmd(
                "https://example.com/1", "single", keep_audio=True, output_root="D:/Out/"
            )
            self.assertIn("--progress-template", c_single)
            self.assertNotIn("-O", c_single)
            self.assertIn("--extract-audio", c_single)
            self.assertIn("D:/Out/%(title)s.%(ext)s", c_single)

            c_pl = downloader.build_download_cmd(
                "https://example.com/pl", "playlist", output_root="D:/Out"
            )
            self.assertIn("--yes-playlist", c_pl)
            self.assertIn("D:/Out/%(playlist_title)s/%(title)s.%(ext)s", c_pl)

            c_range = downloader.build_download_cmd(
                "https://example.com/pl", "playlist_range", start=2, end=5, output_root=""
            )
            idx = c_range.index("--playlist-items")
            self.assertEqual(c_range[idx + 1], "2:5")

            c_items = downloader.build_download_cmd(
                "https://example.com/pl", "playlist_items", items="1,3:5", output_root=""
            )
            idx = c_items.index("--playlist-items")
            self.assertEqual(c_items[idx + 1], "1,3:5")

            p_single = downloader.build_prefetch_cmd("https://example.com/1", "single")
            self.assertIn("--skip-download", p_single)
            self.assertIn("--no-playlist", p_single)
            self.assertIn("-O", p_single)

            p_pl = downloader.build_prefetch_cmd("https://example.com/pl", "playlist")
            self.assertIn("--flat-playlist", p_pl)
            self.assertIn("%(playlist_title,title)s", p_pl)


class TestDownloadQueueManager(unittest.TestCase):
    def setUp(self) -> None:
        load_language("zh_CN")
        self.spawned: list[FakeProc] = []
        self.lock = threading.Lock()

        def fake_popen(cmd: list[str]) -> FakeProc:
            proc = FakeProc(cmd)
            with self.lock:
                self.spawned.append(proc)
            return proc

        def fake_terminate(proc: FakeProc | None) -> None:
            if proc is not None:
                proc.terminate_now()

        self.manager = DownloadQueueManager(
            popen_fn=fake_popen,
            terminate_fn=fake_terminate,
            download_cmd_builder=lambda url, kind, **kw: ["DL", kind, url],
            prefetch_cmd_builder=lambda url, kind, **kw: ["PRE", kind, url],
            prefetch_timeout=5.0,
        )

    def tearDown(self) -> None:
        self.manager.shutdown()

    def _find_proc(self, prefix: str, url: str, skip: int = 0) -> FakeProc | None:
        with self.lock:
            matches = [p for p in self.spawned if p.cmd[0] == prefix and p.cmd[2] == url]
        return matches[skip] if len(matches) > skip else None

    def test_head_downloads_and_non_head_prefetches_then_waits(self) -> None:
        t1 = self.manager.enqueue("https://u/1", TaskKind.SINGLE)
        self.assertEqual(t1.status, TaskStatus.QUEUED)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/1") is not None))
        p1 = self._find_proc("DL", "https://u/1")
        assert p1 is not None
        p1.emit("__EASY_PROG__|50.0%|2MiB/s|00:10|First Video")
        self.assertTrue(_wait_until(lambda: self.manager.get_summary().active_task is not None
                                    and self.manager.get_summary().active_task.progress_percent == 50.0))

        t2 = self.manager.enqueue("https://u/2", TaskKind.SINGLE)
        self.assertEqual(t2.status, TaskStatus.PREFETCHING)
        self.assertTrue(_wait_until(lambda: self._find_proc("PRE", "https://u/2") is not None))
        pre2 = self._find_proc("PRE", "https://u/2")
        assert pre2 is not None
        pre2.emit("Second Video Title")
        pre2.finish(0)

        self.assertTrue(_wait_until(lambda: self.manager.list_tasks()[1].status == TaskStatus.QUEUED))
        self.assertEqual(self.manager.list_tasks()[1].title, "Second Video Title")
        # Must NOT have started downloading task 2 while task 1 is still active
        self.assertIsNone(self._find_proc("DL", "https://u/2"))

        summary = self.manager.get_summary()
        self.assertEqual(summary.total, 2)
        self.assertEqual(summary.completed, 0)
        self.assertEqual(summary.downloading, 1)
        self.assertEqual(summary.queued, 1)

        p1.finish(0)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/2") is not None))
        self.assertEqual(self.manager.get_summary().completed, 1)
        p2 = self._find_proc("DL", "https://u/2")
        assert p2 is not None
        p2.finish(0)
        self.assertTrue(_wait_until(lambda: self.manager.get_summary().completed == 2))

    def test_reorder_move_to_head_preempts_active_preserving_progress(self) -> None:
        self.manager.enqueue("https://u/a", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/a") is not None))
        pa = self._find_proc("DL", "https://u/a")
        assert pa is not None
        pa.emit("__EASY_PROG__|35.0%|1MiB/s|00:20|Video A")
        self.assertTrue(_wait_until(lambda: self.manager.list_tasks()[0].progress_percent == 35.0))

        self.manager.enqueue("https://u/b", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("PRE", "https://u/b") is not None))
        preb = self._find_proc("PRE", "https://u/b")
        assert preb is not None
        preb.emit("Video B")
        preb.finish(0)
        self.assertTrue(_wait_until(lambda: self.manager.list_tasks()[1].status == TaskStatus.QUEUED))

        ok, _ = self.manager.move_task(2, 1)
        self.assertTrue(ok)
        self.assertTrue(pa.terminated)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/b") is not None))
        tasks = self.manager.list_tasks()
        self.assertEqual(tasks[0].url, "https://u/b")
        self.assertEqual(tasks[1].url, "https://u/a")
        self.assertEqual(tasks[1].status, TaskStatus.QUEUED)
        self.assertEqual(tasks[1].progress_percent, 35.0)

    def test_pause_resume_stop_delete_and_clear_completed(self) -> None:
        self.manager.enqueue("https://u/1", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/1") is not None))
        p1 = self._find_proc("DL", "https://u/1")
        assert p1 is not None
        p1.emit("__EASY_PROG__|40.0%|1MiB/s|00:10|One")
        self.assertTrue(_wait_until(lambda: self.manager.list_tasks()[0].progress_percent == 40.0))

        # Pause active task preserves progress
        ok, _ = self.manager.pause_task(1)
        self.assertTrue(ok)
        self.assertTrue(p1.terminated)
        self.assertEqual(self.manager.list_tasks()[0].status, TaskStatus.PAUSED)
        self.assertEqual(self.manager.list_tasks()[0].progress_percent, 40.0)

        # Resume restarts download
        ok, _ = self.manager.resume_task(1)
        self.assertTrue(ok)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/1", skip=1) is not None))
        p1_retry = self._find_proc("DL", "https://u/1", skip=1)
        assert p1_retry is not None

        # Stop resets progress
        ok, _ = self.manager.stop_task(1)
        self.assertTrue(ok)
        self.assertTrue(p1_retry.terminated)
        self.assertEqual(self.manager.list_tasks()[0].status, TaskStatus.STOPPED)
        self.assertEqual(self.manager.list_tasks()[0].progress_percent, 0.0)

        # Resume stopped -> complete -> enqueue second -> pause_all / resume_all / delete / clear
        self.manager.resume_task(1)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/1", skip=2) is not None))
        p1_done = self._find_proc("DL", "https://u/1", skip=2)
        assert p1_done is not None
        p1_done.finish(0)
        self.assertTrue(_wait_until(lambda: self.manager.list_tasks()[0].status == TaskStatus.COMPLETED))

        self.manager.enqueue("https://u/2", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/2") is not None))
        self.assertEqual(self.manager.pause_all(), 1)
        self.assertEqual(self.manager.resume_all(), 1)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/2", skip=1) is not None))
        ok, _ = self.manager.delete_task(2)
        self.assertTrue(ok)
        self.assertEqual(len(self.manager.list_tasks()), 1)
        self.assertEqual(self.manager.clear_completed(), 1)
        self.assertEqual(len(self.manager.list_tasks()), 0)

    def test_pause_and_delete_prefetching_task(self) -> None:
        self.manager.enqueue("https://u/head", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/head") is not None))

        self.manager.enqueue("https://u/pre1", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("PRE", "https://u/pre1") is not None))
        pre1 = self._find_proc("PRE", "https://u/pre1")
        assert pre1 is not None

        ok, _ = self.manager.pause_task(2)
        self.assertTrue(ok)
        self.assertTrue(pre1.terminated)
        self.assertEqual(self.manager.list_tasks()[1].status, TaskStatus.PAUSED)
        self.assertIsNone(self._find_proc("DL", "https://u/pre1"))

        self.manager.enqueue("https://u/pre2", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("PRE", "https://u/pre2") is not None))
        pre2 = self._find_proc("PRE", "https://u/pre2")
        assert pre2 is not None

        ok, _ = self.manager.delete_task(3)
        self.assertTrue(ok)
        self.assertTrue(pre2.terminated)
        self.assertEqual(len(self.manager.list_tasks()), 2)
        self.assertIsNone(self._find_proc("DL", "https://u/pre2"))

    def test_shutdown_terminates_active_and_prefetch_processes(self) -> None:
        self.manager.enqueue("https://u/1", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("DL", "https://u/1") is not None))
        self.manager.enqueue("https://u/2", TaskKind.SINGLE)
        self.assertTrue(_wait_until(lambda: self._find_proc("PRE", "https://u/2") is not None))
        p1 = self._find_proc("DL", "https://u/1")
        pre2 = self._find_proc("PRE", "https://u/2")
        assert p1 is not None and pre2 is not None
        self.manager.shutdown()
        self.assertTrue(p1.terminated)
        self.assertTrue(pre2.terminated)


class TestI18nUpdaterAndMenu(unittest.TestCase):
    def test_i18n_key_parity_and_updater_modules(self) -> None:
        self.assertEqual(set(ZH.keys()), set(EN.keys()))
        for mod in ("live_display.py", "menu_views.py", "queue_manager.py", "queue_models.py", "queue_runner.py"):
            self.assertIn(mod, MODULE_FILES)

    def test_two_level_menu_navigation_and_queue_banner(self) -> None:
        load_language("zh_CN")
        spawned: list[FakeProc] = []

        def fake_popen(cmd: list[str]) -> FakeProc:
            proc = FakeProc(cmd)
            spawned.append(proc)
            return proc

        mgr = DownloadQueueManager(
            popen_fn=fake_popen,
            terminate_fn=lambda p: p.terminate_now() if p else None,
            download_cmd_builder=lambda url, kind, **kw: ["DL", kind, url],
            prefetch_cmd_builder=lambda url, kind, **kw: ["PRE", kind, url],
        )
        # Scripted inputs:
        # 1 -> Download submenu -> 1 (single) -> url -> 0 (back)
        # 3 -> Queue submenu -> 0 (back)
        # 2 -> Settings submenu -> 1 (toggle audio) -> 0 (back)
        # 4 -> Exit -> y (confirm unfinished)
        inputs = [
            "1", "1", "https://example.com/v1", "0",
            "3", "0",
            "2", "1", "0",
            "4", "y",
        ]
        input_idx = 0

        def next_input(_prompt: str = "") -> str:
            nonlocal input_idx
            if input_idx == 3:
                _wait_until(lambda: mgr.get_summary().downloading == 1)
            val = inputs[input_idx]
            input_idx += 1
            return val

        buf = io.StringIO()
        try:
            with (
                patch("builtins.input", side_effect=next_input),
                patch.object(menu_views, "clear_screen"),
                patch.object(menu, "_ytdlp_version", return_value="2026.12.06"),
                patch.object(menu, "get_active_profile_id", return_value="default"),
                patch.object(menu, "read_output_path", return_value="D:/Videos"),
                patch.object(menu_views, "get_active_profile_id", return_value="default"),
                patch.object(menu_views, "read_meta", return_value={"name": "Default", "desc": ""}),
                patch.object(menu_views, "read_output_path", return_value="D:/Videos"),
                patch.object(menu_views, "read_proxy", return_value=""),
                patch.object(menu_views, "read_browser", return_value=""),
                redirect_stdout(buf),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    menu.run_menu(queue_manager=mgr)
                self.assertEqual(ctx.exception.code, 0)
        finally:
            mgr.shutdown()

        out = buf.getvalue()
        self.assertIn(f"[1] {t('menu_main_1')}", out)
        self.assertIn(f"[2] {t('menu_main_2')}", out)
        self.assertIn(f"[3] {t('menu_main_3')}", out)
        self.assertIn(f"[4] {t('menu_main_4')}", out)
        self.assertIn(t("download_menu_title"), out)
        self.assertIn(t("settings_menu_title"), out)
        self.assertIn(t("queue_menu_title"), out)
        self.assertIn(t("queue_summary_counts", total=1, completed=0, downloading=1, pending=0, paused=0), out)

    def test_queue_menu_actions_via_submenu(self) -> None:
        load_language("zh_CN")
        spawned: list[FakeProc] = []

        def fake_popen(cmd: list[str]) -> FakeProc:
            proc = FakeProc(cmd)
            spawned.append(proc)
            return proc

        mgr = DownloadQueueManager(
            popen_fn=fake_popen,
            terminate_fn=lambda p: p.terminate_now() if p else None,
            download_cmd_builder=lambda url, kind, **kw: ["DL", kind, url],
            prefetch_cmd_builder=lambda url, kind, **kw: ["PRE", kind, url],
        )
        try:
            mgr.enqueue("https://example.com/1", TaskKind.SINGLE)
            mgr.enqueue("https://example.com/2", TaskKind.SINGLE)
            self.assertTrue(_wait_until(lambda: any(p.cmd[0] == "DL" and p.cmd[2] == "https://example.com/1" for p in spawned)))
            self.assertTrue(_wait_until(lambda: any(p.cmd[0] == "PRE" and p.cmd[2] == "https://example.com/2" for p in spawned)))
            pre2 = next(p for p in spawned if p.cmd[0] == "PRE" and p.cmd[2] == "https://example.com/2")
            pre2.emit("Second Title")
            pre2.finish(0)
            self.assertTrue(_wait_until(lambda: mgr.list_tasks()[1].status == TaskStatus.QUEUED))

            # Queue submenu:
            # 1 -> reorder 2 to 1 (preempts task 1)
            # 2 -> pause 1 (pauses task 2)
            # 3 -> resume 1 (resumes task 2)
            # 4 -> stop 2 (stops task 1)
            # 5 -> delete 2 (deletes task 1)
            # 0 -> back
            inputs = iter([
                "1", "2", "1",
                "2", "1",
                "3", "1",
                "4", "2",
                "5", "2",
                "0",
            ])
            buf = io.StringIO()
            with (
                patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                patch.object(menu_views, "clear_screen"),
                redirect_stdout(buf),
            ):
                menu._run_queue_menu(mgr)

            remaining = mgr.list_tasks()
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0].url, "https://example.com/2")
            self.assertEqual(remaining[0].title, "Second Title")
        finally:
            mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
