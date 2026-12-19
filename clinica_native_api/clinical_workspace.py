"""Remaining clinical interfaces over original scoped forms and save helpers.

No public-web form posting, JSON medical editor, new permission or deletion.
"""

from copy import copy, deepcopy

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from clinica.forms import AntecedenteAdicionalPacienteForm, PreconsultaClinicaPublicaForm
from clinica.mobile_antecedents import antecedentes_disponibles_app, antecedente_paciente_app
from clinica.mobile_general_history import (CAMPOS_HISTORIA_GENERAL_APP, SECCIONES_HISTORIA_GENERAL_APP,
    historia_general_disponible_app, validar_datos_generales_app, validar_generales_paciente_app,
    validar_relaciones_guardado_app)
from clinica.mobile_special_histories import formulario_historia_especial_app, formularios_historia_especiales_app, _secciones_formulario
from clinica.models import AntecedenteAdicionalHistorial, AntecedenteAdicionalPaciente, HistoriaClinicaEspecialidad, Paciente, PreconsultaClinica
from clinica.restricciones_citas import cambiar_restriccion_citas, contar_citas_futuras, puede_ver_motivo
from clinica.views_restricciones_citas import RestriccionCitasForm
from clinica.views import (_guardar_antecedentes_adicionales, _guardar_captura_historia_especial,
    _guardar_historia_general_formulario, _profesional_predeterminado_usuario, _puede_historia_tipo,
    generar_token_preconsulta)
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import (historial_paciente_limitado, pacientes_solo_tarjetas,
    rol_acciones_v3, rol_clinico_granular, rol_clinico_v2)
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura

from . import history_reads, mutations, product_writes, queries, write_forms, workspace_contract
from .auth import ALLOWED_COMPANIES
from .errors import APIError


TITLES = {"antecedents": "Antecedentes adicionales", "evaluation": "Evaluación integral",
    "tricopigmentation": "Tricopigmentación", "general": "Completar historia general",
    "restrictions": "Disponibilidad para citas", "availability": "Disponibilidad médica"}
_TYPES = {"evaluation": "evaluacion_integral", "tricopigmentation": "tricopigmentacion"}


def _base(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and user.is_active
        and not user.retirado_control and company and company.slug in ALLOWED_COMPANIES
        and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa) and company.tiene_modulo_activo("clinica_medica"))


def _allowed(request, feature):
    if not _base(request):
        return False, False
    user, company = request.user, request.empresa_erp
    writable = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                    and not rol_solo_lectura(user, company, "clinica"))
    if feature == "restrictions":
        if pacientes_solo_tarjetas(user, company):
            return False, False
        read = any(user.tiene_permiso_erp(key, company) for key in (
            "puede_restringir_citas_paciente", "puede_habilitar_citas_paciente", "puede_ver_motivo_restriccion_paciente"))
        return read, bool(writable and any(user.tiene_permiso_erp(key, company) for key in (
            "puede_restringir_citas_paciente", "puede_habilitar_citas_paciente")))
    if feature == "availability":
        try:
            source = _availability_source(request)
        except (APIError, PermissionDenied, Http404, ValueError, AttributeError):
            return False, False
        return True, bool(writable and not rol_solo_lectura(user, source, "crm")
            and (_availability_action_allowed(request, "create") or _availability_action_allowed(request, "edit")))
    if pacientes_solo_tarjetas(user, company) or historial_paciente_limitado(user, company):
        return False, False
    if feature == "antecedents":
        allowed = antecedentes_disponibles_app(request, company)
        specific = ("puede_editar_antecedentes_clinicos" if rol_clinico_v2(user, company)
                    else "puede_editar_historia_clinica" if rol_clinico_granular(user, company) else "puede_expediente_clinico")
        return allowed, bool(writable and allowed and user.tiene_permiso_erp(specific, company))
    if feature in _TYPES:
        kind = _TYPES[feature]
        allowed = bool(formularios_historia_especiales_app(request, company))
        return bool(history_reads._scope(request)[1]["readable"] and _puede_historia_tipo(user, company, kind)), bool(
            writable and allowed and _puede_historia_tipo(user, company, kind, editar=True))
    if feature == "general":
        return bool(history_reads._scope(request)[1]["general"]), bool(writable and historia_general_disponible_app(request, company))
    return False, False


def permissions(request):
    result = {f"workspace_clinical_{name}": any(_allowed(request, name)) for name in TITLES}
    from . import clinical_expenses
    result.update(clinical_expenses.permissions(request))
    return result


def catalog(request):
    result = []
    for name, title in TITLES.items():
        read, write = _allowed(request, name)
        if read or write:
            entry = {"family": "clinical", "feature": name, "title": title,
                "kind": "collection" if name == "availability" else "patient", "can_read": read,
                "can_create": bool(write and name in {*_TYPES, "availability"}),
                "can_configure": bool(write and name not in {*_TYPES, "availability"})}
            if name == "restrictions":
                entry.update(can_create=bool(write and request.user.tiene_permiso_erp("puede_restringir_citas_paciente", request.empresa_erp)),
                    can_configure=bool(write and request.user.tiene_permiso_erp("puede_habilitar_citas_paciente", request.empresa_erp)),
                    create_label="Marcar NO AGENDAR", configure_label="Habilitar citas")
            elif name == "availability":
                entry["can_create"] = bool(write and _availability_action_allowed(request, "create"))
            result.append(entry)
    from . import clinical_expenses
    return result + clinical_expenses.catalog(request)


def _patient(request, patient_id, *, lock=False):
    if not workspace_contract.positive_id(patient_id):
        raise APIError("invalid_request", "Seleccioná un paciente de esta empresa.")
    rows = Paciente.objects.filter(empresa=request.empresa_erp)
    if lock:
        rows = rows.select_for_update()
    return get_object_or_404(rows, pk=patient_id)


def _page(rows, page, page_size, title, *, create=False, configure=False):
    _q, page, page_size = queries._parameters("", page, page_size)
    total, start = rows.count(), (page - 1) * page_size
    values = list(rows[start:start + page_size + 1])
    more = len(values) > page_size
    return values[:page_size], {"page": page, "page_size": page_size, "total": total,
        "has_more": more, "next_page": page + 1 if more else None}, {
        "title": title, "items": [], "can_create": create, "can_configure": configure}


def _sections(title, pairs):
    return [{"title": title, "fields": [{"label": label, "value": "" if value is None else str(value)}
                                        for label, value in pairs]}]


def listing(request, feature, *, q="", page=1, page_size=25, patient_id=None):
    if feature == "expenses":
        from . import clinical_expenses
        return clinical_expenses.listing(request, feature, q=q, page=page, page_size=page_size, patient_id=patient_id)
    read, write = _allowed(request, feature)
    if not read:
        raise PermissionDenied
    q, page, page_size = queries._parameters(q, page, page_size)
    if feature == "availability":
        return _availability_list(request, q, page, page_size, patient_id)
    patient = _patient(request, patient_id)
    if feature in _TYPES:
        result = history_reads.notes(request, patient.pk, _TYPES[feature], q, page, page_size)
        result["data"].update(title=TITLES[feature], can_create=write,
            items=[{"id": row["id"], "title": row["title"], "subtitle": row.get("occurred_at", ""),
                    "can_edit": False, "can_open_detail": True} for row in result["data"]["items"]])
        return result
    if feature == "antecedents":
        antecedent = antecedente_paciente_app(request.empresa_erp, patient)
        rows = AntecedenteAdicionalHistorial.objects.filter(empresa=request.empresa_erp, paciente=patient)
        if antecedent is not None:
            rows = rows.filter(antecedente=antecedent)
        rows = rows.order_by("-fecha", "-pk")
        values, meta, data = _page(rows, page, page_size, TITLES[feature], configure=write)
        data["items"] = [{"id": row.pk, "title": "Cambio de antecedentes",
            "subtitle": timezone.localtime(row.fecha).isoformat(), "can_edit": False,
            "can_open_detail": True} for row in values]
        data["sections"] = _sections("Antecedentes actuales", [("Contenido", antecedent.contenido if antecedent else "Sin antecedentes adicionales registrados")])
        return {"data": data, "meta": meta}
    if feature == "restrictions":
        rows = patient.historial_restricciones_citas.filter(empresa=request.empresa_erp).order_by("-fecha", "-pk")
        values, meta, data = _page(rows, page, page_size, TITLES[feature], configure=write)
        data.update(can_create=bool(write and request.user.tiene_permiso_erp("puede_restringir_citas_paciente", request.empresa_erp)),
            can_configure=bool(write and request.user.tiene_permiso_erp("puede_habilitar_citas_paciente", request.empresa_erp)))
        data["items"] = [{"id": row.pk, "title": "No agendar" if row.estado_nuevo else "Habilitado para citas",
            "subtitle": timezone.localtime(row.fecha).isoformat(), "can_edit": False, "can_open_detail": True} for row in values]
        data["sections"] = _sections("Estado actual", [("Disponibilidad", "NO AGENDAR" if patient.no_agendar else "Habilitado"),
            ("Citas futuras que se conservan", contar_citas_futuras(patient))])
        return {"data": data, "meta": meta}
    if feature == "general":
        original = history_reads.general(request, patient.pk)
        return {"data": {"title": TITLES[feature], "items": [], "sections": original["sections"],
            "can_create": False, "can_configure": write},
            "meta": {"page": page, "page_size": page_size, "total": 0, "has_more": False, "next_page": None}}
    raise Http404


def detail(request, feature, record_id, *, patient_id=None):
    if feature == "expenses":
        from . import clinical_expenses
        return clinical_expenses.detail(request, feature, record_id, patient_id=patient_id)
    if not _allowed(request, feature)[0]:
        raise PermissionDenied
    if feature == "availability":
        return _availability_detail(request, record_id, patient_id)
    patient = _patient(request, patient_id)
    if feature in _TYPES:
        original = history_reads.detail(request, patient.pk, _TYPES[feature], record_id)
        return {"id": record_id, "title": TITLES[feature], "sections": original["sections"], "can_edit": False}
    if feature == "antecedents":
        antecedente_paciente_app(request.empresa_erp, patient)
        row = get_object_or_404(AntecedenteAdicionalHistorial, empresa=request.empresa_erp, paciente=patient, pk=record_id)
        return {"id": row.pk, "title": "Cambio de antecedentes", "can_edit": False,
            "sections": _sections("Historial", [("Anterior", row.texto_anterior), ("Nuevo", row.texto_nuevo),
                ("Fecha", timezone.localtime(row.fecha).isoformat()), ("Responsable", row.responsable_display)])}
    if feature == "restrictions":
        row = get_object_or_404(patient.historial_restricciones_citas, empresa=request.empresa_erp, pk=record_id)
        pairs = [("Estado", "NO AGENDAR" if row.estado_nuevo else "Habilitado"),
            ("Fecha", timezone.localtime(row.fecha).isoformat())]
        if puede_ver_motivo(request.user, request.empresa_erp):
            pairs.extend([("Motivo", row.motivo), ("Observación", row.observacion)])
        return {"id": row.pk, "title": "Historial de disponibilidad", "can_edit": False, "sections": _sections("Cambio", pairs)}
    raise Http404


def _context(request, feature, action, record_id, patient_id, *, lock=False):
    workspace_contract.scope("clinical", feature, action, record_id, patient_id)
    if feature not in TITLES or not _allowed(request, feature)[1]:
        raise PermissionDenied
    if lock and not connection.in_atomic_block:
        raise RuntimeError("Clinical save requires an atomic boundary")
    if feature == "availability":
        return _availability_context(request, action, record_id, patient_id, lock=lock)
    if record_id is not None or (action not in {"create", "configure"} if feature == "restrictions"
            else action != ("create" if feature in _TYPES else "configure")):
        raise APIError("invalid_request", "La acción no corresponde a este formulario.")
    patient = _patient(request, patient_id, lock=lock)
    company = request.empresa_erp
    instance = None
    if feature in _TYPES:
        from clinica.mobile_clinical_read_scope import validar_historias_lectura_app
        validar_historias_lectura_app(request, company, patient)
        form = formulario_historia_especial_app(company, _TYPES[feature], usuario=request.user)
        form.prefix = None
    elif feature == "antecedents":
        instance = antecedente_paciente_app(company, patient)
        form = AntecedenteAdicionalPacienteForm(instance=instance)
    elif feature == "general":
        records = patient.preconsultas.filter(tipo="general")
        validar_generales_paciente_app(company, patient, records)
        instance = records.filter(empresa=company).order_by("-fecha_creacion", "-pk").first()
        if instance is None:
            instance = PreconsultaClinica(empresa=company, paciente=patient, tipo="general",
                fecha_expiracion=timezone.now() + timezone.timedelta(days=30), creada_por=request.user,
                datos_generales={"formulario_general_pendiente_doctor": True, "registro_interno": True})
        validar_datos_generales_app(instance, PreconsultaClinicaPublicaForm)
        validar_relaciones_guardado_app(patient, instance)
        form = PreconsultaClinicaPublicaForm(instance=instance, paciente=patient, empresa=company)
    else:
        permission = "puede_habilitar_citas_paciente" if action == "configure" else "puede_restringir_citas_paciente"
        if not request.user.tiene_permiso_erp(permission, company):
            raise PermissionDenied
        form = RestriccionCitasForm()
    return {"feature": feature, "patient": patient, "instance": instance, "form": form, "source": company}


def _revision(request, context):
    patient, company = context.get("patient"), context["source"]
    parts = {"selected": request.empresa_erp.pk, "source": company.pk, "actor": request.user.pk,
        "feature": context["feature"]}
    if patient is not None:
        parts["patient"] = product_writes._digest(Paciente.objects.filter(pk=patient.pk, empresa=company))
        parts["generals"] = product_writes._digest(PreconsultaClinica.objects.filter(paciente=patient, empresa=company))
        parts["notes"] = product_writes._digest(HistoriaClinicaEspecialidad.objects.filter(paciente=patient, empresa=company))
        parts["antecedents"] = product_writes._digest(AntecedenteAdicionalPaciente.objects.filter(paciente=patient))
    else:
        from crm.models import BloqueoDisponibilidadMedica
        parts["blocks"] = product_writes._digest(BloqueoDisponibilidadMedica.objects.filter(empresa=company))
    return mutations.fingerprint(parts)


def prepare(request, feature, action, record_id=None, patient_id=None):
    if feature == "expenses":
        from . import clinical_expenses
        return clinical_expenses.prepare(request, feature, action, record_id=record_id, patient_id=patient_id)
    context = _context(request, feature, action, record_id, patient_id)
    revision = _revision(request, context)
    scope = workspace_contract.scope("clinical", feature, action, record_id, patient_id)
    key = mutations.issue(request, "workspace_save", record_id, revision, scope=scope)
    form = context["form"]
    if feature in _TYPES:
        sections = [(part["titulo"], [field.name for field in part["campos"]]) for part in _secciones_formulario(form)]
    elif feature == "general":
        sections = [(title, names) for _key, title, names in SECCIONES_HISTORIA_GENERAL_APP]
    else:
        sections = [(TITLES[feature], tuple(form.fields))]
    schema = write_forms.form_schema(form, sections, resource_id=record_id, revision=revision,
        submission_key=key, exact_decimal_types=True)
    schema.update(scope=scope, title=TITLES[feature])
    if context.get("patient") is not None:
        schema["patient"] = {"id": context["patient"].pk, "name": strip_tags(context["patient"].nombre)}
    if feature in {"general", "restrictions", "availability"}:
        schema["submit_confirmation"] = {"always": True, "title": ("Marcar NO AGENDAR" if action == "create" else "Habilitar citas") if feature == "restrictions" else TITLES[feature],
            "message": f"Revisá el cambio en {context['source'].nombre}. Se conserva el historial y no se cancelan citas automáticamente.", "confirm_label": "Confirmar cambio"}
    if context["source"].pk != request.empresa_erp.pk:
        schema["source_company"] = {"slug": context["source"].slug, "name": context["source"].nombre,
                                    "initial": context["source"].nombre[:1]}
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    if feature == "expenses":
        from . import clinical_expenses
        return clinical_expenses.options(request, feature, action, field, record_id=record_id, patient_id=patient_id, q=q, page=page, page_size=page_size)
    context = _context(request, feature, action, record_id, patient_id)
    selected = context["form"].fields.get(field)
    if not isinstance(selected, forms.ModelChoiceField):
        raise APIError("invalid_request", "El selector no está disponible.")
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = selected.queryset
    for term in q.split():
        rows = rows.filter(nombre__icontains=term)
    values, meta, _data = _page(rows, page, page_size, "Opciones")
    return {"data": {"items": [{"id": row.pk, "label": strip_tags(str(selected.label_from_instance(row)))} for row in values]}, "meta": meta}


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    if feature == "expenses":
        from . import clinical_expenses
        return clinical_expenses.submit(request, feature, action, payload, record_id=record_id, patient_id=patient_id)
    _context(request, feature, action, record_id, patient_id)

    def save(context, fields):
        patient, company = context.get("patient"), context["source"]
        allowed = CAMPOS_HISTORIA_GENERAL_APP if feature == "general" else None
        data = write_forms.read_values(context["form"], fields, allowed_names=allowed)
        if feature in _TYPES:
            from clinica.forms import EvaluacionClinicaIntegralForm, TricopigmentacionForm
            form = (TricopigmentacionForm if feature == "tricopigmentation" else EvaluacionClinicaIntegralForm)(data, empresa=company, usuario=request.user)
        elif feature == "antecedents":
            form = AntecedenteAdicionalPacienteForm(data, instance=context["instance"])
        elif feature == "general":
            form = PreconsultaClinicaPublicaForm(data, instance=context["instance"], paciente=patient, empresa=company)
        elif feature == "restrictions":
            form = RestriccionCitasForm(data)
        else:
            return _availability_save(request, context, data)
        protected, general, internal, finalized = {}, {}, False, None
        if feature == "general":
            instance = context["instance"]
            protected = {field.name: deepcopy(getattr(instance, field.name)) for field in PreconsultaClinica._meta.concrete_fields
                if field.name in PreconsultaClinicaPublicaForm._meta.fields and field.name not in CAMPOS_HISTORIA_GENERAL_APP}
            if any(name in fields for name, _label in PreconsultaClinicaPublicaForm.FUNCIONES_ORGANICAS_CAMPOS):
                protected.pop("funciones_organicas", None)
            old = deepcopy(instance.datos_generales)
            general = old.get("formulario_general", {}) or {}
            internal = instance.estado != "completada" and old.get("registro_interno") is not True
            finalized = (instance.fecha_completada, instance.ip_completada) if instance.estado == "completada" else None
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            with audit_scope(user=request.user, reason="Atención clínica desde aplicación nativa"):
                if feature in _TYPES:
                    result = _guardar_captura_historia_especial(form, company, patient, request.user,
                        _profesional_predeterminado_usuario(company, request.user), tipo=_TYPES[feature])
                    return result.pk
                if feature == "antecedents":
                    _guardar_antecedentes_adicionales(company, patient, form.cleaned_data["contenido"], request.user,
                        _profesional_predeterminado_usuario(company, request.user))
                    return patient.pk
                if feature == "restrictions":
                    cambiar_restriccion_citas(paciente=patient, usuario=request.user, restringir=action == "create",
                        motivo=form.cleaned_data["motivo"], observacion=form.cleaned_data["observacion"])
                    return patient.pk
                if not context["instance"].pk:
                    _token, hashed, preview = generar_token_preconsulta()
                    form.instance.token_hash, form.instance.token_preview = hashed, preview
                result = _guardar_historia_general_formulario(form, patient, request.user, request.META.get("REMOTE_ADDR", ""),
                    campos_fuera_del_formulario=protected, general_original=general,
                    requiere_registro_interno=internal, finalizacion_original=finalized)
                return result.pk
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for name, messages in error.message_dict.items():
                    for message in messages:
                        form.add_error(name if name in form.fields else None, message)
            else:
                form.add_error(None, error)
            write_forms.validation_error(form)

    return mutations.execute(request, "workspace_save", record_id, payload,
        authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
        revision=lambda context: _revision(request, context), save=save,
        scope=workspace_contract.scope("clinical", feature, action, record_id, patient_id))


def document(request, feature, record_id, *, patient_id=None):
    if feature != "expenses":
        raise Http404
    from . import clinical_expenses
    return clinical_expenses.document(request, feature, record_id, patient_id=patient_id)


def _availability_source(request):
    from crm.mobile_availability import disponibilidad_disponible_app
    from crm.views import _empresa_origen_agenda_mobile
    selected = request.empresa_erp
    source = _empresa_origen_agenda_mobile(selected)
    check = getattr(request, "clinica_native_check_source", None)
    if not callable(check) or check(source) is not True or not disponibilidad_disponible_app(request, selected, source):
        raise PermissionDenied
    return source


def _availability_context(request, action, record_id, patient_id, *, lock=False):
    from crm.forms import BloqueoDisponibilidadMedicaForm
    from crm.mobile_availability import _validar_bloqueo
    from crm.models import BloqueoDisponibilidadMedica
    from crm.views import _puede_gestionar_bloqueo, _puede_gestionar_bloqueos_otros
    if patient_id is not None or action not in {"create", "edit"}:
        raise APIError("invalid_request", "El ámbito del horario no es válido.")
    source = _availability_source(request)
    if lock:
        source = Empresa.objects.select_for_update().get(pk=source.pk)
    user = request.user
    if not _availability_action_allowed(request, action):
        raise PermissionDenied
    instance = None
    if record_id is not None:
        _validar_bloqueo(source, record_id)
        rows = BloqueoDisponibilidadMedica.objects.filter(empresa=source).select_related("profesional")
        if lock:
            rows = rows.select_for_update()
        instance = get_object_or_404(rows, pk=record_id)
        if not _puede_gestionar_bloqueo(user, source, instance.profesional):
            raise PermissionDenied
    form = BloqueoDisponibilidadMedicaForm(empresa=source, usuario=user, instance=instance,
        puede_gestionar_otros=_puede_gestionar_bloqueos_otros(user, source))
    form.fields["confirmar_conflictos"] = forms.BooleanField(required=False, label="Confirmo que las citas existentes se conservan y serán revisadas manualmente.")
    return {"feature": "availability", "patient": None, "source": source, "instance": instance, "form": form}


def _availability_rows(request):
    from crm.models import BloqueoDisponibilidadMedica
    from crm.views import _puede_gestionar_bloqueos_otros
    from clinica.models import ProfesionalSalud
    source = _availability_source(request)
    professionals = ProfesionalSalud.objects.filter(empresa=source)
    if not _puede_gestionar_bloqueos_otros(request.user, source):
        professionals = professionals.filter(usuario=request.user)
    rows = BloqueoDisponibilidadMedica.objects.filter(empresa=source, profesional_id__in=professionals.values("pk"))
    return source, rows.select_related("profesional").order_by("-fecha", "-pk")


def _availability_action_allowed(request, action):
    user, selected = request.user, request.empresa_erp
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) or rol_solo_lectura(user, selected, "crm"):
        return False
    if user.is_superuser or user.es_administrador_empresa:
        return True
    if rol_clinico_v2(user, selected) or rol_acciones_v3(user, selected):
        return user.tiene_permiso_erp("puede_crear_bloqueos_agenda" if action == "create" else "puede_editar_bloqueos_agenda", selected)
    return True


def _availability_list(request, q, page, page_size, patient_id):
    if patient_id is not None:
        raise APIError("invalid_request", "El horario no admite un paciente.")
    source, rows = _availability_rows(request)
    if q:
        rows = rows.filter(profesional__nombre__icontains=q)
    values, meta, data = _page(rows, page, page_size, TITLES["availability"], create=_availability_action_allowed(request, "create"))
    data["items"] = [{"id": row.pk, "title": row.profesional.nombre, "subtitle": f"{row.fecha} — {row.fecha_fin}",
        "can_edit": _availability_action_allowed(request, "edit"), "can_open_detail": True} for row in values]
    data["source_company"] = {"slug": source.slug, "name": source.nombre, "initial": source.nombre[:1]}
    return {"data": data, "meta": meta}


def _availability_detail(request, record_id, patient_id):
    if patient_id is not None:
        raise APIError("invalid_request", "El horario no admite un paciente.")
    source, rows = _availability_rows(request)
    row = get_object_or_404(rows, pk=record_id)
    return {"id": row.pk, "title": "Horario no disponible", "can_edit": _availability_action_allowed(request, "edit"),
        "sections": _sections(source.nombre, [("Profesional", row.profesional.nombre), ("Desde", row.fecha),
            ("Hasta", row.fecha_fin), ("Inicio", row.hora_inicio or "Día completo"),
            ("Finalización", row.hora_fin or "Día completo"), ("Motivo", row.motivo)])}


def _availability_save(request, context, data):
    from crm.availability import citas_afectadas_por_bloqueo
    from crm.forms import BloqueoDisponibilidadMedicaForm
    from crm.mobile_availability import validar_citas_disponibilidad_app
    from crm.views import _guardar_bloqueo_formulario, _puede_gestionar_bloqueo, _puede_gestionar_bloqueos_otros
    source = context["source"]
    confirmed = data.get("confirmar_conflictos") == "true"
    form = BloqueoDisponibilidadMedicaForm(data, empresa=source, usuario=request.user, instance=context["instance"],
        puede_gestionar_otros=_puede_gestionar_bloqueos_otros(request.user, source))
    if not form.is_valid():
        write_forms.validation_error(form)
    clean = form.cleaned_data
    if not _puede_gestionar_bloqueo(request.user, source, clean["profesional"]):
        raise PermissionDenied
    validar_citas_disponibilidad_app(source, clean["profesional"])
    affected = citas_afectadas_por_bloqueo(empresa=source, profesional=clean["profesional"], fecha=clean["fecha"],
        fecha_fin=clean["fecha_fin"], dia_completo=clean["dia_completo"], hora_inicio=clean.get("hora_inicio"), hora_fin=clean.get("hora_fin"))
    if affected and not confirmed:
        form.add_error(None, "Existen citas en ese período. Marcá la confirmación de revisión manual; no se cancelarán automáticamente.")
        write_forms.validation_error(form)
    with audit_scope(user=request.user, reason="Disponibilidad desde aplicación clínica nativa"):
        return _guardar_bloqueo_formulario(form, source, request.user).pk
