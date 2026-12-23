"""Offline overlay/release safety tests; no service, database, SSH or sends.

Only the optional observed-source test reads local Git objects. Every runtime
subprocess, HTTP request and service boundary is replaced by a mock.
"""
import ast
from contextlib import contextmanager, ExitStack, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_pwa_performance_release as deployment
from deploy import pwa_performance_overlay as overlay


COMMIT = "a" * 40
REPO = Path(__file__).resolve().parents[1]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


@contextmanager
def symlink_guard(link, target, *, directory=False):
    """Use real temporary links on Linux; exercise the same guard on Windows.

    Windows without developer-mode privileges cannot create links. In that
    case only is_symlink is simulated, never the filesystem write behavior.
    """
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda path: path == link or original(path)):
            yield
    else:
        yield


def views_source(value="old"):
    return ('import decimal\nKEEP = "unchanged"\n\n'
        'def _contexto_calendario(request):\n'
        f'    return "context-{value}"\n\n'
        'def agenda_mobile(request, empresa_slug):\n'
        f'    return "app-{value}"\n\n'
        'def pc_and_billing_untouched():\n    return "keep-original"\n')


class PwaPerformanceOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-performance-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        template = "".join(f"line-{number}\n" for number in range(30))
        self.base = {name: template.encode() for name in overlay.EXISTING_FILES}
        self.base[overlay.PYTHON_FILE] = views_source().encode()
        self.target = {name: content.replace(b"line-2\n", b"new-2\n").replace(b"line-25\n", b"new-25\n")
                       for name, content in self.base.items()}
        self.target[overlay.PYTHON_FILE] = (views_source("new") +
            '\ndef _mobile_pwa_helper():\n    return "safe-reader"\n').encode()
        self.target.update({name: b'VALUE = "reader"\n' if name.endswith(".py") else b"new include\n"
                            for name in overlay.NEW_FILES})
        self.active = self.make_release("active")
        mocked = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                              (self.base if commit == overlay.BASE_COMMIT else self.target)[name])
        self.git = mocked.start()
        self.addCleanup(mocked.stop)

    def make_release(self, name):
        root = self.root / name
        for relative, content in self.base.items():
            write(root / relative, content)
        write(root / "core/private_policy.py", b"PRIVATE_POLICY = 'keep'\n")
        return root

    def test_strict_build_is_passive_and_preserves_unrelated_active_python(self):
        active = views_source().replace('KEEP = "unchanged"', 'KEEP = "private-active-overlay"')
        active += '\ndef private_whatsapp_view():\n    return "keep-active"\n'
        write(self.active / overlay.PYTHON_FILE, active.encode())
        before = snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        result = files[overlay.PYTHON_FILE].decode()
        self.assertIn('KEEP = "private-active-overlay"', result)
        self.assertIn('return "keep-active"', result)
        self.assertIn('return "context-new"', result)
        self.assertIn('return "app-new"', result)
        self.assertEqual(result.count("def _mobile_pwa_helper("), 1)

    def test_apply_is_idempotent_only_on_inactive_fixture_and_keeps_other_files(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        candidate = self.make_release("candidate")
        overlay.apply_overlay(candidate, files)
        overlay.apply_overlay(candidate, files)
        self.assertEqual(overlay.build_overlay(candidate, self.root, COMMIT), files)
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual((candidate / "core/private_policy.py").read_bytes(), b"PRIVATE_POLICY = 'keep'\n")

    def test_changed_template_context_and_ambiguous_context_fail_without_writes(self):
        name = overlay.EXISTING_FILES[1]
        for label, content in (("changed", b"unreviewed-template\n"),
                               ("ambiguous", self.base[name] + self.base[name])):
            with self.subTest(label=label):
                active = self.make_release(label)
                write(active / name, content)
                before = snapshot(active)
                with self.assertRaises(overlay.OverlayError):
                    overlay.build_overlay(active, self.root, COMMIT)
                self.assertEqual(snapshot(active), before)

    def test_partial_hunks_fail_closed_but_whole_already_applied_file_is_valid(self):
        name = overlay.EXISTING_FILES[1]
        partial = self.base[name].replace(b"line-2\n", b"new-2\n")
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_text(partial.decode(), self.base[name].decode(), self.target[name].decode())
        self.assertEqual(overlay.patch_text(self.target[name].decode(), self.base[name].decode(),
                                           self.target[name].decode()), self.target[name].decode())

    def test_outside_reviewed_ast_changes_and_unrelated_helper_are_rejected(self):
        old, new = self.base[overlay.PYTHON_FILE].decode(), self.target[overlay.PYTHON_FILE].decode()
        for unreviewed in (new.replace('KEEP = "unchanged"', 'KEEP = "changed"'),
                           "import os\n" + new, new.replace("pc_and_billing_untouched", "renamed_pc"),
                           new.replace("_mobile_pwa_helper", "unrelated_write_helper")):
            with self.subTest(source=unreviewed[:35]), self.assertRaises(overlay.OverlayError):
                overlay.patch_views(old, old, unreviewed)

    def test_duplicate_functions_or_modified_existing_helper_are_rejected(self):
        old, new = self.base[overlay.PYTHON_FILE].decode(), self.target[overlay.PYTHON_FILE].decode()
        for active in (old + '\ndef agenda_mobile(request, empresa_slug):\n    return "duplicate"\n',
                       new.replace('return "safe-reader"', 'return "operator-change"')):
            with self.subTest(source=active[-60:]), self.assertRaises(overlay.OverlayError):
                overlay.patch_views(active, old, new)

    def test_invalid_commit_or_existing_new_module_refuses_before_mutation(self):
        for value in (None, "branch-name", "A" * 40, "a" * 39, "a" * 41):
            with self.subTest(commit=value), self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, value)
        self.git.assert_not_called()
        write(self.active / overlay.NEW_FILES[0], b"OPERATOR_MODULE = True\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_invalid_apply_payload_is_prevalidated_before_any_file_write(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        vectors = ({**files, "../outside.py": b"BAD = 1\n"},
                   {name: value for name, value in files.items() if name != overlay.NEW_FILES[0]},
                   {**files, overlay.NEW_FILES[0]: b"def invalid syntax"},
                   {**files, overlay.NEW_FILES[1]: b"\xff"},
                   {**files, overlay.NEW_FILES[1]: "not-bytes"})
        before = snapshot(self.active)
        for payload in vectors:
            with self.subTest(keys=list(payload)), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, payload)
            self.assertEqual(snapshot(self.active), before)

    def test_root_symlink_is_rejected_for_build_and_apply(self):
        alias = self.root / "active-alias"
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        with symlink_guard(alias, self.active, directory=True):
            for callback in (lambda: overlay.build_overlay(alias, self.root, COMMIT),
                             lambda: overlay.apply_overlay(alias, files)):
                with self.assertRaises(overlay.OverlayError):
                    callback()
        self.assertEqual(snapshot(self.active), before)

    def test_existing_and_new_code_symlinks_are_rejected_before_writes(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        outside = self.root / "outside.py"
        write(outside, b"UNCHANGED_OUTSIDE = True\n")
        for index, name in enumerate((overlay.PYTHON_FILE, overlay.NEW_FILES[0])):
            with self.subTest(name=name):
                candidate = self.make_release(f"symlink-{index}")
                path = candidate / name
                if path.exists():
                    path.unlink()
                with symlink_guard(path, outside):
                    with self.assertRaises(overlay.OverlayError):
                        overlay.apply_overlay(candidate, files)
                self.assertEqual(outside.read_bytes(), b"UNCHANGED_OUTSIDE = True\n")

    def test_missing_required_source_and_non_utf8_source_fail_closed(self):
        name = overlay.EXISTING_FILES[1]
        (self.active / name).unlink()
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        write(self.active / name, b"\xff")
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)


class PwaPerformanceObservedSourceTests(unittest.TestCase):
    def test_actual_active_snapshots_preserve_every_unrelated_ast_and_private_template(self):
        observed = REPO / "tmp/active-pwa"
        if not (observed / "views.py").is_file() or not (observed / "agenda_mobile.html").is_file():
            self.skipTest("Optional source-only active snapshots not present")
        observed_before = snapshot(observed)
        # Source-only local Git reads, not a deployment command or network call.
        base = {name: subprocess.check_output(["git", "-C", str(REPO), "show", f"{overlay.BASE_COMMIT}:{name}"])
                for name in overlay.EXISTING_FILES}
        desired = {name: (REPO / name).read_bytes() for name in overlay.RUNTIME_FILES}
        with tempfile.TemporaryDirectory(prefix="pwa-observed-source-") as temporary:
            active = Path(temporary).resolve()
            for name, content in base.items():
                write(active / name, content)
            write(active / overlay.PYTHON_FILE, (observed / "views.py").read_bytes())
            write(active / overlay.EXISTING_FILES[1], (observed / "agenda_mobile.html").read_bytes())
            for path in observed.glob("whatsapp_*.html"):
                write(active / "crm/templates/crm" / path.name, path.read_bytes())
            before = snapshot(active)
            with patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                              (base if commit == overlay.BASE_COMMIT else desired)[name]):
                files = overlay.build_overlay(active, REPO, COMMIT)
                overlay.apply_overlay(active, files)  # Only this temporary inactive fixture.
                self.assertEqual(overlay.build_overlay(active, REPO, COMMIT), files)
            for name, content in before.items():
                if name not in overlay.RUNTIME_FILES:
                    self.assertEqual((active / name).read_bytes(), content)
            old_tree = ast.parse(overlay.decode(before[overlay.PYTHON_FILE]))
            new_tree = ast.parse(overlay.decode(files[overlay.PYTHON_FILE]))
            old_nodes = {node.name: ast.dump(node, include_attributes=False)
                         for node in old_tree.body if isinstance(node, ast.FunctionDef)}
            new_nodes = {node.name: ast.dump(node, include_attributes=False)
                         for node in new_tree.body if isinstance(node, ast.FunctionDef)}
            for name in old_nodes.keys() - overlay.CHANGED_FUNCTIONS:
                self.assertEqual(old_nodes[name], new_nodes[name], name)
            added = new_nodes.keys() - old_nodes.keys()
            old_tree.body = [node for node in old_tree.body if not (
                isinstance(node, ast.FunctionDef) and node.name in overlay.CHANGED_FUNCTIONS)]
            new_tree.body = [node for node in new_tree.body if not (
                isinstance(node, ast.FunctionDef) and node.name in (overlay.CHANGED_FUNCTIONS | added))]
            self.assertEqual(ast.dump(old_tree, include_attributes=False), ast.dump(new_tree, include_attributes=False))
            for name in overlay.EXISTING_FILES[1:]:
                reversed_template = overlay.patch_text(overlay.decode(files[name]),
                    overlay.decode(desired[name]), overlay.decode(base[name]))
                self.assertEqual(reversed_template, overlay.decode(before[name]), name)
            self.assertEqual(snapshot(observed), observed_before)


class PwaPerformanceRealCopyTests(unittest.TestCase):
    """Exercise real copytree/copy_owned, not the orchestration's copy mock.

    Linux uses real UNIX sockets, FIFOs and shared symlinks. On Windows only
    unsupported special-file/link metadata and chown are simulated, while the
    actual directory/file copy and every failure boundary still execute.
    """
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-copy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active, self.candidate = self.root / "active", self.root / "candidate"
        self.active.mkdir()
        self.code = {"crm/views.py": b"PRESERVE_ACTIVE = True\n",
            "core/private_policy.py": b"PRIVATE_POLICY = 'unchanged'\n",
            "facturacion/private_fiscal.py": b"FISCAL = 'unchanged'\n",
            "nested/gunicorn.ctl": b"NESTED_REGULAR_FILE_MUST_COPY\n"}
        for name, value in self.code.items():
            write(self.active / name, value)
        write(self.active / ".git/metadata", b"OLD_IGNORED_GIT\n")
        write(self.active / "__pycache__/ignored.pyc", b"OLD_IGNORED_CACHE\n")
        self.shared = {name: self.root / ("shared-" + name.lstrip("."))
                       for name in (".venv", "media", "staticfiles")}
        if os.name == "nt":
            ownership = patch.object(os, "chown", create=True)
            self.chown = ownership.start()
            self.addCleanup(ownership.stop)

    @contextmanager
    def shared_links(self):
        fake = {}
        for name, target in self.shared.items():
            target.mkdir()
            write(target / "shared-sentinel", b"DO_NOT_COPY_OR_MUTATE_SHARED_TARGET\n")
            link = self.active / name
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                link.mkdir()
                fake[link] = target
                fake[self.candidate / name] = target
        original_is_link, original_resolve = Path.is_symlink, Path.resolve
        with ExitStack() as stack:
            if fake:
                stack.enter_context(patch.object(Path, "is_symlink", lambda path: path in fake or original_is_link(path)))
                stack.enter_context(patch.object(Path, "resolve", lambda path, *args, **kwargs:
                    fake[path] if path in fake else original_resolve(path, *args, **kwargs)))
            yield

    @contextmanager
    def special(self, path, kind):
        if os.name != "nt" and kind == "socket":
            control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(control.close)
            control.bind(str(path))
            yield
        elif os.name != "nt" and kind == "fifo":
            os.mkfifo(path)
            yield
        else:
            write(path, b"WINDOWS_SPECIAL_METADATA_FIXTURE\n")
            mode = stat.S_IFSOCK if kind == "socket" else stat.S_IFIFO
            if kind == "socket":
                original = Path.lstat
                def lstat(value, *args, **kwargs):
                    info = original(value, *args, **kwargs)
                    if value == path:
                        fields = list(info)
                        fields[0] = mode | stat.S_IMODE(info.st_mode)
                        return os.stat_result(fields)
                    return info
                with patch.object(Path, "lstat", lstat):
                    yield
            else:
                original = os.stat
                def stat_file(value, *args, **kwargs):
                    info = original(value, *args, **kwargs)
                    if Path(value) == path:
                        fields = list(info)
                        fields[0] = mode | stat.S_IMODE(info.st_mode)
                        return os.stat_result(fields)
                    return info
                with patch.object(os, "stat", stat_file):
                    yield

    def test_root_control_socket_only_is_omitted_while_real_copy_preserves_source_and_shared_links(self):
        control = self.active / "gunicorn.ctl"
        with self.shared_links(), self.special(control, "socket"):
            deployment.copy_release(self.active, self.candidate)
            self.assertTrue(control.exists())
            self.assertTrue(stat.S_ISSOCK(control.lstat().st_mode))
            self.assertFalse((self.candidate / "gunicorn.ctl").exists())
            self.assertFalse((self.candidate / ".git").exists())
            self.assertFalse((self.candidate / "__pycache__").exists())
            for name, value in self.code.items():
                self.assertEqual((self.active / name).read_bytes(), value)
                self.assertEqual((self.candidate / name).read_bytes(), value)
                if os.name != "nt":
                    before, after = (self.active / name).stat(), (self.candidate / name).stat()
                    self.assertEqual((before.st_uid, before.st_gid), (after.st_uid, after.st_gid))
            for name, target in self.shared.items():
                self.assertTrue((self.candidate / name).is_symlink())
                self.assertEqual((self.candidate / name).resolve(), target)
                self.assertEqual((target / "shared-sentinel").read_bytes(), b"DO_NOT_COPY_OR_MUTATE_SHARED_TARGET\n")

    def test_regular_root_control_name_and_nested_regular_same_basename_are_copied(self):
        content = b"ROOT_REGULAR_FILE_MUST_NOT_BE_IGNORED\n"
        write(self.active / "gunicorn.ctl", content)
        with self.shared_links():
            deployment.copy_release(self.active, self.candidate)
        self.assertEqual((self.candidate / "gunicorn.ctl").read_bytes(), content)
        self.assertEqual((self.candidate / "nested/gunicorn.ctl").read_bytes(), self.code["nested/gunicorn.ctl"])

    def test_root_control_fifo_is_not_treated_as_socket_and_copy_fails_closed(self):
        with self.shared_links(), self.special(self.active / "gunicorn.ctl", "fifo"):
            with self.assertRaises((shutil.Error, shutil.SpecialFileError, OSError)):
                deployment.copy_release(self.active, self.candidate)
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), self.code["core/private_policy.py"])

    def test_unexpected_fifo_is_not_broadly_ignored_and_copy_fails_closed(self):
        with self.shared_links(), self.special(self.active / "unexpected.pipe", "fifo"):
            with self.assertRaises((shutil.Error, shutil.SpecialFileError, OSError)):
                deployment.copy_release(self.active, self.candidate)
        self.assertEqual((self.active / "crm/views.py").read_bytes(), self.code["crm/views.py"])

    def test_socket_ignore_callback_is_limited_to_exact_active_root_name(self):
        with self.special(self.active / "gunicorn.ctl", "socket"):
            ignore = deployment.release_copy_ignores(self.active)
            self.assertIn("gunicorn.ctl", ignore(self.active, ["gunicorn.ctl"]))
            self.assertNotIn("gunicorn.ctl", ignore(self.active / "nested", ["gunicorn.ctl"]))
            self.assertNotIn("other.ctl", ignore(self.active, ["other.ctl"]))


class PwaPerformanceReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-performance-release-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.live, self.releases, self.backups, self.dropins = [self.root / name for name in ("source", "releases", "backups", "service.d")]
        self.active = self.releases / "previous-active"
        for path in (self.live, self.active, self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "synthetic.env"
        write(self.env, b"SYNTHETIC_TEST_ONLY = 1\n")
        self.old_dropin = self.dropins / "99-previous.conf"
        write(self.old_dropin, b"PREVIOUS_OVERRIDE_PRESERVED\n")
        self.files = {name: ("# reviewed synthetic " + name + "\n").encode() for name in deployment.RUNTIME_FILES}
        for name in overlay.EXISTING_FILES:
            write(self.active / name, b"# previous synthetic source\n")
        for name in ("core/private_policy.py", "facturacion/private_fiscal.py", "crm/private_whatsapp.py"):
            write(self.active / name, b"PRIVATE_ACTIVE_OVERLAY = 'preserve'\n")
        self.values = {"WorkingDirectory": str(self.active), "MainPID": "4321", "User": "synthetic-app", "Group": "synthetic-group"}
        for name, value in (("LIVE", self.live), ("RELEASES", self.releases), ("BACKUPS", self.backups), ("ENV_FILE", self.env)):
            self.mock(name, value)
        self.lock = self.mock("deployment_lock", return_value=nullcontext())
        self.mock("property_value", side_effect=lambda name: self.values[name])
        self.mock("state", return_value="active")
        self.mock("process_cwd", return_value=self.active)
        self.mock("healthy", return_value=True)
        self.mock("http_status", side_effect=lambda path: 403 if "whatsapp" in path else 302)
        self.mock("choose_dropin", return_value=self.dropins / "z-app-search-test.conf")
        self.build = self.mock("build_overlay", return_value=self.files)
        self.copy = self.mock("copy_release", side_effect=lambda source, destination: shutil.copytree(source, destination))
        self.apply = self.mock("apply_overlay", side_effect=self.apply_candidate)
        self.check = self.mock("source_check")
        self.activate = self.mock("activate_pwa", return_value=dict.fromkeys(deployment.CHECK_ROUTES, 302))
        self.run = self.mock("run", side_effect=AssertionError("No runtime subprocess allowed"))
        real_snapshot = deployment.code_snapshot
        self.mock("code_snapshot", side_effect=lambda root: {name.replace("\\", "/"): digest
                  for name, digest in real_snapshot(root).items()})
        uid = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        uid.start()
        self.addCleanup(uid.stop)
        process = patch.object(deployment.subprocess, "run", side_effect=AssertionError("No real process allowed"))
        process.start()
        self.addCleanup(process.stop)
        disk = patch.object(deployment.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**10, 0, 10**10))
        disk.start()
        self.addCleanup(disk.stop)
        self.output = io.StringIO()
        stream = patch("sys.stdout", self.output)
        stream.start()
        self.addCleanup(stream.stop)

    def mock(self, name, *args, **kwargs):
        context = patch.object(deployment, name, *args, **kwargs)
        result = context.start()
        self.addCleanup(context.stop)
        return result

    def apply_candidate(self, candidate, files):
        self.assertNotEqual(candidate, self.active)
        for name, content in files.items():
            write(candidate / name, content)

    def assert_no_activation(self, before):
        self.activate.assert_not_called()
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(self.old_dropin.read_bytes(), b"PREVIOUS_OVERRIDE_PRESERVED\n")

    def test_dry_run_builds_overlay_without_copy_backup_preflight_or_restart(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT, dry_run=True)
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "REVIEWED_OVERLAY_READY")
        self.assertFalse(result["activated"])
        self.assertEqual(result["files"], {name: hashlib.sha256(value).hexdigest() for name, value in self.files.items()})
        self.copy.assert_not_called()
        self.check.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(list(self.backups.iterdir()), [])
        self.assert_no_activation(before)

    def test_already_active_does_not_prepare_or_restart(self):
        for name, content in self.files.items():
            write(self.active / name, content)
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        self.assertEqual(json.loads(self.output.getvalue())["status"], "ALREADY_ACTIVE")
        self.copy.assert_not_called()
        self.check.assert_not_called()
        self.assert_no_activation(before)

    def test_success_changes_only_inactive_copy_and_retains_backups_manifest(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        result = json.loads(self.output.getvalue())
        candidate, backup = Path(result["release"]), Path(result["backup"])
        self.assertEqual(result["status"], "DEPLOY_OK")
        self.assertEqual(result["commit"], COMMIT)
        self.assertEqual(candidate.parent, self.releases)
        self.assertTrue(result["routes_unchanged"])
        for flag in ("migrations", "shared_static_changed", "account_or_permission_change"):
            self.assertFalse(result[flag])
        for name, content in before.items():
            if name not in self.files:
                self.assertEqual((candidate / name).read_bytes(), content)
        for name in overlay.EXISTING_FILES:
            self.assertEqual((backup / name).read_bytes(), before[name])
        self.assertEqual(json.loads((backup / "result.json").read_text())["status"], "DEPLOY_OK")
        self.assertEqual(snapshot(self.active), before)
        self.activate.assert_called_once()
        self.run.assert_not_called()

    def test_nonroot_bad_process_and_existing_route_fail_before_copy(self):
        before = snapshot(self.active)
        with patch.object(deployment.os, "geteuid", return_value=1000):
            with self.assertRaises(deployment.DeploymentError):
                deployment.deploy(COMMIT)
        with patch.object(deployment, "process_cwd", return_value=self.live):
            with self.assertRaises(deployment.DeploymentError):
                deployment.deploy(COMMIT)
        with patch.object(deployment, "http_status", return_value=500):
            with self.assertRaises(deployment.DeploymentError):
                deployment.deploy(COMMIT)
        self.copy.assert_not_called()
        self.assert_no_activation(before)

    def test_failed_source_preflight_or_concurrent_pid_change_stops_activation(self):
        before = snapshot(self.active)
        self.check.side_effect = deployment.DeploymentError("synthetic check failed")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.check.side_effect = lambda *args: self.values.update(MainPID="9876")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.assert_no_activation(before)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_concurrent_unrelated_code_change_during_copy_is_detected_and_retained(self):
        def copy_and_change(source, candidate):
            shutil.copytree(source, candidate)
            write(self.active / "core/private_policy.py", b"OPERATOR_CHANGED = True\n")
        self.copy.side_effect = copy_and_change
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), b"OPERATOR_CHANGED = True\n")

    def test_candidate_unreviewed_change_and_rebuilt_overlay_drift_are_detected(self):
        before = snapshot(self.active)
        self.check.side_effect = lambda candidate, *args: write(candidate / "core/private_policy.py", b"BAD = True\n")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.check.side_effect = None
        self.build.side_effect = [self.files, {**self.files, overlay.NEW_FILES[0]: b"CHANGED_REVIEW = True\n"}]
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.assert_no_activation(before)

    def test_symlink_source_or_dropin_parent_and_busy_lock_stop_before_copy(self):
        before = snapshot(self.active)
        alias = self.root / "source-alias"
        with symlink_guard(alias, self.live, directory=True):
            with patch.object(deployment, "LIVE", alias):
                with self.assertRaises(deployment.DeploymentError):
                    deployment.deploy(COMMIT)
        dropin_alias = self.root / "dropin-alias"
        with symlink_guard(dropin_alias, self.dropins, directory=True):
            with patch.object(deployment, "choose_dropin", return_value=dropin_alias / "z-app-search-test.conf"):
                with self.assertRaises(deployment.DeploymentError):
                    deployment.deploy(COMMIT)
        self.lock.side_effect = deployment.DeploymentError("synthetic concurrent deployment")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.copy.assert_not_called()
        self.assert_no_activation(before)


class PwaPerformanceActivationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-performance-activation-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active, self.candidate = self.root / "active", self.root / "candidate"
        self.dropin = self.root / "z-pwa-performance-new.conf"
        self.previous = self.root / "99-previous.conf"
        write(self.previous, b"PRESERVE_PREVIOUS\n")
        self.routes = dict.fromkeys(deployment.CHECK_ROUTES, 302)

    def activate(self, candidate, dropin, *args, **kwargs):
        write(dropin, f"# Commit {COMMIT}\n[Service]\nWorkingDirectory={candidate}\n".encode())

    def call(self):
        return deployment.activate_pwa(self.candidate, self.active, self.dropin, "active", 403, self.routes, COMMIT)

    def test_success_passes_exact_commit_without_extra_service_changes(self):
        with patch.object(deployment, "activate", side_effect=self.activate) as activate, \
                patch.object(deployment, "http_status", return_value=302), patch.object(deployment, "run") as run:
            self.assertEqual(self.call(), self.routes)
        activate.assert_called_once_with(self.candidate, self.dropin, "active", 403, commit=COMMIT)
        run.assert_not_called()
        self.assertEqual(self.previous.read_bytes(), b"PRESERVE_PREVIOUS\n")

    def test_failed_pc_or_app_route_rolls_back_only_own_unmodified_override(self):
        with patch.object(deployment, "activate", side_effect=self.activate), \
                patch.object(deployment, "http_status", return_value=500), \
                patch.object(deployment, "healthy", return_value=True), \
                patch.object(deployment, "property_value", return_value=str(self.active)), \
                patch.object(deployment, "run") as run:
            with self.assertRaisesRegex(deployment.DeploymentError, "restaurada: True"):
                self.call()
        self.assertFalse(self.dropin.exists())
        self.assertEqual([call.args[1] for call in run.call_args_list],
                         [["systemctl", "daemon-reload"], ["systemctl", "restart", deployment.WEB]])
        self.assertEqual(self.previous.read_bytes(), b"PRESERVE_PREVIOUS\n")

    def test_operator_changed_override_is_not_deleted_during_rollback(self):
        def operator_change(*args, **kwargs):
            write(self.dropin, b"OPERATOR_OVERRIDE_PRESERVED\n")
        with patch.object(deployment, "activate", side_effect=operator_change), \
                patch.object(deployment, "http_status", return_value=500), patch.object(deployment, "run") as run:
            with self.assertRaises(deployment.DeploymentError):
                self.call()
        self.assertEqual(self.dropin.read_bytes(), b"OPERATOR_OVERRIDE_PRESERVED\n")
        run.assert_not_called()

    def test_source_check_uses_only_existing_environment_and_readonly_runtime_origins(self):
        with patch.object(deployment, "run", side_effect=["", "PWA_PERFORMANCE_RUNTIME_OK"]) as run:
            deployment.source_check(self.candidate, "synthetic-app", "synthetic-group")
        first, second = [call.args[1] for call in run.call_args_list]
        self.assertEqual(first[-2:], ["manage.py", "check"])
        self.assertIn("--property=User=synthetic-app", first)
        self.assertIn("--property=Group=synthetic-group", first)
        self.assertIn("--property=EnvironmentFile=" + str(deployment.ENV_FILE), first)
        self.assertEqual(second[-2], "-c")
        for forbidden in ("migrate", "collectstatic", "create_user", "enviar_", "procesar_recordatorios"):
            self.assertNotIn(forbidden, " ".join(first + second))
        with patch.object(deployment, "run", return_value="WRONG_RUNTIME"):
            with self.assertRaises(deployment.DeploymentError):
                deployment.source_check(self.candidate, "synthetic-app", "synthetic-group")


if __name__ == "__main__":
    unittest.main()
