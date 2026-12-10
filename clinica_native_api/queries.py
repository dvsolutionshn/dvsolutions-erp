"""Bounded, read-only presentation adapters over existing clinical permissions.

The HTTP authentication layer must validate the selected-company device policy
before calling these functions. Agenda reads additionally require an explicit
source-policy callback because the existing mobile agenda can be a mirror.
No HTML view, catalog initializer, ModelForm or synchronization is executed here.
"""

from datetime import date as calendar_date, datetime, time, timedelta
import re
from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.busqueda_pacientes import filtro_identidad_paciente
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import Paciente
from clinica.views import _buscar_tarjetas_pacientes
from core.access import interfaz_clinica_activa
from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES,
    datos_paciente_limitados,
    pacientes_solo_tarjetas,
    rol_acciones_v3,
    rol_clinico_granular,
)
from crm.mobile_rescheduling import rango_reagendable_cita
from crm.models import CitaCliente
from crm.views import (
    _agenda_solo_consulta,
    _agenda_ver_detalles_clinicos,
    _cita_pertenece_agenda_espejo,
    _empresa_origen_agenda_mobile,
)


# Presentation colors already used by crm/templates/crm/agenda_mobile.html.
# These do not determine access, service classification or clinical behavior.
_SERVICE_COLORS = {
    "consulta": "#2878d0", "terapias": "#805ad5", "camara_hiperbarica": "#8b5e34",
    "tratamientos": "#2d9b65", "cirugias": "#ce514c", "spa": "#d8a824",
    "control": "#13a08a", "laboratorio": "#7c5cff", "imagen": "#1c9ac5",
    "general": "#8796a8", "recordatorio": "#e85d04",
}
_PROFESSIONAL_COLORS = {
    "doctor-luis": "#2878d0", "dra-candy": "#d85c97", "lic-enfermeria": "#5b4bdb",
    "enfermera": "#e67e22", "medico": "#805ad5", "profesional": "#65788a",
}


def capabilities(user, company):
    """Current per-company reading permissions, not a device-policy decision."""
    denied = {"patients_list": False, "patient_detail": False, "agenda_read": False}
    if not (
        user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
        and not getattr(user, "retirado_control", False)
        and company and company.slug in EMPRESAS_CLINICAS_CON_ROLES
        and company.activa and interfaz_clinica_activa(company)
        and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa)
    ):
        return denied
    request = SimpleNamespace(user=user)
    clinical_module = company.tiene_modulo_activo("clinica_medica")
    granular = bool(rol_clinico_granular(user, company) or rol_acciones_v3(user, company))
    return {
        "patients_list": bool(clinical_module and permiso_pacientes_app(request, company, "puede_ver_pacientes", "puede_pacientes")),
        "patient_detail": bool(clinical_module and not datos_paciente_limitados(user, company)
                               and permiso_pacientes_app(request, company, "puede_ver_datos_generales_paciente", "puede_pacientes")),
        # The shell itself also accepts billing/clinical permissions; that is
        # deliberately NOT treated as authorization to read appointments here.
        "agenda_read": user.tiene_permiso_erp("puede_ver_calendario" if granular else "puede_citas", company),
    }


def _require(user, company, capability):
    allowed = capabilities(user, company)
    if not allowed[capability]:
        raise PermissionDenied("No tiene permiso para esta consulta clínica.")
    return allowed


def _positive_integer(value, *, maximum):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("El parámetro numérico no es válido.")
    text = str(value)
    if not re.fullmatch(r"[1-9][0-9]*", text) or len(text) > 19:
        raise ValueError("El parámetro numérico no es válido.")
    number = int(text)
    if number > maximum:
        raise ValueError("El parámetro numérico excede el límite permitido.")
    return number


def _parameters(q, page, page_size):
    if not isinstance(q, str) or len(q) > 200 or any(ord(character) < 32 for character in q):
        raise ValueError("La búsqueda no es válida.")
    return q.strip(), _positive_integer(page, maximum=10000), _positive_integer(page_size, maximum=50)


def _projection(user, company):
    if pacientes_solo_tarjetas(user, company):
        return "cards_only"
    return "limited" if datos_paciente_limitados(user, company) else "general"


def _page(queryset, page, page_size, projection, serialize, **metadata):
    total = queryset.count()
    start = (page - 1) * page_size
    records = list(queryset[start:start + page_size + 1])
    has_more = len(records) > page_size
    return {
        "data": {"items": [serialize(record) for record in records[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "has_more": has_more,
                 "next_page": page + 1 if has_more else None, "total": total,
                 "projection": projection, **metadata},
    }


def patient_list(user, company, q="", page=1, page_size=25):
    allowed = _require(user, company, "patients_list")
    q, page, page_size = _parameters(q, page, page_size)
    projection = _projection(user, company)
    if projection == "cards_only":
        queryset = _buscar_tarjetas_pacientes(company, q)
    else:
        queryset = Paciente.objects.filter(empresa=company, activo=True)
        if q and projection == "limited":
            identity = filtro_identidad_paciente(q) if user.tiene_permiso_erp("puede_buscar_pacientes_por_identidad", company) else None
            if identity is not None:
                if any(character.isalpha() for character in q):
                    identity |= Q(nombre__icontains=q)
                queryset = queryset.filter(identity)
            else:
                queryset = queryset.filter(nombre__icontains=q)
        elif q:
            search = Q(nombre__icontains=q) | Q(expediente_codigo__icontains=q) | Q(identidad__icontains=q) | Q(telefono__icontains=q)
            queryset = queryset.filter(search | (filtro_identidad_paciente(q) or Q()))
    queryset = queryset.only("id", "empresa_id", "nombre", "expediente_codigo").order_by("nombre", "id")

    def serialize(patient):
        item = {"id": patient.pk, "name": patient.nombre, "can_view_detail": allowed["patient_detail"]}
        if projection == "general":
            item["record_code"] = patient.expediente_codigo
        return item

    return _page(queryset, page, page_size, projection, serialize)


def patient_detail(user, company, pk):
    _require(user, company, "patient_detail")
    pk = _positive_integer(pk, maximum=2**63 - 1)
    # The existing detail route also scopes by company, without hiding an
    # inactive historical patient who is explicitly selected by an authorized user.
    patient = get_object_or_404(Paciente.objects.only(
        "id", "empresa_id", "nombre", "expediente_codigo", "identidad", "fecha_nacimiento",
        "sexo", "telefono", "whatsapp", "correo", "direccion",
    ), empresa=company, pk=pk)
    return {
        "data": {"id": patient.pk, "name": patient.nombre, "record_code": patient.expediente_codigo,
                 "document_number": patient.identidad or "",
                 "birth_date": patient.fecha_nacimiento.isoformat() if patient.fecha_nacimiento else None,
                 "sex": patient.sexo, "phone": patient.telefono or "", "whatsapp": patient.whatsapp or "",
                 "email": patient.correo or "", "address": patient.direccion or ""},
        "meta": {"projection": "general"},
    }


def _agenda_scope(request, company):
    user = request.user
    _require(user, company, "agenda_read")
    if request.method not in {"GET", "HEAD"}:
        raise PermissionDenied("Esta consulta es sólo de lectura.")
    source = company if pacientes_solo_tarjetas(user, company) else _empresa_origen_agenda_mobile(company)
    check_source = getattr(request, "clinica_native_check_source", None)
    if not callable(check_source) or check_source(source) is not True:
        raise PermissionDenied("No se pudo validar el acceso al origen de la agenda.")
    if not source.activa or source.slug not in EMPRESAS_CLINICAS_CON_ROLES or not interfaz_clinica_activa(source):
        raise PermissionDenied("El origen de la agenda no está disponible.")
    return source, _agenda_solo_consulta(user, company), _agenda_ver_detalles_clinicos(user, company, source)


def _appointments(source):
    queryset = CitaCliente.objects.filter(empresa=source)
    # Reject imported foreign/orphaned relations before any data is projected.
    # Nullable legacy relations remain valid and display their existing fallback.
    for relation in ("paciente", "cliente", "producto", "servicio_clinico", "profesional_salud"):
        queryset = queryset.filter(Q(**{relation + "__isnull": True}) | Q(**{relation + "__empresa": source}))
    queryset = queryset.filter(
        Q(cita_clinica__isnull=True)
        | Q(cita_clinica__empresa=source, cita_clinica__paciente__empresa=source,
            paciente_id=F("cita_clinica__paciente_id"))
    )
    return queryset.select_related("paciente", "cliente", "producto", "servicio_clinico", "profesional_salud", "cita_clinica").only(
        "id", "empresa_id", "paciente_id", "cliente_id", "producto_id", "servicio_clinico_id", "profesional_salud_id", "cita_clinica_id",
        "titulo", "fecha_hora", "duracion_minutos", "cirugia_fin_estimada", "estado", "virtual", "pagada", "cortesia", "responsable",
        "opcion_servicio", "fase_servicio", "sesion_servicio", "paciente__nombre", "cliente__nombre", "producto__nombre",
        "servicio_clinico__nombre", "servicio_clinico__categoria", "servicio_clinico__color_calendario", "servicio_clinico__duracion_minutos",
        "profesional_salud__nombre", "profesional_salud__especialidad", "cita_clinica__es_recordatorio_tratamiento",
    )


def _is_servicios_mirror(company, source):
    return company.pk != source.pk and company.slug == "serviciosmedicos"


def _mirror_page(queryset, company, page, page_size, projection, serialize, **metadata):
    """Retain one page while preserving the exact existing Unicode predicate.

    Exact totals still require O(candidates) work, but neither distinct names nor
    an unbounded list of IN parameters are materialized. PostgreSQL deployments
    must retain Django's server-side cursors for bounded driver memory (review
    connection-pool compatibility before disabling them). Other companies use
    their ordinary SQL count/slice and never enter this streamed mirror path.
    """
    start = (page - 1) * page_size
    records, total = [], 0
    for appointment in queryset.iterator(chunk_size=200):
        if not _cita_pertenece_agenda_espejo(appointment, company):
            continue
        if start <= total < start + page_size + 1:
            records.append(appointment)
        total += 1
    has_more = len(records) > page_size
    return {
        "data": {"items": [serialize(record) for record in records[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "has_more": has_more,
                 "next_page": page + 1 if has_more else None, "total": total,
                 "projection": projection, **metadata},
    }


def _wall_time(value):
    return timezone.localtime(value, timezone.get_default_timezone()).replace(tzinfo=None).isoformat(timespec="seconds")


def _appointment(appointment, *, readonly, clinical_details):
    start, end = rango_reagendable_cita(appointment)
    item = {"id": appointment.pk, "patient_name": appointment.display_cliente,
            "starts_at": _wall_time(start), "ends_at": _wall_time(end),
            "status": appointment.estado, "virtual": appointment.virtual}
    if not readonly:
        item.update(paid=appointment.pagada, courtesy=appointment.cortesia)
    if clinical_details:
        configured = appointment.servicio_clinico.color_calendario if appointment.servicio_clinico_id else ""
        service_color = configured if re.fullmatch(r"#[0-9a-fA-F]{6}", configured or "") else _SERVICE_COLORS.get(appointment.agenda_color, "#8796a8")
        item.update(service=appointment.display_servicio, professional=appointment.display_responsable,
                    service_color=service_color,
                    professional_color=_PROFESSIONAL_COLORS.get(appointment.agenda_profesional_color, "#65788a"))
    return item


def _date(value):
    if value is None:
        return timezone.localdate(timezone=timezone.get_default_timezone())
    if type(value) is calendar_date:
        if value == calendar_date.max:
            raise ValueError("La fecha no es válida.")
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("La fecha debe usar el formato YYYY-MM-DD.")
    try:
        selected = calendar_date.fromisoformat(value)
        if selected == calendar_date.max:
            raise ValueError
        return selected
    except ValueError:
        raise ValueError("La fecha no es válida.") from None


def agenda_list(request, company, date=None, q="", period="all", page=1, page_size=25):
    source, readonly, clinical_details = _agenda_scope(request, company)
    q, page, page_size = _parameters(q, page, page_size)
    selected = _date(date)
    if not isinstance(period, str) or period not in {"all", "past", "future"}:
        raise ValueError("El período solicitado no es válido.")
    queryset = _appointments(source)
    q = " ".join(q.split())
    if q:
        for term in q.split():
            queryset = queryset.filter(Q(paciente__isnull=False, paciente__nombre__icontains=term)
                                       | Q(paciente__isnull=True, cliente__nombre__icontains=term))
    else:
        start = timezone.make_aware(datetime.combine(selected, time.min), timezone.get_default_timezone())
        end = start + timedelta(days=1)
        queryset = queryset.filter(fecha_hora__gte=start, fecha_hora__lt=end)
    now = timezone.now()
    if period == "past":
        queryset = queryset.filter(fecha_hora__lt=now)
    elif period == "future":
        queryset = queryset.filter(fecha_hora__gte=now)
    queryset = queryset.order_by(*(("fecha_hora", "pk") if period == "future" or not q else ("-fecha_hora", "-pk")))
    paginate = _mirror_page if _is_servicios_mirror(company, source) else _page
    positional = (queryset, company, page, page_size) if _is_servicios_mirror(company, source) else (queryset, page, page_size)
    return paginate(*positional, "clinical" if clinical_details else "basic",
                 lambda appointment: _appointment(appointment, readonly=readonly, clinical_details=clinical_details),
                 selected_date=selected.isoformat(), timezone=str(timezone.get_default_timezone()),
                 source_company_slug=source.slug, search_scope="all_dates" if q else "date")


def appointment_detail(request, company, pk):
    source, readonly, clinical_details = _agenda_scope(request, company)
    pk = _positive_integer(pk, maximum=2**63 - 1)
    # Resolve a single authorized candidate before applying the same predicate;
    # a detail request never scans another patient's appointments or history.
    appointment = get_object_or_404(_appointments(source), pk=pk)
    if _is_servicios_mirror(company, source) and not _cita_pertenece_agenda_espejo(appointment, company):
        raise Http404("La cita no está disponible.")
    return {"data": _appointment(appointment, readonly=readonly, clinical_details=clinical_details),
            "meta": {"projection": "clinical" if clinical_details else "basic",
                     "timezone": str(timezone.get_default_timezone()), "source_company_slug": source.slug}}
