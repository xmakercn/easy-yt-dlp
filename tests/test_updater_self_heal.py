"""Unit tests for updater dynamic remote manifest and missing-module self-healing."""
import ast
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from easy_ytdlp import updater
from easy_ytdlp.i18n import load_language

LEGACY_V103_FILES = [
    "__init__.py",
    "__main__.py",
    "config.py",
    "downloader.py",
    "i18n.py",
    "i18n_en_US.py",
    "i18n_zh_CN.py",
    "menu.py",
    "platform_utils.py",
    "updater.py",
]


class _FakeResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self.status = status

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args) -> bool:
        return False


class _FakeOpener:
    def __init__(self, files: dict[str, bytes], fail_on: set[str] | None = None) -> None:
        self._files = files
        self._fail_on = fail_on or set()
        self.requested: list[str] = []

    def open(self, req, timeout: int = 15) -> _FakeResponse:
        fname = req.full_url.rsplit("/", 1)[-1]
        self.requested.append(fname)
        if fname in self._fail_on:
            raise OSError(f"Simulated network error for {fname}")
        if fname not in self._files:
            raise FileNotFoundError(fname)
        return _FakeResponse(self._files[fname], status=200)


class TestUpdaterSelfHeal(unittest.TestCase):
    def setUp(self) -> None:
        load_language("zh_CN")

    def test_extract_remote_module_files_valid_and_sanitized(self) -> None:
        src = (
            'MODULE_FILES = [\n'
            '    "__init__.py",\n'
            '    "../evil.py",\n'
            '    "sub/bad.py",\n'
            '    "future_mod.py",\n'
            ']\n'
        ).encode("utf-8")
        self.assertEqual(
            updater._extract_remote_module_files(src),
            ["__init__.py", "future_mod.py"],
        )

    def test_extract_remote_module_files_fallback_on_invalid_syntax(self) -> None:
        self.assertEqual(
            updater._extract_remote_module_files(b"def broken(:\n"),
            list(updater.MODULE_FILES),
        )

    def test_update_self_uses_remote_manifest_for_new_modules(self) -> None:
        remote_updater = (
            'MODULE_FILES = ["__init__.py", "future_module.py", "updater.py"]\n'
        ).encode("utf-8")
        fake_files = {
            "updater.py": remote_updater,
            "__init__.py": b'__version__ = "1.2.0"\n',
            "future_module.py": b"VALUE = 42\n",
        }
        opener = _FakeOpener(fake_files)
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = Path(tmp)
            ok = updater.update_self(pkg_dir=pkg_dir, opener=opener)
            self.assertTrue(ok)
            self.assertEqual(opener.requested[0], "updater.py")
            self.assertTrue((pkg_dir / "future_module.py").is_file())
            self.assertEqual((pkg_dir / "future_module.py").read_bytes(), b"VALUE = 42\n")
            self.assertIn('1.2.0', (pkg_dir / "__init__.py").read_text(encoding="utf-8"))

    def test_ensure_modules_complete_repairs_v103_partial_upgrade(self) -> None:
        expected_missing = [
            "menu_views.py",
            "queue_manager.py",
            "queue_models.py",
            "queue_runner.py",
        ]
        remote_files = {name: f"# {name}\n".encode("utf-8") for name in expected_missing}
        opener = _FakeOpener(remote_files)
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = Path(tmp)
            for fname in LEGACY_V103_FILES:
                (pkg_dir / fname).write_text(f"# legacy {fname}\n", encoding="utf-8")

            self.assertEqual(sorted(updater.get_missing_modules(pkg_dir)), sorted(expected_missing))
            ok = updater.ensure_modules_complete(pkg_dir=pkg_dir, opener=opener)
            self.assertTrue(ok)
            self.assertEqual(sorted(opener.requested), sorted(expected_missing))
            self.assertEqual(updater.get_missing_modules(pkg_dir), [])

    def test_ensure_modules_complete_network_failure_returns_false(self) -> None:
        opener = _FakeOpener({}, fail_on={"menu_views.py"})
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = Path(tmp)
            for fname in LEGACY_V103_FILES:
                (pkg_dir / fname).write_text(f"# legacy {fname}\n", encoding="utf-8")
            self.assertFalse(updater.ensure_modules_complete(pkg_dir=pkg_dir, opener=opener))

    def test_main_does_not_import_menu_at_top_level(self) -> None:
        main_path = Path(__file__).resolve().parent.parent / "src" / "easy_ytdlp" / "__main__.py"
        tree = ast.parse(main_path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module == "menu":
                self.fail("__main__.py must not import .menu at module top level")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.endswith("menu"):
                        self.fail("__main__.py must not import menu at module top level")


if __name__ == "__main__":
    unittest.main()
