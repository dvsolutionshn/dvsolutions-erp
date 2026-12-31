"""Bounded surgery attachments on the existing four-clinic APP form.

Only request-local field presentation and validation are extended. The
original multiple-file validation, appointment save, permissions and storage
remain authoritative; no uploaded content is read or written by this module.
"""
from django import forms
from django.conf import settings

from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES


MAX_FILES_BYTES = 500 * 1024 * 1024
_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".heic")
_VIDEO_SUFFIXES = (".mp4", ".mov", ".webm", ".m4v")


def _accepted_surgery_file(upload):
    # These are precisely the existing _guardar_fotos_cirugia_cita criteria.
    content_type = (getattr(upload, "content_type", "") or "").lower()
    name = (getattr(upload, "name", "") or "").lower()
    return bool(
        content_type.startswith("image/") or name.endswith(_IMAGE_SUFFIXES)
        or content_type.startswith("video/") or name.endswith(_VIDEO_SUFFIXES)
    )


def _all_files(form, cleaned):
    """Count each multipart occurrence; avoid counting its cleaned alias twice."""
    files = getattr(form, "files", None)
    result = [upload for _, values in files.lists() for upload in values] if callable(
        getattr(files, "lists", None)
    ) else []
    available = {}
    for upload in result:
        identity = id(upload)
        available[identity] = available.get(identity, 0) + 1
    values = cleaned if isinstance(cleaned, (list, tuple)) else ([] if cleaned in (None, False) else [cleaned])
    for upload in values:
        identity = id(upload)
        if available.get(identity, 0):
            available[identity] -= 1
        else:
            result.append(upload)
    return result


def configurar_subida_cirugia_app(form, empresa):
    """Add only an aggregate bound and non-silent type errors to this form."""
    if getattr(empresa, "slug", None) not in EMPRESAS_CLINICAS_CON_ROLES:
        return False
    source = getattr(form, "empresa", None) or empresa
    if (getattr(source, "pk", None) is None
            or getattr(source, "slug", None) not in EMPRESAS_CLINICAS_CON_ROLES):
        return False
    field = form.fields.get("fotos_cirugia")
    if field is None or not callable(getattr(field, "clean", None)):
        return False
    form.surgery_upload_max_bytes = MAX_FILES_BYTES
    field.widget.attrs["data-surgery-upload-max-bytes"] = str(MAX_FILES_BYTES)
    max_files = getattr(settings, "DATA_UPLOAD_MAX_NUMBER_FILES", None)
    form.surgery_upload_max_files = max_files if (
        isinstance(max_files, int) and not isinstance(max_files, bool) and max_files >= 0
    ) else None
    if form.surgery_upload_max_files is not None:
        field.widget.attrs["data-surgery-upload-max-files"] = str(form.surgery_upload_max_files)
    else:
        field.widget.attrs.pop("data-surgery-upload-max-files", None)
    if getattr(field, "_clinic_surgery_upload_policy", False):
        return True
    original_clean = field.clean

    def clean_with_upload_limit(value, initial=None):
        cleaned = original_clean(value, initial)
        uploads = _all_files(form, cleaned)
        if form.surgery_upload_max_files is not None and len(uploads) > form.surgery_upload_max_files:
            raise forms.ValidationError(
                "El envío supera el máximo de %(limit)s archivos permitido por el sistema. "
                "Seleccione menos fotos o videos antes de guardar.",
                params={"limit": form.surgery_upload_max_files},
            )
        total = 0
        for upload in uploads:
            size = getattr(upload, "size", None)
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise forms.ValidationError("No se pudo comprobar el tamaño de uno de los adjuntos. Vuelva a seleccionar el archivo antes de guardar.")
            total += size
            if total > MAX_FILES_BYTES:
                raise forms.ValidationError("Los adjuntos superan 500 MB en total. Seleccione menos fotos o videos, o archivos más pequeños, antes de guardar.")
        if any(not _accepted_surgery_file(upload) for upload in uploads):
            raise forms.ValidationError("Uno de los adjuntos no es una foto o video compatible. Revise los archivos seleccionados; no se guardó la cita con adjuntos omitidos.")
        return cleaned

    field.clean = clean_with_upload_limit
    field._clinic_surgery_upload_policy = True
    return True
