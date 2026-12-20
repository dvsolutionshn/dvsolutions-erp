"""Original patient invitations and nonclinical monitoring, with ephemeral URLs.

The receipt stores only the original preconsultation ID. Replaying a saved
request confirms that ID, never reconstructs a secret or sends a message.
"""
from copy import copy
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404, QueryDict
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import strip_tags
from django.views.decorators.debug import sensitive_variables

from clinica.models import CitaClinica, Paciente, PreconsultaClinica
from clinica.preconsulta_control import puede_controlar_preconsultas, puede_ver_respuestas_preconsulta, estado_control_preconsulta
from clinica.views import (_puede_enviar_enlace_delegado, _puede_enviar_preconsulta_heredada,
    _cita_enlace_preconsulta, _crear_preconsulta_enlace)
from core.audit_context import audit_scope
from core.read_only_permissions import rol_solo_lectura
from . import mutations, product_writes, queries, registration_links, workspace_contract, write_forms
from .errors import APIError

TITLE = "Enlaces de historia clínica"


def _allowed(request):
    # The shared clinical base validates current membership, license and module.
    from .clinical_workspace import _base
    if not _base(request):
        return False, False
    user, company = request.user, request.empresa_erp
    return bool(puede_controlar_preconsultas(user, company)), bool(
        getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
        and not rol_solo_lectura(user, company, "clinica")
        and (_puede_enviar_enlace_delegado(user, company) or _puede_enviar_preconsulta_heredada(user, company)))


def permissions(request):
    return {"workspace_clinical_preconsultations": any(_allowed(request))}


def catalog(request):
    read, write = _allowed(request)
    return [{"family": "clinical", "feature": "preconsultations", "title": TITLE,
        "kind": "patient", "can_read": read, "can_create": write, "can_configure": False,
        "create_label": "Generar enlace"}] if read or write else []


def _patient(request, patient_id, lock=False):
    if not workspace_contract.positive_id(patient_id):
        raise APIError("invalid_request", "Seleccioná un paciente de esta empresa.")
    rows = Paciente.objects.filter(empresa=request.empresa_erp)
    return get_object_or_404(rows.select_for_update() if lock else rows, pk=patient_id)


class _AppointmentField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{timezone.localtime(obj.fecha_hora):%d/%m/%Y %H:%M} · {obj.get_estado_display()}"


def _context(request, feature, action, record_id, patient_id, lock=False):
    if feature != "preconsultations" or action != "create" or record_id is not None:
        raise APIError("invalid_request", "El enlace requiere un formulario nuevo.")
    if not _allowed(request)[1]:
        raise PermissionDenied
    patient = _patient(request, patient_id, lock)
    company = request.empresa_erp
    choices = PreconsultaClinica.TIPO_CHOICES if _puede_enviar_preconsulta_heredada(request.user, company) else [("general", "General")]
    rows = CitaClinica.objects.filter(empresa=company, paciente=patient).exclude(estado="cancelada").order_by("-fecha_hora", "-pk")
    upcoming = list(rows.filter(fecha_hora__date__gte=timezone.localdate()).order_by("fecha_hora", "pk")[:2])
    candidates = upcoming or list(rows[:2])
    form = forms.Form()
    form.fields["tipo"] = forms.ChoiceField(label="Formulario", choices=choices, initial="general")
    form.fields["cita_id"] = _AppointmentField(label="Cita relacionada", queryset=rows,
        required=len(candidates) > 1, initial=candidates[0] if len(candidates) == 1 else None,
        help_text="Si hay varias citas, seleccioná a cuál corresponde el enlace.")
    return {"patient": patient, "form": form, "origin": registration_links._canonical_origin()}


def _revision(request, ctx):
    company, patient = request.empresa_erp, ctx["patient"]
    return mutations.fingerprint({"company": company.pk, "patient": patient.pk, "actor": request.user.pk,
        "origin": ctx["origin"], "invitations": product_writes._digest(PreconsultaClinica.objects.filter(empresa=company, paciente=patient),
            ("id", "estado", "cita_id", "tipo", "fecha_completada", "fecha_creacion")),
        "appointments": product_writes._digest(CitaClinica.objects.filter(empresa=company, paciente=patient),
            ("id", "fecha_hora", "estado"))})


def prepare(request, feature, action, record_id=None, patient_id=None):
    ctx = _context(request, feature, action, record_id, patient_id)
    scope = workspace_contract.scope("clinical", feature, action, record_id, patient_id)
    revision = _revision(request, ctx)
    key = mutations.issue(request, "workspace_save", None, revision, scope=scope)
    schema = write_forms.form_schema(ctx["form"], [(TITLE, tuple(ctx["form"].fields))],
        resource_id=None, revision=revision, submission_key=key)
    schema.update(scope=scope, title=TITLE, patient={"id": ctx["patient"].pk, "name": strip_tags(ctx["patient"].nombre)},
        help_text="El enlace dura siete días y sólo se muestra al generarlo. Copialo explícitamente para compartirlo. No se envía ningún mensaje automáticamente.",
        submit_confirmation={"always": True, "title": "Generar enlace", "message": "El formulario original reemplaza los enlaces pendientes del mismo tipo y cita. No borra respuestas completadas.", "confirm_label": "Generar enlace"})
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    ctx = _context(request, feature, action, record_id, patient_id)
    if field != "cita_id":
        raise APIError("invalid_request", "El selector no está disponible.")
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = ctx["form"].fields[field].queryset
    if q:
        try:
            day = parse_date(q) if len(q) == 10 else None
        except ValueError:
            day = None
        rows = rows.filter(fecha_hora__date=day) if day is not None else rows.none()
    total, start = rows.count(), (page - 1) * page_size
    values = list(rows[start:start + page_size + 1])
    return {"data": {"items": [{"id": row.pk, "label": ctx["form"].fields[field].label_from_instance(row)} for row in values[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": len(values) > page_size,
                 "next_page": page + 1 if len(values) > page_size else None}}


@sensitive_variables()
def submit(request, feature, action, payload, record_id=None, patient_id=None):
    _context(request, feature, action, record_id, patient_id)
    generated = {}
    @sensitive_variables()
    def save(ctx, fields):
        data = write_forms.read_values(ctx["form"], fields)
        form = ctx["form"]
        form.data, form.is_bound, form._errors = data, True, None
        if not form.is_valid():
            write_forms.validation_error(form)
        tipo, cita = form.cleaned_data["tipo"], form.cleaned_data["cita_id"]
        delegated = tipo == "general" and _puede_enviar_enlace_delegado(request.user, request.empresa_erp)
        if not delegated and not _puede_enviar_preconsulta_heredada(request.user, request.empresa_erp):
            raise PermissionDenied
        selected_request = copy(request)
        selected_request.POST = QueryDict("", mutable=True)
        if cita:
            selected_request.POST["cita_id"] = str(cita.pk)
        cita, selection = _cita_enlace_preconsulta(selected_request, request.empresa_erp, ctx["patient"], tipo)
        if selection is not None:
            raise APIError("revision_conflict", "Seleccioná la cita relacionada antes de generar el enlace.", 409)
        with audit_scope(user=request.user, reason="Enlace de historia clínica desde aplicación nativa"):
            item, raw = _crear_preconsulta_enlace(request.empresa_erp, ctx["patient"], request.user, tipo, cita, delegated)
        if item is None:
            raise APIError("clinical_history_completed", "La historia general ya está completada. No se generó otro enlace.", 409)
        path = reverse("clinica_preconsulta_publica", args=[raw])
        if not path.startswith("/") or path.startswith("//") or urlsplit(path).query or urlsplit(path).fragment:
            raise APIError("registration_origin_unavailable", "No se pudo construir el enlace seguro.", 503)
        generated["url"] = ctx["origin"] + path
        return item.pk
    result = mutations.execute(request, "workspace_save", None, payload,
        authorize=lambda: _context(request, feature, action, record_id, patient_id, True),
        revision=lambda ctx: _revision(request, ctx), save=save,
        scope=workspace_contract.scope("clinical", feature, action, record_id, patient_id))
    item = get_object_or_404(PreconsultaClinica.objects.only("id", "fecha_expiracion"), pk=result["id"], empresa=request.empresa_erp, paciente_id=patient_id, creada_por=request.user)
    return {**result, "generated": True, "token_available": bool(generated), "url": generated.get("url"), "expires_at": item.fecha_expiracion.isoformat()}


def _rows(request, patient_id):
    if not _allowed(request)[0]:
        raise PermissionDenied
    patient = _patient(request, patient_id)
    rows = PreconsultaClinica.objects.filter(empresa=request.empresa_erp)
    if not puede_ver_respuestas_preconsulta(request.user, request.empresa_erp):
        rows = rows.filter(creada_por=request.user)
    if rows.exclude(paciente__empresa=request.empresa_erp).exists() or rows.filter(cita__isnull=False).exclude(
            cita__empresa=request.empresa_erp, cita__paciente_id=F("paciente_id")).exists():
        raise PermissionDenied("El enlace contiene una cita fuera del paciente o empresa actual.")
    return patient, rows.filter(paciente=patient).only(
        "id", "empresa_id", "paciente_id", "tipo", "estado", "fecha_creacion", "fecha_expiracion", "fecha_completada",
        "fecha_primera_apertura", "fecha_ultima_actividad", "fecha_ultimo_intento", "paso_maximo",
        "cantidad_aperturas", "intentos_envio", "ultimo_resultado").order_by("-fecha_creacion", "-pk")


def listing(request, feature, *, q="", page=1, page_size=25, patient_id=None):
    patient, rows = _rows(request, patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    if q:
        rows = rows.filter(tipo__icontains=q)
    total, start = rows.count(), (page - 1) * page_size
    values = list(rows[start:start + page_size + 1])
    items = [{"id": row.pk, "title": strip_tags(row.get_tipo_display()), "subtitle": estado_control_preconsulta(row)[1],
              "can_edit": False, "can_open_detail": True} for row in values[:page_size]]
    return {"data": {"title": TITLE, "items": items, "can_create": _allowed(request)[1]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": len(values) > page_size, "next_page": page + 1 if len(values) > page_size else None}}


def detail(request, feature, record_id, *, patient_id=None):
    _patient_record, rows = _rows(request, patient_id)
    item = get_object_or_404(rows, pk=record_id)
    _code, status, help_text = estado_control_preconsulta(item)
    pairs = [("Estado", status), ("Seguimiento", help_text), ("Creado", timezone.localtime(item.fecha_creacion).isoformat()),
             ("Vence", timezone.localtime(item.fecha_expiracion).isoformat())]
    return {"id": item.pk, "title": strip_tags(item.get_tipo_display()), "can_edit": False, "actions": [], "can_document": False,
        "can_share": False, "sections": [{"title": "Seguimiento del enlace", "fields": [{"label": label, "value": value} for label, value in pairs]}]}
