"""Prepara y publica solo la interfaz aprobada de la lista web de facturas.

Linux/root. Reutiliza las guardas, copia, respaldo y restauracion del runner de
detalle. No ejecuta migraciones ni collectstatic global.
"""
import argparse
from pathlib import Path
import sys

try:
    from . import deploy_invoice_detail_release as runner
    from .invoice_list_overlay import CSS, TEMPLATE, OverlayError, build_overlay
except ImportError:
    import deploy_invoice_detail_release as runner
    from invoice_list_overlay import CSS, TEMPLATE, OverlayError, build_overlay


def service_check(release, user, group):
    prefix = [
        'systemd-run', '--quiet', '--wait', '--pipe', '--collect',
        '--property=WorkingDirectory=' + str(release),
        '--property=EnvironmentFile=' + str(runner.ENV_FILE),
        '--property=User=' + user, '--property=Group=' + group,
        str(runner.LIVE / '.venv/bin/python'), '-B',
    ]
    runner.run('Comprobar Django', prefix + ['manage.py', 'check'])
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;"
        "from django.template.loader import get_template;from django.contrib.staticfiles.finders import find;"
        f"expected=Path({str(Path(release))!r});"
        f"assert Path(get_template('facturacion/facturas_premium.html').origin.name).resolve()==expected/{TEMPLATE!r};"
        f"assert Path(find('facturacion/facturas_lista.css')).resolve()==expected/{CSS!r};"
        "print('LISTA_FACTURAS_RUNTIME_OK')"
    )
    if 'LISTA_FACTURAS_RUNTIME_OK' not in runner.run('Verificar plantilla y estilos de la lista', prefix + ['-c', code]):
        raise runner.DeploymentError('No se pudo comprobar el origen de la lista de facturas.')


def main(ref="HEAD"):
    return runner.main(
        ref, build_files=build_overlay, check_runtime=service_check, css_source=CSS,
        release_prefix='facturas-lista', check_paths=('/amkt/dashboard/facturacion/facturas/',),
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', default='HEAD', help='Commit aprobado de la lista de facturas')
    arguments = parser.parse_args()
    try:
        main(arguments.ref)
    except Exception as error:
        runner.event('DEPLOY_STOPPED', reason=str(error) if isinstance(error, (runner.DeploymentError, OverlayError)) else type(error).__name__)
        sys.exit(1)
