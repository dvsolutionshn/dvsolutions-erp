"""Publica el detalle web de factura sobre una copia de la release activa.

Linux/root. Conserva parches ajenos, datos, entorno y temporizador CRM.
Respalda los archivos aprobados y restaura la version previa ante fallos.
No ejecuta migraciones ni collectstatic global.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from urllib.request import urlopen

LIVE = Path('/var/www/dvsolutions-erp')
DROPINS = Path('/etc/systemd/system/dvsolutions.service.d')
try:
    from .deploy_inventory_release import (
        BACKUPS, RELEASES, ENV_FILE, WEB, TIMER, DeploymentError,
        activate, copy_owned, healthy, http_status, inside, property_value, run, state,
    )
    from .deploy_app_search_release import choose_dropin, deployment_lock, process_cwd, APP_ROUTES
    from .deploy_virtual_appointments_release import code_snapshot
    from .invoice_detail_overlay import CSS, TEMPLATE, HELPER, VIEWS, OverlayError, build_overlay, resolve_ref
except ImportError:
    from deploy_inventory_release import (
        BACKUPS, RELEASES, ENV_FILE, WEB, TIMER, DeploymentError,
        activate, copy_owned, healthy, http_status, inside, property_value, run, state,
    )
    from deploy_app_search_release import choose_dropin, deployment_lock, process_cwd, APP_ROUTES
    from deploy_virtual_appointments_release import code_snapshot
    from invoice_detail_overlay import CSS, TEMPLATE, HELPER, VIEWS, OverlayError, build_overlay, resolve_ref


def event(step, **details):
    print(json.dumps({'step': step, **details}), flush=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def copy_release(active, release):
    active, release = Path(active), Path(release)
    ignored_patterns = shutil.ignore_patterns('.git', '__pycache__', '*.pyc')

    def ignore(directory, names):
        ignored = ignored_patterns(directory, names)
        if Path(directory) == active and 'gunicorn.ctl' in names:
            if stat.S_ISSOCK((active / 'gunicorn.ctl').lstat().st_mode):
                ignored.add('gunicorn.ctl')
        return ignored

    # El socket pertenece al proceso activo; no se copia ni se modifica.
    shutil.copytree(active, release, symlinks=True, copy_function=copy_owned, ignore=ignore)
    for directory, _, _ in os.walk(release, followlinks=False):
        destination = Path(directory)
        info = (active / destination.relative_to(release)).stat()
        os.chown(destination, info.st_uid, info.st_gid, follow_symlinks=False)
    for name in ('.venv', 'media', 'staticfiles'):
        original, copied = active / name, release / name
        if not original.is_symlink() or not copied.is_symlink() or original.resolve() != copied.resolve():
            raise DeploymentError(f'No se conservo el enlace compartido {name}.')


def atomic_write(path, data, uid, gid, mode=0o644):
    if path.is_symlink() or not path.parent.is_dir() or path.parent.is_symlink():
        raise DeploymentError('Destino de archivo no permitido.')
    fd, temporary = tempfile.mkstemp(prefix='.detalle-factura-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def service_check(release, user, group):
    prefix = [
        'systemd-run', '--quiet', '--wait', '--pipe', '--collect',
        '--property=WorkingDirectory=' + str(release),
        '--property=EnvironmentFile=' + str(ENV_FILE),
        '--property=User=' + user, '--property=Group=' + group,
        str(LIVE / '.venv/bin/python'), '-B',
    ]
    run('Comprobar Django', prefix + ['manage.py', 'check'])
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;"
        "from django.template.loader import get_template;from django.contrib.staticfiles.finders import find;"
        "from facturacion import views,historial_documento;"
        f"expected=Path({str(release)!r});"
        f"assert Path(views.__file__).resolve()==expected/{VIEWS!r};"
        f"assert Path(historial_documento.__file__).resolve()==expected/{HELPER!r};"
        f"assert Path(get_template('facturacion/ver_factura_premium.html').origin.name).resolve()==expected/{TEMPLATE!r};"
        f"assert Path(find('facturacion/factura_detalle.css')).resolve()==expected/{CSS!r};"
        "assert callable(historial_documento.preparar_historial_documento);print('DETALLE_FACTURA_RUNTIME_OK')"
    )
    if 'DETALLE_FACTURA_RUNTIME_OK' not in run('Verificar plantilla, historial y estilos', prefix + ['-c', code]):
        raise DeploymentError('No se pudo comprobar el origen de la interfaz.')


def main(ref="HEAD", *, build_files=None, check_runtime=None, css_source=None,
         release_prefix="factura-detalle", check_paths=None):
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise DeploymentError('Se necesita la sesion administrativa autorizada.')
    build_files = build_overlay if build_files is None else build_files
    check_runtime = service_check if check_runtime is None else check_runtime
    css_file = CSS if css_source is None else css_source
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', release_prefix):
        raise DeploymentError('El nombre de la publicacion no es valido.')
    if css_file.count('/static/') != 1:
        raise DeploymentError('El archivo de estilos no tiene una ruta valida.')
    asset_relative = css_file.split('/static/', 1)[1]
    if Path(asset_relative).is_absolute() or '..' in Path(asset_relative).parts or '\\' in asset_relative:
        raise DeploymentError('El archivo de estilos no tiene una ruta valida.')
    import pwd
    import grp
    COMMIT = resolve_ref(LIVE, ref)
    for root in (LIVE, RELEASES, BACKUPS, DROPINS):
        if root.is_symlink() or root.resolve() != root:
            raise DeploymentError('Directorio de despliegue no permitido.')
    with deployment_lock():
        active = inside(Path(property_value('WorkingDirectory')), RELEASES)
        pid = int(property_value('MainPID'))
        if not ENV_FILE.is_file() or pid <= 0 or process_cwd(pid) != active or not healthy():
            raise DeploymentError('El servicio activo no supera la comprobacion previa.')
        files = build_files(active, LIVE, COMMIT)
        shared = (active / 'staticfiles').resolve(strict=True)
        if shared != (LIVE / 'staticfiles').resolve(strict=True):
            raise DeploymentError('Los estaticos no usan el directorio compartido esperado.')
        asset = shared / asset_relative
        if asset.is_symlink() or asset.parent.is_symlink() or not asset.parent.is_dir():
            raise DeploymentError('Destino estatico no permitido.')
        if all((active / name).is_file() and (active / name).read_bytes() == data for name, data in files.items()) and asset.is_file() and asset.read_bytes() == files[css_file]:
            event('ALREADY_ACTIVE', commit=COMMIT, release=str(active))
            return
        if asset.exists() and asset.read_bytes() != files[css_file]:
            raise DeploymentError('El CSS compartido tiene cambios no revisados.')
        baseline = code_snapshot(active)
        timer_before = state(TIMER)
        nginx_before = state('nginx')
        webhook_before = http_status('/integraciones/whatsapp/webhook/')
        detail_paths = ('/amkt/dashboard/facturacion/1102/', '/rumi/dashboard/contabilidad/asientos/')
        routes = ('/', '/acceso/', '/control/login/', *(detail_paths if check_paths is None else check_paths), *APP_ROUTES)
        routes_before = {path: http_status(path) for path in routes}
        if any(not 200 <= value < 400 for value in routes_before.values()):
            raise DeploymentError('Una ruta previa ya falla; no se cambio el servicio.')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        release = RELEASES / (release_prefix + '-' + stamp + '-' + COMMIT[:8])
        backup = BACKUPS / (release_prefix + '-' + stamp + '-' + COMMIT[:8])
        chosen = choose_dropin(stamp)
        dropin = chosen.with_name(chosen.name.replace('-app-search-', '-' + release_prefix + '-'))
        if dropin.parent != DROPINS or dropin.parent.is_symlink():
            raise DeploymentError('Directorio de override no permitido.')
        if any(path.exists() or path.is_symlink() for path in (release, backup, dropin)):
            raise DeploymentError('El destino nuevo ya existe.')
        user, group = property_value('User') or 'root', property_value('Group') or 'root'
        uid, gid = pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid
        event('PREPARING', previous_release=active.name)
        copy_release(active, release)
        if code_snapshot(release) != baseline or code_snapshot(active) != baseline:
            raise DeploymentError('Hubo cambios concurrentes durante la copia.')
        backup.mkdir(parents=True, mode=0o700)
        for name, data in files.items():
            old = active / name
            if old.is_file():
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(old, saved)
            target = release / name
            info = target.stat() if target.exists() else None
            atomic_write(target, data, info.st_uid if info else uid, info.st_gid if info else gid, (info.st_mode & 0o777) if info else 0o644)
        expected = {**baseline, **{name: digest(data) for name, data in files.items()}}
        if code_snapshot(release) != expected:
            raise DeploymentError('La copia contiene cambios fuera de los archivos aprobados.')
        check_runtime(release, user, group)
        event('DJANGO_OK', template_and_css_verified=True)
        if Path(property_value('WorkingDirectory')) != active or int(property_value('MainPID')) != pid or process_cwd(pid) != active or code_snapshot(active) != baseline or build_files(active, LIVE, COMMIT) != files:
            raise DeploymentError('La version activa cambio antes de publicar.')
        if asset.is_symlink() or asset.parent.is_symlink() or asset.parent.resolve() != shared / Path(asset_relative).parent:
            raise DeploymentError('El destino estatico cambio antes de publicar.')
        previous_asset = asset.read_bytes() if asset.is_file() else None
        if previous_asset is not None and previous_asset != files[css_file]:
            raise DeploymentError('El CSS compartido cambio durante la preparacion.')
        if previous_asset is not None:
            (backup / ('shared-' + asset.name)).write_bytes(previous_asset)
        manifest = {
            'commit': COMMIT, 'previous_release': str(active), 'release': str(release),
            'dropin': str(dropin), 'changed_files': sorted(files),
            'shared_static_files': [asset_relative],
            'migrations': False, 'global_collectstatic': False, 'nginx_restarted': False,
            'timer_before': timer_before, 'routes_before': routes_before,
        }
        (backup / 'deployment.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        activated = False
        asset_written = False
        try:
            if asset.is_symlink() or asset.parent.is_symlink() or (asset.read_bytes() if asset.is_file() else None) != previous_asset:
                raise DeploymentError('El CSS compartido cambio antes de la escritura.')
            atomic_write(asset, files[css_file], uid, gid)
            asset_written = True
            event('ACTIVATING')
            activate(release, dropin, timer_before, webhook_before, commit=COMMIT)
            activated = True
            routes_after = {path: http_status(path) for path in routes}
            if routes_after != routes_before or state('nginx') != nginx_before:
                raise DeploymentError('Una comprobacion de navegacion cambio despues de activar.')
            with urlopen('https://dvsolutionshn.com/static/' + asset_relative + '?v=20261211', timeout=20) as response:
                if response.status != 200 or digest(response.read()) != digest(files[css_file]):
                    raise DeploymentError('El CSS publico no coincide con la version aprobada.')
            if code_snapshot(release) != expected or Path(property_value('WorkingDirectory')) != release:
                raise DeploymentError('La version efectiva no coincide con la copia verificada.')
        except Exception:
            if activated:
                expected_dropin = f'# Commit {COMMIT}\n[Service]\nWorkingDirectory={release}\n'
                if dropin.is_symlink() or dropin.read_text(encoding='utf-8') != expected_dropin:
                    raise DeploymentError('El override cambio durante la restauracion; requiere revision.') from None
                dropin.unlink()
            try:
                if activated:
                    run('Restaurar configuracion previa', ['systemctl', 'daemon-reload'])
                    run('Restaurar servicio previo', ['systemctl', 'restart', WEB])
            finally:
                if asset_written and not asset.is_symlink() and asset.is_file() and asset.read_bytes() == files[css_file]:
                    if previous_asset is None:
                        asset.unlink()
                    else:
                        atomic_write(asset, previous_asset, uid, gid)
            event('ROLLED_BACK', restored=healthy() and Path(property_value('WorkingDirectory')) == active)
            raise
        result = {
            **manifest, 'status': 'DEPLOY_OK', 'backup': str(backup),
            'web': state(WEB), 'nginx': state('nginx'), 'timer': state(TIMER),
            'pid': int(property_value('MainPID')), 'public_css': 200,
            'routes_unchanged': routes_after == routes_before,
        }
        (backup / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        event('DEPLOY_OK', commit=COMMIT, release=release.name, backup=str(backup), web=result['web'], nginx=result['nginx'], public_css=200, routes_unchanged=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', default='HEAD', help='Commit aprobado del detalle de factura')
    arguments = parser.parse_args()
    try:
        main(arguments.ref)
    except Exception as error:
        event('DEPLOY_STOPPED', reason=str(error) if isinstance(error, (DeploymentError, OverlayError)) else type(error).__name__)
        sys.exit(1)
