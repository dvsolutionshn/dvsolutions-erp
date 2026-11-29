"""Template-only overlay tests; temporary synthetic files, no service or database."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from deploy import app_calendar_overlay as overlay


class CalendarOverlayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="app-calendar-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = {name: b"old template\n" for name in overlay.FILES}
        self.target = {name: ("reviewed template " + name + "\n").encode() for name in overlay.RUNTIME_FILES}
        updates = [
            patch.dict(overlay.TARGET_HASHES, {name: overlay.digest(data) for name, data in self.target.items()}, clear=True),
            patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name: (self.base if commit == overlay.BASE_COMMIT else self.target)[name]),
        ]
        for update in updates:
            update.start()
            self.addCleanup(update.stop)
        self.active = self.make_release("active")

    def make_release(self, name):
        root = self.root / name
        for relative, data in self.base.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (root / "keep.py").write_bytes(b"unrelated active release\n")
        return root

    def snapshot(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def test_build_is_read_only_and_exactly_four_templates(self):
        before = self.snapshot(self.active)
        self.assertEqual(overlay.build_overlay(self.active, self.root), self.target)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertTrue(all(name.endswith(".html") for name in overlay.RUNTIME_FILES))

    def test_apply_to_copy_preserves_original_and_unrelated_code_and_repeats(self):
        before = self.snapshot(self.active)
        copy = self.make_release("copy")
        overlay.apply_overlay(copy, self.target, self.root)
        overlay.apply_overlay(copy, self.target, self.root)
        self.assertEqual(overlay.build_overlay(copy, self.root), self.target)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual((copy / "keep.py").read_bytes(), b"unrelated active release\n")

    def test_every_unknown_current_template_rejected_before_any_write(self):
        for index, name in enumerate(overlay.RUNTIME_FILES):
            with self.subTest(name=name):
                root = self.make_release("unknown-" + str(index))
                (root / name).write_bytes(b"unreviewed local customization")
                before = self.snapshot(root)
                with self.assertRaises(overlay.OverlayError):
                    overlay.apply_overlay(root, self.target, self.root)
                self.assertEqual(self.snapshot(root), before)

    def test_partial_reviewed_install_and_crlf_are_accepted(self):
        for name in overlay.NEW_FILES:
            (self.active / name).write_bytes(self.target[name].replace(b"\n", b"\r\n"))
        self.assertEqual(overlay.build_overlay(self.active, self.root), self.target)

    def test_extra_missing_invalid_and_tampered_payload_rejected_without_write(self):
        for invalid in (
            {**self.target, "../escape": b"bad"},
            {name: data for name, data in self.target.items() if name != overlay.NEW_FILES[0]},
            {**self.target, overlay.NEW_FILES[0]: b"tampered"},
            {**self.target, overlay.NEW_FILES[0]: b"\xff"},
        ):
            before = self.snapshot(self.active)
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, invalid, self.root)
            self.assertEqual(self.snapshot(self.active), before)

    def test_missing_baseline_template_rejected(self):
        (self.active / overlay.FILES[0]).unlink()
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root)

    def test_symlink_rejected(self):
        path = self.active / overlay.NEW_FILES[0]
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda item: item == path or original(item)):
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root)

    def test_path_escape_rejected(self):
        for value in ("../escape", "/escape", "C:/escape", "crm\\escape"):
            with self.assertRaises(overlay.OverlayError):
                overlay._checked_path(self.active, value)


class PinnedCalendarRehearsalTests(unittest.TestCase):
    def test_real_pinned_git_templates_preserve_all_other_files(self):
        repo = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix="app-calendar-pinned-") as temp:
            active = Path(temp) / "active"
            for name in overlay.FILES:
                path = active / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(overlay._git_file(repo, overlay.BASE_COMMIT, name))
            unrelated = active / "active_only.py"
            unrelated.write_bytes(b"ACTIVE_ONLY = True\n")
            original = {name: (active / name).read_bytes() for name in overlay.FILES}
            files = overlay.build_overlay(active, repo)
            copy = Path(temp) / "inactive"
            shutil.copytree(active, copy)
            overlay.apply_overlay(copy, files, repo)
            overlay.apply_overlay(copy, files, repo)
            self.assertEqual(overlay.build_overlay(copy, repo), files)
            self.assertEqual((copy / "active_only.py").read_bytes(), unrelated.read_bytes())
            self.assertEqual({name: (active / name).read_bytes() for name in overlay.FILES}, original)


if __name__ == "__main__":
    unittest.main()
