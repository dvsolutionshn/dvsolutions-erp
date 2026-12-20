"""Record-bound photo intents over original permissions, fields and saves.

Profiles/products replace only their photo; surgery photos append through the
original CRM helper. Prior files are never removed. No catalog initialization,
header/stock mutation, public URL or global attachment-prefix exception exists.
"""
from copy import copy, deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath

from django import forms
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags

from clinica import views as clinical_original
from clinica.models import ManualReceta, Paciente, PacienteFotoEvolucion
from core.audit_context import audit_scope
from crm.forms import CitaClienteForm
from crm.models import CitaCirugiaFoto
from crm.views import _agenda_ver_detalles_clinicos, _cita_pertenece_agenda_espejo, _guardar_fotos_cirugia_cita
from facturacion.mobile_product_management import gestion_productos_disponible_app
from facturacion.models import Producto

from . import appointment_writes, documents, mutations, operations, patient_writes, product_writes, queries, write_forms
from .errors import APIError


FEATURES = {"product_photos": ("operations", "Foto del producto", "foto", "productos/fotos/"),
    "patient_photos": ("clinical", "Foto del paciente", "foto_perfil", "clinica/pacientes/perfil/"),
    "appointment_photos": ("clinical", "Fotos de la cirugía", "fotos_cirugia", "crm/citas/cirugias/")}
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
IMAGE_EXTENSIONS = list(IMAGE_FORMATS)
IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"]


def permissions(request):
    """Entry flags only; record guards and source policy always run again."""
    denied = {"workspace_operations_product_photos": False, "workspace_clinical_patient_photos": False,
              "workspace_clinical_appointment_photos": False}
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    if not user or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False) or not company:
        return denied
    products = bool(operations._base(request) and gestion_productos_disponible_app(request, company)["ver"])
    products = products or product_writes.permissions(request)["product_edit"]
    clinical = queries.capabilities(user, company)
    patients = clinical["patient_detail"] or patient_writes.permissions(request)["patient_edit"]
    appointments = False
    if company.slug in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA and clinical["agenda_read"]:
        readable = copy(request)
        readable.method = "GET"
        try:
            source, _readonly, details = queries._agenda_scope(readable, company)
            appointments = bool(details and source.slug in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA)
        except (PermissionDenied, Http404, APIError, ValueError):
            pass
    return {"workspace_operations_product_photos": bool(products), "workspace_clinical_patient_photos": bool(patients),
            "workspace_clinical_appointment_photos": appointments}


def _scope(feature, action, record_id=None, patient_id=None):
    """Closed five-field scope, pending registration by the common router owner."""
    if (not isinstance(feature, str) or feature not in FEATURES or action != _action(feature)
        or (feature == "patient_photos" and (record_id is not None or not _positive_id(patient_id)))
        or (feature != "patient_photos" and (not _positive_id(record_id) or patient_id is not None))):
        raise APIError("invalid_request", "La fotografía requiere su registro y empresa originales.")
    return {"family": FEATURES[feature][0], "feature": feature, "action": action,
            "record_id": record_id, "patient_id": patient_id}


def _positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1


def _action(feature):
    return "edit" if feature == "product_photos" else "configure"


@dataclass
class _Context:
    scope: dict
    company: object
    source: object
    obj: object
    original_form: object

    @property
    def feature(self):
        return self.scope["feature"]

    @property
    def part(self):
        return FEATURES[self.feature][2]


def _appointment_form(request, selected, source, appointment):
    if selected.slug not in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA or source.slug not in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA:
        raise PermissionDenied("La agenda seleccionada no admite fotos de cirugía.")
    # Inspect the ORIGINAL field before the native appointment editor removes
    # unsupported file inputs. Clinical visibility remains the original guard.
    form = CitaClienteForm(empresa=source, instance=appointment, usuario=request.user,
        ocultar_datos_clinicos=not _agenda_ver_detalles_clinicos(request.user, selected, source), initialize_catalogs=False)
    if "fotos_cirugia" not in form.fields or not form._servicio_es_cirugia(appointment.servicio_clinico):
        raise PermissionDenied("La cita no ofrece el campo original de fotos de cirugía.")
    return form


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False, write=True):
    scope = _scope(feature, action, record_id, patient_id)
    selected = request.empresa_erp
    if feature == "product_photos":
        if write:
            original = product_writes._context(request, record_id, lock=lock)
            if "foto" not in original.form.fields:
                raise PermissionDenied("El formulario original no ofrece una foto del producto.")
            return _Context(scope, selected, original.company, original.product, original.form)
        if not operations._base(request) or not gestion_productos_disponible_app(request, selected)["ver"]:
            raise PermissionDenied("No tiene permiso para consultar productos.")
        product = get_object_or_404(Producto, pk=record_id, empresa=selected, eliminado=False)
        product_writes.validate_product_state(selected, product)
        return _Context(scope, selected, selected, product, None)
    if feature == "patient_photos":
        if write:
            original = patient_writes._context(request, patient_id, lock=lock)
            if not callable(getattr(clinical_original, "_guardar_foto_perfil_paciente_formulario", None)):
                raise APIError("photo_save_unavailable", "Falta el guardado original compartido de la fotografía.", 503)
            form = patient_writes._form(original)
            if "foto_perfil" not in form.fields:
                raise PermissionDenied("El formulario original no ofrece una foto del paciente.")
            return _Context(scope, selected, selected, original.patient, form)
        queries._require(request.user, selected, "patient_detail")
        patient = get_object_or_404(Paciente, pk=patient_id, empresa=selected)
        return _Context(scope, selected, selected, patient, None)
    if write:
        original = appointment_writes._context(request, record_id, lock=lock)
        source, appointment = original.source, original.instance
    else:
        source, _readonly, _clinical = queries._agenda_scope(request, selected)
        appointment = get_object_or_404(queries._appointments(source), pk=record_id)
        if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(appointment, selected):
            raise Http404
    form = _appointment_form(request, selected, source, appointment)
    return _Context(scope, selected, source, appointment, form)


def _uploads(context):
    return [{"name": context.part, "label": FEATURES[context.feature][1], "required": True,
        "max_bytes": (8 * documents.MIB if context.feature == "patient_photos" else documents.MAX_UPLOAD_BYTES),
        "allowed_extensions": IMAGE_EXTENSIONS, "content_types": IMAGE_TYPES, "media_kind": "image"}]


def _revision(request, context):
    obj = context.obj
    state = {field.attname: field.value_from_object(obj) for field in obj._meta.concrete_fields}
    photos = product_writes._digest(obj.fotos_cirugia.all()) if context.feature == "appointment_photos" else ""
    return mutations.fingerprint({"actor": request.user.pk, "selected": context.company.pk, "source": context.source.pk,
        "scope": context.scope, "state": state, "photos": photos})


def prepare(request, feature, action=None, record_id=None, patient_id=None):
    action = _action(feature) if action is None else action
    context = _context(request, feature, action, record_id, patient_id)
    revision = _revision(request, context)
    key = mutations.issue(request, "workspace_save", record_id, revision, scope=context.scope)
    schema = write_forms.form_schema(forms.Form(), [], resource_id=record_id, revision=revision, submission_key=key)
    schema.update(scope=context.scope, title=FEATURES[feature][1], uploads=_uploads(context),
        multipart_max_bytes=documents.MAX_MULTIPART_BYTES,
        help_text="Se añade una foto sin reemplazar las anteriores." if feature == "appointment_photos" else "Sólo se cambia la foto. El archivo anterior se conserva.")
    if context.source.pk != context.company.pk:
        schema["source_company"] = {"slug": context.source.slug, "name": context.source.nombre,
                                    "initial": context.source.nombre[:1]}
    if feature == "patient_photos":
        schema["patient"] = {"id": context.obj.pk, "name": strip_tags(context.obj.nombre)}
    else:
        title = context.obj.nombre if feature == "product_photos" else context.obj.display_cliente
        schema["subject"] = {"id": context.obj.pk, "title": strip_tags(title)}
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, **kwargs):
    _context(request, feature, action, record_id, patient_id)
    raise APIError("invalid_request", "La fotografía no tiene relaciones editables.")


def _validate_photo(context, files):
    form = forms.Form(data={}, files=files)
    form.fields[context.part] = deepcopy(context.original_form.fields[context.part])
    form.fields[context.part].required = True
    if not form.is_valid():
        write_forms.validation_error(form)
    upload = form.cleaned_data[context.part]
    if context.feature == "patient_photos":
        # The original cleaner silently returns None for bad MIME/size. The
        # fingerprint preflight rejects them, and this check prevents fallback.
        context.original_form.cleaned_data = {context.part: upload}
        upload = context.original_form.clean_foto_perfil()
        if upload is None:
            form.add_error(context.part, "La fotografía no fue aceptada por el formulario original.")
            write_forms.validation_error(form)
    elif context.feature == "appointment_photos":
        if not isinstance(upload, list) or len(upload) != 1:
            raise APIError("invalid_request", "Seleccione una foto para añadir a la cirugía.")
        upload = upload[0]
    if context.feature != "product_photos":
        try:
            upload = forms.ImageField().clean(upload)
        except ValidationError as error:
            form.add_error(context.part, error)
            write_forms.validation_error(form)
    # Product already ran its original ImageField; the other original fields
    # are FileFields. Standard Django/Pillow verification adds a native-only
    # image boundary without re-encoding or rewriting the uploaded bytes.
    expected = IMAGE_FORMATS.get(PurePosixPath(upload.name).suffix.lower())
    if expected is None or getattr(getattr(upload, "image", None), "format", None) != expected:
        form.add_error(context.part, "La extensión no corresponde al formato real de la imagen JPG, PNG o WebP.")
        write_forms.validation_error(form)
    upload.seek(0)
    return upload


def _extra_references(name):
    # documents._cleanup already checks every original annex, including both
    # evolution fields. These additional owners may alias those same bytes.
    return (Producto.objects.filter(foto=name).exists() or Paciente.objects.filter(foto_perfil=name).exists()
        or CitaCirugiaFoto.objects.filter(imagen=name).exists() or ManualReceta.objects.filter(archivo=name).exists())


def _confirm_saved(context, name):
    """A skipped original save must not become a successful native receipt."""
    if context.feature == "product_photos":
        saved = Producto.objects.filter(pk=context.obj.pk, empresa=context.source, foto=name).exists()
    elif context.feature == "patient_photos":
        saved = (Paciente.objects.filter(pk=context.obj.pk, empresa=context.source, foto_perfil=name).exists()
            and PacienteFotoEvolucion.objects.filter(empresa=context.source, paciente=context.obj, imagen=name).exists())
    else:
        saved = CitaCirugiaFoto.objects.filter(cita=context.obj, empresa=context.source, imagen=name).exists()
        if context.obj.paciente_id:
            saved = saved and PacienteFotoEvolucion.objects.filter(
                empresa=context.source, paciente_id=context.obj.paciente_id, imagen=name, tipo="preoperatorio").exists()
    if not saved:
        raise APIError("photo_save_unavailable", "No se pudo confirmar la fotografía y su relación original.", 503)


def submit(request, feature, action, payload, record_id=None, patient_id=None, *, files=None):
    context = _context(request, feature, action, record_id, patient_id)
    if (not isinstance(payload, dict) or not isinstance(payload.get("fields"), dict) or payload["fields"]
        or not files or set(files) != {context.part}):
        raise APIError("invalid_request", "Seleccione una fotografía sin modificar otros campos.")
    metadata = documents._fingerprint_uploads(files, _uploads(context))
    prepared = {**payload, "fields": {documents.FILE_FINGERPRINT_KEY: metadata}}
    created = []

    def save(current, fields):
        if set(fields) != {documents.FILE_FINGERPRINT_KEY}:
            raise APIError("invalid_request", "La fotografía no admite otros campos.")
        upload = _validate_photo(current, files)
        prefix = FEATURES[feature][3]
        with audit_scope(user=request.user, reason="Fotografía desde aplicación clínica nativa"):
            if feature == "appointment_photos":
                pending = CitaCirugiaFoto(cita=current.obj, empresa=current.source, imagen=upload, creado_por=request.user)
                documents._write_one_file(pending, "imagen", prefix, created)
                _guardar_fotos_cirugia_cita(current.obj, [pending.imagen], request.user)
                name = pending.imagen.name
            else:
                previous = getattr(current.obj, current.part).name or ""
                setattr(current.obj, current.part, upload)
                documents._write_one_file(current.obj, current.part, prefix, created)
                if feature == "patient_photos":
                    current.original_form.cleaned_data[current.part] = current.obj.foto_perfil
                    clinical_original._guardar_foto_perfil_paciente_formulario(
                        current.obj, current.original_form, current.source, request.user, previous)
                else:
                    # Producto.save only runs full_clean then the normal save.
                    # Never invoke the generic stock/profile distribution here.
                    try:
                        current.obj.save(update_fields=["foto"])
                    except ValidationError:
                        form = forms.Form(data={})
                        form.is_valid()
                        form.add_error(None, "El producto contiene datos no compatibles con su validación original.")
                        write_forms.validation_error(form)
                name = getattr(current.obj, current.part).name
            _confirm_saved(current, name)
        return current.obj.pk

    try:
        return mutations.execute(request, "workspace_save", record_id, prepared,
            authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
            revision=lambda current: _revision(request, current), save=save, scope=context.scope)
    except Exception:
        documents._cleanup(created, is_referenced=_extra_references)
        raise


def _quarantine_file(context, field):
    """Validate every owner's path/aliases without opening legacy media."""
    name = documents._safe_path(field, FEATURES[context.feature][3])
    company = context.source
    patient_id = (context.obj.pk if context.feature == "patient_photos" else
        context.obj.paciente_id if context.feature == "appointment_photos" else None)
    products = Producto.objects.filter(foto=name)
    patients = Paciente.objects.filter(foto_perfil=name)
    appointments = CitaCirugiaFoto.objects.filter(imagen=name)
    if context.feature == "product_photos":
        products = products.exclude(pk=context.obj.pk, empresa=company)
    elif context.feature == "patient_photos":
        patients = patients.exclude(pk=patient_id, empresa=company)
    else:
        appointments = appointments.exclude(cita=context.obj, empresa=company)
    evolution = PacienteFotoEvolucion.objects.filter(Q(imagen=name) | Q(video=name))
    if patient_id is not None:
        own = evolution.filter(empresa=company, paciente_id=patient_id)
        if PurePosixPath(name).suffix.lower() in IMAGE_EXTENSIONS:
            own = own.filter(imagen=name)
        if not own.exists():
            raise PermissionDenied("Falta la relación original del archivo con la evolución del paciente.")
        evolution = evolution.exclude(empresa=company, paciente_id=patient_id)
    if products.exists() or patients.exists() or appointments.exists() or evolution.exists() or ManualReceta.objects.filter(archivo=name).exists():
        raise PermissionDenied("La fotografía contiene una referencia fuera de su registro autorizado.")
    for kind, model in documents.MODELS.items():
        if model is not PacienteFotoEvolucion:
            for part in documents.PARTS[kind]:
                if model.objects.filter(**{part: name}).exists():
                    raise PermissionDenied("La fotografía contiene una referencia documental no autorizada.")
    return name


def _checked_file(context, field, *, verify_body=True):
    name = _quarantine_file(context, field)
    if PurePosixPath(name).suffix.lower() not in IMAGE_EXTENSIONS:
        raise PermissionDenied("El archivo no es una fotografía compatible.")
    if verify_body:
        return _verify_image_file(field)
    try:
        if field.size > documents.MAX_READ_BYTES:
            raise APIError("document_too_large", "La fotografía se conserva completa; supera el límite de lectura de esta app.", 413)
    except (OSError, ValueError, SuspiciousFileOperation):
        raise Http404("La fotografía no está disponible.") from None
    return field  # Metadata availability is not an image certificate.


def _verify_image_file(field):
    """Bounded image/extension verification only, after a caller's own guards."""
    name = field.name or ""
    if PurePosixPath(name).suffix.lower() not in IMAGE_FORMATS:
        raise PermissionDenied("El archivo no es una fotografía compatible.")
    try:
        if field.size > documents.MAX_READ_BYTES:
            raise APIError("document_too_large", "La fotografía se conserva completa; supera el límite de lectura de esta app.", 413)
        field.open("rb")
        field.seek(0)
        body = field.read(documents.MAX_READ_BYTES + 1)
        if len(body) > documents.MAX_READ_BYTES:
            raise APIError("document_too_large", "La fotografía se conserva completa; supera el límite de lectura de esta app.", 413)
        # Legacy FileFields could contain PDF/random bytes despite an image
        # extension. Verify a bounded copy without changing the original file.
        probe = SimpleUploadedFile(PurePosixPath(name).name, body, content_type=documents.native_mime_type(name))
        try:
            checked = forms.ImageField().clean(probe)
            if getattr(getattr(checked, "image", None), "format", None) != IMAGE_FORMATS[PurePosixPath(name).suffix.lower()]:
                raise ValidationError("Unsupported native image")
        finally:
            probe.close()
        field.seek(0)
    except APIError:
        field.close()
        raise
    except (ValidationError, OSError, ValueError, SuspiciousFileOperation):
        field.close()
        raise Http404("La fotografía no está disponible.") from None
    return field


def file(request, feature, record_id=None, patient_id=None, *, photo_id=None):
    context = _context(request, feature, _action(feature), record_id, patient_id, write=False)
    if feature == "appointment_photos":
        if not _positive_id(photo_id):
            raise APIError("invalid_request", "Seleccione el adjunto de la cirugía.")
        row = get_object_or_404(CitaCirugiaFoto, pk=photo_id, cita=context.obj, empresa=context.source)
        field = row.imagen
    else:
        if photo_id is not None:
            raise APIError("invalid_request", "La fotografía pertenece a su registro original.")
        field = getattr(context.obj, context.part)
    if not field:
        raise Http404("El registro no tiene fotografía.")
    return _checked_file(context, field)


def _available_context(request, feature, action, record_id, patient_id, *, write):
    try:
        return _context(request, feature, action, record_id, patient_id, write=write)
    except (PermissionDenied, Http404, APIError, ValueError):
        return None


def descriptor(request, feature, record_id=None, patient_id=None):
    action = _action(feature)
    writable = _available_context(request, feature, action, record_id, patient_id, write=True)
    readable = _available_context(request, feature, action, record_id, patient_id, write=False)
    context = writable or readable
    if context is None:
        return None
    return {"scope": context.scope, "label": FEATURES[feature][1],
            "can_upload": writable is not None, "can_read": readable is not None}


def _file_metadata(context, field, photo_id):
    name = documents._safe_path(field, FEATURES[context.feature][3])
    extension = PurePosixPath(name).suffix.lower()
    if extension not in IMAGE_EXTENSIONS:
        raise PermissionDenied("El archivo no es una fotografía compatible.")
    available, too_large, size = False, False, None
    try:
        _checked_file(context, field, verify_body=False)
        size, available = field.size, True
    except Http404:
        pass
    except APIError as error:
        if error.code != "document_too_large":
            raise
        too_large, available = True, True
        try:
            size = field.size
        except (OSError, ValueError, SuspiciousFileOperation):
            available = False
    finally:
        field.close()
    return {"photo_id": photo_id, "extension": extension, "mime_type": documents.native_mime_type(name),
        "size": size, "can_view": bool(available and not too_large), "can_share": False,
        "available": available, "too_large": too_large}


def listing(request, feature, action, record_id=None, patient_id=None, *, page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id, write=False)
    _query, page, page_size = queries._parameters("", page, page_size)
    start = (page - 1) * page_size
    total, unsupported_count, files = 0, 0, []
    if feature == "appointment_photos":
        all_rows = CitaCirugiaFoto.objects.filter(cita=context.obj)
        if all_rows.exclude(empresa=context.source).exists():
            raise PermissionDenied("Un adjunto no corresponde al origen autorizado de la cirugía.")
        rows = all_rows.filter(empresa=context.source).order_by("-fecha_creacion", "-pk")
        # Quarantine the entire original collection first. Retain one bounded
        # page while counting supported photos and explicitly retained media.
        for row in rows.iterator(chunk_size=200):
            name = _quarantine_file(context, row.imagen)
            if PurePosixPath(name).suffix.lower() not in IMAGE_EXTENSIONS:
                unsupported_count += 1
                continue
            if start <= total < start + page_size:
                files.append((row.imagen, row.pk))
            total += 1
    else:
        field = getattr(context.obj, context.part)
        if field:
            name = _quarantine_file(context, field)
            if PurePosixPath(name).suffix.lower() not in IMAGE_EXTENSIONS:
                unsupported_count = 1
            else:
                total = 1
                files = [(field, None)] if start == 0 else []
    items = [_file_metadata(context, field, photo_id) for field, photo_id in files]
    more = start + page_size < total
    writable = _available_context(request, feature, action, record_id, patient_id, write=True) is not None
    return {"data": {"scope": context.scope, "label": FEATURES[feature][1], "can_upload": writable, "items": items,
                     "unsupported_count": unsupported_count},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more,
                 "next_page": page + 1 if more else None}}
