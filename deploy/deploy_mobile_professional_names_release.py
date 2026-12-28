#!/usr/bin/env python3
"""Deploy only the configured professional label in the four-clinic APP."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

try:
    from .mobile_professional_names_overlay import BASE_COMMIT, OverlayError, RUNTIME_FILES, apply_overlay, build_overlay, checked_commit
    from .deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release
    from .deploy_mobile_product_initial_lot_release import source_check as previous_initial_source_check
    from .deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from .deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError,
        healthy, http_status, inside, property_value, run, state,
    )
except ImportError:
    from mobile_professional_names_overlay import BASE_COMMIT, OverlayError, RUNTIME_FILES, apply_overlay, build_overlay, checked_commit
    from deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release
    from deploy_mobile_product_initial_lot_release import source_check as previous_initial_source_check
    from deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError,
        healthy, http_status, inside, property_value, run, state,
    )

CODE_ROOTS = ("crm", "clinica", "core", "facturacion", "contabilidad", "rrhh",
              "config", "deploy", "integraciones", "tecnicentro", "onix_mobile",
              "marketing", "mero", "tools")


def code_snapshot(root):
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


def source_check(release, user, group):
    previous_initial_source_check(release, user, group, BASE_COMMIT)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release),
        "--property=EnvironmentFile=" + str(ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group,
        str(LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace;"
        "from django.db import connection;from crm import mobile_professional_names as labels;"
        f"expected=Path({str(release)!r});"
        "assert Path(labels.__file__).resolve()==expected/'crm/mobile_professional_names.py';"
        "slugs=('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos');"
        "guard=lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('Unexpected database access'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in slugs:\n"
        "  company=SimpleNamespace(pk=7,slug=slug)\n"
        "  sentinel=object()\n"
        "  field=SimpleNamespace(queryset=sentinel,label_from_instance=lambda professional:'Dr. Luis Gonzales')\n"
        "  form=SimpleNamespace(empresa=company,fields={'profesional_salud':field})\n"
        "  professional=SimpleNamespace(pk=19,empresa_id=7,nombre='Dr. Luis Gonzalez')\n"
        "  assert labels.respetar_nombre_profesional_app(form,company) is True\n"
        "  assert field.label_from_instance(professional)==professional.nombre and field.queryset is sentinel\n"
        "  original_callback=field.label_from_instance\n"
        "  assert labels.respetar_nombre_profesional_app(form,company) is True and field.label_from_instance is original_callback\n"
        "  assert labels.respetar_nombre_profesional_app(SimpleNamespace(empresa=company,fields={}),company) is False\n"
        " outsider=SimpleNamespace(pk=9,slug='outside-authorized-clinics')\n"
        " assert labels.respetar_nombre_profesional_app(SimpleNamespace(empresa=outsider,fields={}),outsider) is False\n"
        "print('MOBILE_PROFESSIONAL_NAMES_RUNTIME_OK')\n"
    )
    result = run("Verificar etiqueta pura, ámbito y ausencia de consultas", service + ["-c", code])
    if "MOBILE_PROFESSIONAL_NAMES_RUNTIME_OK" not in result:
        raise DeploymentError("La copia no cargó la etiqueta móvil revisada.")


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
        if all(original[name] == content for name, content in files.items()):
            print(json.dumps({"status": "ALREADY_ACTIVE", "release": str(active), "commit": commit}))
            return
        if dry_run:
            print(json.dumps({"status": "REVIEWED_OVERLAY_READY", "active": str(active), "commit": commit,
                              "files": {name: hashlib.sha256(value).hexdigest() for name, value in files.items()},
                              "activated": False}))
            return
        original_code = code_snapshot(active)
        timer_before, webhook_before = state(TIMER), http_status("/integraciones/whatsapp/webhook/")
        routes_before = {path: http_status(path) for path in CHECK_ROUTES}
        if any(not 200 <= status < 400 for status in routes_before.values()):
            raise DeploymentError("Una ruta de app o PC ya falla; no se modificó el servicio.")
        # No cleanup/delete is attempted. Both validated copies are retained.
        if shutil.disk_usage(RELEASES).free < 512 * 1024 * 1024:
            raise DeploymentError("Hay menos de 512 MiB libres; no se preparó otra copia.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        release = RELEASES / f"mobile-professional-names-{stamp}-{commit[:8]}"
        backup = BACKUPS / f"mobile-professional-names-{stamp}-{commit[:8]}"
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace("-app-search-", "-mobile-professional-names-"))
        if dropin.parent.is_symlink() or dropin.parent.resolve() != dropin.parent:
            raise DeploymentError("La carpeta de overrides no es una ruta segura.")
        if release.exists() or backup.exists() or dropin.exists() or dropin.is_symlink():
            raise DeploymentError("La copia, respaldo u override ya existen; no se sobrescribieron.")
        user, group = property_value("User") or "root", property_value("Group") or "root"
        copy_release(active, release)
        if code_snapshot(release) != original_code or code_snapshot(active) != original_code:
            raise DeploymentError("El código activo cambió durante la copia; no se activó.")
        apply_overlay(release, files)
        source_check(release, user, group)
        expected_code = {**original_code, **{name: hashlib.sha256(value).hexdigest() for name, value in files.items()}}
        if code_snapshot(release) != expected_code:
            raise DeploymentError("La copia cambió fuera de los dos archivos de etiquetas móviles revisados.")
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or snapshot(active) != original
                or build_overlay(active, LIVE, commit) != files or code_snapshot(active) != original_code):
            raise DeploymentError("La versión activa cambió; no se activó la copia.")
        backup.mkdir(parents=True, mode=0o700)
        manifest = {"previous_release": str(active), "release": str(release), "commit": commit,
            "changed_files": sorted(files), "dropin": str(dropin), "timer_before": timer_before,
            "migrations": False, "collectstatic": False, "shared_static_changed": False, "professional_data_rewritten": False, "account_or_permission_change": False, "web_or_fiscal_logic_changed": False}
        for name in files:
            old = active / name
            if old.is_file():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(old, saved)
        (backup / "deployment.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        routes_after = activate_pwa(release, active, dropin, timer_before, webhook_before, routes_before, commit)
        result = {**manifest, "status": "DEPLOY_OK", "backup": str(backup), "web": state(WEB),
            "app_and_pc_routes": routes_after, "routes_unchanged": routes_after == routes_before,
            "unrelated_active_code_preserved": True}
        (backup / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="Full reviewed commit SHA")
    parser.add_argument("--dry-run", action="store_true", help="Validate active overlay only; no copy/restart")
    options = parser.parse_args()
    try:
        deploy(options.commit, dry_run=options.dry_run)
    except (DeploymentError, OverlayError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (DeploymentError, OverlayError)) else "Comprobación fallida; no publicar datos o credenciales."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)
