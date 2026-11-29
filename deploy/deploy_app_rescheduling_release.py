#!/usr/bin/env python3
"""Deploy the reviewed start/end rescheduling fix over the actual active release.

Linux/root only. No migrations, collectstatic, data, secrets or CRM timer changes.
Never activates the older source checkout directly. Stops on unknown code.
"""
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
    from .app_rescheduling_overlay import FIX_COMMIT, OverlayError, RUNTIME_FILES, apply_overlay, build_overlay
    from .deploy_app_search_release import APP_ROUTES, DROPINS, choose_dropin, deployment_lock, process_cwd
    from .deploy_virtual_appointments_release import code_snapshot
    from .deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, WEB, TIMER, DeploymentError,
        activate, copy_release, healthy, http_status, inside, property_value, run, state,
    )
except ImportError:
    from app_rescheduling_overlay import FIX_COMMIT, OverlayError, RUNTIME_FILES, apply_overlay, build_overlay
    from deploy_app_search_release import APP_ROUTES, DROPINS, choose_dropin, deployment_lock, process_cwd
    from deploy_virtual_appointments_release import code_snapshot
    from deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, WEB, TIMER, DeploymentError,
        activate, copy_release, healthy, http_status, inside, property_value, run, state,
    )


CHECK_ROUTES = (*APP_ROUTES, *(path.replace("/citas/app/", "/citas/") for path in APP_ROUTES))


def snapshot(root):
    return {name: (root / name).read_bytes() if (root / name).is_file() else None for name in RUNTIME_FILES}


def django_rescheduling_check(release, user, group):
    service = [
        "systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release),
        "--property=EnvironmentFile=" + str(ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group,
        str(LIVE / ".venv/bin/python"),
    ]
    run("Comprobar Django en la copia", service + ["manage.py", "check"])
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace;"
        "from django.template.loader import get_template,render_to_string;from crm import views,mobile_rescheduling;"
        f"expected=Path({str(release)!r});"
        "assert Path(views.__file__).resolve()==expected/'crm/views.py';"
        "assert Path(mobile_rescheduling.__file__).resolve()==expected/'crm/mobile_rescheduling.py';"
        "assert hasattr(mobile_rescheduling,'ReagendarCitaAppForm');"
        "assert Path(get_template('crm/agenda_mobile.html').origin.name).resolve()==expected/'crm/templates/crm/agenda_mobile.html';"
        "assert Path(get_template('crm/mobile_rescheduling.html').origin.name).resolve()==expected/'crm/templates/crm/mobile_rescheduling.html';"
        "print('APP_RESCHEDULING_RUNTIME_OK')"
    )
    if "APP_RESCHEDULING_RUNTIME_OK" not in run("Verificar reagendado de app", service + ["-c", code]):
        raise DeploymentError("La copia no cargo el reagendado revisado.")


def activate_rescheduling(release, active, dropin, timer_before, webhook_before, routes_before):
    activate(release, dropin, timer_before, webhook_before, commit=FIX_COMMIT)
    routes_after = {path: http_status(path) for path in CHECK_ROUTES}
    if routes_after == routes_before:
        return routes_after
    expected = f"# Commit {FIX_COMMIT}\n[Service]\nWorkingDirectory={release}\n"
    if dropin.is_symlink() or dropin.read_text(encoding="utf-8") != expected:
        raise DeploymentError("Una ruta fallo y el override cambio; requiere revision del servicio.")
    dropin.unlink()
    run("Restaurar configuracion anterior", ["systemctl", "daemon-reload"])
    run("Restaurar proceso anterior", ["systemctl", "restart", WEB])
    restored = healthy() and Path(property_value("WorkingDirectory")) == active
    raise DeploymentError(f"Una ruta de app fallo. Version anterior restaurada: {restored}.")


def deploy():
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise DeploymentError("Este actualizador requiere Linux y usuario root.")
    for root in (LIVE, RELEASES, BACKUPS, DROPINS):
        if root.is_symlink() or root.resolve() != root:
            raise DeploymentError("Un directorio de despliegue no es una ruta segura.")
    with deployment_lock():
        active = inside(Path(property_value("WorkingDirectory")), RELEASES)
        pid = int(property_value("MainPID"))
        if state(WEB) != "active" or not ENV_FILE.is_file() or pid <= 0 or process_cwd(pid) != active or not healthy():
            raise DeploymentError("El proceso activo no supero las comprobaciones previas; no se modifico.")
        files = build_overlay(active, LIVE)
        original = snapshot(active)
        original_code = code_snapshot(active)
        if all(original[name] == content for name, content in files.items()):
            print(json.dumps({"status": "ALREADY_ACTIVE", "release": str(active), "app_rescheduling_commit": FIX_COMMIT}))
            return
        timer_before = state(TIMER)
        webhook_before = http_status("/integraciones/whatsapp/webhook/")
        routes_before = {path: http_status(path) for path in CHECK_ROUTES}
        if any(not 200 <= status < 400 for status in routes_before.values()):
            raise DeploymentError("Una ruta de app ya falla; no se modifico el servicio.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        release = RELEASES / f"app-rescheduling-{stamp}-{FIX_COMMIT[:8]}"
        backup = BACKUPS / f"app-rescheduling-{stamp}-{FIX_COMMIT[:8]}"
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace("-app-search-", "-app-rescheduling-"))
        if release.exists() or backup.exists() or dropin.exists() or dropin.is_symlink():
            raise DeploymentError("La version, respaldo u override ya existen; no se sobrescribio.")
        user, group = property_value("User") or "root", property_value("Group") or "root"
        copy_release(active, release)
        if code_snapshot(release) != original_code or code_snapshot(active) != original_code:
            raise DeploymentError("El codigo activo cambio durante la copia; no se activo.")
        apply_overlay(release, files, LIVE)
        django_rescheduling_check(release, user, group)
        expected_code = {**original_code, **{name: hashlib.sha256(content).hexdigest() for name, content in files.items()}}
        if code_snapshot(release) != expected_code:
            raise DeploymentError("La copia cambio fuera de los seis archivos revisados; no se activo.")
        # Concurrent edits or activation invalidate this exact reviewed snapshot.
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or snapshot(active) != original
                or build_overlay(active, LIVE) != files or code_snapshot(active) != original_code):
            raise DeploymentError("La version activa cambio; no se activo la copia.")
        backup.mkdir(parents=True, mode=0o700)
        manifest = {
            "previous_release": str(active), "release": str(release), "app_rescheduling_commit": FIX_COMMIT,
            "changed_files": sorted(files), "dropin": str(dropin), "timer_before": timer_before,
            "migrations": False, "shared_static_changed": False,
        }
        for name in files:
            old = active / name
            if old.is_file():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(old, saved)
        (backup / "deployment.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        routes_after = activate_rescheduling(release, active, dropin, timer_before, webhook_before, routes_before)
        result = {**manifest, "status": "DEPLOY_OK", "backup": str(backup), "web": state(WEB),
                  "app_routes": routes_after, "app_routes_unchanged": routes_after == routes_before}
        (backup / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        deploy()
    except (DeploymentError, OverlayError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (DeploymentError, OverlayError)) else "Comprobacion fallida; revisar rutas y servicio sin publicar credenciales."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)
