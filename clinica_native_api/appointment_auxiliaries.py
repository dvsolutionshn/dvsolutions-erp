"""Parent/source-bound original mobile quick patient and treatment creation."""
from dataclasses import dataclass
from types import SimpleNamespace

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags

from clinica.models import Paciente
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import pacientes_solo_tarjetas
from crm.forms import PacienteRapidoCitaForm
from crm.models import OpcionServicioAgenda
from crm.views import (_empresa_origen_agenda_mobile, _guardar_paciente_rapido_cita,
    _guardar_tratamiento_rapido_agenda, _validar_nombre_tratamiento_rapido)

from . import appointment_writes, mutations, write_forms
from .errors import APIError


KINDS = frozenset({"patient", "treatment"})


def allowed(request, parent):
    user, selected, source = request.user, parent.selected, parent.source
    return {"patient": bool(not pacientes_solo_tarjetas(user, selected)
        and (user.tiene_permiso_erp("puede_citas", selected)
            or user.tiene_alguna_permision_facturacion_empresa(selected)
            or user.tiene_alguna_permision_clinica_empresa(selected))
        and (source.tipo_solucion == "clinica" or source.tiene_modulo_activo("clinica_medica"))),
        "treatment": bool(selected.slug == "hospital_mia" and source.pk == selected.pk
            and (user.is_superuser or user.tiene_permiso_erp("puede_citas", selected)
                or user.tiene_permiso_erp("puede_configuracion_clinica", selected)))}


def permissions(request):
    result = {"agenda_quick_patient": False, "agenda_quick_treatment": False}
    flags = appointment_writes.permissions(request)
    if not any(flags.values()):
        return result
    selected = request.empresa_erp
    source = selected if pacientes_solo_tarjetas(request.user, selected) else _empresa_origen_agenda_mobile(selected)
    # Bootstrap capabilities are hints, not source authorization. A denied
    # Hospital device must not revoke an otherwise valid satellite session or
    # its own patient directory. Operational _context still enforces the source
    # callback before every form/read/save, including completed receipts.
    if (not source.activa or not interfaz_clinica_activa(source)
            or source.slug not in appointment_writes.queries.EMPRESAS_CLINICAS_CON_ROLES):
        return result
    flags = allowed(request, SimpleNamespace(selected=selected, source=source))
    return {"agenda_quick_patient": flags["patient"], "agenda_quick_treatment": flags["treatment"]}


class _TreatmentForm(forms.Form):
    nombre = forms.CharField(label="Nuevo tipo de tratamiento", max_length=16000)

    def clean_nombre(self):
        return _validar_nombre_tratamiento_rapido(self.cleaned_data["nombre"])


@dataclass
class _Context:
    parent: object
    kind: str
    form: object


def _context(request, kind, appointment_id=None, *, lock=False):
    if not isinstance(kind, str) or kind not in KINDS:
        raise APIError("invalid_request", "El alta rápida no está disponible.")
    parent = appointment_writes._context(request, appointment_id, lock=lock)
    if not allowed(request, parent)[kind]:
        raise PermissionDenied("No tiene permiso para esta alta rápida desde la cita.")
    form = PacienteRapidoCitaForm(empresa=parent.source) if kind == "patient" else _TreatmentForm()
    return _Context(parent, kind, form)


def _scope(context):
    return {"kind": context.kind, "appointment_id": context.parent.instance.pk if context.parent.instance else None,
        "source_company_slug": context.parent.source.slug}


def _revision(request, context):
    return mutations.fingerprint({"parent": appointment_writes._revision(request, context.parent),
        "kind": context.kind, "allowed": allowed(request, context.parent), "scope": _scope(context)})


def prepare(request, kind, appointment_id=None):
    context = _context(request, kind, appointment_id)
    scope, revision = _scope(context), _revision(request, context)
    key = mutations.issue(request, "appointment_auxiliary", appointment_id, revision, scope=scope)
    title = "Crear paciente sin salir" if kind == "patient" else "Agregar tratamiento"
    result = write_forms.form_schema(context.form, [(title, tuple(context.form.fields))],
        resource_id=appointment_id, revision=revision, submission_key=key)
    result.update(scope=scope, title=title)
    if context.parent.selected.pk != context.parent.source.pk:
        source = context.parent.source
        result["source_company"] = {"slug": source.slug, "name": source.nombre, "initial": source.nombre[:1]}
    return result


def submit(request, kind, payload, appointment_id=None):
    initial = _context(request, kind, appointment_id)
    scope = _scope(initial)
    current = {}
    def authorize():
        context = _context(request, kind, appointment_id, lock=True)
        if _scope(context) != scope:
            raise PermissionDenied("El origen de la agenda cambió. Volvé a abrir el formulario.")
        current["context"] = context
        return context
    def save(context, fields):
        form = context.form
        form.data, form.is_bound = write_forms.read_values(form, fields), True
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            with audit_scope(user=request.user, reason="Alta rápida desde cita clínica nativa"):
                if kind == "patient":
                    return _guardar_paciente_rapido_cita(context.parent.source, form, request.user).pk
                return _guardar_tratamiento_rapido_agenda(context.parent.source, form.cleaned_data["nombre"], request.user)[0].pk
        except ValidationError as error:
            form.add_error(None, error)
            write_forms.validation_error(form)
    result = mutations.execute(request, "appointment_auxiliary", appointment_id, payload,
        authorize=authorize, revision=lambda context: _revision(request, context), save=save, scope=scope)
    context = current["context"]
    source = context.parent.source
    rows = (Paciente.objects.filter(empresa=source, activo=True) if kind == "patient" else
        OpcionServicioAgenda.objects.filter(empresa=source, categoria="tratamientos", activo=True))
    row = get_object_or_404(rows, pk=result["id"])
    if kind == "patient" and row.cliente_id and row.cliente.empresa_id != source.pk:
        raise Http404
    result["selected"] = {"id": row.pk, "label": strip_tags(row.nombre)}
    return result
