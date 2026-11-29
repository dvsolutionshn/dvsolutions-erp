"""Pinned block-only rescheduling deployment; local synthetic files only."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from deploy import app_rescheduling_overlay as overlay


def view(value):
    return ('\ufeff# active customization\nACTIVE_ONLY = True\n'
            'def reagendar_cita_whatsapp(request, empresa_slug, cita_id):\n'
            f'    return "{value}"\n\n'
            'def unrelated_view():\n    return "keep"\n').encode()


class ReschedulingOverlayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="app-rescheduling-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = {overlay.VIEWS: view("base"), overlay.TEMPLATE: b"old template\n"}
        self.target = {name: (b'"""reviewed module"""\n' if name.endswith('.py') else b'reviewed template\n')
                       for name in overlay.RUNTIME_FILES}
        self.target[overlay.VIEWS] = view("target").replace(b"ACTIVE_ONLY = True", b"MUST_NOT_COPY = True")
        hashes = {name: overlay.function_hash(data) if name == overlay.VIEWS else overlay.digest(data)
                  for name, data in self.target.items()}
        for update in (
            patch.dict(overlay.TARGET_HASHES, hashes, clear=True),
            patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name: (self.base if commit == overlay.BASE_COMMIT else self.target)[name]),
        ):
            update.start()
            self.addCleanup(update.stop)
        self.active = self.make_release("active")

    def make_release(self, name):
        root = self.root / name
        for relative, data in self.base.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (root / "keep.py").write_bytes(b"unchanged\n")
        return root

    def snapshot(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def test_read_only_build_preserves_every_other_view_and_bom(self):
        before = self.snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertIn(b"ACTIVE_ONLY = True", files[overlay.VIEWS])
        self.assertNotIn(b"MUST_NOT_COPY", files[overlay.VIEWS])
        self.assertTrue(files[overlay.VIEWS].decode().startswith('\ufeff'))

    def test_apply_to_copy_repeats_safely_and_never_changes_original(self):
        files = overlay.build_overlay(self.active, self.root)
        before = self.snapshot(self.active)
        copy = self.make_release("inactive")
        overlay.apply_overlay(copy, files, self.root)
        overlay.apply_overlay(copy, files, self.root)
        self.assertEqual(overlay.build_overlay(copy, self.root), files)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual((copy / "keep.py").read_bytes(), b"unchanged\n")

    def test_unknown_existing_files_rejected_without_writes(self):
        for index, name in enumerate(overlay.RUNTIME_FILES):
            with self.subTest(name=name):
                root = self.make_release("unknown-" + str(index))
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(view("unreviewed") if name == overlay.VIEWS else b"unreviewed")
                before = self.snapshot(root)
                with self.assertRaises(overlay.OverlayError):
                    overlay.build_overlay(root, self.root)
                self.assertEqual(self.snapshot(root), before)

    def test_partial_target_crlf_accepted(self):
        for name in overlay.NEW_FILES:
            path = self.active / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.target[name].replace(b'\n', b'\r\n'))
        overlay.build_overlay(self.active, self.root)

    def test_tampered_missing_extra_and_invalid_python_rejected(self):
        files = overlay.build_overlay(self.active, self.root)
        for invalid in (
            {**files, "../escape": b"bad"},
            {name: data for name, data in files.items() if name != overlay.NEW_FILES[0]},
            {**files, overlay.NEW_FILES[0]: b"tampered"},
            {**files, overlay.VIEWS: b"not valid python"},
        ):
            before = self.snapshot(self.active)
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, invalid, self.root)
            self.assertEqual(self.snapshot(self.active), before)

    def test_symlink_and_path_escape_rejected(self):
        original = Path.is_symlink
        path = self.active / overlay.NEW_FILES[0]
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda item: item == path or original(item)):
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root)
        for name in ("../escape", "/escape", "C:/escape", "crm\\escape"):
            with self.assertRaises(overlay.OverlayError):
                overlay._checked_path(self.active, name)


class PinnedReschedulingRehearsalTests(unittest.TestCase):
    def test_actual_git_block_preserves_all_outside_runtime_customizations(self):
        repo = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix="app-rescheduling-pinned-") as temp:
            active = Path(temp) / "active"
            for name in (overlay.VIEWS, overlay.TEMPLATE):
                path = active / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(overlay._git_file(repo, overlay.BASE_COMMIT, name))
            current = active / overlay.VIEWS
            with current.open('ab') as stream:
                stream.write(b'\nACTIVE_RELEASE_ONLY = True\n')
            original = current.read_bytes()
            files = overlay.build_overlay(active, repo)
            copy = Path(temp) / "inactive"
            shutil.copytree(active, copy)
            overlay.apply_overlay(copy, files, repo)
            overlay.apply_overlay(copy, files, repo)
            actual = (copy / overlay.VIEWS).read_bytes()
            self.assertIn(b'ACTIVE_RELEASE_ONLY = True', actual)
            before, after = overlay.decode(original), overlay.decode(actual)
            old = overlay.blocks(before, (overlay.FUNCTION,))[overlay.FUNCTION][2]
            new = overlay.blocks(after, (overlay.FUNCTION,))[overlay.FUNCTION][2]
            self.assertEqual(after.replace(new, old, 1), before)
            self.assertEqual(overlay.build_overlay(copy, repo), files)
            self.assertEqual(current.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
