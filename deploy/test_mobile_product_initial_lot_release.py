"""Independent APP first-lot release safety checks using temporary fixtures."""
from contextlib import nullcontext
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_mobile_product_initial_lot_release as deployment
from deploy import mobile_product_initial_lot_overlay as overlay


COMMIT = "c" * 40


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


FORM = """{% load static %}
<link href="{% static 'facturacion/mobile_product_management.css' %}">
<script src="{% static 'facturacion/mobile_product_form.js' %}"></script>
<script src="{% static 'facturacion/mobile_product_scanner.js' %}"></script>
<form data-product-scanner-src="{% static 'facturacion/vendor/zxing-browser-0.2.1.min.js' %}">
<link href="{% static 'facturacion/mobile_product_initial_lot.css' %}">
<script src="{% static 'facturacion/mobile_product_initial_lot.js' %}"></script>
</form>
"""

SAVE_OLD = '''def _guardar_producto_formulario(form, empresa, usuario, *, crear=False, costo_anterior=None):
    with transaction.atomic():
        producto = form.save()
        _aplicar_distribucion_bodegas_producto(producto, form, usuario=usuario)
    return producto


'''
SAVE_NEW = '''def _guardar_producto_formulario(form, empresa, usuario, *, crear=False, costo_anterior=None, finalizar=None):
    with transaction.atomic():
        producto = form.save()
        if finalizar is None:
            _aplicar_distribucion_bodegas_producto(producto, form, usuario=usuario)
        else:
            finalizar(producto)
    return producto


'''
CREATE_OLD = '''@login_required
@xframe_options_sameorigin
def crear_producto(request, empresa_slug):
    from .mobile_product_management import (
        validar_preparacion_bodegas_producto_app, volver_gestion_producto_app,
    )
    if request.method == "POST":
        form = ProductoForm(request.POST, empresa=empresa)
        if modo_app:
            validar_formulario_producto_app(request, form)
        if form.is_valid():
            try:
                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True)
                messages.success(request, "Producto creado correctamente.")
            except ValidationError:
                pass
    else:
        form = ProductoForm(empresa=empresa)
        nombre_prefill = request.GET.get("nombre", "")
    return form


'''
CREATE_NEW = '''@login_required
@xframe_options_sameorigin
@transaccion_primer_lote_app
def crear_producto(request, empresa_slug):
    from .mobile_product_management import (
        validar_preparacion_bodegas_producto_app, volver_gestion_producto_app,
    )
    from .mobile_product_initial_lot import (
        guardar_lote_inicial_app, preparar_lote_inicial_app,
        validar_lote_inicial_app,
    )
    if request.method == "POST":
        form = ProductoForm(request.POST, empresa=empresa)
        if modo_app:
            validar_formulario_producto_app(request, form)
            preparar_lote_inicial_app(request, empresa, form)
        producto_valido = form.is_valid()
        lote_valido = validar_lote_inicial_app(form) if modo_app else True
        if producto_valido and lote_valido and not form.errors:
            try:
                finalizar = (
                    (lambda producto: guardar_lote_inicial_app(request, empresa, producto, form))
                    if modo_app and getattr(form, "mobile_initial_lot_selected", False) else None
                )
                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True, finalizar=finalizar)
                messages.success(
                    request,
                    "Producto, primer lote y existencia inicial registrados correctamente."
                    if modo_app and getattr(form, "mobile_initial_lot_selected", False)
                    else "Producto creado correctamente.",
                )
            except ValidationError:
                pass
    else:
        form = ProductoForm(empresa=empresa)
        if modo_app:
            preparar_lote_inicial_app(request, empresa, form)
        nombre_prefill = request.GET.get("nombre", "")
    return form


'''
PRIVATE_CODE = '''PRIVATE_CUT_POLICY = "PRESERVE"
def canonical_inventory_service():
    return "PRIVATE_ATOMIC_BOTH_LEDGERS"

def unrelated_invoice_rules():
    return "UNCHANGED"
'''
PUBLIC_OLD = SAVE_OLD + CREATE_OLD + PRIVATE_CODE
PUBLIC_NEW = SAVE_NEW + "from .mobile_product_initial_lot import transaccion_primer_lote_app\n\n\n" + CREATE_NEW + PRIVATE_CODE
PRIVATE_OLD = CREATE_OLD.replace(
    "                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True)\n",
    "                with transaction.atomic():\n"
    "                    producto = form.save(commit=False)\n"
    "                    producto.save()\n"
    "                    _aplicar_distribucion_bodegas_producto(producto, form, usuario=request.user)\n",
) + PRIVATE_CODE

MANAGEMENT_OLD = '''def autorizar_gestion_producto_app(request, empresa, accion):
    if not existing_permission(request, empresa):
        raise PermissionDenied("Original permission denial")
    if accion == "eliminar":
        permitidos = {"motivo"}
    else:
        permitidos = _campos_post(ProductoForm.base_fields)
    return permitidos

def validar_formulario_producto_app(request, form):
    if request.method == "POST" and (
        set(request.POST) - _campos_post(form.fields)
        or any(nombre not in request.POST for _, nombre in form.bodega_stock_fields)
    ):
        raise PermissionDenied("Original body validation")

def render_gestion_producto_app(request, empresa, form, producto_original=None):
    contexto = {
        "producto_actual": producto_original, "mobile_product_editing": edicion,
    }
    return contexto
'''
MANAGEMENT_NEW = '''def autorizar_gestion_producto_app(request, empresa, accion):
    if not existing_permission(request, empresa):
        raise PermissionDenied("Original permission denial")
    if accion == "eliminar":
        permitidos = {"motivo"}
    else:
        permitidos = _campos_post(ProductoForm.base_fields)
        if accion == "crear":
            from .mobile_product_initial_lot import campos_lote_inicial_app
            permitidos |= campos_lote_inicial_app()
    return permitidos

def validar_formulario_producto_app(request, form):
    from .mobile_product_initial_lot import campos_lote_inicial_app, solicita_lote_inicial_app

    alta = not bool(getattr(form.instance, "pk", None))
    primer_lote = alta and solicita_lote_inicial_app(request)
    permitidos = _campos_post(form.fields) | (campos_lote_inicial_app() if alta else set())
    if request.method == "POST" and (
        set(request.POST) - permitidos
        or (not primer_lote and any(nombre not in request.POST for _, nombre in form.bodega_stock_fields))
    ):
        raise PermissionDenied("Original body validation")

def render_gestion_producto_app(request, empresa, form, producto_original=None):
    contexto = {
        "producto_actual": producto_original, "mobile_product_editing": edicion,
        "mobile_initial_lot_available": bool(not edicion and getattr(form, "mobile_initial_lot_available", False)),
        "mobile_initial_lot_selected": bool(not edicion and getattr(form, "mobile_initial_lot_selected", False)),
        "mobile_initial_lot_form": getattr(form, "mobile_initial_lot_form", None) if not edicion else None,
    }
    return contexto
'''


class InitialLotPythonScopeTests(unittest.TestCase):
    def test_public_view_patch_keeps_default_save_and_other_operations_unchanged(self):
        result = overlay.patch_views(PUBLIC_OLD, PUBLIC_OLD, PUBLIC_NEW)
        self.assertEqual(overlay._identity(result), overlay._identity(PUBLIC_NEW))
        self.assertIn(PRIVATE_CODE, result)
        self.assertEqual(overlay.patch_views(result, PUBLIC_OLD, PUBLIC_NEW), result)

    def test_private_view_patch_preserves_inline_atomic_save_and_private_code(self):
        result = overlay.patch_views(PRIVATE_OLD, PUBLIC_OLD, PUBLIC_NEW)
        self.assertIn("with transaction.atomic():\n                    producto = form.save(commit=False)", result)
        self.assertIn("guardar_lote_inicial_app(request, empresa, producto, form)", result)
        self.assertNotIn("def _guardar_producto_formulario", result)
        self.assertIn(PRIVATE_CODE, result)
        self.assertEqual(overlay.patch_views(result, PUBLIC_OLD, PUBLIC_NEW), result)

    def test_private_save_without_original_atomic_or_product_save_is_rejected(self):
        for active in (
            PRIVATE_OLD.replace("with transaction.atomic():", "with transaction.non_atomic():"),
            PRIVATE_OLD.replace("                    producto.save()\n", ""),
        ):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(active, PUBLIC_OLD, PUBLIC_NEW)

    def test_private_inner_exception_swallowing_is_rejected(self):
        active = PRIVATE_OLD.replace(
            "                    _aplicar_distribucion_bodegas_producto(producto, form, usuario=request.user)\n",
            "                    try:\n"
            "                        _aplicar_distribucion_bodegas_producto(producto, form, usuario=request.user)\n"
            "                    except ValidationError:\n"
            "                        pass\n",
        )
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_views(active, PUBLIC_OLD, PUBLIC_NEW)

    def test_private_decorator_binding_collision_is_rejected_without_clobbering(self):
        for addition in ("transaccion_primer_lote_app = object()\n", "from unrelated import helper as transaccion_primer_lote_app\n"):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(addition + PRIVATE_OLD, PUBLIC_OLD, PUBLIC_NEW)

    def test_public_change_outside_product_creation_is_rejected(self):
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_views(PRIVATE_OLD, PUBLIC_OLD, PUBLIC_NEW.replace('return "UNCHANGED"', 'return "FISCAL_CHANGE"'))

    def test_management_accepts_only_precise_additions_not_permission_changes(self):
        self.assertEqual(overlay.patch_management(MANAGEMENT_OLD, MANAGEMENT_OLD, MANAGEMENT_NEW), MANAGEMENT_NEW)
        self.assertEqual(overlay.patch_management(MANAGEMENT_NEW, MANAGEMENT_OLD, MANAGEMENT_NEW), MANAGEMENT_NEW)
        for updated in (
            MANAGEMENT_NEW.replace("if not existing_permission(request, empresa):", "if False:"),
            MANAGEMENT_NEW.replace('if accion == "crear":', 'if accion != "eliminar":'),
            MANAGEMENT_NEW.replace("or (not primer_lote and any(", "or (False and any("),
            MANAGEMENT_NEW.replace('bool(not edicion and getattr(form, "mobile_initial_lot_available", False))', "True"),
        ):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_management(MANAGEMENT_OLD, MANAGEMENT_OLD, updated)
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_management(MANAGEMENT_OLD + "\n# operator edit\n", MANAGEMENT_OLD, MANAGEMENT_NEW)


class InitialLotOverlaySafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="initial-lot-overlay-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active = self.root / "active"
        self.active.mkdir()
        self.files = {name: ("# reviewed " + name + "\n").encode() for name in overlay.RUNTIME_FILES}
        for name in overlay.EXISTING_FILES:
            write(self.active / name, b"# previous source\n")
        write(self.active / "core/private_policy.py", b"PRIVATE_ACCESS_POLICY = True\n")

    def test_template_preserves_four_previous_asset_urls_and_adds_only_two_new_ones(self):
        result = overlay.version_initial_lot_template(FORM, COMMIT)
        old_prefix = "facturacion/product-creation/" + overlay.BASE_COMMIT + "/"
        new_prefix = "facturacion/product-initial-lot/" + COMMIT + "/"
        self.assertEqual(result.count(old_prefix), 4)
        self.assertEqual(result.count(new_prefix), 2)
        self.assertNotIn("product-creation/" + COMMIT, result)
        self.assertEqual(overlay.version_initial_lot_template(result, COMMIT), result)

    def test_template_missing_ambiguous_or_foreign_version_asset_is_rejected(self):
        for text in (FORM + FORM, FORM.replace("mobile_product_initial_lot.js", "unknown.js"),
                     overlay.version_initial_lot_template(FORM, COMMIT).replace(COMMIT, "d" * 40)):
            with self.subTest(text=text[:30]), self.assertRaises(overlay.OverlayError):
                overlay.version_initial_lot_template(text, COMMIT)

    def test_apply_only_seven_files_is_idempotent_and_preserves_private_policy(self):
        overlay.apply_overlay(self.active, self.files)
        first = snapshot(self.active)
        overlay.apply_overlay(self.active, self.files)
        self.assertEqual(snapshot(self.active), first)
        self.assertEqual(len(overlay.RUNTIME_FILES), 7)
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), b"PRIVATE_ACCESS_POLICY = True\n")

    def test_invalid_payload_or_path_is_rejected_before_any_write(self):
        before = snapshot(self.active)
        variants = (
            {**self.files, "../outside.py": b"OUTSIDE=1\n"},
            {name: value for name, value in self.files.items() if name != overlay.VIEW_FILE},
            {**self.files, overlay.VIEW_FILE: b"invalid python !!!"},
        )
        for values in variants:
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, values)
            self.assertEqual(snapshot(self.active), before)

    def test_existing_new_file_is_never_replaced_with_different_contents(self):
        name = overlay.NEW_FILES[0]
        write(self.active / name, b"PRIVATE_NEW_MODULE = True\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.apply_overlay(self.active, self.files)
        self.assertEqual(snapshot(self.active), before)

    def test_full_private_overlay_build_and_roundtrip_are_read_only_and_precise(self):
        base_form = FORM.replace("<link href=\"{% static 'facturacion/mobile_product_initial_lot.css' %}\">\n", "").replace(
            "<script src=\"{% static 'facturacion/mobile_product_initial_lot.js' %}\"></script>\n", "",
        )
        baseline = {overlay.VIEW_FILE: PUBLIC_OLD.encode(), overlay.MANAGEMENT_FILE: MANAGEMENT_OLD.encode(),
                    overlay.FORM_TEMPLATE: base_form.encode()}
        target = {**self.files, overlay.VIEW_FILE: PUBLIC_NEW.encode(), overlay.MANAGEMENT_FILE: MANAGEMENT_NEW.encode(),
                  overlay.FORM_TEMPLATE: FORM.encode()}
        write(self.active / overlay.VIEW_FILE, PRIVATE_OLD.encode())
        write(self.active / overlay.MANAGEMENT_FILE, MANAGEMENT_OLD.encode())
        write(self.active / overlay.FORM_TEMPLATE, overlay.version_product_template(base_form, overlay.BASE_COMMIT).encode())
        before = snapshot(self.active)
        with patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                          (baseline if commit == overlay.BASE_COMMIT else target)[name]):
            files = overlay.build_overlay(self.active, self.root, COMMIT)
            self.assertEqual(snapshot(self.active), before)
            self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
            self.assertIn(PRIVATE_CODE.encode(), files[overlay.VIEW_FILE])
            self.assertNotIn(b"def _guardar_producto_formulario", files[overlay.VIEW_FILE])
            overlay.apply_overlay(self.active, files)
            self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), files)

    def test_symlinked_new_runtime_file_is_not_followed(self):
        external = self.root / "outside.py"
        write(external, b"EXTERNAL_PRIVATE = True\n")
        link = self.active / overlay.NEW_FILES[0]
        try:
            link.symlink_to(external)
        except OSError:
            self.skipTest("Symbolic links require platform privileges; rechecked on Linux")
        with self.assertRaises(overlay.OverlayError):
            overlay.apply_overlay(self.active, self.files)
        self.assertEqual(external.read_bytes(), b"EXTERNAL_PRIVATE = True\n")


class InitialLotDeploymentSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="initial-lot-release-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.live, self.releases, self.backups, self.dropins = [self.root/name for name in ("source", "releases", "backups", "service.d")]
        self.active = self.releases / "previous"
        for path in (self.live, self.active, self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "synthetic.env"
        write(self.env, b"SYNTHETIC_ONLY=1\n")
        self.files = {name: ("# reviewed " + name + "\n").encode() for name in overlay.RUNTIME_FILES}
        for name in overlay.EXISTING_FILES:
            write(self.active / name, b"# original source\n")
        for name in deployment.CODE_ROOTS:
            write(self.active / name / "private_preserved.py", b"PRIVATE_ACTIVE_SOURCE = True\n")
        self.values = {"WorkingDirectory": str(self.active), "MainPID": "1234", "User": "synthetic", "Group": "synthetic"}
        for name, value in (("LIVE", self.live), ("RELEASES", self.releases), ("BACKUPS", self.backups), ("ENV_FILE", self.env)):
            self.mock(name, value)
        self.mock("deployment_lock", return_value=nullcontext())
        self.mock("property_value", side_effect=lambda name: self.values[name])
        self.mock("state", return_value="active")
        self.mock("process_cwd", return_value=self.active)
        self.mock("healthy", return_value=True)
        self.mock("http_status", side_effect=lambda path: 403 if "whatsapp" in path else 302)
        self.mock("choose_dropin", return_value=self.dropins / "z-app-search-test.conf")
        self.build = self.mock("build_overlay", return_value=self.files)
        self.copy = self.mock("copy_release", side_effect=lambda source, destination: shutil.copytree(source, destination))
        self.mock("apply_overlay", side_effect=lambda destination, files: [write(destination/name, content) for name, content in files.items()])
        self.check = self.mock("source_check")
        self.activate = self.mock("activate_pwa", return_value=dict.fromkeys(deployment.CHECK_ROUTES, 302))
        self.shared = self.root / "shared-static"
        self.shared.mkdir()
        self.mock("verify_shared_static", return_value=(self.shared, {}))
        self.publish = self.mock("publish_static", return_value={"prefix": overlay.static_prefix(COMMIT), "created": True, "files": {}})
        self.public_check = self.mock("check_public_static")
        self.mock("build_opener", side_effect=AssertionError("No HTTPS in deployment test"))
        self.mock("run", side_effect=AssertionError("No process execution in deployment test"))
        patch_root = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        patch_root.start()
        self.addCleanup(patch_root.stop)
        disk = patch.object(deployment.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**10, 0, 10**10))
        disk.start()
        self.addCleanup(disk.stop)
        self.output = io.StringIO()
        stdout = patch("sys.stdout", self.output)
        stdout.start()
        self.addCleanup(stdout.stop)

    def mock(self, name, *args, **kwargs):
        update = patch.object(deployment, name, *args, **kwargs)
        result = update.start()
        self.addCleanup(update.stop)
        return result

    def test_dry_run_has_no_copy_static_publication_or_activation(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT, dry_run=True)
        self.assertEqual(json.loads(self.output.getvalue())["status"], "REVIEWED_OVERLAY_READY")
        self.copy.assert_not_called()
        self.publish.assert_not_called()
        self.public_check.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_success_preserves_every_other_file_and_original_active_release(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "DEPLOY_OK")
        self.assertEqual(set(result["changed_files"]), set(overlay.RUNTIME_FILES))
        candidate = Path(result["release"])
        for name, value in before.items():
            if name not in self.files:
                self.assertEqual((candidate / name).read_bytes(), value)
        self.assertEqual(snapshot(self.active), before)
        self.publish.assert_called_once()
        self.public_check.assert_called_once()
        self.activate.assert_called_once()
        for flag in ("migrations", "collectstatic", "legacy_shared_static_changed", "account_or_permission_change", "web_or_fiscal_logic_changed"):
            self.assertFalse(result[flag])

    def test_source_validation_failure_does_not_publish_static_or_activate(self):
        self.check.side_effect = deployment.DeploymentError("Synthetic source validation failure")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.publish.assert_not_called()
        self.activate.assert_not_called()

    def test_concurrent_pid_change_blocks_activation(self):
        self.check.side_effect = lambda *args: self.values.update(MainPID="9876")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()

    def test_public_static_mismatch_does_not_activate_candidate(self):
        self.public_check.side_effect = deployment.DeploymentError("Synthetic HTTPS mismatch")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.publish.assert_called_once()
        self.activate.assert_not_called()


class InitialLotStaticSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="initial-lot-static-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.shared = self.root / "staticfiles"
        self.shared.mkdir()
        self.files = {name: ("/* reviewed " + name + " */\n").encode() for name in overlay.RUNTIME_FILES}
        write(self.shared / "facturacion/product-creation/previous/mobile_product_scanner.js", b"PREVIOUS_SCANNER_MUST_STAY\n")
        write(self.shared / "facturacion/mobile_product_management.css", b"PC_SHARED_CSS_MUST_STAY\n")

    def test_only_two_new_versioned_assets_are_added(self):
        before = snapshot(self.shared)
        result = deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertTrue(result["created"])
        after = snapshot(self.shared)
        added = set(after) - set(before)
        self.assertEqual(len(added), 2)
        self.assertTrue(all(name.startswith(overlay.static_prefix(COMMIT)) for name in added))
        for name, value in before.items():
            self.assertEqual(after[name], value)

    def test_existing_exact_version_is_idempotent(self):
        deployment.publish_static(self.shared, COMMIT, self.files)
        before = snapshot(self.shared)
        self.assertFalse(deployment.publish_static(self.shared, COMMIT, self.files)["created"])
        self.assertEqual(snapshot(self.shared), before)

    def test_collision_does_not_replace_a_versioned_asset(self):
        deployment.publish_static(self.shared, COMMIT, self.files)
        relative = next(iter(overlay.STATIC_FILES.values()))
        write(self.shared / overlay.static_prefix(COMMIT) / relative, b"OPERATOR_CHANGE\n")
        before = snapshot(self.shared)
        with self.assertRaises(deployment.DeploymentError):
            deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertEqual(snapshot(self.shared), before)

    def test_invalid_commit_has_no_static_writes(self):
        before = snapshot(self.shared)
        for commit in (None, "main", "A" * 40, "../escape"):
            with self.assertRaises((deployment.DeploymentError, overlay.OverlayError)):
                deployment.publish_static(self.shared, commit, self.files)
        self.assertEqual(snapshot(self.shared), before)
