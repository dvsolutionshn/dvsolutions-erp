#!/usr/bin/env python3
"""Reuse the reviewed deploy/rollback engine with the 500M + 2M APP plan."""
import argparse
from pathlib import Path
import subprocess
import sys

try:
    from . import deploy_mobile_surgery_uploads_release as engine
    from .mobile_upload_completion_overlay import (
        RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix,
    )
    from .mobile_upload_completion_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits
except ImportError:
    import deploy_mobile_surgery_uploads_release as engine
    from mobile_upload_completion_overlay import (
        RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix,
    )
    from mobile_upload_completion_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits


TAG = "mobile-upload-completion"


def static_directory(active, commit):
    return engine._static_directory(active, commit, prefix=static_prefix(commit))


def publish_static(active, commit, files):
    return engine._publish_script(active, commit, files, static_files=STATIC_FILES, prefix=static_prefix(commit))


def source_check(release, user, group, commit):
    # Preserve the original maintenance, first-lot and configured-name checks.
    # Do not run the old surgery checker asserting the superseded 200 MiB cap.
    engine.previous_source_check(release, user, group)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
               "--property=WorkingDirectory=" + str(release),
               "--property=EnvironmentFile=" + str(engine.ENV_FILE),
               "--property=User=" + user, "--property=Group=" + group,
               str(engine.LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace as NS;"
        "from django import forms;from django.db import connection;from django.core.exceptions import ValidationError;"
        "from django.utils.datastructures import MultiValueDict;from django.template.loader import get_template;"
        "from crm import mobile_surgery_uploads as surgery;from clinica import mobile_annex_uploads as annex;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(surgery.__file__).resolve()==expected/'crm/mobile_surgery_uploads.py';"
        "assert Path(annex.__file__).resolve()==expected/'clinica/mobile_annex_uploads.py';"
        "assert surgery.MAX_FILES_BYTES==500*1024*1024 and annex.MAX_FILES_BYTES==2*1024*1024;"
        "assert callable(annex.preparar_lote) and callable(annex.guardar_lote);"
        "assert prefix+'mobile_surgery_uploads.js' in get_template('crm/mobile_surgery_uploads.html').template.source;"
        "assert prefix+'mobile_annexes.js' in get_template('clinica/mobile_annex_base.html').template.source;"
        "guard=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Unexpected SQL'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in ('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos'):\n"
        "  company=NS(pk=7,slug=slug)\n"
        "  file=NS(size=surgery.MAX_FILES_BYTES,name='synthetic.mov',content_type='video/quicktime')\n"
        "  field=NS(clean=lambda value,initial=None:value,widget=NS(attrs={}))\n"
        "  form=NS(empresa=company,fields={'fotos_cirugia':field},files=MultiValueDict({'fotos_cirugia':[file]}))\n"
        "  assert surgery.configurar_subida_cirugia_app(form,company)\n"
        "  assert form.surgery_upload_max_bytes==surgery.MAX_FILES_BYTES and field.clean([file])==[file]\n"
        "  file.size+=1\n"
        "  try: field.clean([file])\n"
        "  except ValidationError: pass\n"
        "  else: raise AssertionError('Upload boundary bypassed')\n"
        "  document=NS(fields={'archivo':forms.FileField(required=True)})\n"
        "  annex._configurar_widget(document,100)\n"
        "  assert document.mobile_annex_upload_max_bytes==2*1024*1024\n"
        "  assert document.fields['archivo'].widget.allow_multiple_selected\n"
        "  assert document.fields['archivo'].widget.attrs['data-mobile-annex-max-bytes']=='2097152'\n"
        "print('MOBILE_UPLOAD_COMPLETION_RUNTIME_OK')\n"
    )
    result = engine.run("Verificar 500M/2M sin consultas ni archivos reales", service + ["-c", code])
    if "MOBILE_UPLOAD_COMPLETION_RUNTIME_OK" not in result:
        raise engine.DeploymentError("La copia no cargó las políticas revisadas de subidas.")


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
        message = str(error) if isinstance(error, (engine.DeploymentError, engine.OverlayError)) else "Comprobación fallida; no mostrar datos o secretos."
        print("DEPLOY_STOPPED: " + message, file=sys.stderr)
        sys.exit(1)
