#!/usr/bin/env python3
"""Deploy the optional combined APP product/first lot using its active pipeline."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import build_opener

try:
    from .mobile_product_initial_lot_overlay import (
        OverlayError, RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, checked_commit, static_prefix,
    )
    from .deploy_mobile_product_creation_release import source_check as previous_product_source_check
    from .deploy_pwa_patient_fixes_release import CODE_ROOTS
    from .deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release, source_check as pwa_source_check
    from .deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from .deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError, NoRedirect,
        healthy, http_status, inside, property_value, run, state,
    )
except ImportError:
    from mobile_product_initial_lot_overlay import (
        OverlayError, RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, checked_commit, static_prefix,
    )
    from deploy_mobile_product_creation_release import source_check as previous_product_source_check
    from deploy_pwa_patient_fixes_release import CODE_ROOTS
    from deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release, source_check as pwa_source_check
    from deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError, NoRedirect,
        healthy, http_status, inside, property_value, run, state,
    )


def code_snapshot(root):
    """Include the new license/readme bytes as well as every original code file."""
    result = {}
    for name in CODE_ROOTS:
        directory = root / name
        if directory.is_symlink():
            raise DeploymentError("Una carpeta de código es un enlace inesperado.")
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            if path.suffix not in {".py", ".html", ".js", ".css", ".txt", ".md"}:
                continue
            if path.is_symlink():
                raise DeploymentError("Un archivo de código es un enlace inesperado.")
            if path.is_file():
                result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def snapshot(root):
    return {name: (root / name).read_bytes() if (root / name).is_file() else None for name in RUNTIME_FILES}


def _safe_directory(path, *, missing=False):
    if path.is_symlink() or (path.exists() and (not path.is_dir() or path.resolve(strict=True) != path)):
        raise DeploymentError("Una carpeta de recursos estáticos no es segura.")
    if not path.exists() and not missing:
        raise DeploymentError("Falta una carpeta de recursos estáticos requerida.")


def _static_destination(shared, commit):
    checked_commit(commit)
    _safe_directory(shared)
    current = shared
    for part in ("facturacion", "product-initial-lot", commit):
        current = current / part
        _safe_directory(current, missing=True)
    return current


def verify_shared_static(active, commit, files):
    """Read-only preflight; no collectstatic and no changes to legacy assets."""
    prefix = static_prefix(commit)
    root, original = active / "staticfiles", LIVE / "staticfiles"
    if not root.is_symlink() or root.resolve(strict=True) != original.resolve(strict=True):
        raise DeploymentError("No se conservan los recursos estáticos compartidos de la versión activa.")
    shared = root.resolve(strict=True)
    destination = _static_destination(shared, commit)
    assets = {relative: files[source] for source, relative in STATIC_FILES.items()}
    if destination.exists():
        observed = {}
        for path in destination.rglob("*"):
            if path.is_symlink() or (not path.is_dir() and not path.is_file()):
                raise DeploymentError("La versión de recursos contiene enlaces o archivos especiales.")
            if path.is_file():
                observed[path.relative_to(destination).as_posix()] = path.read_bytes()
        if observed != assets:
            raise DeploymentError("La carpeta estática del commit ya existe con contenido diferente o incompleto.")
    if not prefix.endswith(commit + "/"):
        raise DeploymentError("El prefijo de recursos no es el del commit revisado.")
    return shared, assets


def publish_static(shared, commit, files):
    """Append one unused version directory; never overwrite a shared file.

    Exclusive directory/file creation prevents collisions. The new URLs are
    unused until the separate service activation, after every byte is checked.
    On failure the unused partial directory is retained for manual review.
    """
    destination = _static_destination(shared, commit)
    assets = {relative: files[source] for source, relative in STATIC_FILES.items()}
    if destination.exists():
        if any(path.is_symlink() or (not path.is_dir() and not path.is_file())
               for path in destination.rglob("*")):
            raise DeploymentError("La carpeta estática contiene enlaces o archivos especiales.")
        observed = {path.relative_to(destination).as_posix(): path.read_bytes()
                    for path in destination.rglob("*") if path.is_file() and not path.is_symlink()}
        if any(path.is_symlink() for path in destination.rglob("*")) or observed != assets:
            raise DeploymentError("No se sobrescribió una carpeta estática existente diferente.")
        created = False
    else:
        for directory in (shared / "facturacion", shared / "facturacion/product-initial-lot"):
            _safe_directory(directory, missing=True)
            directory.mkdir(exist_ok=True, mode=0o755)
            _safe_directory(directory)
        destination.mkdir(mode=0o755)  # Exclusive: never replace even an empty directory.
        created = True
        for relative, content in assets.items():
            path = destination / relative
            for parent in reversed(path.parents):
                if parent == destination or destination in parent.parents:
                    _safe_directory(parent, missing=True)
                    parent.mkdir(exist_ok=True, mode=0o755)
                    _safe_directory(parent)
            with path.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            path.chmod(0o644)
    for relative, content in assets.items():
        path = destination / relative
        if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
            raise DeploymentError("No se pudieron verificar los recursos publicados del commit.")
    return {"prefix": static_prefix(commit), "created": created,
            "files": {name: hashlib.sha256(value).hexdigest() for name, value in assets.items()}}


def check_public_static(commit, files):
    """Check exact public bytes before any process starts using the new URLs."""
    opener = build_opener(NoRedirect)
    for source, relative in STATIC_FILES.items():
        expected = files[source]
        url = "https://dvsolutionshn.com/static/" + static_prefix(commit) + relative
        try:
            with opener.open(url, timeout=10) as response:
                if response.status != 200 or response.read(len(expected) + 1) != expected:
                    raise DeploymentError("Un recurso de producto no coincide en HTTPS; no se activó la versión.")
                mime = response.headers.get_content_type()
                if relative.endswith(".css") and mime != "text/css":
                    raise DeploymentError("El CSS móvil no se sirve con el tipo esperado.")
                if relative.endswith(".js") and mime not in {"application/javascript", "text/javascript", "application/x-javascript"}:
                    raise DeploymentError("El lector móvil no se sirve como JavaScript.")
        except DeploymentError:
            raise
        except Exception:
            raise DeploymentError("No se pudieron verificar los recursos de producto por HTTPS.") from None


def source_check(release, user, group, commit):
    previous_product_source_check(release, user, group, "9c7cdba35ddd587d6473f24bac6c1f7b9322d3f5")
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release),
        "--property=EnvironmentFile=" + str(ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group,
        str(LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace;"
        "from django.db import connection;from django.template.loader import get_template;"
        "from facturacion import forms,views,mobile_product_initial_lot as initial;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(initial.__file__).resolve()==expected/'facturacion/mobile_product_initial_lot.py';"
        "assert Path(views.__file__).resolve()==expected/'facturacion/views.py';"
        "assert callable(views._crear_lote_con_movimiento_inicial);"
        "assert issubclass(initial.PrimerLoteProductoAppForm,forms.RegistrarLoteInventarioForm);"
        "name='facturacion/mobile_product_initial_lot.html';"
        "assert Path(get_template(name).origin.name).resolve()==expected/'facturacion/templates'/name;"
        "template=get_template('facturacion/mobile_product_form.html').template.source;"
        "assert all(prefix+x in template for x in ('mobile_product_initial_lot.css','mobile_product_initial_lot.js'));"
        "slugs=('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos');"
        "user=SimpleNamespace(is_authenticated=False);request=SimpleNamespace(user=user);"
        "guard=lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('Unexpected database access'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in slugs:\n"
        "  company=SimpleNamespace(slug=slug,activa=True,tipo_solucion='clinica')\n"
        "  assert initial.puede_registrar_lote_inicial_app(request,company) is False\n"
        "print('MOBILE_PRODUCT_INITIAL_LOT_RUNTIME_OK')\n"
    )
    result = run("Verificar alta combinada y rechazo sin consultas", service + ["-c", code])
    if "MOBILE_PRODUCT_INITIAL_LOT_RUNTIME_OK" not in result:
        raise DeploymentError("La copia no cargó los componentes del primer lote revisados.")

def deploy(commit, *, dry_run=False):
    checked_commit(commit)
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise DeploymentError("Este despliegue requiere Linux y root.")
    for root in (RELEASES, BACKUPS, LIVE):
        if root.is_symlink() or root.resolve() != root:
            raise DeploymentError("Un directorio de despliegue no es seguro.")
    with deployment_lock():
        active = inside(Path(property_value("WorkingDirectory")), RELEASES)
        pid = int(property_value("MainPID"))
        if state(WEB) != "active" or not ENV_FILE.is_file() or pid <= 0 or process_cwd(pid) != active or not healthy():
            raise DeploymentError("La versión activa no superó las comprobaciones previas.")
        files, original = build_overlay(active, LIVE, commit), snapshot(active)
        shared, _ = verify_shared_static(active, commit, files)
        if all(original[name] == content for name, content in files.items()):
            if not _static_destination(shared, commit).is_dir():
                raise DeploymentError("La versión activa no tiene sus recursos estáticos completos.")
            print(json.dumps({"status": "ALREADY_ACTIVE", "release": str(active), "commit": commit}))
            return
        if dry_run:
            print(json.dumps({"status": "REVIEWED_OVERLAY_READY", "active": str(active), "commit": commit,
                "files": {name: hashlib.sha256(value).hexdigest() for name, value in files.items()},
                "static_prefix": static_prefix(commit), "activated": False, "shared_static_written": False}))
            return
        original_code = code_snapshot(active)
        timer_before, webhook_before = state(TIMER), http_status("/integraciones/whatsapp/webhook/")
        routes_before = {path: http_status(path) for path in CHECK_ROUTES}
        if any(not 200 <= status < 400 for status in routes_before.values()):
            raise DeploymentError("Una ruta de app o PC ya falla; no se modificó el servicio.")
        if shutil.disk_usage(RELEASES).free < 512 * 1024 * 1024:
            raise DeploymentError("Hay menos de 512 MiB libres; no se preparó otra copia.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        release, backup = (root / f"mobile-product-initial-lot-{stamp}-{commit[:8]}" for root in (RELEASES, BACKUPS))
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace("-app-search-", "-mobile-product-initial-lot-"))
        if dropin.parent.is_symlink() or dropin.parent.resolve() != dropin.parent:
            raise DeploymentError("La carpeta de overrides no es una ruta segura.")
        if release.exists() or backup.exists() or dropin.exists() or dropin.is_symlink():
            raise DeploymentError("La copia, respaldo u override ya existen; no se sobrescribieron.")
        user, group = property_value("User") or "root", property_value("Group") or "root"
        copy_release(active, release)
        if code_snapshot(release) != original_code or code_snapshot(active) != original_code:
            raise DeploymentError("El código activo cambió durante la copia; no se activó.")
        apply_overlay(release, files)
        source_check(release, user, group, commit)
        expected_code = {**original_code, **{name: hashlib.sha256(value).hexdigest() for name, value in files.items()}}
        if code_snapshot(release) != expected_code:
            raise DeploymentError("La copia cambió fuera de los archivos móviles de productos revisados.")
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or snapshot(active) != original
                or build_overlay(active, LIVE, commit) != files or code_snapshot(active) != original_code):
            raise DeploymentError("La versión activa cambió; no se activó la copia.")
        verify_shared_static(active, commit, files)
        backup.mkdir(parents=True, mode=0o700)
        manifest = {"previous_release": str(active), "release": str(release), "commit": commit,
            "changed_files": sorted(files), "dropin": str(dropin), "timer_before": timer_before,
            "migrations": False, "collectstatic": False, "legacy_shared_static_changed": False,
            "static_prefix": static_prefix(commit), "account_or_permission_change": False,
            "web_or_fiscal_logic_changed": False, "static_rollback": "Unused version directory retained; no legacy assets replaced"}
        for name in files:
            old = active / name
            if old.is_file():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(old, saved)
        (backup / "deployment.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        published = publish_static(shared, commit, files)
        check_public_static(commit, files)
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or code_snapshot(active) != original_code
                or code_snapshot(release) != expected_code):
            raise DeploymentError("La versión activa cambió antes de activar; los recursos nuevos quedaron sin uso.")
        routes_after = activate_pwa(release, active, dropin, timer_before, webhook_before, routes_before, commit)
        result = {**manifest, "status": "DEPLOY_OK", "backup": str(backup), "web": state(WEB),
            "app_and_pc_routes": routes_after, "routes_unchanged": routes_after == routes_before,
            "unrelated_active_code_preserved": True, "published_static": published}
        (backup / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="Full reviewed commit SHA")
    parser.add_argument("--dry-run", action="store_true", help="Validate only; no copy, static publication or restart")
    options = parser.parse_args()
    try:
        deploy(options.commit, dry_run=options.dry_run)
    except (DeploymentError, OverlayError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (DeploymentError, OverlayError)) else "Comprobación fallida; no publicar datos o credenciales."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)

