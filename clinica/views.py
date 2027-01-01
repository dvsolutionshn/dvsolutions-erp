import logging
import re
import tempfile
import unicodedata
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.db.models.functions import ExtractDay, ExtractMonth
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST, require_safe
from weasyprint import HTML

from core.access import gastos_adicionales_habilitados, interfaz_clinica_activa, manuales_pdf_habilitados
from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES,
    PERMISOS_ACCESO_HISTORIAL,
    datos_paciente_limitados,
    historial_paciente_limitado,
    pacientes_solo_tarjetas,
    permiso_historia_por_tipo,
    puede_abrir_expediente_limitado,
    rol_clinico_granular,
    rol_clinico_v2,
    rol_clinico_v3,
)
from core.models import Empresa
from core.phone_prefixes import apply_phone_prefix
from contabilidad.services import asegurar_cuenta_contable_cliente
from facturacion.models import Cliente, Producto

from .autoria import asignar_autoria_clinica, profesional_del_usuario
from .clinical_workflow import clinical_workflow_view
from .workflow_forms import TextoHistoriaClinicaForm
from .forms import (
    AntecedenteAdicionalPacienteForm,
    ANTECEDENTES_FAMILIARES_CHOICES,
    ANTECEDENTES_PERSONALES_CHOICES,
    ALOPECIA_HAMILTON_NORWOOD_GRADOS,
    ALOPECIA_LUDWIG_GRADOS,
    ALERGIAS_GENERALES_CHOICES,
    CONSUMO_RIESGO_CHOICES,
    DECISION_CIRUGIA_CHOICES,
    DROGAS_RECREATIVAS_CHOICES,
    FRECUENCIA_CHOICES,
    MEDICAMENTOS_HABITUALES_CHOICES,
    MEDICAMENTOS_ACTUALES_CHOICES,
    MOTIVO_CATEGORIA_CHOICES,
    PROCEDIMIENTOS_GENERALES_CHOICES,
    RIESGO_TROMBOEMBOLICO_CHOICES,
    PSICOLOGICA_CHOICES,
    PSICOLOGICA_HISTORICA_CHOICES,
    SI_NO_CHOICES,
    CitaClinicaForm,
    DocumentoClinicoPacienteForm,
    ExamenPacienteForm,
    ExpedienteEventoForm,
    EXAMEN_FISICO_CAMPOS,
    FUNCIONES_ORGANICAS_SISTEMAS,
    EvaluacionClinicaIntegralForm,
    HistoriaClinicaEspecialidadForm,
    IncapacidadClinicaForm,
    ManualRecetaForm,
    PacienteForm,
    PacienteFotoEvolucionForm,
    PlanTratamientoPacienteForm,
    PlanConsentimientoPDFForm,
    PreconsultaClinicaPublicaForm,
    ProfesionalSaludForm,
    RecetaMedicaForm,
    productos_disponibles_receta,
    PlantillaRecetaForm,
    ServicioClinicoForm,
    TratamientoPacienteForm,
    TricopigmentacionForm,
)
from .models import (
    AntecedenteAdicionalHistorial,
    AntecedenteAdicionalPaciente,
    CitaClinica,
    ClasificacionAlopecia,
    ConsentimientoClinico,
    DocumentoClinicoPaciente,
    EnvioManualPDF,
    ExamenPaciente,
    ConfiguracionClinica,
    ExpedienteEvento,
    GastoAdicional,
    HistoriaClinicaEspecialidad,
    InvitacionRegistroPaciente,
    ManualReceta,
    MedicamentoPrescrito,
    Paciente,
    PacienteFotoEvolucion,
    PreconsultaClinica,
    ProfesionalSalud,
    RecetaMedica,
    RecetaMedicaDetalle,
    PlantillaReceta,
    PlantillaRecetaDetalle,
    SeguimientoPostOperatorio,
    ServicioClinico,
    TratamientoPaciente,
    asegurar_profesionales_agenda_base,
)
from .busqueda_pacientes import filtro_identidad_paciente, filtro_nombre_paciente
from .services_pacientes import propagar_tipo_documento_paciente
from .historia_completitud import (
    MENSAJE_HISTORIA_COMPLETA, anotar_estados_historia,
    contexto_estado_historia, historia_general_completada,
)
from .tokens import generar_token_preconsulta, hash_token_preconsulta
from .mobile_patients import (
    autorizar_pacientes_app,
    es_pacientes_app,
    notas_historia_app,
    render_pacientes_app,
    respuesta_pacientes_app,
    url_paciente_app,
    volver_paciente_app,
)
from .mobile_recipes import (
    accesos_recetas_paciente_app,
    autorizar_recetas_app,
    es_recetas_app,
    contexto_selector_recetas_app,
    render_recetas_app,
    respuesta_recetas_app,
    volver_receta_app,
)
from .mobile_manuals import (
    autorizar_manuales_app,
    es_manuales_app,
    id_manual_app,
    render_manuales_app,
    respuesta_manuales_app,
    url_manual_app,
    volver_manuales_app,
    whatsapp_manual_app,
)
from .mobile_annexes import (
    autorizar_anexos_app,
    es_anexos_app,
    evolucion_paciente_app,
    puede_descargar_anexos,
    permiso_anexos_app,
    render_anexos_app,
    respuesta_anexos_app,
    respuesta_archivo_anexo_app,
    volver_anexo_app,
)
from .mobile_recipe_templates import autorizar_plantillas_app, es_plantillas_app, render_plantillas_app, volver_plantillas_app
from .mobile_histories import autorizar_historias_app, es_historias_app, render_historia_app, validar_edicion_generica_app, volver_historia_app
from .mobile_antecedents import antecedente_paciente_app, preparar_antecedentes_app, render_antecedentes_app, volver_antecedentes_app
from .mobile_special_histories import (
    autorizar_historia_especial_app, formulario_historia_especial_app,
    preparar_historia_especial_app, render_historia_especial_app,
    url_historia_especial_app, volver_historia_especial_app,
)
from .mobile_controls import (
    autorizar_control_app, render_control_app, url_lectura_expediente_limitado,
    validar_seleccion_control_app, volver_control_app,
)
from .mobile_plans import (
    autorizar_planes_app, es_planes_app, listar_planes_app, paciente_plan_app,
    render_plan_form_app, volver_planes_app,
)
from crm.forms import (
    PacienteRapidoCitaForm,
    ProgramaCamaraHiperbaricaForm,
    ProgramaTerapiaPostQuirurgicaForm,
    SesionCamaraHiperbaricaForm,
    SesionTerapiaPostQuirurgicaForm,
)
from crm.models import (
    ConfiguracionCRM,
    OpcionServicioAgenda,
    ProgramaCamaraHiperbarica,
    ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica,
    SesionTerapiaPostQuirurgica,
)
from crm.services import (
    WhatsAppAPIError,
    enviar_documento_whatsapp,
    enviar_plantilla_preconsulta_whatsapp,
    subir_documento_whatsapp,
)

logger = logging.getLogger(__name__)
MANUAL_PDF_LINK_SALT = "clinica.manual-pdf.descarga"
MANUAL_PDF_LINK_MAX_AGE_DEFAULT = 7 * 24 * 60 * 60


def _puede_historia_tipo(usuario, empresa, tipo, *, crear=False, editar=False):
    rol_v2 = rol_clinico_v2(usuario, empresa)
    if not rol_v2:
        if not rol_clinico_granular(usuario, empresa):
            return usuario.tiene_permiso_erp("puede_expediente_clinico", empresa)
        permisos_especificos = {
            "enfermeria": ("puede_ver_historia_clinica", "puede_escribir_enfermeria"),
            "terapias": ("puede_ver_terapias", "puede_escribir_terapias"),
            "camara_hiperbarica": ("puede_ver_camara_hiperbarica", "puede_escribir_camara_hiperbarica"),
            "terapias_postquirurgicas": ("puede_ver_postquirurgicas", "puede_escribir_postquirurgicas"),
        }
        permisos = permisos_especificos.get(tipo)
        permiso = permisos[1 if crear or editar else 0] if permisos else (
            "puede_editar_historia_clinica" if editar else (
                "puede_crear_historia_clinica" if crear else "puede_ver_historia_clinica"
            )
        )
        return usuario.tiene_permiso_erp(permiso, empresa)
    permiso = permiso_historia_por_tipo(
        tipo,
        crear=crear if rol_clinico_v3(usuario, empresa) else False,
        editar=editar or (crear and not rol_clinico_v3(usuario, empresa)),
    )
    return bool(permiso and usuario.tiene_permiso_erp(permiso, empresa))


def _profesional_predeterminado_usuario(empresa, usuario):
    return profesional_del_usuario(empresa, usuario)


def _textos_seguimiento_visibles(historias, usuario, empresa):
    """Conservar los permisos por sección también en la lectura continua."""
    historias = list(historias)
    if not rol_clinico_v2(usuario, empresa):
        return historias
    antecedentes = usuario.tiene_permiso_erp("puede_ver_antecedentes_clinicos", empresa)
    examen = usuario.tiene_permiso_erp("puede_ver_examen_fisico", empresa)
    diagnosticos = usuario.tiene_permiso_erp("puede_ver_diagnosticos", empresa)
    for historia in historias:
        if historia.tipo == "enfermeria":
            continue
        if not antecedentes:
            historia.antecedentes = historia.historia_enfermedad_actual = ""
        if not examen:
            historia.signos_vitales = historia.examen_fisico = ""
        if not diagnosticos:
            historia.diagnostico = historia.analisis_clinico = ""
    return historias


def _seguimiento_especialidad(paciente, empresa, tipo, usuario, *, excluir=None):
    historias = paciente.historias_especialidad.filter(empresa=empresa, tipo=tipo)
    if excluir:
        historias = historias.exclude(pk=excluir)
    return _textos_seguimiento_visibles(
        historias.select_related("profesional", "creado_por", "actualizado_por")
        .order_by("-fecha_atencion", "-id"), usuario, empresa,
    )


def _guardar_clasificacion_alopecia(historia, form, usuario):
    if historia.tipo != "capilar":
        return None
    datos = form.clasificacion_alopecia_limpia()
    if not datos:
        return None
    existente = ClasificacionAlopecia.objects.filter(
        historia=historia,
        escala=datos["escala"],
        grado=datos["grado"],
    ).first()
    if existente:
        return existente
    return ClasificacionAlopecia.objects.create(
        empresa=historia.empresa,
        paciente=historia.paciente,
        historia=historia,
        escala=datos["escala"],
        grado=datos["grado"],
        fecha=historia.fecha_atencion,
        profesional=historia.profesional,
        creado_por=usuario,
    )


def _actualizar_sexo_paciente_desde_capilar(paciente, form):
    sexo_confirmado = (form.cleaned_data.get("paciente_sexo_confirmado") or "").strip().lower()
    if (
        sexo_confirmado in {"femenino", "masculino"}
        and paciente.sexo_normalizado not in {"femenino", "masculino"}
    ):
        paciente.sexo = sexo_confirmado
        paciente.save(update_fields=["sexo", "fecha_actualizacion"])


@transaction.atomic
def _guardar_historia_formulario(form, empresa, paciente, tipo, usuario):
    """One save orchestration for existing specialty forms and native adapters.

    The original form remains responsible for authorship, structured answers,
    version validation and shared-plan metadata. Lock order matches the existing
    clinical workflow: patient first, then the specialty record on its save.
    """
    Paciente.objects.select_for_update().only("pk").get(pk=paciente.pk, empresa=empresa)
    historia = form.save(commit=False)
    historia.empresa = empresa
    historia.paciente = paciente
    historia.tipo = tipo
    if historia._state.adding:
        historia.creado_por = usuario
    historia.actualizado_por = usuario
    historia.save()
    _guardar_clasificacion_alopecia(historia, form, usuario)
    _actualizar_sexo_paciente_desde_capilar(paciente, form)
    return historia


def _es_dueno_erp(usuario):
    if not getattr(usuario, "is_authenticated", False):
        return False
    email = (getattr(usuario, "email", "") or "").strip().lower()
    username = (getattr(usuario, "username", "") or "").strip().lower()
    nombre = f"{getattr(usuario, 'first_name', '') or ''} {getattr(usuario, 'last_name', '') or ''}".strip().lower()
    return (
        email == "dannyvarela25@gmail.com"
        or username in {"dannyvarela25", "danielvarela", "daniel_varela"}
        or nombre == "daniel varela"
    )


def _puede_controlar_enlaces_pacientes(usuario):
    if not getattr(usuario, "is_authenticated", False):
        return False
    email = (getattr(usuario, "email", "") or "").strip().lower()
    username = (getattr(usuario, "username", "") or "").strip().lower()
    return email == "dannyvarela25@gmail.com" or username in {
        "dannyvarela25@gmail.com",
        "dannyvarela25",
        "danielvarela",
        "daniel_varela",
    }

DOCUMENTOS_CLINICOS_CONFIG = {
    "laboratorio": {
        "titulo": "Trabajos de laboratorio",
        "descripcion": "Resultados, solicitudes y archivos de laboratorio organizados por fecha.",
        "accion": "Subir trabajo de laboratorio",
        "estado": "Biblioteca de laboratorio",
    },
    "radiologico": {
        "titulo": "Estudios radiologicos",
        "descripcion": "Ordenes, ultrasonidos, imagenologia y estudios recibidos del paciente.",
        "accion": "Subir estudio radiologico",
        "estado": "Imagenologia y estudios",
    },
    "documento": {
        "titulo": "Documentos del paciente",
        "descripcion": "Adjuntos generales, referencias, documentos personales y archivos clinicos de soporte.",
        "accion": "Subir documento",
        "estado": "Archivo documental",
    },
    "remision": {
        "titulo": "Remision y contraremision",
        "descripcion": "Control de referencias externas, remisiones recibidas y contrarremisiones emitidas.",
        "accion": "Subir remision",
        "estado": "Referencias externas",
    },
    "detalle_remision": {
        "titulo": "Detalle de remisiones",
        "descripcion": "Seguimiento puntual de remisiones, respuestas, hallazgos y continuidad medica.",
        "accion": "Subir detalle",
        "estado": "Seguimiento de remisiones",
    },
    "incapacidad": {
        "titulo": "Incapacidades",
        "descripcion": "Certificados e incapacidades emitidas con formato imprimible y control por fecha.",
        "accion": "Crear incapacidad",
        "estado": "Certificados medicos",
    },
}


def _sincronizar_agenda_desde_cita_clinica(cita):
    if not cita.paciente_id:
        return None
    from crm.appointment_notifications import procesar_notificacion, programar_notificaciones_cita
    from crm.models import CitaCliente, NotificacionCitaWhatsApp

    estados = {
        "solicitada": "pendiente",
        "confirmada": "confirmada",
        "en_atencion": "pendiente",
        "completada": "realizada",
        "cancelada": "cancelada",
        "no_asistio": "cancelada",
    }
    titulo = cita.servicio.nombre if cita.servicio_id else cita.motivo
    es_recordatorio = bool(getattr(cita, "es_recordatorio_tratamiento", False))
    agenda, _ = CitaCliente.objects.get_or_create(
        empresa=cita.empresa,
        cita_clinica=cita,
        defaults={
            "paciente": cita.paciente,
            "servicio_clinico": cita.servicio,
            "profesional_salud": cita.profesional,
            "titulo": titulo,
            "responsable": cita.profesional.nombre if cita.profesional_id else "",
            "fecha_hora": cita.fecha_hora,
            "duracion_minutos": cita.servicio.duracion_minutos if cita.servicio_id else 60,
            "estado": estados.get(cita.estado, "pendiente"),
            "pagada": cita.pagada,
            "cortesia": cita.cortesia,
            "virtual": cita.virtual,
            "observacion": cita.observaciones or cita.motivo,
            "enviar_confirmacion_whatsapp": not es_recordatorio,
            "recordatorio_semana_whatsapp": True,
            "recordatorio_tres_dias_whatsapp": True,
            "recordatorio_dia_whatsapp": True,
        },
    )
    agenda.paciente = cita.paciente
    agenda.servicio_clinico = cita.servicio
    agenda.profesional_salud = cita.profesional
    agenda.titulo = titulo
    agenda.responsable = cita.profesional.nombre if cita.profesional_id else ""
    agenda.fecha_hora = cita.fecha_hora
    agenda.duracion_minutos = cita.servicio.duracion_minutos if cita.servicio_id else agenda.duracion_minutos or 60
    agenda.estado = estados.get(cita.estado, "pendiente")
    agenda.pagada = cita.pagada
    agenda.cortesia = cita.cortesia
    agenda.virtual = cita.virtual
    agenda.observacion = cita.observaciones or cita.motivo
    agenda.enviar_confirmacion_whatsapp = not es_recordatorio
    agenda.recordatorio_semana_whatsapp = True
    agenda.recordatorio_tres_dias_whatsapp = True
    agenda.recordatorio_dia_whatsapp = True
    agenda.save()

    notificaciones = programar_notificaciones_cita(agenda)
    if not es_recordatorio:
        confirmacion = next(
            (item for item in notificaciones if item.tipo == NotificacionCitaWhatsApp.TIPO_CONFIRMACION),
            None,
        )
        if confirmacion and confirmacion.estado != "enviado":
            procesar_notificacion(confirmacion.id)
    return agenda


def _empresa_desde_slug(empresa_slug):
    return get_object_or_404(Empresa, slug=empresa_slug, activa=True)


def _configuracion_clinica(empresa):
    return ConfiguracionClinica.objects.get_or_create(empresa=empresa)[0]


def _requiere_interfaz_clinica(empresa):
    if not interfaz_clinica_activa(empresa):
        raise Http404("Los formularios clinicos no estan habilitados para esta empresa.")


def _recetas_avanzadas_activas(empresa):
    return interfaz_clinica_activa(empresa)


def _puede_administrar_manuales_receta(user, empresa):
    granular = bool(rol_clinico_granular(user, empresa))
    return bool(
        getattr(user, "is_authenticated", False)
        and user.puede_acceder_empresa(empresa)
        and user.tiene_permiso_erp(
            "puede_administrar_manuales_pdf" if granular else "puede_configuracion_clinica",
            empresa,
        )
    )


def _puede_consultar_manual_receta(user, empresa):
    granular = bool(rol_clinico_granular(user, empresa))
    return bool(
        getattr(user, "is_authenticated", False)
        and user.puede_acceder_empresa(empresa)
        and ((
            user.tiene_permiso_erp("puede_ver_manuales_pdf", empresa)
            or user.tiene_permiso_erp("puede_administrar_manuales_pdf", empresa)
        ) if granular else (
            user.tiene_permiso_erp("puede_configuracion_clinica", empresa)
            or user.tiene_permiso_erp("puede_pacientes", empresa)
            or user.tiene_permiso_erp("puede_expediente_clinico", empresa)
        ))
    )


def _puede_enviar_manuales_receta(user, empresa):
    granular = bool(rol_clinico_granular(user, empresa))
    return bool(
        getattr(user, "is_authenticated", False)
        and user.puede_acceder_empresa(empresa)
        and user.tiene_permiso_erp(
            "puede_enviar_manuales_pdf" if granular else "puede_expediente_clinico",
            empresa,
        )
    )


def _permisos_manuales_app(request, empresa):
    return {
        "can_view": _puede_consultar_manual_receta(request.user, empresa),
        "can_send": _puede_enviar_manuales_receta(request.user, empresa),
        "can_admin": _puede_administrar_manuales_receta(request.user, empresa),
    }


def _accesos_manuales_paciente_app(request, empresa, paciente):
    habilitado = manuales_pdf_habilitados(empresa) and empresa.tiene_modulo_activo("clinica_medica")
    return {
        "can_send_manuals": habilitado and _puede_enviar_manuales_receta(request.user, empresa),
        "app_patient_manual_send_url": url_manual_app("clinica_manuales_pdf_app_enviar", empresa, paciente_id=paciente.pk),
    }


def _ip_cliente(request):
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    return forwarded or request.META.get("REMOTE_ADDR") or None


def _registrar_apertura_invitacion(invitacion):
    ahora = timezone.now()
    campos = ["fecha_ultima_actividad", "cantidad_aperturas", "paso_maximo"]
    invitacion.fecha_ultima_actividad = ahora
    invitacion.cantidad_aperturas = (invitacion.cantidad_aperturas or 0) + 1
    invitacion.paso_maximo = max(invitacion.paso_maximo or 0, 1)
    if not invitacion.fecha_primera_apertura:
        invitacion.fecha_primera_apertura = ahora
        campos.append("fecha_primera_apertura")
    invitacion.save(update_fields=campos)


def _marcar_intento_invitacion(invitacion, resultado):
    ahora = timezone.now()
    InvitacionRegistroPaciente.objects.filter(pk=invitacion.pk).update(
        intentos_envio=F("intentos_envio") + 1,
        fecha_ultimo_intento=ahora,
        fecha_ultima_actividad=ahora,
        ultimo_resultado=resultado,
    )


def _estado_control_invitacion(invitacion, ahora):
    if invitacion.fecha_completada or invitacion.ultimo_resultado == "completado":
        return "completado", "Completado", "El expediente fue creado correctamente."
    if invitacion.estado == "revocada":
        return "revocado", "Revocado", "El enlace fue desactivado."
    if invitacion.fecha_expiracion <= ahora:
        return "vencido", "Vencido", "El plazo terminó sin completar el registro."
    if invitacion.ultimo_resultado == "error_tecnico":
        return "error_tecnico", "Error técnico", "El sistema detectó un fallo durante el último envío."
    if invitacion.ultimo_resultado == "validacion":
        return "validacion", "Faltan datos", "La persona intentó enviarlo, pero quedaron campos obligatorios."
    if (invitacion.paso_maximo or 0) > 1:
        return "en_progreso", "En progreso", f"La persona llegó hasta el paso {invitacion.paso_maximo} de 3."
    if invitacion.fecha_primera_apertura:
        return "abierto", "Abierto", "El enlace fue abierto, pero todavía no avanzó al siguiente paso."
    return "generado", "No abierto", "El enlace fue generado, pero todavía no registra ninguna apertura."


def _etiquetas_seleccion(valores, choices):
    etiquetas = dict(choices)
    if isinstance(valores, str):
        valores = [valores]
    return [etiquetas.get(valor, valor) for valor in (valores or [])]


def _resumen_preconsulta(preconsulta):
    from .preconsulta_lectura_negativas import respuestas_para_lectura, valor_modelo_para_lectura

    general = {}
    if isinstance(preconsulta.datos_generales, dict):
        general = preconsulta.datos_generales.get("formulario_general", {}) or {}
    general = respuestas_para_lectura(preconsulta, general)
    return {
        "antecedentes_personales": _etiquetas_seleccion(
            preconsulta.antecedentes_personales,
            ANTECEDENTES_PERSONALES_CHOICES,
        ),
        "medicamentos": _etiquetas_seleccion(
            preconsulta.medicamentos_habituales,
            MEDICAMENTOS_HABITUALES_CHOICES,
        ),
        "antecedentes_familiares": _etiquetas_seleccion(
            valor_modelo_para_lectura(preconsulta, "antecedentes_familiares", preconsulta.antecedentes_familiares),
            ANTECEDENTES_FAMILIARES_CHOICES,
        ),
        "general": general,
        "procedimientos": _etiquetas_seleccion(general.get("procedimientos_interes"), PROCEDIMIENTOS_GENERALES_CHOICES),
        "alergias_generales": _etiquetas_seleccion(general.get("alergias_seleccion"), ALERGIAS_GENERALES_CHOICES),
        "medicamentos_actuales": _etiquetas_seleccion(general.get("medicamentos_actuales_seleccion"), MEDICAMENTOS_ACTUALES_CHOICES),
        "riesgo_tromboembolico": _etiquetas_seleccion(general.get("riesgo_tromboembolico"), RIESGO_TROMBOEMBOLICO_CHOICES),
        "decision_cirugia": _etiquetas_seleccion(general.get("decision_cirugia"), DECISION_CIRUGIA_CHOICES),
        "tabaco_frecuencia": _etiquetas_seleccion(general.get("tabaco_frecuencia"), FRECUENCIA_CHOICES),
        "alcohol_frecuencia": _etiquetas_seleccion(general.get("alcohol_frecuencia"), FRECUENCIA_CHOICES),
        "drogas_recreativas": _etiquetas_seleccion(general.get("drogas_recreativas"), SI_NO_CHOICES),
        "consumo_riesgo": _etiquetas_seleccion(general.get("consumo_riesgo"), CONSUMO_RIESGO_CHOICES),
        "gine_embarazada": _etiquetas_seleccion(general.get("gine_embarazada"), SI_NO_CHOICES),
        "gine_lactancia": _etiquetas_seleccion(general.get("gine_lactancia"), SI_NO_CHOICES),
        "gine_mamografia": _etiquetas_seleccion(general.get("gine_mamografia"), SI_NO_CHOICES),
        "quirurgicos_operado": _etiquetas_seleccion(general.get("quirurgicos_operado"), SI_NO_CHOICES),
        "expectativas_realistas": _etiquetas_seleccion(general.get("expectativas_realistas"), SI_NO_CHOICES),
        "busca_perfeccion": _etiquetas_seleccion(general.get("busca_perfeccion"), SI_NO_CHOICES),
        "multiples_cirugias_insatisfaccion": _etiquetas_seleccion(general.get("multiples_cirugias_insatisfaccion"), SI_NO_CHOICES),
        "evaluacion_psicologica": _etiquetas_seleccion(general.get("evaluacion_psicologica"), PSICOLOGICA_HISTORICA_CHOICES),
    }


def _valor_preconsulta(general, campo, choices=None):
    valor = general.get(campo)
    if valor in (None, "", []):
        return ""
    if choices:
        if not isinstance(valor, (list, tuple)):
            valor = [valor]
        return _etiquetas_seleccion(valor, choices)
    return valor


def _campo_lectura_preconsulta(general, etiqueta, campo, choices=None, tipo="texto"):
    valor = _valor_preconsulta(general, campo, choices)
    if valor in (None, "", []):
        return None
    return {"label": etiqueta, "value": valor, "type": tipo}


def _secciones_preconsulta(preconsulta, *, incluir_datos_generales=True):
    from .preconsulta_respuestas import completar_secciones_preconsulta
    from .preconsulta_lectura_negativas import respuestas_para_lectura, valor_modelo_para_lectura
    from .preconsulta_mejoras_pdf import CONDICIONES_DIAGNOSTICADAS_CHOICES

    general = {}
    if isinstance(preconsulta.datos_generales, dict):
        general = preconsulta.datos_generales.get("formulario_general", {}) or {}
    general = respuestas_para_lectura(preconsulta, general)
    secciones = [
        {
            "titulo": "1. Motivo y procedimientos de interés",
            "descripcion": "Áreas seleccionadas y procedimientos que motivan la consulta.",
            "campos": [
                _campo_lectura_preconsulta(general, "Motivo principal", "motivo_categoria", MOTIVO_CATEGORIA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Procedimientos seleccionados", "procedimientos_interes", PROCEDIMIENTOS_GENERALES_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Otros procedimientos", "procedimientos_interes_otros"),
                _campo_lectura_preconsulta(general, "Qué le gustaría mejorar", "historia_mejorar"),
                _campo_lectura_preconsulta(general, "Tiempo con esta preocupación", "historia_tiempo_preocupacion"),
                _campo_lectura_preconsulta(general, "Tratamientos previos", "historia_tratamientos_previos"),
                _campo_lectura_preconsulta(general, "Expectativas", "historia_expectativas"),
            ],
        },
        {
            "titulo": "2. Funciones orgánicas",
            "descripcion": "Estado reportado para cada función orgánica.",
            "campos": [
                _campo_lectura_preconsulta(general, "Apetito", "funcion_apetito", PreconsultaClinicaPublicaForm.FUNCION_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Sueño", "funcion_sueno", PreconsultaClinicaPublicaForm.FUNCION_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Sed", "funcion_sed", PreconsultaClinicaPublicaForm.FUNCION_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Micción", "funcion_miccion", PreconsultaClinicaPublicaForm.FUNCION_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Evacuaciones", "funcion_evacuaciones", PreconsultaClinicaPublicaForm.FUNCION_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Tiene alguna otra alteración", "funciones_otras_alteraciones", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle histórico de funciones", "funciones_detalle_historico"),
            ],
        },
        {
            "titulo": "3. Antecedentes, alergias y medicamentos",
            "descripcion": "Condiciones, alergias y tratamientos reportados.",
            "campos": [
                _campo_lectura_preconsulta(general, "Condiciones diagnosticadas", "diagnostico_medico", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Condiciones médicas seleccionadas", "condiciones_diagnosticadas", CONDICIONES_DIAGNOSTICADAS_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle de condiciones diagnosticadas", "diagnostico_medico_detalle"),
                _campo_lectura_preconsulta(general, "Detalle histórico de condiciones diagnosticadas", "diagnostico_medico_detalle_historico"),
                _campo_lectura_preconsulta(general, "Tiene alergias", "alergias_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle de alergias", "alergias_detalle"),
                _campo_lectura_preconsulta(general, "Alergias a medicamentos", "alergias_farmacos_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle de alergias a medicamentos", "alergias_farmacos_detalle"),
                _campo_lectura_preconsulta(general, "Alergias a alimentos", "alergias_alimentos_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle de alergias a alimentos", "alergias_alimentos_detalle"),
                _campo_lectura_preconsulta(general, "Usa medicamentos habitualmente", "medicamentos_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle de medicamentos habituales", "medicamentos_detalle"),
                _campo_lectura_preconsulta(general, "Alergias y medicamentos (respuesta histórica)", "alergias_medicamentos", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle combinado histórico", "alergias_medicamentos_detalle"),
                _campo_lectura_preconsulta(general, "Detalle histórico de alergias", "alergias_detalle_historico"),
                _campo_lectura_preconsulta(general, "Detalle histórico de medicamentos", "medicamentos_detalle_historico"),
                {"label": "Antecedentes personales", "value": _etiquetas_seleccion(preconsulta.antecedentes_personales, ANTECEDENTES_PERSONALES_CHOICES), "type": "chips"},
                _campo_lectura_preconsulta(general, "Detalle de antecedentes", "antecedentes_personales_detalle"),
                {"label": "Alergias marcadas", "value": _valor_preconsulta(general, "alergias_seleccion", ALERGIAS_GENERALES_CHOICES), "type": "chips"},
                _campo_lectura_preconsulta(general, "Detalle de alergias", "alergias_otras"),
                _campo_lectura_preconsulta(general, "Alergias declaradas", "alergias"),
                {"label": "Medicamentos habituales", "value": _etiquetas_seleccion(preconsulta.medicamentos_habituales, MEDICAMENTOS_HABITUALES_CHOICES), "type": "chips"},
                _campo_lectura_preconsulta(general, "Detalle medicamentos habituales", "medicamentos_habituales_detalle"),
                {"label": "Medicamentos actuales", "value": _valor_preconsulta(general, "medicamentos_actuales_seleccion", MEDICAMENTOS_ACTUALES_CHOICES), "type": "chips"},
                _campo_lectura_preconsulta(general, "Detalle medicamentos actuales", "medicamentos_actuales_otros"),
                _campo_lectura_preconsulta(general, "Antecedentes infecciosos", "antecedentes_infecciosos"),
                _campo_lectura_preconsulta(general, "Tiene antecedentes infecciosos", "antecedentes_infecciosos_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Antecedentes infecciosos históricos", "antecedentes_infecciosos_historico"),
                {"label": "Antecedentes infecciosos", "value": preconsulta.antecedentes_infecciosos, "type": "texto"},
                _campo_lectura_preconsulta(general, "Hospitalizaciones o cirugías previas", "antecedentes_hospitalarios_detalle"),
            ],
        },
        {
            "titulo": "4. Hábitos y estilo de vida",
            "descripcion": "Datos no patológicos y riesgos de consumo.",
            "campos": [
                _campo_lectura_preconsulta(general, "Operado anteriormente", "quirurgicos_operado", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle quirúrgico", "quirurgicos_detalle"),
                _campo_lectura_preconsulta(general, "Tabaco", "tabaco_frecuencia", FRECUENCIA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Alcohol", "alcohol_frecuencia", FRECUENCIA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Drogas recreativas", "drogas_recreativas", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Tipo de drogas", "drogas_recreativas_tipos", DROGAS_RECREATIVAS_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle consumo", "drogas_recreativas_detalle"),
                _campo_lectura_preconsulta(general, "Hábitos de riesgo históricos", "consumo_riesgo_historico", CONSUMO_RIESGO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle histórico de consumo", "consumo_riesgo_detalle_historico"),
                _campo_lectura_preconsulta(general, "Hábitos de riesgo", "consumo_riesgo", [*CONSUMO_RIESGO_CHOICES, *SI_NO_CHOICES], "chips"),
                _campo_lectura_preconsulta(general, "Detalle hábitos", "consumo_riesgo_detalle"),
                _campo_lectura_preconsulta(general, "Dieta histórica", "dieta_historico"),
                _campo_lectura_preconsulta(general, "Ejercicio histórico", "ejercicio_historico"),
                _campo_lectura_preconsulta(general, "Dieta", "dieta"),
                _campo_lectura_preconsulta(general, "Ejercicio", "ejercicio"),
            ],
        },
        {
            "titulo": "5. Familiares, ginecología y riesgos",
            "descripcion": "Antecedentes familiares y datos ginecológicos cuando aplican.",
            "campos": [
                {"label": "Antecedentes familiares", "value": _etiquetas_seleccion(valor_modelo_para_lectura(preconsulta, "antecedentes_familiares", preconsulta.antecedentes_familiares), ANTECEDENTES_FAMILIARES_CHOICES), "type": "chips"},
                _campo_lectura_preconsulta(general, "Detalle familiares", "antecedentes_familiares_detalle"),
                _campo_lectura_preconsulta(general, "Detalle histórico de familiares", "antecedentes_familiares_detalle_historico"),
                _campo_lectura_preconsulta(general, "Riesgo tromboembólico", "riesgo_tromboembolico", [*RIESGO_TROMBOEMBOLICO_CHOICES, ("otros", "Otros")], "chips"),
                _campo_lectura_preconsulta(general, "Detalle riesgo", "riesgo_tromboembolico_otros"),
                _campo_lectura_preconsulta(general, "Detalle histórico de riesgo", "riesgo_tromboembolico_otros_historico"),
                _campo_lectura_preconsulta(general, "Menarca", "gine_menarca"),
                _campo_lectura_preconsulta(general, "Gestas (respuesta histórica)" if general.get("gine_gestas_respuesta") else "Gestas", "gine_gestas"),
                _campo_lectura_preconsulta(general, "Ha tenido embarazos", "gine_gestas_respuesta", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Partos", "gine_partos"),
                _campo_lectura_preconsulta(general, "Cesáreas", "gine_cesareas"),
                _campo_lectura_preconsulta(general, "Abortos", "gine_abortos"),
                _campo_lectura_preconsulta(general, "Partos (respuesta histórica)", "gine_partos_historico"),
                _campo_lectura_preconsulta(general, "Cesáreas (respuesta histórica)", "gine_cesareas_historico"),
                _campo_lectura_preconsulta(general, "Abortos (respuesta histórica)", "gine_abortos_historico"),
                _campo_lectura_preconsulta(general, "Última menstruación", "gine_ultima_menstruacion"),
                _campo_lectura_preconsulta(general, "Embarazada", "gine_embarazada", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Lactancia", "gine_lactancia", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Mamografía / ultrasonido", "gine_mamografia", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Fecha mamografía / ultrasonido", "gine_mamografia_fecha"),
            ],
        },
        {
            "titulo": "6. Evaluación psicológica y consentimiento",
            "descripcion": "Expectativas y elementos emocionales declarados.",
            "campos": [
                _campo_lectura_preconsulta(general, "Evaluación psicológica", "evaluacion_psicologica", PSICOLOGICA_HISTORICA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle emocional", "evaluacion_psicologica_detalle"),
                _campo_lectura_preconsulta(general, "Evaluación psicológica histórica", "evaluacion_psicologica_historica", PSICOLOGICA_HISTORICA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Detalle emocional histórico", "evaluacion_psicologica_detalle_historico"),
                _campo_lectura_preconsulta(general, "Quién tomó la decisión de operarse", "decision_cirugia", DECISION_CIRUGIA_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Otra decisión", "decision_cirugia_otros"),
                _campo_lectura_preconsulta(general, "Expectativas realistas", "expectativas_realistas", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Busca perfección absoluta", "busca_perfeccion", SI_NO_CHOICES, "chips"),
                _campo_lectura_preconsulta(general, "Múltiples cirugías por insatisfacción", "multiples_cirugias_insatisfaccion", SI_NO_CHOICES, "chips"),
            ],
        },
    ]
    secciones = completar_secciones_preconsulta(preconsulta, secciones)
    if not incluir_datos_generales:
        secciones = [seccion for seccion in secciones if seccion.get("clave") != "datos_generales"]
    etiquetas_modelo = {
        "Dieta": "dieta", "Ejercicio": "ejercicio",
        "Hospitalizaciones, accidentes, fracturas o cirugías previas": "antecedentes_hospitalarios",
    }
    for seccion in secciones:
        resueltas = []
        for campo in seccion["campos"]:
            nombre = etiquetas_modelo.get(campo.get("label")) if campo else None
            valor = getattr(preconsulta, nombre, None) if nombre else None
            negativa = valor_modelo_para_lectura(preconsulta, nombre, valor) if nombre else valor
            if negativa != valor:
                campo = {**campo, "value": [negativa] if campo["type"] == "chips" else negativa}
                if any(previo and previo.get("label") == campo["label"]
                       and previo.get("value") in (negativa, [negativa]) for previo in resueltas):
                    continue
            resueltas.append(campo)
        seccion["campos"] = [
            campo for campo in resueltas
            if campo and campo.get("value") not in (None, "", [])
        ]
    return [seccion for seccion in secciones if seccion["campos"]]


def _secciones_preconsulta_usuario(preconsulta, usuario, empresa):
    cita = getattr(preconsulta, "cita", None)
    if cita and (cita.empresa_id != empresa.pk or cita.paciente_id != preconsulta.paciente_id):
        raise PermissionDenied("La cita del formulario pertenece a otro paciente o empresa.")
    secciones = _secciones_preconsulta(
        preconsulta, incluir_datos_generales=not datos_paciente_limitados(usuario, empresa),
    )
    if not rol_clinico_v2(usuario, empresa):
        return secciones
    permitidas = set()
    if usuario.tiene_permiso_erp("puede_ver_historia_clinica", empresa):
        permitidas.add("motivo_consulta")
    if usuario.tiene_permiso_erp("puede_ver_antecedentes_clinicos", empresa):
        permitidas.update({"antecedentes", "habitos", "familiares", "consentimiento"})
    if _puede_historia_tipo(usuario, empresa, "evaluacion_integral"):
        permitidas.add("funciones_organicas")
    if usuario.tiene_permiso_erp("puede_ver_examen_fisico", empresa):
        permitidas.add("examen_fisico")
    if not datos_paciente_limitados(usuario, empresa):
        permitidas.add("datos_generales")
    return [seccion for seccion in secciones if seccion.get("clave") in permitidas]


def _actualizar_paciente_desde_preconsulta(paciente, form):
    campos_directos = [
        "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
        "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "direccion",
        "lugar_nacimiento", "ocupacion", "contacto_emergencia", "telefono_emergencia",
    ]
    for campo in campos_directos:
        setattr(paciente, campo, form.cleaned_data.get(campo))
    paciente.telefono = form.cleaned_data.get("telefono")
    paciente.whatsapp = form.cleaned_data.get("telefono")
    paciente.prefijo_telefono = form.cleaned_data.get("telefono_codigo_area") or paciente.prefijo_telefono or "504"
    diagnostico_medico = form.cleaned_data.get("diagnostico_medico")
    if diagnostico_medico:
        paciente.antecedentes_medicos = (
            (form.cleaned_data.get("diagnostico_medico_detalle") or "").strip()
            if diagnostico_medico == "si" else ""
        )
    alergias_respuesta = form.cleaned_data.get("alergias_respuesta")
    if alergias_respuesta:
        tiene_alergias = alergias_respuesta == "si"
        paciente.alergias = (
            (form.cleaned_data.get("alergias_detalle") or "").strip()
            if tiene_alergias else ""
        )
        paciente.es_alergico = tiene_alergias
    medicamentos_respuesta = form.cleaned_data.get("medicamentos_respuesta")
    if medicamentos_respuesta:
        paciente.medicamentos_actuales = (
            (form.cleaned_data.get("medicamentos_detalle") or "").strip()
            if medicamentos_respuesta == "si" else ""
        )
    paciente.save()
    _sincronizar_cliente_facturacion_paciente(paciente)


def _actualizar_paciente_basico_desde_preconsulta(paciente, form, *, identidad_anterior=None):
    campos_directos = [
        "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
        "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "direccion",
        "lugar_nacimiento", "ocupacion", "contacto_emergencia", "telefono_emergencia",
    ]
    for campo in campos_directos:
        setattr(paciente, campo, form.cleaned_data.get(campo))
    paciente.telefono = form.cleaned_data.get("telefono")
    paciente.whatsapp = form.cleaned_data.get("telefono")
    paciente.prefijo_telefono = form.cleaned_data.get("telefono_codigo_area") or paciente.prefijo_telefono or "504"
    paciente.save()
    _sincronizar_cliente_facturacion_paciente(
        paciente,
        identidad_anterior=identidad_anterior,
    )


def _crear_paciente_desde_formulario_general(
    form,
    empresa,
    usuario=None,
    ip_cliente="",
    fecha_expiracion=None,
    descripcion_foto="Fotografia registrada durante el formulario general del paciente.",
):
    paciente = Paciente(
        empresa=empresa,
        expediente_codigo=_proximo_codigo_expediente(empresa),
        primer_nombre=form.cleaned_data.get("primer_nombre"),
        segundo_nombre=form.cleaned_data.get("segundo_nombre"),
        primer_apellido=form.cleaned_data.get("primer_apellido"),
        segundo_apellido=form.cleaned_data.get("segundo_apellido"),
        tipo_id=form.cleaned_data.get("tipo_id") or "cc",
        identidad=form.cleaned_data.get("identidad"),
        fecha_nacimiento=form.cleaned_data.get("fecha_nacimiento"),
        sexo=form.cleaned_data.get("sexo") or "no_indicado",
        estado_civil=form.cleaned_data.get("estado_civil") or "no_indicado",
        correo=form.cleaned_data.get("correo") or "",
        telefono=form.cleaned_data.get("telefono") or "",
        whatsapp=form.cleaned_data.get("telefono") or "",
        prefijo_telefono=form.cleaned_data.get("telefono_codigo_area") or "504",
        direccion=form.cleaned_data.get("direccion") or "",
        lugar_nacimiento=form.cleaned_data.get("lugar_nacimiento") or "",
        ocupacion=form.cleaned_data.get("ocupacion") or "",
        contacto_emergencia=form.cleaned_data.get("contacto_emergencia") or "",
        telefono_emergencia=form.cleaned_data.get("telefono_emergencia") or "",
        foto_perfil=form.cleaned_data.get("foto_perfil"),
        creado_por=usuario,
    )
    paciente.save()

    _token_raw, preconsulta_token_hash, preconsulta_token_preview = generar_token_preconsulta()
    preconsulta = form.save(commit=False)
    preconsulta.empresa = empresa
    preconsulta.paciente = paciente
    preconsulta.tipo = "general"
    preconsulta.token_hash = preconsulta_token_hash
    preconsulta.token_preview = preconsulta_token_preview
    preconsulta.fecha_expiracion = fecha_expiracion or (timezone.now() + timezone.timedelta(days=7))
    preconsulta.datos_generales = form.datos_generales_limpios()
    preconsulta.estado = "completada"
    preconsulta.fecha_completada = timezone.now()
    preconsulta.ip_completada = ip_cliente or ""
    preconsulta.creada_por = usuario
    preconsulta.save()

    _actualizar_paciente_desde_preconsulta(paciente, form)

    if paciente.foto_perfil:
        PacienteFotoEvolucion.objects.create(
            empresa=empresa,
            paciente=paciente,
            imagen=paciente.foto_perfil,
            tipo="ingreso",
            titulo="Foto de ingreso",
            descripcion=descripcion_foto,
            creado_por=usuario,
        )
    return paciente, preconsulta


def _proximo_codigo_expediente(empresa):
    prefijo = "MIA" if "mia" in (empresa.slug or "").lower() or "mia" in (empresa.nombre or "").lower() else "EXP"
    patron = re.compile(rf"^{re.escape(prefijo)}-(\d+)$", re.IGNORECASE)
    mayor = 0
    codigos = Paciente.objects.filter(
        empresa=empresa,
        expediente_codigo__istartswith=f"{prefijo}-",
    ).values_list("expediente_codigo", flat=True)
    for codigo in codigos:
        coincidencia = patron.match(codigo or "")
        if coincidencia:
            mayor = max(mayor, int(coincidencia.group(1)))
    siguiente = mayor + 1
    while Paciente.objects.filter(empresa=empresa, expediente_codigo=f"{prefijo}-{siguiente:05d}").exists():
        siguiente += 1
    return f"{prefijo}-{siguiente:05d}"


@transaction.atomic
@propagar_tipo_documento_paciente
def _sincronizar_cliente_facturacion_paciente(paciente, *, identidad_anterior=None):
    cliente = paciente.cliente if paciente.cliente_id and paciente.cliente.empresa_id == paciente.empresa_id else None
    identidad = (paciente.identidad or "").strip()
    identidad_anterior = (identidad_anterior or "").strip()

    # Los expedientes eliminados se conservan como inactivos por auditoria,
    # pero no deben reservar para siempre una identidad corregida. Cuando el
    # perfil comercial asociado tambien esta inactivo, liberamos el documento
    # en todas sus copias compartidas antes de asignarlo al paciente vigente.
    perfiles_inactivos = set()
    if identidad:
        titulares_inactivos = Paciente.objects.filter(
            empresa=paciente.empresa,
            identidad__iexact=identidad,
            activo=False,
        ).exclude(pk=paciente.pk).filter(
            Q(cliente__isnull=True) | Q(cliente__activo=False)
        )
        perfiles_inactivos.update(
            titulares_inactivos.values_list("cliente__perfil_compartido_id", flat=True)
        )
        titulares_inactivos.update(identidad=None)
    perfiles_inactivos.discard(None)
    if perfiles_inactivos:
        Paciente.objects.filter(
            cliente__perfil_compartido_id__in=perfiles_inactivos,
            identidad__iexact=identidad,
            activo=False,
        ).update(identidad=None)
        Cliente.objects.filter(
            perfil_compartido_id__in=perfiles_inactivos,
            rtn__iexact=identidad,
            activo=False,
        ).update(rtn=None)

    if not cliente and identidad_anterior and identidad_anterior.casefold() != identidad.casefold():
        cliente = Cliente.objects.filter(
            empresa=paciente.empresa,
            rtn__iexact=identidad_anterior,
        ).first()
    if not cliente and identidad:
        cliente = Cliente.objects.filter(empresa=paciente.empresa, rtn__iexact=identidad).first()
    if not cliente and paciente.nombre:
        cliente = Cliente.objects.filter(empresa=paciente.empresa, nombre__iexact=paciente.nombre.strip()).first()

    datos = {
        "nombre": paciente.nombre or "Paciente sin nombre",
        "rtn": identidad,
        "telefono": paciente.telefono or paciente.whatsapp or paciente.celular_2 or "",
        "telefono_whatsapp": paciente.whatsapp or paciente.telefono or "",
        "correo": paciente.correo or "",
        "fecha_nacimiento": paciente.fecha_nacimiento,
        "acepta_promociones": paciente.acepta_promociones,
        "direccion": paciente.direccion or "",
        "ciudad": paciente.municipio or paciente.departamento or "",
        "canal_preferido": "correo" if paciente.recibir_email and paciente.correo else "whatsapp",
        "activo": paciente.activo,
    }
    if cliente:
        cambios = []
        for campo, valor in datos.items():
            if campo == "rtn" and valor:
                existe = Cliente.objects.filter(
                    empresa=paciente.empresa,
                    rtn__iexact=valor,
                ).exclude(pk=cliente.pk).exists()
                if existe:
                    continue
            if campo == "nombre" and valor:
                existe = Cliente.objects.filter(
                    empresa=paciente.empresa,
                    nombre__iexact=valor,
                ).exclude(pk=cliente.pk).exists()
                if existe:
                    continue
            if getattr(cliente, campo) != valor:
                setattr(cliente, campo, valor)
                cambios.append(campo)
        if cambios:
            cliente.save(update_fields=cambios)
    else:
        cliente = Cliente.objects.create(empresa=paciente.empresa, **datos)

    if paciente.cliente_id != cliente.id:
        paciente.cliente = cliente
        paciente.save(update_fields=["cliente"])
    asegurar_cuenta_contable_cliente(cliente)
    return cliente


@login_required
def clinica_dashboard(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    granular = bool(rol_clinico_granular(request.user, empresa))
    permiso = lambda nuevo, legado: request.user.tiene_permiso_erp(nuevo if granular else legado, empresa)
    puede_calendario = permiso("puede_ver_calendario", "puede_citas")
    puede_planes = permiso("puede_ver_planes_tratamiento", "puede_tratamientos_clinicos")
    puede_historia = permiso("puede_ver_historia_clinica", "puede_expediente_clinico")
    hoy = timezone.localdate()
    inicio_mes = hoy.replace(day=1)
    citas_hoy = CitaClinica.objects.filter(empresa=empresa, fecha_hora__date=hoy)
    citas_mes = CitaClinica.objects.filter(empresa=empresa, fecha_hora__date__gte=inicio_mes)
    pacientes = Paciente.objects.filter(empresa=empresa)
    tratamientos_activos = TratamientoPaciente.objects.filter(empresa=empresa, estado__in=["planificado", "en_proceso"]) if puede_planes else TratamientoPaciente.objects.none()
    seguimientos_pendientes = SeguimientoPostOperatorio.objects.filter(
        empresa=empresa,
        estado__in=["pendiente", "requiere_revision"],
        fecha_programada__gte=hoy,
    ) if puede_historia else SeguimientoPostOperatorio.objects.none()
    ultimos_eventos = ExpedienteEvento.objects.filter(empresa=empresa).select_related("paciente", "profesional")[:8] if puede_historia else []
    proximas_citas = (
        CitaClinica.objects.filter(empresa=empresa, fecha_hora__date__gte=hoy)
        .select_related("paciente", "profesional", "servicio")
        .order_by("fecha_hora")[:8]
    ) if puede_calendario else []
    embudo_citas = (
        citas_mes
        .values("estado")
        .annotate(total=Count("id"))
        .order_by("estado")
    )
    agenda_estado = {
        "solicitadas": citas_mes.filter(estado="solicitada").count(),
        "confirmadas": citas_mes.filter(estado="confirmada").count(),
        "en_atencion": citas_hoy.filter(estado="en_atencion").count(),
        "completadas": citas_mes.filter(estado="completada").count(),
    }
    automatizaciones = [
        {
            "titulo": "Preconsulta inteligente",
            "estado": "Activa",
            "detalle": "Nuevo paciente, ficha base, cita y expediente en una sola secuencia.",
        },
        {
            "titulo": "Confirmacion de agenda",
            "estado": "Pendiente" if agenda_estado["solicitadas"] else "Lista",
            "detalle": f"{agenda_estado['solicitadas']} cita(s) del mes esperando confirmacion.",
        },
        {
            "titulo": "Seguimiento postoperatorio",
            "estado": "Pendiente" if seguimientos_pendientes.exists() else "Listo",
            "detalle": f"{seguimientos_pendientes.count()} control(es) proximos o con revision requerida.",
        },
    ]
    return render(
        request,
        "clinica/dashboard.html",
        {
            "empresa": empresa,
            "config": _configuracion_clinica(empresa),
            "resumen": {
                "pacientes": pacientes.filter(activo=True).count(),
                "citas_hoy": citas_hoy.count(),
                "tratamientos_activos": tratamientos_activos.count(),
                "eventos_mes": ExpedienteEvento.objects.filter(empresa=empresa, fecha__date__gte=inicio_mes).count() if puede_historia else 0,
                "seguimientos_pendientes": seguimientos_pendientes.count(),
            },
            "proximas_citas": proximas_citas,
            "ultimos_eventos": ultimos_eventos,
            "embudo_citas": embudo_citas,
            "agenda_estado": agenda_estado,
            "automatizaciones": automatizaciones,
        },
    )


@login_required
def configuracion_producto_clinico(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    _requiere_interfaz_clinica(empresa)
    from .mobile_configuration import autorizar_configuracion_app, es_configuracion_app, render_configuracion_hub_app

    if es_configuracion_app(request, empresa):
        autorizar_configuracion_app(request, empresa)
        return render_configuracion_hub_app(request, empresa)
    return render(
        request,
        "clinica/configuracion.html",
        {
            "empresa": empresa,
            "recetas_avanzadas": _recetas_avanzadas_activas(empresa),
        },
    )


@login_required
def pacientes(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_pacientes_app(request, empresa, "puede_ver_pacientes", "puede_pacientes")
    q = (request.GET.get("q") or "").strip()
    if pacientes_solo_tarjetas(request.user, empresa):
        pacientes_qs = _buscar_tarjetas_pacientes(empresa, q).only(
            "id", "empresa", "nombre", "foto_perfil", "identidad", "fecha_nacimiento", "sexo",
            "telefono", "whatsapp", "celular_2", "correo",
        )
        contexto = {
            "empresa": empresa,
            "pacientes": Paginator(pacientes_qs, 25).get_page(request.GET.get("page")),
            "q": q,
            "vista_pacientes_solo_tarjetas": True,
        }
        anotar_estados_historia(empresa, contexto["pacientes"])
        template = "clinica/pacientes.html"
        if es_pacientes_app(request, empresa):
            from crm.mobile_modules import inicio_app_disponible, url_modulos_app

            inicio = reverse("agenda_mobile", args=[empresa.slug])
            contexto.update({
                "modo_app": True,
                "app_base_url": inicio,
                "app_invoices_url": f"{inicio}#facturas-app",
                "app_modules_url": url_modulos_app(request, empresa),
                "app_home_disponible": inicio_app_disponible(request, empresa),
                "app_patients_url": url_paciente_app("clinica_pacientes", empresa),
            })
            template = "clinica/mobile_patient_cards.html"
        respuesta = render(request, template, contexto)
        respuesta["Cache-Control"] = "private, no-store"
        return respuesta

    if datos_paciente_limitados(request.user, empresa):
        pacientes_qs = Paciente.objects.filter(empresa=empresa, activo=True).only(
            "id", "empresa", "nombre", "foto_perfil",
        ).order_by("nombre", "id")
        puede_buscar_identidad = request.user.tiene_permiso_erp("puede_buscar_pacientes_por_identidad", empresa)
        identidad = filtro_identidad_paciente(q) if puede_buscar_identidad else None
        if identidad is not None:
            if any(caracter.isalpha() for caracter in q):
                identidad |= _filtro_nombre_directorio(empresa, q)
            pacientes_lista = pacientes_qs.filter(identidad)
        else:
            if q:
                pacientes_qs = pacientes_qs.filter(_filtro_nombre_directorio(empresa, q))
            pacientes_lista = Paginator(pacientes_qs, 25).get_page(request.GET.get("page"))
        anotar_estados_historia(empresa, pacientes_lista)
        respuesta = render_pacientes_app(request, empresa, "clinica/pacientes.html", "clinica/mobile_patient_list.html", {
            "empresa": empresa,
            "pacientes": pacientes_lista,
            "q": q if identidad is None else "",
            "busqueda_activa": bool(q),
            "puede_buscar_identidad": puede_buscar_identidad,
            "vista_pacientes_limitada": True,
            "puede_abrir_expediente_limitado": puede_abrir_expediente_limitado(request.user, empresa),
            **contexto_selector_recetas_app(request, empresa),
        })
        respuesta["Cache-Control"] = "private, no-store"
        return respuesta

    hoy = timezone.localdate()
    pacientes_qs = (
        Paciente.objects.filter(empresa=empresa, activo=True)
        .annotate(
            cumple_mes=Case(
                When(fecha_nacimiento__month=hoy.month, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            mes_nacimiento=ExtractMonth("fecha_nacimiento"),
            dia_nacimiento=ExtractDay("fecha_nacimiento"),
        )
        .order_by("cumple_mes", "dia_nacimiento", "primer_nombre", "primer_apellido", "nombre")
    )
    if q:
        filtro = _filtro_nombre_directorio(empresa, q) | Q(expediente_codigo__icontains=q) | Q(identidad__icontains=q) | Q(telefono__icontains=q)
        pacientes_qs = pacientes_qs.filter(filtro | (filtro_identidad_paciente(q) or Q()))
    cumpleaneros_mes = pacientes_qs.filter(fecha_nacimiento__month=hoy.month).count()
    pacientes_lista = list(pacientes_qs)
    vista_premium_pacientes = interfaz_clinica_activa(empresa)
    if vista_premium_pacientes:
        for paciente in pacientes_lista:
            telefono_base = paciente.whatsapp or paciente.telefono or ""
            paciente.telefono_accion = apply_phone_prefix(telefono_base, paciente.prefijo_telefono)
            partes_nombre = [
                paciente.primer_nombre,
                paciente.primer_apellido,
            ]
            iniciales = "".join((parte or "").strip()[:1] for parte in partes_nombre if (parte or "").strip())
            paciente.iniciales = (iniciales or (paciente.nombre or "P")[:2]).upper()
    if es_pacientes_app(request, empresa):
        pacientes_lista = Paginator(pacientes_lista, 25).get_page(request.GET.get("page"))
    anotar_estados_historia(empresa, pacientes_lista)
    return render_pacientes_app(request, empresa, "clinica/pacientes.html", "clinica/mobile_patient_list.html", {
        "empresa": empresa,
        "pacientes": pacientes_lista,
        "q": q,
        "mes_actual": hoy,
        "cumpleaneros_mes": cumpleaneros_mes,
        "vista_premium_pacientes": vista_premium_pacientes,
        "puede_eliminar_pacientes": _puede_eliminar_pacientes(request.user, empresa),
        **contexto_selector_recetas_app(request, empresa),
    })


def _filtro_nombre_directorio(empresa, consulta):
    if empresa.slug in EMPRESAS_CLINICAS_CON_ROLES:
        return filtro_nombre_paciente(consulta)
    return Q(nombre__icontains=consulta)


def _buscar_tarjetas_pacientes(empresa, consulta):
    pacientes_qs = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre", "id")
    if not consulta:
        return pacientes_qs
    filtro = _filtro_nombre_directorio(empresa, consulta) | Q(identidad__icontains=consulta) | Q(correo__icontains=consulta)
    filtro |= Q(telefono__icontains=consulta) | Q(whatsapp__icontains=consulta) | Q(celular_2__icontains=consulta)
    return pacientes_qs.filter(filtro | (filtro_identidad_paciente(consulta) or Q()))


@login_required
def pacientes_sugerencias(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_pacientes_app(request, empresa, "puede_ver_pacientes", "puede_pacientes")
    if pacientes_solo_tarjetas(request.user, empresa):
        q = (request.GET.get("q") or "").strip()
        resultados = [
            {
                "id": paciente.id,
                "nombre": paciente.nombre,
                "documento": paciente.identidad or "",
                "telefono": paciente.whatsapp or paciente.telefono or "",
                "correo": paciente.correo or "",
            }
            for paciente in _buscar_tarjetas_pacientes(empresa, q).only(
                "id", "nombre", "identidad", "whatsapp", "telefono", "correo",
            )[:8]
        ] if len(q) >= 2 else []
        respuesta = JsonResponse({"results": resultados})
        respuesta["Cache-Control"] = "private, no-store"
        return respuesta

    if datos_paciente_limitados(request.user, empresa):
        q = (request.GET.get("q") or "").strip()
        filtro = (
            filtro_identidad_paciente(q)
            if request.user.tiene_permiso_erp("puede_buscar_pacientes_por_identidad", empresa) else None
        ) or _filtro_nombre_directorio(empresa, q)
        if any(caracter.isalpha() for caracter in q):
            filtro |= _filtro_nombre_directorio(empresa, q)
        coincidencias = Paciente.objects.filter(filtro, empresa=empresa, activo=True).order_by(
            "nombre", "id",
        ).values("id", "nombre")[:8] if len(q) >= 2 else []
        resultados = list(coincidencias)
        if puede_abrir_expediente_limitado(request.user, empresa):
            for resultado in resultados:
                paciente_id = resultado["id"]
                ruta = (
                    url_paciente_app("clinica_paciente_expediente", empresa, paciente_id)
                    if es_pacientes_app(request, empresa)
                    else reverse("clinica_paciente_expediente", args=[empresa.slug, paciente_id])
                )
                resultado["url"] = request.build_absolute_uri(ruta)
        respuesta = JsonResponse({"results": resultados})
        respuesta["Cache-Control"] = "private, no-store"
        return respuesta

    granular = bool(rol_clinico_granular(request.user, empresa))
    puede_ver_historia = request.user.tiene_permiso_erp(
        "puede_ver_historia_clinica" if granular else "puede_expediente_clinico",
        empresa,
    )
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return respuesta_pacientes_app(request, empresa, JsonResponse({"results": []}))

    filtro = (
        Q(identidad__icontains=q)
        | _filtro_nombre_directorio(empresa, q)
        | Q(expediente_codigo__icontains=q)
        | Q(telefono__icontains=q)
        | Q(whatsapp__icontains=q)
        | Q(correo__icontains=q)
    )
    pacientes_qs = (
        Paciente.objects.filter(filtro | (filtro_identidad_paciente(q) or Q()), empresa=empresa, activo=True)
        .order_by("identidad", "nombre")[:8]
    )
    results = [
        {
            "id": paciente.id,
            "nombre": paciente.nombre,
            "documento": paciente.identidad or "",
            "expediente": paciente.expediente_codigo,
            "telefono": paciente.whatsapp or paciente.telefono or "",
            "correo": paciente.correo or "",
            "url": request.build_absolute_uri(
                url_paciente_app("clinica_paciente_detalle", empresa, paciente.pk)
                if es_pacientes_app(request, empresa)
                else reverse("clinica_paciente_detalle", args=[empresa.slug, paciente.id])
            ),
            "alergico": paciente.es_alergico if puede_ver_historia else False,
        }
        for paciente in pacientes_qs
    ]
    return respuesta_pacientes_app(request, empresa, JsonResponse({"results": results}))


@login_required
def crear_paciente(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_pacientes_app(request, empresa, "puede_crear_pacientes", "puede_pacientes")
    if interfaz_clinica_activa(empresa):
        preconsulta_base = PreconsultaClinica(
            empresa=empresa,
            tipo="general",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
        )
        form = PreconsultaClinicaPublicaForm(
            request.POST or None,
            request.FILES or None,
            instance=preconsulta_base,
            empresa=empresa,
            modo_basico_paciente_nuevo=True,
        )
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    paciente, _preconsulta = _crear_paciente_desde_formulario_general(
                        form,
                        empresa,
                        usuario=request.user,
                        ip_cliente=_ip_cliente(request),
                        fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
                        descripcion_foto="Fotografia registrada por el equipo al crear el expediente manualmente.",
                    )
            except ValidationError as exc:
                logger.warning(
                    "No se pudo crear paciente manual con formulario general en %s: %s",
                    empresa.slug,
                    exc,
                )
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        form.add_error(campo if campo in form.fields else None, errores)
                else:
                    form.add_error(None, exc)
                messages.error(request, "Revisa los datos marcados. No se guardo el paciente para evitar un registro incompleto.")
            except Exception:
                logger.exception("Error inesperado al crear paciente manual con formulario general en %s", empresa.slug)
                form.add_error(
                    None,
                    "No se pudo guardar el paciente por un error interno. Intenta nuevamente; si persiste, avisa a soporte.",
                )
                messages.error(request, "No se pudo crear el paciente. El formulario quedo listo para corregir o reintentar.")
            else:
                messages.success(request, "Paciente creado correctamente con formulario general.")
                return volver_paciente_app(request, empresa, paciente)
        return render_pacientes_app(
            request, empresa,
            "clinica/preconsulta_publica.html", "clinica/mobile_patient_form.html",
            {
                "empresa": empresa,
                "form": form,
                "preconsulta": preconsulta_base,
                "paciente": None,
                "registro_nuevo": True,
                "registro_interno": True,
                "flujo_paciente_nuevo_corto": True,
            },
        )

    initial = {"expediente_codigo": _proximo_codigo_expediente(empresa)}
    form = PacienteForm(request.POST or None, request.FILES or None, empresa=empresa, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                paciente = form.save(commit=False)
                paciente.empresa = empresa
                paciente.creado_por = request.user
                if (
                    not paciente.expediente_codigo
                    or Paciente.objects.filter(
                        empresa=empresa,
                        expediente_codigo=paciente.expediente_codigo,
                    ).exists()
                ):
                    paciente.expediente_codigo = _proximo_codigo_expediente(empresa)
                paciente.save()
                _sincronizar_cliente_facturacion_paciente(paciente)
                if paciente.foto_perfil:
                    PacienteFotoEvolucion.objects.create(
                        empresa=empresa,
                        paciente=paciente,
                        imagen=paciente.foto_perfil,
                        tipo="ingreso",
                        titulo="Foto de ingreso",
                        descripcion="Foto registrada al crear el expediente del paciente.",
                        creado_por=request.user,
                    )
        except ValidationError as exc:
            logger.warning(
                "No se pudo crear paciente en %s por validacion al sincronizar cliente: %s",
                empresa.slug,
                exc,
            )
            if hasattr(exc, "message_dict"):
                for campo, errores in exc.message_dict.items():
                    form.add_error(campo if campo in form.fields else None, errores)
            else:
                form.add_error(None, exc)
            messages.error(request, "Revisa los datos marcados. No se guardo el paciente para evitar un registro incompleto.")
        except Exception:
            logger.exception("Error inesperado al crear paciente en %s", empresa.slug)
            form.add_error(
                None,
                "No se pudo guardar el paciente por un error interno. Intenta nuevamente; si persiste, avisa a soporte.",
            )
            messages.error(request, "No se pudo crear el paciente. El formulario quedo listo para corregir o reintentar.")
        else:
            messages.success(request, "Paciente creado correctamente.")
            return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)
    return render(request, "clinica/paciente_form.html", {"empresa": empresa, "form": form, "titulo": "Nuevo paciente"})


def _guardar_foto_perfil_paciente_formulario(paciente, form, empresa, usuario, foto_anterior):
    """Original profile/evolution save, shared without changing its web flow."""
    foto_nueva = paciente.foto_perfil.name if paciente.foto_perfil else ""
    if form.cleaned_data.get("foto_perfil"):
        paciente.foto_perfil = form.cleaned_data.get("foto_perfil")
        paciente.save(update_fields=["foto_perfil"])
        foto_nueva = paciente.foto_perfil.name if paciente.foto_perfil else ""
    if foto_nueva and foto_nueva != foto_anterior:
        PacienteFotoEvolucion.objects.create(
            empresa=empresa,
            paciente=paciente,
            imagen=paciente.foto_perfil,
            tipo="evolucion",
            titulo="Actualizacion de foto de perfil",
            descripcion="Foto registrada desde la edicion del paciente.",
            creado_por=usuario,
        )


@login_required
def editar_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_pacientes_app(request, empresa, "puede_editar_pacientes", "puede_pacientes")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    identidad_anterior = (paciente.identidad or "").strip()
    if interfaz_clinica_activa(empresa):
        preconsulta = paciente.preconsultas.filter(tipo="general").order_by("-fecha_creacion").first()
        if preconsulta is None:
            token_raw, token_hash, token_preview = generar_token_preconsulta()
            preconsulta = PreconsultaClinica(
                empresa=empresa,
                paciente=paciente,
                tipo="general",
                token_hash=token_hash,
                token_preview=token_preview,
                fecha_expiracion=timezone.now() + timezone.timedelta(days=30),
                creada_por=request.user,
                datos_generales={"formulario_general_pendiente_doctor": True},
            )
        form = PreconsultaClinicaPublicaForm(
            request.POST or None,
            request.FILES or None,
            instance=preconsulta,
            paciente=paciente,
            empresa=empresa,
            modo_basico_paciente_nuevo=True,
        )
        foto_anterior = paciente.foto_perfil.name if paciente.foto_perfil else ""
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    if not preconsulta.pk:
                        preconsulta.empresa = empresa
                        preconsulta.paciente = paciente
                        preconsulta.tipo = "general"
                    datos_previos = preconsulta.datos_generales if isinstance(preconsulta.datos_generales, dict) else {}
                    datos_actualizados = dict(datos_previos)
                    datos_formulario = form.datos_generales_limpios()
                    formulario_general_previo = datos_actualizados.get("formulario_general", {})
                    if not isinstance(formulario_general_previo, dict):
                        formulario_general_previo = {}
                    formulario_general_nuevo = datos_formulario.pop("formulario_general", {}) or {}
                    datos_actualizados.update(datos_formulario)
                    formulario_general_previo.update(formulario_general_nuevo)
                    datos_actualizados["formulario_general"] = formulario_general_previo
                    datos_actualizados["formulario_general_pendiente_doctor"] = True

                    preconsulta = form.save(commit=False)
                    preconsulta.empresa = empresa
                    preconsulta.paciente = paciente
                    preconsulta.tipo = "general"
                    preconsulta.datos_generales = datos_actualizados
                    preconsulta.estado = preconsulta.estado or "pendiente"
                    preconsulta.fecha_expiracion = preconsulta.fecha_expiracion or (timezone.now() + timezone.timedelta(days=30))
                    preconsulta.creada_por = preconsulta.creada_por or request.user
                    preconsulta.save()

                    _actualizar_paciente_basico_desde_preconsulta(
                        paciente,
                        form,
                        identidad_anterior=identidad_anterior,
                    )
                    _guardar_foto_perfil_paciente_formulario(
                        paciente, form, empresa, request.user, foto_anterior,
                    )
            except ValidationError as exc:
                logger.warning("No se pudo editar paciente con formulario general en %s: %s", empresa.slug, exc)
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        form.add_error(campo if campo in form.fields else None, errores)
                else:
                    form.add_error(None, exc)
                messages.error(request, "Revisa los datos marcados. No se actualizo el paciente.")
            except Exception:
                logger.exception("Error inesperado al editar paciente con formulario general en %s", empresa.slug)
                form.add_error(
                    None,
                    "No se pudo actualizar el paciente por un error interno. Intenta nuevamente; si persiste, avisa a soporte.",
                )
                messages.error(request, "No se pudo actualizar el paciente. El formulario quedo listo para corregir o reintentar.")
            else:
                messages.success(request, "Paciente actualizado correctamente con el formulario general.")
                return volver_paciente_app(request, empresa, paciente)
        return render_pacientes_app(
            request, empresa,
            "clinica/preconsulta_publica.html", "clinica/mobile_patient_form.html",
            {
                "empresa": empresa,
                "form": form,
                "preconsulta": preconsulta,
                "paciente": paciente,
                "registro_nuevo": True,
                "registro_interno": True,
                "flujo_paciente_nuevo_corto": True,
                "modo_edicion_paciente": True,
            },
        )

    foto_anterior = paciente.foto_perfil.name if paciente.foto_perfil else ""
    form = PacienteForm(request.POST or None, request.FILES or None, empresa=empresa, instance=paciente)
    if request.method == "POST" and form.is_valid():
        paciente = form.save()
        _sincronizar_cliente_facturacion_paciente(
            paciente,
            identidad_anterior=identidad_anterior,
        )
        foto_nueva = paciente.foto_perfil.name if paciente.foto_perfil else ""
        if foto_nueva and foto_nueva != foto_anterior:
            PacienteFotoEvolucion.objects.create(
                empresa=empresa,
                paciente=paciente,
                imagen=paciente.foto_perfil,
                tipo="evolucion",
                titulo="Actualizacion de foto de perfil",
                descripcion="Foto registrada desde la edicion del paciente.",
                creado_por=request.user,
            )
        messages.success(request, "Paciente actualizado correctamente.")
        return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)
    return render(request, "clinica/paciente_form.html", {"empresa": empresa, "form": form, "titulo": f"Editar paciente: {paciente.nombre}"})


@login_required
@require_POST
def confirmar_sexo_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    granular = bool(rol_clinico_granular(request.user, empresa))
    permiso = "puede_editar_pacientes" if granular else "puede_pacientes"
    if not request.user.tiene_permiso_erp(permiso, empresa):
        raise PermissionDenied("No tiene permiso para editar los datos del paciente.")

    sexo = (request.POST.get("sexo") or "").strip().lower()
    if sexo not in {"femenino", "masculino"}:
        messages.error(request, "Seleccione Femenino o Masculino.")
    else:
        paciente.sexo = sexo
        paciente.save(update_fields=["sexo", "fecha_actualizacion"])
        messages.success(request, "Sexo del paciente actualizado correctamente.")
    return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)


def _puede_eliminar_pacientes(user, empresa):
    if rol_clinico_v3(user, empresa):
        return bool(user.puede_acceder_empresa(empresa) and user.tiene_permiso_erp("puede_eliminar_pacientes", empresa))
    return bool(
        getattr(user, "is_authenticated", False)
        and (user.is_superuser or getattr(user, "es_administrador_empresa", False))
        and user.puede_acceder_empresa(empresa)
    )


def _puede_administrar_catalogo_clinico(user, empresa):
    if rol_clinico_v3(user, empresa):
        return bool(
            user.puede_acceder_empresa(empresa)
            and (
                user.tiene_permiso_erp("puede_crear_profesionales_clinicos", empresa)
                or user.tiene_permiso_erp("puede_editar_profesionales_clinicos", empresa)
            )
        )
    return bool(
        getattr(user, "is_authenticated", False)
        and (user.is_superuser or getattr(user, "es_administrador_empresa", False))
        and user.puede_acceder_empresa(empresa)
    )


def _puede_administrar_servicios_clinicos(user, empresa):
    if rol_clinico_v3(user, empresa):
        return bool(
            user.puede_acceder_empresa(empresa)
            and any(user.tiene_permiso_erp(permiso, empresa) for permiso in (
                "puede_crear_servicios_clinicos", "puede_editar_servicios_clinicos",
                "puede_eliminar_servicios_clinicos",
            ))
        )
    return bool(
        empresa.slug == "hospital_mia"
        and _es_dueno_erp(user)
        and (getattr(user, "is_superuser", False) or user.puede_acceder_empresa(empresa))
    )


@login_required
@require_POST
def eliminar_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    if not _puede_eliminar_pacientes(request.user, empresa):
        messages.error(request, "Solo administradores de la empresa pueden eliminar pacientes.")
        return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)

    nombre = paciente.nombre
    from clinica.services_pacientes import EMPRESAS_PACIENTES_COMPARTIDOS

    if empresa.slug in EMPRESAS_PACIENTES_COMPARTIDOS:
        identidad = (paciente.identidad or "").strip()
        perfil_ids = set()
        if paciente.cliente_id and paciente.cliente.perfil_compartido_id:
            perfil_ids.add(paciente.cliente.perfil_compartido_id)
        if identidad:
            perfil_ids.update(
                Cliente.objects.filter(
                    empresa__slug__in=EMPRESAS_PACIENTES_COMPARTIDOS,
                    rtn__iexact=identidad,
                ).values_list("perfil_compartido_id", flat=True)
            )

        filtro_clientes = Q()
        filtro_pacientes = Q()
        if perfil_ids:
            filtro_clientes |= Q(perfil_compartido_id__in=perfil_ids)
            filtro_pacientes |= Q(cliente__perfil_compartido_id__in=perfil_ids)
        if identidad:
            filtro_clientes |= Q(rtn__iexact=identidad)
            filtro_pacientes |= Q(identidad__iexact=identidad)
        if not filtro_clientes and nombre:
            filtro_clientes |= Q(nombre__iexact=nombre.strip())
            filtro_pacientes |= Q(nombre__iexact=nombre.strip())

        with transaction.atomic():
            pacientes_baja = Paciente.objects.filter(
                filtro_pacientes,
                empresa__slug__in=EMPRESAS_PACIENTES_COMPARTIDOS,
                activo=True,
            ).update(activo=False)
            clientes_baja = Cliente.objects.filter(
                filtro_clientes,
                empresa__slug__in=EMPRESAS_PACIENTES_COMPARTIDOS,
                activo=True,
            ).update(activo=False)
        messages.success(
            request,
            f"Paciente {nombre} dado de baja en la base compartida. "
            f"Se ocultaron {pacientes_baja} expediente(s) y {clientes_baja} cliente(s) relacionado(s).",
        )
    elif paciente.historial_restricciones_citas.exists():
        with transaction.atomic():
            Paciente.objects.filter(pk=paciente.pk, empresa=empresa).update(activo=False)
            if paciente.cliente_id:
                Cliente.objects.filter(pk=paciente.cliente_id, empresa=empresa).update(activo=False)
        messages.success(request, f"Paciente {nombre} dado de baja. Se conserva su expediente y el historial de restricciones de citas.")
    else:
        paciente.delete()
        messages.success(request, f"Paciente {nombre} eliminado correctamente.")
    return redirect("clinica_pacientes", empresa_slug=empresa.slug)


@login_required
def paciente_detalle(request, empresa_slug, paciente_id):
    from .preconsulta_alertas import alerta_condiciones_paciente

    empresa = _empresa_desde_slug(empresa_slug)
    if datos_paciente_limitados(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar los datos generales del paciente.")
    autorizar_pacientes_app(request, empresa, "puede_ver_datos_generales_paciente", "puede_pacientes")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    if not es_pacientes_app(request, empresa):
        asegurar_profesionales_agenda_base(empresa)
    granular = bool(rol_clinico_granular(request.user, empresa))
    permiso = lambda nuevo, legado: request.user.tiene_permiso_erp(nuevo if granular else legado, empresa)
    puede_historia = permiso("puede_ver_historia_clinica", "puede_expediente_clinico")
    puede_anexos = permiso("puede_ver_anexos_clinicos", "puede_expediente_clinico")
    puede_recetas = permiso("puede_ver_recetas", "puede_expediente_clinico")
    puede_planes = permiso("puede_ver_planes_tratamiento", "puede_tratamientos_clinicos")
    puede_recordatorios = permiso("puede_crear_recordatorios_paciente", "puede_pacientes")
    eventos = paciente.eventos_expediente.select_related("profesional", "tratamiento")[:20] if puede_historia else []
    citas = paciente.citas.select_related("profesional", "servicio")[:10] if puede_recordatorios else []
    recordatorios_tratamiento = (
        paciente.citas.filter(es_recordatorio_tratamiento=True)
        .select_related("profesional", "servicio")
        .order_by("fecha_hora")[:8]
    ) if puede_recordatorios else []
    tratamientos = paciente.tratamientos.select_related("profesional", "servicio")[:10] if puede_planes else []
    profesionales = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).order_by("nombre")
    fotos_evolucion = paciente.fotos_evolucion.select_related("creado_por")[:12] if puede_anexos else []
    medicamentos = MedicamentoPrescrito.objects.filter(empresa=empresa, paciente=paciente)[:10] if puede_historia else []
    consentimientos = ConsentimientoClinico.objects.filter(empresa=empresa, paciente=paciente)[:10] if puede_anexos else []
    examenes = ExamenPaciente.objects.filter(empresa=empresa, paciente=paciente)[:10] if puede_anexos else []
    recetas = RecetaMedica.objects.filter(empresa=empresa, paciente=paciente).select_related("profesional")[:10] if puede_recetas else []
    gastos_adicionales = (
        GastoAdicional.objects.filter(empresa=empresa, paciente=paciente)
        .select_related("factura", "creado_por").order_by("-fecha", "-pk")[:10]
        if gastos_adicionales_habilitados(empresa) and request.user.tiene_permiso_erp("puede_ver_gastos_adicionales", empresa)
        else []
    )
    documentos_clinicos_conteos = {
        item["categoria"]: item["total"]
        for item in (DocumentoClinicoPaciente.objects.filter(empresa=empresa, paciente=paciente) if puede_anexos else DocumentoClinicoPaciente.objects.none())
        .values("categoria")
        .annotate(total=Count("id"))
    }
    historias_especialidad = paciente.historias_especialidad.select_related("profesional", "creado_por", "actualizado_por")[:20] if puede_historia else []
    ultima_historia_general = paciente.preconsultas.filter(tipo="general").order_by("-fecha_creacion").first() if puede_historia else None
    historia_clinica_pendiente_doctor = bool(
        ultima_historia_general
        and isinstance(ultima_historia_general.datos_generales, dict)
        and ultima_historia_general.datos_generales.get("formulario_general_pendiente_doctor")
    )
    return render_pacientes_app(
        request, empresa,
        "clinica/paciente_detalle.html", "clinica/mobile_patient_detail.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "alerta_condiciones": alerta_condiciones_paciente(request.user, empresa, paciente),
            **contexto_estado_historia(empresa, paciente),
            "eventos": eventos,
            "citas": citas,
            "recordatorios_tratamiento": recordatorios_tratamiento,
            "tratamientos": tratamientos,
            "profesionales": profesionales,
            "fotos_evolucion": fotos_evolucion,
            "medicamentos": medicamentos,
            "consentimientos": consentimientos,
            "examenes": examenes,
            "recetas": recetas,
            "gastos_adicionales": gastos_adicionales,
            "documentos_clinicos_conteos": documentos_clinicos_conteos,
            "historias_especialidad": historias_especialidad,
            "formularios_hospitalarios": interfaz_clinica_activa(empresa),
            "puede_generar_preconsulta": interfaz_clinica_activa(empresa) and (
                _puede_enviar_enlace_delegado(request.user, empresa) or _puede_enviar_preconsulta_heredada(request.user, empresa)
            ),
            "puede_eliminar_pacientes": _puede_eliminar_pacientes(request.user, empresa),
            "historia_clinica_pendiente_doctor": historia_clinica_pendiente_doctor,
            **(accesos_recetas_paciente_app(request, empresa, paciente) if es_recetas_app(request, empresa) else {}),
            **(_accesos_manuales_paciente_app(request, empresa, paciente) if es_manuales_app(request, empresa) else {}),
            "mobile_patient_evolution_items": evolucion_paciente_app(empresa, paciente, fotos_evolucion) if es_anexos_app(request, empresa) and permiso_anexos_app(request, empresa) else [],
        },
    )


def _guardar_historia_general_formulario(form, paciente, usuario, ip_cliente, *,
        campos_fuera_del_formulario, general_original, requiere_registro_interno, finalizacion_original):
    """Original internal completion; preserve answers not offered by its HTML."""
    from .mobile_general_history import CAMPOS_HISTORIA_GENERAL_APP
    form.cleaned_data.update(campos_fuera_del_formulario)
    preconsulta = form.save(commit=False)
    for nombre, valor in campos_fuera_del_formulario.items():
        setattr(preconsulta, nombre, valor)
    datos = form.datos_generales_limpios()
    if isinstance(general_original, dict):
        datos.setdefault("formulario_general", {}).update({
            nombre: valor for nombre, valor in general_original.items()
            if nombre not in CAMPOS_HISTORIA_GENERAL_APP
        })
    if requiere_registro_interno:
        _token_raw, token_hash, token_preview = generar_token_preconsulta()
        preconsulta.pk = None
        preconsulta._state.adding = True
        preconsulta.token_hash = token_hash
        preconsulta.token_preview = token_preview
        preconsulta.fecha_expiracion = timezone.now() + timezone.timedelta(days=30)
        preconsulta.sin_datos_previos = False
        preconsulta.creada_por = usuario
        preconsulta.fecha_primera_apertura = None
        preconsulta.fecha_ultima_actividad = None
        preconsulta.fecha_ultimo_intento = None
        preconsulta.cantidad_aperturas = 0
        preconsulta.intentos_envio = 0
        preconsulta.paso_maximo = 0
        preconsulta.ultimo_resultado = "sin_intento"
        datos["registro_interno"] = True
    datos.pop("formulario_general_pendiente_doctor", None)
    preconsulta.datos_generales = datos
    preconsulta.estado = "completada"
    if finalizacion_original is None:
        preconsulta.fecha_completada = timezone.now()
        preconsulta.ip_completada = ip_cliente
    else:
        preconsulta.fecha_completada, preconsulta.ip_completada = finalizacion_original
    preconsulta.creada_por = preconsulta.creada_por or usuario
    preconsulta.save()
    _actualizar_paciente_desde_preconsulta(paciente, form)
    return preconsulta


@login_required
@transaction.atomic
@clinical_workflow_view
def completar_historia_clinica_paciente(request, empresa_slug, paciente_id):
    from .mobile_general_history import (
        CAMPOS_HISTORIA_GENERAL_APP, autorizar_historia_general_app, es_historia_general_app, identidad_historia_general_app,
        render_historia_general_app, validar_datos_generales_app, validar_generales_paciente_app,
        validar_relaciones_guardado_app, volver_historia_general_app,
    )
    from .preconsulta_respuestas import bloques_respuestas_paciente

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_historia_general_app(request, empresa)
    if modo_app:
        autorizar_historia_general_app(request, empresa, paciente_id, PreconsultaClinicaPublicaForm)
    pacientes = Paciente.objects.select_for_update() if request.method == "POST" else Paciente.objects.all()
    paciente = get_object_or_404(pacientes, id=paciente_id, empresa=empresa)
    if modo_app:
        validar_generales_paciente_app(empresa, paciente, paciente.preconsultas.filter(tipo="general"))
    preconsulta = paciente.preconsultas.filter(empresa=empresa, tipo="general").order_by("-fecha_creacion", "-id").first()
    if modo_app and request.method == "POST":
        validar_relaciones_guardado_app(paciente, preconsulta)
    if preconsulta is None:
        token_raw, token_hash, token_preview = generar_token_preconsulta()
        preconsulta = PreconsultaClinica.objects.create(
            empresa=empresa,
            paciente=paciente,
            tipo="general",
            token_hash=token_hash,
            token_preview=token_preview,
            fecha_expiracion=timezone.now() + timezone.timedelta(days=30),
            creada_por=request.user,
            datos_generales={"formulario_general_pendiente_doctor": True, "registro_interno": True},
        )
    if modo_app:
        validar_datos_generales_app(preconsulta, PreconsultaClinicaPublicaForm)
        identidad_app = identidad_historia_general_app(empresa, paciente, preconsulta)
    # Esta pantalla interna no edita todas las respuestas del enlace. ModelForm
    # también limpia los campos que no tienen un control en su HTML; guardar ese
    # resultado borraba silenciosamente el motivo, detalles y mediciones previas.
    campos_fuera_del_formulario = {
        campo.name: deepcopy(getattr(preconsulta, campo.name))
        for campo in PreconsultaClinica._meta.concrete_fields
        if campo.name in PreconsultaClinicaPublicaForm._meta.fields
        and campo.name not in CAMPOS_HISTORIA_GENERAL_APP
    }
    datos_originales = deepcopy(preconsulta.datos_generales) if isinstance(preconsulta.datos_generales, dict) else {}
    general_original = datos_originales.get("formulario_general") or {}
    requiere_registro_interno = (
        preconsulta.estado != "completada" and datos_originales.get("registro_interno") is not True
    )
    finalizacion_original = (
        (preconsulta.fecha_completada, preconsulta.ip_completada)
        if preconsulta.estado == "completada" else None
    )
    form = PreconsultaClinicaPublicaForm(
        request.POST or None,
        request.FILES or None,
        instance=preconsulta,
        paciente=paciente,
        empresa=empresa,
    )
    if request.method == "POST" and any(
        form.add_prefix(nombre) in request.POST
        for nombre, _etiqueta in PreconsultaClinicaPublicaForm.FUNCIONES_ORGANICAS_CAMPOS
    ):
        # Este valor no tiene widget propio: resume las funciones que sí se
        # editan y debe actualizarse cuando se reciben esas respuestas.
        campos_fuera_del_formulario.pop("funciones_organicas", None)
    if request.method == "POST" and form.is_valid():
        preconsulta = _guardar_historia_general_formulario(
            form, paciente, request.user, _ip_cliente(request),
            campos_fuera_del_formulario=campos_fuera_del_formulario,
            general_original=general_original, requiere_registro_interno=requiere_registro_interno,
            finalizacion_original=finalizacion_original,
        )
        messages.success(request, "Historia clinica completada correctamente.")
        if modo_app:
            return volver_historia_general_app(request, empresa, paciente)
        return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)
    respuestas_recibidas = bloques_respuestas_paciente(request.user, empresa, paciente, modo_app=modo_app)
    if modo_app:
        return render_historia_general_app(
            request, empresa, paciente, preconsulta, form, identidad_app,
            respuestas_recibidas=respuestas_recibidas,
        )
    return render(
        request,
        "clinica/preconsulta_publica.html",
        {
            "form": form,
            "preconsulta": preconsulta,
            "paciente": paciente,
            "empresa": empresa,
            "registro_interno": True,
            "modo_doctor_completar_historia": True,
            "inicio_paso": 3,
            "respuestas_paciente_recibidas": respuestas_recibidas,
        },
    )


def _fecha_hora_recordatorio_desde_post(fecha_texto, hora_texto, periodo):
    fecha_texto = (fecha_texto or "").strip()
    hora_texto = (hora_texto or "").strip()
    periodo = (periodo or "").strip().upper()
    if not fecha_texto:
        raise ValueError("seleccione la fecha")
    if not hora_texto or periodo not in {"AM", "PM"}:
        raise ValueError("seleccione hora y AM/PM")
    fecha = datetime.strptime(fecha_texto, "%Y-%m-%d").date()
    hora_12, minuto = (int(parte) for parte in hora_texto.split(":"))
    if hora_12 < 1 or hora_12 > 12 or minuto not in {0, 15, 30, 45}:
        raise ValueError("fecha u hora invalida")
    hora_24 = hora_12 % 12 + (12 if periodo == "PM" else 0)
    zona = timezone.get_current_timezone()
    return timezone.make_aware(
        datetime.combine(fecha, datetime.min.time()).replace(hour=hora_24, minute=minuto),
        zona,
    )


@login_required
def seguimientos_paciente(request, empresa_slug, paciente_id):
    from .mobile_followups import autorizar_seguimientos_app, es_seguimientos_app, render_seguimientos_app

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_seguimientos_app(request, empresa)
    if modo_app:
        autorizar_seguimientos_app(request, empresa, paciente_id)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    recordatorios = (
        paciente.citas.filter(es_recordatorio_tratamiento=True)
        .select_related("profesional", "servicio")
        .order_by("fecha_hora", "id")
    )
    if modo_app:
        return render_seguimientos_app(request, empresa, paciente, recordatorios)
    asegurar_profesionales_agenda_base(empresa)
    profesionales = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).order_by("nombre")

    if request.method == "POST":
        accion = request.POST.get("accion")
        recordatorio = get_object_or_404(
            CitaClinica,
            id=request.POST.get("recordatorio_id"),
            empresa=empresa,
            paciente=paciente,
            es_recordatorio_tratamiento=True,
        )
        if accion == "eliminar_recordatorio":
            recordatorio.delete()
            messages.success(request, "Seguimiento eliminado correctamente.")
            return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)
        if accion == "editar_recordatorio":
            tratamiento = (request.POST.get("tratamiento") or "").strip()
            if not tratamiento:
                messages.error(request, "Indique el tratamiento o seguimiento.")
                return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)
            profesional_id = (request.POST.get("profesional") or "").strip()
            profesional = None
            if profesional_id:
                profesional = ProfesionalSalud.objects.filter(id=profesional_id, empresa=empresa, activo=True).first()
                if profesional is None:
                    messages.error(request, "El profesional seleccionado no esta disponible.")
                    return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)
            try:
                recordatorio.fecha_hora = _fecha_hora_recordatorio_desde_post(
                    request.POST.get("fecha"),
                    request.POST.get("hora"),
                    request.POST.get("periodo"),
                )
            except ValueError as exc:
                messages.error(request, f"Revise la fecha del seguimiento: {exc}.")
                return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)
            recordatorio.profesional = profesional
            recordatorio.tratamiento_recordatorio = tratamiento
            recordatorio.motivo = f"Recordatorio: {tratamiento}"
            recordatorio.observaciones = (request.POST.get("nota") or "").strip() or "Seguimiento programado desde expediente clinico."
            recordatorio.save()
            try:
                _sincronizar_agenda_desde_cita_clinica(recordatorio)
            except Exception:
                logger.exception("No se pudo sincronizar recordatorio clinico %s", recordatorio.id)
                messages.warning(request, "El seguimiento se actualizo, pero no se pudo sincronizar con WhatsApp/agenda externa.")
            else:
                messages.success(request, "Seguimiento actualizado correctamente.")
            return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)

    return render(
        request,
        "clinica/seguimientos_paciente.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "profesionales": profesionales,
            "recordatorios_tratamiento": recordatorios,
        },
    )


@login_required
@require_POST
def crear_recordatorios_tratamiento(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    from .restricciones_citas import validar_paciente_para_cita
    try:
        validar_paciente_para_cita(paciente.pk, empresa.pk, usuario=request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        destino = "clinica_seguimientos_paciente" if request.POST.get("next") == "seguimientos" else "clinica_paciente_detalle"
        return redirect(destino, empresa_slug=empresa.slug, paciente_id=paciente.pk)
    asegurar_profesionales_agenda_base(empresa)

    tratamientos = request.POST.getlist("tratamiento[]")
    fechas = request.POST.getlist("fecha[]")
    horas = request.POST.getlist("hora[]")
    periodos = request.POST.getlist("periodo[]")
    profesionales_ids = request.POST.getlist("profesional[]")
    notas = request.POST.getlist("nota[]")

    creadas = 0
    errores = []
    total_filas = max(len(tratamientos), len(fechas), len(horas), len(periodos), len(profesionales_ids), len(notas))
    zona = timezone.get_current_timezone()

    for index in range(total_filas):
        tratamiento = (tratamientos[index] if index < len(tratamientos) else "").strip()
        fecha_texto = (fechas[index] if index < len(fechas) else "").strip()
        hora_texto = (horas[index] if index < len(horas) else "").strip()
        periodo = (periodos[index] if index < len(periodos) else "").strip().upper()
        profesional_id = (profesionales_ids[index] if index < len(profesionales_ids) else "").strip()
        nota = (notas[index] if index < len(notas) else "").strip()

        if not any([tratamiento, fecha_texto, hora_texto, profesional_id, nota]):
            continue
        fila = index + 1
        if not tratamiento:
            errores.append(f"Fila {fila}: indique el tratamiento o seguimiento.")
            continue
        if not fecha_texto:
            errores.append(f"Fila {fila}: seleccione la fecha.")
            continue
        if not hora_texto or periodo not in {"AM", "PM"}:
            errores.append(f"Fila {fila}: seleccione hora y AM/PM.")
            continue

        profesional = None
        if profesional_id:
            profesional = ProfesionalSalud.objects.filter(id=profesional_id, empresa=empresa, activo=True).first()
            if not profesional:
                errores.append(f"Fila {fila}: el profesional seleccionado no esta disponible.")
                continue

        try:
            fecha_hora = _fecha_hora_recordatorio_desde_post(fecha_texto, hora_texto, periodo)
        except ValueError:
            errores.append(f"Fila {fila}: fecha u hora invalida.")
            continue

        cita = CitaClinica(
            empresa=empresa,
            paciente=paciente,
            profesional=profesional,
            fecha_hora=fecha_hora,
            estado="confirmada",
            canal="recepcion",
            motivo=f"Recordatorio: {tratamiento}",
            es_recordatorio_tratamiento=True,
            tratamiento_recordatorio=tratamiento,
            observaciones=nota or "Seguimiento programado desde expediente clinico.",
        )
        cita._restriccion_usuario = request.user
        try:
            cita.save()
        except ValidationError as exc:
            errores.extend(exc.messages)
            break
        try:
            _sincronizar_agenda_desde_cita_clinica(cita)
        except Exception:
            logger.exception("No se pudo sincronizar recordatorio clinico %s", cita.id)
            messages.warning(request, "Uno de los recordatorios se guardo, pero no pudo sincronizarse con WhatsApp/agenda externa.")
        creadas += 1

    for error in errores:
        messages.error(request, error)
    if creadas:
        messages.success(request, f"{creadas} recordatorio(s) de tratamiento enviados al calendario.")
    elif not errores:
        messages.info(request, "No se agregaron recordatorios porque no habia filas completas.")

    if request.POST.get("next") == "seguimientos":
        return redirect("clinica_seguimientos_paciente", empresa_slug=empresa.slug, paciente_id=paciente.id)
    return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)


@login_required
def examenes_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    examenes = list(
        ExamenPaciente.objects.filter(empresa=empresa, paciente=paciente)
        .select_related("subido_por")
        .order_by("-fecha_examen", "-fecha_creacion")
    )
    resumen = {
        "total": len(examenes),
        "pdf": sum(1 for item in examenes if not item.es_imagen),
        "imagenes": sum(1 for item in examenes if item.es_imagen),
    }
    return render_anexos_app(
        request, empresa, paciente, "examen",
        "clinica/examenes_paciente.html",
        {"empresa": empresa, "paciente": paciente, "examenes": examenes, "resumen": resumen},
        registros=examenes,
    )


@login_required
def consentimientos_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    consentimientos = list(
        ConsentimientoClinico.objects.filter(empresa=empresa, paciente=paciente)
        .select_related("tratamiento", "cita")
        .order_by("-fecha_firma", "-fecha_creacion")
    )
    resumen = {
        "total": len(consentimientos),
        "firmados": sum(1 for item in consentimientos if item.estado == "firmado"),
        "pendientes": sum(1 for item in consentimientos if item.estado == "pendiente"),
        "revocados": sum(1 for item in consentimientos if item.estado == "revocado"),
        "con_pdf": sum(1 for item in consentimientos if item.archivo),
    }
    return render_anexos_app(
        request, empresa, paciente, "consentimiento",
        "clinica/consentimientos_paciente.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "consentimientos": consentimientos,
            "resumen": resumen,
        },
        registros=consentimientos,
    )


def _catalogo_medicamentos_receta(empresa):
    return list(
        productos_disponibles_receta(empresa)
        .order_by("nombre")
        .values("id", "nombre", "codigo", "descripcion")
    )


def _extraer_lineas_receta(post_data, empresa):
    producto_ids = post_data.getlist("medicamento_producto_id")
    manuales = post_data.getlist("medicamento_manual")
    cantidades = post_data.getlist("medicamento_cantidad")
    indicaciones = post_data.getlist("medicamento_indicaciones")
    observaciones = post_data.getlist("medicamento_observaciones")
    total = max(
        len(producto_ids),
        len(manuales),
        len(cantidades),
        len(indicaciones),
        len(observaciones),
        0,
    )
    if not total:
        producto_ids = post_data.getlist("productos")
        total = len(producto_ids)

    ids_validos = []
    for valor in producto_ids:
        try:
            ids_validos.append(int(valor))
        except (TypeError, ValueError):
            continue
    productos = {
        producto.id: producto
        for producto in productos_disponibles_receta(empresa).filter(id__in=ids_validos)
    }

    lineas = []
    errores = []
    for indice in range(total):
        producto_id_texto = (producto_ids[indice] if indice < len(producto_ids) else "").strip()
        manual = (manuales[indice] if indice < len(manuales) else "").strip()
        cantidad = (cantidades[indice] if indice < len(cantidades) else "").strip()
        indicacion = (indicaciones[indice] if indice < len(indicaciones) else "").strip()
        observacion = (observaciones[indice] if indice < len(observaciones) else "").strip()
        if not producto_id_texto and not manual:
            continue

        producto = None
        if producto_id_texto:
            try:
                producto = productos.get(int(producto_id_texto))
            except (TypeError, ValueError):
                producto = None
            if producto is None:
                errores.append(f"El medicamento de la línea {indice + 1} ya no está disponible en este catálogo.")
                continue

        lineas.append(
            {
                "producto": producto,
                "producto_id": producto.id if producto else None,
                "nombre": producto.nombre if producto else manual,
                "medicamento_manual": "" if producto else manual,
                "cantidad": cantidad,
                "indicaciones": indicacion,
                "observaciones": observacion,
            }
        )
    return lineas, errores


def _guardar_detalles_receta(receta, lineas):
    receta.detalles_medicamentos.all().delete()
    detalles = [
        RecetaMedicaDetalle(
            receta=receta,
            producto=linea["producto"],
            medicamento_manual=linea["medicamento_manual"],
            cantidad=linea["cantidad"],
            indicaciones=linea["indicaciones"],
            observaciones=linea["observaciones"],
            orden=indice,
        )
        for indice, linea in enumerate(lineas)
    ]
    if detalles:
        RecetaMedicaDetalle.objects.bulk_create(detalles)
    receta.productos.set([linea["producto"] for linea in lineas if linea["producto"]])


def _guardar_detalles_plantilla(plantilla, lineas):
    plantilla.detalles.all().delete()
    detalles = [
        PlantillaRecetaDetalle(
            plantilla=plantilla,
            producto=linea["producto"],
            medicamento_manual=linea["medicamento_manual"],
            cantidad=linea["cantidad"],
            indicaciones=linea["indicaciones"],
            observaciones=linea["observaciones"],
            orden=indice,
        )
        for indice, linea in enumerate(lineas)
    ]
    if detalles:
        PlantillaRecetaDetalle.objects.bulk_create(detalles)


def _serializar_lineas_receta(lineas):
    return [
        {
            "producto_id": linea.get("producto_id") or getattr(linea.get("producto"), "id", None),
            "nombre": linea.get("nombre") or getattr(linea.get("producto"), "nombre", "") or linea.get("medicamento_manual", ""),
            "medicamento_manual": linea.get("medicamento_manual", ""),
            "cantidad": linea.get("cantidad", ""),
            "indicaciones": linea.get("indicaciones", ""),
            "observaciones": linea.get("observaciones", ""),
        }
        for linea in lineas
    ]


def _serializar_plantillas_receta(plantillas):
    return [
        {
            "id": plantilla.id,
            "nombre": plantilla.nombre,
            "diagnostico": plantilla.diagnostico or "",
            "indicaciones_generales": plantilla.indicaciones_generales or "",
            "observaciones": plantilla.observaciones or "",
            "detalles": [
                {
                    "producto_id": detalle.producto_id,
                    "nombre": detalle.nombre_medicamento,
                    "medicamento_manual": detalle.medicamento_manual,
                    "cantidad": detalle.cantidad,
                    "indicaciones": detalle.indicaciones,
                    "observaciones": detalle.observaciones,
                }
                for detalle in plantilla.detalles.all()
            ],
        }
        for plantilla in plantillas
    ]


def _nombre_receta_pdf(receta):
    paciente = slugify(receta.paciente.nombre) or f"paciente-{receta.paciente_id}"
    return f"receta-{paciente}-{receta.fecha:%Y-%m-%d}-{receta.id}.pdf"


SELLO_FIRMA_RECETA_LUQUE = "clinica/luque-aestetic-sello-firma.png"
SELLO_FIRMA_RECETA_SERVICIOSMEDICOS = "clinica/serviciosmedicos-sello-firma.png"
SELLOS_FIRMA_RECETA_POR_EMPRESA = {
    "luque_aestetic": SELLO_FIRMA_RECETA_LUQUE,
    "serviciosmedicos": SELLO_FIRMA_RECETA_SERVICIOSMEDICOS,
}


def _contexto_receta_impresion(empresa, paciente, receta, *, para_pdf=False):
    sello_firma_src = ""
    logo_src = ""
    if empresa.logo:
        if para_pdf:
            try:
                ruta_logo = Path(empresa.logo.path)
            except (NotImplementedError, ValueError):
                ruta_logo = None
            if ruta_logo and ruta_logo.exists():
                logo_src = ruta_logo.resolve().as_uri()
        else:
            logo_src = empresa.logo.url
    sello_firma_estatico = SELLOS_FIRMA_RECETA_POR_EMPRESA.get(empresa.slug)
    if sello_firma_estatico:
        if para_pdf:
            ruta_sello = settings.BASE_DIR / "clinica" / "static" / sello_firma_estatico
            if ruta_sello.exists():
                sello_firma_src = ruta_sello.resolve().as_uri()
        else:
            sello_firma_src = static(sello_firma_estatico)
    return {
        "empresa": empresa,
        "paciente": paciente,
        "receta": receta,
        "logo_src": logo_src,
        "sello_firma_src": sello_firma_src,
    }


def _generar_receta_pdf_bytes(empresa, paciente, receta, *, ocultar_datos_paciente=False):
    html_string = render_to_string(
        "clinica/receta_imprimir.html",
        {
            **_contexto_receta_impresion(empresa, paciente, receta, para_pdf=True),
            "ocultar_datos_paciente": ocultar_datos_paciente,
        },
    )
    return HTML(string=html_string, base_url=str(settings.BASE_DIR)).write_pdf()


def _receta_con_adjuntos(empresa, paciente, receta_id):
    return get_object_or_404(
        RecetaMedica.objects.select_related("profesional", "creada_por", "paciente").prefetch_related(
            "productos", "detalles_medicamentos__producto", "manuales"
        ),
        id=receta_id,
        empresa=empresa,
        paciente=paciente,
    )


@login_required
def manuales_recetas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_manuales_app(request, empresa, _puede_administrar_manuales_receta(request.user, empresa))
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    if not _puede_administrar_manuales_receta(request.user, empresa):
        raise PermissionDenied("No tiene permiso para administrar manuales PDF.")
    manuales = list(
        ManualReceta.objects.filter(empresa=empresa)
        .select_related("creado_por")
        .annotate(total_recetas=Count("recetas"))
        .order_by("-activo", "titulo")
    )
    return render_manuales_app(
        request,
        empresa,
        "clinica/manuales_recetas.html",
        "clinica/mobile_manual_admin_list.html",
        {"empresa": empresa, "manuales": manuales},
        **(_permisos_manuales_app(request, empresa) if es_manuales_app(request, empresa) else {}),
    )


@login_required
def manuales_pdf(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_manuales_app(request, empresa, _puede_consultar_manual_receta(request.user, empresa))
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    if not _puede_consultar_manual_receta(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar manuales PDF.")
    manuales = list(
        ManualReceta.objects.filter(empresa=empresa, activo=True)
        .select_related("creado_por")
        .order_by("titulo", "id")
    )
    historial = list(
        EnvioManualPDF.objects.filter(empresa=empresa)
        .select_related("paciente", "enviado_por")
        .prefetch_related("manuales")[:25]
    )
    return render_manuales_app(
        request,
        empresa,
        "clinica/manuales_pdf_envio.html",
        "clinica/mobile_manual_list.html",
        {
            "empresa": empresa,
            "manuales": manuales,
            "historial": historial,
            "puede_enviar_manuales": _puede_enviar_manuales_receta(request.user, empresa),
            "contacto_manual_restringido": datos_paciente_limitados(request.user, empresa),
        },
        **(_permisos_manuales_app(request, empresa) if es_manuales_app(request, empresa) else {}),
    )


@login_required
@require_GET
def manuales_pdf_app_enviar(request, empresa_slug):
    """Compositor de la app; el envío sigue en la vista POST original."""
    empresa = _empresa_desde_slug(empresa_slug)
    if not es_manuales_app(request, empresa):
        raise Http404("Esta pantalla está disponible únicamente desde la app clínica.")
    autorizar_manuales_app(request, empresa, _puede_enviar_manuales_receta(request.user, empresa))
    manuales = list(
        ManualReceta.objects.filter(empresa=empresa, activo=True)
        .select_related("creado_por").order_by("titulo", "id")
    )
    return render_manuales_app(
        request, empresa, "clinica/manuales_pdf_envio.html", "clinica/mobile_manual_send.html",
        {"empresa": empresa, "manuales": manuales}, **_permisos_manuales_app(request, empresa),
    )


def _registrar_resultado_envio_manual(envio, estado, detalle_error=""):
    envio.estado = estado
    envio.detalle_error = (detalle_error or "")[:4000]
    envio.save(update_fields=["estado", "detalle_error"])


def _enlace_publico_manual_pdf(request, manual, paciente):
    token = signing.dumps(
        {
            "empresa_id": manual.empresa_id,
            "manual_id": manual.id,
            "paciente_id": paciente.id,
        },
        salt=MANUAL_PDF_LINK_SALT,
        compress=True,
    )
    return request.build_absolute_uri(
        reverse("clinica_descargar_manual_pdf_publico", args=[token])
    )


def descargar_manual_pdf_publico(request, token):
    try:
        datos = signing.loads(
            token,
            salt=MANUAL_PDF_LINK_SALT,
            max_age=getattr(settings, "MANUAL_PDF_LINK_MAX_AGE", MANUAL_PDF_LINK_MAX_AGE_DEFAULT),
        )
    except (signing.BadSignature, signing.SignatureExpired, TypeError, ValueError):
        raise Http404("El enlace de descarga no es válido o ya venció.")
    if not isinstance(datos, dict):
        raise Http404("El enlace de descarga no es válido.")

    manual = get_object_or_404(
        ManualReceta.objects.select_related("empresa"),
        id=datos.get("manual_id"),
        empresa_id=datos.get("empresa_id"),
        activo=True,
    )
    if not Paciente.objects.filter(
        id=datos.get("paciente_id"),
        empresa_id=manual.empresa_id,
        activo=True,
    ).exists() or not manuales_pdf_habilitados(manual.empresa):
        raise Http404("El enlace de descarga ya no está disponible.")
    if not manual.archivo:
        raise Http404("El manual no tiene un PDF disponible.")
    return FileResponse(
        manual.archivo.open("rb"),
        as_attachment=True,
        filename=Path(manual.archivo.name).name,
        content_type="application/pdf",
    )


def _procesar_envio_manuales_pdf_original(request, empresa, paciente, manuales, usuario, canal, destinatario, *, on_accepted=None, log_errors=True, generic_error_detail=None, require_confirmation=False):
    """Shared original batch delivery/history; never replays accepted documents."""
    envio = EnvioManualPDF.objects.create(
        empresa=empresa,
        paciente=paciente,
        enviado_por=usuario,
        canal=canal,
        destinatario=destinatario,
        estado=EnvioManualPDF.ESTADO_FALLIDO,
    )
    envio.manuales.set(manuales)

    if canal == EnvioManualPDF.CANAL_WHATSAPP_MANUAL:
        manuales_con_enlace = "\n\n".join(
            f"• {manual.titulo}\n{_enlace_publico_manual_pdf(request, manual, paciente)}"
            for manual in manuales
        )
        texto = (
            f"Hola {paciente.nombre}, le compartimos los siguientes manuales de {empresa.nombre}:\n\n"
            f"{manuales_con_enlace}\n\n"
            "Toque cada enlace para descargar el PDF. Los enlaces estarán disponibles durante 7 días."
        )
        _registrar_resultado_envio_manual(envio, EnvioManualPDF.ESTADO_PREPARADO)
        return {"envio": envio, "enviados": 0, "texto": texto, "detalle": "", "configurada": True}

    if canal == EnvioManualPDF.CANAL_CORREO:
        try:
            mensaje = EmailMultiAlternatives(
                subject=f"Manuales clínicos - {empresa.nombre}",
                body=(
                    f"Hola {paciente.nombre},\n\n"
                    f"Adjuntamos {len(manuales)} manual(es) compartido(s) por {empresa.nombre}.\n\n"
                    f"{empresa.nombre}"
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[destinatario],
            )
            for manual in manuales:
                manual.archivo.open("rb")
                try:
                    mensaje.attach(Path(manual.archivo.name).name, manual.archivo.read(), "application/pdf")
                finally:
                    manual.archivo.close()
            send_count = mensaje.send(fail_silently=False)
            if require_confirmation and send_count != 1:
                raise RuntimeError("No fue posible confirmar la aceptación del correo.")
        except Exception as exc:
            if log_errors:
                logger.exception("No se pudieron enviar los manuales PDF %s por correo", envio.id)
            _registrar_resultado_envio_manual(envio, EnvioManualPDF.ESTADO_FALLIDO,
                generic_error_detail if generic_error_detail is not None else str(exc))
        else:
            _registrar_resultado_envio_manual(envio, EnvioManualPDF.ESTADO_ENVIADO)
        return {"envio": envio, "enviados": len(manuales) if envio.estado == EnvioManualPDF.ESTADO_ENVIADO else 0,
            "detalle": "", "configurada": True}

    config = ConfiguracionCRM.objects.filter(empresa=empresa).first()
    if not config or not config.whatsapp_activo:
        detalle = "WhatsApp Cloud API no está activo para la empresa."
        _registrar_resultado_envio_manual(envio, EnvioManualPDF.ESTADO_FALLIDO, detalle)
        return {"envio": envio, "enviados": 0, "detalle": detalle, "configurada": False}

    enviados = 0
    try:
        with tempfile.TemporaryDirectory(prefix="manuales_clinicos_") as directorio:
            for indice, manual in enumerate(manuales, start=1):
                nombre_archivo = Path(manual.archivo.name).name
                ruta_manual = Path(directorio) / f"{indice}-{nombre_archivo}"
                manual.archivo.open("rb")
                try:
                    ruta_manual.write_bytes(manual.archivo.read())
                finally:
                    manual.archivo.close()
                media_id = subir_documento_whatsapp(config, ruta_manual, "application/pdf")
                enviar_documento_whatsapp(
                    config,
                    destinatario,
                    media_id,
                    nombre_archivo,
                    caption=manual.titulo,
                )
                enviados += 1
                if on_accepted is not None:
                    on_accepted()
    except Exception as exc:
        if log_errors:
            logger.exception("No se pudieron enviar los manuales PDF %s por WhatsApp", envio.id)
        estado = EnvioManualPDF.ESTADO_PARCIAL if enviados else EnvioManualPDF.ESTADO_FALLIDO
        detalle = (generic_error_detail if generic_error_detail is not None else
            str(exc) if isinstance(exc, WhatsAppAPIError) else "No fue posible preparar o enviar todos los documentos.")
        _registrar_resultado_envio_manual(envio, estado, detalle)
    else:
        _registrar_resultado_envio_manual(envio, EnvioManualPDF.ESTADO_ENVIADO)
    return {"envio": envio, "enviados": enviados, "detalle": detalle if envio.estado != EnvioManualPDF.ESTADO_ENVIADO else "", "configurada": True}


@login_required
@require_POST
def enviar_manuales_pdf(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_manuales_app(request, empresa, _puede_enviar_manuales_receta(request.user, empresa))
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    if not _puede_enviar_manuales_receta(request.user, empresa):
        raise PermissionDenied("No tiene permiso para enviar manuales PDF.")

    ids_recibidos = request.POST.getlist("manuales")
    try:
        manual_ids = {int(valor) for valor in ids_recibidos if str(valor).strip()}
    except (TypeError, ValueError):
        manual_ids = set()
    if not manual_ids:
        messages.error(request, "Seleccione al menos un manual PDF para enviar.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)
    if es_manuales_app(request, empresa) and any(id_manual_app(valor) is None for valor in manual_ids):
        messages.error(request, "Uno de los manuales seleccionados ya no está disponible para esta empresa.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)

    manuales = list(
        ManualReceta.objects.filter(id__in=manual_ids, empresa=empresa, activo=True).order_by("titulo", "id")
    )
    if len(manuales) != len(manual_ids):
        messages.error(request, "Uno de los manuales seleccionados ya no está disponible para esta empresa.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)

    paciente_id = request.POST.get("paciente_id")
    if es_manuales_app(request, empresa) and paciente_id and id_manual_app(paciente_id) is None:
        messages.error(request, "Seleccione un paciente válido antes de enviar los manuales.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)
    paciente = Paciente.objects.filter(id=paciente_id, empresa=empresa, activo=True).first() if paciente_id else None
    if not paciente:
        messages.error(request, "Seleccione un paciente válido antes de enviar los manuales.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)
    canal = (request.POST.get("canal") or "").strip().lower()
    canales_validos = {
        EnvioManualPDF.CANAL_WHATSAPP,
        EnvioManualPDF.CANAL_WHATSAPP_MANUAL,
        EnvioManualPDF.CANAL_CORREO,
    }
    if canal not in canales_validos:
        messages.error(request, "Seleccione WhatsApp, WhatsApp Web o correo como método de envío.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)

    contacto_restringido = datos_paciente_limitados(request.user, empresa)
    if canal == EnvioManualPDF.CANAL_WHATSAPP_MANUAL and contacto_restringido:
        destinatario = ""
    elif canal == EnvioManualPDF.CANAL_CORREO:
        destinatario = (paciente.correo or "").strip()
        if not destinatario:
            messages.error(request, f"{paciente.nombre} no tiene correo electrónico registrado.")
            return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)
    else:
        telefono = paciente.whatsapp or paciente.telefono or ""
        destinatario = apply_phone_prefix(telefono, paciente.prefijo_telefono)
        if not destinatario:
            messages.error(request, f"{paciente.nombre} no tiene teléfono o WhatsApp registrado.")
            return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)

    resultado = _procesar_envio_manuales_pdf_original(
        request, empresa, paciente, manuales, request.user, canal, destinatario)
    envio, enviados, detalle = resultado["envio"], resultado["enviados"], resultado["detalle"]
    if canal == EnvioManualPDF.CANAL_WHATSAPP_MANUAL:
        return whatsapp_manual_app(request, empresa, destinatario, resultado["texto"])
    if canal == EnvioManualPDF.CANAL_CORREO:
        if envio.estado == EnvioManualPDF.ESTADO_FALLIDO:
            messages.error(request, "No se pudieron enviar los manuales por correo. Revise la configuración e intente nuevamente.")
        else:
            messages.success(request, f"{len(manuales)} manual(es) enviados por correo a {paciente.nombre}.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=envio.estado == EnvioManualPDF.ESTADO_FALLIDO)
    if not resultado["configurada"]:
        messages.error(request, "Active y configure WhatsApp Cloud API antes de enviar manuales.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), error=True)
    if envio.estado != EnvioManualPDF.ESTADO_ENVIADO:
        if enviados:
            messages.warning(request, f"Se enviaron {enviados} de {len(manuales)} manuales. Revise la conexión e intente completar el envío.")
        elif contacto_restringido:
            messages.error(request, "No se pudo completar el envío por WhatsApp. Revisá la conexión o compartí los enlaces manualmente.")
        else:
            messages.error(request, f"No se pudo completar el envío por WhatsApp: {detalle}")
    else:
        messages.success(request, f"{len(manuales)} manual(es) enviados por WhatsApp a {paciente.nombre}.")
    return volver_manuales_app(
        request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa),
        error=envio.estado != EnvioManualPDF.ESTADO_ENVIADO,
        pending_manual_ids=[manual.pk for manual in manuales[enviados:]] if envio.estado == EnvioManualPDF.ESTADO_PARCIAL else None,
    )


def _guardar_manual_receta_formulario(form, empresa, usuario):
    """Original manual save, shared without changing the browser flow."""
    objeto = form.save(commit=False)
    objeto.empresa = empresa
    if not objeto.creado_por_id:
        objeto.creado_por = usuario
    objeto.save()
    return objeto


def _manual_receta_form_view(request, empresa, manual=None):
    autorizar_manuales_app(request, empresa, _puede_administrar_manuales_receta(request.user, empresa))
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    if not _puede_administrar_manuales_receta(request.user, empresa):
        raise PermissionDenied("No tiene permiso para administrar manuales de recetas.")
    form = ManualRecetaForm(
        request.POST or None,
        request.FILES or None,
        instance=manual,
        empresa=empresa,
    )
    if request.method == "POST" and form.is_valid():
        objeto = _guardar_manual_receta_formulario(form, empresa, request.user)
        messages.success(request, f"Manual «{objeto.titulo}» guardado correctamente.")
        return volver_manuales_app(request, empresa, can_view=_puede_consultar_manual_receta(request.user, empresa), admin=True)
    return render_manuales_app(
        request,
        empresa,
        "clinica/manual_receta_form.html",
        "clinica/mobile_manual_form.html",
        {"empresa": empresa, "manual": manual, "form": form},
        **(_permisos_manuales_app(request, empresa) if es_manuales_app(request, empresa) else {}),
    )


@login_required
def crear_manual_receta(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    return _manual_receta_form_view(request, empresa)


@login_required
def editar_manual_receta(request, empresa_slug, manual_id):
    empresa = _empresa_desde_slug(empresa_slug)
    manual = get_object_or_404(ManualReceta, id=manual_id, empresa=empresa)
    return _manual_receta_form_view(request, empresa, manual)


@login_required
def archivo_manual_receta(request, empresa_slug, manual_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_manuales_app(request, empresa, _puede_consultar_manual_receta(request.user, empresa))
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    if not _puede_consultar_manual_receta(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar este manual.")
    manual = get_object_or_404(ManualReceta, id=manual_id, empresa=empresa)
    if not manual.archivo:
        raise Http404("El manual no tiene un PDF disponible.")
    descargar = request.GET.get("descargar") == "1"
    nombre = Path(manual.archivo.name).name
    return respuesta_manuales_app(request, empresa, FileResponse(
        manual.archivo.open("rb"),
        as_attachment=descargar,
        filename=nombre,
        content_type="application/pdf",
    ))


@login_required
@require_POST
def enviar_manual_receta_correo(request, empresa_slug, manual_id):
    empresa = _empresa_desde_slug(empresa_slug)
    if not manuales_pdf_habilitados(empresa):
        raise Http404("Manuales PDF no está habilitado para esta empresa.")
    granular = bool(rol_clinico_granular(request.user, empresa))
    permiso = "puede_enviar_manuales_pdf" if granular else "puede_expediente_clinico"
    if not request.user.puede_acceder_empresa(empresa) or not request.user.tiene_permiso_erp(permiso, empresa):
        raise PermissionDenied("No tiene permiso para enviar manuales PDF.")
    manual = get_object_or_404(ManualReceta, id=manual_id, empresa=empresa, activo=True)
    destinatario = (request.POST.get("correo") or "").strip()
    try:
        validate_email(destinatario)
    except ValidationError:
        messages.error(request, "Ingrese un correo electrónico válido.")
        return redirect("clinica_manuales_recetas", empresa_slug=empresa.slug)
    if not manual.archivo:
        raise Http404("El manual no tiene un PDF disponible.")
    mensaje = EmailMultiAlternatives(
        subject=f"{manual.titulo} - {empresa.nombre}",
        body=f"Adjuntamos el manual «{manual.titulo}» enviado por {empresa.nombre}.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[destinatario],
    )
    manual.archivo.open("rb")
    try:
        mensaje.attach(Path(manual.archivo.name).name, manual.archivo.read(), "application/pdf")
    finally:
        manual.archivo.close()
    mensaje.send(fail_silently=False)
    messages.success(request, f"Manual enviado correctamente a {destinatario}.")
    return redirect("clinica_manuales_recetas", empresa_slug=empresa.slug)


@login_required
@never_cache
def recetas_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_ver_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    recetas = list(
        RecetaMedica.objects.filter(empresa=empresa, paciente=paciente)
        .select_related("profesional", "creada_por")
        .prefetch_related("productos", "detalles_medicamentos__producto", "manuales")
        .order_by("-fecha", "-fecha_creacion")
    )
    return render_recetas_app(
        request,
        empresa,
        "clinica/recetas_paciente.html",
        "clinica/mobile_recipe_list.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "recetas": recetas,
            "recetas_avanzadas": _recetas_avanzadas_activas(empresa),
            "can_view_recipe_manuals": _puede_consultar_manual_receta(request.user, empresa) if es_recetas_app(request, empresa) else False,
        },
    )


@login_required
@never_cache
def imprimir_receta_paciente(request, empresa_slug, paciente_id, receta_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_enviar_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    receta = _receta_con_adjuntos(empresa, paciente, receta_id)
    contexto = _contexto_receta_impresion(empresa, paciente, receta)
    if es_recetas_app(request, empresa):
        contexto["can_view_recipe_manuals"] = _puede_consultar_manual_receta(request.user, empresa)
    return render_recetas_app(
        request,
        empresa,
        "clinica/receta_imprimir.html",
        "clinica/mobile_recipe_preview.html",
        contexto,
    )


@login_required
@never_cache
def descargar_receta_pdf(request, empresa_slug, paciente_id, receta_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_enviar_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    receta = _receta_con_adjuntos(empresa, paciente, receta_id)
    contenido = _generar_receta_pdf_bytes(
        empresa, paciente, receta,
        ocultar_datos_paciente=datos_paciente_limitados(request.user, empresa),
    )
    response = HttpResponse(contenido, content_type="application/pdf")
    disposition = "inline" if es_recetas_app(request, empresa) else "attachment"
    response["Content-Disposition"] = f'{disposition}; filename="{_nombre_receta_pdf(receta)}"'
    return respuesta_recetas_app(request, empresa, response)


def _enviar_receta_correo_original(empresa, paciente, receta, *, total_manuales=None):
    """Exact original PDF/attached-manual SMTP pipeline; caller authorizes."""
    if total_manuales is None:
        total_manuales = receta.manuales.count()
    detalle_manuales = (
        f" junto con {total_manuales} manual(es) seleccionado(s)"
        if total_manuales
        else ""
    )
    mensaje = EmailMultiAlternatives(
        subject=f"Receta médica - {empresa.nombre}",
        body=(
            f"Hola {paciente.nombre},\n\nAdjuntamos su receta médica{detalle_manuales}."
            f"\n\n{empresa.nombre}"
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[paciente.correo],
    )
    mensaje.attach(
        _nombre_receta_pdf(receta),
        _generar_receta_pdf_bytes(empresa, paciente, receta),
        "application/pdf",
    )
    for manual in receta.manuales.all():
        manual.archivo.open("rb")
        try:
            mensaje.attach(Path(manual.archivo.name).name, manual.archivo.read(), "application/pdf")
        finally:
            manual.archivo.close()
    return mensaje.send(fail_silently=False)


@login_required
@require_POST
def enviar_receta_correo(request, empresa_slug, paciente_id, receta_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_enviar_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    receta = _receta_con_adjuntos(empresa, paciente, receta_id)
    if not paciente.correo:
        messages.error(request, "El paciente no tiene correo electrónico registrado.")
        return volver_receta_app(request, empresa, paciente, receta)

    total_manuales = receta.manuales.count()
    try:
        _enviar_receta_correo_original(empresa, paciente, receta, total_manuales=total_manuales)
    except Exception:
        logger.exception("No se pudo enviar la receta %s por correo", receta.id)
        messages.error(request, "No se pudo enviar la receta por correo. Revise la configuración de correo e intente nuevamente.")
    else:
        destinatario = "al correo registrado" if datos_paciente_limitados(request.user, empresa) else f"por correo a {paciente.correo}"
        messages.success(request, f"Receta{f' y {total_manuales} manual(es)' if total_manuales else ''} enviada {destinatario}.")
    return volver_receta_app(request, empresa, paciente, receta)


def _enviar_receta_whatsapp_original(empresa, paciente, receta, config, telefono, *, on_accepted=None):
    """Exact original document pipeline; optional technical acceptance callback."""
    with tempfile.TemporaryDirectory(prefix="receta_medica_") as directorio:
        documentos = []
        ruta_receta = Path(directorio) / _nombre_receta_pdf(receta)
        ruta_receta.write_bytes(_generar_receta_pdf_bytes(empresa, paciente, receta))
        documentos.append((ruta_receta, ruta_receta.name, f"{empresa.nombre} le comparte su receta médica."))
        for indice, manual in enumerate(receta.manuales.all(), start=1):
            nombre_manual = Path(manual.archivo.name).name
            ruta_manual = Path(directorio) / f"{indice}-{nombre_manual}"
            manual.archivo.open("rb")
            try:
                ruta_manual.write_bytes(manual.archivo.read())
            finally:
                manual.archivo.close()
            documentos.append((ruta_manual, nombre_manual, manual.titulo))
        for ruta, nombre, caption in documentos:
            media_id = subir_documento_whatsapp(config, ruta, "application/pdf")
            enviar_documento_whatsapp(config, telefono, media_id, nombre, caption=caption)
            if on_accepted is not None:
                on_accepted()


@login_required
@require_POST
def enviar_receta_whatsapp(request, empresa_slug, paciente_id, receta_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_enviar_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    receta = _receta_con_adjuntos(empresa, paciente, receta_id)
    config = ConfiguracionCRM.objects.filter(empresa=empresa).first()
    if not config or not config.whatsapp_activo:
        messages.error(request, "Active y configure WhatsApp Cloud API en CRM antes de enviar recetas.")
        return volver_receta_app(request, empresa, paciente, receta)
    telefono = paciente.whatsapp or paciente.telefono or ""
    if not telefono:
        messages.error(request, "El paciente no tiene teléfono o WhatsApp registrado.")
        return volver_receta_app(request, empresa, paciente, receta)

    try:
        _enviar_receta_whatsapp_original(empresa, paciente, receta, config, telefono)
    except Exception as exc:
        if datos_paciente_limitados(request.user, empresa):
            logger.warning("No se pudo enviar la receta %s por WhatsApp (%s)", receta.id, type(exc).__name__)
            messages.error(request, "No se pudo completar el envío por WhatsApp. Revisá la conexión e intentá nuevamente.")
        else:
            logger.exception("No se pudo enviar la receta %s por WhatsApp", receta.id)
            detalle = str(exc) if isinstance(exc, WhatsAppAPIError) else "No fue posible preparar todos los documentos."
            messages.error(request, f"No se pudo completar el envío por WhatsApp: {detalle}")
    else:
        messages.success(request, f"Receta y {receta.manuales.count()} manual(es) enviados por WhatsApp.")
    return volver_receta_app(request, empresa, paciente, receta)


def _config_documento_clinico(categoria):
    config = DOCUMENTOS_CLINICOS_CONFIG.get(categoria)
    if not config:
        raise Http404("Modulo documental no valido.")
    return config


@login_required
def documentos_clinicos_paciente(request, empresa_slug, paciente_id, categoria):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    config = _config_documento_clinico(categoria)
    documentos = list(
        DocumentoClinicoPaciente.objects.filter(empresa=empresa, paciente=paciente, categoria=categoria)
        .select_related("profesional", "creado_por")
        .order_by("-fecha_documento", "-fecha_creacion")
    )
    resumen = {
        "total": len(documentos),
        "pdf": sum(1 for item in documentos if item.archivo and item.es_pdf),
        "imagenes": sum(1 for item in documentos if item.archivo and item.es_imagen),
        "sin_adjunto": sum(1 for item in documentos if not item.archivo),
    }
    return render_anexos_app(
        request, empresa, paciente, "documento",
        "clinica/documentos_clinicos_paciente.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "categoria": categoria,
            "config": config,
            "documentos": documentos,
            "resumen": resumen,
        },
        registros=documentos, categoria=categoria, config=config,
    )


@login_required
def subir_documento_clinico_paciente(request, empresa_slug, paciente_id, categoria):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa, subir=True)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    config = _config_documento_clinico(categoria)
    form_class = IncapacidadClinicaForm if categoria == "incapacidad" else DocumentoClinicoPacienteForm
    form_kwargs = {"empresa": empresa, "usuario": request.user}
    if categoria != "incapacidad":
        form_kwargs["categoria"] = categoria
    from .mobile_annex_uploads import guardar_lote, preparar_lote
    form, lote = preparar_lote(request, empresa, form_class, **form_kwargs)
    if request.method == "POST" and form.is_valid():
        def guardar(formulario):
            documento = formulario.save(commit=False)
            documento.empresa = empresa
            documento.paciente = paciente
            documento.categoria = categoria
            documento.creado_por = request.user
            if categoria == "incapacidad" and not documento.titulo:
                documento.titulo = "Incapacidad medica"
            documento.save()
            return documento
        guardar_lote(lote, guardar)
        messages.success(request, f"{config['titulo']} actualizado correctamente en el expediente.")
        return volver_anexo_app(request, empresa, paciente, "documento", categoria)
    return render_anexos_app(
        request, empresa, paciente, "documento",
        "clinica/form.html",
        {
            "empresa": empresa,
            "form": form,
            "titulo": f"{config['accion']}: {paciente.nombre}",
            "cancel_url": reverse("clinica_documentos_categoria_paciente", args=[empresa.slug, paciente.id, categoria]),
        },
        form=True, categoria=categoria, config=config,
    )


@login_required
def imprimir_incapacidad_paciente(request, empresa_slug, paciente_id, documento_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa)
    if datos_paciente_limitados(request.user, empresa):
        raise PermissionDenied("No tiene permiso para imprimir documentos con datos generales del paciente.")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    incapacidad = get_object_or_404(
        DocumentoClinicoPaciente.objects.select_related("profesional", "creado_por"),
        id=documento_id,
        empresa=empresa,
        paciente=paciente,
        categoria="incapacidad",
    )
    return respuesta_anexos_app(request, empresa, render(
        request,
        "clinica/incapacidad_imprimir.html",
        {"empresa": empresa, "paciente": paciente, "incapacidad": incapacidad},
    ))


@login_required
def evolucion_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    consulta = (
        PacienteFotoEvolucion.objects.filter(empresa=empresa, paciente=paciente)
        .select_related("creado_por")
        .order_by("fecha", "id")
    )
    registros = [] if (
        datos_paciente_limitados(request.user, empresa) and not puede_descargar_anexos(request, empresa)
    ) else list(consulta)
    fotos = [registro for registro in registros if registro.imagen]
    videos = [registro for registro in registros if registro.video]
    preoperatorios = [registro for registro in registros if registro.tipo == "preoperatorio"]
    resumen = {
        "total": len(registros),
        "fotos": len(fotos),
        "videos": len(videos),
        "ultimo": registros[-1] if registros else None,
    }
    return render_anexos_app(
        request, empresa, paciente, "evolucion",
        "clinica/evolucion_paciente.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "registros": registros,
            "fotos": fotos,
            "videos": videos,
            "preoperatorios": preoperatorios,
            "resumen": resumen,
        },
        registros=registros,
    )


@login_required
@require_safe
@never_cache
def archivo_anexo_app(request, empresa_slug, paciente_id, clase, registro_id, parte):
    """Lectura del archivo existente, autorizada por empresa y paciente."""
    empresa = _empresa_desde_slug(empresa_slug)
    if not es_anexos_app(request, empresa) and not datos_paciente_limitados(request.user, empresa):
        raise Http404("Los archivos protegidos están disponibles desde la app clínica.")
    autorizar_anexos_app(request, empresa)
    if not puede_descargar_anexos(request, empresa):
        raise PermissionDenied("No tiene permiso para abrir o descargar anexos clínicos.")
    modelos = {
        "examen": (ExamenPaciente, {"archivo"}),
        "evolucion": (PacienteFotoEvolucion, {"imagen", "video"}),
        "documento": (DocumentoClinicoPaciente, {"archivo"}),
        "consentimiento": (ConsentimientoClinico, {"archivo"}),
    }
    if clase not in modelos or parte not in modelos[clase][1]:
        raise Http404("Tipo de archivo clínico no válido.")
    paciente = get_object_or_404(Paciente, pk=paciente_id, empresa=empresa)
    registro = get_object_or_404(modelos[clase][0], pk=registro_id, empresa=empresa, paciente=paciente)
    archivo = getattr(registro, parte)
    if not archivo:
        raise Http404("Este registro no tiene el archivo solicitado.")
    return respuesta_archivo_anexo_app(request, empresa, archivo)


@login_required
def historias_especialidad(request, empresa_slug, paciente_id):
    from .mobile_clinical_read_scope import validar_historias_lectura_app
    from .mobile_patients import tipo_historia_paciente_app
    from .mobile_preconsultas import autorizar_preconsulta_app, enlaces_preconsultas_app, es_preconsultas_app

    empresa = _empresa_desde_slug(empresa_slug)
    if historial_paciente_limitado(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar el historial completo.")
    modo_preconsulta_app = es_preconsultas_app(request, empresa)
    if modo_preconsulta_app:
        autorizar_preconsulta_app(request, empresa, paciente_id)
    autorizar_pacientes_app(request, empresa, "puede_ver_historia_clinica", "puede_expediente_clinico")
    _requiere_interfaz_clinica(empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    validar_historias_lectura_app(request, empresa, paciente)
    area_app = tipo_historia_paciente_app(request) if modo_preconsulta_app and "tipo" in request.GET else None
    mobile_preconsulta_items = enlaces_preconsultas_app(
        request, empresa, paciente, paciente.preconsultas.filter(estado="completada"),
        tipo=area_app["codigo"] if area_app else None,
    ) if modo_preconsulta_app else []
    historias = paciente.historias_especialidad.filter(empresa=empresa).select_related("profesional", "creado_por", "actualizado_por")
    preconsultas = paciente.preconsultas.filter(empresa=empresa, estado="completada").select_related("creada_por")
    if rol_clinico_v2(request.user, empresa):
        tipos_permitidos = [
            codigo for codigo, _nombre in HistoriaClinicaEspecialidad.TIPO_CHOICES
            if _puede_historia_tipo(request.user, empresa, codigo)
        ]
        if not tipos_permitidos:
            raise PermissionDenied("No tiene permiso para consultar secciones de la historia clínica.")
        historias = historias.filter(tipo__in=tipos_permitidos)
        preconsultas = preconsultas.filter(tipo__in=["general", *tipos_permitidos])
    if area_app:
        historias = historias.filter(tipo=area_app["codigo"])
        preconsultas = preconsultas.filter(tipo=area_app["codigo"])
    historias = _textos_seguimiento_visibles(historias, request.user, empresa)
    preconsultas = preconsultas[:30]
    tipos = [
        {
            "codigo": codigo,
            "nombre": nombre,
            "historias": [historia for historia in historias if historia.tipo == codigo],
            "total": sum(historia.tipo == codigo for historia in historias),
            "preconsultas": paciente.preconsultas.filter(tipo=codigo, estado="completada").count(),
            "ultima_preconsulta": paciente.preconsultas.filter(tipo=codigo, estado="completada").order_by("-fecha_completada", "-fecha_creacion").first(),
        }
        for codigo, nombre in HistoriaClinicaEspecialidad.TIPO_CHOICES
        if (not area_app or codigo == area_app["codigo"])
        and (not rol_clinico_v2(request.user, empresa) or codigo in tipos_permitidos)
    ]
    if modo_preconsulta_app:
        for item in tipos:
            item["url"] = url_paciente_app("clinica_historias_especialidad", empresa, paciente.pk, tipo=item["codigo"])
    return render_pacientes_app(
        request,
        empresa,
        "clinica/historias_especialidad.html",
        "clinica/mobile_patient_histories.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "historias": historias,
            "tipos": tipos,
            "preconsultas": preconsultas,
            **({"mobile_preconsulta_items": mobile_preconsulta_items} if modo_preconsulta_app else {}),
            **contexto_estado_historia(empresa, paciente),
            **({"mobile_history_area": area_app} if area_app else {}),
            "mobile_history_notes": notas_historia_app(historias) if es_pacientes_app(request, empresa) else [],
        },
    )


@login_required
@clinical_workflow_view
def planes_tratamiento_paciente(request, empresa_slug, paciente_id):
    from .specialty_plans import puede_consultar_planes, reunir_planes_lectura

    empresa = _empresa_desde_slug(empresa_slug)
    if not request.user.puede_acceder_empresa(empresa):
        raise PermissionDenied("No tiene acceso a esta empresa.")
    modo_app = es_planes_app(request, empresa)
    limitado = datos_paciente_limitados(request.user, empresa)
    puede_ver_planes = puede_consultar_planes(request.user, empresa)
    if modo_app:
        autorizar_planes_app(request, empresa, paciente_id)
    elif request.method != "POST" and (
        request.method not in {"GET", "HEAD"}
        or not puede_ver_planes
    ):
        raise PermissionDenied("No tiene permiso para consultar planes clínicos.")
    _requiere_interfaz_clinica(empresa)
    paciente = paciente_plan_app(empresa, paciente_id) if modo_app else get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    puede_crear_plan = request.user.tiene_permiso_erp(
        "puede_crear_planes_tratamiento" if rol_clinico_v3(request.user, empresa) else
        "puede_editar_planes_tratamiento" if rol_clinico_granular(request.user, empresa) else "puede_expediente_clinico",
        empresa,
    )
    form = PlanTratamientoPacienteForm(request.POST or None) if puede_crear_plan else None
    if request.method == "POST":
        if not puede_crear_plan:
            raise PermissionDenied("No tiene permiso para registrar planes clínicos.")
        if form.is_valid():
            plan = _guardar_plan_tratamiento_formulario(form, empresa, paciente, request.user)
            messages.success(request, "Nuevo plan guardado en el expediente.")
            if modo_app:
                return volver_planes_app(request, empresa, paciente)
            return redirect(
                "clinica_planes_tratamiento_paciente",
                empresa_slug=empresa.slug,
                paciente_id=paciente.id,
            )
        messages.error(request, "Revise el plan antes de guardarlo.")
        if modo_app:
            return render_plan_form_app(request, empresa, paciente, form)
    if modo_app:
        return listar_planes_app(request, empresa, paciente)
    planes = paciente.planes_tratamiento.filter(empresa=empresa).select_related(
        "profesional",
        "creado_por",
    ).order_by("-fecha_creacion", "-id")
    planes = (
        reunir_planes_lectura(planes, empresa, paciente, request.user)
        if puede_ver_planes else []
    )
    return render(
        request,
        "clinica/planes_tratamiento_paciente.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "planes": planes,
            "form": form,
            "puede_crear_plan": puede_crear_plan,
        },
    )


@transaction.atomic
def _guardar_plan_tratamiento_formulario(form, empresa, paciente, usuario):
    """Original append-only plan save, shared with native presentation."""
    plan = form.save(commit=False)
    plan.empresa = empresa
    plan.paciente = paciente
    plan.profesional = _profesional_predeterminado_usuario(empresa, usuario)
    plan.creado_por = usuario
    plan.save()
    return plan


@login_required
@require_safe
def plan_tratamiento_crear_app(request, empresa_slug, paciente_id):
    """Sólo presentación; el POST pertenece a la vista original del plan."""
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_planes_app(request, empresa, paciente_id, compositor=True)
    _requiere_interfaz_clinica(empresa)
    paciente = paciente_plan_app(empresa, paciente_id)
    return render_plan_form_app(request, empresa, paciente, PlanTratamientoPacienteForm())


@transaction.atomic
def _guardar_antecedentes_adicionales(empresa, paciente, texto_nuevo, usuario, profesional):
    """Original single record and append-only before/after audit save."""
    antecedente = (AntecedenteAdicionalPaciente.objects.select_for_update()
                   .filter(empresa=empresa, paciente=paciente).first())
    texto_anterior = antecedente.contenido if antecedente else ""
    cambiado = texto_nuevo != texto_anterior
    if cambiado:
        if antecedente is None:
            antecedente = AntecedenteAdicionalPaciente.objects.create(
                empresa=empresa, paciente=paciente, contenido=texto_nuevo,
                profesional=profesional, actualizado_por=usuario,
            )
        else:
            antecedente.contenido = texto_nuevo
            antecedente.profesional = profesional
            antecedente.actualizado_por = usuario
            antecedente.save(update_fields=["contenido", "profesional", "actualizado_por", "fecha_actualizacion"])
        AntecedenteAdicionalHistorial.objects.create(
            antecedente=antecedente, empresa=empresa, paciente=paciente,
            texto_anterior=texto_anterior, texto_nuevo=texto_nuevo,
            profesional=profesional, usuario=usuario,
        )
    return antecedente, cambiado


def _guardar_captura_historia_especial(form, empresa, paciente, usuario, profesional, *, tipo="evaluacion_integral"):
    """Original specialized form projection and shared-plan save, no new rules."""
    datos = form.datos_estructurados()
    valores = {
        "empresa": empresa, "paciente": paciente, "tipo": tipo, "profesional": profesional,
        "fecha_atencion": form.cleaned_data["fecha_atencion"],
        "historia_enfermedad_actual": form.cleaned_data.get("historia_enfermedad_actual", ""),
        "plan_tratamiento": form.cleaned_data.get("plan_tratamiento", ""),
        "datos_especialidad": datos, "estado": form.cleaned_data["estado"],
        "creado_por": usuario, "actualizado_por": usuario,
    }
    if tipo == "tricopigmentacion":
        valores.update({"evaluacion_clinica": form.cleaned_data.get("evaluacion", ""),
            "procedimiento": form.cleaned_data.get("procedimiento", ""),
            "indicaciones": form.cleaned_data.get("indicaciones", ""),
            "observaciones": form.cleaned_data.get("observaciones", "")})
    else:
        examen_resumen = [f"{etiqueta}: {datos['examen_fisico'].get(codigo)}"
            for codigo, etiqueta in EXAMEN_FISICO_CAMPOS if datos["examen_fisico"].get(codigo)]
        funciones_resumen = []
        for codigo, etiqueta in FUNCIONES_ORGANICAS_SISTEMAS:
            funcion = datos["funciones_organicas"].get(codigo, {})
            if funcion.get("estado"):
                texto = f"{etiqueta}: {funcion['estado'].title()}"
                if funcion.get("detalle"):
                    texto += f" - {funcion['detalle']}"
                funciones_resumen.append(texto)
        valores.update({"signos_vitales": "\n".join(examen_resumen),
            "examen_fisico": form.cleaned_data.get("examen_fisico", ""),
            "evaluacion_clinica": "\n".join(funciones_resumen)})
    historia = HistoriaClinicaEspecialidad(**valores)
    from .specialty_plans import actualizar_plan_compartido
    actualizar_plan_compartido(historia, nuevo=True)
    historia.save()
    return historia


@login_required
@clinical_workflow_view
@transaction.atomic
def historial_clinico_consolidado(request, empresa_slug, paciente_id):
    from .mobile_clinical_read_scope import validar_historias_lectura_app
    from .preconsulta_respuestas import registro_inicial_sin_historia
    from .preconsulta_alertas import alerta_condiciones_paciente

    empresa = _empresa_desde_slug(empresa_slug)
    if not request.user.puede_acceder_empresa(empresa):
        raise PermissionDenied("No tiene acceso a esta empresa.")
    if historial_paciente_limitado(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar el historial completo.")
    autorizar_pacientes_app(request, empresa, "puede_ver_historia_clinica", "puede_expediente_clinico")
    formulario_antecedentes_app = preparar_antecedentes_app(request, empresa)
    formulario_especial_app = None if formulario_antecedentes_app else preparar_historia_especial_app(request, empresa)
    _requiere_interfaz_clinica(empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    if request.method == "POST":
        # Serializa también los envíos antiguos sin metadatos de borrador.
        Paciente.objects.select_for_update().only("pk").get(pk=paciente.pk, empresa=empresa)
    if formulario_antecedentes_app and request.method in {"GET", "HEAD"}:
        antecedente = antecedente_paciente_app(empresa, paciente)
        form = AntecedenteAdicionalPacienteForm(instance=antecedente, prefix="antecedente_adicional")
        return render_antecedentes_app(request, empresa, paciente, form, antecedente)
    if formulario_especial_app and request.method in {"GET", "HEAD"}:
        return render_historia_especial_app(
            request, empresa, paciente, formulario_especial_app,
            formulario_historia_especial_app(empresa, formulario_especial_app, usuario=request.user),
        )
    if not formulario_antecedentes_app and not formulario_especial_app:
        permiso_lectura = "puede_ver_historia_clinica" if rol_clinico_granular(request.user, empresa) else "puede_expediente_clinico"
        puede_leer_historial = request.user.tiene_permiso_erp(permiso_lectura, empresa)
        if rol_clinico_v2(request.user, empresa):
            puede_leer_historial = puede_leer_historial or any(
                request.user.tiene_permiso_erp(permiso, empresa)
                for permiso in ("puede_ver_antecedentes_clinicos", "puede_ver_examen_fisico", "puede_ver_diagnosticos")
            ) or any(_puede_historia_tipo(request.user, empresa, tipo) for tipo, _nombre in HistoriaClinicaEspecialidad.TIPO_CHOICES)
        if not puede_leer_historial:
            raise PermissionDenied("No tiene permiso para consultar el historial clínico.")
    if not formulario_antecedentes_app and not formulario_especial_app:
        validar_historias_lectura_app(request, empresa, paciente)
    secciones_validas = {
        "completa", "motivo_consulta", "funciones_organicas", "examen_fisico",
        "antecedentes", "diagnostico", "plan_tratamiento", "tricopigmentacion",
        "especialidad", "datos_generales",
    }
    seccion_activa = (request.GET.get("seccion") or "completa").strip().lower()
    if seccion_activa not in secciones_validas:
        seccion_activa = "completa"
    if seccion_activa == "datos_generales" and datos_paciente_limitados(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar datos generales del paciente.")
    tipo_enfoque = (request.GET.get("tipo") or "").strip()
    tipos_validos = dict(HistoriaClinicaEspecialidad.TIPO_CHOICES)
    tipo_post = request.POST.get("tipo_historia") if request.method == "POST" else None
    profesional_usuario = _profesional_predeterminado_usuario(empresa, request.user)
    permisos_granulares = bool(rol_clinico_granular(request.user, empresa))
    permisos_v2 = bool(rol_clinico_v2(request.user, empresa))
    puede_editar_antecedentes = request.user.tiene_permiso_erp(
        "puede_editar_antecedentes_clinicos" if permisos_v2 else (
            "puede_editar_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ),
        empresa,
    )
    puede_ver_antecedentes = request.user.tiene_permiso_erp(
        "puede_ver_antecedentes_clinicos" if permisos_v2 else (
            "puede_ver_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ), empresa,
    )
    puede_ver_examen = request.user.tiene_permiso_erp(
        "puede_ver_examen_fisico" if permisos_v2 else (
            "puede_ver_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ), empresa,
    )
    puede_editar_examen = request.user.tiene_permiso_erp(
        "puede_editar_examen_fisico" if permisos_v2 else (
            "puede_editar_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ), empresa,
    )
    puede_ver_diagnosticos = request.user.tiene_permiso_erp(
        "puede_ver_diagnosticos" if permisos_v2 else (
            "puede_ver_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ), empresa,
    )
    puede_editar_diagnosticos = request.user.tiene_permiso_erp(
        "puede_editar_diagnosticos" if permisos_v2 else (
            "puede_editar_historia_clinica" if permisos_granulares else "puede_expediente_clinico"
        ), empresa,
    )
    puede_ver_evaluacion = _puede_historia_tipo(request.user, empresa, "evaluacion_integral")
    puede_editar_evaluacion = _puede_historia_tipo(request.user, empresa, "evaluacion_integral", editar=True)
    puede_ver_tricopigmentacion = _puede_historia_tipo(request.user, empresa, "tricopigmentacion")
    puede_editar_tricopigmentacion = _puede_historia_tipo(
        request.user, empresa, "tricopigmentacion", editar=True
    )
    if permisos_v2:
        permiso_seccion = {
            "antecedentes": puede_ver_antecedentes or puede_editar_antecedentes,
            "funciones_organicas": puede_ver_evaluacion or puede_editar_evaluacion,
            "examen_fisico": puede_ver_examen or puede_editar_examen,
            "diagnostico": puede_ver_diagnosticos or puede_editar_diagnosticos,
            "tricopigmentacion": puede_ver_tricopigmentacion or puede_editar_tricopigmentacion,
        }.get(seccion_activa, True)
        if not permiso_seccion:
            raise PermissionDenied("No tiene permiso para consultar esta sección clínica.")
    antecedente_adicional = None
    if formulario_antecedentes_app:
        antecedente_adicional = antecedente_paciente_app(empresa, paciente)
    elif not formulario_especial_app and (puede_ver_antecedentes or puede_editar_antecedentes):
        antecedente_adicional = (
            AntecedenteAdicionalPaciente.objects.filter(empresa=empresa, paciente=paciente)
            .select_related("profesional", "actualizado_por").first()
        )
    antecedente_adicional_form = AntecedenteAdicionalPacienteForm(
        instance=antecedente_adicional,
        prefix="antecedente_adicional",
    )
    puede_eliminar_notas_clinicas = _es_dueno_erp(request.user)
    evaluacion_form = None
    funciones_form = None
    examen_form = None
    tricopigmentacion_form = None
    if request.method == "POST" and request.POST.get("accion") == "guardar_antecedente_adicional":
        if not puede_editar_antecedentes:
            raise PermissionDenied("No tiene permiso para editar la historia clínica.")
        antecedente_adicional_form = AntecedenteAdicionalPacienteForm(
            request.POST,
            instance=antecedente_adicional,
            prefix="antecedente_adicional",
        )
        if antecedente_adicional_form.is_valid():
            texto_nuevo = antecedente_adicional_form.cleaned_data["contenido"]
            _antecedente, cambio_guardado = _guardar_antecedentes_adicionales(
                empresa, paciente, texto_nuevo, request.user, profesional_usuario,
            )
            if cambio_guardado:
                messages.success(request, "Antecedentes adicionales actualizados correctamente.")
            else:
                messages.info(request, "No hay cambios nuevos en los antecedentes adicionales.")
            if formulario_antecedentes_app:
                return volver_antecedentes_app(request, empresa, paciente)
            destino = reverse(
                "clinica_historial_clinico_consolidado",
                args=[empresa.slug, paciente.id],
            )
            return redirect(f"{destino}?seccion=antecedentes#antecedentes-adicionales")
        seccion_activa = "antecedentes"
        messages.error(request, "Revise el texto de antecedentes adicionales.")
        if formulario_antecedentes_app:
            return render_antecedentes_app(request, empresa, paciente, antecedente_adicional_form, antecedente_adicional)
    if request.method == "POST" and request.POST.get("accion") == "eliminar_historia":
        if not puede_eliminar_notas_clinicas:
            messages.error(request, "Solo el dueño del ERP puede eliminar notas clínicas guardadas.")
            return redirect("clinica_historial_clinico_consolidado", empresa_slug=empresa.slug, paciente_id=paciente.id)
        historia = get_object_or_404(
            HistoriaClinicaEspecialidad,
            id=request.POST.get("historia_id"),
            empresa=empresa,
            paciente=paciente,
        )
        if not _puede_historia_tipo(request.user, empresa, historia.tipo, editar=True):
            raise PermissionDenied("No tiene permiso para eliminar notas de esta especialidad.")
        tipo_nombre = historia.get_tipo_display()
        historia.delete()
        messages.success(request, f"Nota clínica de {tipo_nombre} eliminada correctamente.")
        return redirect("clinica_historial_clinico_consolidado", empresa_slug=empresa.slug, paciente_id=paciente.id)
    if request.method == "POST" and request.POST.get("accion") == "editar_texto_historia":
        historia = get_object_or_404(
            HistoriaClinicaEspecialidad,
            id=request.POST.get("historia_id"),
            empresa=empresa,
            paciente=paciente,
        )
        if not _puede_historia_tipo(request.user, empresa, historia.tipo, editar=True):
            raise PermissionDenied("No tiene permiso para editar esta nota clínica.")
        if historia.bloqueada:
            messages.error(request, "Esta nota finalizada está bloqueada y no puede modificarse.")
            return redirect("clinica_historial_clinico_consolidado", empresa_slug=empresa.slug, paciente_id=paciente.id)
        texto = (request.POST.get("texto_historia") or "").strip()
        if historia.tipo in {"enfermeria", "terapias", "camara_hiperbarica"}:
            historia.observaciones = texto
        else:
            from .specialty_plans import actualizar_plan_compartido

            plan_anterior = historia.plan_tratamiento
            historia.plan_tratamiento = texto
            actualizar_plan_compartido(historia, plan_anterior=plan_anterior)
        asignar_autoria_clinica(historia, empresa, request.user)
        try:
            historia.save()
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc))
        else:
            messages.success(request, f"Texto de {historia.get_tipo_display()} actualizado correctamente.")
        return redirect("clinica_historial_clinico_consolidado", empresa_slug=empresa.slug, paciente_id=paciente.id)
    acciones_evaluacion = {
        "guardar_evaluacion_integral": (None, "evaluacion"),
        "guardar_funciones_organicas": ("funciones_organicas", "funciones"),
        "guardar_examen_fisico": ("examen_fisico", "examen"),
    }
    accion_evaluacion = acciones_evaluacion.get(request.POST.get("accion")) if request.method == "POST" else None
    if accion_evaluacion:
        seccion_formulario, prefijo_formulario = accion_evaluacion
        permiso_evaluacion = (
            puede_editar_examen
            if seccion_formulario == "examen_fisico"
            else _puede_historia_tipo(request.user, empresa, "evaluacion_integral", editar=True)
        )
        if not permiso_evaluacion:
            raise PermissionDenied("No tiene permiso para registrar esta sección clínica.")
        evaluacion_form = EvaluacionClinicaIntegralForm(
            request.POST,
            empresa=empresa,
            usuario=request.user,
            prefix=prefijo_formulario,
            seccion=seccion_formulario,
        )
        if seccion_formulario == "funciones_organicas":
            funciones_form = evaluacion_form
            seccion_activa = "funciones_organicas"
        elif seccion_formulario == "examen_fisico":
            examen_form = evaluacion_form
            seccion_activa = "examen_fisico"
        if evaluacion_form.is_valid():
            historia = _guardar_captura_historia_especial(
                evaluacion_form, empresa, paciente, request.user, profesional_usuario,
            )
            if seccion_formulario == "funciones_organicas":
                mensaje = "Funciones orgánicas guardadas correctamente."
            elif seccion_formulario == "examen_fisico":
                mensaje = "Examen físico guardado correctamente."
            else:
                mensaje = "Funciones orgánicas y examen físico guardados correctamente."
            messages.success(request, mensaje)
            if formulario_especial_app:
                return volver_historia_especial_app(request, empresa, paciente, formulario_especial_app)
            destino = reverse("clinica_historial_clinico_consolidado", args=[empresa.slug, paciente.id])
            if seccion_formulario:
                destino += f"?seccion={seccion_formulario}"
            return redirect(destino)
        messages.error(request, "Revise los campos de la sección clínica.")
        if formulario_especial_app:
            return render_historia_especial_app(request, empresa, paciente, formulario_especial_app, evaluacion_form)
    if request.method == "POST" and request.POST.get("accion") == "guardar_tricopigmentacion":
        if not _puede_historia_tipo(request.user, empresa, "tricopigmentacion", editar=True):
            raise PermissionDenied("No tiene permiso para registrar tricopigmentación.")
        tricopigmentacion_form = TricopigmentacionForm(
            request.POST,
            empresa=empresa,
            usuario=request.user,
            prefix="tricopigmentacion",
        )
        if tricopigmentacion_form.is_valid():
            historia = _guardar_captura_historia_especial(
                tricopigmentacion_form, empresa, paciente, request.user, profesional_usuario,
                tipo="tricopigmentacion",
            )
            messages.success(request, "Control de tricopigmentación guardado correctamente.")
            if formulario_especial_app:
                return volver_historia_especial_app(request, empresa, paciente, formulario_especial_app)
            return redirect("clinica_historial_clinico_consolidado", empresa_slug=empresa.slug, paciente_id=paciente.id)
        messages.error(request, "Revise los campos del control de Tricopigmentación.")
        if formulario_especial_app:
            return render_historia_especial_app(request, empresa, paciente, formulario_especial_app, tricopigmentacion_form)
    if request.method == "POST" and tipo_post in tipos_validos:
        if not _puede_historia_tipo(request.user, empresa, tipo_post, crear=True):
            raise PermissionDenied("No tiene permiso para registrar esta especialidad clínica.")
        form_inline = HistoriaClinicaEspecialidadForm(
            request.POST,
            empresa=empresa,
            usuario=request.user,
            tipo=tipo_post,
            seccion=seccion_activa,
            paciente=paciente,
            puede_editar_respuestas_base=_puede_historia_tipo(request.user, empresa, tipo_post, editar=True),
            puede_ver_respuestas_base=_puede_historia_tipo(request.user, empresa, tipo_post),
            prefix=f"historia_{tipo_post}",
        )
        if form_inline.is_valid():
            historia = form_inline.save(commit=False)
            historia.empresa = empresa
            historia.paciente = paciente
            historia.tipo = tipo_post
            historia.creado_por = request.user
            historia.actualizado_por = request.user
            historia.save()
            _guardar_clasificacion_alopecia(historia, form_inline, request.user)
            _actualizar_sexo_paciente_desde_capilar(paciente, form_inline)
            messages.success(request, f"Nota de {historia.get_tipo_display()} guardada en la historia clinica completa.")
            destino = reverse("clinica_historial_clinico_consolidado", args=[empresa.slug, paciente.id])
            if seccion_activa != "completa":
                destino += f"?seccion={seccion_activa}"
                if tipo_enfoque:
                    destino += f"&tipo={tipo_enfoque}"
            return redirect(destino)
        messages.error(request, f"Revise los campos marcados en {tipos_validos[tipo_post]}.")
    else:
        form_inline = None
    puede_ver_formularios_paciente = request.user.tiene_permiso_erp(
        "puede_ver_historia_clinica" if permisos_granulares else "puede_expediente_clinico", empresa,
    ) or (permisos_v2 and (
        puede_ver_antecedentes or puede_ver_examen or puede_ver_evaluacion
        or request.user.tiene_permiso_erp("puede_ver_datos_generales_paciente", empresa)
    ))
    preconsultas = list(
        paciente.preconsultas.filter(empresa=empresa, estado="completada")
        .select_related("creada_por", "cita")
        .order_by(F("fecha_completada").desc(nulls_last=True), "-fecha_creacion", "-id")
    ) if puede_ver_formularios_paciente else []
    historias = list(
        paciente.historias_especialidad.filter(empresa=empresa).select_related("profesional", "creado_por", "actualizado_por")
        .order_by("-fecha_atencion", "-id")
    )
    if permisos_v2:
        historias = [
            historia for historia in historias
            if _puede_historia_tipo(request.user, empresa, historia.tipo)
        ]
        for historia in historias:
            if not puede_ver_antecedentes:
                historia.antecedentes = ""
                historia.historia_enfermedad_actual = ""
            if not puede_ver_examen:
                historia.signos_vitales = ""
                historia.examen_fisico = ""
            if not puede_ver_diagnosticos:
                historia.diagnostico = ""
                historia.analisis_clinico = ""
    historias_evaluacion = [historia for historia in historias if historia.tipo == "evaluacion_integral"]
    historias_tricopigmentacion = [historia for historia in historias if historia.tipo == "tricopigmentacion"]
    for historia in historias_evaluacion:
        datos = historia.datos_especialidad if isinstance(historia.datos_especialidad, dict) else {}
        funciones = datos.get("funciones_organicas", {}) or {}
        examen = datos.get("examen_fisico", {}) or {}
        historia.funciones_generales_registradas = datos.get("funciones_generales", "")
        historia.funciones_registradas = [
            {
                "label": etiqueta,
                "estado": (funciones.get(codigo, {}) or {}).get("estado", ""),
                "detalle": (funciones.get(codigo, {}) or {}).get("detalle", ""),
            }
            for codigo, etiqueta in FUNCIONES_ORGANICAS_SISTEMAS
        ]
        historia.examen_registrado = [
            {"label": etiqueta, "value": examen.get(codigo, "")}
            for codigo, etiqueta in EXAMEN_FISICO_CAMPOS
            if examen.get(codigo)
        ]
    historias_funciones = [
        historia for historia in historias_evaluacion
        if historia.funciones_generales_registradas
        or any(item["estado"] or item["detalle"] for item in historia.funciones_registradas)
    ]
    historias_examen = [
        historia for historia in historias_evaluacion
        if historia.examen_fisico or historia.examen_registrado
    ]
    etiquetas_tricopigmentacion = {
        "numero_sesion": "Número de sesión",
        "zona_tratada": "Zona tratada",
        "pigmento": "Pigmento / color",
        "marca_lote": "Marca y lote",
        "tecnica": "Técnica aplicada",
        "aguja_cartucho": "Aguja / cartucho",
        "proxima_sesion": "Próxima sesión",
    }
    for historia in historias_tricopigmentacion:
        datos = historia.datos_especialidad if isinstance(historia.datos_especialidad, dict) else {}
        historia.datos_tricopigmentacion = [
            {"label": etiqueta, "value": datos.get(codigo, "")}
            for codigo, etiqueta in etiquetas_tricopigmentacion.items()
            if datos.get(codigo)
        ]
    ahora = timezone.now()
    citas_proximas_qs = (
        paciente.citas.exclude(estado="cancelada")
        .filter(fecha_hora__gte=ahora)
        .select_related("profesional", "servicio")
        .order_by("fecha_hora")
    )
    total_citas_proximas = citas_proximas_qs.count()
    citas_proximas = list(citas_proximas_qs[:5])
    paciente.telefono_accion = apply_phone_prefix(
        paciente.whatsapp or paciente.telefono or "",
        paciente.prefijo_telefono,
    )
    nombres = [parte for parte in (paciente.nombre or "").split() if parte]
    paciente.iniciales_resumen = "".join(
        parte[0].upper() for parte in nombres[:2]
    ) or "P"
    resumen_operativo = {
        "proxima_cita": citas_proximas[0] if citas_proximas else None,
        "citas_proximas": total_citas_proximas,
        "tratamientos_activos": paciente.tratamientos.filter(
            estado__in=["planificado", "en_proceso"]
        ).count(),
        "examenes": ExamenPaciente.objects.filter(empresa=empresa, paciente=paciente).count(),
        "consentimientos": ConsentimientoClinico.objects.filter(
            empresa=empresa,
            paciente=paciente,
        ).count(),
        "evoluciones": PacienteFotoEvolucion.objects.filter(
            empresa=empresa,
            paciente=paciente,
        ).count(),
    }
    bloques_preconsulta = [
        {
            "preconsulta": preconsulta,
            "secciones": _secciones_preconsulta_usuario(preconsulta, request.user, empresa),
            "registro_inicial_pendiente": registro_inicial_sin_historia(preconsulta),
            "registro_interno": isinstance(preconsulta.datos_generales, dict)
            and preconsulta.datos_generales.get("registro_interno") is True,
        }
        for preconsulta in preconsultas
    ]
    bloques_preconsulta = [bloque for bloque in bloques_preconsulta if bloque["secciones"]]
    def bloques_de_seccion(*claves):
        resultado = []
        for bloque in bloques_preconsulta:
            secciones = [seccion for seccion in bloque["secciones"] if seccion.get("clave") in claves]
            if secciones:
                resultado.append({**bloque, "secciones": secciones})
        return resultado

    bloques_motivo = bloques_de_seccion("motivo_consulta")
    bloques_antecedentes = bloques_de_seccion("antecedentes", "habitos", "familiares", "consentimiento")
    bloques_datos_generales = bloques_de_seccion("datos_generales")
    bloques_funciones_preconsulta = bloques_de_seccion("funciones_organicas")
    bloques_examen_preconsulta = bloques_de_seccion("examen_fisico")
    if permisos_v2 and not puede_ver_antecedentes:
        bloques_antecedentes = []
    if seccion_activa == "motivo_consulta":
        bloques_preconsulta_enfoque = bloques_motivo
        informacion_titulo = "Motivo de consulta"
        informacion_descripcion = "Motivo y procedimientos de interés reportados por el paciente."
    elif seccion_activa == "antecedentes":
        bloques_preconsulta_enfoque = bloques_antecedentes
        informacion_titulo = "Antecedentes"
        informacion_descripcion = "Antecedentes, alergias, medicamentos, hábitos y riesgos clínicos."
    elif seccion_activa == "funciones_organicas":
        bloques_preconsulta_enfoque = bloques_funciones_preconsulta
        informacion_titulo = "Funciones Orgánicas"
        informacion_descripcion = "Respuestas del paciente sobre sus funciones orgánicas."
    elif seccion_activa == "examen_fisico":
        bloques_preconsulta_enfoque = bloques_examen_preconsulta
        informacion_titulo = "Examen Físico"
        informacion_descripcion = "Mediciones declaradas por el paciente en su consulta."
    elif seccion_activa == "datos_generales":
        bloques_preconsulta_enfoque = bloques_datos_generales
        informacion_titulo = "Datos generales declarados"
        informacion_descripcion = "Datos recibidos con cada formulario, conservados por consulta."
    elif seccion_activa == "especialidad":
        bloques_preconsulta_enfoque = bloques_preconsulta
        informacion_titulo = "Respuestas recibidas del paciente"
        informacion_descripcion = "Formulario respondido por el paciente para consultar durante la atención de esta especialidad."
    elif seccion_activa == "completa":
        bloques_preconsulta_enfoque = bloques_preconsulta
        informacion_titulo = "Formulario clínico recibido"
        informacion_descripcion = "Motivo, antecedentes y respuestas clínicas del paciente."
    else:
        bloques_preconsulta_enfoque = []
        informacion_titulo = "Respuestas del paciente"
        informacion_descripcion = "Respuestas recibidas para esta sección del historial."
    tipos = []
    ahora = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
    for codigo, nombre in HistoriaClinicaEspecialidad.TIPO_CHOICES:
        if codigo in {"evaluacion_integral", "tricopigmentacion", "camara_hiperbarica", "terapias_postquirurgicas"}:
            continue
        if seccion_activa == "especialidad" and tipo_enfoque and codigo != tipo_enfoque:
            continue
        puede_ver_tipo = _puede_historia_tipo(request.user, empresa, codigo)
        puede_editar_tipo = _puede_historia_tipo(request.user, empresa, codigo, editar=True)
        puede_crear_tipo = _puede_historia_tipo(request.user, empresa, codigo, crear=True)
        if permisos_v2 and not (puede_ver_tipo or puede_editar_tipo or puede_crear_tipo):
            continue
        historias_tipo = [historia for historia in historias if historia.tipo == codigo]
        for historia in historias_tipo:
            historia.formulario_texto = TextoHistoriaClinicaForm(initial={
                "texto_historia": historia.plan_tratamiento or historia.observaciones or "",
            })
        initial_formulario = {"fecha_atencion": ahora}
        formulario = (
            form_inline
            if form_inline is not None and tipo_post == codigo
            else HistoriaClinicaEspecialidadForm(
                empresa=empresa,
                usuario=request.user,
                tipo=codigo,
                seccion=seccion_activa,
                paciente=paciente,
                puede_editar_respuestas_base=puede_editar_tipo,
                puede_ver_respuestas_base=puede_ver_tipo,
                prefix=f"historia_{codigo}",
                initial=initial_formulario,
            )
        )
        tipos.append({
            "codigo": codigo,
            "nombre": nombre,
            "historias": historias_tipo,
            "preconsultas": [preconsulta for preconsulta in preconsultas if preconsulta.tipo == codigo],
            "form": formulario,
            "puede_editar": puede_editar_tipo,
            "puede_crear": puede_crear_tipo,
        })
    if evaluacion_form is None:
        evaluacion_initial = {"fecha_atencion": ahora}
        evaluacion_form = EvaluacionClinicaIntegralForm(
            empresa=empresa,
            usuario=request.user,
            prefix="evaluacion",
            initial=evaluacion_initial,
        )
    if funciones_form is None:
        funciones_initial = {"fecha_atencion": ahora}
        funciones_form = EvaluacionClinicaIntegralForm(
            empresa=empresa,
            usuario=request.user,
            prefix="funciones",
            seccion="funciones_organicas",
            initial=funciones_initial,
        )
    if examen_form is None:
        examen_initial = {"fecha_atencion": ahora}
        examen_form = EvaluacionClinicaIntegralForm(
            empresa=empresa,
            usuario=request.user,
            prefix="examen",
            seccion="examen_fisico",
            initial=examen_initial,
        )
    if tricopigmentacion_form is None:
        tricopigmentacion_initial = {"fecha_atencion": ahora}
        tricopigmentacion_form = TricopigmentacionForm(
            empresa=empresa,
            usuario=request.user,
            prefix="tricopigmentacion",
            initial=tricopigmentacion_initial,
        )
    evaluacion_funciones_form = [
        {
            "label": etiqueta,
            "estado": funciones_form[f"funcion_{codigo}"],
            "detalle": funciones_form[f"funcion_{codigo}_detalle"],
        }
        for codigo, etiqueta in FUNCIONES_ORGANICAS_SISTEMAS
    ]
    evaluacion_examen_form = [
        examen_form[f"examen_{codigo}"]
        for codigo, _etiqueta in EXAMEN_FISICO_CAMPOS
    ]
    programa_camara = (
        ProgramaCamaraHiperbarica.objects.filter(empresa=empresa, paciente=paciente)
        .prefetch_related("sesiones")
        .order_by("-activo", "-fecha_creacion", "-id")
        .first()
    )
    programa_postquirurgico = (
        ProgramaTerapiaPostQuirurgica.objects.filter(empresa=empresa, paciente=paciente)
        .prefetch_related("sesiones")
        .order_by("-activo", "-fecha_creacion", "-id")
        .first()
    )
    historial_antecedente_adicional = (
        antecedente_adicional.historial.select_related("profesional", "usuario").all()
        if antecedente_adicional and puede_ver_antecedentes
        else AntecedenteAdicionalHistorial.objects.none()
    )
    if permisos_v2 and not puede_ver_antecedentes:
        antecedente_adicional = None
    return render_pacientes_app(
        request,
        empresa,
        "clinica/historial_clinico_consolidado.html",
        "clinica/mobile_patient_history.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "tipos": tipos,
            "historias": historias,
            "preconsultas": preconsultas,
            "bloques_preconsulta": bloques_preconsulta,
            "alerta_condiciones": alerta_condiciones_paciente(request.user, empresa, paciente),
            **contexto_estado_historia(empresa, paciente),
            "bloques_motivo": bloques_motivo,
            "bloques_antecedentes": bloques_antecedentes,
            "bloques_datos_generales": bloques_datos_generales,
            "bloques_funciones_preconsulta": bloques_funciones_preconsulta,
            "bloques_examen_preconsulta": bloques_examen_preconsulta,
            "bloques_preconsulta_enfoque": bloques_preconsulta_enfoque,
            "informacion_titulo": informacion_titulo,
            "informacion_descripcion": informacion_descripcion,
            "seccion_activa": seccion_activa,
            "tipo_enfoque": tipo_enfoque,
            "evaluacion_form": evaluacion_form,
            "funciones_form": funciones_form,
            "examen_form": examen_form,
            "historias_evaluacion": historias_evaluacion,
            "historias_funciones": historias_funciones,
            "historias_examen": historias_examen,
            "funciones_organicas_sistemas": FUNCIONES_ORGANICAS_SISTEMAS,
            "examen_fisico_campos": EXAMEN_FISICO_CAMPOS,
            "evaluacion_funciones_form": evaluacion_funciones_form,
            "evaluacion_examen_form": evaluacion_examen_form,
            "alopecia_hamilton_grados": ALOPECIA_HAMILTON_NORWOOD_GRADOS,
            "alopecia_ludwig_grados": ALOPECIA_LUDWIG_GRADOS,
            "tricopigmentacion_form": tricopigmentacion_form,
            "historias_tricopigmentacion": historias_tricopigmentacion,
            "programa_camara": programa_camara,
            "programa_postquirurgico": programa_postquirurgico,
            "puede_eliminar_notas_clinicas": puede_eliminar_notas_clinicas,
            "puede_editar_antecedentes": puede_editar_antecedentes,
            "puede_ver_antecedentes": puede_ver_antecedentes,
            "puede_ver_examen": puede_ver_examen,
            "puede_editar_examen": puede_editar_examen,
            "puede_ver_diagnosticos": puede_ver_diagnosticos,
            "puede_editar_diagnosticos": puede_editar_diagnosticos,
            "puede_ver_evaluacion": puede_ver_evaluacion,
            "puede_editar_evaluacion": puede_editar_evaluacion,
            "puede_ver_tricopigmentacion": puede_ver_tricopigmentacion,
            "puede_editar_tricopigmentacion": puede_editar_tricopigmentacion,
            "antecedente_adicional": antecedente_adicional,
            "antecedente_adicional_form": antecedente_adicional_form,
            "historial_antecedente_adicional": historial_antecedente_adicional,
            "resumen_operativo": resumen_operativo,
            "eventos": paciente.eventos_expediente.select_related("profesional", "creado_por")[:50]
            if es_pacientes_app(request, empresa) and request.user.tiene_permiso_erp(
                "puede_ver_historia_clinica" if permisos_granulares else "puede_expediente_clinico", empresa,
            ) else [],
            "mobile_history_types": [
                {"codigo": codigo, "nombre": nombre} for codigo, nombre in HistoriaClinicaEspecialidad.TIPO_CHOICES
            ] if es_pacientes_app(request, empresa) else [],
            "mobile_history_notes": notas_historia_app(
                [historia for historia in historias if seccion_activa != "especialidad" or not tipo_enfoque or historia.tipo == tipo_enfoque]
            ) if es_pacientes_app(request, empresa) else [],
        },
    )


def _conflicto_control_especial(modelo, programa, numeros, sesion=None, *, fase=None):
    numeros = {numero for numero in numeros if numero}
    if not programa or not numeros:
        return None
    consulta = modelo.objects.filter(programa=programa).filter(
        Q(numero_sesion__in=numeros) | Q(numero_sesion_adicional__in=numeros)
    )
    if fase is not None:
        consulta = consulta.filter(fase=fase)
    if sesion:
        consulta = consulta.exclude(pk=sesion.pk)
    return consulta.first()


def _guardar_control_especial_formularios(programa_form, sesion_form, empresa, paciente, tipo, usuario, *, finalizar=False):
    """Mismo guardado del control directo, compartido con el cliente nativo."""
    with transaction.atomic():
        programa_guardado = programa_form.save(commit=False)
        programa_guardado.empresa = empresa
        programa_guardado.paciente = paciente
        if not programa_guardado.pk:
            programa_guardado.creado_por = usuario
        programa_guardado.actualizado_por = usuario
        if tipo == "terapias_postquirurgicas":
            programa_guardado.sesiones_habilitadas = max(
                programa_guardado.sesiones_habilitadas,
                sesion_form.cleaned_data["numero_sesion"],
                sesion_form.cleaned_data.get("numero_sesion_adicional") or 0,
                30,
            )
        programa_guardado.save()
        sesion_guardada = sesion_form.save(commit=False)
        sesion_guardada.programa = programa_guardado
        sesion_guardada.empresa = empresa
        sesion_guardada.paciente = paciente
        sesion_guardada.cita = None
        sesion_guardada.estado = "finalizada" if finalizar else "borrador"
        if not sesion_guardada.pk:
            sesion_guardada.creado_por = usuario
        sesion_guardada.actualizado_por = usuario
        sesion_guardada.save()
    return programa_guardado, sesion_guardada


def _agregar_cupo_terapia_postquirurgica(empresa, paciente, programa_id, usuario):
    """Conservar el incremento original; no genera una sesión clínica vacía."""
    with transaction.atomic():
        programa = ProgramaTerapiaPostQuirurgica.objects.select_for_update().filter(
            id=programa_id, empresa=empresa, paciente=paciente
        ).first()
        if programa is None:
            programa = ProgramaTerapiaPostQuirurgica.objects.create(
                empresa=empresa, paciente=paciente, sesiones_habilitadas=30,
                creado_por=usuario, actualizado_por=usuario,
            )
        programa.sesiones_habilitadas = max(30, programa.sesiones_habilitadas) + 1
        programa.actualizado_por = usuario
        programa.save(update_fields=["sesiones_habilitadas", "actualizado_por", "fecha_actualizacion"])
    return programa


@login_required
@clinical_workflow_view
def registrar_control_especial_desde_historial(request, empresa_slug, paciente_id, tipo):
    """Registra cámara o terapia directamente en el expediente, sin exigir cita."""
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_app(request, empresa, tipo)
    _requiere_interfaz_clinica(empresa)
    if not request.user.puede_acceder_empresa(empresa):
        raise PermissionDenied("No tiene acceso a esta empresa.")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    validar_seleccion_control_app(request, empresa, paciente, tipo)
    configuraciones = {
        "camara_hiperbarica": {
            "nombre": "Cámara Hiperbárica",
            "maximo": 22,
            "programa_modelo": ProgramaCamaraHiperbarica,
            "sesion_modelo": SesionCamaraHiperbarica,
            "programa_form": ProgramaCamaraHiperbaricaForm,
            "sesion_form": SesionCamaraHiperbaricaForm,
        },
        "terapias_postquirurgicas": {
            "nombre": "Terapias Post Quirúrgicas",
            "maximo": 30,
            "programa_modelo": ProgramaTerapiaPostQuirurgica,
            "sesion_modelo": SesionTerapiaPostQuirurgica,
            "programa_form": ProgramaTerapiaPostQuirurgicaForm,
            "sesion_form": SesionTerapiaPostQuirurgicaForm,
        },
    }
    config = configuraciones.get(tipo)
    if not config:
        raise Http404("Control clínico no válido.")

    ProgramaModelo = config["programa_modelo"]
    SesionModelo = config["sesion_modelo"]
    programas = ProgramaModelo.objects.filter(empresa=empresa, paciente=paciente).order_by(
        "-activo", "-fecha_creacion", "-id"
    )
    programa_id = (request.POST.get("programa_id") or request.GET.get("programa") or "").strip()
    programa = programas.filter(id=programa_id).first() if programa_id else programas.first()
    sesion_id = (request.POST.get("sesion_id") or "").strip()
    sesion = SesionModelo.objects.filter(id=sesion_id, empresa=empresa, paciente=paciente).first() if sesion_id else None
    numero_get = (request.GET.get("sesion") or "").strip()
    fase_get = (request.GET.get("fase") or "").strip()
    if not sesion and numero_get.isdigit() and programa:
        numero = int(numero_get)
        consulta_sesion = programa.sesiones.filter(
            Q(numero_sesion=numero) | Q(numero_sesion_adicional=numero)
        )
        if tipo == "terapias_postquirurgicas" and fase_get in {"1", "2"}:
            consulta_sesion = consulta_sesion.filter(fase=int(fase_get))
        sesion = consulta_sesion.first()
    if sesion:
        programa = sesion.programa

    finalizar = request.method == "POST" and request.POST.get("accion") == "finalizar"
    inicial = {}
    es_terapia_post = tipo == "terapias_postquirurgicas"
    if not sesion and numero_get.isdigit() and int(numero_get) >= 1 and (
        es_terapia_post or int(numero_get) <= config["maximo"]
    ):
        inicial["numero_sesion"] = int(numero_get)
    if es_terapia_post and not sesion and fase_get in {"1", "2"}:
        inicial["fase"] = int(fase_get)
    programa_form = config["programa_form"](request.POST or None, instance=programa)
    sesion_form = config["sesion_form"](
        request.POST or None,
        instance=sesion,
        initial=inicial,
        finalizar=finalizar,
        bloqueada=bool(sesion and sesion.bloqueada),
    )

    if request.method == "POST":
        if sesion and sesion.bloqueada:
            messages.warning(request, "La sesión finalizada está bloqueada y no puede modificarse.")
        else:
            programa_valido = programa_form.is_valid()
            sesion_valida = sesion_form.is_valid()
            if programa_valido and sesion_valida:
                programa_actual = programa or ProgramaModelo.objects.filter(
                    empresa=empresa, paciente=paciente, activo=True
                ).first()
                conflicto = _conflicto_control_especial(
                    SesionModelo,
                    programa_actual,
                    (
                        sesion_form.cleaned_data["numero_sesion"],
                        sesion_form.cleaned_data.get("numero_sesion_adicional"),
                    ),
                    sesion,
                    fase=sesion_form.cleaned_data.get("fase") if es_terapia_post else None,
                )
                if conflicto:
                    sesion_form.add_error(
                        "numero_sesion_adicional",
                        "Una de las sesiones seleccionadas ya está registrada en este programa.",
                    )
                    sesion_valida = False
            if programa_valido and sesion_valida:
                programa_guardado, sesion_guardada = _guardar_control_especial_formularios(
                    programa_form, sesion_form, empresa, paciente, tipo, request.user, finalizar=finalizar,
                )
                numeros = [sesion_guardada.numero_sesion]
                if sesion_guardada.numero_sesion_adicional:
                    numeros.append(sesion_guardada.numero_sesion_adicional)
                messages.success(
                    request,
                    f"Registro de sesión {' y '.join(map(str, numeros))} guardado correctamente.",
                )
                if es_pacientes_app(request, empresa):
                    return volver_control_app(request, empresa, paciente, tipo, programa_guardado, sesion_guardada,
                                              sesion_guardada.fase if es_terapia_post else None)
                destino = url_lectura_expediente_limitado(request, empresa, paciente, tipo)
                if destino:
                    return redirect(destino)
                destino = reverse("clinica_crear_historia_especialidad", args=[empresa.slug, paciente.id, tipo])
                fase_destino = f"&fase={sesion_guardada.fase}" if es_terapia_post else ""
                return redirect(f"{destino}?programa={programa_guardado.id}{fase_destino}")

    historial = list(
        programa.sesiones.select_related("cita", "creado_por", "actualizado_por") if programa else []
    )
    fase_solicitada = (request.POST.get("fase") or fase_get) if es_terapia_post else ""
    fase_actual = sesion.fase if es_terapia_post and sesion else (
        int(fase_solicitada) if es_terapia_post and fase_solicitada in {"1", "2"} else 1
    )
    historial_tablero = [
        registro for registro in historial
        if not es_terapia_post or registro.fase == fase_actual
    ]
    por_numero = {
        numero: registro
        for registro in historial_tablero
        for numero in (registro.numero_sesion, registro.numero_sesion_adicional)
        if numero
    }
    numero_actual = None if sesion and sesion.bloqueada else (
        sesion.numero_sesion if sesion else inicial.get("numero_sesion")
    )
    sesiones_habilitadas = (
        max(30, programa.sesiones_habilitadas) if es_terapia_post and programa else config["maximo"]
    )
    tablero = [
        {"numero": numero, "registro": por_numero.get(numero), "actual": numero == numero_actual}
        for numero in range(1, sesiones_habilitadas + 1)
    ]
    completadas = sum(
        len([numero for numero in (registro.numero_sesion, registro.numero_sesion_adicional) if numero])
        for registro in historial_tablero if registro.estado == "finalizada"
    )
    errores = []
    if request.method == "POST":
        for formulario in (programa_form, sesion_form):
            for campo, lista in formulario.errors.items():
                etiqueta = formulario.fields[campo].label if campo in formulario.fields else "Formulario"
                errores.extend(f"{etiqueta}: {mensaje}" for mensaje in lista)

    contexto = {
        "empresa": empresa,
        "paciente_directo": paciente,
        "tipo": tipo,
        "modo_directo_historial": True,
        "programa_id_directo": programa.id if programa else "",
        "sesion_id_directo": sesion.id if sesion else "",
        "numero_sesion_desde_cita": None,
        "fase_terapia_actual": fase_actual,
        "sesiones_terapia_habilitadas": sesiones_habilitadas,
        "paciente_terapia_id": paciente.id,
    }
    if tipo == "camara_hiperbarica":
        contexto.update({
            "programa_camara": programa,
            "programa_camara_form": programa_form,
            "sesion_camara": sesion,
            "sesion_camara_form": sesion_form,
            "historial_camara": historial,
            "tablero_sesiones_camara": tablero,
            "sesiones_camara_completadas": completadas,
            "errores_control_camara": errores,
        })
        return render_control_app(request, empresa, paciente, tipo, "crm/camara_hiperbarica.html", contexto)

    contexto.update({
        "programa_terapia": programa,
        "programa_terapia_form": programa_form,
        "sesion_terapia": sesion,
        "sesion_terapia_form": sesion_form,
        "historial_terapias_post": historial,
        "tablero_sesiones_terapia": tablero,
        "sesiones_terapia_completadas": completadas,
        "errores_terapia_post": errores,
    })
    return render_control_app(request, empresa, paciente, tipo, "crm/terapias_postquirurgicas.html", contexto)


@login_required
@require_POST
def agregar_sesion_terapia_postquirurgica(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_app(request, empresa, "terapias_postquirurgicas")
    _requiere_interfaz_clinica(empresa)
    if not request.user.puede_acceder_empresa(empresa):
        raise PermissionDenied("No tiene acceso a esta empresa.")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    validar_seleccion_control_app(request, empresa, paciente, "terapias_postquirurgicas", agregar=True)
    programa_id = (request.POST.get("programa_id") or "").strip()
    if es_pacientes_app(request, empresa) and not programa_id:
        programa_id = None
    programa = _agregar_cupo_terapia_postquirurgica(empresa, paciente, programa_id, request.user)
    fase = request.POST.get("fase") if request.POST.get("fase") in {"1", "2"} else "1"
    if es_pacientes_app(request, empresa):
        return volver_control_app(request, empresa, paciente, "terapias_postquirurgicas", programa, fase=fase)
    destino = url_lectura_expediente_limitado(request, empresa, paciente, "terapias_postquirurgicas")
    if destino:
        return redirect(destino)
    destino = reverse(
        "clinica_crear_historia_especialidad",
        args=[empresa.slug, paciente.id, "terapias_postquirurgicas"],
    )
    return redirect(f"{destino}?programa={programa.id}&fase={fase}")


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@clinical_workflow_view
@transaction.atomic
def crear_historia_especialidad(request, empresa_slug, paciente_id, tipo):
    from .mobile_clinical_read_scope import validar_historias_lectura_app
    from .specialty_followup_panels import es_seguimiento_control, validar_seguimiento_control, url_tablero_seguimiento

    empresa = _empresa_desde_slug(empresa_slug)
    seguimiento_control = es_seguimiento_control(request, tipo)
    if es_historias_app(request, empresa) and tipo in {"evaluacion_integral", "tricopigmentacion"}:
        autorizar_pacientes_app(request, empresa, "puede_crear_historia_clinica", "puede_expediente_clinico")
        autorizar_historia_especial_app(request, empresa)
        if request.method not in {"GET", "HEAD"}:
            raise PermissionDenied("Registre esta sección desde su formulario móvil autorizado.")
        paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
        return respuesta_pacientes_app(request, empresa, redirect(url_historia_especial_app(empresa, paciente, tipo)))
    if es_historias_app(request, empresa) and tipo in {"camara_hiperbarica", "terapias_postquirurgicas"} and not seguimiento_control:
        autorizar_control_app(request, empresa, tipo, tablero=True)
    else:
        autorizar_historias_app(request, empresa, tipo, seguimiento=seguimiento_control)
    _requiere_interfaz_clinica(empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    if request.method == "POST":
        Paciente.objects.select_for_update().only("pk").get(pk=paciente.pk, empresa=empresa)
    if seguimiento_control:
        validar_seguimiento_control(request, empresa, paciente, tipo)
    elif es_historias_app(request, empresa) and tipo in {"camara_hiperbarica", "terapias_postquirurgicas"}:
        validar_seleccion_control_app(request, empresa, paciente, tipo, tablero=True)
    acceso_granular = bool(rol_clinico_granular(request.user, empresa))
    puede_ver_historia = request.user.tiene_permiso_erp(
        "puede_ver_historia_clinica" if acceso_granular else "puede_expediente_clinico",
        empresa,
    )
    tipos_validos = dict(HistoriaClinicaEspecialidad.TIPO_CHOICES)
    if tipo not in tipos_validos:
        raise Http404("Formulario clinico no valido.")
    if not _puede_historia_tipo(request.user, empresa, tipo, crear=True):
        raise PermissionDenied("No tiene permiso para crear esta clase de historia clínica.")
    if tipo in {"evaluacion_integral", "tricopigmentacion"}:
        ancla = "evaluacion-integral" if tipo == "evaluacion_integral" else "tricopigmentacion"
        destino = reverse(
            "clinica_historial_clinico_consolidado",
            args=[empresa.slug, paciente.id],
        )
        if tipo == "evaluacion_integral":
            return redirect(f"{destino}?seccion=especialidad&tipo=evaluacion_integral#{ancla}")
        return redirect(f"{destino}?seccion=tricopigmentacion#{ancla}")
    if tipo == "camara_hiperbarica" and not seguimiento_control:
        programas = list(
            ProgramaCamaraHiperbarica.objects.filter(
                empresa=empresa,
                paciente=paciente,
            )
            .prefetch_related("sesiones__cita", "sesiones__creado_por", "sesiones__actualizado_por")
            .order_by("-activo", "-fecha_creacion", "-id")
        )
        programa = None
        programa_id = (request.GET.get("programa") or "").strip()
        if programa_id:
            programa = next((item for item in programas if str(item.id) == programa_id), None)
        if programa is None and programas:
            programa = programas[0]

        sesiones = list(programa.sesiones.all()) if programa else []
        sesiones_por_numero = {
            numero: sesion
            for sesion in sesiones
            for numero in (sesion.numero_sesion, sesion.numero_sesion_adicional)
            if numero
        }
        tablero_sesiones = []
        for numero in range(1, 23):
            sesion = sesiones_por_numero.get(numero)
            abrir_url = ""
            if sesion and sesion.cita_id:
                fecha_cita = timezone.localtime(sesion.cita.fecha_hora).date().isoformat()
                abrir_url = (
                    reverse("agenda_camara_hiperbarica", args=[empresa.slug])
                    + f"?fecha={fecha_cita}&control_camara={sesion.cita_id}#documento-camara"
                )
            else:
                abrir_url = reverse(
                    "clinica_registrar_control_especial",
                    args=[empresa.slug, paciente.id, "camara_hiperbarica"],
                ) + f"?sesion={numero}" + (f"&programa={programa.id}" if programa else "")
            tablero_sesiones.append(
                {
                    "numero": numero,
                    "registro": sesion,
                    "abrir_url": abrir_url,
                }
            )

        return render_control_app(
            request, empresa, paciente, tipo,
            "clinica/historia_camara_hiperbarica.html",
            {
                "empresa": empresa,
                "paciente": paciente,
                "tipo": tipo,
                "tipo_nombre": tipos_validos[tipo],
                "programas_camara": programas,
                "programa_camara": programa,
                "tablero_sesiones_camara": tablero_sesiones,
                "sesiones_finalizadas": sum(
                    len([numero for numero in (sesion.numero_sesion, sesion.numero_sesion_adicional) if numero])
                    for sesion in sesiones if sesion.estado == "finalizada"
                ),
                "sesiones_borrador": sum(
                    len([numero for numero in (sesion.numero_sesion, sesion.numero_sesion_adicional) if numero])
                    for sesion in sesiones if sesion.estado == "borrador"
                ),
            },
            tablero=True,
        )
    if tipo == "terapias_postquirurgicas" and not seguimiento_control:
        programas = list(
            ProgramaTerapiaPostQuirurgica.objects.filter(empresa=empresa, paciente=paciente)
            .prefetch_related("sesiones__cita", "sesiones__creado_por", "sesiones__actualizado_por")
            .order_by("-activo", "-fecha_creacion", "-id")
        )
        programa_id = (request.GET.get("programa") or "").strip()
        programa = next((item for item in programas if str(item.id) == programa_id), None) if programa_id else None
        programa = programa or (programas[0] if programas else None)
        sesiones = list(programa.sesiones.all()) if programa else []
        fase_texto = (request.GET.get("fase") or "1").strip()
        fase_actual = int(fase_texto) if fase_texto in {"1", "2"} else 1
        sesiones_fase = [sesion for sesion in sesiones if sesion.fase == fase_actual]
        por_numero = {
            numero: sesion
            for sesion in sesiones_fase
            for numero in (sesion.numero_sesion, sesion.numero_sesion_adicional)
            if numero
        }
        tablero = []
        sesiones_habilitadas = max(30, programa.sesiones_habilitadas) if programa else 30
        for numero in range(1, sesiones_habilitadas + 1):
            sesion = por_numero.get(numero)
            abrir_url = ""
            if sesion and sesion.cita_id:
                fecha = timezone.localtime(sesion.cita.fecha_hora).date().isoformat()
                abrir_url = (
                    reverse("agenda_terapias_postquirurgicas", args=[empresa.slug])
                    + f"?fecha={fecha}&control_terapia={sesion.cita_id}#documento-terapia"
                )
            else:
                abrir_url = reverse(
                    "clinica_registrar_control_especial",
                    args=[empresa.slug, paciente.id, "terapias_postquirurgicas"],
                ) + f"?sesion={numero}&fase={fase_actual}" + (f"&programa={programa.id}" if programa else "")
            tablero.append({"numero": numero, "registro": sesion, "abrir_url": abrir_url})
        return render_control_app(
            request, empresa, paciente, tipo,
            "clinica/historia_terapias_postquirurgicas.html",
            {
                "empresa": empresa, "paciente": paciente, "tipo": tipo,
                "tipo_nombre": tipos_validos[tipo], "programas_terapia": programas,
                "programa_terapia": programa, "tablero_sesiones_terapia": tablero,
                "fase_terapia_actual": fase_actual,
                "sesiones_terapia_habilitadas": sesiones_habilitadas,
                "sesiones_finalizadas": sum(
                    len([numero for numero in (item.numero_sesion, item.numero_sesion_adicional) if numero])
                    for item in sesiones_fase if item.estado == "finalizada"
                ),
                "sesiones_borrador": sum(
                    len([numero for numero in (item.numero_sesion, item.numero_sesion_adicional) if numero])
                    for item in sesiones_fase if item.estado == "borrador"
                ),
            },
            tablero=True,
        )
    initial = {"fecha_atencion": timezone.localtime().strftime("%Y-%m-%dT%H:%M")}
    preconsultas_tipo = paciente.preconsultas.filter(empresa=empresa, tipo=tipo).select_related("creada_por")[:10] if puede_ver_historia else []
    ultima_preconsulta = (
        paciente.preconsultas.filter(empresa=empresa, estado="completada", tipo__in=[tipo, "general"])
        .order_by("-fecha_completada", "-fecha_creacion")
        .first() if puede_ver_historia else None
    )
    if ultima_preconsulta:
        resumen = _resumen_preconsulta(ultima_preconsulta)
        bloques_antecedentes = []
        if resumen["antecedentes_personales"]:
            bloques_antecedentes.append("Personales: " + ", ".join(resumen["antecedentes_personales"]))
        if ultima_preconsulta.antecedentes_personales_detalle:
            bloques_antecedentes.append(ultima_preconsulta.antecedentes_personales_detalle)
        if ultima_preconsulta.antecedentes_hospitalarios_detalle:
            bloques_antecedentes.append("Hospitalarios/quirurgicos: " + ultima_preconsulta.antecedentes_hospitalarios_detalle)
        if resumen["medicamentos"]:
            bloques_antecedentes.append("Medicamentos: " + ", ".join(resumen["medicamentos"]))
        if ultima_preconsulta.alergias:
            bloques_antecedentes.append("ALERGIAS: " + ultima_preconsulta.alergias)
        initial.update({
            "motivo_consulta": ultima_preconsulta.motivo_consulta,
            "antecedentes": "\n".join(bloques_antecedentes),
        })
    form = HistoriaClinicaEspecialidadForm(
        request.POST or None,
        empresa=empresa,
        usuario=request.user,
        tipo=tipo,
        paciente=paciente,
        seccion="seguimiento" if seguimiento_control else None,
        puede_editar_respuestas_base=_puede_historia_tipo(request.user, empresa, tipo, editar=True),
        puede_ver_respuestas_base=_puede_historia_tipo(request.user, empresa, tipo),
        initial=initial,
    )
    if request.method == "POST" and form.is_valid():
        historia = _guardar_historia_formulario(form, empresa, paciente, tipo, request.user)
        messages.success(request, f"Historia de {historia.get_tipo_display()} guardada correctamente.")
        if seguimiento_control:
            return respuesta_pacientes_app(request, empresa, redirect(url_tablero_seguimiento(request, empresa, paciente, tipo)))
        destino = url_lectura_expediente_limitado(request, empresa, paciente, tipo)
        if destino:
            return respuesta_pacientes_app(request, empresa, redirect(destino))
        if es_historias_app(request, empresa):
            return volver_historia_app(request, empresa, paciente, tipo, historia)
        if acceso_granular and not puede_ver_historia:
            if datos_paciente_limitados(request.user, empresa):
                if puede_abrir_expediente_limitado(request.user, empresa):
                    return redirect("clinica_paciente_expediente", empresa_slug=empresa.slug, paciente_id=paciente.pk)
                vista = "clinica_pacientes" if request.user.tiene_permiso_erp("puede_ver_pacientes", empresa) else "clinica_dashboard"
                return redirect(vista, empresa_slug=empresa.slug)
            return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=paciente.id)
        return redirect("clinica_historias_especialidad", empresa_slug=empresa.slug, paciente_id=paciente.id)
    if puede_ver_historia:
        validar_historias_lectura_app(request, empresa, paciente)
    historias_previas = (
        (
            paciente.historias_especialidad.filter(tipo=tipo)
            if es_historias_app(request, empresa)
            else paciente.historias_especialidad.filter(tipo=tipo).exclude(plan_tratamiento="")
        )
        .select_related("profesional", "creado_por", "actualizado_por")
        .order_by("-fecha_atencion", "-id")[:12]
        if puede_ver_historia else []
    )
    if tipo != "enfermeria" and puede_ver_historia:
        historias_previas = _seguimiento_especialidad(paciente, empresa, tipo, request.user)
    clasificaciones_alopecia = (
        paciente.clasificaciones_alopecia.select_related("profesional", "creado_por")[:20]
        if tipo == "capilar" and (not es_historias_app(request, empresa) or puede_ver_historia)
        else []
    )
    return render_historia_app(
        request, empresa, paciente, tipo,
        {
            "empresa": empresa,
            "paciente": paciente,
            "form": form,
            "tipo_nombre": tipos_validos[tipo],
            "titulo": f"Nueva historia: {tipos_validos[tipo]}",
            "ultima_preconsulta": ultima_preconsulta,
            "resumen_preconsulta": _resumen_preconsulta(ultima_preconsulta) if ultima_preconsulta else None,
            "tipo": tipo,
            "seguimiento_control": seguimiento_control,
            "historia_back_url": url_tablero_seguimiento(request, empresa, paciente, tipo) if seguimiento_control else None,
            "preconsultas_tipo": preconsultas_tipo,
            "historias_previas": historias_previas,
            "clasificaciones_alopecia": clasificaciones_alopecia,
            "alopecia_hamilton_grados": ALOPECIA_HAMILTON_NORWOOD_GRADOS,
            "alopecia_ludwig_grados": ALOPECIA_LUDWIG_GRADOS,
        },
    )


def _volver_nota_enfermeria_finalizada(request, empresa, paciente, historia):
    messages.error(request, "La nota de enfermería ya fue finalizada y no puede editarse.")
    destino = url_lectura_expediente_limitado(request, empresa, paciente, historia.tipo)
    if destino:
        return respuesta_pacientes_app(request, empresa, redirect(destino))
    if es_historias_app(request, empresa):
        return volver_historia_app(request, empresa, paciente, historia.tipo, historia)
    return redirect("clinica_historias_especialidad", empresa_slug=empresa.slug, paciente_id=paciente.id)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@clinical_workflow_view
@transaction.atomic
def editar_historia_especialidad(request, empresa_slug, paciente_id, historia_id):
    from .mobile_clinical_read_scope import validar_historias_lectura_app

    empresa = _empresa_desde_slug(empresa_slug)
    historial_limitado = historial_paciente_limitado(request.user, empresa)
    puede_editar_enfermeria = historial_limitado and all(
        request.user.tiene_permiso_erp(permiso, empresa)
        for permiso in ("puede_ver_enfermeria", "puede_escribir_enfermeria")
    )
    if not puede_editar_enfermeria:
        autorizar_historias_app(request, empresa, editar=True)
    _requiere_interfaz_clinica(empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    if request.method == "POST":
        Paciente.objects.select_for_update().only("pk").get(pk=paciente.pk, empresa=empresa)
    historia = get_object_or_404(
        HistoriaClinicaEspecialidad,
        id=historia_id,
        empresa=empresa,
        paciente=paciente,
    )
    if historial_limitado and historia.tipo in {"camara_hiperbarica", "terapias_postquirurgicas"}:
        raise PermissionDenied("No tiene acceso al seguimiento médico privado.")
    if historial_limitado and historia.tipo == "terapias" and (
        historia.historia_enfermedad_actual or (
            isinstance(historia.datos_especialidad, dict) and historia.datos_especialidad.get("_plan_compartido")
        )
    ):
        raise PermissionDenied("No tiene permiso para editar el seguimiento médico privado.")
    if historial_limitado and historia.tipo == "enfermeria":
        if not puede_editar_enfermeria or not request.user.puede_acceder_empresa(empresa):
            raise PermissionDenied("No tiene permiso para editar notas de enfermería.")
        autorizar_pacientes_app(request, empresa, "puede_escribir_enfermeria", "puede_expediente_clinico")
    else:
        # El permiso de enfermería no sustituye el permiso de edición del catálogo anterior.
        if historial_limitado and not rol_clinico_v2(request.user, empresa) and not request.user.tiene_permiso_erp(
            "puede_editar_historia_clinica", empresa,
        ):
            raise PermissionDenied("No tiene permiso para editar esta clase de historia clínica.")
        if not _puede_historia_tipo(request.user, empresa, historia.tipo, editar=True):
            raise PermissionDenied("No tiene permiso para consultar o editar esta clase de historia clínica.")
        autorizar_historias_app(request, empresa, historia.tipo, editar=True)
    puede_ver_historia = not historial_limitado and (
        request.user.tiene_permiso_erp(
            "puede_ver_historia_clinica" if rol_clinico_granular(request.user, empresa) else "puede_expediente_clinico", empresa,
        )
    )
    bloqueada = historia.bloqueada
    if bloqueada and request.method == "POST":
        return _volver_nota_enfermeria_finalizada(request, empresa, paciente, historia)
    texto_anterior = (
        {"observaciones": historia.plan_tratamiento}
        if historia.tipo == "enfermeria" and not historia.observaciones and historia.plan_tratamiento
        else None
    )
    form = HistoriaClinicaEspecialidadForm(
        request.POST or None,
        empresa=empresa,
        usuario=request.user,
        tipo=historia.tipo,
        paciente=paciente,
        puede_editar_respuestas_base=_puede_historia_tipo(request.user, empresa, historia.tipo, editar=True),
        puede_ver_respuestas_base=_puede_historia_tipo(request.user, empresa, historia.tipo),
        instance=historia,
        initial=texto_anterior,
    )
    validar_edicion_generica_app(request, empresa, historia, form)
    if bloqueada:
        for field in form.fields.values():
            field.disabled = True
    preconsultas_tipo = paciente.preconsultas.filter(empresa=empresa, tipo=historia.tipo).select_related("creada_por")[:10] if puede_ver_historia else []
    ultima_preconsulta = (
        paciente.preconsultas.filter(empresa=empresa, estado="completada", tipo__in=[historia.tipo, "general"])
        .order_by("-fecha_completada", "-fecha_creacion")
        .first() if puede_ver_historia else None
    )
    if request.method == "POST":
        if form.is_valid():
            try:
                historia = _guardar_historia_formulario(form, empresa, paciente, historia.tipo, request.user)
            except ValidationError as error:
                if historia.tipo != "enfermeria":
                    raise
                form.add_error(None, ValidationError(error.messages))
            else:
                messages.success(request, "Historia clinica actualizada correctamente.")
                destino = url_lectura_expediente_limitado(request, empresa, paciente, historia.tipo)
                if destino:
                    return respuesta_pacientes_app(request, empresa, redirect(destino))
                if es_historias_app(request, empresa):
                    return volver_historia_app(request, empresa, paciente, historia.tipo, historia)
                return redirect("clinica_historias_especialidad", empresa_slug=empresa.slug, paciente_id=paciente.id)
        if historia.tipo == "enfermeria":
            historia.refresh_from_db(fields=["estado"])
            if historia.bloqueada:
                return _volver_nota_enfermeria_finalizada(request, empresa, paciente, historia)
    if puede_ver_historia:
        validar_historias_lectura_app(request, empresa, paciente)
    historias_previas = (
        (
            paciente.historias_especialidad.filter(tipo=historia.tipo).exclude(pk=historia.pk)
            if es_historias_app(request, empresa)
            else paciente.historias_especialidad.filter(tipo=historia.tipo).exclude(plan_tratamiento="")
        )
        .select_related("profesional", "creado_por", "actualizado_por")
        .order_by("-fecha_atencion", "-id")[:12] if puede_ver_historia else []
    )
    if historia.tipo != "enfermeria" and puede_ver_historia:
        historias_previas = _seguimiento_especialidad(
            paciente, empresa, historia.tipo, request.user, excluir=historia.pk,
        )
    clasificaciones_alopecia = (
        paciente.clasificaciones_alopecia.select_related("profesional", "creado_por")[:20]
        if historia.tipo == "capilar" and puede_ver_historia
        else []
    )
    return render_historia_app(
        request, empresa, paciente, historia.tipo,
        {
            "empresa": empresa,
            "paciente": paciente,
            "historia": historia,
            "form": form,
            "tipo_nombre": historia.get_tipo_display(),
            "titulo": (
                f"Ver nota finalizada: {historia.get_tipo_display()}"
                if bloqueada
                else f"Editar historia: {historia.get_tipo_display()}"
            ),
            "ultima_preconsulta": ultima_preconsulta,
            "resumen_preconsulta": _resumen_preconsulta(ultima_preconsulta) if ultima_preconsulta else None,
            "tipo": historia.tipo,
            "preconsultas_tipo": preconsultas_tipo,
            "bloqueada": bloqueada,
            "historias_previas": historias_previas,
            "clasificaciones_alopecia": clasificaciones_alopecia,
            "alopecia_hamilton_grados": ALOPECIA_HAMILTON_NORWOOD_GRADOS,
            "alopecia_ludwig_grados": ALOPECIA_LUDWIG_GRADOS,
        },
    )


def _puede_enviar_enlace_delegado(usuario, empresa):
    return bool(
        not (usuario.is_superuser or usuario.es_administrador_empresa)
        and rol_clinico_granular(usuario, empresa)
        and usuario.tiene_permiso_erp("puede_ver_pacientes", empresa)
        and usuario.tiene_permiso_erp("puede_enviar_enlace_historia_clinica", empresa)
    )


def _puede_enviar_preconsulta_heredada(usuario, empresa):
    if pacientes_solo_tarjetas(usuario, empresa):
        return False
    if not rol_clinico_granular(usuario, empresa):
        return usuario.tiene_permiso_erp("puede_expediente_clinico", empresa)
    return not historial_paciente_limitado(usuario, empresa) and (
        usuario.tiene_permiso_erp("puede_editar_historia_clinica", empresa)
        or (
            rol_clinico_v2(usuario, empresa)
            and any(usuario.tiene_permiso_erp(permiso, empresa) for permiso in PERMISOS_ACCESO_HISTORIAL)
        )
    )


def _volver_desde_enlace(request, empresa, paciente=None):
    vista = "clinica_pacientes"
    argumentos = [empresa.slug]
    if paciente and not pacientes_solo_tarjetas(request.user, empresa):
        if not datos_paciente_limitados(request.user, empresa):
            vista = "clinica_paciente_detalle"
            argumentos.append(paciente.pk)
        elif puede_abrir_expediente_limitado(request.user, empresa):
            vista = "clinica_paciente_expediente"
            argumentos.append(paciente.pk)
    ruta = reverse(vista, args=argumentos)
    return f"{ruta}?app=1" if es_pacientes_app(request, empresa) else ruta


def _cita_enlace_preconsulta(request, empresa, paciente, tipo):
    citas = CitaClinica.objects.filter(empresa=empresa, paciente=paciente).exclude(estado="cancelada")
    cita_id = (request.POST.get("cita_id") or "").strip()
    if cita_id:
        if not cita_id.isascii() or not cita_id.isdecimal() or len(cita_id) > 20:
            raise Http404("La cita no es válida.")
        return get_object_or_404(citas, pk=cita_id), None
    proximas = list(citas.filter(fecha_hora__date__gte=timezone.localdate()).order_by("fecha_hora", "pk")[:2])
    candidatas = proximas or list(citas.order_by("-fecha_hora", "-pk")[:2])
    if len(candidatas) <= 1:
        return candidatas[0] if candidatas else None, None
    return None, render(request, "clinica/preconsulta_elegir_cita.html", {
        "empresa": empresa, "paciente": paciente, "tipo": tipo,
        "citas": citas.select_related("profesional", "servicio").order_by("-fecha_hora", "-pk"),
        "volver_url": _volver_desde_enlace(request, empresa),
        "modo_app": es_pacientes_app(request, empresa),
    })


@login_required
@never_cache
@require_POST
def generar_enlace_preconsulta(request, empresa_slug, paciente_id, tipo="general"):
    empresa = _empresa_desde_slug(empresa_slug)
    _requiere_interfaz_clinica(empresa)
    delegado = tipo == "general" and _puede_enviar_enlace_delegado(request.user, empresa)
    if not request.user.puede_acceder_empresa(empresa) or (
        not delegado and not _puede_enviar_preconsulta_heredada(request.user, empresa)
    ):
        raise PermissionDenied("No tiene permiso para generar este formulario.")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    tipos_validos = dict(PreconsultaClinica.TIPO_CHOICES)
    if tipo not in tipos_validos:
        raise Http404("Tipo de formulario de historia clinica no valido.")
    if tipo == "general" and historia_general_completada(empresa, paciente):
        messages.info(request, MENSAJE_HISTORIA_COMPLETA)
        return redirect(_volver_desde_enlace(request, empresa, paciente))
    cita, seleccion = _cita_enlace_preconsulta(request, empresa, paciente, tipo)
    if seleccion is not None:
        return seleccion
    preconsulta, token_raw = _crear_preconsulta_enlace(empresa, paciente, request.user, tipo, cita, delegado)
    if preconsulta is None:
        messages.info(request, MENSAJE_HISTORIA_COMPLETA)
        return redirect(_volver_desde_enlace(request, empresa, paciente))
    enlace_publico = request.build_absolute_uri(
        reverse("clinica_preconsulta_publica", args=[token_raw])
    )
    telefono = "".join(c for c in (paciente.whatsapp or paciente.telefono or "") if c.isdigit())
    if len(telefono) == 8:
        telefono = "504" + telefono
    mensaje = quote(
        f"Hola {paciente.primer_nombre or paciente.nombre}. {empresa.nombre} le comparte su formulario de historia clinica "
        f"de {tipos_validos[tipo]}. "
        f"Complete la informacion antes de su cita en este enlace seguro: {enlace_publico}"
    )
    whatsapp_url = (
        f"https://api.whatsapp.com/send?text={mensaje}" if delegado
        else f"https://wa.me/{telefono}?text={mensaje}" if telefono else ""
    )
    return _render_preconsulta_enlace(
        request,
        empresa=empresa,
        paciente=paciente,
        preconsulta=preconsulta,
        enlace_publico=enlace_publico,
        whatsapp_url=whatsapp_url,
        tipo_nombre=tipos_validos[tipo],
    )


@sensitive_variables()
def _crear_preconsulta_enlace(empresa, paciente, usuario, tipo, cita, delegado):
    """Original invitation save; callers own authorization/type/appointment validation."""
    ultima_historia_general = (
        paciente.preconsultas.filter(tipo="general", estado="completada")
        .order_by("-fecha_completada", "-fecha_creacion", "-id")
        .first() if not delegado else None
    )
    datos_pasos_iniciales = {}
    if ultima_historia_general and isinstance(ultima_historia_general.datos_generales, dict):
        datos_previos = ultima_historia_general.datos_generales
        campos_generales = PreconsultaClinicaPublicaForm.CAMPOS_PASOS_INICIALES - {
            "motivo_categoria", "procedimientos_interes", "procedimientos_interes_otros",
        }
        datos_pasos_iniciales = {
            campo: deepcopy(datos_previos[campo])
            for campo in campos_generales
            if campo in datos_previos
        }
    token_raw, token_hash, token_preview = generar_token_preconsulta()
    with transaction.atomic():
        Paciente.objects.select_for_update().only("pk").get(pk=paciente.pk)
        if tipo == "general" and historia_general_completada(empresa, paciente):
            return None, None
        pendientes = paciente.preconsultas.filter(empresa=empresa, cita=cita, estado="pendiente", tipo=tipo)
        if delegado:
            pendientes = pendientes.filter(sin_datos_previos=True)
        pendientes.update(estado="revocada")
        preconsulta = PreconsultaClinica.objects.create(
            empresa=empresa,
            paciente=paciente,
            cita=cita,
            tipo=tipo,
            token_hash=token_hash,
            token_preview=token_preview,
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
            datos_generales=datos_pasos_iniciales,
            creada_por=usuario,
            sin_datos_previos=delegado,
        )
    return preconsulta, token_raw


def _render_preconsulta_enlace(request, *, empresa, paciente, preconsulta, enlace_publico, whatsapp_url, tipo_nombre):
    delegado = preconsulta.sin_datos_previos
    return render(
        request,
        "clinica/preconsulta_enlace.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "preconsulta": preconsulta,
            "enlace_publico": enlace_publico,
            "whatsapp_url": whatsapp_url,
            "tipo_nombre": tipo_nombre,
            "enlace_sin_datos_previos": delegado,
            "puede_enviar_preconsulta_whatsapp": not delegado or (
                bool(paciente.whatsapp or paciente.telefono)
                and ConfiguracionCRM.objects.filter(empresa=empresa, whatsapp_activo=True).exists()
            ),
            "volver_url": _volver_desde_enlace(request, empresa, paciente) if delegado else "",
            "modo_app": es_pacientes_app(request, empresa),
        },
    )


@login_required
@never_cache
@sensitive_post_parameters("enlace_publico")
@require_POST
def enviar_preconsulta_whatsapp(request, empresa_slug, paciente_id, preconsulta_id):
    empresa = _empresa_desde_slug(empresa_slug)
    _requiere_interfaz_clinica(empresa)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    preconsulta = get_object_or_404(
        PreconsultaClinica,
        id=preconsulta_id,
        empresa=empresa,
        paciente=paciente,
    )
    delegado = preconsulta.sin_datos_previos and preconsulta.tipo == "general" and _puede_enviar_enlace_delegado(request.user, empresa)
    if not request.user.puede_acceder_empresa(empresa) or (
        not delegado and not _puede_enviar_preconsulta_heredada(request.user, empresa)
    ):
        raise PermissionDenied("No tiene permiso para enviar este formulario.")
    if preconsulta.tipo == "general" and historia_general_completada(empresa, paciente):
        messages.info(request, MENSAJE_HISTORIA_COMPLETA)
        return redirect(_volver_desde_enlace(request, empresa, paciente))
    tipos_validos = dict(PreconsultaClinica.TIPO_CHOICES)
    tipo_nombre = tipos_validos.get(preconsulta.tipo, preconsulta.get_tipo_display())
    enlace_publico = (request.POST.get("enlace_publico") or "").strip()
    if preconsulta.sin_datos_previos:
        try:
            destino = resolve(urlsplit(enlace_publico).path)
        except (Resolver404, ValueError):
            raise PermissionDenied("El enlace del formulario no es válido.")
        token = destino.kwargs.get("token", "")
        if (
            destino.url_name != "clinica_preconsulta_publica"
            or not preconsulta.vigente
            or hash_token_preconsulta(token) != preconsulta.token_hash
        ):
            raise PermissionDenied("El enlace del formulario no es válido.")
        enlace_publico = request.build_absolute_uri(reverse("clinica_preconsulta_publica", args=[token]))
    telefono = paciente.whatsapp or paciente.telefono or ""
    mensaje = quote(
        f"Hola {paciente.primer_nombre or paciente.nombre}. {empresa.nombre} le comparte su formulario de historia clinica "
        f"de {tipo_nombre}. "
        f"Complete la informacion antes de su cita en este enlace seguro: {enlace_publico}"
    )
    telefono_limpio = "".join(c for c in telefono if c.isdigit())
    if len(telefono_limpio) == 8:
        telefono_limpio = "504" + telefono_limpio
    whatsapp_url = (
        f"https://api.whatsapp.com/send?text={mensaje}" if preconsulta.sin_datos_previos
        else f"https://wa.me/{telefono_limpio}?text={mensaje}" if telefono_limpio else ""
    )

    try:
        if not enlace_publico:
            raise WhatsAppAPIError("No se encontro el enlace seguro del formulario para enviar.")
        config = ConfiguracionCRM.objects.filter(empresa=empresa).first()
        if not config or not config.whatsapp_activo:
            raise WhatsAppAPIError("WhatsApp API no esta activo en CRM para esta empresa.")
        enviar_plantilla_preconsulta_whatsapp(
            config,
            telefono,
            paciente=paciente.nombre,
            tipo_preconsulta=tipo_nombre,
            enlace=enlace_publico,
        )
        messages.success(request, f"Formulario de historia clinica enviado por WhatsApp a {paciente.nombre}.")
    except WhatsAppAPIError as exc:
        if preconsulta.sin_datos_previos:
            messages.error(request, "No se pudo enviar directo por WhatsApp. Podés compartir el enlace manualmente.")
        else:
            messages.error(request, f"No se pudo enviar directo por WhatsApp: {exc}")

    return _render_preconsulta_enlace(
        request,
        empresa=empresa,
        paciente=paciente,
        preconsulta=preconsulta,
        enlace_publico=enlace_publico,
        whatsapp_url=whatsapp_url,
        tipo_nombre=tipo_nombre,
    )


@sensitive_variables("token_raw", "token_hash", "token_preview")
def _crear_invitacion_registro_paciente(empresa, usuario):
    """The original invitation creation, with no transport or alternate token."""
    token_raw, token_hash, token_preview = generar_token_preconsulta()
    invitacion = InvitacionRegistroPaciente.objects.create(
        empresa=empresa,
        token_hash=token_hash,
        token_preview=token_preview,
        fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
        creada_por=usuario,
    )
    return invitacion, token_raw


@login_required
@never_cache
@require_POST
def generar_enlace_registro_paciente(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    _requiere_interfaz_clinica(empresa)
    permisos = (
        ("puede_generar_enlace_paciente_nuevo", "puede_crear_pacientes")
        if rol_clinico_granular(request.user, empresa) else ("puede_pacientes",)
    )
    if not request.user.puede_acceder_empresa(empresa) or not any(
        request.user.tiene_permiso_erp(permiso, empresa) for permiso in permisos
    ):
        raise PermissionDenied("No tiene permiso para generar enlaces de pacientes nuevos.")
    invitacion, token_raw = _crear_invitacion_registro_paciente(empresa, request.user)
    enlace_publico = request.build_absolute_uri(
        reverse("clinica_registro_paciente_publico", args=[token_raw])
    )
    mensaje = quote(
        f"Hola. {empresa.nombre} le comparte su formulario seguro para crear su expediente como paciente nuevo. "
        f"Complete la informacion y adjunte su fotografia en este enlace: {enlace_publico}"
    )
    whatsapp_url = f"https://api.whatsapp.com/send?text={mensaje}"
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse(
            {
                "ok": True,
                "enlace_publico": enlace_publico,
                "whatsapp_url": whatsapp_url,
                "fecha_expiracion": invitacion.fecha_expiracion.isoformat(),
            }
        )
    return render(
        request,
        "clinica/registro_paciente_enlace.html",
        {
            "empresa": empresa,
            "invitacion": invitacion,
            "enlace_publico": enlace_publico,
            "whatsapp_url": whatsapp_url,
            "volver_url": _volver_desde_enlace(request, empresa),
        },
    )


@login_required
def control_enlaces_registro_paciente(request, empresa_slug):
    from .mobile_registration_control import (
        autorizar_control_enlaces_app, consulta_control_enlaces_app,
        es_control_enlaces_app, render_control_enlaces_app,
    )

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_control_enlaces_app(request)
    if modo_app:
        autorizar_control_enlaces_app(request, empresa)
    if empresa.slug != "hospital_mia" or not _puede_controlar_enlaces_pacientes(request.user):
        raise PermissionDenied("Este control es privado para el propietario del ERP.")

    invitaciones_qs = InvitacionRegistroPaciente.objects.filter(empresa=empresa).select_related(
        "paciente",
        "creada_por",
    )
    if modo_app:
        invitaciones_qs = consulta_control_enlaces_app(invitaciones_qs)
    consulta = (request.GET.get("q") or "").strip()
    estado_filtro = (request.GET.get("estado") or "").strip()
    fecha_desde = (request.GET.get("desde") or "").strip()
    fecha_hasta = (request.GET.get("hasta") or "").strip()
    if consulta:
        invitaciones_qs = invitaciones_qs.filter(
            Q(token_preview__icontains=consulta)
            | Q(paciente__nombre__icontains=consulta)
            | Q(paciente__identidad__icontains=consulta)
            | Q(creada_por__username__icontains=consulta)
            | Q(creada_por__email__icontains=consulta)
        )
    try:
        fecha_desde_valida = datetime.strptime(fecha_desde, "%Y-%m-%d").date() if fecha_desde else None
    except ValueError:
        fecha_desde_valida = None
        fecha_desde = ""
    try:
        fecha_hasta_valida = datetime.strptime(fecha_hasta, "%Y-%m-%d").date() if fecha_hasta else None
    except ValueError:
        fecha_hasta_valida = None
        fecha_hasta = ""
    if fecha_desde_valida:
        invitaciones_qs = invitaciones_qs.filter(fecha_creacion__date__gte=fecha_desde_valida)
    if fecha_hasta_valida:
        invitaciones_qs = invitaciones_qs.filter(fecha_creacion__date__lte=fecha_hasta_valida)

    ahora = timezone.now()
    registros = []
    conteos = {
        "total": 0,
        "generado": 0,
        "abierto": 0,
        "en_progreso": 0,
        "validacion": 0,
        "error_tecnico": 0,
        "completado": 0,
        "vencido": 0,
        "revocado": 0,
    }
    for invitacion in invitaciones_qs:
        codigo, etiqueta, explicacion = _estado_control_invitacion(invitacion, ahora)
        conteos["total"] += 1
        conteos[codigo] = conteos.get(codigo, 0) + 1
        if estado_filtro and codigo != estado_filtro:
            continue
        registros.append({
            "invitacion": invitacion,
            "estado_codigo": codigo,
            "estado_etiqueta": etiqueta,
            "estado_explicacion": explicacion,
            "progreso": min(max(invitacion.paso_maximo or 0, 0), 3),
            "progreso_porcentaje": min(max(invitacion.paso_maximo or 0, 0), 3) * 100 // 3,
        })

    pagina = Paginator(registros, 40).get_page(request.GET.get("pagina"))
    parametros = request.GET.copy()
    parametros.pop("pagina", None)
    contexto = {
        "empresa": empresa,
        "pagina": pagina,
        "conteos": conteos,
        "consulta": consulta,
        "estado_filtro": estado_filtro,
        "fecha_desde": fecha_desde,
        "fecha_hasta": fecha_hasta,
        "requieren_revision": conteos["validacion"] + conteos["error_tecnico"],
        "querystring": parametros.urlencode(),
    }
    if modo_app:
        # Sólo presentación de los DateInput nativos; la aceptación y el
        # filtrado son los mismos strptime originales, también sin padding.
        contexto["fecha_desde"] = fecha_desde_valida.isoformat() if fecha_desde_valida else ""
        contexto["fecha_hasta"] = fecha_hasta_valida.isoformat() if fecha_hasta_valida else ""
        return render_control_enlaces_app(request, empresa, contexto)
    return render(request, "clinica/control_enlaces_registro.html", contexto)


@login_required
def preconsulta_detalle(request, empresa_slug, paciente_id, preconsulta_id):
    from .mobile_preconsultas import autorizar_preconsulta_app, es_preconsultas_app, render_preconsulta_app
    from .preconsulta_respuestas import registro_inicial_sin_historia

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_preconsultas_app(request, empresa)
    if modo_app:
        autorizar_preconsulta_app(request, empresa, paciente_id, preconsulta_id)
    _requiere_interfaz_clinica(empresa)
    if modo_app:
        paciente = get_object_or_404(
            Paciente.objects.only("id", "empresa_id", "nombre", "expediente_codigo"),
            id=paciente_id, empresa=empresa,
        )
        return render_preconsulta_app(
            request, empresa, paciente, preconsulta_id,
            lambda preconsulta: _secciones_preconsulta_usuario(preconsulta, request.user, empresa),
        )
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    preconsulta = get_object_or_404(
        PreconsultaClinica,
        id=preconsulta_id,
        empresa=empresa,
        paciente=paciente,
    )
    return render(
        request,
        "clinica/preconsulta_detalle.html",
        {
            "empresa": empresa,
            "paciente": paciente,
            "preconsulta": preconsulta,
            "resumen": _resumen_preconsulta(preconsulta),
            "secciones_preconsulta": _secciones_preconsulta_usuario(preconsulta, request.user, empresa),
            "registro_inicial_pendiente": preconsulta.estado == "completada" and registro_inicial_sin_historia(preconsulta),
        },
    )


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def preconsulta_publica(request, token):
    from .preconsulta_control import registrar_actividad_preconsulta

    preconsulta = get_object_or_404(
        PreconsultaClinica.objects.select_related("empresa", "paciente", "cita").filter(
            paciente__empresa_id=F("empresa_id"),
        ).filter(
            Q(cita__isnull=True) | Q(cita__empresa_id=F("empresa_id"), cita__paciente_id=F("paciente_id")),
        ),
        token_hash=hash_token_preconsulta(token),
        empresa__tipo_solucion="clinica",
    )
    if preconsulta.estado == "completada" or (
        preconsulta.tipo == "general" and historia_general_completada(preconsulta.empresa, preconsulta.paciente)
    ):
        return render(request, "clinica/preconsulta_publica_finalizada.html", {"completada": True})
    if not preconsulta.vigente:
        return render(request, "clinica/preconsulta_publica_finalizada.html", {"completada": False}, status=410)

    form = PreconsultaClinicaPublicaForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        instance=preconsulta,
        paciente=preconsulta.paciente,
        empresa=preconsulta.empresa,
        omitir_pasos_iniciales=True,
        sin_datos_previos=preconsulta.sin_datos_previos,
        formulario_paciente_existente=True,
        negativas_explicitas=True,
    )
    if request.method == "GET":
        preconsulta = registrar_actividad_preconsulta(preconsulta, "apertura")
    guardado = False
    if request.method == "POST":
        try:
            with transaction.atomic():
                paciente = Paciente.objects.select_for_update().get(pk=preconsulta.paciente_id, empresa=preconsulta.empresa)
                preconsulta = PreconsultaClinica.objects.select_for_update().get(
                    pk=preconsulta.pk, empresa=preconsulta.empresa, paciente=paciente,
                )
                if preconsulta.tipo == "general" and historia_general_completada(preconsulta.empresa, paciente):
                    return render(request, "clinica/preconsulta_publica_finalizada.html", {"completada": True})
                if not preconsulta.vigente:
                    completada = preconsulta.estado == "completada"
                    return render(
                        request, "clinica/preconsulta_publica_finalizada.html",
                        {"completada": completada}, status=200 if completada else 410,
                    )
                # Los enlaces antiguos podían llevar respuestas precargadas
                # que el formulario público actual ya no representa. Ausencia
                # de esos controles no equivale a que el paciente los borre.
                campos_heredados = {
                    nombre: deepcopy(getattr(preconsulta, nombre))
                    for nombre in ("revision_sistemas", "revision_sistemas_detalle", "habitos")
                    if nombre not in request.POST
                }
                datos_heredados = preconsulta.datos_generales if isinstance(preconsulta.datos_generales, dict) else {}
                general_heredado = datos_heredados.get("formulario_general") or {}
                respuestas_heredadas = {
                    nombre: deepcopy(general_heredado[nombre])
                    for nombre in (
                        "historia_mejorar", "historia_tiempo_preocupacion", "historia_tratamientos_previos", "historia_expectativas",
                        "examen_peso", "examen_talla", "examen_imc", "examen_pa", "examen_fc", "examen_sato2",
                    )
                    if isinstance(general_heredado, dict) and nombre in general_heredado and nombre not in request.POST
                }
                form = PreconsultaClinicaPublicaForm(
                    request.POST, request.FILES, instance=preconsulta, paciente=paciente,
                    empresa=preconsulta.empresa, omitir_pasos_iniciales=True,
                    sin_datos_previos=preconsulta.sin_datos_previos, formulario_paciente_existente=True,
                    negativas_explicitas=True,
                )
                if form.is_valid():
                    form.cleaned_data.update(campos_heredados)
                    preconsulta = form.save(commit=False)
                    for nombre, valor in campos_heredados.items():
                        setattr(preconsulta, nombre, valor)
                    registrar_actividad_preconsulta(preconsulta, "intento")
                    preconsulta.datos_generales = form.datos_generales_limpios()
                    preconsulta.datos_generales.setdefault("formulario_general", {}).update(respuestas_heredadas)
                    preconsulta.estado = "completada"
                    preconsulta.fecha_completada = timezone.now()
                    preconsulta.fecha_ultima_actividad = preconsulta.fecha_completada
                    preconsulta.ultimo_resultado = "completado"
                    preconsulta.ip_completada = _ip_cliente(request)
                    preconsulta.save()
                else:
                    registrar_actividad_preconsulta(preconsulta, "intento", resultado="validacion")
        except ValidationError as exc:
            _registrar_fallo_preconsulta(preconsulta, "validacion")
            logger.warning("Validación al completar preconsulta pública %s", preconsulta.pk)
            if hasattr(exc, "message_dict"):
                for campo, errores in exc.message_dict.items():
                    form.add_error(campo if campo in form.fields else None, errores)
            else:
                form.add_error(None, exc)
        except Exception as exc:
            _registrar_fallo_preconsulta(preconsulta, "error_tecnico")
            logger.error("Error técnico de tipo %s al completar preconsulta pública %s", type(exc).__name__, preconsulta.pk)
            form.add_error(
                None,
                "Ocurrio un problema tecnico al enviar el formulario. Sus respuestas siguen en pantalla; revise lo marcado e intente nuevamente. Si continua, contacte al admin DV Solutions.",
            )
        else:
            guardado = preconsulta.estado == "completada"
        if guardado:
            return render(request, "clinica/preconsulta_publica_finalizada.html", {"completada": True})

    return render(
        request,
        "clinica/preconsulta_publica.html",
        {
            "form": form,
            "preconsulta": preconsulta,
            "omitir_pasos_iniciales": True,
            "formulario_paciente_existente": True,
            "paso_numero_inicial": 1,
            "registro_actividad_url": reverse("clinica_preconsulta_actividad", args=[token]),
        },
    )


def _registrar_fallo_preconsulta(preconsulta, resultado):
    from .preconsulta_control import registrar_actividad_preconsulta

    try:
        registrar_actividad_preconsulta(preconsulta, "intento", resultado=resultado)
    except Exception:
        logger.error("No se pudo registrar el intento de la preconsulta %s", preconsulta.pk)


@never_cache
@require_POST
def preconsulta_actividad_publica(request, token):
    from .preconsulta_control import registrar_actividad_preconsulta

    preconsulta = get_object_or_404(
        PreconsultaClinica.objects.filter(paciente__empresa_id=F("empresa_id")).filter(
            Q(cita__isnull=True) | Q(cita__empresa_id=F("empresa_id"), cita__paciente_id=F("paciente_id")),
        ), token_hash=hash_token_preconsulta(token), empresa__tipo_solucion="clinica",
    )
    if not preconsulta.vigente or (
        preconsulta.tipo == "general" and historia_general_completada(preconsulta.empresa, preconsulta.paciente)
    ):
        return JsonResponse({"ok": False}, status=410)
    evento = request.POST.get("evento") or "progreso"
    if evento not in {"apertura", "progreso"}:
        return JsonResponse({"ok": False}, status=400)
    if evento == "progreso":
        try:
            paso = min(max(int(request.POST.get("paso") or 1), 1), 7)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False}, status=400)
        registrar_actividad_preconsulta(preconsulta, "progreso", paso=paso)
    return JsonResponse({"ok": True})


@login_required
@never_cache
@require_safe
def control_enlaces_historia_clinica(request, empresa_slug):
    from .preconsulta_control import control_preconsultas

    return control_preconsultas(request, _empresa_desde_slug(empresa_slug))


@never_cache
@sensitive_post_parameters()
def registro_paciente_publico(request, token):
    invitacion = get_object_or_404(
        InvitacionRegistroPaciente.objects.select_related("empresa", "paciente"),
        token_hash=hash_token_preconsulta(token),
        empresa__tipo_solucion="clinica",
    )
    if invitacion.estado == "revocada" or invitacion.fecha_expiracion <= timezone.now():
        return render(
            request,
            "clinica/preconsulta_publica_finalizada.html",
            {"completada": False, "registro_nuevo": True},
            status=410,
        )

    _registrar_apertura_invitacion(invitacion)

    preconsulta_base = PreconsultaClinica(
        empresa=invitacion.empresa,
        tipo="general",
        token_hash=invitacion.token_hash,
        token_preview=invitacion.token_preview,
        fecha_expiracion=invitacion.fecha_expiracion,
    )
    form = PreconsultaClinicaPublicaForm(
        request.POST or None,
        request.FILES or None,
        instance=preconsulta_base,
        empresa=invitacion.empresa,
        modo_basico_paciente_nuevo=True,
    )
    if request.method == "POST":
        _marcar_intento_invitacion(invitacion, "validacion")
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                paciente, _preconsulta = _crear_paciente_desde_formulario_general(
                    form,
                    invitacion.empresa,
                    usuario=invitacion.creada_por,
                    ip_cliente=_ip_cliente(request),
                    fecha_expiracion=invitacion.fecha_expiracion,
                    descripcion_foto="Fotografia adjuntada por el paciente durante su registro seguro.",
                )

                invitacion.fecha_completada = timezone.now()
                invitacion.ip_completada = _ip_cliente(request)
                invitacion.paciente = paciente
                invitacion.ultimo_resultado = "completado"
                invitacion.paso_maximo = 3
                invitacion.fecha_ultima_actividad = invitacion.fecha_completada
                invitacion.save(update_fields=[
                    "fecha_completada",
                    "ip_completada",
                    "paciente",
                    "ultimo_resultado",
                    "paso_maximo",
                    "fecha_ultima_actividad",
                ])
        except ValidationError as exc:
            InvitacionRegistroPaciente.objects.filter(pk=invitacion.pk).update(ultimo_resultado="validacion")
            logger.warning("Validacion al completar registro publico %s: %s", invitacion.id, exc)
            if hasattr(exc, "message_dict"):
                for campo, errores in exc.message_dict.items():
                    form.add_error(campo if campo in form.fields else None, errores)
            else:
                form.add_error(None, exc)
        except Exception:
            InvitacionRegistroPaciente.objects.filter(pk=invitacion.pk).update(
                ultimo_resultado="error_tecnico",
                fecha_ultima_actividad=timezone.now(),
            )
            logger.exception("Error tecnico al completar registro publico de paciente %s", invitacion.id)
            form.add_error(
                None,
                "Ocurrio un problema tecnico al crear el expediente. Sus respuestas siguen en pantalla; revise lo marcado e intente nuevamente. Si continua, contacte al admin DV Solutions.",
            )
        else:
            return render(
                request,
                "clinica/preconsulta_publica_finalizada.html",
                {"completada": True, "registro_nuevo": True},
            )

    return render(
        request,
        "clinica/preconsulta_publica.html",
        {
            "form": form,
            "preconsulta": preconsulta_base,
            "paciente": None,
            "registro_nuevo": True,
            "flujo_paciente_nuevo_corto": True,
            "registro_actividad_url": reverse("clinica_registro_paciente_actividad", args=[token]),
        },
    )


@never_cache
@require_POST
def registro_paciente_actividad_publica(request, token):
    invitacion = get_object_or_404(
        InvitacionRegistroPaciente,
        token_hash=hash_token_preconsulta(token),
        empresa__tipo_solucion="clinica",
    )
    if invitacion.estado == "revocada" or invitacion.fecha_expiracion <= timezone.now():
        return JsonResponse({"ok": False, "detalle": "Enlace no vigente."}, status=410)
    try:
        paso = int(request.POST.get("paso") or 1)
    except (TypeError, ValueError):
        paso = 1
    paso = min(max(paso, 1), 3)
    invitacion.paso_maximo = max(invitacion.paso_maximo or 0, paso)
    invitacion.fecha_ultima_actividad = timezone.now()
    campos = ["paso_maximo", "fecha_ultima_actividad"]
    if not invitacion.fecha_primera_apertura:
        invitacion.fecha_primera_apertura = invitacion.fecha_ultima_actividad
        campos.append("fecha_primera_apertura")
    invitacion.save(update_fields=campos)
    return JsonResponse({"ok": True, "paso": invitacion.paso_maximo})


@login_required
def citas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    citas_qs = CitaClinica.objects.filter(empresa=empresa).select_related("paciente", "profesional", "servicio")
    servicios_color = ServicioClinico.objects.filter(
        empresa=empresa,
        activo=True,
    ).exclude(color_calendario="").order_by("nombre")
    return render(
        request,
        "clinica/citas.html",
        {"empresa": empresa, "citas": citas_qs, "servicios_color": servicios_color},
    )


@login_required
def crear_cita(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    paciente_inicial = None
    if request.method == "GET" and request.GET.get("paciente"):
        paciente_inicial = get_object_or_404(Paciente, id=request.GET.get("paciente"), empresa=empresa)
    form = CitaClinicaForm(
        request.POST or None,
        empresa=empresa,
        usuario=request.user,
        initial={"paciente": paciente_inicial} if paciente_inicial else None,
    )
    if request.method == "POST" and form.is_valid():
        cita = form.save(commit=False)
        cita.empresa = empresa
        try:
            cita.save()
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            try:
                _sincronizar_agenda_desde_cita_clinica(cita)
            except Exception:
                messages.warning(request, "La cita se guardo, pero no se pudo sincronizar WhatsApp/agenda en este momento.")
            messages.success(request, "Cita clinica guardada correctamente.")
            return redirect("clinica_citas", empresa_slug=empresa.slug)
    return render(request, "clinica/form.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Nueva cita clinica",
        "paciente_rapido_form": PacienteRapidoCitaForm(empresa=empresa),
    })


def crear_paciente_rapido_cita(request, empresa_slug):
    # La agenda y el módulo clínico comparten una sola validación y sincronización
    # para evitar expedientes o clientes de facturación con reglas diferentes.
    from crm.views import crear_paciente_rapido_cita as crear_paciente
    return crear_paciente(request, empresa_slug)


@login_required
def crear_evento_expediente(request, empresa_slug, paciente_id=None):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_pacientes_app(request, empresa, "puede_crear_historia_clinica", "puede_expediente_clinico")
    paciente = None
    if paciente_id:
        paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    form = ExpedienteEventoForm(request.POST or None, empresa=empresa, usuario=request.user, paciente=paciente, initial={"paciente": paciente})
    if request.method == "POST" and form.is_valid():
        evento = form.save(commit=False)
        evento.empresa = empresa
        evento.creado_por = request.user
        evento.save()
        messages.success(request, "Evento agregado al expediente.")
        return volver_paciente_app(request, empresa, evento.paciente)
    return render_pacientes_app(request, empresa, "clinica/form.html", "clinica/mobile_patient_event_form.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Agregar evento al expediente",
        "paciente": paciente,
    })


@login_required
def registrar_foto_evolucion(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa, subir=True)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    from .mobile_annex_uploads import guardar_lote, preparar_lote
    form, lote = preparar_lote(request, empresa, PacienteFotoEvolucionForm, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        def guardar(formulario):
            foto = formulario.save(commit=False)
            foto.empresa = empresa
            foto.paciente = paciente
            foto.creado_por = request.user
            foto.save()
            return foto
        registros = guardar_lote(lote, guardar)
        if len(registros) == 1:
            tipo_archivo = "Video" if registros[0].video else "Foto"
            messages.success(request, f"{tipo_archivo} de evolucion registrada correctamente.")
        else:
            messages.success(request, f"{len(registros)} archivos de evolución registrados correctamente.")
        return volver_anexo_app(request, empresa, paciente, "evolucion")
    return render_anexos_app(request, empresa, paciente, "evolucion", "clinica/form.html", {
        "empresa": empresa,
        "form": form,
        "titulo": f"Registrar evolucion: {paciente.nombre}",
        "cancel_url": reverse("clinica_evolucion_paciente", args=[empresa.slug, paciente.id]),
    }, form=True)


@login_required
def subir_consentimiento_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa, subir=True)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    from .mobile_annex_uploads import guardar_lote, preparar_lote
    form, lote = preparar_lote(request, empresa, PlanConsentimientoPDFForm, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        def guardar(formulario):
            consentimiento = formulario.save(commit=False)
            consentimiento.empresa = empresa
            consentimiento.paciente = paciente
            consentimiento.contenido = consentimiento.contenido or "Plan de consentimiento firmado cargado en PDF."
            consentimiento.save()
            return consentimiento
        guardar_lote(lote, guardar)
        messages.success(request, "Plan de consentimiento PDF agregado correctamente.")
        return volver_anexo_app(request, empresa, paciente, "consentimiento")
    return render_anexos_app(request, empresa, paciente, "consentimiento", "clinica/form.html", {
        "empresa": empresa,
        "form": form,
        "titulo": f"Subir plan de consentimiento: {paciente.nombre}",
        "cancel_url": reverse("clinica_consentimientos_paciente", args=[empresa.slug, paciente.id]),
    }, form=True)


@login_required
def subir_examen_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_anexos_app(request, empresa, subir=True)
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    from .mobile_annex_uploads import guardar_lote, preparar_lote
    form, lote = preparar_lote(request, empresa, ExamenPacienteForm, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        def guardar(formulario):
            examen = formulario.save(commit=False)
            examen.empresa = empresa
            examen.paciente = paciente
            examen.subido_por = request.user
            examen.save()
            return examen
        guardar_lote(lote, guardar)
        messages.success(request, "Examen agregado correctamente al expediente.")
        return volver_anexo_app(request, empresa, paciente, "examen")
    return render_anexos_app(request, empresa, paciente, "examen", "clinica/form.html", {
        "empresa": empresa,
        "form": form,
        "titulo": f"Subir examen: {paciente.nombre}",
        "cancel_url": reverse("clinica_examenes_paciente", args=[empresa.slug, paciente.id]),
    }, form=True)


@login_required
def crear_receta_paciente(request, empresa_slug, paciente_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_recetas_app(request, empresa, "puede_crear_recetas")
    paciente = get_object_or_404(Paciente, id=paciente_id, empresa=empresa)
    avanzada = _recetas_avanzadas_activas(empresa)
    form = RecetaMedicaForm(
        request.POST or None,
        empresa=empresa,
        usuario=request.user,
    )
    lineas, errores_lineas = ([], [])
    formulario_valido = False
    if request.method == "POST":
        formulario_valido = form.is_valid()
        lineas, errores_lineas = _extraer_lineas_receta(request.POST, empresa)
        if avanzada and not lineas and not (request.POST.get("indicaciones") or "").strip():
            errores_lineas.append("Agregue al menos un medicamento o escriba las indicaciones generales.")
        for error in errores_lineas:
            form.add_error(None, error)

    if request.method == "POST" and formulario_valido and not errores_lineas:
        receta = _guardar_receta_formulario(form, empresa, paciente, request.user, lineas)
        messages.success(request, "Receta médica creada correctamente.")
        return volver_receta_app(request, empresa, paciente, receta)

    if not avanzada:
        return render(request, "clinica/form.html", {
            "empresa": empresa,
            "form": form,
            "titulo": f"Nueva receta: {paciente.nombre}",
            "cancel_url": reverse("clinica_recetas_paciente", args=[empresa.slug, paciente.id]),
        })

    plantillas = list(
        PlantillaReceta.objects.filter(empresa=empresa, activa=True)
        .prefetch_related("detalles__producto")
        .order_by("nombre")
    )
    return render_recetas_app(request, empresa, "clinica/receta_form_avanzada.html", "clinica/mobile_recipe_form.html", {
        "empresa": empresa,
        "paciente": paciente,
        "form": form,
        "catalogo_medicamentos": _catalogo_medicamentos_receta(empresa),
        "plantillas": plantillas,
        "plantillas_json": _serializar_plantillas_receta(plantillas),
        "lineas_iniciales": _serializar_lineas_receta(lineas),
        "recetas_avanzadas": avanzada,
        "can_view_recipe_manuals": _puede_consultar_manual_receta(request.user, empresa) if es_recetas_app(request, empresa) else False,
    })


@transaction.atomic
def _guardar_receta_formulario(form, empresa, paciente, usuario, lineas):
    """The original recipe save, shared without changing browser behavior."""
    receta = form.save(commit=False)
    receta.empresa = empresa
    receta.paciente = paciente
    receta.creada_por = usuario
    receta.save()
    form.save_m2m()
    if lineas:
        _guardar_detalles_receta(receta, lineas)
    return receta


@login_required
def plantillas_recetas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_plantillas_app(request, empresa, _recetas_avanzadas_activas(empresa), consulta=True)
    if not _recetas_avanzadas_activas(empresa):
        raise Http404("Las plantillas de recetas no están habilitadas para esta empresa.")
    plantillas = list(
        PlantillaReceta.objects.filter(empresa=empresa)
        .select_related("creada_por")
        .prefetch_related("detalles__producto")
        .order_by("nombre")
    )
    return render_plantillas_app(request, empresa, "clinica/plantillas_recetas.html", "clinica/mobile_recipe_template_list.html", {
        "empresa": empresa,
        "plantillas": plantillas,
    })


def _guardar_plantilla_receta_formulario(form, lineas, empresa, usuario):
    """Original template save, retaining the caller's atomic/error boundary."""
    objeto = form.save(commit=False)
    objeto.empresa = empresa
    if not objeto.creada_por_id:
        objeto.creada_por = usuario
    objeto.save()
    _guardar_detalles_plantilla(objeto, lineas)
    return objeto


def _plantilla_receta_form_view(request, empresa, plantilla=None):
    autorizar_plantillas_app(request, empresa, _recetas_avanzadas_activas(empresa))
    form = PlantillaRecetaForm(request.POST or None, instance=plantilla, empresa=empresa)
    lineas = []
    errores_lineas = []
    formulario_valido = False
    if request.method == "POST":
        formulario_valido = form.is_valid()
        lineas, errores_lineas = _extraer_lineas_receta(request.POST, empresa)
        if not lineas:
            errores_lineas.append("Agregue al menos un medicamento a la plantilla.")
        for error in errores_lineas:
            form.add_error(None, error)
    elif plantilla:
        lineas = [
            {
                "producto_id": detalle.producto_id,
                "nombre": detalle.nombre_medicamento,
                "medicamento_manual": detalle.medicamento_manual,
                "cantidad": detalle.cantidad,
                "indicaciones": detalle.indicaciones,
                "observaciones": detalle.observaciones,
            }
            for detalle in plantilla.detalles.select_related("producto").all()
        ]

    if request.method == "POST" and formulario_valido and not errores_lineas:
        try:
            with transaction.atomic():
                objeto = _guardar_plantilla_receta_formulario(form, lineas, empresa, request.user)
        except IntegrityError:
            # La constraint original decide la colisión (incluida una carrera).
            # Fuera del atomic fallido, la app conserva formulario y medicamentos.
            duplicada = PlantillaReceta.objects.filter(empresa=empresa, nombre=form.cleaned_data.get("nombre")).exclude(pk=plantilla.pk if plantilla else None)
            if not es_plantillas_app(request, empresa) or not duplicada.exists():
                raise
            form.add_error("nombre", "Ya existe una plantilla con este nombre en esta empresa.")
        else:
            messages.success(request, f"Plantilla «{objeto.nombre}» guardada correctamente.")
            return volver_plantillas_app(request, empresa)

    return render_plantillas_app(request, empresa, "clinica/plantilla_receta_form.html", "clinica/mobile_recipe_template_form.html", {
        "empresa": empresa,
        "plantilla": plantilla,
        "form": form,
        "catalogo_medicamentos": _catalogo_medicamentos_receta(empresa),
        "lineas_iniciales": _serializar_lineas_receta(lineas),
    })


@login_required
def crear_plantilla_receta(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_plantillas_app(request, empresa, _recetas_avanzadas_activas(empresa))
    if not _recetas_avanzadas_activas(empresa):
        raise Http404("Las plantillas de recetas no están habilitadas para esta empresa.")
    return _plantilla_receta_form_view(request, empresa)


@login_required
def editar_plantilla_receta(request, empresa_slug, plantilla_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_plantillas_app(request, empresa, _recetas_avanzadas_activas(empresa))
    if not _recetas_avanzadas_activas(empresa):
        raise Http404("Las plantillas de recetas no están habilitadas para esta empresa.")
    plantilla = get_object_or_404(
        PlantillaReceta.objects.prefetch_related("detalles__producto"),
        id=plantilla_id,
        empresa=empresa,
    )
    return _plantilla_receta_form_view(request, empresa, plantilla)


def _validar_nombre_catalogo_agenda(empresa, valor, opcion_id=None):
    """Original treatment-option normalization and duplicate checks."""
    nombre = " ".join((valor or "").split())
    if len(nombre) < 3 or len(nombre) > 180:
        return nombre, "length"
    opciones = OpcionServicioAgenda.objects.filter(empresa=empresa, categoria="tratamientos", nombre__iexact=nombre)
    if opcion_id is not None:
        opciones = opciones.exclude(id=opcion_id)
    return nombre, "duplicate" if opciones.exists() else None


@login_required
def tratamientos(request, empresa_slug):
    from .mobile_agenda_catalog import (
        autorizar_catalogo_agenda_app, es_catalogo_agenda_app,
        render_catalogo_agenda_app, volver_catalogo_agenda_app,
    )
    from .mobile_treatments import autorizar_tratamientos_app, es_tratamientos_app, listar_tratamientos_app

    empresa = _empresa_desde_slug(empresa_slug)
    catalogo_app = es_catalogo_agenda_app(request)
    if catalogo_app:
        autorizar_catalogo_agenda_app(request, empresa, accion="crear" if request.method == "POST" else None)
    elif es_tratamientos_app(request, empresa):
        autorizar_tratamientos_app(request, empresa)
        return listar_tratamientos_app(request, empresa)
    puede_administrar_catalogo = _puede_administrar_catalogo_clinico(request.user, empresa)
    if request.method == "POST" and request.POST.get("accion") == "crear_opcion_agenda":
        if not puede_administrar_catalogo:
            messages.error(request, "Solo administradores de la empresa pueden administrar este catálogo.")
            return redirect("clinica_tratamientos", empresa_slug=empresa.slug)
        nombre, error_nombre = _validar_nombre_catalogo_agenda(empresa, request.POST.get("nombre"))
        if error_nombre == "length":
            messages.error(request, "Escriba un nombre de tratamiento entre 3 y 180 caracteres.")
            if catalogo_app:
                return render_catalogo_agenda_app(request, empresa, modo="crear", status=400)
        elif error_nombre == "duplicate":
            messages.warning(request, "Ese tratamiento ya existe en el catálogo de citas.")
            if catalogo_app:
                return render_catalogo_agenda_app(request, empresa, modo="crear", status=400)
        else:
            OpcionServicioAgenda.objects.create(
                empresa=empresa,
                categoria="tratamientos",
                nombre=nombre,
                creado_por=request.user,
            )
            messages.success(request, f"{nombre} fue agregado al catálogo de citas.")
        if catalogo_app:
            return volver_catalogo_agenda_app(empresa)
        return redirect("clinica_tratamientos", empresa_slug=empresa.slug)

    if catalogo_app:
        return render_catalogo_agenda_app(request, empresa)
    tratamientos_qs = TratamientoPaciente.objects.filter(empresa=empresa).select_related("paciente", "profesional", "servicio")
    opciones_agenda = OpcionServicioAgenda.objects.filter(
        empresa=empresa,
        categoria="tratamientos",
    ).select_related("creado_por").order_by("orden", "nombre")
    return render(request, "clinica/tratamientos.html", {
        "empresa": empresa,
        "tratamientos": tratamientos_qs,
        "opciones_agenda": opciones_agenda,
        "puede_administrar_catalogo": puede_administrar_catalogo,
    })


@login_required
@require_POST
def editar_opcion_tratamiento_agenda(request, empresa_slug, opcion_id):
    from .mobile_agenda_catalog import (
        autorizar_catalogo_agenda_app, es_catalogo_agenda_app,
        render_catalogo_agenda_app, volver_catalogo_agenda_app,
    )

    empresa = _empresa_desde_slug(empresa_slug)
    catalogo_app = es_catalogo_agenda_app(request, ruta_accion=True)
    if catalogo_app:
        autorizar_catalogo_agenda_app(request, empresa, accion="editar", opcion_id=opcion_id)
    if not _puede_administrar_catalogo_clinico(request.user, empresa):
        messages.error(request, "Solo administradores de la empresa pueden editar este catálogo.")
        return redirect("clinica_tratamientos", empresa_slug=empresa.slug)
    opcion = get_object_or_404(
        OpcionServicioAgenda,
        id=opcion_id,
        empresa=empresa,
        categoria="tratamientos",
    )
    nombre, error_nombre = _validar_nombre_catalogo_agenda(empresa, request.POST.get("nombre"), opcion.id)
    if error_nombre == "length":
        messages.error(request, "Escriba un nombre de tratamiento entre 3 y 180 caracteres.")
        if catalogo_app:
            return render_catalogo_agenda_app(request, empresa, modo="editar", opcion=opcion, status=400)
    elif error_nombre == "duplicate":
        messages.error(request, "Ya existe otro tratamiento con ese nombre.")
        if catalogo_app:
            return render_catalogo_agenda_app(request, empresa, modo="editar", opcion=opcion, status=400)
    else:
        opcion.nombre = nombre
        opcion.activo = request.POST.get("activo") == "on"
        opcion.save(update_fields=["nombre", "activo"])
        messages.success(request, "Tratamiento actualizado correctamente.")
    if catalogo_app:
        return volver_catalogo_agenda_app(empresa)
    return redirect("clinica_tratamientos", empresa_slug=empresa.slug)


@login_required
@require_POST
def eliminar_opcion_tratamiento_agenda(request, empresa_slug, opcion_id):
    from .mobile_agenda_catalog import autorizar_catalogo_agenda_app, es_catalogo_agenda_app, volver_catalogo_agenda_app

    empresa = _empresa_desde_slug(empresa_slug)
    catalogo_app = es_catalogo_agenda_app(request, ruta_accion=True)
    if catalogo_app:
        autorizar_catalogo_agenda_app(request, empresa, accion="eliminar", opcion_id=opcion_id)
    if not _puede_administrar_catalogo_clinico(request.user, empresa):
        messages.error(request, "Solo administradores de la empresa pueden eliminar este catálogo.")
        return redirect("clinica_tratamientos", empresa_slug=empresa.slug)
    opcion = get_object_or_404(
        OpcionServicioAgenda,
        id=opcion_id,
        empresa=empresa,
        categoria="tratamientos",
    )
    nombre = opcion.nombre
    opcion.delete()
    messages.success(request, f"{nombre} fue eliminado del catálogo de citas.")
    if catalogo_app:
        return volver_catalogo_agenda_app(empresa)
    return redirect("clinica_tratamientos", empresa_slug=empresa.slug)


@login_required
def crear_tratamiento(request, empresa_slug):
    from .mobile_treatments import (
        autorizar_tratamientos_app, es_tratamientos_app,
        paciente_inicial_tratamiento_app, render_tratamiento_form_app,
        volver_tratamientos_app,
    )

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_tratamientos_app(request, empresa)
    paciente_inicial = None
    if modo_app:
        autorizar_tratamientos_app(request, empresa, crear=True, campos=TratamientoPacienteForm.base_fields)
        paciente_inicial = paciente_inicial_tratamiento_app(request, empresa)
    elif request.method == "GET" and request.GET.get("paciente"):
        paciente_inicial = get_object_or_404(Paciente, id=request.GET.get("paciente"), empresa=empresa)
    form = TratamientoPacienteForm(
        request.POST or None,
        empresa=empresa,
        usuario=request.user,
        initial={"paciente": paciente_inicial} if paciente_inicial else None,
    )
    if request.method == "POST" and form.is_valid():
        tratamiento = _guardar_tratamiento_formulario(form, empresa)
        messages.success(request, "Tratamiento creado correctamente.")
        if modo_app:
            return volver_tratamientos_app(request, empresa)
        return redirect("clinica_paciente_detalle", empresa_slug=empresa.slug, paciente_id=tratamiento.paciente_id)
    if modo_app:
        return render_tratamiento_form_app(request, empresa, form)
    return render(request, "clinica/form.html", {"empresa": empresa, "form": form, "titulo": "Nuevo tratamiento"})


@transaction.atomic
def _guardar_tratamiento_formulario(form, empresa):
    """The original treatment form remains the source of clinical authorship."""
    tratamiento = form.save(commit=False)
    tratamiento.empresa = empresa
    tratamiento.save()
    return tratamiento


def _guardar_catalogo_configuracion_formulario(form, empresa):
    """Original creation shared by clinical configuration transports."""
    registro = form.save(commit=False)
    registro.empresa = empresa
    registro.save()
    return registro


@login_required
def profesionales(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    from .mobile_configuration import (
        autorizar_configuracion_app, es_configuracion_app, render_catalogo_app,
        render_catalogo_form_app, volver_catalogo_app,
    )

    modo_app = es_configuracion_app(request, empresa)
    if modo_app:
        autorizar_configuracion_app(request, empresa, "profesionales", campos=ProfesionalSaludForm.base_fields)
    form = ProfesionalSaludForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        profesional = _guardar_catalogo_configuracion_formulario(form, empresa)
        messages.success(request, "Profesional guardado correctamente.")
        if modo_app:
            return volver_catalogo_app(empresa, "profesionales")
        return redirect("clinica_profesionales", empresa_slug=empresa.slug)
    if modo_app:
        if request.method == "POST":
            return render_catalogo_form_app(request, empresa, "profesionales", form)
        return render_catalogo_app(request, empresa, "profesionales", form)
    profesionales_qs = ProfesionalSalud.objects.filter(empresa=empresa)
    return render(
        request,
        "clinica/catalogo.html",
        {
            "empresa": empresa,
            "form": form,
            "items": profesionales_qs,
            "titulo": "Profesionales",
            "form_titulo": "Agregar",
            "form_descripcion": "Configura este registro para agenda, tratamientos y operacion clinica.",
            "puede_editar_catalogo": _puede_administrar_catalogo_clinico(request.user, empresa),
            "editar_url_name": "clinica_profesional_editar",
        },
    )


@login_required
def editar_profesional(request, empresa_slug, profesional_id):
    empresa = _empresa_desde_slug(empresa_slug)
    from .mobile_configuration import (
        autorizar_configuracion_app, es_configuracion_app, render_catalogo_form_app,
        validar_profesionales_app, volver_catalogo_app,
    )

    modo_app = es_configuracion_app(request, empresa)
    if modo_app:
        autorizar_configuracion_app(request, empresa, "profesionales", editar=True, objeto_id=profesional_id, campos=ProfesionalSaludForm.base_fields)
        validar_profesionales_app(ProfesionalSalud.objects.filter(pk=profesional_id, empresa=empresa))
    profesional = get_object_or_404(ProfesionalSalud, id=profesional_id, empresa=empresa)
    if not _puede_administrar_catalogo_clinico(request.user, empresa):
        messages.error(request, "Solo administradores de la empresa pueden editar profesionales.")
        return redirect("clinica_profesionales", empresa_slug=empresa.slug)

    form = ProfesionalSaludForm(request.POST or None, empresa=empresa, instance=profesional)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profesional actualizado correctamente.")
        if modo_app:
            return volver_catalogo_app(empresa, "profesionales")
        return redirect("clinica_profesionales", empresa_slug=empresa.slug)

    if modo_app:
        return render_catalogo_form_app(request, empresa, "profesionales", form, profesional)
    profesionales_qs = ProfesionalSalud.objects.filter(empresa=empresa)
    return render(
        request,
        "clinica/catalogo.html",
        {
            "empresa": empresa,
            "form": form,
            "items": profesionales_qs,
            "titulo": "Profesionales",
            "form_titulo": "Editar registro",
            "form_descripcion": "Actualiza el nombre, especialidad, telefono o estado del profesional seleccionado.",
            "puede_editar_catalogo": True,
            "editar_url_name": "clinica_profesional_editar",
            "objeto_editando": profesional,
        },
    )


@login_required
def servicios(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    from .mobile_configuration import (
        autorizar_configuracion_app, es_configuracion_app, render_catalogo_app,
        render_catalogo_form_app, volver_catalogo_app,
    )

    modo_app = es_configuracion_app(request, empresa)
    if modo_app:
        autorizar_configuracion_app(request, empresa, "servicios", campos=ServicioClinicoForm.base_fields)
    form = ServicioClinicoForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        servicio = _guardar_catalogo_configuracion_formulario(form, empresa)
        messages.success(request, "Servicio clinico guardado correctamente.")
        if modo_app:
            return volver_catalogo_app(empresa, "servicios")
        return redirect("clinica_servicios", empresa_slug=empresa.slug)
    if modo_app:
        if request.method == "POST":
            return render_catalogo_form_app(request, empresa, "servicios", form)
        return render_catalogo_app(request, empresa, "servicios", form)
    servicios_qs = ServicioClinico.objects.filter(empresa=empresa)
    puede_administrar = _puede_administrar_servicios_clinicos(request.user, empresa)
    return render(
        request,
        "clinica/catalogo.html",
        {
            "empresa": empresa,
            "form": form,
            "items": servicios_qs,
            "titulo": "Servicios clinicos",
            "form_titulo": "Agregar servicio",
            "form_descripcion": "Configura los servicios disponibles para la agenda y la atencion clinica.",
            "puede_editar_catalogo": puede_administrar,
            "editar_url_name": "clinica_servicio_editar",
            "eliminar_url_name": "clinica_servicio_eliminar",
            "cancelar_url_name": "clinica_servicios",
        },
    )


@login_required
def editar_servicio(request, empresa_slug, servicio_id):
    empresa = _empresa_desde_slug(empresa_slug)
    from .mobile_configuration import (
        autorizar_configuracion_app, es_configuracion_app, render_catalogo_form_app, volver_catalogo_app,
    )

    modo_app = es_configuracion_app(request, empresa)
    if modo_app:
        autorizar_configuracion_app(request, empresa, "servicios", editar=True, objeto_id=servicio_id, campos=ServicioClinicoForm.base_fields)
    servicio = get_object_or_404(ServicioClinico, id=servicio_id, empresa=empresa)
    if not _puede_administrar_servicios_clinicos(request.user, empresa):
        messages.error(request, "Solo el propietario del ERP puede editar este catalogo clinico.")
        return redirect("clinica_servicios", empresa_slug=empresa.slug)

    form = ServicioClinicoForm(request.POST or None, empresa=empresa, instance=servicio)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Servicio clinico actualizado correctamente.")
        if modo_app:
            return volver_catalogo_app(empresa, "servicios")
        return redirect("clinica_servicios", empresa_slug=empresa.slug)

    if modo_app:
        return render_catalogo_form_app(request, empresa, "servicios", form, servicio)
    servicios_qs = ServicioClinico.objects.filter(empresa=empresa)
    return render(
        request,
        "clinica/catalogo.html",
        {
            "empresa": empresa,
            "form": form,
            "items": servicios_qs,
            "titulo": "Servicios clinicos",
            "form_titulo": "Editar servicio",
            "form_descripcion": "Actualiza el nombre, categoria, duracion, color y estado del servicio seleccionado.",
            "puede_editar_catalogo": True,
            "editar_url_name": "clinica_servicio_editar",
            "eliminar_url_name": "clinica_servicio_eliminar",
            "cancelar_url_name": "clinica_servicios",
            "objeto_editando": servicio,
        },
    )


@login_required
@require_POST
def eliminar_servicio(request, empresa_slug, servicio_id):
    empresa = _empresa_desde_slug(empresa_slug)
    from .mobile_configuration import (
        autorizar_configuracion_app, es_configuracion_app,
        validar_eliminacion_servicio_app, volver_catalogo_app,
    )

    modo_app = es_configuracion_app(request, empresa)
    if modo_app:
        autorizar_configuracion_app(request, empresa, "servicios", eliminar=True, objeto_id=servicio_id)
    servicio = get_object_or_404(ServicioClinico, id=servicio_id, empresa=empresa)
    if not _puede_administrar_servicios_clinicos(request.user, empresa):
        messages.error(request, "Solo el propietario del ERP puede eliminar este catalogo clinico.")
        return redirect("clinica_servicios", empresa_slug=empresa.slug)

    if modo_app:
        validar_eliminacion_servicio_app(empresa, servicio)
    nombre = servicio.nombre
    servicio.delete()
    messages.success(
        request,
        f"El servicio {nombre} fue eliminado del catalogo. Los registros clinicos anteriores se conservaron.",
    )
    if modo_app:
        return volver_catalogo_app(empresa, "servicios")
    return redirect("clinica_servicios", empresa_slug=empresa.slug)
