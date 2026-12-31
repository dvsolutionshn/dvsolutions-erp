"""Synthetic-only six-file overlay/profile checks; no service or network writes."""
import ast
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_mobile_annex_200mb_release as release
from deploy import deploy_mobile_surgery_uploads_release as engine
from deploy import mobile_annex_200mb_overlay as overlay


COMMIT = "f" * 40
MODULE_OLD = '''PRIVATE_VALUE = "BASE"

def url_anexo_app(empresa, paciente, clase, categoria=None, subir=False):
    args = [empresa.slug, paciente.pk]
    vista = "legacy"
    return vista + "?app=1"

def untouched_private():
    return "PRIVATE"
'''
MODULE_NEW = MODULE_OLD.replace('    vista = "legacy"\n',
    '    from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES\n'
    '    vista = "app_alias" if subir and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES else "legacy"\n')
URLS_OLD = '''from django.urls import path
from . import views

urlpatterns = [
    path("legacy/", views.legacy, name="legacy"),
]
'''
_ALIAS_LINES = []
for _name, (_route, _kind) in overlay.ALIASES.items():
    _ALIAS_LINES.append(f'    path("{_route}", mobile_annex_uploads.subir_anexo_app, {{"clase": "{_kind}"}}, name="{_name}"),\n')
URLS_NEW = URLS_OLD.replace('from . import views', 'from . import mobile_annex_uploads, views').replace(']\n', ''.join(_ALIAS_LINES) + ']\n')


def write(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def snapshot(root):
    return {item.relative_to(root).as_posix(): item.read_bytes() for item in root.rglob("*") if item.is_file()}


class AnnexOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="annex-200-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active, self.repo = self.root / "active", self.root / "repo"
        self.active.mkdir()
        self.repo.mkdir()
        self.old = {overlay.HELPER: "MAX_FILES_BYTES = 2 * 1024 * 1024\n", overlay.MODULE: MODULE_OLD,
            overlay.URLS: URLS_OLD, overlay.SCRIPT: "/* original 2 MiB */\n", overlay.FORM: "original 2 MB form\n",
            overlay.BASE: "{% load static %}<script src=\"{% static 'clinica/mobile_annexes.js' %}\"></script>\n"}
        self.new = {**self.old, overlay.HELPER: "MAX_FILES_BYTES = 200 * 1024 * 1024\n\ndef subir_anexo_app():\n    pass\n",
            overlay.MODULE: MODULE_NEW, overlay.URLS: URLS_NEW, overlay.SCRIPT: "/* APP 200 MiB */\n", overlay.FORM: "APP 200 MB form\n"}
        for name, value in self.old.items():
            write(self.active, name, value)
        write(self.active, overlay.MODULE, MODULE_OLD.replace('"BASE"', '"ACTIVE_PRIVATE"') + '\ndef private_newer():\n    return "KEEP"\n')
        write(self.active, overlay.URLS, URLS_OLD.replace(']\n', '    path("private-newer/", views.private, name="private_newer"),\n]\n'))
        write(self.active, overlay.BASE, self.old[overlay.BASE].replace("'clinica/mobile_annexes.js'", "'" + overlay.static_prefix(overlay.BASE_COMMIT) + "mobile_annexes.js'") + "PRIVATE_FOOTER\n")
        write(self.active, "crm/views.py", 'PRIVATE_SURGERY_GRID = "KEEP"\n')
        write(self.active, "clinica/views.py", 'PRIVATE_CANONICAL_VIEWS = "KEEP"\n')
        write(self.active, "core/permissions.py", 'PRIVATE_RULES = "KEEP"\n')
        self.git = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
            (self.old if commit == overlay.BASE_COMMIT else self.new)[name].encode("utf-8"))
        self.git.start()
        self.addCleanup(self.git.stop)
        self.digests = patch.dict(overlay.BASE_DIGESTS, {name: overlay._digest(self.old[name]) for name in overlay.REPLACE_FILES})
        self.digests.start()
        self.addCleanup(self.digests.stop)

    def build(self):
        return overlay.build_overlay(self.active, self.repo, COMMIT)

    def test_exact_six_files_and_private_ast_scope_are_preserved(self):
        before = snapshot(self.active)
        files = self.build()
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertEqual(len(files), 6)
        module = files[overlay.MODULE].decode()
        urls = files[overlay.URLS].decode()
        self.assertIn('"ACTIVE_PRIVATE"', module)
        self.assertIn("def private_newer", module)
        self.assertIn('"private-newer/"', urls)
        self.assertEqual(overlay._outside_function((self.active / overlay.MODULE).read_text()), overlay._outside_function(module))
        self.assertEqual(overlay._without_url_changes((self.active / overlay.URLS).read_text()), overlay._without_url_changes(urls))
        self.assertIn(overlay.static_prefix(COMMIT), files[overlay.BASE].decode())
        self.assertIn("PRIVATE_FOOTER", files[overlay.BASE].decode())
        self.assertEqual(snapshot(self.active), before)

    def test_apply_is_idempotent_and_no_crm_views_rules_or_models_are_written(self):
        before = snapshot(self.active)
        files = self.build()
        overlay.apply_overlay(self.active, files)
        after = snapshot(self.active)
        self.assertEqual({name for name in before if before[name] != after[name]}, set(overlay.RUNTIME_FILES))
        self.assertEqual(self.build(), files)
        overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), after)

    def test_unknown_helper_script_or_form_is_rejected_before_any_write(self):
        for name in overlay.REPLACE_FILES:
            original = (self.active / name).read_bytes()
            write(self.active, name, "UNKNOWN PRIVATE CHANGE\n")
            before = snapshot(self.active)
            with self.assertRaises(overlay.OverlayError):
                self.build()
            self.assertEqual(snapshot(self.active), before)
            (self.active / name).write_bytes(original)
        files = self.build()
        write(self.active, overlay.HELPER, "UNKNOWN AFTER BUILD\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), before)

    def test_other_module_function_or_url_changes_are_not_accepted_as_reviewed_diff(self):
        for name, changed in ((overlay.MODULE, MODULE_NEW.replace('return "PRIVATE"', 'return "CHANGED"')),
                              (overlay.URLS, URLS_NEW.replace('"legacy/"', '"changed-pc/"'))):
            previous = self.new[name]
            self.new[name] = changed
            with self.assertRaises(overlay.OverlayError):
                self.build()
            self.new[name] = previous

    def test_partial_alias_import_or_one_alias_is_rejected(self):
        for changed in (URLS_OLD.replace('from . import views', 'from . import mobile_annex_uploads, views'),
                        URLS_NEW.replace(_ALIAS_LINES[0], ""), URLS_NEW.replace('{"clase": "examen"}', '{"clase": "evolucion"}')):
            write(self.active, overlay.URLS, changed)
            with self.assertRaises(overlay.OverlayError):
                self.build()

    def test_unknown_static_reference_changed_base_template_and_wrong_file_sets_fail(self):
        for reference in ("'clinica/mobile-uploads/" + "e" * 40 + "/mobile_annexes.js'", "'outside/mobile_annexes.js'"):
            write(self.active, overlay.BASE, self.old[overlay.BASE].replace("'clinica/mobile_annexes.js'", reference))
            with self.assertRaises(overlay.OverlayError):
                self.build()
        write(self.active, overlay.BASE, self.old[overlay.BASE])
        self.new[overlay.BASE] += "UNREVIEWED BASE CHANGE\n"
        with self.assertRaises(overlay.OverlayError):
            self.build()
        self.new[overlay.BASE] = self.old[overlay.BASE]
        files = self.build()
        with self.assertRaises(overlay.OverlayError):
            overlay.apply_overlay(self.active, {**files, "crm/views.py": b"forbidden\n"})

    def test_symlink_runtime_file_is_refused(self):
        path = self.active / overlay.SCRIPT
        backup = self.active / "synthetic-target.js"
        backup.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.symlink_to(backup)
        except OSError:
            self.skipTest("Symlink creation is not permitted on this local test platform")
        with self.assertRaises(overlay.OverlayError):
            self.build()


class AnnexProfileTests(unittest.TestCase):
    def test_new_profile_has_exact_six_files_and_only_annex_asset(self):
        self.assertEqual(set(release.RUNTIME_FILES), set(overlay.RUNTIME_FILES))
        self.assertEqual(release.STATIC_FILES, {overlay.SCRIPT: "mobile_annexes.js"})
        self.assertEqual(release.MAX_FILES_BYTES, 209715200)
        self.assertEqual(release.BODY_LIMIT, "201M")
        self.assertEqual(release.TAG, "mobile-annex-200mb")

    def test_deploy_reuses_the_common_rollback_engine_and_its_own_profile(self):
        with patch.object(engine, "deploy", return_value="SYNTHETIC") as run:
            self.assertEqual(release.deploy(COMMIT, dry_run=True), "SYNTHETIC")
        run.assert_called_once_with(COMMIT, dry_run=True, profile=release)

    def test_static_publication_is_only_annex_script_in_a_checked_commit_prefix(self):
        active, files = Path("synthetic-active"), {name: b"synthetic" for name in overlay.RUNTIME_FILES}
        with patch.object(engine, "_static_directory", return_value="DIR") as directory, patch.object(engine, "_publish_script", return_value="JS") as publish:
            self.assertEqual(release.static_directory(active, COMMIT), "DIR")
            self.assertEqual(release.publish_static(active, COMMIT, files), "JS")
        directory.assert_called_once_with(active, COMMIT, prefix=overlay.static_prefix(COMMIT))
        publish.assert_called_once_with(active, COMMIT, files, static_files=release.STATIC_FILES, prefix=overlay.static_prefix(COMMIT))

    def test_source_check_retains_prechecks_and_is_metadata_routes_only_no_sql_writes(self):
        with patch.object(engine, "previous_source_check") as previous, patch.object(engine, "run", return_value="MOBILE_ANNEX_200MB_RUNTIME_OK") as run:
            release.source_check(Path("synthetic-release"), "synthetic-user", "synthetic-group", COMMIT)
        previous.assert_called_once_with(Path("synthetic-release"), "synthetic-user", "synthetic-group")
        code = run.call_args.args[1][-1]
        ast.parse(code)
        self.assertIn("annex.MAX_FILES_BYTES==200*1024*1024", code)
        self.assertIn("surgery.MAX_FILES_BYTES==500*1024*1024", code)
        self.assertIn("connection.execute_wrapper(guard)", code)
        self.assertIn("reverse(route,args=[slug,1])", code)
        self.assertIn("209715200", code)
        self.assertNotIn("MAX_FILES_BYTES==2*1024", code)
        self.assertNotIn("objects.create(", code)
        self.assertNotIn("requests.", code)
        self.assertNotIn("request.FILES", code)

    def test_source_check_requires_the_success_marker(self):
        with patch.object(engine, "previous_source_check"), patch.object(engine, "run", return_value="SYNTHETIC WRONG"):
            with self.assertRaises(engine.DeploymentError):
                release.source_check(Path("synthetic-release"), "u", "g", COMMIT)


if __name__ == "__main__":
    unittest.main()
