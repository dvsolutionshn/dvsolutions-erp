"""APP-only canonical review and non-navigating native-upload JSON replies.

The attempt marker correlates an iframe reply; it is neither authorization nor
an idempotency receipt. These helpers never save, stage files or retry a write.
Call them only after the existing view has enforced authentication/permissions.
"""
import json
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.utils import validate_file_name
from django.http import JsonResponse
from django.http.multipartparser import MultiPartParser
from django.urls import NoReverseMatch, reverse
from django.utils.cache import patch_vary_headers


APP_SLUGS = frozenset({"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"})
REVIEW_HEADER = "X-Validar-Cita-App"
ATTEMPT_FIELD = "__mobile_appointment_attempt"
FILES_FIELD = "__mobile_appointment_files"
MAX_METADATA_BYTES = 64 * 1024
_ATTEMPT = re.compile(r"[0-9a-fA-F]{32}\Z")


def _app_path(empresa):
    slug = getattr(empresa, "slug", None)
    if slug not in APP_SLUGS:
        return None
    try:
        return reverse("agenda_mobile", args=[slug])
    except NoReverseMatch:
        return None


def _app_post(request, empresa):
    expected = _app_path(empresa)
    return bool(request.method == "POST" and expected and getattr(request, "path", None) == expected)


def es_revision_app(request, empresa):
    """Detect opt-in without parsing POST/FILES before the view's authorization."""
    return bool(_app_post(request, empresa) and request.headers.get(REVIEW_HEADER) == "1")


def configurar_validacion_app(form, empresa):
    form.mobile_validation_enabled = getattr(empresa, "slug", None) in APP_SLUGS
    return form.mobile_validation_enabled


def _labels(form):
    labels = {name: str(field.label or name) for name, field in form.fields.items()}
    labels["__all__"] = "Formulario"
    return labels


def _errors(form):
    # ErrorList iteration yields text messages, not its HTML representation.
    return {str(name): [str(message) for message in messages] for name, messages in form.errors.items()}


def _json(payload, *, status=200, iframe=False):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "private, no-store"
    patch_vary_headers(response, ("Cookie",))
    if iframe:
        response["X-Frame-Options"] = "SAMEORIGIN"
        response["X-Content-Type-Options"] = "nosniff"
    return response


def _metadata(request, form):
    values = request.POST.getlist(FILES_FIELD) if hasattr(request.POST, "getlist") else [request.POST.get(FILES_FIELD, "[]")]
    if not values:
        values = ["[]"]
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValidationError("No se pudo comprobar la selección de archivos. Vuelva a revisarla.")
    raw = values[0]
    try:
        byte_count = len(raw.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValidationError("Los datos de la selección de archivos no son válidos.") from None
    if byte_count > MAX_METADATA_BYTES:
        raise ValidationError("Los datos de la selección de archivos superan el límite de revisión.")
    try:
        entries = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValidationError("Los datos de la selección de archivos no son válidos.") from None
    if not isinstance(entries, list):
        raise ValidationError("La selección de archivos debe ser una lista válida.")
    count_limit = getattr(settings, "DATA_UPLOAD_MAX_NUMBER_FILES", None)
    if isinstance(count_limit, int) and not isinstance(count_limit, bool) and count_limit >= 0 and len(entries) > count_limit:
        raise ValidationError("El envío supera el máximo de %(limit)s archivos permitido por el sistema.", params={"limit": count_limit})
    field_name = form.add_prefix("fotos_cirugia")
    result = []
    allowed_keys = {"field", "name", "size", "type", "lastModified"}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - allowed_keys
                or entry.get("field") != field_name or not isinstance(entry.get("name"), str)
                or not isinstance(entry.get("type"), str) or not isinstance(entry.get("size"), int)
                or isinstance(entry.get("size"), bool) or entry["size"] < 0
                or ("lastModified" in entry and (not isinstance(entry["lastModified"], int)
                    or isinstance(entry["lastModified"], bool) or entry["lastModified"] < 0))):
            raise ValidationError("Uno de los archivos seleccionados tiene datos de revisión no válidos.")
        # Match the real multipart parser's basename/unprintable sanitization;
        # do not invent a stricter accepted filename or a byte-bearing upload.
        name = MultiPartParser.sanitize_file_name(None, entry["name"])
        try:
            name = validate_file_name(name) if name is not None else ""
        except SuspiciousFileOperation:
            raise ValidationError("Uno de los nombres de archivo no es válido.") from None
        result.append(SimpleNamespace(name=name, size=entry["size"], content_type=entry["type"]))
    return result


def revisar_formulario_app(request, form, empresa, revisar_dia=None):
    """Validate the supplied canonical form and isolated file metadata only."""
    if not es_revision_app(request, empresa):
        return None
    labels = _labels(form)
    if request.FILES:
        return _json({"version": 1, "valid": False,
            "errors": {"__all__": ["La revisión no admite archivos reales. Los archivos se envían únicamente al guardar."]},
            "labels": labels, "aviso": None}, status=400)
    valid = form.is_valid()
    try:
        metadata = _metadata(request, form)
        field = form.fields.get("fotos_cirugia")
        disabled = field is not None and (field.disabled or field.widget.attrs.get("disabled") not in (None, False))
        if metadata and (field is None or disabled):
            raise ValidationError("Este formulario no permite adjuntar los archivos seleccionados.")
        if field is not None and not disabled:
            # The canonical MultipleFileField and request-local 500 MiB hook
            # validate metadata; never put these objects in form.files or
            # cleaned_data, where they could accidentally reach persistence.
            field.clean(metadata)
    except ValidationError as error:
        form.add_error("fotos_cirugia" if "fotos_cirugia" in form.fields else None, error)
        valid = False
    errors = _errors(form)
    valid = bool(valid and not errors)
    aviso = revisar_dia(request, form) if valid and callable(revisar_dia) else None
    return _json({"version": 1, "valid": valid, "errors": errors, "labels": labels, "aviso": aviso})


def _attempt(request, empresa):
    if not _app_post(request, empresa):
        return None
    values = request.POST.getlist(ATTEMPT_FIELD) if hasattr(request.POST, "getlist") else [request.POST.get(ATTEMPT_FIELD)]
    value = values[0] if len(values) == 1 else None
    return value if isinstance(value, str) and _ATTEMPT.fullmatch(value) else None


def responder_invalido_app(request, form, empresa):
    attempt = _attempt(request, empresa)
    if attempt is None:
        return None
    errors, aviso = _errors(form), getattr(form, "aviso_dia", None)
    if not errors and not aviso:
        return None
    return _json({"version": 1, "status": "invalid", "attempt": attempt,
        "errors": errors, "labels": _labels(form), "aviso": aviso}, status=422, iframe=True)


def responder_guardado_app(request, empresa, redirect_response):
    attempt = _attempt(request, empresa)
    if attempt is None:
        return redirect_response
    location = redirect_response.get("Location", "")
    try:
        target = urlsplit(location)
        safe = (redirect_response.status_code == 302 and location.startswith("/") and not location.startswith("//")
            and not target.scheme and not target.netloc and not target.fragment and "\\" not in location
            and not any(ord(character) < 32 or ord(character) == 127 for character in location)
            and target.path == _app_path(empresa))
    except (TypeError, ValueError):
        safe = False
    if not safe:
        return _json({"version": 1, "status": "unknown", "attempt": attempt,
            "errors": {"__all__": ["No se pudo confirmar el resultado. Revise la agenda antes de volver a enviar."]},
            "labels": {"__all__": "Resultado de la cita"}, "aviso": None}, status=400, iframe=True)
    return _json({"version": 1, "status": "saved", "attempt": attempt, "redirect": location}, iframe=True)
