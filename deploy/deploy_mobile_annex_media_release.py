#!/usr/bin/env python3
"""Publish multi-file Evolution APP uploads, retaining the appointment fix."""
import argparse
from pathlib import Path
import subprocess
import sys

try:
    from . import deploy_mobile_surgery_uploads_release as engine
    from . import deploy_mobile_appointment_preserve_release as previous_release
    from .mobile_annex_media_overlay import BASE_COMMIT, RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix
    from .mobile_annex_media_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits
except ImportError:
    import deploy_mobile_surgery_uploads_release as engine
    import deploy_mobile_appointment_preserve_release as previous_release
    from mobile_annex_media_overlay import BASE_COMMIT, RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix
    from mobile_annex_media_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits


TAG = "mobile-annex-media"


def static_directory(active, commit):
    return engine._static_directory(active, commit, prefix=static_prefix(commit))


def publish_static(active, commit, files):
    return engine._publish_script(active, commit, files, static_files=STATIC_FILES, prefix=static_prefix(commit))


def source_check(release, user, group, commit):
    # CRM/appointment assets remain on 66b2da82, not on this new annex-only
    # static version. Recheck that already delivered fix with its own SHA.
    previous_release.source_check(release, user, group, BASE_COMMIT)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release), "--property=EnvironmentFile=" + str(engine.ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group, str(engine.LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace as NS;"
        "import inspect;from django.db import connection;from django.core.exceptions import ValidationError;"
        "from django.urls import reverse,resolve;from django.template.loader import get_template;"
        "from clinica import views,forms;from clinica import mobile_annex_uploads as annex;"
        "from clinica.mobile_annexes import url_anexo_app;from crm import mobile_surgery_uploads as surgery;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(views.__file__).resolve()==expected/'clinica/views.py';"
        "assert Path(annex.__file__).resolve()==expected/'clinica/mobile_annex_uploads.py';"
        "assert surgery.MAX_FILES_BYTES==500*1024*1024 and annex.MAX_FILES_BYTES==200*1024*1024;"
        "assert forms.PacienteFotoEvolucionForm in annex._FORM_CLASSES;"
        "assert 'preparar_lote' in inspect.getsource(views.registrar_foto_evolucion);"
        "assert 'guardar_lote' in inspect.getsource(views.registrar_foto_evolucion);"
        "assert prefix+'mobile_annexes.js' in get_template('clinica/mobile_annex_base.html').template.source;"
        "guard=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Unexpected SQL'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in ('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos'):\n"
        "  company=NS(slug=slug);patient=NS(pk=1)\n"
        "  url=reverse('clinica_registrar_foto_evolucion_app',args=[slug,1])\n"
        "  assert url==f'/{slug}/dashboard/clinica/pacientes/1/evolucion/registrar/app/'\n"
        "  match=resolve(url);assert match.func is annex.subir_anexo_app and match.kwargs['clase']=='evolucion'\n"
        "  assert url_anexo_app(company,patient,'evolucion',subir=True)==url+'?app=1'\n"
        "  assert '/registrar/app/' not in url_anexo_app(company,patient,'evolucion')\n"
        "  assert '/subir/app/' not in url_anexo_app(company,patient,'documento','incapacidad',subir=True)\n"
        " media=forms.PacienteFotoEvolucionForm();annex._configurar_widget(media,100,('imagen','video'))\n"
        " assert media.mobile_annex_upload_kind=='media' and media.mobile_annex_upload_max_bytes==200*1024*1024\n"
        " for name in ('imagen','video'):\n"
        "  assert media.fields[name].widget.allow_multiple_selected\n"
        "  assert media.fields[name].widget.attrs['data-mobile-annex-max-bytes']=='209715200'\n"
        " for name,limit,mime in (('imagen',10,'image/jpeg'),('video',120,'video/mp4')):\n"
        "  file=NS(size=limit*1024*1024,content_type=mime);media.cleaned_data={name:file}\n"
        "  assert getattr(media,'clean_'+name)() is file\n"
        "  file.size+=1\n"
        "  try:getattr(media,'clean_'+name)()\n"
        "  except ValidationError:pass\n"
        "  else:raise AssertionError('Original individual boundary bypassed')\n"
        "print('MOBILE_ANNEX_MEDIA_RUNTIME_OK')\n"
    )
    result = engine.run("Verificar evolución múltiple y límites originales sin SQL", service + ["-c", code])
    if "MOBILE_ANNEX_MEDIA_RUNTIME_OK" not in result:
        raise engine.DeploymentError("La copia no cargó la subida múltiple de evolución revisada.")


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
