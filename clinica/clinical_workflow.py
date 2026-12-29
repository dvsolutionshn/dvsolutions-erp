"""Borradores privados y comprobantes de los formularios clínicos existentes.

Un borrador sólo conserva campos editables. El guardado clínico sigue pasando
por su vista y formulario originales, dentro de una transacción idempotente.
"""

import hashlib
import json
import threading
import uuid
from functools import wraps
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django import forms
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models.signals import post_save
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.access import interfaz_clinica_activa
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, historial_paciente_limitado, rol_clinico_granular, rol_clinico_v2, rol_clinico_v3
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from .models import BorradorFormularioClinico, ConfirmacionGuardadoClinico, Paciente


METADATA_NAME = "_clinical_workflow"
SCOPE_SALT = "clinica.formulario.scope.v1"
LEASE_SALT = "clinica.formulario.lease.v1"
MAX_AGE = 7 * 24 * 60 * 60
MAX_BODY = 1024 * 1024
KINDS = {
    "especialidad": ("clinica", "HistoriaClinicaEspecialidad", "Historia clínica"),
    "especialidad_captura": ("clinica", "HistoriaClinicaEspecialidad", "Atención de especialidad"),
    "evaluacion": ("clinica", "HistoriaClinicaEspecialidad", "Evaluación médica integral"),
    "tricopigmentacion": ("clinica", "HistoriaClinicaEspecialidad", "Tricopigmentación"),
    "camara": ("crm", "SesionCamaraHiperbarica", "Cámara hiperbárica"),
    "postquirurgicas": ("crm", "SesionTerapiaPostQuirurgica", "Terapias postquirúrgicas"),
    "general": ("clinica", "PreconsultaClinica", "Historia clínica general"),
    "plan": ("clinica", "PlanTratamientoPaciente", "Plan y tratamiento"),
    "antecedente": ("clinica", "AntecedenteAdicionalPaciente", "Antecedentes adicionales"),
}
MANAGED = frozenset({
    "id", "pk", "empresa", "empresa_id", "paciente", "paciente_id", "profesional", "profesional_id",
    "creado_por", "actualizado_por", "creada_por", "usuario", "usuario_id", "csrfmiddlewaretoken", "app",
})
CONTEXT_FIELDS = frozenset({"programa_id", "sesion_id", "registro_id", "historia_id", "fase", "tipo_historia"})
AGENDA_ROUTES = {"camara": "agenda_camara_hiperbarica_guardar", "postquirurgicas": "agenda_terapias_postquirurgicas_guardar"}


class WorkflowConflict(Exception):
    def __init__(self, message="El borrador cambió en otra ventana. Vuelva a abrirlo antes de guardar.", status=409):
        self.message, self.status = message, status


def _model(scope):
    return apps.get_model(*KINDS[scope["kind"]][:2])


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _fingerprint(instance):
    if not instance or not instance.pk:
        return ""
    return _hash({
        "id": instance.pk,
        "fecha": str(getattr(instance, "fecha_actualizacion", getattr(instance, "fecha_creacion", ""))),
        "estado": getattr(instance, "estado", ""),
        # Antecedentes adicionales conserva la huella incluso en modelos sin timestamp.
        "contenido": str(getattr(instance, "contenido", "")),
    })


def _program_model(kind):
    return apps.get_model("crm", "ProgramaCamaraHiperbarica" if kind == "camara" else "ProgramaTerapiaPostQuirurgica")


def _source_signature(scope):
    if scope["kind"] in {"camara", "postquirurgicas"}:
        return _hash([scope.get("fingerprint", ""), scope.get("program_fingerprint", "")])
    return scope.get("fingerprint", "")


def _authorize(request, scope, *, receipt=False):
    if not isinstance(scope, dict) or scope.get("v") != 1 or scope.get("kind") not in KINDS:
        raise PermissionDenied("Formulario clínico no válido.")
    user = request.user
    if not getattr(user, "is_authenticated", False) or not user.is_active or str(user.pk) != str(scope.get("user")):
        raise PermissionDenied("El borrador pertenece a otro usuario.")
    empresa = get_object_or_404(Empresa, pk=scope.get("company"), slug=scope.get("slug"), activa=True)
    if not (empresa.slug in EMPRESAS_CLINICAS_CON_ROLES and interfaz_clinica_activa(empresa)
            and empresa.tiene_modulo_activo("clinica_medica") and user.puede_acceder_empresa(empresa)
            and (user.is_superuser or empresa.licencia_operativa)):
        raise PermissionDenied("No tiene acceso al formulario de esta empresa.")
    if rol_solo_lectura(user, empresa, "clinica"):
        raise PermissionDenied("Su acceso a Clínica es de sólo lectura.")
    if scope["kind"] == "especialidad_captura":
        from .limited_specialty_entry import validar_contrato_captura

        validar_contrato_captura(scope)
    paciente = get_object_or_404(Paciente.objects.only("id", "empresa_id", "nombre"), pk=scope.get("patient"), empresa=empresa)
    instance = None
    if scope.get("object"):
        instance = get_object_or_404(_model(scope), pk=scope["object"], empresa=empresa, paciente=paciente)
        if not receipt:
            if getattr(instance, "bloqueada", False) or (
                scope["kind"] in {"camara", "postquirurgicas"} and getattr(instance, "estado", "") == "finalizada"
            ):
                raise PermissionDenied("El registro finalizado está bloqueado.")
            if _fingerprint(instance) != scope.get("fingerprint", ""):
                raise WorkflowConflict("El registro fue actualizado en otra ventana. Sus cambios no se han sobrescrito.")
    from .views import _puede_historia_tipo
    kind, tipo = scope["kind"], scope.get("tipo", "")
    if kind == "especialidad_captura":
        from .limited_specialty_entry import puede_capturar_especialidad

        allowed = puede_capturar_especialidad(user, empresa, tipo)
    elif kind == "especialidad":
        from core.clinical_permissions import historial_paciente_limitado

        if historial_paciente_limitado(user, empresa):
            privados = {"historia_enfermedad_actual", "diagnostico", "plan_tratamiento"}
            if tipo in {"camara_hiperbarica", "terapias_postquirurgicas"} or (
                tipo == "terapias" and any(spec.get("canonical") in privados for spec in scope.get("fields", {}).values())
            ):
                raise PermissionDenied("No tiene acceso al seguimiento médico privado.")
        allowed = _puede_historia_tipo(user, empresa, tipo, editar=bool(scope.get("object")), crear=not scope.get("object"))
        if not receipt and not (
            _puede_historia_tipo(user, empresa, tipo)
            or _puede_historia_tipo(user, empresa, tipo, editar=True)
        ):
            # Un contrato firmado antes de retirar permisos no puede seguir
            # devolviendo respuestas clínicas históricas desde un borrador.
            from .forms import FORMULARIOS_ESTRUCTURADOS
            from .specialty_followup import obtener_respuestas_base

            campos = FORMULARIOS_ESTRUCTURADOS.get(tipo, [])
            protegidos = {"editar_respuestas_base"}
            protegidos.update(
                nombre_campo
                for nombre, *_resto in campos
                for nombre_campo in (nombre, f"{nombre}_otros")
            )
            contiene_respuestas = any(
                spec.get("canonical") in protegidos
                for spec in scope.get("fields", {}).values()
                if isinstance(spec, dict)
            )
            if contiene_respuestas and obtener_respuestas_base(empresa, paciente, tipo, campos):
                raise PermissionDenied("Ya no tiene permiso para recuperar las respuestas guardadas de esta especialidad. Vuelva a abrir el formulario.")
    elif kind == "evaluacion" and scope.get("action") == "guardar_examen_fisico":
        permiso = "puede_editar_examen_fisico" if rol_clinico_v2(user, empresa) else "puede_editar_historia_clinica" if rol_clinico_granular(user, empresa) else "puede_expediente_clinico"
        allowed = user.tiene_permiso_erp(permiso, empresa)
    elif kind in {"evaluacion", "tricopigmentacion"}:
        allowed = _puede_historia_tipo(user, empresa, "evaluacion_integral" if kind == "evaluacion" else kind, editar=True)
    elif kind in {"camara", "postquirurgicas"}:
        permiso = "puede_escribir_camara_hiperbarica" if kind == "camara" else "puede_escribir_postquirurgicas"
        allowed = user.tiene_permiso_erp(permiso if rol_clinico_granular(user, empresa) else "puede_pacientes", empresa)
    elif kind == "general":
        allowed = user.tiene_permiso_erp("puede_editar_historia_clinica" if rol_clinico_granular(user, empresa) else "puede_pacientes", empresa)
    elif kind == "plan":
        permiso = "puede_crear_planes_tratamiento" if rol_clinico_v3(user, empresa) else "puede_editar_planes_tratamiento" if rol_clinico_granular(user, empresa) else "puede_expediente_clinico"
        allowed = user.tiene_permiso_erp(permiso, empresa)
    else:
        permiso = "puede_editar_antecedentes_clinicos" if rol_clinico_v2(user, empresa) else "puede_editar_historia_clinica" if rol_clinico_granular(user, empresa) else "puede_expediente_clinico"
        allowed = user.tiene_permiso_erp(permiso, empresa)
    if scope.get("app") and kind in {"evaluacion", "tricopigmentacion", "antecedente"}:
        from .mobile_patients import permiso_pacientes_app
        allowed = allowed and all(permiso_pacientes_app(request, empresa, permiso, "puede_expediente_clinico")
                                  for permiso in ("puede_ver_historia_clinica", "puede_editar_historia_clinica"))
    if scope.get("app") and kind == "especialidad":
        from .mobile_histories import permiso_historia_app
        allowed = allowed and permiso_historia_app(request, empresa, tipo, editar=bool(scope.get("object")))
    if scope.get("app") and kind == "plan":
        from .mobile_plans import planes_disponibles_app
        allowed = allowed and planes_disponibles_app(request, empresa)["crear"]
    if scope.get("route") in AGENDA_ROUTES.values():
        from crm.models import CitaCliente
        from crm.views import _es_cita_camara_hiperbarica, _es_cita_terapia_postquirurgica
        cita = get_object_or_404(CitaCliente, pk=scope.get("cita"), empresa=empresa, paciente=paciente)
        clasificador = _es_cita_camara_hiperbarica if kind == "camara" else _es_cita_terapia_postquirurgica
        allowed = (allowed and empresa.slug == "hospital_mia" and empresa.tiene_modulo_activo("agenda_citas")
                   and clasificador(cita) and scope["route"] == AGENDA_ROUTES.get(kind))
        if not rol_clinico_granular(user, empresa):
            allowed = allowed and (user.is_superuser or user.es_administrador_empresa or user.tiene_permiso_erp("puede_citas", empresa))
        if scope.get("app"):
            permiso = "puede_ver_camara_hiperbarica" if kind == "camara" else "puede_ver_postquirurgicas"
            allowed = allowed and user.tiene_permiso_erp(permiso if rol_clinico_granular(user, empresa) else "puede_citas", empresa)
        session = _model(scope).objects.filter(cita=cita).first()
        if not receipt and ((session.pk if session else None) != scope.get("object")):
            raise WorkflowConflict("La atención de esta cita cambió en otra ventana. Revise el registro guardado.")
        if instance is not None and instance.cita_id != cita.pk:
            raise PermissionDenied("La sesión no corresponde a esta cita.")
    if not allowed:
        raise PermissionDenied("No tiene permiso para escribir en este formulario.")
    # Una sesión se valida siempre contra su programa de la misma empresa/paciente.
    if instance is not None and kind in {"camara", "postquirurgicas"}:
        if instance.programa.empresa_id != empresa.pk or instance.programa.paciente_id != paciente.pk:
            raise PermissionDenied("El programa no pertenece a este expediente.")
    if kind in {"camara", "postquirurgicas"} and scope.get("control_context", {}).get("programa_id"):
        program = get_object_or_404(_program_model(kind), pk=scope["control_context"]["programa_id"], empresa=empresa, paciente=paciente)
        if not receipt and _fingerprint(program) != scope.get("program_fingerprint", ""):
            raise WorkflowConflict("El programa clínico cambió en otra ventana. Revise la versión guardada antes de continuar.")
    return empresa, paciente, instance


def _read_scope(request, signed_scope, *, receipt=False):
    if not isinstance(signed_scope, str) or not signed_scope or len(signed_scope) > 35000:
        raise PermissionDenied("Formulario clínico no válido.")
    try:
        scope = signing.loads(signed_scope, salt=SCOPE_SALT, max_age=MAX_AGE)
    except (signing.BadSignature, TypeError, ValueError):
        raise PermissionDenied("La sesión del formulario venció. Vuelva a abrirlo para continuar.")
    _authorize(request, scope, receipt=receipt)
    return scope


def _draft_queryset(scope, user):
    return BorradorFormularioClinico.objects.filter(
        empresa_id=scope["company"], paciente_id=scope["patient"], usuario=user, clave=scope["key"],
    )


def _lease(scope, row=None):
    active = row is not None and not row.consumido
    generation = str(row.generacion) if active else str(uuid.uuid4())
    payload = {"key": scope["key"], "user": scope["user"], "company": scope["company"], "patient": scope["patient"],
               "generation": generation, "baseline": str(row.generacion) if row else None}
    return signing.dumps(payload, salt=LEASE_SALT, compress=True)


def _decode_lease(scope, token):
    if not isinstance(token, str) or not token or len(token) > 3000:
        raise PermissionDenied("El borrador no tiene una sesión válida.")
    try:
        value = signing.loads(token, salt=LEASE_SALT, max_age=MAX_AGE)
        uuid.UUID(value["generation"])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        raise PermissionDenied("El borrador no tiene una sesión válida.")
    if any(value.get(k) != scope.get(k) for k in ("key", "user", "company", "patient")):
        raise PermissionDenied("El borrador pertenece a otro formulario.")
    return value


def _wire_fields(scope, data):
    return {name: data[spec["canonical"]] for name, spec in scope["fields"].items() if spec["canonical"] in data}


def _bootstrap(scope, row=None):
    active = row is not None and not row.consumido
    return {"lease": _lease(scope, row), "revision": row.revision if active else 0,
            "fields": _wire_fields(scope, row.contenido) if active else {},
            "updated_at": row.fecha_actualizacion.isoformat() if active else None,
            "restored": bool(active and row.contenido),
            "source_changed": bool(active and row.huella_origen != _source_signature(scope))}


def build_workflow_config(request, form, empresa, paciente, kind, *, tipo="", instance=None, action="", context_key="", extra_form=None, post_url="", **context):
    """Firmar sólo campos que el formulario real permite editar; GET no escribe."""
    if not form or not empresa or not paciente or kind not in KINDS:
        return None
    # Las pantallas móviles deliberadamente pasan DTO sin datos sensibles.
    # Resolver su identificador contra la misma empresa antes de firmar acceso.
    if not isinstance(empresa, Empresa):
        company_id = (empresa.get("pk") or empresa.get("id")) if isinstance(empresa, dict) else getattr(empresa, "pk", None)
        company_slug = empresa.get("slug") if isinstance(empresa, dict) else getattr(empresa, "slug", None)
        empresa = get_object_or_404(Empresa, **({"pk": company_id} if company_id else {"slug": company_slug}))
    if not isinstance(paciente, Paciente):
        patient_id = (paciente.get("pk") or paciente.get("id")) if isinstance(paciente, dict) else getattr(paciente, "pk", None)
        paciente = get_object_or_404(Paciente.objects.only("pk", "empresa_id", "nombre"), pk=patient_id, empresa=empresa)
    if empresa.slug not in EMPRESAS_CLINICAS_CON_ROLES:
        return None
    all_forms = list(form) if isinstance(form, (tuple, list)) else [form]
    if extra_form:
        all_forms.extend(extra_form if isinstance(extra_form, (tuple, list)) else [extra_form])
    main_form = all_forms[0]
    model = apps.get_model(*KINDS[kind][:2])
    if not isinstance(instance, model):
        instance = next((getattr(current, "instance", None) for current in all_forms
                         if isinstance(getattr(current, "instance", None), model)), None)
    if instance is not None and instance.pk:
        # ModelForm.is_valid puede mutar la instancia antes de volver a pintar
        # errores. Firmar siempre la versión persistida, nunca esa copia.
        instance = get_object_or_404(model, pk=instance.pk, empresa=empresa, paciente=paciente)
    else:
        instance = None
    if kind in {"especialidad", "especialidad_captura"}:
        tipo = tipo or getattr(instance, "tipo", "") or getattr(main_form, "tipo", "")
        if tipo not in dict(apps.get_model("clinica", "HistoriaClinicaEspecialidad").TIPO_CHOICES):
            return None
    else:
        tipo = {"evaluacion": "evaluacion_integral", "tricopigmentacion": "tricopigmentacion",
                "camara": "camara_hiperbarica", "postquirurgicas": "terapias_postquirurgicas"}.get(kind, "")
    field_specs, bindings, initial_fields = {}, {}, {}
    for current in all_forms:
        for name, field in current.fields.items():
            actual = current.add_prefix(name)
            if (
                getattr(current, "respuestas_base_guardadas", False)
                and not getattr(current, "puede_ver_respuestas_base", True)
                and (
                    name in getattr(current, "nombres_respuestas_base", ())
                    or name == "editar_respuestas_base"
                )
            ):
                # También filtra un borrador de cuando el usuario sí podía
                # leer estos datos: _bootstrap sólo devuelve el contrato actual.
                continue
            # La versión de respuestas acompaña al borrador recuperado: no
            # sustituirla por la versión nueva al reabrir otra ventana.
            if isinstance(field.widget, forms.HiddenInput) and name != "version_respuestas_base":
                if name in CONTEXT_FIELDS:
                    value = current[name].value()
                    if value not in (None, ""):
                        bindings[actual] = str(value)
                continue
            if name in MANAGED or field.disabled or isinstance(field, forms.FileField) or field.widget.attrs.get("readonly"):
                continue
            field_specs[actual] = {"canonical": name, "multiple": isinstance(field, forms.MultipleChoiceField)}
            value = current[name].value()
            if isinstance(field, forms.BooleanField):
                initial_fields[actual] = ["on"] if value else []
            else:
                value = field.widget.format_value(value)
                initial_fields[actual] = [str(v) for v in value] if isinstance(value, (list, tuple)) else ([""] if value is None else [str(value)])
            marker = field.widget.attrs.get("data-no-aplica-name")
            if marker:
                field_specs[marker] = {"canonical": "no_aplica_" + name, "multiple": False}
                selected = field.widget.attrs.get("data-no-aplica-selected") == "true" or current[name].value() == "No aplica"
                initial_fields[marker] = ["1"] if selected else []
                if selected:
                    initial_fields[actual] = [""]
    if not field_specs:
        return None
    source_path = request.path
    source_match = request.resolver_match
    source_query = request.GET
    if post_url:
        if not url_has_allowed_host_and_scheme(post_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return None
        destination = urlsplit(post_url)
        source_path, source_match = destination.path, resolve(destination.path)
        source_query = dict(parse_qsl(destination.query, keep_blank_values=True))
        if source_match.kwargs.get("empresa_slug") != empresa.slug or (
            "paciente_id" in source_match.kwargs and source_match.kwargs["paciente_id"] != paciente.pk
        ):
            return None
    query_context = {name: source_query[name] for name in ("programa", "sesion", "fase") if name in source_query}
    cita_id = source_match.kwargs.get("cita_id") if source_match else None
    explicit_context = {str(k): str(getattr(v, "pk", v)) for k, v in context.items() if v not in (None, "")}
    control_context, program_fingerprint = {}, ""
    if kind in {"camara", "postquirurgicas"}:
        program_model = _program_model(kind)
        programa = next((current.instance for current in all_forms if isinstance(getattr(current, "instance", None), program_model)), None)
        programa_id = getattr(instance, "programa_id", None) or getattr(programa, "pk", None) or context.get("programa_id")
        if programa_id:
            programa = get_object_or_404(program_model, pk=programa_id, empresa=empresa, paciente=paciente)
            program_fingerprint = _fingerprint(programa)
        control_context = {"programa_id": str(programa_id or ""), "sesion_id": str(instance.pk if instance else "")}
    scope = {"v": 1, "user": str(request.user.pk), "company": empresa.pk, "slug": empresa.slug,
             "patient": paciente.pk, "kind": kind, "tipo": str(tipo or ""), "object": instance.pk if instance else None,
             "fingerprint": _fingerprint(instance), "fields": field_specs, "bindings": bindings,
             "action": str(action or ""), "path": source_path, "route": source_match.view_name if source_match else "", "cita": cita_id,
             "query": query_context, "context": explicit_context, "app": request.GET.get("app") == "1",
             "source_query": {name: source_query[name] for name in ("seccion", "tipo", "formulario") if name in source_query},
             "control_context": control_context,
             "program_fingerprint": program_fingerprint,
             "name": KINDS[kind][2]}
    key_context = {"context_key": str(context_key or ""), "query": query_context, "context": explicit_context,
                   "control_context": control_context, "cita": cita_id}
    # Estos editores crean notas breves independientes. No deben consumir el
    # borrador completo de la especialidad con respuestas que aquí no aparecen.
    section = getattr(main_form, "seccion", None)
    if kind == "especialidad" and section in {"diagnostico", "plan_tratamiento"}:
        key_context["snapshot_variant"] = section
    scope["key"] = _hash({k: scope[k] for k in ("company", "patient", "user", "kind", "tipo", "object")} | key_context)
    try:
        _authorize(request, scope)
        row = _draft_queryset(scope, request.user).first()
        bootstrap = _bootstrap(scope, row)
    except (PermissionDenied, WorkflowConflict):
        return None
    signed = signing.dumps(scope, salt=SCOPE_SALT, compress=True)
    submission = str(uuid.uuid4())
    previous = getattr(request, "_clinical_workflow_received", None)
    if previous and previous.get("scope") == signed:
        submission = previous["submission"]
    metadata = {"scope": signed, "lease": bootstrap["lease"], "revision": bootstrap["revision"], "submission": submission}
    return {"version": 1, "endpoint": reverse("clinica_workflow_draft", args=[empresa.slug, paciente.pk]),
            "scope": signed, "metadata_name": METADATA_NAME, "allowed_fields": {k: v["multiple"] for k, v in field_specs.items()},
            "fields": [{"name": k, "multiple": v["multiple"]} for k, v in field_specs.items()],
            "bootstrap": bootstrap, "initial_metadata": metadata, "metadata": metadata,
            "initial_fields": initial_fields,
            "bound": bool(main_form.is_bound)}


def _locked_row(scope, user):
    # El usuario es la cerradura estable cuando el borrador aún no existe.
    # Autoguardado y guardado definitivo usan este mismo orden.
    get_user_model().objects.select_for_update().only("pk").get(pk=user.pk)
    return _draft_queryset(scope, user).select_for_update().first()


def _check_revision(row, lease, revision):
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise PermissionDenied("Revisión de borrador no válida.")
    if row is None:
        if lease["baseline"] is not None or revision != 0:
            raise WorkflowConflict()
    elif str(row.generacion) == lease["generation"]:
        if row.consumido:
            raise WorkflowConflict("Este formulario ya fue guardado. No se volvió a crear el borrador.", 410)
        if row.revision != revision:
            raise WorkflowConflict()
    elif not row.consumido or lease["baseline"] != str(row.generacion) or revision != 0:
        raise WorkflowConflict()


def _validate_fields(scope, data):
    if not isinstance(data, dict) or set(data) - set(scope["fields"]):
        raise PermissionDenied("El borrador contiene campos ajenos al formulario.")
    canonical = {}
    for name, values in data.items():
        spec = scope["fields"][name]
        if not isinstance(values, list) or len(values) > (300 if spec["multiple"] else 1):
            raise PermissionDenied("Respuestas de borrador no compatibles.")
        if any(not isinstance(value, str) or len(value) > 300000 for value in values):
            raise PermissionDenied("Contenido de borrador no compatible.")
        canonical[spec["canonical"]] = values
    # En la app algunos campos representan "No aplica" como texto, sin la
    # casilla auxiliar web. Evitar reactivar una casilla antigua al recuperar.
    declared = {spec["canonical"] for spec in scope["fields"].values()}
    for name, values in list(canonical.items()):
        marker = "no_aplica_" + name
        if marker in declared and marker not in canonical:
            canonical[marker] = ["1"] if values == ["No aplica"] else []
    if len(json.dumps(canonical).encode()) > MAX_BODY:
        raise PermissionDenied("El borrador supera el tamaño permitido.")
    return canonical


def _json_error(exc):
    return JsonResponse({"ok": False, "error": exc.message}, status=exc.status)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def draft_endpoint(request, empresa_slug, paciente_id):
    try:
        if request.method == "GET":
            if set(request.GET) != {"scope"} or len(request.GET.getlist("scope")) != 1 or request.body:
                raise PermissionDenied("Consulta de borrador no válida.")
            signed = request.GET["scope"]
            data = None
        else:
            if request.GET or request.content_type != "application/json" or len(request.body) > MAX_BODY:
                raise PermissionDenied("Solicitud de borrador no válida.")
            try:
                data = json.loads(request.body)
            except (ValueError, UnicodeError):
                raise PermissionDenied("Solicitud de borrador no válida.")
            if not isinstance(data, dict) or set(data) != {"scope", "lease", "revision", "fields"}:
                raise PermissionDenied("Datos de borrador no válidos.")
            signed = data["scope"]
        scope = _read_scope(request, signed)
        if scope["slug"] != empresa_slug or scope["patient"] != paciente_id:
            raise PermissionDenied("El borrador no pertenece a este expediente.")
        if request.method == "GET":
            return JsonResponse({"ok": True, **_bootstrap(scope, _draft_queryset(scope, request.user).first())})
        lease = _decode_lease(scope, data["lease"])
        fields = _validate_fields(scope, data["fields"])
        with transaction.atomic():
            row = _locked_row(scope, request.user)
            _check_revision(row, lease, data["revision"])
            if row is None:
                row = BorradorFormularioClinico.objects.create(
                    empresa_id=scope["company"], paciente_id=scope["patient"], usuario=request.user,
                    clave=scope["key"], generacion=lease["generation"], huella_origen=_source_signature(scope),
                )
            revision = data["revision"] + 1
            now = timezone.now()
            # Una presentación puede omitir controles de otra (por ejemplo,
            # móvil). Sólo reemplazar las respuestas incluidas en su contrato.
            contents = dict(row.contenido) if not row.consumido and str(row.generacion) == lease["generation"] else {}
            contents.update(fields)
            BorradorFormularioClinico.objects.filter(pk=row.pk).update(
                generacion=lease["generation"], revision=revision, contenido=contents, consumido=False,
                huella_origen=_source_signature(scope), fecha_actualizacion=now,
            )
        return JsonResponse({"ok": True, "lease": data["lease"], "revision": revision, "updated_at": now.isoformat()})
    except WorkflowConflict as exc:
        return _json_error(exc)


def _metadata(request):
    if request.POST.getlist(METADATA_NAME) == []:
        return None
    values = request.POST.getlist(METADATA_NAME)
    if len(values) != 1 or len(values[0]) > 40000:
        raise PermissionDenied("Confirmación de formulario no válida.")
    try:
        data = json.loads(values[0])
        if not isinstance(data, dict) or set(data) != {"scope", "lease", "revision", "submission"}:
            raise ValueError
        if not isinstance(data["submission"], str):
            raise ValueError
        uuid.UUID(data["submission"])
    except (ValueError, TypeError, AttributeError):
        raise PermissionDenied("Confirmación de formulario no válida.")
    return data


def _check_source(request, scope):
    if request.path != scope["path"] or (request.resolver_match and request.resolver_match.view_name != scope["route"]):
        raise PermissionDenied("La confirmación corresponde a otro formulario.")
    if scope["kind"] == "especialidad_captura":
        from .limited_specialty_entry import validar_solicitud_captura
        from .mobile_patients import es_pacientes_app

        # También validar antes del atajo idempotente: un reenvío no admite
        # campos adicionales ni puede cambiar el contrato web/móvil.
        validar_solicitud_captura(request)
        empresa = get_object_or_404(Empresa, pk=scope["company"], slug=scope["slug"])
        if bool(es_pacientes_app(request, empresa)) != scope.get("app"):
            raise PermissionDenied("La presentación del formulario cambió.")
    if {key for key in ("programa", "sesion", "fase") if key in request.GET} != set(scope["query"]):
        raise PermissionDenied("El contexto del formulario cambió.")
    for key, value in scope["query"].items():
        if request.GET.getlist(key) != [value]:
            raise PermissionDenied("El contexto del formulario cambió.")
    if {key for key in ("seccion", "tipo", "formulario") if key in request.GET} != set(scope["source_query"]):
        raise PermissionDenied("La sección del formulario cambió.")
    for key, value in scope["source_query"].items():
        if request.GET.getlist(key) != [value]:
            raise PermissionDenied("La sección del formulario cambió.")
    for key, value in scope["bindings"].items():
        if request.POST.getlist(key) != [value]:
            raise PermissionDenied("La selección clínica no coincide con el formulario.")
    if scope["action"] and request.POST.getlist("accion") != [scope["action"]]:
        raise PermissionDenied("La acción no corresponde al formulario.")
    if not scope["action"] and scope["kind"] not in {"camara", "postquirurgicas"} and request.POST.getlist("accion") not in ([], [""]):
        raise PermissionDenied("La acción no corresponde al formulario.")
    if scope["action"] == "editar_texto_historia" and request.POST.getlist("historia_id") != [str(scope["object"])]:
        raise PermissionDenied("La nota no corresponde al formulario.")
    if scope["kind"] in {"camara", "postquirurgicas"}:
        if request.POST.getlist("accion") not in ([], ["borrador"], ["finalizar"]):
            raise PermissionDenied("La acción del control no es válida.")
        for key, value in scope["control_context"].items():
            posted = request.POST.getlist(key)
            # Agenda identifica la sesión por su cita; el identificador no
            # aparece en ese formulario. Si se envía, debe ser el mismo.
            optional = not value or (key == "sesion_id" and scope.get("cita"))
            if posted != [value] and not (optional and posted in ([], [""])):
                raise PermissionDenied("El programa o la sesión no corresponde al formulario.")
    if scope["kind"] == "especialidad" and "tipo_historia" in request.POST and request.POST.getlist("tipo_historia") != [scope["tipo"]]:
        raise PermissionDenied("La especialidad no corresponde al formulario.")


def _redirect_receipt(receipt):
    return HttpResponseRedirect(reverse("clinica_workflow_success", args=[receipt.empresa.slug, receipt.paciente_id, receipt.pk]))


def _conflict_response(exc, request):
    # Conservar la respuesta enviada en esta pantalla; nunca ejecutar la vista
    # clínica para intentar renderizar un conflicto (podría volver a guardar).
    rows = [(key, ", ".join(values)) for key, values in request.POST.lists()
            if key not in {METADATA_NAME, "csrfmiddlewaretoken", "app"}]
    return HttpResponse(format_html(
        '<!doctype html><html lang="es"><meta charset="utf-8"><title>Cambios pendientes</title>'
        '<main style="max-width:900px;margin:40px auto;font-family:system-ui;padding:20px">'
        '<h1>Los cambios necesitan revisión</h1><p>{}</p><p>Este envío no reemplazó el registro. '
        'Puede copiar lo escrito y volver al formulario para comparar con el borrador guardado.</p>'
        '<a href="{}">Volver al formulario</a><dl>{}</dl></main></html>',
        exc.message, request.get_full_path(), format_html_join("", "<dt>{}</dt><dd style=\"white-space:pre-wrap\">{}</dd>", rows),
    ), status=exc.status)


def clinical_workflow_view(view):
    """Opt-in mediante metadata firmada; clientes antiguos conservan el circuito."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method != "POST" or METADATA_NAME not in request.POST:
            return view(request, *args, **kwargs)
        data = _metadata(request)
        scope = _read_scope(request, data["scope"], receipt=True)
        _check_source(request, scope)
        lease = _decode_lease(scope, data["lease"])
        request._clinical_workflow_received = data
        try:
            with transaction.atomic():
                Paciente.objects.select_for_update().only("pk").get(pk=scope["patient"], empresa_id=scope["company"])
                row = _locked_row(scope, request.user)
                previous = ConfirmacionGuardadoClinico.objects.filter(usuario=request.user, submission=data["submission"]).first()
                if previous:
                    if previous.contrato["key"] != scope["key"]:
                        raise PermissionDenied("La solicitud pertenece a otro formulario.")
                    return _redirect_receipt(previous)
                if scope.get("object"):
                    _model(scope).objects.select_for_update().only("pk").get(
                        pk=scope["object"], empresa_id=scope["company"], paciente_id=scope["patient"],
                    )
                if scope["kind"] in {"camara", "postquirurgicas"} and scope.get("control_context", {}).get("programa_id"):
                    _program_model(scope["kind"]).objects.select_for_update().only("pk").get(
                        pk=scope["control_context"]["programa_id"], empresa_id=scope["company"], paciente_id=scope["patient"],
                    )
                if scope["kind"] == "general":
                    latest = _model(scope).objects.filter(empresa_id=scope["company"], paciente_id=scope["patient"], tipo="general").order_by("-fecha_creacion", "-pk").values_list("pk", flat=True).first()
                    if latest != scope.get("object"):
                        raise WorkflowConflict("La historia general cambió mientras estaba abierta. Revise el último registro antes de guardar.")
                if scope["kind"] == "antecedente" and not scope.get("object") and _model(scope).objects.filter(empresa_id=scope["company"], paciente_id=scope["patient"]).exists():
                    raise WorkflowConflict("Los antecedentes fueron registrados en otra ventana. Revise la versión guardada.")
                _authorize(request, scope)
                _check_revision(row, lease, data["revision"])
                model = _model(scope)
                captured = []
                source_thread = threading.get_ident()
                def saved(sender, instance, created, **signal_kwargs):
                    if threading.get_ident() == source_thread and instance.empresa_id == scope["company"] and instance.paciente_id == scope["patient"]:
                        if scope["kind"] == "general" and instance.estado != "completada":
                            return
                        if scope["kind"] in {"especialidad", "especialidad_captura", "evaluacion", "tricopigmentacion"}:
                            wanted = scope["tipo"] if scope["kind"] in {"especialidad", "especialidad_captura"} else "evaluacion_integral" if scope["kind"] == "evaluacion" else "tricopigmentacion"
                            if instance.tipo != wanted:
                                return
                        if scope.get("object") and instance.pk != scope["object"] and scope["kind"] != "general":
                            return
                        captured.append((instance, created))
                dispatch = "clinical-workflow-" + str(uuid.uuid4())
                post_save.connect(saved, sender=model, weak=False, dispatch_uid=dispatch)
                original = request.POST
                request.POST = request.POST.copy()
                request.POST.pop(METADATA_NAME)
                try:
                    response = view(request, *args, **kwargs)
                finally:
                    request.POST = original
                    post_save.disconnect(sender=model, dispatch_uid=dispatch)
                if response.status_code not in {302, 303} or not captured:
                    return response
                record, created = captured[-1]
                created = any(was_created for item, was_created in captured if item.pk == record.pk)
                record.refresh_from_db()
                destination = response.headers.get("Location", "")
                if not destination or not url_has_allowed_host_and_scheme(destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                    raise PermissionDenied("El destino del registro guardado no es seguro.")
                if scope["kind"] == "general":
                    empresa = record.empresa
                    permiso = "puede_ver_historia_clinica" if rol_clinico_granular(request.user, empresa) else "puede_expediente_clinico"
                    if request.user.tiene_permiso_erp(permiso, empresa) and not historial_paciente_limitado(request.user, empresa):
                        destination = reverse("clinica_historial_clinico_consolidado", args=[scope["slug"], scope["patient"]])
                        destination += "?" + urlencode({"seccion": "completa", **({"app": "1"} if scope.get("app") else {})})
                status = str(getattr(record, "estado", "guardado"))
                label = str(record.get_estado_display()) if hasattr(record, "get_estado_display") else "Guardado"
                receipt = ConfirmacionGuardadoClinico.objects.create(
                    empresa_id=scope["company"], paciente_id=scope["patient"], usuario=request.user,
                    submission=data["submission"], contrato=scope, nombre_formulario=scope["name"],
                    modelo=record._meta.label_lower, registro_id=record.pk, estado=status, estado_label=label,
                    destino=destination, creado=created,
                )
                if row is None:
                    row = BorradorFormularioClinico.objects.create(
                        empresa_id=scope["company"], paciente_id=scope["patient"], usuario=request.user,
                        clave=scope["key"], generacion=lease["generation"],
                    )
                BorradorFormularioClinico.objects.filter(pk=row.pk).update(
                    generacion=lease["generation"], revision=data["revision"] + 1, contenido={}, consumido=True,
                    huella_origen=_source_signature(scope), fecha_actualizacion=timezone.now(),
                )
                return _redirect_receipt(receipt)
        except WorkflowConflict as exc:
            return _conflict_response(exc, request)
    return wrapped


@login_required
@never_cache
@require_http_methods(["GET", "HEAD"])
def success_view(request, empresa_slug, paciente_id, receipt_id):
    receipt = get_object_or_404(
        ConfirmacionGuardadoClinico.objects.select_related("empresa", "paciente"),
        pk=receipt_id, usuario=request.user, empresa__slug=empresa_slug, paciente_id=paciente_id,
    )
    _authorize(request, receipt.contrato, receipt=True)
    parsed = urlsplit(receipt.destino)
    anchor = "clinical-record-" + receipt.modelo + "-" + str(receipt.registro_id)
    destination = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, anchor))
    app_mode = bool(receipt.contrato.get("app"))
    paciente_visible = receipt.paciente
    if receipt.contrato["kind"] == "especialidad_captura":
        paciente_visible = SimpleNamespace(
            pk=receipt.paciente_id, id=receipt.paciente_id,
            empresa_id=receipt.empresa_id, nombre=receipt.paciente.nombre,
        )
    return render(request, "clinica/clinical_save_success_mobile.html" if app_mode else "clinica/clinical_save_success.html", {
        "receipt": {"status_label": receipt.estado_label, "nombre_formulario": receipt.nombre_formulario,
                    "created_at": receipt.fecha, "record_id": receipt.registro_id, "was_created": receipt.creado},
        "empresa": receipt.empresa, "paciente": paciente_visible, "patient_name": paciente_visible.nombre,
        "success_title": "Guardado exitoso", "status_label": receipt.estado_label,
        "destination_url": destination, "continue_url": destination, "app_mode": app_mode,
    })
