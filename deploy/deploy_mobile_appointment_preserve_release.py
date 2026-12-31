#!/usr/bin/env python3
"""Publish APP appointment validation without replacing the private runtime."""
import argparse
from pathlib import Path
import subprocess
import sys

try:
    from . import deploy_mobile_surgery_uploads_release as engine
    from . import mobile_annex_200mb_nginx as existing_proxy
    from .mobile_appointment_preserve_overlay import RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix
except ImportError:
    import deploy_mobile_surgery_uploads_release as engine
    import mobile_annex_200mb_nginx as existing_proxy
    from mobile_appointment_preserve_overlay import RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix


TAG = "mobile-appointment-preserve"
MAX_FILES_BYTES = 500 * 1024 * 1024
BODY_LIMIT = "501M"


def patch_nginx(source):
    """Require the existing 200/500 proxy; this update changes no proxy bytes."""
    reviewed = existing_proxy.patch_nginx(source)
    if reviewed != source:
        raise engine.OverlayError("Falta la configuración revisada de anexos 200M; esta actualización no modifica límites.")
    return source


def verify_live_limits():
    return existing_proxy.verify_live_limits()


def static_directory(active, commit):
    return engine._static_directory(active, commit, prefix=static_prefix(commit))


def publish_static(active, commit, files):
    return engine._publish_script(active, commit, files, static_files=STATIC_FILES, prefix=static_prefix(commit))


def source_check(release, user, group, commit):
    engine.previous_source_check(release, user, group)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release), "--property=EnvironmentFile=" + str(engine.ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group, str(engine.LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace as NS;"
        "import inspect;from django.db import connection;from django.urls import reverse;"
        "from django.template.loader import get_template;from crm import views,forms;"
        "from crm import mobile_appointment_validation as validation;"
        "from crm import mobile_surgery_uploads as surgery;from clinica import mobile_annex_uploads as annex;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(views.__file__).resolve()==expected/'crm/views.py';"
        "assert Path(forms.__file__).resolve()==expected/'crm/forms.py';"
        "assert Path(validation.__file__).resolve()==expected/'crm/mobile_appointment_validation.py';"
        "assert surgery.MAX_FILES_BYTES==500*1024*1024 and annex.MAX_FILES_BYTES==200*1024*1024;"
        "assert all(callable(getattr(validation,name,None)) for name in "
        "('es_revision_app','configurar_validacion_app','revisar_formulario_app','responder_invalido_app','responder_guardado_app'));"
        "assert 'initialize_catalogs' in inspect.getsource(forms.CitaClienteForm.__init__);"
        "assert 'initialize_catalogs=not es_revision_app' in inspect.getsource(views._formulario_agenda);"
        "assert 'responder_invalido_app' in inspect.getsource(views.agenda_mobile);"
        "assert 'responder_guardado_app' in inspect.getsource(views.agenda_mobile);"
        "assert prefix+'mobile_appointment_validation.js' in get_template('crm/mobile_appointment_validation.html').template.source;"
        "assert prefix+'mobile_surgery_uploads.js' in get_template('crm/mobile_surgery_uploads.html').template.source;"
        "agenda=get_template('crm/agenda_mobile.html').template.source;"
        "assert 'crm/mobile_appointment_validation.html' in agenda and 'crm/_aviso_citas_dia.html' not in agenda;"
        "guard=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Unexpected SQL'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in ('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos'):\n"
        "  company=NS(slug=slug);form=NS();validation.configurar_validacion_app(form,company)\n"
        "  assert form.mobile_validation_enabled is True\n"
        "  url=reverse('agenda_mobile',args=[slug]);assert url==f'/{slug}/dashboard/citas/app/'\n"
        "  request=NS(method='POST',path=url,headers={'X-Validar-Cita-App':'1'})\n"
        "  assert validation.es_revision_app(request,company)\n"
        " other=NS(slug='outside_clinics');form=NS();validation.configurar_validacion_app(form,other)\n"
        " assert not getattr(form,'mobile_validation_enabled',False)\n"
        "print('MOBILE_APPOINTMENT_PRESERVE_RUNTIME_OK')\n"
    )
    result = engine.run("Verificar preservación móvil y límites existentes sin SQL", service + ["-c", code])
    if "MOBILE_APPOINTMENT_PRESERVE_RUNTIME_OK" not in result:
        raise engine.DeploymentError("La copia no cargó la validación móvil revisada.")


def deploy(commit, *, dry_run=False):
    return engine.deploy(commit, dry_run=dry_run, profile=sys.modules[__name__])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()
    try:
        deploy(options.commit, dry_run=options.dry_run)
    except (engine.DeploymentError, engine.OverlayError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, (engine.DeploymentError, engine.OverlayError)) else "Comprobación fallida; sin mostrar datos o secretos."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)
