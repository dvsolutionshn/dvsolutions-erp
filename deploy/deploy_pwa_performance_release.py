#!/usr/bin/env python3
"""Deploy the reviewed four-clinic PWA reads over a copy of the active release.

No migrations, collectstatic, Nginx, financial logic, accounts or CRM timers.
Requires an explicit tested commit; refuses concurrent or unfamiliar source.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

try:
    from .pwa_performance_overlay import OverlayError, RUNTIME_FILES, apply_overlay, build_overlay
    from .deploy_app_search_release import APP_ROUTES, choose_dropin, deployment_lock, process_cwd
    from .deploy_virtual_appointments_release import code_snapshot
    from .deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError,
        activate, copy_owned, healthy, http_status, inside, property_value, run, state,
    )
except ImportError:
    from pwa_performance_overlay import OverlayError, RUNTIME_FILES, apply_overlay, build_overlay
    from deploy_app_search_release import APP_ROUTES, choose_dropin, deployment_lock, process_cwd
    from deploy_virtual_appointments_release import code_snapshot
    from deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError,
        activate, copy_owned, healthy, http_status, inside, property_value, run, state,
    )

CHECK_ROUTES = (*APP_ROUTES, *(path.replace("/citas/app/", "/citas/") for path in APP_ROUTES))


def release_copy_ignores(active):
    original = shutil.ignore_patterns(".git", "__pycache__", "*.pyc")

    def ignore(directory, names):
        skipped = set(original(directory, names))
        # Gunicorn's live IPC endpoint belongs to the old process, not its
        # source. Never copy/delete it or silently ignore other special files.
        if Path(directory) == active and "gunicorn.ctl" in names:
            if stat.S_ISSOCK((active / "gunicorn.ctl").lstat().st_mode):
                skipped.add("gunicorn.ctl")
        return skipped

    return ignore


def copy_release(active, release):
    shutil.copytree(active, release, symlinks=True, copy_function=copy_owned,
                    ignore=release_copy_ignores(active))
    for directory, _, _ in os.walk(release, followlinks=False):
        destination = Path(directory)
        info = (active / destination.relative_to(release)).stat()
        os.chown(destination, info.st_uid, info.st_gid, follow_symlinks=False)
    for name in (".venv", "media", "staticfiles"):
        original, copied = active / name, release / name
        if not original.is_symlink() or not copied.is_symlink() or original.resolve() != copied.resolve():
            raise DeploymentError(f"No se conservó el enlace compartido {name}.")


def snapshot(root):
    return {name: (root / name).read_bytes() if (root / name).is_file() else None for name in RUNTIME_FILES}


def source_check(release, user, group):
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release),
        "--property=EnvironmentFile=" + str(ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group,
        str(LIVE / ".venv/bin/python")]
    run("Comprobar Django en la copia", service + ["manage.py", "check"])
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace;"
        "from django.template.loader import get_template,render_to_string;"
        "from crm import views,mobile_pwa_panels;"
        f"expected=Path({str(release)!r});"
        "assert Path(views.__file__).resolve()==expected/'crm/views.py';"
        "assert Path(mobile_pwa_panels.__file__).resolve()==expected/'crm/mobile_pwa_panels.py';"
        "assert mobile_pwa_panels.PANELS=={'contacts','patients','products','inventory','invoices'};"
        "templates=('crm/agenda_mobile.html','crm/mobile_agenda_navigation.html',"
        "'crm/mobile_pwa_panels.html','crm/mobile_pwa_invoice_rows.html');"
        "assert all(Path(get_template(t).origin.name).resolve()==expected/'crm/templates'/t for t in templates);"
        "slugs=('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos');"
        "assert all('mobilePwaLazyPanels' in render_to_string('crm/mobile_pwa_panels.html',"
        "{'empresa':SimpleNamespace(slug=s),'pwa_lazy_panels':True,'pwa_panel_url':'/'+s+'/dashboard/citas/app/'}) for s in slugs);"
        "assert not render_to_string('crm/mobile_pwa_panels.html',{'pwa_lazy_panels':False}).strip();"
        "print('PWA_PERFORMANCE_RUNTIME_OK')"
    )
    result = run("Verificar origen de módulos y templates", service + ["-c", code])
    if "PWA_PERFORMANCE_RUNTIME_OK" not in result:
        raise DeploymentError("La copia no cargó los componentes PWA revisados.")


def activate_pwa(release, active, dropin, timer_before, webhook_before, routes_before, commit):
    activate(release, dropin, timer_before, webhook_before, commit=commit)
    routes_after = {path: http_status(path) for path in CHECK_ROUTES}
    if routes_after == routes_before:
        return routes_after
    expected = f"# Commit {commit}\n[Service]\nWorkingDirectory={release}\n"
    if dropin.is_symlink() or dropin.read_text(encoding="utf-8") != expected:
        raise DeploymentError("Una ruta falló y el override cambió; requiere revisión.")
    dropin.unlink()
    run("Restaurar configuración anterior", ["systemctl", "daemon-reload"])
    run("Restaurar proceso anterior", ["systemctl", "restart", WEB])
    restored = healthy() and Path(property_value("WorkingDirectory")) == active
    raise DeploymentError(f"Una ruta de app/PC falló. Versión anterior restaurada: {restored}.")


def deploy(commit, *, dry_run=False):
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
        release = RELEASES / f"pwa-performance-{stamp}-{commit[:8]}"
        backup = BACKUPS / f"pwa-performance-{stamp}-{commit[:8]}"
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace("-app-search-", "-pwa-performance-"))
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
            raise DeploymentError("La copia cambió fuera de los archivos PWA revisados.")
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or snapshot(active) != original
                or build_overlay(active, LIVE, commit) != files or code_snapshot(active) != original_code):
            raise DeploymentError("La versión activa cambió; no se activó la copia.")
        backup.mkdir(parents=True, mode=0o700)
        manifest = {"previous_release": str(active), "release": str(release), "commit": commit,
            "changed_files": sorted(files), "dropin": str(dropin), "timer_before": timer_before,
            "migrations": False, "shared_static_changed": False, "account_or_permission_change": False}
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
