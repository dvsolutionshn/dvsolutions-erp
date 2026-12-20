"""Original series creation with exact, source-revalidated durable receipts.

Single appointments keep their existing adapter. No series editor, file upload,
new group authority, automatic replay or delete operation is added here.
"""
from copy import copy, deepcopy
from datetime import date

from django.contrib.messages.storage.base import BaseStorage
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.utils import timezone

from core.audit_context import audit_scope
from crm.forms import CitaClienteForm
from crm.views import _guardar_cita_formulario, _profesional_pertenece_agenda_espejo, _cita_pertenece_agenda_espejo

from . import appointment_writes, mutations, queries, workspace_contract, write_forms
from .errors import APIError


SERIES_FIELDS = ("crear_serie", "cantidad_serie")
SERIES_SECTIONS = (*appointment_writes._SECTIONS, ("Serie de citas", SERIES_FIELDS))

# documents._write_files/_cleanup currently own a fixed set of attachment
# models/paths. Appointment photos alias patient evolution files; product and
# profile photos have different models and paths. Do not pretend that the
# existing cleanup checks are sufficient for those additional references.
PHOTO_INTEGRATION_PENDING = {
    "appointment": "Shared safe writer must recognize CitaCirugiaFoto and its patient-evolution alias.",
    "product": "Shared safe writer must recognize Producto.foto and preserve prior bytes.",
    "patient": "Shared safe writer must recognize the original profile/evolution save and preserve prior bytes.",
}


def permissions(request):
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return {"workspace_clinical_series": False}
    try:
        series_context(request)
    except (PermissionDenied, APIError, ValueError):
        return {"workspace_clinical_series": False}
    return {"workspace_clinical_series": True}


def catalog(request):
    return ([{"family": "clinical", "feature": "series", "title": "Agendar serie de citas",
        "kind": "collection", "can_read": False, "can_create": True, "can_configure": False}]
        if permissions(request)["workspace_clinical_series"] else [])


def listing(request, feature, *, q="", page=1, page_size=25, patient_id=None):
    _context(request, feature, "create", None, patient_id)
    _query, page, page_size = queries._parameters(q, page, page_size)
    return {"data": {"title": "Agendar serie de citas", "items": [], "can_create": True},
        "meta": {"page": page, "page_size": page_size, "total": 0, "has_more": False, "next_page": None}}


def detail(request, feature, record_id, *, patient_id=None):
    # Receipt IDs authorize nothing. Use the existing agenda/detail endpoints.
    raise Http404


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False):
    if feature != "series" or action != "create" or record_id is not None or patient_id is not None:
        raise APIError("invalid_request", "La serie requiere un contexto de creación nuevo.")
    return series_context(request, lock=lock)


def prepare(request, feature="series", action="create", record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    scope = workspace_contract.scope("clinical", "series", "create")
    revision = appointment_writes._revision(request, context)
    key = mutations.issue(request, "workspace_save", None, revision, scope=scope)
    schema = series_fields(context, request)
    schema.update(scope=scope, revision=revision, submission_key=key)
    if context.source.pk != context.selected.pk:
        schema["source_company"] = {"slug": context.source.slug, "name": context.source.nombre,
                                    "initial": context.source.nombre[:1]}
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    _context(request, feature, action, record_id, patient_id)
    return appointment_writes.options(request, field, q=q, page=page, page_size=page_size)


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    _context(request, feature, action, record_id, patient_id)
    authorized = {}
    def authorize():
        context = _context(request, feature, action, record_id, patient_id, lock=True)
        authorized["context"] = context
        return context
    def save(context, fields):
        result = save_series_atomic(request, context, fields)
        # Technical IDs only: never reconstruct a receipt from mutable UUID
        # group membership, and never persist patient names or submitted fields.
        return {"id": result["first_id"], "outcome": "series_created", "created_ids": result["created_ids"]}
    result = mutations.execute(request, "workspace_save", None, payload,
        authorize=authorize,
        revision=lambda context: appointment_writes._revision(request, context), save=save,
        scope=workspace_contract.scope("clinical", "series", "create"))
    return verify_series_receipt(authorized["context"], result)


def verify_series_receipt(context, result):
    """Pure bounded receipt projection plus authorized-scope existence check."""
    if (not isinstance(result, dict) or set(result) != {"id", "saved", "outcome", "created_ids", "count"}
            or result.get("saved") is not True or result.get("outcome") != "series_created"
            or not isinstance(result.get("id"), int) or isinstance(result.get("id"), bool)
            or not 0 < result["id"] <= 2**63 - 1):
        raise APIError("series_result_unavailable", "No se pudo confirmar el recibo de la serie.", 503)
    ids = result["created_ids"]
    if (not isinstance(ids, list) or not 2 <= len(ids) <= 30
            or any(not isinstance(pk, int) or isinstance(pk, bool) or not 0 < pk <= 2**63 - 1 for pk in ids)
            or len(set(ids)) != len(ids)
            or ids[0] != result["id"] or not isinstance(result["count"], int) or isinstance(result["count"], bool)
            or result["count"] != len(ids)):
        raise APIError("series_result_unavailable", "No se pudo confirmar el recibo de la serie.", 503)
    # A new role may resolve a different calendar source after the original
    # save. Never emit even technical IDs from an old, now unauthorized source.
    # Membership is checked from the durable receipt, not mutable UUID groups.
    eligible = queries._appointments(context.source).filter(pk__in=ids)
    if set(eligible.values_list("pk", flat=True)) != set(ids):
        raise PermissionDenied("La serie no pertenece al origen de agenda autorizado actualmente.")
    if context.selected.pk != context.source.pk and context.selected.slug == "serviciosmedicos":
        records = eligible.select_related(None).select_related("profesional_salud").only("id", "empresa_id", "responsable", "profesional_salud_id", "profesional_salud__nombre")
        if any(not _cita_pertenece_agenda_espejo(record, context.selected) for record in records):
            raise PermissionDenied("La serie ya no pertenece al profesional autorizado de esta agenda.")
    return {**result, "created_ids": list(ids)}


def series_context(request, *, lock=False):
    """Fresh original create permission, selected/source gate and source lock."""
    context = appointment_writes._context(request, lock=lock)
    for name in SERIES_FIELDS:
        context.form.fields[name] = deepcopy(CitaClienteForm.base_fields[name])
    context.form.initial["crear_serie"] = True
    raw = request.GET.get("date") or timezone.localdate().isoformat()
    if not isinstance(raw, str) or len(raw) != 10:
        raise ValueError("Invalid date")
    selected = date.fromisoformat(raw)
    if selected.isoformat() != raw:
        raise ValueError("Invalid date")
    context.form.initial["fecha_cita"] = selected
    return context


def series_fields(context, request):
    """Original form presentation; only prepare() issues a bound intent."""
    schema = write_forms.form_schema(context.form, SERIES_SECTIONS,
        resource_id=None, revision="", submission_key="")
    schema["appointment"] = appointment_writes.metadata(request, context)
    schema.update(title="Agendar serie de citas",
        submit_confirmation={"always": True, "title": "Generar serie de citas",
            "message": "Se crearán todas las citas indicadas a la misma hora, omitiendo los domingos según el formulario original.",
            "confirm_label": "Confirmar serie"})
    return schema


def validate_series(request, context, fields):
    """Same original form/validators; a disabled series never becomes one cite."""
    allowed = {name for _, names in SERIES_SECTIONS for name in names}
    data = appointment_writes.read_values(context, fields, allowed_names=allowed)
    form = context.form
    previous = "pendiente"
    state = data.get("estado") or previous
    if state != previous and not context.actions["cancelar" if state == "cancelada" else "estado"]:
        raise PermissionDenied("No tiene permiso para cambiar el estado de las citas.")
    form.data, form.is_bound, form._errors = data, True, None
    if not form.is_valid():
        write_forms.validation_error(form)
    if not form.cleaned_data.get("crear_serie") or not form.cleaned_data.get("inicios_serie"):
        form.add_error("crear_serie", "Esta pantalla genera una serie. Para una sola cita utilizá el formulario individual.")
        write_forms.validation_error(form)
    try:
        form.instance.validate_constraints()
    except ValidationError:
        form.add_error(None, "Las marcas o los datos de la serie no son compatibles.")
        write_forms.validation_error(form)
    professional = form.cleaned_data.get("profesional_salud")
    if context.selected.pk != context.source.pk and not _profesional_pertenece_agenda_espejo(professional, context.selected):
        raise PermissionDenied("No tiene permiso para asignar este profesional.")
    return form


def save_series_atomic(request, context, fields):
    """Internal callback inside the native transaction and durable receipt."""
    if not connection.in_atomic_block:
        raise RuntimeError("Series require the native mutation atomic boundary")
    form = validate_series(request, context, fields)
    notification_request = copy(request)
    notification_request._messages = BaseStorage(notification_request)
    try:
        with audit_scope(user=request.user, reason="Serie clínica desde aplicación nativa"):
            base, created = _guardar_cita_formulario(notification_request, context.source,
                form, defer_notifications=True)
    except ValidationError:
        form.add_error(None, "No se pudo guardar la serie. Revisá la disponibilidad y las restricciones del paciente.")
        write_forms.validation_error(form)
    expected = form.cleaned_data["cantidad_serie"]
    if len(created) != expected or not created or created[0].pk != base.pk or not base.grupo_atencion:
        raise APIError("series_result_unavailable", "No se pudo confirmar la serie completa.", 503)
    return {"first_id": base.pk, "created_ids": [row.pk for row in created],
        "source_company_slug": context.source.slug, "group": str(base.grupo_atencion)}
