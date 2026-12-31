#!/usr/bin/env python3
"""Publish the four-clinic APP surgery upload bound, with nginx rollback."""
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
import tempfile
from urllib.request import build_opener

try:
    from .mobile_surgery_uploads_overlay import (
        OverlayError, RUNTIME_FILES, SCRIPT, apply_overlay, build_overlay, checked_commit, static_prefix,
    )
    from .mobile_surgery_uploads_nginx import patch_nginx, verify_live_limits
    from .deploy_mobile_professional_names_release import code_snapshot, source_check as previous_source_check
    from .deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release
    from .deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from .deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError, NoRedirect,
        healthy, http_status, inside, property_value, run, state,
    )
except ImportError:
    from mobile_surgery_uploads_overlay import (
        OverlayError, RUNTIME_FILES, SCRIPT, apply_overlay, build_overlay, checked_commit, static_prefix,
    )
    from mobile_surgery_uploads_nginx import patch_nginx, verify_live_limits
    from deploy_mobile_professional_names_release import code_snapshot, source_check as previous_source_check
    from deploy_pwa_performance_release import CHECK_ROUTES, activate_pwa, copy_release
    from deploy_app_search_release import choose_dropin, deployment_lock, process_cwd
    from deploy_inventory_release import (
        BACKUPS, ENV_FILE, LIVE, RELEASES, TIMER, WEB, DeploymentError, NoRedirect,
        healthy, http_status, inside, property_value, run, state,
    )


NGINX_SITE = Path("/etc/nginx/sites-available/dvsolutions")
NGINX_ENABLED = Path("/etc/nginx/sites-enabled/dvsolutions")


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path:
        raise DeploymentError("Un archivo de configuración no es una ruta regular segura.")


def _atomic_config(path, content, expected):
    _regular(path)
    if path.read_bytes() != expected:
        raise DeploymentError("La configuración cambió por otra operación; no se reemplazó.")
    info = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=".dv-surgery-upload-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, stat.S_IMODE(info.st_mode))
        os.chown(temporary, info.st_uid, info.st_gid)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _static_directory(active, commit, *, prefix=None):
    link = active / "staticfiles"
    if not link.is_symlink() or link.resolve(strict=True) != (LIVE / "staticfiles").resolve(strict=True):
        raise DeploymentError("No se conservó la carpeta compartida original de estáticos.")
    shared = link.resolve(strict=True)
    current = shared
    parts = (prefix or static_prefix(commit)).strip("/").split("/")
    if len(parts) != 3 or tuple(parts[:2]) not in {("crm", "surgery-uploads"), ("clinica", "mobile-uploads")} or parts[-1] != checked_commit(commit):
        raise DeploymentError("El prefijo de recursos no es una versión autorizada del commit.")
    for part in parts:
        current = current / part
        if current.is_symlink() or (current.exists() and (not current.is_dir() or current.resolve() != current)):
            raise DeploymentError("La carpeta de recursos móviles no es segura.")
    return current


def _publish_script(active, commit, files, *, static_files=None, prefix=None):
    legacy = static_files is None and prefix is None
    prefix = prefix or static_prefix(commit)
    static_files = static_files or {SCRIPT: "mobile_surgery_uploads.js"}
    if any(not name or "/" in name or "\\" in name or name in {".", ".."} for name in static_files.values()):
        raise DeploymentError("Un nombre de recurso de subida no es seguro.")
    assets = {name: files[source] for source, name in static_files.items()}
    if len(assets) != len(static_files):
        raise DeploymentError("Dos recursos no pueden publicarse con el mismo nombre.")
    destination = _static_directory(active, commit, prefix=prefix)
    if destination.exists():
        observed = {path.relative_to(destination).as_posix(): path.read_bytes()
                    for path in destination.rglob("*") if path.is_file() and not path.is_symlink()}
        if any(path.is_symlink() or (not path.is_dir() and not path.is_file()) for path in destination.rglob("*")) or observed != assets:
            raise DeploymentError("La versión estática ya existe con contenido distinto; no se sobrescribió.")
    else:
        for parent in (destination.parent.parent, destination.parent):
            parent.mkdir(exist_ok=True, mode=0o755)
            if parent.is_symlink() or parent.resolve() != parent:
                raise DeploymentError("La carpeta estática cambió durante la publicación.")
        destination.mkdir(mode=0o755)
        for name, expected in assets.items():
            path = destination / name
            with path.open("xb") as stream:
                stream.write(expected)
                stream.flush()
                os.fsync(stream.fileno())
            path.chmod(0o644)
    opener = build_opener(NoRedirect)
    try:
        for name, expected in assets.items():
            url = "https://dvsolutionshn.com/static/" + prefix + name
            with opener.open(url, timeout=10) as response:
                if response.status != 200 or response.read(len(expected) + 1) != expected or response.headers.get_content_type() not in {"text/javascript", "application/javascript", "application/x-javascript"}:
                    raise DeploymentError("El recurso móvil no coincide por HTTPS.")
    except DeploymentError:
        raise
    except Exception:
        raise DeploymentError("No se pudo verificar el recurso móvil por HTTPS.") from None
    if legacy:
        return {"prefix": prefix, "sha256": hashlib.sha256(assets["mobile_surgery_uploads.js"]).hexdigest()}
    return {"prefix": prefix, "files": {name: hashlib.sha256(value).hexdigest() for name, value in assets.items()}}


def source_check(release, user, group, commit):
    previous_source_check(release, user, group)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
               "--property=WorkingDirectory=" + str(release),
               "--property=EnvironmentFile=" + str(ENV_FILE),
               "--property=User=" + user, "--property=Group=" + group,
               str(LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace as NS;"
        "from django.db import connection;from django.core.exceptions import ValidationError;"
        "from django.utils.datastructures import MultiValueDict;from django.template.loader import get_template;"
        "from crm import mobile_surgery_uploads as uploads;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(uploads.__file__).resolve()==expected/'crm/mobile_surgery_uploads.py';"
        "assert uploads.MAX_FILES_BYTES==200*1024*1024;"
        "template=get_template('crm/mobile_surgery_uploads.html');"
        "assert Path(template.origin.name).resolve()==expected/'crm/templates/crm/mobile_surgery_uploads.html';"
        "assert prefix+'mobile_surgery_uploads.js' in template.template.source;"
        "guard=lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('Unexpected database access'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in ('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos'):\n"
        "  company=NS(pk=7,slug=slug)\n"
        "  file=NS(size=uploads.MAX_FILES_BYTES,name='synthetic.mov',content_type='video/quicktime')\n"
        "  field=NS(clean=lambda value,initial=None:value,widget=NS(attrs={}))\n"
        "  form=NS(empresa=company,fields={'fotos_cirugia':field},files=MultiValueDict({'fotos_cirugia':[file]}))\n"
        "  assert uploads.configurar_subida_cirugia_app(form,company)\n"
        "  assert form.surgery_upload_max_bytes==uploads.MAX_FILES_BYTES\n"
        "  assert field.clean([file])==[file]\n"
        "  file.size+=1\n"
        "  try: field.clean([file])\n"
        "  except ValidationError: pass\n"
        "  else: raise AssertionError('Upload boundary bypassed')\n"
        "print('MOBILE_SURGERY_UPLOADS_RUNTIME_OK')\n"
    )
    result = run("Verificar límite de adjuntos sin leer archivos ni consultar datos", service + ["-c", code])
    if "MOBILE_SURGERY_UPLOADS_RUNTIME_OK" not in result:
        raise DeploymentError("La copia no cargó el límite de subidas revisado.")


def rollback_app(release, previous, dropin, commit):
    current = Path(property_value("WorkingDirectory"))
    if current == previous and healthy():
        return
    if current not in (previous, release):
        raise DeploymentError("Otra operación cambió la versión activa; no se reinició su proceso.")
    expected = f"# Commit {commit}\n[Service]\nWorkingDirectory={release}\n"
    if dropin.is_symlink() or not dropin.is_file() or dropin.read_text(encoding="utf-8") != expected:
        raise DeploymentError("El override cambió; la restauración requiere revisión manual.")
    dropin.unlink()
    run("Restaurar configuración de proceso", ["systemctl", "daemon-reload"])
    run("Restaurar proceso anterior", ["systemctl", "restart", WEB])
    if not healthy() or Path(property_value("WorkingDirectory")) != previous:
        raise DeploymentError("La versión anterior necesita revisión; no se confirmó su restauración.")


def restore_publication(release, previous, dropin, commit, *, nginx_written, original_nginx, desired_nginx):
    """Attempt both restorations independently, never overwrite operator edits."""
    nginx_restored = not nginx_written
    app_restored = False
    if nginx_written:
        try:
            _atomic_config(NGINX_SITE, original_nginx, desired_nginx)
            run("Comprobar Nginx anterior", ["nginx", "-t"])
            run("Restaurar Nginx anterior", ["systemctl", "reload", "nginx"])
            nginx_restored = True
        except Exception:
            pass
    try:
        rollback_app(release, previous, dropin, commit)
        app_restored = True
    except Exception:
        pass
    if not (nginx_restored and app_restored):
        raise DeploymentError(f"Publicación detenida; restauración requiere revisión. App restaurada: {app_restored}; proxy restaurado o no modificado: {nginx_restored}. Respaldos conservados.")


def deploy(commit, *, dry_run=False, profile=None):
    checked_commit(commit)
    runtime_files = profile.RUNTIME_FILES if profile else RUNTIME_FILES
    build = profile.build_overlay if profile else build_overlay
    apply = profile.apply_overlay if profile else apply_overlay
    check_source = profile.source_check if profile else source_check
    patch_proxy = profile.patch_nginx if profile else patch_nginx
    check_limits = profile.verify_live_limits if profile else verify_live_limits
    static_dir = profile.static_directory if profile else _static_directory
    publish_assets = profile.publish_static if profile else _publish_script
    maximum = profile.MAX_FILES_BYTES if profile else 200 * 1024 * 1024
    envelope = profile.BODY_LIMIT if profile else "201M"
    tag = profile.TAG if profile else "mobile-surgery-uploads"
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise DeploymentError("Este despliegue requiere Linux y root.")
    for root in (RELEASES, BACKUPS, LIVE):
        if root.is_symlink() or root.resolve() != root:
            raise DeploymentError("Un directorio de despliegue no es seguro.")
    with deployment_lock():
        active = inside(Path(property_value("WorkingDirectory")), RELEASES)
        pid = int(property_value("MainPID"))
        if state(WEB) != "active" or state("nginx") != "active" or not ENV_FILE.is_file() or pid <= 0 or process_cwd(pid) != active or not healthy():
            raise DeploymentError("La versión activa no superó las comprobaciones previas.")
        _regular(NGINX_SITE)
        if not NGINX_ENABLED.is_symlink() or NGINX_ENABLED.resolve(strict=True) != NGINX_SITE:
            raise DeploymentError("Nginx no usa el sitio original esperado.")
        run("Comprobar configuración Nginx original", ["nginx", "-t"])
        original_nginx = NGINX_SITE.read_bytes()
        desired_nginx = patch_proxy(original_nginx.decode("utf-8")).encode("utf-8")
        original_code = code_snapshot(active)
        files = build(active, LIVE, commit)
        if set(files) != set(runtime_files):
            raise DeploymentError("El plan no contiene exactamente los archivos de ejecución revisados.")
        static_dir(active, commit)
        if dry_run:
            print(json.dumps({"status": "REVIEWED_OVERLAY_READY", "active": str(active), "commit": commit,
                              "changed_files": sorted(files), "nginx_file": str(NGINX_SITE),
                              "max_files_bytes": maximum, "nginx_multipart_envelope": envelope,
                              "activated": False}))
            return
        if (all((active / name).is_file() and (active / name).read_bytes() == value for name, value in files.items())
                and original_nginx == desired_nginx):
            checks = check_limits()
            print(json.dumps({"status": "ALREADY_ACTIVE", "release": str(active), "commit": commit, "limit_checks": checks}))
            return
        if shutil.disk_usage(RELEASES).free < 1024 * 1024 * 1024:
            raise DeploymentError("Hay menos de 1 GiB libre; no se preparó una nueva copia.")
        timer_before, webhook_before = state(TIMER), http_status("/integraciones/whatsapp/webhook/")
        routes_before = {path: http_status(path) for path in CHECK_ROUTES}
        if any(not 200 <= status < 400 for status in routes_before.values()):
            raise DeploymentError("Una ruta de app o PC ya falla; no se modificó el servicio.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        release = RELEASES / f"{tag}-{stamp}-{commit[:8]}"
        backup = BACKUPS / f"{tag}-{stamp}-{commit[:8]}"
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace("-app-search-", "-" + tag + "-"))
        if dropin.parent.is_symlink() or dropin.parent.resolve() != dropin.parent or release.exists() or backup.exists() or dropin.exists() or dropin.is_symlink():
            raise DeploymentError("La copia, respaldo u override no son rutas nuevas seguras.")
        user, group = property_value("User") or "root", property_value("Group") or "root"
        copy_release(active, release)
        if code_snapshot(release) != original_code or code_snapshot(active) != original_code:
            raise DeploymentError("El código activo cambió durante la copia; no se activó.")
        apply(release, files)
        check_source(release, user, group, commit)
        expected_code = {**original_code, **{name: hashlib.sha256(value).hexdigest() for name, value in files.items()}}
        if code_snapshot(release) != expected_code:
            raise DeploymentError("La copia cambió fuera de los archivos móviles revisados.")
        static = publish_assets(active, commit, files)
        if (Path(property_value("WorkingDirectory")) != active or int(property_value("MainPID")) != pid
                or process_cwd(pid) != active or code_snapshot(active) != original_code
                or NGINX_SITE.read_bytes() != original_nginx or build(active, LIVE, commit) != files):
            raise DeploymentError("La versión o el proxy activo cambió; no se activó la copia.")
        backup.mkdir(parents=True, mode=0o700)
        for name in files:
            if (active / name).is_file():
                target = backup / name
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(active / name, target)
        shutil.copy2(NGINX_SITE, backup / "nginx-original.conf")
        manifest = {"previous_release": str(active), "release": str(release), "commit": commit,
                    "backup": str(backup), "dropin": str(dropin), "changed_files": sorted(files),
                    "nginx_file": str(NGINX_SITE), "static": static, "max_files_bytes": maximum,
                    "migrations": False, "collectstatic": False, "account_or_permission_change": False,
                    "web_or_fiscal_logic_changed": False, "business_data_test_writes": False}
        (backup / "deployment.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        nginx_written = False
        stage = "activate_app"
        try:
            activate_pwa(release, active, dropin, timer_before, webhook_before, routes_before, commit)
            stage = "write_nginx"
            _atomic_config(NGINX_SITE, desired_nginx, original_nginx)
            nginx_written = True
            stage = "nginx_syntax"
            run("Comprobar límite móvil Nginx", ["nginx", "-t"])
            stage = "reload_nginx"
            run("Recargar Nginx sin detenerlo", ["systemctl", "reload", "nginx"])
            stage = "zero_body_limit_probes"
            checks = check_limits()
            stage = "final_routes_and_runtime"
            routes_after = {path: http_status(path) for path in CHECK_ROUTES}
            if routes_after != routes_before or not healthy() or state("nginx") != "active":
                raise DeploymentError("No se conservaron las rutas de app y PC después de recargar el proxy.")
            if (Path(property_value("WorkingDirectory")) != release
                    or process_cwd(int(property_value("MainPID"))) != release
                    or code_snapshot(release) != expected_code or NGINX_SITE.read_bytes() != desired_nginx
                    or state(TIMER) != timer_before or http_status("/integraciones/whatsapp/webhook/") != webhook_before):
                raise DeploymentError("La versión, configuración o servicios auxiliares cambiaron durante la publicación.")
        except Exception as error:
            try:
                failure = {"stage": stage, "exception": type(error).__name__,
                           "safe_message": str(error) if isinstance(error, (DeploymentError, OverlayError)) else None}
                (backup / "failure.json").write_text(json.dumps(failure, indent=2), encoding="utf-8")
            except Exception:
                pass  # Failure logging must not prevent either restoration.
            restore_publication(release, active, dropin, commit, nginx_written=nginx_written,
                                original_nginx=original_nginx, desired_nginx=desired_nginx)
            raise DeploymentError("Se detuvo la publicación y se restauraron la app y el proxy anteriores.") from None
        result = {**manifest, "status": "DEPLOY_OK", "web": state(WEB), "nginx": state("nginx"),
                  "app_and_pc_routes": routes_after, "limit_checks": checks,
                  "unrelated_active_code_preserved": True}
        (backup / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="Full reviewed commit SHA")
    parser.add_argument("--dry-run", action="store_true", help="No copy, static publication, config write or restart")
    options = parser.parse_args()
    try:
        deploy(options.commit, dry_run=options.dry_run)
    except (DeploymentError, OverlayError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (DeploymentError, OverlayError)) else "Comprobación fallida; no publicar datos o credenciales."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)
