#!/usr/bin/env python3
"""Publish only four-clinic APP document batches at 200 MiB; surgery stays 500."""
import argparse
from pathlib import Path
import subprocess
import sys

try:
    from . import deploy_mobile_surgery_uploads_release as engine
    from .mobile_annex_200mb_overlay import RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix
    from .mobile_annex_200mb_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits
except ImportError:
    import deploy_mobile_surgery_uploads_release as engine
    from mobile_annex_200mb_overlay import RUNTIME_FILES, STATIC_FILES, apply_overlay, build_overlay, static_prefix
    from mobile_annex_200mb_nginx import MAX_FILES_BYTES, BODY_LIMIT, patch_nginx, verify_live_limits


TAG = "mobile-annex-200mb"


def static_directory(active, commit):
    return engine._static_directory(active, commit, prefix=static_prefix(commit))


def publish_static(active, commit, files):
    return engine._publish_script(active, commit, files, static_files=STATIC_FILES, prefix=static_prefix(commit))


def source_check(release, user, group, commit):
    # Preserve maintenance, first-lot and professional-name checks, but not the
    # superseded document-2 MiB source checker from the previous profile.
    engine.previous_source_check(release, user, group)
    service = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
        "--property=WorkingDirectory=" + str(release), "--property=EnvironmentFile=" + str(engine.ENV_FILE),
        "--property=User=" + user, "--property=Group=" + group, str(engine.LIVE / ".venv/bin/python")]
    code = (
        "import os;os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
        "import django;django.setup();from pathlib import Path;from types import SimpleNamespace as NS;"
        "from django import forms;from django.db import connection;from django.urls import reverse,resolve;"
        "from django.template.loader import get_template;from crm import mobile_surgery_uploads as surgery;"
        "from clinica import mobile_annex_uploads as annex;from clinica.mobile_annexes import url_anexo_app;"
        f"expected=Path({str(release)!r});prefix={static_prefix(commit)!r};"
        "assert Path(annex.__file__).resolve()==expected/'clinica/mobile_annex_uploads.py';"
        "assert surgery.MAX_FILES_BYTES==500*1024*1024 and annex.MAX_FILES_BYTES==200*1024*1024;"
        "assert callable(annex.subir_anexo_app) and callable(annex.preparar_lote) and callable(annex.guardar_lote);"
        "assert prefix+'mobile_annexes.js' in get_template('clinica/mobile_annex_base.html').template.source;"
        "guard=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Unexpected SQL'));"
        "\nwith connection.execute_wrapper(guard):\n"
        " for slug in ('hospital_mia','medical_spa','luque_aestetic','serviciosmedicos'):\n"
        "  company=NS(slug=slug);patient=NS(pk=1)\n"
        "  for kind,route,part in (('examen','clinica_subir_examen_paciente_app','examenes'),('consentimiento','clinica_subir_consentimiento_paciente_app','consentimientos')):\n"
        "   url=reverse(route,args=[slug,1]);assert url==f'/{slug}/dashboard/clinica/pacientes/1/{part}/subir/app/'\n"
        "   match=resolve(url);assert match.func is annex.subir_anexo_app and match.kwargs['clase']==kind\n"
        "   assert url_anexo_app(company,patient,kind,subir=True)==url+'?app=1'\n"
        "  for category in ('laboratorio','radiologico','documento','remision','detalle_remision'):\n"
        "   url=reverse('clinica_subir_documento_categoria_paciente_app',args=[slug,1,category])\n"
        "   assert url==f'/{slug}/dashboard/clinica/pacientes/1/documentos/{category}/subir/app/'\n"
        "   match=resolve(url);assert match.func is annex.subir_anexo_app and match.kwargs['clase']=='documento'\n"
        "   assert url_anexo_app(company,patient,'documento',category,subir=True)==url+'?app=1'\n"
        "  assert '/subir/app/' not in url_anexo_app(company,patient,'documento','incapacidad',subir=True)\n"
        "  document=NS(fields={'archivo':forms.FileField(required=True)});annex._configurar_widget(document,100)\n"
        "  assert document.mobile_annex_upload_max_bytes==200*1024*1024\n"
        "  assert document.fields['archivo'].widget.allow_multiple_selected\n"
        "  assert document.fields['archivo'].widget.attrs['data-mobile-annex-max-bytes']=='209715200'\n"
        "print('MOBILE_ANNEX_200MB_RUNTIME_OK')\n"
    )
    result = engine.run("Verificar APP documentos 200M y cirugía 500M sin SQL", service + ["-c", code])
    if "MOBILE_ANNEX_200MB_RUNTIME_OK" not in result:
        raise engine.DeploymentError("La copia no cargó los aliases y límites documentales revisados.")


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
