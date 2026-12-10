"""Native presentation over the clinical app's existing short patient form.

Create delegates to clinica.views._crear_paciente_desde_formulario_general.
Edit delegates to PreconsultaClinicaPublicaForm.save and the original
_actualizar_paciente_basico_desde_preconsulta. Only the small preconsulta JSON
merge from editar_paciente (the clinical branch) is orchestrated here; clinical
validation, naming, document/telephone normalization, shared-client signals,
record numbering and model audit hooks remain the original implementations.
Photos, history fields and company/client assignments are not JSON inputs.
"""

from dataclasses import dataclass

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.forms import PreconsultaClinicaPublicaForm
from clinica.mobile_patients import _secciones_formulario_paciente, permiso_pacientes_app
from clinica.models import Paciente, PreconsultaClinica
from clinica.views import (
    _actualizar_paciente_basico_desde_preconsulta,
    _crear_paciente_desde_formulario_general,
    generar_token_preconsulta,
)
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from facturacion.models import Cliente

from . import mutations, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError


@dataclass
class PatientContext:
    company: Empresa
    patient: Paciente | None
    preconsulta: PreconsultaClinica


def permissions(request):
    company = getattr(request, "empresa_erp", None)
    user = getattr(request, "user", None)
    allowed = bool(
        getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
        and company and company.slug in ALLOWED_COMPANIES and company.activa
        and interfaz_clinica_activa(company)
        and user and user.is_authenticated and user.is_active and not user.retirado_control
        and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa)
        and company.tiene_modulo_activo("clinica_medica")
        and not rol_solo_lectura(user, company, "clinica")
    )
    return {
        "patient_create": bool(allowed and permiso_pacientes_app(request, company, "puede_crear_pacientes", "puede_pacientes")),
        "patient_edit": bool(allowed and permiso_pacientes_app(request, company, "puede_editar_pacientes", "puede_pacientes")),
    }


def _context(request, patient_id=None, *, lock=False):
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("writes_disabled", "La edición nativa todavía no está habilitada.", 403)
    if patient_id is not None and (
        isinstance(patient_id, bool) or not isinstance(patient_id, int)
        or not 0 < patient_id <= 2**63 - 1
    ):
        raise APIError("invalid_request", "El identificador del paciente no es válido.")
    permission = "patient_edit" if patient_id is not None else "patient_create"
    if not permissions(request)[permission]:
        raise APIError("permission_denied", "Tu usuario no tiene permiso para esta acción.", 403)
    company = request.empresa_erp
    if lock:
        # The original helper and its signals share patient/client basics across
        # exactly these four clinics. Serialize native operations consistently.
        list(Empresa.objects.select_for_update().filter(slug__in=ALLOWED_COMPANIES).order_by("pk").values_list("pk", flat=True))
    patient, preconsulta = None, None
    if patient_id is not None:
        patient = get_object_or_404(Paciente, pk=patient_id, empresa=company)
        if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=company).exists():
            raise Http404("Paciente no disponible.")
        # An imported cross-company relation is not permission to read or repair
        # that other company's questionnaire.
        if patient.preconsultas.exclude(empresa=company).exists():
            raise Http404("Paciente no disponible.")
        consultations = PreconsultaClinica.objects.filter(empresa=company, paciente=patient, tipo="general")
        if lock:
            # The existing web edit saves preconsulta before saving the patient.
            # Match that order rather than taking those row locks in reverse.
            list(consultations.select_for_update().order_by("pk").values_list("pk", flat=True))
            # Do not join the nullable client here: PostgreSQL cannot FOR UPDATE
            # the nullable side of an outer join. Scope the client before reads.
            patient = Paciente.objects.select_for_update().get(pk=patient.pk, empresa=company)
            if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=company).exists():
                raise Http404("Paciente no disponible.")
        preconsulta = consultations.order_by("-fecha_creacion", "-pk").first()
    if preconsulta is None:
        preconsulta = PreconsultaClinica(
            empresa=company, paciente=patient, tipo="general",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=30 if patient else 7),
            creada_por=request.user,
            datos_generales={"formulario_general_pendiente_doctor": True} if patient else {},
        )
    return PatientContext(company, patient, preconsulta)


def _form(context, data=None):
    return PreconsultaClinicaPublicaForm(
        data=data, instance=context.preconsulta, paciente=context.patient,
        empresa=context.company, modo_basico_paciente_nuevo=True,
    )


def _row_state(record):
    if record is None or not record.pk:
        return None
    # Fingerprint the actual snapshots used to populate the form. Re-reading
    # newer rows here could sign a revision that did not match the shown values.
    return {field.attname: field.value_from_object(record) for field in record._meta.concrete_fields}


def _revision(context):
    return mutations.fingerprint({
        "schema_version": 1, "company": context.company.pk,
        "patient": _row_state(context.patient), "preconsulta": _row_state(context.preconsulta),
    })


def prepare(request, patient_id=None):
    context = _context(request, patient_id)
    form = _form(context)
    sections = [
        (section["titulo"], [field.name for field in section["campos"]
                               if not isinstance(field.field, forms.FileField)])
        for section in _secciones_formulario_paciente(form)
    ]
    revision = _revision(context)
    action = "patient_edit" if patient_id is not None else "patient_create"
    key = mutations.issue(request, action, patient_id, revision)
    return write_forms.form_schema(
        form, sections, resource_id=patient_id, revision=revision, submission_key=key,
    )


def _edit(context, form, user):
    """Preserve the same historical JSON merge as editar_paciente's short flow."""
    patient, preconsulta = context.patient, context.preconsulta
    previous_identity = (patient.identidad or "").strip()
    previous = preconsulta.datos_generales if isinstance(preconsulta.datos_generales, dict) else {}
    merged = dict(previous)
    current = form.datos_generales_limpios()
    nested = merged.get("formulario_general", {})
    nested = dict(nested) if isinstance(nested, dict) else {}
    nested.update(current.pop("formulario_general", {}) or {})
    merged.update(current)
    merged["formulario_general"] = nested
    merged["formulario_general_pendiente_doctor"] = True
    preconsulta = form.save(commit=False)
    preconsulta.empresa = context.company
    preconsulta.paciente = patient
    preconsulta.tipo = "general"
    preconsulta.datos_generales = merged
    preconsulta.estado = preconsulta.estado or "pendiente"
    preconsulta.fecha_expiracion = preconsulta.fecha_expiracion or (timezone.now() + timezone.timedelta(days=30))
    preconsulta.creada_por = preconsulta.creada_por or user
    if not preconsulta.pk:
        _, preconsulta.token_hash, preconsulta.token_preview = generar_token_preconsulta()
    preconsulta.save()
    _actualizar_paciente_basico_desde_preconsulta(patient, form, identidad_anterior=previous_identity)
    return patient.pk


def submit(request, payload, patient_id=None):
    action = "patient_edit" if patient_id is not None else "patient_create"

    def save(context, fields):
        initial_form = _form(context)
        data = write_forms.read_values(initial_form, fields)
        form = _form(context, data)
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            with transaction.atomic(), audit_scope(user=request.user, reason="Paciente desde aplicación clínica nativa"):
                if context.patient is not None:
                    return _edit(context, form, request.user)
                patient, _ = _crear_paciente_desde_formulario_general(
                    form, context.company, usuario=request.user,
                    ip_cliente=request.META.get("REMOTE_ADDR", ""),
                    fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
                )
                return patient.pk
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for name, messages in error.message_dict.items():
                    form.add_error(name if name in form.fields and not form[name].is_hidden else None, messages)
            else:
                form.add_error(None, error)
            write_forms.validation_error(form)
        except IntegrityError as error:
            raise APIError("patient_save_conflict", "Otro cambio impidió guardar el paciente. Volvé a revisar el formulario.", 409) from error

    return mutations.execute(
        request, action, patient_id, payload,
        authorize=lambda: _context(request, patient_id, lock=True),
        revision=_revision, save=save,
    )
