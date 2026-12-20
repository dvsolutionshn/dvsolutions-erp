"""Append-only clinical attachments over original forms and protected storage.

No public URL, edit/delete action, file body in JSON, copied clinical validator
or manual-delivery operation. File receipts contain only the canonical HMAC;
upload hashes are temporary request data. Unknown overwrite storage fails shut.
"""

from dataclasses import dataclass
from datetime import date, datetime
import hashlib
from pathlib import Path, PurePosixPath
import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import UploadedFile
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.forms import (
    DocumentoClinicoPacienteForm, ExamenPacienteForm, IncapacidadClinicaForm,
    PacienteFotoEvolucionForm, PlanConsentimientoPDFForm,
)
from clinica.mobile_annexes import TIPOS_ARCHIVO_INLINE, permiso_anexos_app, puede_descargar_anexos
from clinica.models import (
    CitaClinica, ConsentimientoClinico, DocumentoClinicoPaciente, ExamenPaciente,
    ManualReceta, Paciente, PacienteFotoEvolucion, ProfesionalSalud, TratamientoPaciente,
)
from clinica.views import _puede_consultar_manual_receta, _puede_enviar_manuales_receta
from core.access import interfaz_clinica_activa, manuales_pdf_habilitados
from core.audit_context import audit_scope
from core.clinical_permissions import datos_paciente_limitados, pacientes_solo_tarjetas
from core.read_only_permissions import rol_solo_lectura
from crm.models import CitaCirugiaFoto, CitaCliente
from facturacion.models import Producto

from . import mutations, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError
from .history_reads import _memoized_request
from .queries import _parameters, _positive_integer


MIB = 1024 * 1024
MAX_UPLOAD_BYTES = 30 * MIB
MAX_MULTIPART_BYTES = MAX_READ_BYTES = 32 * MIB
KINDS = {"examen": "Exámenes", "evolucion": "Evolución", "consentimiento": "Consentimientos", "documento": "Documentos"}
CATEGORIES = dict(DocumentoClinicoPaciente.CATEGORIA_CHOICES)
MODELS = {"examen": ExamenPaciente, "evolucion": PacienteFotoEvolucion,
          "consentimiento": ConsentimientoClinico, "documento": DocumentoClinicoPaciente}
FORM_CLASSES = {"examen": ExamenPacienteForm, "evolucion": PacienteFotoEvolucionForm,
                "consentimiento": PlanConsentimientoPDFForm, "documento": DocumentoClinicoPacienteForm}
DATE_FIELDS = {"examen": "fecha_examen", "evolucion": "fecha", "consentimiento": "fecha_firma", "documento": "fecha_documento"}
PARTS = {"examen": ("archivo",), "evolucion": ("imagen", "video"), "consentimiento": ("archivo",), "documento": ("archivo",)}
PREFIXES = {("examen", "archivo"): "clinica/examenes/", ("evolucion", "imagen"): "clinica/pacientes/evolucion/",
            ("evolucion", "video"): "clinica/pacientes/evolucion/videos/", ("consentimiento", "archivo"): "clinica/consentimientos/",
            ("documento", "archivo"): "clinica/documentos/"}
PDF_IMAGES = [".pdf", ".jpg", ".jpeg", ".png", ".webp"]
FILE_FINGERPRINT_KEY = "_native_files"
EVOLUTION_IMAGE_ALIAS_PREFIXES = ("clinica/pacientes/perfil/", "crm/citas/cirugias/")


def native_mime_type(name):
    extension = PurePosixPath(name).suffix.lower()
    return {".doc": "application/msword", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}.get(
        extension, TIPOS_ARCHIVO_INLINE.get(extension, "application/octet-stream"))


def _base(request, *, patient_scope=True):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
                and not getattr(user, "retirado_control", False)
                and company and getattr(company, "slug", None) in ALLOWED_COMPANIES and getattr(company, "activa", False)
                and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
                and (user.is_superuser or company.licencia_operativa)
                and company.tiene_modulo_activo("clinica_medica")
                and (not patient_scope or not pacientes_solo_tarjetas(user, company)))


def permissions(request):
    context = _memoized_request(request)
    base = _base(context)
    return {"clinical_documents_read": bool(base and permiso_anexos_app(context, context.empresa_erp)),
            "clinical_documents_download": bool(base and puede_descargar_anexos(context, context.empresa_erp)),
            "clinical_documents_create": bool(base and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                and not rol_solo_lectura(context.user, context.empresa_erp, "clinica")
                and permiso_anexos_app(context, context.empresa_erp, subir=True)),
            "clinical_manuals_read": bool(_base(context, patient_scope=False)
                and manuales_pdf_habilitados(context.empresa_erp)
                and _puede_consultar_manual_receta(context.user, context.empresa_erp)),
            "clinical_manuals_share": bool(_base(context, patient_scope=False)
                and manuales_pdf_habilitados(context.empresa_erp)
                and not rol_solo_lectura(context.user, context.empresa_erp, "clinica")
                and _puede_consultar_manual_receta(context.user, context.empresa_erp)
                and _puede_enviar_manuales_receta(context.user, context.empresa_erp))}


def can_open(request):
    allowed = permissions(request)
    return allowed["clinical_documents_read"] or allowed["clinical_documents_create"]


def _scope(kind, category=None):
    if not isinstance(kind, str) or kind not in KINDS:
        raise Http404("El tipo de anexo no está disponible.")
    category = category or ""
    if (kind == "documento" and category not in CATEGORIES) or (kind != "documento" and category):
        raise Http404("La categoría documental no está disponible.")
    return {"kind": kind, "category": category}


def _patient(request, patient_id, *, write=False, lock=False):
    if write and not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El registro de documentos no está habilitado.", 403)
    # Writes use the freshly authenticated request, never a reader's memoized
    # capability. The transaction locks Session before this own patient row.
    context = request if write else _memoized_request(request)
    allowed = bool(_base(context) and permiso_anexos_app(context, context.empresa_erp, subir=write))
    if write:
        allowed = allowed and not rol_solo_lectura(context.user, context.empresa_erp, "clinica")
    if not allowed:
        raise PermissionDenied("No tiene permiso para esta acción documental.")
    query = Paciente.objects.only("id", "empresa_id", "nombre", "activo")
    if lock:
        query = query.select_for_update()
    patient = get_object_or_404(query, pk=_positive_integer(patient_id, maximum=2**63 - 1), empresa=context.empresa_erp)
    return context, patient


def _integrity(company, patient, kind):
    rows = MODELS[kind].objects.filter(paciente_id=patient.pk)
    if rows.exclude(empresa_id=company.pk).exists():
        raise PermissionDenied("Un anexo no corresponde a este expediente.")
    if kind == "documento":
        own = ProfesionalSalud.objects.filter(empresa=company).values("pk")
        if rows.filter(profesional_id__isnull=False).exclude(profesional_id__in=own).exists():
            raise PermissionDenied("Un profesional no corresponde a este expediente.")
    if kind == "consentimiento":
        for relation, model in (("tratamiento", TratamientoPaciente), ("cita", CitaClinica)):
            own = model.objects.filter(empresa=company, paciente=patient).values("pk")
            if rows.filter(**{relation + "_id__isnull": False}).exclude(**{relation + "_id__in": own}).exists():
                raise PermissionDenied("Una relación clínica no corresponde a este expediente.")


def _rows(company, patient, kind, category=""):
    rows = MODELS[kind].objects.filter(empresa=company, paciente=patient)
    if kind == "documento":
        rows = rows.select_related("profesional", "creado_por")
        if category:
            rows = rows.filter(categoria=category)
    elif kind == "consentimiento":
        rows = rows.select_related("tratamiento", "cita")
    else:
        rows = rows.select_related("subido_por" if kind == "examen" else "creado_por")
    return rows.order_by("-" + DATE_FIELDS[kind], "-pk")


def _check_loaded(company, patient, kind, item):
    if item.empresa_id != company.pk or item.paciente_id != patient.pk:
        raise PermissionDenied("El anexo no corresponde a este expediente.")
    for relation in (("profesional",) if kind == "documento" else ("tratamiento", "cita") if kind == "consentimiento" else ()):
        if getattr(item, relation + "_id"):
            linked = getattr(item, relation)
            if linked is None or linked.empresa_id != company.pk or (relation != "profesional" and linked.paciente_id != patient.pk):
                raise PermissionDenied("Una relación del anexo no corresponde a este expediente.")


def _safe_path(field, prefix):
    name = field.name or ""
    path = PurePosixPath(name)
    if (not name or "\\" in name or "\x00" in name or path.is_absolute() or ".." in path.parts
            or ":" in name or not name.startswith(prefix) or str(path) != name):
        raise PermissionDenied("La ubicación del archivo no es compatible.")
    try:
        local = Path(field.storage.path(name))
        anchor = Path(field.storage.location).resolve()
    except (NotImplementedError, AttributeError):
        return name  # Object-store keys still obey the fixed original prefix.
    try:
        local.resolve().relative_to(anchor)
        relative = local.relative_to(Path(field.storage.location))
        current = Path(field.storage.location)
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError
    except (ValueError, OSError, RuntimeError):
        raise PermissionDenied("La ubicación del archivo no es compatible.")
    return name


def _foreign_aliases(company, patient, names):
    forbidden = set()
    if not names:
        return forbidden
    for kind, model in MODELS.items():
        rows = model.objects.exclude(empresa=company, paciente=patient)
        for part in PARTS[kind]:
            forbidden.update(rows.filter(**{part + "__in": names}).values_list(part, flat=True))
    return forbidden


def _read_path(context, patient, item, kind, part, field):
    """Read original profile/surgery image aliases only in their own evolution.

    The authorized historical evolution row is the authority, not the current
    profile or an agenda permission. Existing references must still be original
    compatible kinds owned by this same patient and company.
    """
    name = field.name or ""
    prefix = next((value for value in EVOLUTION_IMAGE_ALIAS_PREFIXES if name.startswith(value)), None)
    if kind != "evolucion" or part != "imagen" or prefix is None:
        return _safe_path(field, PREFIXES[kind, part])
    company = context.empresa_erp
    _check_loaded(company, patient, kind, item)
    name = _safe_path(field, prefix)
    evolution = PacienteFotoEvolucion.objects.filter(imagen=name)
    if (not evolution.filter(pk=item.pk, empresa=company, paciente=patient).exists()
        or evolution.exclude(empresa=company, paciente=patient).exists()
        or PacienteFotoEvolucion.objects.filter(video=name).exists()):
        raise PermissionDenied("La imagen no corresponde a la evolución autorizada.")
    for model_kind, model in MODELS.items():
        if model is PacienteFotoEvolucion:
            continue
        if any(model.objects.filter(**{model_part: name}).exists() for model_part in PARTS[model_kind]):
            raise PermissionDenied("La imagen contiene una referencia documental no compatible.")
    profiles = Paciente.objects.filter(foto_perfil=name)
    appointments = CitaCirugiaFoto.objects.filter(imagen=name)
    if prefix == EVOLUTION_IMAGE_ALIAS_PREFIXES[0]:
        profiles = profiles.exclude(pk=patient.pk, empresa=company)
    else:
        compatible = CitaCliente.objects.filter(empresa=company, paciente=patient).values("pk")
        appointments = appointments.exclude(empresa=company, cita_id__in=compatible)
    if (profiles.exists() or appointments.exists() or Producto.objects.filter(foto=name).exists()
        or ManualReceta.objects.filter(archivo=name).exists()):
        raise PermissionDenied("La imagen contiene una referencia fuera de su expediente autorizado.")
    return name


def _stamp(value):
    if isinstance(value, datetime):
        return timezone.localtime(value).replace(tzinfo=None).isoformat(timespec="seconds")
    return value.isoformat() if isinstance(value, date) else str(value or "")


def _files(context, patient, item, kind, forbidden):
    allowed = puede_descargar_anexos(context, context.empresa_erp)
    result = []
    for part in PARTS[kind]:
        field = getattr(item, part)
        if not field:
            continue
        name = _read_path(context, patient, item, kind, part, field)
        if name in forbidden:
            raise PermissionDenied("El archivo pertenece a otro expediente.")
        size, available = None, False
        if allowed:
            try:
                size, available = field.size, True
            except (OSError, ValueError, SuspiciousFileOperation):
                pass
        extension = PurePosixPath(name).suffix.lower()
        too_large = size is not None and size > MAX_READ_BYTES
        result.append({"part": part, "label": "Imagen" if part == "imagen" else "Video" if part == "video" else "Archivo",
                       "extension": extension, "mime_type": native_mime_type(name),
                       "size": size, "available": available, "max_read_bytes": MAX_READ_BYTES, "too_large": too_large,
                       "can_view": bool(allowed and available and not too_large), "can_download": bool(allowed and available and not too_large),
                       "can_share": bool(allowed and available and not too_large)})
    return result


def _serialize(context, patient, kind, item, forbidden):
    _check_loaded(context.empresa_erp, patient, kind, item)
    metadata = []
    for name, label in {"examen": (("laboratorio", "Laboratorio / centro"),), "evolucion": (),
                        "consentimiento": (("version", "Versión"), ("firmado_por", "Firmado por")),
                        "documento": (("entidad", "Origen / centro"), ("fecha_inicio", "Inicio"), ("fecha_fin", "Fin"), ("dias", "Días indicados"))}[kind]:
        value = getattr(item, name)
        if value not in (None, ""):
            metadata.append({"label": label, "value": _stamp(value)})
    for relation, label in (("profesional", "Profesional"),) if kind == "documento" else (("tratamiento", "Tratamiento"), ("cita", "Cita")) if kind == "consentimiento" else ():
        value = getattr(item, relation)
        if value:
            metadata.append({"label": label, "value": _stamp(value.fecha_hora) if relation == "cita" else value.nombre})
    return {"id": item.pk, "patient_id": patient.pk, "kind": kind,
            "category": item.categoria if kind == "documento" else "", "title": item.titulo,
            "occurred_at": _stamp(getattr(item, DATE_FIELDS[kind])), "created_at": _stamp(item.fecha_creacion),
            "status": getattr(item, "estado", ""), "status_label": item.get_estado_display() if kind == "consentimiento" else "",
            "description": getattr(item, "descripcion", "") or "", "metadata": metadata,
            "files": _files(context, patient, item, kind, forbidden)}


def listing(request, patient_id, kind="examen", category=None, q="", page=1, page_size=25):
    category = _scope(kind, category)["category"]
    context, patient = _patient(request, patient_id)
    _integrity(context.empresa_erp, patient, kind)
    q, page, page_size = _parameters(q, page, page_size)
    rows = _rows(context.empresa_erp, patient, kind, category)
    if q:
        rows = rows.filter(titulo__icontains=q)
    total, start = rows.count(), (page - 1) * page_size
    records = list(rows[start:start + page_size + 1])
    names = {getattr(row, part).name for row in records for part in PARTS[kind] if getattr(row, part)}
    forbidden = _foreign_aliases(context.empresa_erp, patient, names)
    create = permissions(request)["clinical_documents_create"]
    return {"data": {"patient": {"id": patient.pk, "name": patient.nombre}, "can_create": create,
                     "kinds": [{"key": key, "label": label, "can_create": create} for key, label in KINDS.items()],
                     "categories": [{"key": key, "label": label} for key, label in CATEGORIES.items()],
                     "items": [_serialize(context, patient, kind, row, forbidden) for row in records[:page_size]]},
            "meta": {"page": page, "page_size": page_size, "total": total, "has_more": len(records) > page_size,
                     "next_page": page + 1 if len(records) > page_size else None,
                     "projection": "limited" if datos_paciente_limitados(context.user, context.empresa_erp) else "full"}}


def creation_catalog(request, patient_id):
    """Upload-only users can choose a form without querying prior attachments."""
    _, patient = _patient(request, patient_id, write=True)
    return {"patient": {"id": patient.pk, "name": patient.nombre}, "can_create": True,
            "kinds": [{"key": key, "label": label, "can_create": True} for key, label in KINDS.items()],
            "categories": [{"key": key, "label": label} for key, label in CATEGORIES.items()]}


def _record(request, patient_id, kind, record_id):
    _scope(kind, "documento" if kind == "documento" else None)
    context, patient = _patient(request, patient_id)
    _integrity(context.empresa_erp, patient, kind)
    item = get_object_or_404(_rows(context.empresa_erp, patient, kind), pk=_positive_integer(record_id, maximum=2**63 - 1))
    _check_loaded(context.empresa_erp, patient, kind, item)
    return context, patient, item


def detail(request, patient_id, kind, record_id):
    context, patient, item = _record(request, patient_id, kind, record_id)
    names = {getattr(item, part).name for part in PARTS[kind] if getattr(item, part)}
    return _serialize(context, patient, kind, item, _foreign_aliases(context.empresa_erp, patient, names))


def file(request, patient_id, kind, record_id, part="archivo"):
    context, patient, item = _record(request, patient_id, kind, record_id)
    if part not in PARTS[kind] or not puede_descargar_anexos(context, context.empresa_erp):
        raise PermissionDenied("No tiene permiso para abrir o compartir este archivo.")
    field = getattr(item, part)
    if not field:
        raise Http404("El registro no tiene este archivo.")
    name = _read_path(context, patient, item, kind, part, field)
    if name in _foreign_aliases(context.empresa_erp, patient, {name}):
        raise PermissionDenied("El archivo pertenece a otro expediente.")
    try:
        if field.size > MAX_READ_BYTES:
            raise APIError("document_too_large", "El archivo se conserva completo; supera el límite de lectura de esta app (32 MiB).", 413)
    except (OSError, ValueError, SuspiciousFileOperation):
        raise Http404("El archivo no está disponible.")
    if kind == "evolucion" and part == "imagen" and name.startswith(EVOLUTION_IMAGE_ALIAS_PREFIXES):
        # Local import avoids a document/photo module import cycle. This helper
        # verifies bytes only; clinical authorization above remains unchanged.
        from .native_photos import _verify_image_file
        return _verify_image_file(field)
    return field


@dataclass
class _FormContext:
    patient: object
    kind: str
    category: str
    form: object


def _form_context(request, patient_id, kind, category=None, *, lock=False):
    scope = _scope(kind, category)
    _, patient = _patient(request, patient_id, write=True, lock=lock)
    cls = IncapacidadClinicaForm if kind == "documento" and scope["category"] == "incapacidad" else FORM_CLASSES[kind]
    kwargs = {"empresa": request.empresa_erp, "usuario": request.user}
    if kind == "documento" and scope["category"] != "incapacidad":
        kwargs["categoria"] = scope["category"]
    return _FormContext(patient, kind, scope["category"], cls(**kwargs))


def _revision(request, context):
    return mutations.fingerprint({"company": request.empresa_erp.pk, "patient": context.patient.pk,
                                  "active": context.patient.activo, "name": context.patient.nombre,
                                  "kind": context.kind, "category": context.category})


def _uploads(context):
    result = []
    for name in PARTS[context.kind]:
        field = context.form.fields[name]
        limit = 10 * MIB if name == "imagen" else 15 * MIB if context.kind == "consentimiento" else MAX_UPLOAD_BYTES
        extensions = [".jpg", ".jpeg", ".png", ".webp"] if name == "imagen" else [".mp4", ".mov", ".webm", ".avi"] if name == "video" else [".pdf"] if context.kind == "consentimiento" else PDF_IMAGES + ([".doc", ".docx"] if context.kind == "documento" and context.category != "incapacidad" else [])
        result.append({"name": name, "label": str(field.label or name), "required": field.required,
                       "max_bytes": limit, "allowed_extensions": extensions,
                       "content_types": sorted({TIPOS_ARCHIVO_INLINE.get(ext, "application/msword" if ext == ".doc" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document" if ext == ".docx" else "application/octet-stream") for ext in extensions}
                                               | ({"application/x-pdf"} if ".pdf" in extensions else set())),
                       "media_kind": "image" if name == "imagen" else "video" if name == "video" else "file"})
    return result


def prepare(request, patient_id, kind="examen", category=None):
    context = _form_context(request, patient_id, kind, category)
    revision = _revision(request, context)
    scope = {"patient_id": context.patient.pk, "kind": kind, "category": context.category}
    key = mutations.issue(request, "document_create", context.patient.pk, revision, scope=scope)
    schema = write_forms.form_schema(context.form, [("Datos del documento", list(context.form.fields))],
                                    resource_id=None, revision=revision, submission_key=key)
    schema.update({"scope": scope, "patient": {"id": context.patient.pk, "name": context.patient.nombre},
                   "uploads": _uploads(context), "multipart_max_bytes": MAX_MULTIPART_BYTES})
    return schema


def _fingerprint_files(context, files):
    if set(files) - set(PARTS[context.kind]):
        raise APIError("invalid_request", "El formulario contiene un archivo no editable.")
    return _fingerprint_uploads(files, _uploads(context))


def _fingerprint_uploads(files, uploads, *, max_total_bytes=MAX_UPLOAD_BYTES):
    """Fingerprint files against a code-owned upload schema, never request rules."""
    metadata, limits = {}, {item["name"]: item for item in uploads}
    if set(files) - set(limits):
        raise APIError("invalid_request", "El formulario contiene un archivo no editable.")
    total = 0
    for name in files:
        values = files.getlist(name) if hasattr(files, "getlist") else [files[name]]
        if len(values) != 1 or not isinstance(values[0], UploadedFile):
            raise APIError("invalid_request", "Seleccione sólo un archivo por campo.")
        upload = values[0]
        if (PurePosixPath(upload.name).suffix.lower() not in limits[name]["allowed_extensions"]
                or upload.content_type not in limits[name]["content_types"]):
            raise APIError("invalid_upload", "El tipo de archivo no corresponde a las opciones del formulario.", 422)
        if upload.size > limits[name]["max_bytes"]:
            raise APIError("upload_too_large", "El archivo supera el límite indicado para este formulario.", 413)
        digest, measured = hashlib.sha256(), 0
        for chunk in upload.chunks():
            measured += len(chunk)
            if measured > limits[name]["max_bytes"]:
                raise APIError("upload_too_large", "El archivo supera el límite indicado para este formulario.", 413)
            digest.update(chunk)
        upload.seek(0)
        total += measured
        if measured != upload.size or total > max_total_bytes:
            raise APIError("upload_too_large", "El tamaño de los archivos no es compatible con este formulario.", 413)
        metadata[name] = {"sha256": digest.hexdigest(), "size": measured,
                          "name": upload.name, "content_type": upload.content_type}
    return metadata


def _write_files(record, context, created):
    for part in PARTS[context.kind]:
        _write_one_file(record, part, PREFIXES[context.kind, part], created)


def _write_one_file(record, part, prefix, created):
    """Write one new upload using an internal, code-owned storage prefix."""
    field = getattr(record, part)
    if not field:
        return
    storage = field.storage
    if storage.__class__ is not FileSystemStorage or getattr(storage, "_allow_overwrite", False):
        raise APIError("storage_unavailable", "La carga segura no está disponible en este almacenamiento.", 503)
    extension = PurePosixPath(field.name).suffix.lower()
    token = uuid.uuid4().hex
    candidate = token + extension
    # Django's backend filename generator uses platform separators on
    # Windows. Normalize only this internally generated UUID path; stored
    # or caller-supplied backslashes remain denied by _safe_path.
    expected = field.field.generate_filename(record, candidate).replace("\\", "/")
    field.name = expected
    _safe_path(field, prefix)
    if storage.exists(expected):
        raise APIError("storage_unavailable", "No se pudo preparar una ubicación nueva para el archivo.", 503)
    upload = field.file
    upload.seek(0)
    try:
        field.save(candidate, upload, save=False)
    except (OSError, ValueError, SuspiciousFileOperation):
        raise APIError("storage_unavailable", "No se pudo guardar el archivo nuevo de forma segura.", 503) from None
    name = _safe_path(field, prefix)
    if not PurePosixPath(name).name.startswith(token):
        raise APIError("storage_unavailable", "No se pudo confirmar la ubicación del archivo nuevo.", 503)
    created.append((storage, name, token))


def _cleanup(created, *, is_referenced=None):
    """Remove proven new files; an extra code-owned name check is additive.

    Only an explicit False from the callback permits removal; unknown results
    and lookup failures retain bytes, as do the original annex references.
    """
    for storage, name, token in created:
        try:
            # If the transaction outcome is unknown or any row references it,
            # keep the bytes. Never risk deleting an already committed file.
            referenced = any(model.objects.filter(**{part: name}).exists() for kind, model in MODELS.items() for part in PARTS[kind])
            if not referenced and is_referenced is not None:
                referenced = is_referenced(name) is not False
            if not referenced and PurePosixPath(name).name.startswith(token):
                storage.delete(name)
        except Exception:
            pass  # No absolute path, clinical field or raw error enters logs.


def submit(request, payload, files, patient_id, kind="examen", category=None):
    context = _form_context(request, patient_id, kind, category)
    if not isinstance(payload, dict) or not isinstance(payload.get("fields"), dict) or FILE_FINGERPRINT_KEY in payload["fields"]:
        raise APIError("invalid_request", "Revisá los datos del formulario.")
    metadata = _fingerprint_files(context, files)
    prepared = {**payload, "fields": {**payload["fields"], FILE_FINGERPRINT_KEY: metadata}}
    scope = {"patient_id": context.patient.pk, "kind": kind, "category": context.category}
    created = []

    def authorize():
        return _form_context(request, patient_id, kind, category, lock=True)

    def save(current, fields):
        fields = {name: value for name, value in fields.items() if name != FILE_FINGERPRINT_KEY}
        data = write_forms.read_values(current.form, fields)
        current.form.data, current.form.files, current.form.is_bound = data, files, True
        if not current.form.is_valid():
            write_forms.validation_error(current.form)
        record = current.form.save(commit=False)
        record.empresa, record.paciente = request.empresa_erp, current.patient
        if kind == "examen":
            record.subido_por = request.user
        elif kind in {"evolucion", "documento"}:
            record.creado_por = request.user
        if kind == "documento":
            record.categoria = current.category
            if current.category == "incapacidad" and not record.titulo:
                record.titulo = "Incapacidad medica"
        elif kind == "consentimiento":
            record.contenido = record.contenido or "Plan de consentimiento firmado cargado en PDF."
        _check_loaded(request.empresa_erp, current.patient, kind, record)
        _write_files(record, current, created)
        with audit_scope(user=request.user, reason="Adjunto desde aplicación clínica nativa"):
            record.save()
        return record.pk

    try:
        return mutations.execute(request, "document_create", context.patient.pk, prepared,
                                 authorize=authorize, revision=lambda current: _revision(request, current), save=save, scope=scope)
    except Exception:
        _cleanup(created)
        raise


def options(request, patient_id, kind="examen", category=None, **kwargs):
    _form_context(request, patient_id, kind, category)
    raise APIError("invalid_request", "Este formulario no tiene relaciones editables.")


def _manual_scope(request):
    context = _memoized_request(request)
    if not permissions(request)["clinical_manuals_read"]:
        raise PermissionDenied("No tiene permiso para consultar manuales PDF.")
    return context


def _manual_data(context, item):
    if item.empresa_id != context.empresa_erp.pk:
        raise PermissionDenied("El manual no corresponde a esta empresa.")
    field = item.archivo
    size, available = None, False
    if field:
        _safe_path(field, f"clinica/manuales_recetas/empresa_{context.empresa_erp.pk}/")
        try:
            size, available = field.size, True
        except (OSError, ValueError, SuspiciousFileOperation):
            pass
    too_large = size is not None and size > MAX_READ_BYTES
    share = (not rol_solo_lectura(context.user, context.empresa_erp, "clinica")
             and _puede_enviar_manuales_receta(context.user, context.empresa_erp))
    return {"id": item.pk, "title": item.titulo, "description": item.descripcion,
            "active": item.activo, "created_at": _stamp(item.fecha_creacion),
            "files": [{"part": "archivo", "label": "Manual PDF", "extension": ".pdf", "mime_type": "application/pdf",
                       "size": size, "max_read_bytes": MAX_READ_BYTES, "too_large": too_large, "available": available,
                       "can_view": bool(available and not too_large), "can_download": bool(available and not too_large),
                       "can_share": bool(share and available and not too_large)}] if field else []}


def manuals(request, q="", page=1, page_size=25):
    context = _manual_scope(request)
    q, page, page_size = _parameters(q, page, page_size)
    rows = ManualReceta.objects.filter(empresa=context.empresa_erp, activo=True).order_by("titulo", "pk")
    if q:
        rows = rows.filter(titulo__icontains=q)
    total, start = rows.count(), (page - 1) * page_size
    items = list(rows[start:start + page_size + 1])
    return {"data": {"items": [_manual_data(context, item) for item in items[:page_size]]},
            "meta": {"page": page, "page_size": page_size, "total": total, "has_more": len(items) > page_size,
                     "next_page": page + 1 if len(items) > page_size else None}}


def manual_detail(request, manual_id):
    context = _manual_scope(request)
    item = get_object_or_404(ManualReceta, pk=_positive_integer(manual_id, maximum=2**63 - 1), empresa=context.empresa_erp)
    return _manual_data(context, item)


def manual_file(request, manual_id):
    context = _manual_scope(request)
    item = get_object_or_404(ManualReceta, pk=_positive_integer(manual_id, maximum=2**63 - 1), empresa=context.empresa_erp)
    if not item.archivo or PurePosixPath(item.archivo.name).suffix.lower() != ".pdf":
        raise Http404("El manual no tiene un PDF disponible.")
    info = _manual_data(context, item)["files"][0]
    if info["too_large"]:
        raise APIError("document_too_large", "El PDF se conserva completo; supera el límite de lectura de esta app (32 MiB).", 413)
    if not info["available"]:
        raise Http404("El PDF no está disponible.")
    return item.archivo
