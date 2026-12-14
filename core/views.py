from functools import wraps
import logging
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from django.db.models import Count, Prefetch, Q
from django.db.models.functions import TruncDate
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .assistant import responder_consulta
from .access import interfaz_clinica_activa
from .access_security import token_acceso_valido
from .access_tokens import emitir_token_acceso, enviar_correo_acceso, hash_token_acceso
from .backup_service import generar_respaldo_empresa
from .backup_tokens import generar_token_respaldo, hash_token_respaldo
from .forms import (
    EmpresaControlForm,
    PagoLicenciaEmpresaForm,
    PlanComercialForm,
    RolSistemaForm,
    SolicitudComercialPublicaForm,
    SolicitarRecuperacionForm,
    EstablecerAccesoForm,
    SuperAdminLoginForm,
    UsuarioControlCreateForm,
    UsuarioControlUpdateForm,
)
from .models import Empresa, MensajeOnix
from .models import EmpresaModulo
from .models import (
    ConfiguracionAvanzadaEmpresa,
    PagoLicenciaEmpresa,
    PlanComercial,
    PlanModulo,
    RespaldoEmpresa,
    RegistroAuditoria,
    RolSistema,
    SolicitudComercial,
    TokenRespaldoEmpresa,
    TokenAccesoUsuario,
    Usuario,
    UsuarioEmpresaPermiso,
)
from .clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES,
    PERMISOS_CLINICOS,
    PERMISOS_ERP,
    TODOS_LOS_PERMISOS_CLINICOS,
    PERMISOS_CLINICOS_LEGADOS,
)
from .user_permissions import catalogo_permisos_empresa, seleccion_permisos_empresa
from .user_directory import construir_filas_usuarios


HOST_LOCAL_PATTERNS = {
    "localhost",
    "127.0.0.1",
    "::1",
}
logger = logging.getLogger(__name__)
SESSION_EXPIRED_MESSAGE_KEY = "dvsolutions_session_expired_message"
SESSION_EXPIRED_MESSAGE = "Vuelve a iniciar sesion para continuar."
BACKUP_TOKEN_MAX_ATTEMPTS = 5
BACKUP_TOKEN_WINDOW_SECONDS = 15 * 60


@require_GET
def politica_privacidad(request):
    return render(request, "core/politica_privacidad.html")
PERMISOS_ROL_CLINICO = (
    ("Facturación", (
        ("puede_facturas", "Ingresar al módulo de facturación"),
        ("puede_crear_facturas", "Crear facturas"),
        ("puede_ver_facturas", "Ver facturas anteriores"),
        ("puede_editar_facturas", "Puede editar facturas"),
        ("puede_anular_facturas", "Puede anular facturas"),
        ("puede_cambiar_fecha_factura", "Puede cambiar fecha de factura"),
        ("puede_eliminar_borradores", "Eliminar facturas en borrador"),
        ("puede_eliminar_facturas", "Eliminar facturas"),
        ("puede_registrar_pagos_clientes", "Registrar pagos"),
        ("puede_punto_venta", "Punto de venta"),
        ("puede_cierres_caja", "Cierres de caja"),
        ("puede_clientes", "Ver clientes"),
        ("puede_crear_clientes", "Crear clientes"),
        ("puede_editar_clientes", "Editar clientes"),
        ("puede_recibos", "Recibos"),
        ("puede_egresos", "Egresos"),
        ("puede_notas_credito", "Notas de crédito"),
        ("puede_crear_notas_credito", "Crear notas de crédito"),
        ("puede_editar_notas_credito", "Editar notas de crédito"),
        ("puede_anular_notas_credito", "Anular notas de crédito"),
        ("puede_reportes", "Reportes de facturación"),
        ("puede_exportar_reportes", "Exportar reportes"),
        ("puede_cxc", "Cuentas por cobrar"),
    )),
    ("Pacientes y clínica", (
        ("puede_clinica", "Ingresar a Clínica"),
        ("puede_pacientes", "Ver pacientes"),
        ("puede_restringir_citas_paciente", "Puede marcar paciente como No Agendar"),
        ("puede_habilitar_citas_paciente", "Puede quitar restricción"),
        ("puede_ver_motivo_restriccion_paciente", "Puede ver motivo de restricción"),
        ("puede_expediente_clinico", "Trabajar expedientes"),
        ("puede_tratamientos_clinicos", "Tratamientos clínicos"),
        ("puede_configuracion_clinica", "Configuración clínica"),
        ("puede_citas", "Agenda y citas"),
    )),
    ("Gastos Adicionales", (
        ("puede_ver_gastos_adicionales", "Ver Gastos Adicionales y generar PDF"),
        ("puede_crear_gastos_adicionales", "Crear Gastos Adicionales"),
        ("puede_editar_gastos_adicionales", "Editar Gastos Adicionales"),
        ("puede_enviar_gastos_adicionales", "Enviar Gastos Adicionales"),
        ("puede_convertir_gastos_adicionales_factura", "Convertir Gasto Adicional a Factura"),
    )),
    ("Inventario y compras", (
        ("puede_productos", "Ver productos"),
        ("puede_crear_productos", "Crear productos"),
        ("puede_editar_productos", "Editar productos"),
        ("puede_proveedores", "Ver proveedores"),
        ("puede_crear_proveedores", "Crear proveedores"),
        ("puede_editar_proveedores", "Editar proveedores"),
        ("puede_inventario", "Ver inventario"),
        ("puede_ajustar_inventario", "Ajustar inventario"),
        ("puede_compras", "Ver compras"),
        ("puede_crear_compras", "Crear compras"),
        ("puede_editar_compras", "Editar compras"),
        ("puede_aplicar_compras", "Aplicar compras"),
        ("puede_anular_compras", "Anular compras"),
        ("puede_registrar_pagos_proveedores", "Pagar proveedores"),
        ("puede_cxp", "Cuentas por pagar"),
    )),
    ("Contabilidad y configuración", (
        ("puede_contabilidad", "Contabilidad"),
        ("puede_catalogo_cuentas", "Catálogo de cuentas"),
        ("puede_crear_asientos", "Crear asientos contables"),
        ("puede_contabilizar_asientos", "Contabilizar asientos"),
        ("puede_reportes_contables", "Reportes contables"),
        ("puede_cai", "Administrar CAI"),
        ("puede_impuestos", "Administrar impuestos"),
        ("puede_configuracion_facturacion", "Configuración de facturación"),
    )),
    ("Recursos Humanos", (
        ("puede_rrhh", "Ingresar a Recursos Humanos"),
        ("puede_empleados", "Empleados"),
        ("puede_planillas", "Planillas"),
        ("puede_vacaciones", "Vacaciones"),
        ("puede_configuracion_rrhh", "Configuración de Recursos Humanos"),
    )),
    ("CRM y agenda", (
        ("puede_crm", "Ingresar a CRM y Marketing"),
        ("puede_campanias", "Campañas"),
        ("puede_configuracion_crm", "Configuración de CRM"),
    )),
)


MODULOS_PERMISOS_PRESENTACION = (
    {
        "codigo": "facturacion",
        "descripcion": "Ventas, documentos fiscales, cobros, caja, clientes y reportes.",
    },
    {
        "codigo": "clinica",
        "descripcion": "Pacientes, expedientes, tratamientos y agenda clínica.",
    },
    {
        "codigo": "inventario",
        "descripcion": "Catálogo, proveedores, existencias y ciclo completo de compras.",
    },
    {
        "codigo": "contabilidad",
        "descripcion": "Operación contable, configuración fiscal, CAI e impuestos.",
    },
    {
        "codigo": "rrhh",
        "descripcion": "Empleados, planillas, vacaciones y configuración laboral.",
    },
    {
        "codigo": "crm",
        "descripcion": "Relación con clientes, campañas y configuración comercial.",
    },
)

CATEGORIAS_PERMISOS_CLINICOS = {
    "puede_facturas": "Acceso y documentos",
    "puede_crear_facturas": "Acceso y documentos",
    "puede_ver_facturas": "Acceso y documentos",
    "puede_editar_facturas": "Acceso y documentos",
    "puede_cambiar_fecha_factura": "Acceso y documentos",
    "puede_anular_facturas": "Acceso y documentos",
    "puede_eliminar_borradores": "Acceso y documentos",
    "puede_eliminar_facturas": "Acceso y documentos",
    "puede_registrar_pagos_clientes": "Cobros y caja",
    "puede_punto_venta": "Cobros y caja",
    "puede_cierres_caja": "Cobros y caja",
    "puede_recibos": "Cobros y caja",
    "puede_egresos": "Cobros y caja",
    "puede_clientes": "Clientes",
    "puede_crear_clientes": "Clientes",
    "puede_editar_clientes": "Clientes",
    "puede_notas_credito": "Notas de crédito",
    "puede_crear_notas_credito": "Notas de crédito",
    "puede_editar_notas_credito": "Notas de crédito",
    "puede_anular_notas_credito": "Notas de crédito",
    "puede_reportes": "Reportes y cartera",
    "puede_exportar_reportes": "Reportes y cartera",
    "puede_cxc": "Reportes y cartera",
    "puede_clinica": "Acceso clínico",
    "puede_pacientes": "Acceso clínico",
    "puede_restringir_citas_paciente": "Restricción de citas",
    "puede_habilitar_citas_paciente": "Restricción de citas",
    "puede_ver_motivo_restriccion_paciente": "Restricción de citas",
    "puede_expediente_clinico": "Atención al paciente",
    "puede_tratamientos_clinicos": "Atención al paciente",
    "puede_citas": "Agenda clínica",
    "puede_configuracion_clinica": "Administración clínica",
    "puede_ver_gastos_adicionales": "Gastos Adicionales",
    "puede_crear_gastos_adicionales": "Gastos Adicionales",
    "puede_editar_gastos_adicionales": "Gastos Adicionales",
    "puede_enviar_gastos_adicionales": "Gastos Adicionales",
    "puede_convertir_gastos_adicionales_factura": "Gastos Adicionales",
    "puede_productos": "Productos",
    "puede_crear_productos": "Productos",
    "puede_editar_productos": "Productos",
    "puede_proveedores": "Proveedores",
    "puede_crear_proveedores": "Proveedores",
    "puede_editar_proveedores": "Proveedores",
    "puede_inventario": "Inventario",
    "puede_ajustar_inventario": "Inventario",
    "puede_compras": "Compras",
    "puede_crear_compras": "Compras",
    "puede_editar_compras": "Compras",
    "puede_aplicar_compras": "Compras",
    "puede_anular_compras": "Compras",
    "puede_registrar_pagos_proveedores": "Compras",
    "puede_cxp": "Compras",
    "puede_contabilidad": "Operación contable",
    "puede_catalogo_cuentas": "Operación contable",
    "puede_crear_asientos": "Asientos contables",
    "puede_contabilizar_asientos": "Asientos contables",
    "puede_reportes_contables": "Informes contables",
    "puede_cai": "Configuración fiscal",
    "puede_impuestos": "Configuración fiscal",
    "puede_configuracion_facturacion": "Configuración fiscal",
    "puede_rrhh": "Acceso a Recursos Humanos",
    "puede_empleados": "Gestión del personal",
    "puede_planillas": "Gestión del personal",
    "puede_vacaciones": "Gestión del personal",
    "puede_configuracion_rrhh": "Configuración de RR. HH.",
    "puede_crm": "Acceso a CRM",
    "puede_campanias": "Campañas",
    "puede_configuracion_crm": "Configuración de CRM",
}

# El catálogo nuevo es la única fuente para roles clínicos granulares. Los
# campos antiguos permanecen en el modelo para no alterar roles ya existentes.
PERMISOS_ROL_CLINICO_LEGADO = PERMISOS_ROL_CLINICO
PERMISOS_ROL_CLINICO = PERMISOS_CLINICOS


def _puede_administrar_usuarios_clinicos(usuario, empresa):
    return bool(
        usuario
        and usuario.is_authenticated
        and interfaz_clinica_activa(empresa)
        and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and usuario.puede_acceder_empresa(empresa)
        and (
            usuario.is_superuser
            or getattr(usuario, "puede_administrar_usuarios_clinicos", False)
        )
    )


def _permisos_visibles_rol(rol):
    if not rol:
        return []
    catalogo = PERMISOS_ROL_CLINICO if rol.usa_permisos_clinicos_granulares else PERMISOS_ROL_CLINICO_LEGADO
    return [
        {
            "grupo": grupo,
            "permisos": [etiqueta for campo, etiqueta in permisos if getattr(rol, campo, False)],
        }
        for grupo, permisos in catalogo
        if any(getattr(rol, campo, False) for campo, _ in permisos)
    ]


def _usuarios_operativos_de_empresa(empresa):
    """Usuarios administrables vinculados realmente a una empresa.

    La baja desde Control conserva la identidad para la trazabilidad histórica,
    pero el usuario deja de formar parte de las pantallas operativas y de los
    endpoints de permisos de todas sus empresas.
    """
    return (
        Usuario.objects
        .filter(
            Q(empresa=empresa) | Q(empresas_acceso=empresa),
            is_superuser=False,
            retirado_control=False,
        )
        .distinct()
    )


def _usuario_empresas_config(form, request):
    empresas = list(Empresa.objects.filter(activa=True).order_by("nombre"))
    roles_clinicos = list(RolSistema.objects.filter(activo=True, es_rol_clinico=True).order_by("nombre"))
    roles_erp = list(RolSistema.objects.filter(activo=True, es_rol_clinico=False).order_by("nombre"))
    seleccionadas = set()
    if request.method == "POST":
        seleccionadas.update(int(valor) for valor in request.POST.getlist("empresas_acceso") if valor.isdigit())
        empresa_principal = request.POST.get("empresa")
        if empresa_principal and empresa_principal.isdigit():
            seleccionadas.add(int(empresa_principal))
    else:
        usuario = getattr(form, "instance", None)
        if usuario and usuario.pk:
            seleccionadas.update(usuario.empresas_acceso.values_list("id", flat=True))
            if usuario.empresa_id:
                seleccionadas.add(usuario.empresa_id)
        else:
            inicial = form.fields.get("empresas_acceso").initial if "empresas_acceso" in form.fields else None
            if inicial:
                seleccionadas.update(getattr(item, "id", item) for item in inicial)

    permisos_actuales = {}
    usuario = getattr(form, "instance", None)
    if usuario and usuario.pk:
        permisos_actuales = {
            permiso.empresa_id: permiso
            for permiso in usuario.permisos_por_empresa.filter(activo=True).select_related("rol_sistema")
        }

    config = []
    for empresa in empresas:
        posted_role = request.POST.get(f"empresa_rol_{empresa.id}") if request.method == "POST" else None
        asignacion = permisos_actuales.get(empresa.id)
        personalizado = bool(asignacion and asignacion.permisos_personalizados is not None)
        modo_inicial = "personalizado" if personalizado or not usuario.pk else "rol"
        modo = request.POST.get(f"empresa_modo_permisos_{empresa.pk}", modo_inicial) if request.method == "POST" else modo_inicial
        if request.method == "POST":
            seleccion = set(seleccion_permisos_empresa(request.POST, empresa.pk))
        elif personalizado:
            valores = asignacion.permisos_personalizados
            seleccion = {campo for campo, activo in valores.items() if activo is True} if isinstance(valores, dict) else set()
        else:
            rol = asignacion.rol_sistema if asignacion else usuario.rol_sistema
            seleccion = {
                campo for _, permisos in catalogo_permisos_empresa(empresa)
                for campo, _ in permisos if rol and getattr(rol, campo, False)
            }
        config.append({
            "empresa": empresa,
            "seleccionada": empresa.id in seleccionadas,
            "rol_id": int(posted_role) if posted_role and posted_role.isdigit() else (asignacion.rol_sistema_id if asignacion else None),
            "roles": roles_clinicos if empresa.slug in EMPRESAS_CLINICAS_CON_ROLES else roles_erp,
            "catalogo": "Clínica" if empresa.slug in EMPRESAS_CLINICAS_CON_ROLES else "ERP",
            "modo_permisos": modo,
            "grupos_permisos": [
                {"nombre": nombre, "permisos": [
                    {"campo": campo, "etiqueta": etiqueta, "activo": campo in seleccion}
                    for campo, etiqueta in permisos
                ]}
                for nombre, permisos in catalogo_permisos_empresa(empresa)
            ],
        })
    return {"empresas_config": config}


def _guardar_roles_por_empresa(usuario, post_data):
    empresas_ids = set(usuario.empresas_acceso.values_list("id", flat=True))
    if usuario.empresa_id:
        empresas_ids.add(usuario.empresa_id)

    UsuarioEmpresaPermiso.objects.filter(usuario=usuario).exclude(empresa_id__in=empresas_ids).delete()
    empresas = {empresa.id: empresa for empresa in Empresa.objects.filter(id__in=empresas_ids)}
    for empresa_id in empresas_ids:
        modo = post_data.get(f"empresa_modo_permisos_{empresa_id}")
        if modo == "personalizado":
            permitidos = {campo for _, grupo in catalogo_permisos_empresa(empresas[empresa_id]) for campo, _ in grupo}
            seleccion = set(seleccion_permisos_empresa(post_data, empresa_id))
            if seleccion - permitidos:
                raise ValidationError("El catálogo no admite los permisos seleccionados.")
            UsuarioEmpresaPermiso.objects.update_or_create(
                usuario=usuario, empresa_id=empresa_id,
                defaults={"rol_sistema": None, "activo": True,
                          "permisos_personalizados": {campo: True for campo in sorted(seleccion)}},
            )
            continue
        if modo is not None and modo != "rol":
            raise ValidationError("Modo de permisos no válido.")
        if modo is None and f"empresa_rol_{empresa_id}" not in post_data:
            # Un cliente anterior que no envía esta sección no borra la selección individual.
            continue
        rol_id = post_data.get(f"empresa_rol_{empresa_id}")
        if rol_id and str(rol_id).isdigit():
            empresa = empresas.get(empresa_id)
            es_clinica = bool(empresa and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES)
            rol = RolSistema.objects.filter(
                pk=int(rol_id), activo=True, es_rol_clinico=es_clinica,
            ).first()
            if rol:
                UsuarioEmpresaPermiso.objects.update_or_create(
                    usuario=usuario,
                    empresa_id=empresa_id,
                    defaults={"rol_sistema": rol, "activo": True, "permisos_personalizados": None},
                )
            else:
                UsuarioEmpresaPermiso.objects.filter(usuario=usuario, empresa_id=empresa_id).delete()
        else:
            UsuarioEmpresaPermiso.objects.filter(usuario=usuario, empresa_id=empresa_id).delete()


def _public_demo_catalog():
    return {
        "facturacion": {
            "slug": "facturacion",
            "titulo": "Facturación y cobros",
            "subtitulo": "Demo de factura",
            "descripcion": "Visualización de facturas, cobros, impuestos, retenciones y lectura ejecutiva de la operación comercial.",
            "metricas": [
                ("Factura", "000-001-01-00000364"),
                ("Total", "L 53,229.42"),
                ("Estado", "Emitida"),
            ],
            "lineas": [
                "Factura premium con resumen fiscal, subtotal, impuesto y total final.",
                "Historial de pagos, recibos y lectura de saldo pendiente.",
                "Formato pensado para gestión comercial y control operativo.",
            ],
            "detalle_titulo": "Vista demo de factura empresarial",
            "detalle_intro": "Esta demo reproduce la sensación visual de una factura premium dentro del ecosistema DV Solutions, con lectura comercial, fiscal y financiera lista para presentar al cliente.",
            "detalle_bloques": [
                ("Cliente", "Constructora del Norte, S. de R.L."),
                ("RTN", "08011999123456"),
                ("Método de pago", "Transferencia bancaria"),
                ("Estado", "Emitida y lista para cobro"),
            ],
            "detalle_items": [
                ("Implementación de módulo comercial", "L 28,950.00"),
                ("Configuración fiscal y CAI", "L 9,850.00"),
                ("Capacitación operativa", "L 7,486.45"),
                ("ISV 15%", "L 6,942.97"),
            ],
            "detalle_total": "L 53,229.42",
            "cta_label": "Solicitar una demo comercial de facturación",
        },
        "rrhh": {
            "slug": "rrhh",
            "titulo": "Recursos humanos",
            "subtitulo": "Demo RRHH",
            "descripcion": "Gestión de empleados, planillas, vacaciones y estructura interna con una vista más clara para operaciones administrativas.",
            "metricas": [
                ("Empleados", "128"),
                ("Planilla", "Mensual"),
                ("Alertas", "4"),
            ],
            "lineas": [
                "Expedientes, vacaciones, bonos y deducciones en un solo flujo.",
                "Panel preparado para seguimiento administrativo y soporte operativo.",
                "Diseño pensado para empresas que necesitan control sin complejidad visual.",
            ],
            "detalle_titulo": "Vista demo de planilla y gestión de personal",
            "detalle_intro": "Esta demo muestra cómo DV Solutions puede presentar planillas, equipo humano y alertas de RRHH con una lectura ejecutiva, limpia y lista para operación real.",
            "detalle_bloques": [
                ("Periodo", "Mayo 2026"),
                ("Empleados liquidados", "128"),
                ("Neto a pagar", "L 1,284,540.20"),
                ("Estado", "Planilla lista para aprobación"),
            ],
            "detalle_items": [
                ("Sueldos base", "L 1,020,000.00"),
                ("Horas extra y bonos", "L 142,880.00"),
                ("IHSS + RAP + ISR", "L 86,450.30"),
                ("Neto a depositar", "L 1,076,429.70"),
            ],
            "detalle_total": "L 1,284,540.20",
            "cta_label": "Solicitar demo de RRHH y planilla",
        },
        "crm": {
            "slug": "crm",
            "titulo": "CRM y seguimiento",
            "subtitulo": "Demo comercial",
            "descripcion": "Campañas, citas, prospectos y acciones comerciales coordinadas desde una capa más estratégica del negocio.",
            "metricas": [
                ("Campañas", "12"),
                ("Citas", "26"),
                ("Prospectos", "41"),
            ],
            "lineas": [
                "Seguimiento a leads, campañas y conversaciones desde el mismo ecosistema.",
                "Ideal para equipos que venden, dan seguimiento o convierten demos en clientes.",
                "Conexión natural entre marketing, operación y ventas.",
            ],
            "detalle_titulo": "Vista demo de CRM y mensajes masivos",
            "detalle_intro": "Esta demo muestra cómo un equipo comercial puede lanzar mensajes masivos, mover prospectos por etapa y coordinar citas sin salir del mismo sistema.",
            "detalle_bloques": [
                ("Campaña activa", "Lanzamiento ERP regional"),
                ("Mensajes enviados", "1,240"),
                ("Respuestas recibidas", "214"),
                ("Estado", "Seguimiento comercial en curso"),
            ],
            "detalle_items": [
                ("WhatsApp masivo segmentado", "Campaña enviada a prospectos filtrados por interés"),
                ("Agenda de citas", "26 reuniones en ejecución"),
                ("Embudo comercial", "41 prospectos activos"),
                ("Tablero de conversión", "12 oportunidades en propuesta"),
            ],
            "detalle_total": "Operación comercial en tiempo real",
            "cta_label": "Solicitar demo de CRM y automatización",
        },
    }


def _notify_new_commercial_request(solicitud):
    recipients = getattr(settings, "COMMERCIAL_REQUEST_RECIPIENTS", [])
    if not recipients:
        return "skipped"

    subject = f"Nueva solicitud comercial - {solicitud.nombre_contacto}"
    body = (
        f"Nombre: {solicitud.nombre_contacto}\n"
        f"Empresa: {solicitud.empresa_interesada or '-'}\n"
        f"RTN: {solicitud.rtn_empresa or '-'}\n"
        f"Correo: {solicitud.correo}\n"
        f"Telefono: {solicitud.telefono or '-'}\n"
        f"Servicio: {solicitud.get_servicio_interes_display()}\n"
        f"Solicita prueba: {'Si' if solicitud.solicita_prueba else 'No'}\n"
        f"Estado inicial: {solicitud.get_estado_display()}\n\n"
        f"Mensaje:\n{solicitud.mensaje}\n"
    )

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
            fail_silently=False,
        )
        if "console.EmailBackend" in settings.EMAIL_BACKEND:
            return "console"
        return "sent"
    except Exception:
        logger.exception("No se pudo enviar la notificacion de solicitud comercial %s", solicitud.id)
        return "failed"


def _client_ip(request):
    forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def _normalizar_whatsapp_number(raw_number):
    if not raw_number:
        return ""
    return "".join(ch for ch in str(raw_number) if ch.isdigit())


def _build_whatsapp_link(message, number=None):
    target = _normalizar_whatsapp_number(number or getattr(settings, "PUBLIC_WHATSAPP_NUMBER", ""))
    if not target:
        return ""
    return f"https://wa.me/{target}?text={quote(message)}"


def _public_whatsapp_display():
    numero = _normalizar_whatsapp_number(getattr(settings, "PUBLIC_WHATSAPP_NUMBER", ""))
    if not numero:
        return ""
    if numero.startswith("504") and len(numero) == 11:
        return f"+504 {numero[3:7]}-{numero[7:]}"
    return f"+{numero}"


def _login_throttle_key(scope, request):
    return f"login-throttle:{scope}:{_client_ip(request)}"


def _login_block_seconds(scope, request):
    throttle_data = cache.get(_login_throttle_key(scope, request))
    if not throttle_data:
        return 0

    locked_until = throttle_data.get("locked_until")
    if not locked_until:
        return 0

    remaining = int(locked_until - timezone.now().timestamp())
    if remaining <= 0:
        cache.delete(_login_throttle_key(scope, request))
        return 0
    return remaining


def _register_login_failure(scope, request):
    throttle_key = _login_throttle_key(scope, request)
    window_seconds = settings.LOGIN_THROTTLE_WINDOW_SECONDS
    throttle_limit = settings.LOGIN_THROTTLE_LIMIT
    now_ts = timezone.now().timestamp()
    throttle_data = cache.get(throttle_key) or {
        "count": 0,
        "first_failure": now_ts,
        "locked_until": 0,
    }

    first_failure = throttle_data.get("first_failure", now_ts)
    if first_failure + window_seconds <= now_ts:
        throttle_data = {
            "count": 0,
            "first_failure": now_ts,
            "locked_until": 0,
        }

    throttle_data["count"] += 1
    if throttle_data["count"] >= throttle_limit:
        throttle_data["locked_until"] = now_ts + window_seconds

    cache.set(throttle_key, throttle_data, timeout=window_seconds * 2)
    return _login_block_seconds(scope, request)


def _clear_login_failures(scope, request):
    cache.delete(_login_throttle_key(scope, request))


def _backup_token_throttle_key(empresa, request):
    return f"backup-token:{empresa.pk}:{_client_ip(request)}"


def _backup_token_attempts(empresa, request):
    return cache.get(_backup_token_throttle_key(empresa, request), 0)


def _register_backup_token_failure(empresa, request):
    key = _backup_token_throttle_key(empresa, request)
    attempts = cache.get(key, 0) + 1
    cache.set(key, attempts, timeout=BACKUP_TOKEN_WINDOW_SECONDS)
    return attempts


def _clear_backup_token_failures(empresa, request):
    cache.delete(_backup_token_throttle_key(empresa, request))


def _host_sin_puerto(request):
    return (request.get_host() or "").split(":")[0].strip().lower()


def _empresa_desde_host(request):
    host = _host_sin_puerto(request)
    if not host or host in HOST_LOCAL_PATTERNS or re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host):
        return None

    labels = [label for label in host.split(".") if label]
    if len(labels) < 3:
        return None

    subdominio = labels[0]
    if subdominio in {"www", "erp", "test", "app"}:
        return None

    empresa = Empresa.objects.filter(slug=subdominio, activa=True).first()
    if empresa:
        return empresa

    # Los slugs internos existentes usan guion bajo, pero los nombres DNS solo
    # deben usar letras, numeros y guiones. Ej.: hospital-mia -> hospital_mia.
    slug_compatible = subdominio.replace("-", "_")
    if slug_compatible != subdominio:
        return Empresa.objects.filter(slug=slug_compatible, activa=True).first()

    return None


def _resolver_empresa_request(request, slug=None):
    if slug:
        return get_object_or_404(Empresa, slug=slug, activa=True)

    empresa = _empresa_desde_host(request)
    if empresa:
        return empresa

    raise Http404("No se encontro una empresa valida para este acceso.")


def _usa_host_empresa(request, empresa):
    empresa_host = _empresa_desde_host(request)
    return bool(empresa_host and empresa_host.id == empresa.id)


def _redirect_login_empresa(request, empresa):
    if _usa_host_empresa(request, empresa):
        return redirect("empresa_login_host")
    return redirect("empresa_login", slug=empresa.slug)


def _flash_session_expired_message(request):
    mensaje = request.session.pop(SESSION_EXPIRED_MESSAGE_KEY, None)
    if mensaje:
        messages.warning(request, mensaje)


@never_cache
def csrf_failure(request, reason=""):
    if (request.path or "").startswith("/formularios/clinica/seguimiento/"):
        from clinica.reserva_recordatorio import error_csrf_recordatorio

        return error_csrf_recordatorio(request)
    request.session[SESSION_EXPIRED_MESSAGE_KEY] = SESSION_EXPIRED_MESSAGE
    path = request.path or ""
    if path.startswith("/control/"):
        return redirect("superadmin_login")

    empresa_host = _empresa_desde_host(request)
    if empresa_host:
        return redirect("empresa_login_host")

    partes = [parte for parte in path.split("/") if parte]
    if partes:
        empresa = Empresa.objects.filter(slug=partes[0]).first()
        if empresa:
            return redirect("empresa_login", slug=empresa.slug)

    return redirect("public_access")


@never_cache
@require_GET
def login_csrf_token(request):
    # Otra pestaña puede haber rotado la cookie desde que se abrió el login.
    return JsonResponse({"csrfToken": get_token(request)})


def _redirect_dashboard_empresa(request, empresa):
    if _usa_host_empresa(request, empresa):
        return redirect("dashboard_host")
    return redirect("dashboard", slug=empresa.slug)


def _minutes_remaining(seconds):
    if seconds <= 0:
        return 1
    return max(1, (seconds + 59) // 60)


def _es_perfil_clinico(empresa):
    return interfaz_clinica_activa(empresa)


@never_cache
def empresa_login(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)
    if empresa.tipo_solucion == "tecnicentro":
        return redirect("tecnicentro_login", empresa_slug=empresa.slug)
    es_perfil_clinico = _es_perfil_clinico(empresa)
    # El grupo clinico conserva su identidad exclusiva.
    login_clinico_premium = empresa.slug in {
        "hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos",
    }
    template_name = "core/login_clinico_premium.html" if login_clinico_premium else "core/login_corporativo.html"
    _flash_session_expired_message(request)
    throttle_scope = f"empresa:{empresa.slug}"

    if request.method == 'POST':
        bloqueo_restante = _login_block_seconds(throttle_scope, request)
        if bloqueo_restante > 0:
            messages.error(
                request,
                f"Por seguridad bloqueamos temporalmente este acceso. Intenta nuevamente en {_minutes_remaining(bloqueo_restante)} minuto(s).",
            )
            return render(request, template_name, {'empresa': empresa, 'es_perfil_clinico': es_perfil_clinico})

        username = (request.POST.get('username') or "").strip()
        password = request.POST.get('password')

        user = authenticate(request, username=username, password=password, empresa=empresa)

        if user is not None:
            if user.puede_acceder_empresa(empresa):
                _clear_login_failures(throttle_scope, request)
                login(request, user)
                request.session.set_expiry(None if request.POST.get("remember") == "on" else 0)
                siguiente = (request.POST.get("next") or request.GET.get("next") or "").strip()
                if siguiente and url_has_allowed_host_and_scheme(
                    siguiente,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(siguiente)
                return _redirect_dashboard_empresa(request, empresa)
            else:
                bloqueo_restante = _register_login_failure(throttle_scope, request)
                messages.error(request, "El correo no pertenece a esta empresa.")
                if bloqueo_restante > 0:
                    messages.error(
                        request,
                        f"Por seguridad bloqueamos temporalmente este acceso. Intenta nuevamente en {_minutes_remaining(bloqueo_restante)} minuto(s).",
                    )
        else:
            bloqueo_restante = _register_login_failure(throttle_scope, request)
            messages.error(request, "Correo o contrasena incorrectos.")
            if bloqueo_restante > 0:
                messages.error(
                    request,
                    f"Por seguridad bloqueamos temporalmente este acceso. Intenta nuevamente en {_minutes_remaining(bloqueo_restante)} minuto(s).",
                )

    return render(request, template_name, {'empresa': empresa, 'es_perfil_clinico': es_perfil_clinico})


def solicitar_recuperacion(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)
    form = SolicitarRecuperacionForm(request.POST or None)
    enviado = False

    if request.method == "POST" and form.is_valid():
        throttle_key = f"password-recovery:{empresa.pk}:{_client_ip(request)}"
        intentos = cache.get(throttle_key, 0)
        if intentos < 3:
            cache.set(throttle_key, intentos + 1, timeout=15 * 60)
            usuario = Usuario.objects.filter(
                Q(empresa=empresa) | Q(empresas_acceso=empresa),
                email__iexact=form.cleaned_data["email"],
                is_active=True,
            ).distinct().first()
            if usuario:
                token_raw, token = emitir_token_acceso(
                    usuario,
                    TokenAccesoUsuario.TIPO_RECUPERACION,
                    request=request,
                    horas=2,
                )
                try:
                    enviar_correo_acceso(
                        request,
                        usuario,
                        token_raw,
                        token,
                        TokenAccesoUsuario.TIPO_RECUPERACION,
                    )
                except Exception:
                    logger.exception("No se pudo enviar la recuperacion de acceso para el usuario %s", usuario.pk)
        enviado = True

    return render(
        request,
        "core/solicitar_recuperacion.html",
        {"empresa": empresa, "form": form, "enviado": enviado},
    )


@never_cache
def establecer_acceso(request, token_raw):
    token = (
        TokenAccesoUsuario.objects.select_related("usuario", "usuario__empresa")
        .filter(
            token_hash=hash_token_acceso(token_raw),
            revocado=False,
            fecha_uso__isnull=True,
            fecha_expiracion__gt=timezone.now(),
        )
        .first()
    )
    if not token or not token_acceso_valido(token, token.usuario):
        return render(request, "core/establecer_acceso.html", {"token_invalido": True}, status=400)

    usuario = token.usuario
    guardado = False
    if request.method == "POST":
        with transaction.atomic():
            # All access mutations lock the owner before its tokens. Read again
            # under that lock so an old form cannot undo an administrative block
            # or consume a link that another request has just used.
            usuario = Usuario.objects.select_for_update().filter(pk=token.usuario_id).first()
            token = TokenAccesoUsuario.objects.select_for_update().filter(pk=token.pk).first()
            if not usuario or not token_acceso_valido(token, usuario):
                return render(request, "core/establecer_acceso.html", {"token_invalido": True}, status=400)
            form = EstablecerAccesoForm(usuario, request.POST)
            if form.is_valid():
                form.save(commit=False)
                if token.tipo == TokenAccesoUsuario.TIPO_INVITACION:
                    usuario.is_active = True
                usuario.save(update_fields=["password", "is_active"])
                token.fecha_uso = timezone.now()
                token.save(update_fields=["fecha_uso"])
                TokenAccesoUsuario.objects.filter(
                    usuario=usuario,
                    fecha_uso__isnull=True,
                    revocado=False,
                ).exclude(pk=token.pk).update(
                    revocado=True,
                    fecha_revocacion=timezone.now(),
                )
                guardado = True
    else:
        form = EstablecerAccesoForm(usuario)

    if guardado:
        messages.success(request, "Tu contrasena fue creada correctamente. Ya puedes iniciar sesion con tu correo.")
        if usuario.empresa_id:
            return redirect("empresa_login", slug=usuario.empresa.slug)
        return redirect("superadmin_login")

    return render(
        request,
        "core/establecer_acceso.html",
        {"form": form, "usuario_obj": usuario, "token_obj": token},
    )


def _public_site_context(form=None):
    demos_catalogo = list(_public_demo_catalog().values())
    whatsapp_url = _build_whatsapp_link(
        "Hola DV Solutions, quiero información sobre una propuesta o una demo del sistema."
    )
    onix_whatsapp_url = _build_whatsapp_link(
        "Hola DV Solutions, quiero conocer a Onix, el agente empresarial del ERP."
    )
    return {
        "public_form": form or SolicitudComercialPublicaForm(),
        "erp_login_url": "/acceso/",
        "public_whatsapp_url": whatsapp_url,
        "onix_whatsapp_url": onix_whatsapp_url,
        "public_whatsapp_display": _public_whatsapp_display(),
        "public_email": (getattr(settings, "COMMERCIAL_REQUEST_RECIPIENTS", None) or ["dv.solutionshn@gmail.com"])[0],
        "public_base_url": getattr(settings, "PUBLIC_BASE_URL", "https://dvsolutionshn.com"),
        "eslogan_principal": "No te tienes que adaptar al sistema, el sistema se adapta a ti.",
        "modulos_erp": [
            {"icono": "factura", "titulo": "Facturación con CAI", "descripcion": "Facturas, recibos, notas de crédito y multimoneda, con control de CAI, rangos y vencimientos. PDF listo para enviar por WhatsApp."},
            {"icono": "pos", "titulo": "Punto de venta", "descripcion": "Venta rápida en mostrador con pagos mixtos, promociones configurables y cierre ordenado."},
            {"icono": "cotizacion", "titulo": "Cotizaciones", "descripcion": "Propuestas profesionales que se convierten en factura sin volver a capturar nada."},
            {"icono": "inventario", "titulo": "Inventario y bodegas", "descripcion": "Existencias por bodega, kardex, costos y ajustes, con productos y servicios en un catálogo claro."},
            {"icono": "compras", "titulo": "Compras y proveedores", "descripcion": "Compras de contado y crédito, pagos a proveedores, comprobantes de egreso y comisiones."},
            {"icono": "cartera", "titulo": "Cuentas por cobrar y pagar", "descripcion": "Saldos por cliente y proveedor, abonos, recibos y movimientos bancarios."},
            {"icono": "contabilidad", "titulo": "Contabilidad", "descripcion": "Cada operación genera su asiento. Catálogo de cuentas, libros y reportes contables ejecutivos."},
            {"icono": "crm", "titulo": "CRM y campañas", "descripcion": "Prospectos, embudo comercial, campañas por WhatsApp y mensajes automáticos de cumpleaños y seguimiento."},
            {"icono": "agenda", "titulo": "Agenda de citas", "descripcion": "Calendario por profesional y cubículo, con confirmaciones y recordatorios automáticos por WhatsApp."},
            {"icono": "rrhh", "titulo": "RRHH y planillas", "descripcion": "Expedientes, vacaciones, bonos y deducciones. Planilla con IHSS, RAP e ISR calculados y trazables."},
            {"icono": "clinica", "titulo": "Gestión clínica", "descripcion": "Expediente clínico, preconsulta por enlace, recetas, consentimientos, exámenes y planes de tratamiento."},
            {"icono": "taller", "titulo": "Tecnicentro", "descripcion": "Recepción, inspección, diagnóstico, órdenes de trabajo y entrega del vehículo en un mismo flujo."},
        ],
        "industrias": [
            {
                "imagen": "core/img/web/clinic.webp",
                "etiqueta": "Salud",
                "titulo": "Clínicas, hospitales y centros estéticos",
                "descripcion": "Desde la agenda hasta la factura, con el expediente del paciente en el centro.",
                "puntos": [
                    "Expediente clínico continuo con evolución, exámenes y documentos",
                    "Preconsulta y registro de pacientes por enlace",
                    "Recetas, plantillas, incapacidades y consentimientos",
                    "Agenda por profesional con recordatorios por WhatsApp",
                ],
            },
            {
                "imagen": "core/img/web/workshop.webp",
                "etiqueta": "Automotriz",
                "titulo": "Tecnicentros y talleres",
                "descripcion": "Cada vehículo con su historia, cada orden con su responsable.",
                "puntos": [
                    "Recepción e inspección del vehículo",
                    "Diagnóstico y orden de trabajo",
                    "Agenda del taller y seguimiento al cliente",
                    "Facturación y entrega sin doble captura",
                ],
            },
            {
                "imagen": "core/img/web/pos.webp",
                "etiqueta": "Comercio",
                "titulo": "Comercio, retail y distribución",
                "descripcion": "Vende rápido en mostrador sin perder el control del inventario.",
                "puntos": [
                    "Punto de venta con pagos mixtos y promociones",
                    "Inventario por bodega y kardex",
                    "Compras, proveedores y cuentas por pagar",
                    "Reportes de ventas e impuestos",
                ],
            },
            {
                "imagen": "core/img/web/quotes.webp",
                "etiqueta": "Servicios",
                "titulo": "Servicios profesionales y empresas",
                "descripcion": "Cotiza, factura y cobra con una imagen seria frente a tus clientes.",
                "puntos": [
                    "Cotizaciones que se convierten en factura",
                    "CRM, embudo y campañas comerciales",
                    "Cartera y cobros al día",
                    "Contabilidad y planilla integradas",
                ],
            },
        ],
        "flujo_operacion": [
            ("Vendes", "Cotización, punto de venta o factura con CAI."),
            ("Se mueve el inventario", "Existencias y costos se actualizan solos."),
            ("Se registra el cobro", "Cuentas por cobrar, recibos y bancos al día."),
            ("Se contabiliza", "El asiento contable se genera automáticamente."),
            ("Decides", "Reportes e indicadores con lo que realmente ocurre."),
        ],
        "control_puntos": [
            ("Multiempresa real", "Cada empresa con su enlace, sus datos y sus usuarios, completamente separados."),
            ("Roles y permisos", "Permisos por usuario y por empresa, hasta el nivel de acción: crear, editar o anular."),
            ("Auditoría", "Registro de quién hizo qué y cuándo en los movimientos importantes."),
            ("Respaldos", "Copias de seguridad de la información de cada empresa."),
            ("En la nube", "Acceso desde la oficina, la casa o el celular, sin instalar nada."),
            ("Soporte local", "Un equipo en Honduras que conoce tu operación y te acompaña después de la implementación."),
        ],
        "servicios_destacados": [
            {
                "titulo": "Software a medida",
                "descripcion": "Plataformas internas y herramientas operativas construidas sobre el flujo real de tu empresa.",
            },
            {
                "titulo": "Sitios web y portales",
                "descripcion": "Webs corporativas, páginas comerciales y portales privados que proyectan una marca sólida.",
            },
            {
                "titulo": "Aplicaciones móviles",
                "descripcion": "Apps para ventas, supervisión, trabajo de campo o atención a clientes desde cualquier dispositivo.",
            },
            {
                "titulo": "Integraciones y automatización",
                "descripcion": "Conectamos WhatsApp, bancos, APIs y servicios externos para que la información fluya sola.",
            },
        ],
        "proceso": [
            ("Diagnóstico", "Entendemos tu operación, tus cuellos de botella y lo que de verdad necesitas."),
            ("Diseño", "Definimos módulos, flujos, permisos y la configuración fiscal de tu empresa."),
            ("Implementación", "Cargamos tu información, configuramos el sistema y capacitamos a tu equipo."),
            ("Acompañamiento", "Soporte continuo y nuevas funciones a medida que tu empresa crece."),
        ],
        "preguntas_frecuentes": [
            ("¿El sistema cumple con la facturación de Honduras?", "Sí. La facturación trabaja con CAI, rangos autorizados, fecha límite de emisión e ISV, y conserva el CAI usado en cada factura aunque después se actualice."),
            ("¿Necesito instalar algo?", "No. DV Solutions ERP funciona en la nube desde el navegador, y la operación clínica y de facturación también tiene app móvil."),
            ("¿Puedo manejar varias empresas?", "Sí. Cada empresa tiene su propio enlace, datos y usuarios, y una misma persona puede tener permisos distintos en cada una."),
            ("¿Qué es Onix?", "Es el agente empresarial de DV Solutions. Le escribes en lenguaje natural para consultar facturas, cobros, clientes o productos, y puede preparar borradores que tú confirmas antes de que se guarden."),
            ("¿Se adapta a mi rubro?", "Esa es la idea. Activamos solo los módulos que usas y, si tu operación lo necesita, desarrollamos funciones a medida."),
            ("¿Puedo probarlo antes de contratar?", "Sí. Ofrecemos una prueba guiada de 7 días con acompañamiento de nuestro equipo. Solicítala desde el formulario."),
        ],
        "demos": demos_catalogo,
    }


def public_home(request):
    empresa_host = _empresa_desde_host(request)
    if empresa_host:
        return empresa_login(request, slug=empresa_host.slug)

    form = SolicitudComercialPublicaForm(request.POST or None)
    request_success = request.session.pop("public_request_success", None)
    if request.method == "POST":
        if form.is_valid():
            try:
                solicitud = form.save()
            except OperationalError as exc:
                if "core_solicitudcomercial" in str(exc):
                    logger.exception("La tabla de solicitudes comerciales no existe en la base local.")
                    messages.error(
                        request,
                        "La bandeja comercial aun no esta creada en tu base local. Ejecuta 'python manage.py migrate' y vuelve a intentarlo.",
                    )
                else:
                    logger.exception("No se pudo guardar la solicitud comercial.")
                    messages.error(
                        request,
                        "No pudimos registrar la solicitud por un problema interno. Revisa la base local o vuelve a intentarlo en un momento.",
                    )
            else:
                email_status = _notify_new_commercial_request(solicitud)
                whatsapp_message = (
                    f"Hola DV Solutions, ya envie una solicitud desde la web. "
                    f"Mi nombre es {solicitud.nombre_contacto} y mi empresa es {solicitud.empresa_interesada or 'sin empresa registrada'}."
                )
                request.session["public_request_success"] = {
                    "nombre": solicitud.nombre_contacto,
                    "solicita_prueba": solicitud.solicita_prueba,
                    "email_status": email_status,
                    "whatsapp_url": _build_whatsapp_link(whatsapp_message),
                }
                logger.info("Nueva solicitud comercial registrada: %s", solicitud.id)
                return redirect(f"{reverse('public_home')}#contacto")
        messages.error(request, "Revisa los datos del formulario para poder registrar tu solicitud correctamente.")

    return render(
        request,
        "core/public_home.html",
        {
            **_public_site_context(form=form),
            "request_success": request_success,
        },
    )


def public_robots_txt(request):
    base_url = getattr(settings, "PUBLIC_BASE_URL", "https://dvsolutionshn.com")
    lineas = [
        "User-agent: *",
        "Allow: /$",
        "Allow: /demo/",
        "Allow: /politica-de-privacidad/",
        "Allow: /static/",
        "Disallow: /",
        "",
        f"Sitemap: {base_url}/sitemap.xml",
        "",
    ]
    return HttpResponse("\n".join(lineas), content_type="text/plain; charset=utf-8")


def public_sitemap_xml(request):
    base_url = getattr(settings, "PUBLIC_BASE_URL", "https://dvsolutionshn.com")
    rutas = [reverse("public_home"), reverse("politica_privacidad")]
    rutas += [reverse("public_demo_detail", args=[slug]) for slug in _public_demo_catalog()]
    urls = "".join(f"<url><loc>{base_url}{ruta}</loc></url>" for ruta in rutas)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}</urlset>"
    )
    return HttpResponse(xml, content_type="application/xml; charset=utf-8")


def public_favicon(request):
    return redirect(static("core/img/web/favicon.ico"), permanent=True)


def public_access(request):
    empresa_host = _empresa_desde_host(request)
    if empresa_host:
        return empresa_login(request, slug=empresa_host.slug)

    destino_slug = (request.POST.get("slug") or "").strip().strip("/")
    if request.method == "POST" and destino_slug:
        empresa = Empresa.objects.filter(slug=destino_slug, activa=True).first()
        if empresa:
            return redirect("empresa_login", slug=empresa.slug)
        messages.error(request, "No encontramos una empresa activa con ese enlace. Verifica el slug o solicitanos ayuda desde el formulario comercial.")

    return render(request, "core/public_access.html", {
        "erp_login_url": "/acceso/",
    })


def public_demo_detail(request, demo_slug):
    empresa_host = _empresa_desde_host(request)
    if empresa_host:
        return empresa_login(request, slug=empresa_host.slug)

    demo = _public_demo_catalog().get(demo_slug)
    if not demo:
        raise Http404("No se encontro la demo solicitada.")

    return render(request, "core/public_demo.html", {
        **_public_site_context(),
        "demo": demo,
    })


def dashboard(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)

    if not request.user.is_authenticated:
        return _redirect_login_empresa(request, empresa)

    if not request.user.puede_acceder_empresa(empresa):
        return _redirect_login_empresa(request, empresa)

    if not request.user.is_superuser and not empresa.licencia_operativa:
        messages.error(request, "La licencia comercial de esta empresa no se encuentra operativa. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
        logout(request)
        return _redirect_login_empresa(request, empresa)

    modulos_activos = empresa.modulos_habilitados()
    if interfaz_clinica_activa(empresa):
        try:
            adicionales = empresa.configuracion_avanzada.modulos_adicionales_visibles_clinica.values_list(
                "codigo", flat=True
            )
        except ConfiguracionAvanzadaEmpresa.DoesNotExist:
            adicionales = []
        modulos_activos = modulos_activos.filter(
            codigo__in={"clinica_medica", "gastos_adicionales", "agenda_citas", "facturacion", "punto_venta", *adicionales}
        )

    if empresa.slug == "demo_1":
        from .demo_dashboard import dashboard_context

        return render(request, "core/dashboard_demo.html", {
            "empresa": empresa,
            **dashboard_context(request, empresa, modulos_activos),
        })

    from crm.mobile_modules import destino_inicio_instalado_app

    return render(request, 'core/dashboard_premium.html', {
        'empresa': empresa,
        'modulos': modulos_activos,
        'clinical_installed_app_url': destino_inicio_instalado_app(request, empresa),
    })


def empresa_respaldo(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)

    if not request.user.is_authenticated:
        return _redirect_login_empresa(request, empresa)
    if not request.user.is_superuser and not request.user.puede_acceder_empresa(empresa):
        return _redirect_login_empresa(request, empresa)
    if not request.user.is_superuser and not request.user.es_administrador_empresa:
        messages.error(request, "Solo el administrador de la empresa puede descargar respaldos.")
        return _redirect_dashboard_empresa(request, empresa)
    if not request.user.is_superuser and not empresa.licencia_operativa:
        messages.error(
            request,
            "La licencia comercial no se encuentra operativa. Contactate con el administrador de DV Solutions.",
        )
        return _redirect_dashboard_empresa(request, empresa)

    if request.method == "POST":
        if _backup_token_attempts(empresa, request) >= BACKUP_TOKEN_MAX_ATTEMPTS:
            messages.error(
                request,
                "Se alcanzó el limite de intentos. Espera 15 minutos antes de probar otro codigo.",
            )
            return redirect("empresa_respaldo", slug=empresa.slug)

        token_raw = (request.POST.get("token_respaldo") or "").strip()
        token_hash = hash_token_respaldo(token_raw)

        try:
            with transaction.atomic():
                autorizacion = (
                    TokenRespaldoEmpresa.objects.select_for_update()
                    .filter(
                        empresa=empresa,
                        token_hash=token_hash,
                        revocado=False,
                        fecha_uso__isnull=True,
                        fecha_expiracion__gt=timezone.now(),
                    )
                    .first()
                )
                if not autorizacion:
                    _register_backup_token_failure(empresa, request)
                    messages.error(
                        request,
                        "El codigo no es valido, ya fue utilizado o ha vencido.",
                    )
                    return redirect("empresa_respaldo", slug=empresa.slug)

                registro = RespaldoEmpresa.objects.create(
                    empresa=empresa,
                    generado_por=request.user,
                    estado="generando",
                )
                try:
                    resultado = generar_respaldo_empresa(empresa)
                except Exception as exc:
                    logger.exception("No se pudo generar el respaldo autorizado de la empresa %s", empresa.pk)
                    registro.estado = "fallido"
                    registro.detalle_error = str(exc)[:4000]
                    registro.fecha_finalizacion = timezone.now()
                    registro.save(update_fields=["estado", "detalle_error", "fecha_finalizacion"])
                    messages.error(
                        request,
                        "No se pudo preparar el respaldo. El codigo sigue disponible para volver a intentarlo.",
                    )
                    return redirect("empresa_respaldo", slug=empresa.slug)

                registro.estado = "exitoso"
                registro.nombre_archivo = resultado["nombre"]
                registro.registros_incluidos = resultado["registros"]
                registro.archivos_incluidos = resultado["archivos"]
                registro.tamano_bytes = resultado["tamano_bytes"]
                registro.sha256 = resultado["sha256"]
                registro.fecha_finalizacion = timezone.now()
                registro.save(
                    update_fields=[
                        "estado",
                        "nombre_archivo",
                        "registros_incluidos",
                        "archivos_incluidos",
                        "tamano_bytes",
                        "sha256",
                        "fecha_finalizacion",
                    ]
                )

                autorizacion.fecha_uso = timezone.now()
                autorizacion.usado_por = request.user
                autorizacion.save(update_fields=["fecha_uso", "usado_por"])
                _clear_backup_token_failures(empresa, request)
        except Exception:
            logger.exception("Fallo inesperado al validar el token de respaldo de la empresa %s", empresa.pk)
            messages.error(request, "No fue posible validar el codigo en este momento.")
            return redirect("empresa_respaldo", slug=empresa.slug)

        response = FileResponse(
            resultado["archivo"],
            as_attachment=True,
            filename=resultado["nombre"],
            content_type="application/zip",
        )
        response["X-DVSolutions-Backup-SHA256"] = resultado["sha256"]
        return response

    return render(
        request,
        "core/empresa_respaldo.html",
        {
            "empresa": empresa,
            "respaldos_empresa": empresa.respaldos.filter(estado="exitoso").select_related("generado_por")[:10],
        },
    )


@login_required
@require_POST
def asistente_consulta(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)

    if not request.user.is_superuser and not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"error": "No autorizado para consultar esta empresa."}, status=403)

    from .onix_access import onix_disponible_para_empresa

    if not onix_disponible_para_empresa(empresa):
        return JsonResponse(
            {"error": "Onix esta disponible solamente para las empresas piloto autorizadas."},
            status=403,
        )

    pregunta = (request.POST.get("pregunta") or "").strip()
    pagina = (request.POST.get("pagina") or "").strip()

    if not pregunta:
        return JsonResponse(
            {
                "error": "Escribe una consulta para que el asistente pueda ayudarte.",
            },
            status=400,
        )

    return JsonResponse(
        responder_consulta(
            pregunta,
            pagina,
            empresa=empresa,
            usuario=request.user,
        )
    )


@login_required
@require_GET
def asistente_historial(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)

    if not request.user.is_superuser and not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"error": "No autorizado para consultar esta empresa."}, status=403)

    from .onix_access import onix_disponible_para_empresa

    if not onix_disponible_para_empresa(empresa):
        return JsonResponse(
            {"error": "Onix esta disponible solamente para las empresas piloto autorizadas."},
            status=403,
        )

    mensajes_usuario = MensajeOnix.objects.filter(
        conversacion__empresa=empresa,
        conversacion__usuario=request.user,
    )
    zona_horaria = timezone.get_current_timezone()
    dias_query = list(
        mensajes_usuario.annotate(dia=TruncDate("fecha", tzinfo=zona_horaria))
        .values("dia")
        .annotate(cantidad=Count("id"))
        .order_by("-dia")[:60]
    )
    dias = [
        {
            "date": item["dia"].isoformat(),
            "label": item["dia"].strftime("%d/%m/%Y"),
            "count": item["cantidad"],
        }
        for item in dias_query
        if item["dia"]
    ]

    fecha_solicitada = parse_date((request.GET.get("fecha") or "").strip())
    if request.GET.get("fecha") and not fecha_solicitada:
        return JsonResponse({"error": "La fecha del historial no es valida."}, status=400)
    if not fecha_solicitada and dias_query:
        fecha_solicitada = dias_query[0]["dia"]

    mensajes = []
    hay_mas = False
    if fecha_solicitada:
        consulta_dia = mensajes_usuario.filter(fecha__date=fecha_solicitada).order_by("-fecha", "-id")
        hay_mas = consulta_dia.count() > 250
        registros = list(consulta_dia[:250])
        registros.reverse()
        for mensaje in registros:
            fecha_local = timezone.localtime(mensaje.fecha)
            metadatos = mensaje.metadatos or {}
            uso = None
            if mensaje.rol == MensajeOnix.ROL_ASISTENTE and metadatos.get("tokens"):
                uso = {
                    "model": metadatos.get("modelo") or "",
                    "tokens": metadatos.get("tokens") or 0,
                    "estimated_cost_usd": metadatos.get("costo_estimado_usd") or "0",
                    "tool_calls": metadatos.get("llamadas_herramientas") or 0,
                    "tools": metadatos.get("herramientas") or [],
                }
            mensajes.append(
                {
                    "id": mensaje.id,
                    "role": mensaje.rol,
                    "content": mensaje.contenido,
                    "time": fecha_local.strftime("%I:%M %p").lower(),
                    "page": mensaje.pagina,
                    "usage": uso,
                }
            )

    return JsonResponse(
        {
            "days": dias,
            "selected_date": fecha_solicitada.isoformat() if fecha_solicitada else "",
            "messages": mensajes,
            "has_more": hay_mas,
        }
    )


@login_required
@require_POST
def asistente_accion(request, slug, accion_id):
    empresa = _resolver_empresa_request(request, slug)

    if not request.user.is_superuser and not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"error": "No autorizado para operar en esta empresa."}, status=403)

    from .onix_access import onix_disponible_para_empresa

    if not onix_disponible_para_empresa(empresa):
        return JsonResponse(
            {"error": "Onix esta disponible solamente para las empresas piloto autorizadas."},
            status=403,
        )

    decision = (request.POST.get("decision") or "").strip().lower()
    if decision not in {"confirmar", "cancelar"}:
        return JsonResponse({"error": "Selecciona confirmar o descartar la accion."}, status=400)

    from .onix_actions import cancelar_accion, ejecutar_accion

    try:
        if decision == "confirmar":
            accion = ejecutar_accion(
                accion_id=accion_id,
                empresa=empresa,
                usuario=request.user,
            )
            if accion.get("status") == "expirada":
                return JsonResponse(
                    {
                        "error": accion.get("error") or "La vista previa vencio.",
                        "action": accion,
                    },
                    status=400,
                )
            tipo_accion = (accion or {}).get("type")
            mensajes_confirmacion = {
                "crear_cliente": "Cliente creado correctamente.",
                "crear_producto": "Producto o servicio creado correctamente.",
                "crear_borrador_factura": "Factura creada correctamente como borrador.",
                "emitir_factura": "Factura validada y emitida correctamente; el PDF fiscal esta disponible.",
            }
            mensaje = mensajes_confirmacion.get(tipo_accion, "Accion completada correctamente.")
        else:
            accion = cancelar_accion(
                accion_id=accion_id,
                empresa=empresa,
                usuario=request.user,
            )
            mensaje = "La accion fue descartada; no se guardo ningun cambio."
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)

    return JsonResponse({"message": mensaje, "action": accion})

from core.models import Modulo


#def modulo_view(request, slug, codigo):
  #  empresa = get_object_or_404(Empresa, slug=slug, activa=True)

  #  if not request.user.is_authenticated:
        #return redirect('empresa_login', slug=slug)

   # if request.user.empresa != empresa:
       # return redirect('empresa_login', slug=slug)

   # modulo = get_object_or_404(Modulo, codigo=codigo)

   # return render(request, 'core/modulo_base.html', {
        #'empresa': empresa,
       # 'modulo': modulo
  #  })
def cerrar_sesion(request, slug=None):
    empresa = _resolver_empresa_request(request, slug)
    logout(request)
    return _redirect_login_empresa(request, empresa)


def _superadmin_base_context():
    return {
        "superadmin_dashboard_url": "/control/",
        "superadmin_empresas_url": "/control/empresas/",
        "superadmin_usuarios_url": "/control/usuarios/",
        "superadmin_planes_url": "/control/planes/",
        "superadmin_roles_url": "/control/roles/",
        "superadmin_modulos_url": "/control/modulos/",
        "superadmin_licencias_url": "/control/licencias/",
        "superadmin_solicitudes_url": "/control/solicitudes/",
        "superadmin_respaldos_url": "/control/respaldos/",
        "superadmin_auditoria_url": "/control/auditoria/",
        "enable_django_admin": settings.ENABLE_DJANGO_ADMIN,
        "django_admin_url": f"/{settings.DJANGO_ADMIN_PATH.strip('/')}/" if settings.ENABLE_DJANGO_ADMIN else None,
    }


def _aplicar_filtros_auditoria(queryset, request):
    q = (request.GET.get("q") or "").strip()
    accion = (request.GET.get("accion") or "").strip()
    modulo = (request.GET.get("modulo") or "").strip()
    usuario_id = (request.GET.get("usuario") or "").strip()
    desde = parse_date((request.GET.get("desde") or "").strip())
    hasta = parse_date((request.GET.get("hasta") or "").strip())
    if q:
        queryset = queryset.filter(
            Q(objeto_representacion__icontains=q)
            | Q(objeto_id__icontains=q)
            | Q(modelo__icontains=q)
            | Q(motivo__icontains=q)
            | Q(usuario__username__icontains=q)
            | Q(usuario__email__icontains=q)
        )
    if accion:
        queryset = queryset.filter(accion=accion)
    if modulo:
        queryset = queryset.filter(modulo=modulo)
    if usuario_id.isdigit():
        queryset = queryset.filter(usuario_id=int(usuario_id))
    if desde:
        queryset = queryset.filter(fecha__date__gte=desde)
    if hasta:
        queryset = queryset.filter(fecha__date__lte=hasta)
    return queryset


def _contexto_filtros_auditoria(queryset_base, request):
    return {
        "acciones": RegistroAuditoria.ACCION_CHOICES,
        "modulos": queryset_base.order_by("modulo").values_list("modulo", flat=True).distinct(),
        "usuarios_auditoria": Usuario.objects.filter(
            id__in=queryset_base.exclude(usuario_id=None).values_list("usuario_id", flat=True)
        ).order_by("username"),
        "filtros": {
            "q": (request.GET.get("q") or "").strip(),
            "accion": (request.GET.get("accion") or "").strip(),
            "modulo": (request.GET.get("modulo") or "").strip(),
            "usuario": (request.GET.get("usuario") or "").strip(),
            "desde": (request.GET.get("desde") or "").strip(),
            "hasta": (request.GET.get("hasta") or "").strip(),
        },
    }


@login_required
def usuarios_clinicos(request, slug):
    empresa = _resolver_empresa_request(request, slug)
    from .mobile_users import autorizar_usuarios_app, es_usuarios_app, render_usuarios_app, validar_usuarios_app

    modo_app = es_usuarios_app(request, empresa)
    if modo_app:
        autorizar_usuarios_app(request, empresa)
        validar_usuarios_app(empresa)
    if not _puede_administrar_usuarios_clinicos(request.user, empresa):
        return JsonResponse({"error": "No tiene permiso para administrar usuarios de esta empresa."}, status=403)

    usuarios = (
        _usuarios_operativos_de_empresa(empresa)
        .select_related("rol_sistema")
        .prefetch_related("permisos_por_empresa__rol_sistema")
        .order_by("first_name", "last_name", "username")
    )
    filas = []
    for usuario in usuarios:
        rol = usuario.rol_para_empresa(empresa)
        catalogo = PERMISOS_ROL_CLINICO if rol and rol.usa_permisos_clinicos_granulares else PERMISOS_ROL_CLINICO_LEGADO
        filas.append({
            "usuario": usuario,
            "rol": rol,
            "permisos": _permisos_visibles_rol(rol),
            "total_permisos": sum(
                1
                for _, permisos in catalogo
                for campo, _ in permisos
                if rol and getattr(rol, campo, False)
            ),
        })

    if modo_app:
        return render_usuarios_app(request, empresa, filas)
    return render(request, "core/usuarios_clinicos.html", {
        "empresa": empresa,
        "filas": filas,
        "total_usuarios": len(filas),
    })


@login_required
def usuario_clinico_permisos(request, slug, usuario_id):
    empresa = _resolver_empresa_request(request, slug)
    from .mobile_users import autorizar_usuarios_app, es_usuarios_app, render_usuario_permisos_app, respuesta_usuarios_app, url_usuarios_app, validar_usuarios_app

    modo_app = es_usuarios_app(request, empresa)
    if modo_app:
        autorizar_usuarios_app(request, empresa, usuario_id)
    if not _puede_administrar_usuarios_clinicos(request.user, empresa):
        return JsonResponse({"error": "No tiene permiso para administrar usuarios de esta empresa."}, status=403)

    # El filtro empresarial también protege GET y POST. No se acepta un ID de
    # usuario que pertenezca a otra empresa aunque se manipule la URL/formulario.
    usuario = get_object_or_404(_usuarios_operativos_de_empresa(empresa), pk=usuario_id)
    if modo_app:
        validar_usuarios_app(empresa, usuario_id)
    rol_actual = usuario.rol_para_empresa(empresa)
    roles = RolSistema.objects.filter(es_rol_clinico=True).order_by("nombre")

    if request.method == "POST":
        rol_id = (request.POST.get("rol_sistema") or "").strip()
        rol = get_object_or_404(roles, pk=rol_id) if rol_id else None
        UsuarioEmpresaPermiso.objects.update_or_create(
            usuario=usuario,
            empresa=empresa,
            defaults={"rol_sistema": rol, "activo": True, "permisos_personalizados": None},
        )
        nombre_usuario = usuario.get_full_name().strip() or usuario.username
        messages.success(
            request,
            f"Se asignó {rol.nombre if rol else 'Sin rol'} a {nombre_usuario} únicamente en {empresa.nombre}.",
        )
        if modo_app:
            return respuesta_usuarios_app(redirect(url_usuarios_app("usuarios_clinicos", empresa)))
        return redirect("usuarios_clinicos", slug=empresa.slug)

    if modo_app:
        return render_usuario_permisos_app(request, empresa, {
            "empresa": empresa, "usuario_gestionado": usuario, "rol_actual": rol_actual, "roles": roles,
        })
    from .clinical_role_details import contexto_detalles_roles

    return render(request, "core/usuario_clinico_permisos.html", {
        "empresa": empresa,
        "usuario_gestionado": usuario,
        "rol_actual": rol_actual,
        "roles": roles,
        **contexto_detalles_roles(empresa, roles, rol_actual, usuario),
    })


@login_required
def usuario_clinico_permisos_editar_app(request, slug, usuario_id):
    from .mobile_user_permissions import gestionar_permisos_usuario_app

    empresa = _resolver_empresa_request(request, slug)
    return gestionar_permisos_usuario_app(request, empresa, usuario_id)


@login_required
def roles_clinicos(request, slug):
    empresa = _resolver_empresa_request(request, slug)
    from .mobile_users import autorizar_usuarios_app, es_usuarios_app, render_roles_app

    modo_app = es_usuarios_app(request, empresa)
    if modo_app:
        autorizar_usuarios_app(request, empresa)
    if not _puede_administrar_usuarios_clinicos(request.user, empresa):
        return JsonResponse({"error": "No tiene permiso para administrar roles de esta empresa."}, status=403)
    roles = RolSistema.objects.filter(es_rol_clinico=True).order_by("nombre")
    if modo_app:
        return render_roles_app(request, empresa, roles)
    from .clinical_role_details import contexto_detalles_roles

    detalles = contexto_detalles_roles(empresa, roles)
    contexto = {"empresa": empresa, "roles": roles, **detalles}
    if detalles["clinical_role_help_enabled"]:
        contexto["clinical_role_items"] = [
            {"rol": rol, "detalle": detalles["clinical_role_details"][str(rol.pk)]} for rol in roles
        ]
    return render(request, "core/roles_clinicos.html", contexto)


@login_required
def rol_clinico_editar(request, slug, rol_id=None):
    empresa = _resolver_empresa_request(request, slug)
    from .mobile_users import es_usuarios_app

    if es_usuarios_app(request, empresa):
        raise PermissionDenied("Los roles compartidos sólo pueden consultarse en esta adaptación móvil.")
    if not _puede_administrar_usuarios_clinicos(request.user, empresa):
        return JsonResponse({"error": "No tiene permiso para administrar roles de esta empresa."}, status=403)
    rol = get_object_or_404(RolSistema, pk=rol_id, es_rol_clinico=True) if rol_id else None
    if request.method == "POST":
        nombre = (request.POST.get("nombre") or "").strip()
        if not nombre:
            messages.error(request, "El nombre del rol es obligatorio.")
        else:
            codigo_base = slugify(nombre) or "rol-clinico"
            codigo = rol.codigo if rol else f"clinico-{codigo_base}"
            if not rol:
                original = codigo
                consecutivo = 2
                while RolSistema.objects.filter(codigo=codigo).exists():
                    codigo = f"{original}-{consecutivo}"
                    consecutivo += 1
            valores = {campo: request.POST.get(campo) == "1" for campo in TODOS_LOS_PERMISOS_CLINICOS}
            defaults = {
                "nombre": nombre[:120],
                "descripcion": (request.POST.get("descripcion") or "").strip(),
                "activo": request.POST.get("activo") == "1",
                "es_rol_clinico": True,
                "usa_permisos_clinicos_granulares": True,
                "usa_permisos_clinicos_v2": True,
                "usa_permisos_acciones_v3": True,
                **valores,
                **{campo: False for campo in PERMISOS_CLINICOS_LEGADOS},
            }
            if rol:
                for campo, valor in defaults.items():
                    setattr(rol, campo, valor)
                rol._audit_empresa_id = empresa.pk
                rol.save()
            else:
                rol = RolSistema(codigo=codigo, **defaults)
                rol._audit_empresa_id = empresa.pk
                rol.save()
            messages.success(request, f"El rol {rol.nombre} fue guardado.")
            return redirect("roles_clinicos", slug=empresa.slug)
    grupos = [
        {
            "nombre": nombre,
            "permisos": [
                {"campo": campo, "etiqueta": etiqueta, "activo": bool(rol and getattr(rol, campo, False))}
                for campo, etiqueta in permisos
            ],
        }
        for nombre, permisos in PERMISOS_CLINICOS
    ]
    return render(request, "core/rol_clinico_form.html", {"empresa": empresa, "rol": rol, "grupos": grupos})


@login_required
@require_POST
def rol_clinico_duplicar(request, slug, rol_id):
    empresa = _resolver_empresa_request(request, slug)
    if not _puede_administrar_usuarios_clinicos(request.user, empresa):
        return JsonResponse({"error": "No tiene permiso para administrar roles de esta empresa."}, status=403)
    origen = get_object_or_404(RolSistema, pk=rol_id, es_rol_clinico=True)
    nombre_base = f"Copia de {origen.nombre}"[:120]
    nombre = nombre_base
    consecutivo = 2
    while RolSistema.objects.filter(nombre=nombre, es_rol_clinico=True).exists():
        sufijo = f" ({consecutivo})"
        nombre = f"{nombre_base[:120 - len(sufijo)]}{sufijo}"
        consecutivo += 1
    codigo_base = f"clinico-{slugify(nombre)}"[:50] or "clinico-copia"
    codigo = codigo_base
    consecutivo = 2
    while RolSistema.objects.filter(codigo=codigo).exists():
        sufijo = f"-{consecutivo}"
        codigo = f"{codigo_base[:50 - len(sufijo)]}{sufijo}"
        consecutivo += 1
    copia = RolSistema(
        nombre=nombre,
        codigo=codigo,
        descripcion=origen.descripcion,
        activo=False,
        es_rol_clinico=True,
        usa_permisos_clinicos_granulares=True,
        usa_permisos_clinicos_v2=True,
        usa_permisos_acciones_v3=True,
    )
    for campo in TODOS_LOS_PERMISOS_CLINICOS:
        setattr(copia, campo, bool(getattr(origen, campo, False)))
    copia._audit_empresa_id = empresa.pk
    copia.save()
    messages.success(request, f"Se duplicó {origen.nombre}. La copia quedó inactiva para que pueda revisarla.")
    return redirect("rol_clinico_editar", slug=empresa.slug, rol_id=copia.pk)


@login_required
def auditoria_empresa(request, slug):
    from .mobile_audit import autorizar_auditoria_app, base_auditoria_app, es_auditoria_app, render_auditoria_app

    empresa = _resolver_empresa_request(request, slug)
    modo_app = es_auditoria_app(request)
    fechas_app = autorizar_auditoria_app(request, empresa) if modo_app else None
    if not request.user.is_superuser and (
        not request.user.puede_acceder_empresa(empresa) or not request.user.es_administrador_empresa
    ):
        return JsonResponse({"error": "Solo el administrador de la empresa puede consultar la bitacora."}, status=403)
    base = RegistroAuditoria.objects.filter(empresa=empresa).select_related("usuario")
    if modo_app:
        base = base_auditoria_app(base, empresa)
    registros = _aplicar_filtros_auditoria(base, request)
    page = Paginator(registros, 50).get_page(request.GET.get("page"))
    context = {
        "empresa": empresa,
        "registros": page,
        "total_registros": registros.count(),
        **_contexto_filtros_auditoria(base, request),
    }
    if modo_app:
        return render_auditoria_app(request, empresa, context, fechas_app)
    return render(request, "core/auditoria_empresa.html", context)


@login_required
def auditoria_objeto(request, slug, app_label, modelo, objeto_id):
    empresa = _resolver_empresa_request(request, slug)
    if not request.user.is_superuser and (
        not request.user.puede_acceder_empresa(empresa) or not request.user.es_administrador_empresa
    ):
        return JsonResponse({"error": "No autorizado."}, status=403)
    registros = RegistroAuditoria.objects.filter(
        empresa=empresa,
        app_label=app_label,
        modelo=modelo,
        objeto_id=str(objeto_id),
    ).select_related("usuario")
    return render(request, "core/auditoria_objeto.html", {
        "empresa": empresa,
        "registros": registros,
        "objeto_titulo": registros.first().objeto_representacion if registros.exists() else f"{modelo} #{objeto_id}",
    })


@login_required(login_url="/control/login/")
def superadmin_auditoria(request):
    if not request.user.is_superuser:
        return redirect("superadmin_login")
    base = RegistroAuditoria.objects.select_related("empresa", "usuario")
    empresa_id = (request.GET.get("empresa") or "").strip()
    if empresa_id.isdigit():
        base_filtrada = base.filter(empresa_id=int(empresa_id))
    else:
        base_filtrada = base
    registros = _aplicar_filtros_auditoria(base_filtrada, request)
    page = Paginator(registros, 75).get_page(request.GET.get("page"))
    context = {
        **_superadmin_base_context(),
        "registros": page,
        "total_registros": registros.count(),
        "empresas": Empresa.objects.order_by("nombre"),
        "empresa_seleccionada": empresa_id,
        **_contexto_filtros_auditoria(base_filtrada, request),
    }
    return render(request, "core/superadmin_auditoria.html", context)


def _enriquecer_empresa(empresa):
    empresa.modulos_habilitados_lista = list(empresa.modulos_habilitados())
    empresa.modulos_habilitados_preview = empresa.modulos_habilitados_lista[:4]
    empresa.modulos_habilitados_total = len(empresa.modulos_habilitados_lista)
    empresa.usuarios_relacionados = list(
        Usuario.objects.filter(Q(empresa=empresa) | Q(empresas_acceso=empresa))
        .select_related("rol_sistema")
        .distinct()
        .order_by("username")
    )
    empresa.usuarios_preview = empresa.usuarios_relacionados[:4]
    empresa.usuarios_total = len(empresa.usuarios_relacionados)
    empresa.pagos_licencia_recientes = list(empresa.pagos_licencia.select_related("plan_comercial")[:5])
    empresa.pagos_licencia_total = empresa.pagos_licencia.count()
    empresa.estado_licencia_resuelto = empresa.estado_licencia_actual
    empresa.licencia_operativa_flag = empresa.licencia_operativa
    if empresa.fecha_vencimiento_plan:
        empresa.dias_restantes_plan = (empresa.fecha_vencimiento_plan - timezone.localdate()).days
    else:
        empresa.dias_restantes_plan = None
    return empresa


def _matriz_modulos_empresa(empresa):
    modulos_catalogo = list(Modulo.objects.filter(es_comercial=True).order_by("nombre"))
    modulos_plan_ids = set()
    if empresa.plan_comercial_id:
        modulos_plan_ids = set(
            PlanModulo.objects.filter(plan=empresa.plan_comercial, activo=True).values_list("modulo_id", flat=True)
        )
    modulos_manual_ids = set(
        EmpresaModulo.objects.filter(empresa=empresa, activo=True).values_list("modulo_id", flat=True)
    )

    resultado = []
    for modulo in modulos_catalogo:
        incluido_plan = modulo.id in modulos_plan_ids
        activo_manual = modulo.id in modulos_manual_ids
        activo_total = incluido_plan or activo_manual
        if incluido_plan and activo_manual:
            origen = "Incluido en plan y ajuste manual"
        elif incluido_plan:
            origen = "Incluido en el plan"
        elif activo_manual:
            origen = "Activado manualmente"
        else:
            origen = "No contratado"
        resultado.append({
            "modulo": modulo,
            "incluido_plan": incluido_plan,
            "activo_manual": activo_manual,
            "activo_total": activo_total,
            "origen": origen,
        })
    return resultado


def superadmin_required(view_func):
    @wraps(view_func)
    @login_required(login_url="/control/login/")
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_superuser:
            messages.error(request, "Este panel privado es exclusivo para superadministradores.")
            return redirect("superadmin_login")
        return view_func(request, *args, **kwargs)

    return _wrapped_view


@never_cache
def superadmin_login(request):
    _flash_session_expired_message(request)
    if request.user.is_authenticated and request.user.is_superuser:
        return redirect("superadmin_dashboard")

    form = SuperAdminLoginForm(request=request, data=request.POST or None)
    if request.method == "POST":
        bloqueo_restante = _login_block_seconds("superadmin", request)
        if bloqueo_restante > 0:
            messages.error(
                request,
                f"Por seguridad bloqueamos temporalmente el acceso maestro. Intenta nuevamente en {_minutes_remaining(bloqueo_restante)} minuto(s).",
            )
        elif form.is_valid():
            _clear_login_failures("superadmin", request)
            login(request, form.get_user())
            return redirect("superadmin_dashboard")
        else:
            bloqueo_restante = _register_login_failure("superadmin", request)
            if bloqueo_restante > 0:
                messages.error(
                    request,
                    f"Por seguridad bloqueamos temporalmente el acceso maestro. Intenta nuevamente en {_minutes_remaining(bloqueo_restante)} minuto(s).",
                )

    return render(request, "core/superadmin_login.html", {"form": form})


def superadmin_logout(request):
    logout(request)
    return redirect("superadmin_login")


@superadmin_required
def superadmin_dashboard(request):
    todas_empresas = list(
        Empresa.objects.annotate(
            usuarios_count=Count("usuario", distinct=True),
            modulos_activos_count=Count("empresamodulo", filter=Q(empresamodulo__activo=True), distinct=True),
        ).order_by("-fecha_creacion")
    )
    todas_empresas = [_enriquecer_empresa(empresa) for empresa in todas_empresas]
    empresas = todas_empresas[:6]
    context = {
        **_superadmin_base_context(),
        "total_empresas": len(todas_empresas),
        "total_empresas_activas": Empresa.objects.filter(activa=True).count(),
        "total_empresas_inactivas": Empresa.objects.filter(activa=False).count(),
        "total_usuarios": Usuario.objects.count(),
        "total_admin_empresa": Usuario.objects.filter(es_administrador_empresa=True).count(),
        "total_modulos_activos": EmpresaModulo.objects.filter(activo=True).count(),
        "total_planes": PlanComercial.objects.filter(activo=True).count(),
        "total_roles": RolSistema.objects.filter(activo=True).count(),
        "total_licencias_operativas": sum(1 for empresa in todas_empresas if empresa.licencia_operativa_flag),
        "total_licencias_vencidas": Empresa.objects.filter(fecha_vencimiento_plan__lt=timezone.localdate()).count(),
        "total_licencias_prueba": Empresa.objects.filter(estado_licencia="prueba").count(),
        "total_solicitudes_comerciales": SolicitudComercial.objects.count(),
        "total_solicitudes_prueba": SolicitudComercial.objects.filter(solicita_prueba=True).count(),
        "solicitudes_recientes": SolicitudComercial.objects.all()[:5],
        "empresas_recientes": empresas,
    }
    return render(request, "core/superadmin_dashboard.html", context)


@superadmin_required
def superadmin_empresas(request):
    empresas = Empresa.objects.annotate(
        usuarios_count=Count("usuario", distinct=True),
        modulos_activos_count=Count("empresamodulo", filter=Q(empresamodulo__activo=True), distinct=True),
    ).order_by("nombre")
    empresas = [_enriquecer_empresa(empresa) for empresa in empresas]
    context = {
        **_superadmin_base_context(),
        "empresas": empresas,
        "resumen": {
            "total": len(empresas),
            "activas": sum(1 for empresa in empresas if empresa.activa),
            "inactivas": sum(1 for empresa in empresas if not empresa.activa),
            "modulos": EmpresaModulo.objects.filter(activo=True).count(),
            "prueba": sum(1 for empresa in empresas if empresa.estado_licencia_resuelto == "prueba"),
            "vencidas": sum(1 for empresa in empresas if empresa.estado_licencia_resuelto == "vencida"),
        },
    }
    return render(request, "core/superadmin_empresas.html", context)


@superadmin_required
def superadmin_empresa_detail(request, empresa_id):
    empresa = _enriquecer_empresa(get_object_or_404(Empresa, id=empresa_id))
    matriz_modulos = _matriz_modulos_empresa(empresa)
    context = {
        **_superadmin_base_context(),
        "empresa_obj": empresa,
        "usuarios_empresa": empresa.usuarios_relacionados,
        "modulos_empresa": empresa.modulos_habilitados_lista,
        "matriz_modulos": matriz_modulos,
        "pagos_licencia": empresa.pagos_licencia.select_related("plan_comercial"),
        "respaldos_empresa": empresa.respaldos.select_related("generado_por")[:8],
        "tokens_respaldo": empresa.tokens_respaldo.select_related("creado_por", "usado_por")[:8],
    }
    return render(request, "core/superadmin_empresa_detalle.html", context)


@superadmin_required
def superadmin_respaldos(request):
    empresas = Empresa.objects.order_by("nombre")
    respaldos = RespaldoEmpresa.objects.select_related("empresa", "generado_por")[:100]
    context = {
        **_superadmin_base_context(),
        "empresas": empresas,
        "respaldos": respaldos,
        "tokens_respaldo": TokenRespaldoEmpresa.objects.select_related(
            "empresa", "creado_por", "usado_por"
        )[:100],
        "resumen": {
            "total": RespaldoEmpresa.objects.count(),
            "exitosos": RespaldoEmpresa.objects.filter(estado="exitoso").count(),
            "fallidos": RespaldoEmpresa.objects.filter(estado="fallido").count(),
            "empresas_respaldadas": RespaldoEmpresa.objects.filter(estado="exitoso")
            .values("empresa_id")
            .distinct()
            .count(),
        },
    }
    return render(request, "core/superadmin_respaldos.html", context)


@superadmin_required
@require_POST
def superadmin_empresa_generar_token_respaldo(request, empresa_id):
    empresa = get_object_or_404(Empresa, id=empresa_id)
    try:
        horas_vigencia = int(request.POST.get("horas_vigencia") or 24)
    except (TypeError, ValueError):
        horas_vigencia = 24
    horas_vigencia = min(max(horas_vigencia, 1), 168)
    referencia_pago = (request.POST.get("referencia_pago") or "").strip()[:160]
    ahora = timezone.now()

    token_raw, token_hash, token_preview = generar_token_respaldo()
    with transaction.atomic():
        empresa.tokens_respaldo.filter(
            revocado=False,
            fecha_uso__isnull=True,
        ).update(revocado=True, fecha_revocacion=ahora)
        autorizacion = TokenRespaldoEmpresa.objects.create(
            empresa=empresa,
            token_hash=token_hash,
            token_preview=token_preview,
            creado_por=request.user,
            referencia_pago=referencia_pago,
            fecha_expiracion=ahora + timezone.timedelta(hours=horas_vigencia),
        )

    return render(
        request,
        "core/superadmin_respaldo_token.html",
        {
            **_superadmin_base_context(),
            "empresa_obj": empresa,
            "token_respaldo": token_raw,
            "autorizacion": autorizacion,
        },
    )


@superadmin_required
@require_POST
def superadmin_empresa_generar_respaldo(request, empresa_id):
    empresa = get_object_or_404(Empresa, id=empresa_id)
    registro = RespaldoEmpresa.objects.create(
        empresa=empresa,
        generado_por=request.user,
        estado="generando",
    )
    try:
        resultado = generar_respaldo_empresa(empresa)
    except Exception as exc:
        logger.exception("No se pudo generar el respaldo de la empresa %s", empresa.pk)
        registro.estado = "fallido"
        registro.detalle_error = str(exc)[:4000]
        registro.fecha_finalizacion = timezone.now()
        registro.save(update_fields=["estado", "detalle_error", "fecha_finalizacion"])
        messages.error(request, f"No se pudo generar el respaldo de {empresa.nombre}. Revisa el registro tecnico.")
        return redirect("superadmin_respaldos")

    registro.estado = "exitoso"
    registro.nombre_archivo = resultado["nombre"]
    registro.registros_incluidos = resultado["registros"]
    registro.archivos_incluidos = resultado["archivos"]
    registro.tamano_bytes = resultado["tamano_bytes"]
    registro.sha256 = resultado["sha256"]
    registro.fecha_finalizacion = timezone.now()
    registro.save(
        update_fields=[
            "estado",
            "nombre_archivo",
            "registros_incluidos",
            "archivos_incluidos",
            "tamano_bytes",
            "sha256",
            "fecha_finalizacion",
        ]
    )

    response = FileResponse(
        resultado["archivo"],
        as_attachment=True,
        filename=resultado["nombre"],
        content_type="application/zip",
    )
    response["X-DVSolutions-Backup-SHA256"] = resultado["sha256"]
    return response


@superadmin_required
def superadmin_empresa_create(request):
    from .mobile_company import es_empresa_app

    if es_empresa_app(request):
        raise PermissionDenied("Esta adaptación móvil sólo configura las cuatro empresas existentes.")
    form = EmpresaControlForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        empresa = form.save()
        messages.success(request, f"Empresa {empresa.nombre} creada correctamente.")
        return redirect("superadmin_empresas")

    return render(request, "core/superadmin_empresa_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": "Nueva Empresa",
    })


@superadmin_required
def superadmin_empresas_app(request):
    from .mobile_company import autorizar_empresa_app, render_empresas_app

    autorizar_empresa_app(request)
    return render_empresas_app(request)


@superadmin_required
def superadmin_empresa_edit(request, empresa_id):
    from .mobile_company import autorizar_empresa_app, es_empresa_app, identidad_empresa_app, render_empresa_form_app, validar_relaciones_empresa_app, volver_empresas_app

    modo_app = es_empresa_app(request)
    if modo_app:
        autorizar_empresa_app(request, empresa_id, EmpresaControlForm.base_fields)
    empresa = get_object_or_404(Empresa, id=empresa_id)
    if modo_app:
        validar_relaciones_empresa_app(request, empresa)
        empresa_original = identidad_empresa_app(empresa)
    argumentos_app = {"inicializar_configuracion": False} if modo_app else {}
    form = EmpresaControlForm(request.POST or None, request.FILES or None, instance=empresa, **argumentos_app)
    if request.method == "POST" and form.is_valid():
        empresa = form.save()
        messages.success(request, f"Empresa {empresa.nombre} actualizada correctamente.")
        if modo_app:
            return volver_empresas_app(request, empresa, empresa_original)
        return redirect("superadmin_empresas")

    if modo_app:
        return render_empresa_form_app(request, form, empresa_original)
    return render(request, "core/superadmin_empresa_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": f"Editar Empresa: {empresa.nombre}",
    })


@superadmin_required
def superadmin_usuarios(request):
    estado = (request.GET.get("estado") or "operativos").strip().lower()
    if estado not in {"operativos", "retirados", "todos"}:
        estado = "operativos"

    usuarios_base = Usuario.objects.select_related("empresa", "rol_sistema").prefetch_related(
        "groups",
        "empresas_acceso",
        Prefetch(
            "permisos_por_empresa",
            queryset=UsuarioEmpresaPermiso.objects.select_related("rol_sistema", "empresa"),
            to_attr="asignaciones_directorio",
        ),
        Prefetch(
            "permisos_por_empresa",
            queryset=UsuarioEmpresaPermiso.objects.filter(
                activo=True, permisos_personalizados__isnull=False,
            ).select_related("empresa"),
            to_attr="permisos_individuales_empresas",
        ),
        Prefetch(
            "tokens_acceso",
            queryset=TokenAccesoUsuario.objects.filter(
                tipo=TokenAccesoUsuario.TIPO_INVITACION
            ).order_by("-fecha_creacion", "-id"),
            to_attr="invitaciones_recientes",
        ),
    )
    if estado == "retirados":
        usuarios = usuarios_base.filter(retirado_control=True)
    elif estado == "todos":
        usuarios = usuarios_base
    else:
        usuarios = usuarios_base.filter(retirado_control=False)
    usuarios = usuarios.order_by("email", "username")

    resumen_base = Usuario.objects.all()
    context = {
        **_superadmin_base_context(),
        "usuarios": usuarios,
        "filas_usuarios": construir_filas_usuarios(usuarios),
        "empresas_filtro": Empresa.objects.order_by("nombre"),
        "estado_seleccionado": estado,
        "resumen": {
            "total": resumen_base.filter(retirado_control=False).count(),
            "superadmins": resumen_base.filter(is_superuser=True, retirado_control=False).count(),
            "admins_empresa": resumen_base.filter(es_administrador_empresa=True, retirado_control=False).count(),
            "activos": resumen_base.filter(is_active=True, retirado_control=False).count(),
            "retirados": resumen_base.filter(retirado_control=True).count(),
        },
    }
    return render(request, "core/superadmin_usuarios.html", context)


@superadmin_required
def superadmin_planes(request):
    planes = list(
        PlanComercial.objects.annotate(
            modulos_count=Count("planmodulo", filter=Q(planmodulo__activo=True), distinct=True),
            empresas_count=Count("empresas", distinct=True),
        ).prefetch_related(
            Prefetch(
                "planmodulo_set",
                queryset=PlanModulo.objects.filter(activo=True).select_related("modulo").order_by("modulo__nombre"),
                to_attr="modulos_catalogo",
            ),
        ).order_by("nombre")
    )
    context = {
        **_superadmin_base_context(),
        "planes": planes,
        "resumen_planes": {
            "total": len(planes),
            "activos": sum(1 for plan in planes if plan.activo),
            "inactivos": sum(1 for plan in planes if not plan.activo),
            "empresas": sum(plan.empresas_count for plan in planes),
        },
    }
    return render(request, "core/superadmin_planes.html", context)


@superadmin_required
def superadmin_plan_create(request):
    form = PlanComercialForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        plan = form.save()
        messages.success(request, f"Plan {plan.nombre} creado correctamente.")
        return redirect("superadmin_planes")

    return render(request, "core/superadmin_plan_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": "Nuevo Plan Comercial",
    })


@superadmin_required
def superadmin_plan_edit(request, plan_id):
    plan = get_object_or_404(PlanComercial, id=plan_id)
    form = PlanComercialForm(request.POST or None, instance=plan)
    if request.method == "POST" and form.is_valid():
        plan = form.save()
        messages.success(request, f"Plan {plan.nombre} actualizado correctamente.")
        return redirect("superadmin_planes")

    return render(request, "core/superadmin_plan_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": f"Editar Plan: {plan.nombre}",
    })


@superadmin_required
def superadmin_roles(request):
    roles = RolSistema.objects.filter(es_rol_clinico=False).order_by("nombre")
    roles_items = []
    for rol in roles:
        grupos = []
        solo_lectura_count = 0
        for nombre, permisos in PERMISOS_ERP:
            seleccionados = []
            for campo, etiqueta in permisos:
                if bool(getattr(rol, campo, False)):
                    seleccionados.append(etiqueta)
                    if campo.startswith("solo_lectura_"):
                        solo_lectura_count += 1
            if seleccionados:
                grupos.append({
                    "nombre": nombre,
                    "permisos": seleccionados,
                    "cantidad": len(seleccionados),
                })
        roles_items.append({
            "rol": rol,
            "total_permisos": sum(grupo["cantidad"] for grupo in grupos),
            "grupos": grupos,
            "modulos_count": len(grupos),
            "solo_lectura_count": solo_lectura_count,
        })
    total = len(roles_items)
    activos = sum(1 for item in roles_items if item["rol"].activo)
    context = {
        **_superadmin_base_context(),
        "roles": roles,
        "roles_items": roles_items,
        "resumen_roles": {
            "total": total,
            "activos": activos,
            "inactivos": total - activos,
            "permisos_disponibles": sum(len(permisos) for _, permisos in PERMISOS_ERP),
        },
    }
    return render(request, "core/superadmin_roles.html", context)


def _grupos_permisos_erp_form(form):
    return [
        {
            "nombre": nombre,
            "permisos": [
                {"campo": campo, "etiqueta": etiqueta, "field": form[campo]}
                for campo, etiqueta in permisos
                if campo in form.fields
            ],
        }
        for nombre, permisos in PERMISOS_ERP
    ]


@superadmin_required
def superadmin_modulos(request):
    catalogo = Modulo.objects.filter(es_comercial=True).annotate(
        planes_count=Count("planmodulo__plan", filter=Q(planmodulo__activo=True), distinct=True),
        empresas_count=Count("empresamodulo__empresa", filter=Q(empresamodulo__activo=True), distinct=True),
    ).order_by("nombre")
    modulos = [
        {
            "modulo": modulo,
            "planes_count": modulo.planes_count,
            "empresas_count": modulo.empresas_count,
        }
        for modulo in catalogo
    ]

    return render(request, "core/superadmin_modulos.html", {
        **_superadmin_base_context(),
        "modulos": modulos,
        "resumen_modulos": {
            "total": len(modulos),
            "con_planes": sum(1 for item in modulos if item["planes_count"]),
            "con_ajustes": sum(1 for item in modulos if item["empresas_count"]),
            "sin_asignaciones": sum(1 for item in modulos if not item["planes_count"] and not item["empresas_count"]),
        },
    })


@superadmin_required
def superadmin_licencias(request):
    pagos = PagoLicenciaEmpresa.objects.select_related("empresa", "plan_comercial").order_by("-fecha_pago", "-id")
    empresas = [_enriquecer_empresa(empresa) for empresa in Empresa.objects.order_by("nombre")]
    return render(request, "core/superadmin_licencias.html", {
        **_superadmin_base_context(),
        "pagos": pagos[:30],
        "empresas": empresas,
        "resumen": {
            "operativas": sum(1 for empresa in empresas if empresa.licencia_operativa_flag),
            "prueba": sum(1 for empresa in empresas if empresa.estado_licencia_resuelto == "prueba"),
            "suspendidas": sum(1 for empresa in empresas if empresa.estado_licencia_resuelto == "suspendida"),
            "vencidas": sum(1 for empresa in empresas if empresa.estado_licencia_resuelto == "vencida"),
        },
    })


@superadmin_required
def superadmin_solicitudes(request):
    solicitudes = SolicitudComercial.objects.all()
    return render(request, "core/superadmin_solicitudes.html", {
        **_superadmin_base_context(),
        "solicitudes": solicitudes,
        "estados_solicitudes": SolicitudComercial.ESTADO_CHOICES,
        "servicios_solicitudes": SolicitudComercial.SERVICIO_CHOICES,
        "resumen": {
            "total": solicitudes.count(),
            "nuevas": solicitudes.filter(estado="nueva").count(),
            "prueba": solicitudes.filter(solicita_prueba=True).count(),
            "demo": solicitudes.filter(estado="demo").count(),
        },
    })


@superadmin_required
def superadmin_empresa_registrar_pago_licencia(request, empresa_id):
    empresa = _enriquecer_empresa(get_object_or_404(Empresa, id=empresa_id))
    form = PagoLicenciaEmpresaForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        pago = form.save(commit=False)
        pago.empresa = empresa
        if not pago.plan_comercial_id:
            pago.plan_comercial = empresa.plan_comercial
        pago.save()
        if pago.plan_comercial_id and empresa.plan_comercial_id != pago.plan_comercial_id:
            empresa.plan_comercial = pago.plan_comercial
            empresa.save(update_fields=["plan_comercial"])
        empresa.aplicar_pago_licencia(pago)
        messages.success(request, f"Pago de licencia registrado para {empresa.nombre}. La empresa quedo activa hasta {empresa.fecha_vencimiento_plan}.")
        return redirect("superadmin_empresa_detail", empresa_id=empresa.id)

    return render(request, "core/superadmin_licencia_pago_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "empresa_obj": empresa,
        "titulo": f"Registrar pago de licencia: {empresa.nombre}",
    })


@superadmin_required
@require_POST
def superadmin_empresa_suspender_licencia(request, empresa_id):
    empresa = get_object_or_404(Empresa, id=empresa_id)
    empresa.suspender_licencia()
    messages.warning(request, f"La empresa {empresa.nombre} fue suspendida. Su informacion se conserva, pero queda bloqueada para operar.")
    return redirect("superadmin_empresa_detail", empresa_id=empresa.id)


@superadmin_required
@require_POST
def superadmin_empresa_activar_licencia(request, empresa_id):
    empresa = get_object_or_404(Empresa, id=empresa_id)
    if empresa.activar_licencia_manual():
        messages.success(request, f"La empresa {empresa.nombre} fue activada nuevamente con su vigencia actual.")
    else:
        messages.error(request, "No se pudo activar manualmente porque la licencia ya esta vencida. Usa Renovar para registrar un pago y extender la vigencia.")
    return redirect("superadmin_empresa_detail", empresa_id=empresa.id)


@superadmin_required
def superadmin_rol_create(request):
    form = RolSistemaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        rol = form.save()
        messages.success(request, f"Rol {rol.nombre} creado correctamente.")
        return redirect("superadmin_roles")

    return render(request, "core/superadmin_rol_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "grupos": _grupos_permisos_erp_form(form),
        "titulo": "Nuevo Rol",
    })


@superadmin_required
def superadmin_rol_edit(request, rol_id):
    rol = get_object_or_404(RolSistema, id=rol_id, es_rol_clinico=False)
    form = RolSistemaForm(request.POST or None, instance=rol)
    if request.method == "POST" and form.is_valid():
        rol = form.save()
        messages.success(request, f"Rol {rol.nombre} actualizado correctamente.")
        return redirect("superadmin_roles")

    return render(request, "core/superadmin_rol_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "grupos": _grupos_permisos_erp_form(form),
        "titulo": f"Editar Rol: {rol.nombre}",
    })


@superadmin_required
def superadmin_usuario_create(request):
    form = UsuarioControlCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            usuario = form.save()
            _guardar_roles_por_empresa(usuario, request.POST)
        if form.cleaned_data["modo_creacion"] == UsuarioControlCreateForm.MODO_RAPIDO:
            messages.success(
                request,
                f"Usuario {usuario.email} creado y activado. Ya puede iniciar sesion con la contrasena asignada.",
            )
            return redirect("superadmin_usuarios")

        token_raw, token = emitir_token_acceso(
            usuario,
            TokenAccesoUsuario.TIPO_INVITACION,
            creado_por=request.user,
            request=request,
            horas=48,
        )
        try:
            enviar_correo_acceso(
                request,
                usuario,
                token_raw,
                token,
                TokenAccesoUsuario.TIPO_INVITACION,
            )
        except Exception:
            logger.exception("No se pudo enviar la invitacion del usuario %s", usuario.pk)
            messages.warning(
                request,
                f"El usuario fue creado, pero no se pudo enviar el correo a {usuario.email}. Puedes reenviarlo desde Usuarios.",
            )
        else:
            messages.success(
                request,
                f"Invitacion enviada a {usuario.email}. El enlace sera valido durante 48 horas.",
            )
        return redirect("superadmin_usuarios")

    return render(request, "core/superadmin_usuario_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": "Nuevo Usuario",
        **_usuario_empresas_config(form, request),
    })


@superadmin_required
def superadmin_usuario_edit(request, usuario_id):
    if request.method == "POST":
        with transaction.atomic():
            usuario = get_object_or_404(Usuario.objects.select_for_update(), id=usuario_id)
            # ModelForm validation updates its instance; retain the persisted
            # security state before validating and saving the submitted values.
            email_anterior = (usuario.email or "").strip().lower()
            activo_anterior = usuario.is_active
            password_anterior = usuario.password
            form = UsuarioControlUpdateForm(request.POST, instance=usuario)
            if form.is_valid():
                usuario = form.save()
                _guardar_roles_por_empresa(usuario, request.POST)
                cambio_email = email_anterior != usuario.email.strip().lower()
                if cambio_email or (activo_anterior and not usuario.is_active) or password_anterior != usuario.password:
                    TokenAccesoUsuario.objects.filter(
                        usuario=usuario,
                        fecha_uso__isnull=True,
                        revocado=False,
                    ).update(revocado=True, fecha_revocacion=timezone.now())
                if cambio_email and not usuario.is_active and not usuario.has_usable_password():
                    messages.warning(
                        request,
                        "El correo fue actualizado. Reenvia la invitacion para entregar un enlace valido a la nueva direccion.",
                    )
                messages.success(request, f"Usuario {usuario.username} actualizado correctamente.")
                return redirect("superadmin_usuarios")
    else:
        usuario = get_object_or_404(Usuario, id=usuario_id)
        form = UsuarioControlUpdateForm(instance=usuario)

    return render(request, "core/superadmin_usuario_form.html", {
        **_superadmin_base_context(),
        "form": form,
        "titulo": f"Editar Usuario: {usuario.username}",
        **_usuario_empresas_config(form, request),
    })


@superadmin_required
@require_POST
def superadmin_usuario_reset_password_temporal(request, usuario_id):
    usuario = get_object_or_404(Usuario, id=usuario_id)
    if usuario.pk == request.user.pk:
        messages.error(
            request,
            "Por seguridad no puedes generar una contrasena temporal para tu propia sesion desde aqui.",
        )
        return redirect("superadmin_usuario_edit", usuario_id=usuario.id)

    password_temporal = f"DVS-{timezone.now():%y%m}-{get_random_string(8, allowed_chars='ABCDEFGHJKLMNPQRSTUVWXYZ23456789')}"
    usuario.set_password(password_temporal)
    usuario.is_active = True
    usuario.save(update_fields=["password", "is_active"])
    TokenAccesoUsuario.objects.filter(
        usuario=usuario,
        fecha_uso__isnull=True,
        revocado=False,
    ).update(revocado=True, fecha_revocacion=timezone.now())
    messages.success(
        request,
        (
            f"Contrasena temporal generada para {usuario.email or usuario.username}: "
            f"{password_temporal} | Copiala ahora; por seguridad no se volvera a mostrar."
        ),
    )
    return redirect("superadmin_usuario_edit", usuario_id=usuario.id)


@superadmin_required
def superadmin_usuario_delete(request, usuario_id):
    usuario = get_object_or_404(Usuario.objects.select_related("empresa", "rol_sistema"), id=usuario_id)

    if request.method == "POST":
        motivo = (request.POST.get("motivo_eliminacion") or "").strip()
        if usuario.pk == request.user.pk:
            messages.error(request, "No puedes eliminar el usuario con el que tienes abierta la sesion.")
            return redirect("superadmin_usuarios")
        if len(motivo) < 5:
            messages.error(request, "Explica el motivo de la eliminacion con al menos 5 caracteres.")
        elif (
            usuario.empresa_id
            and usuario.es_administrador_empresa
            and usuario.is_active
            and not Usuario.objects.filter(
                empresa_id=usuario.empresa_id,
                es_administrador_empresa=True,
                is_active=True,
            ).exclude(pk=usuario.pk).exists()
        ):
            messages.error(
                request,
                "No puedes eliminar el ultimo administrador activo de la empresa. Asigna otro administrador primero.",
            )
        else:
            identificacion = usuario.email or usuario.username
            with transaction.atomic():
                usuario.is_active = False
                usuario.retirado_control = True
                usuario.fecha_retiro_control = timezone.now()
                usuario.motivo_retiro_control = motivo
                usuario.save(update_fields=[
                    "is_active",
                    "retirado_control",
                    "fecha_retiro_control",
                    "motivo_retiro_control",
                ])
                TokenAccesoUsuario.objects.filter(
                    usuario=usuario,
                    fecha_uso__isnull=True,
                    revocado=False,
                ).update(revocado=True, fecha_revocacion=timezone.now())
            messages.success(
                request,
                f"Usuario {identificacion} retirado del control activo. Su historial permanece intacto.",
            )
            return redirect("superadmin_usuarios")

    return render(request, "core/superadmin_usuario_confirm_delete.html", {
        **_superadmin_base_context(),
        "usuario_obj": usuario,
    })


@superadmin_required
@require_POST
def superadmin_usuario_restore(request, usuario_id):
    usuario = get_object_or_404(Usuario, id=usuario_id, retirado_control=True)
    usuario.is_active = True
    usuario.retirado_control = False
    usuario.fecha_retiro_control = None
    usuario.motivo_retiro_control = ""
    usuario.save(update_fields=[
        "is_active",
        "retirado_control",
        "fecha_retiro_control",
        "motivo_retiro_control",
    ])
    messages.success(
        request,
        f"Usuario {usuario.email or usuario.username} restaurado y habilitado correctamente.",
    )
    return redirect(f"{reverse('superadmin_usuarios')}?estado=retirados")


@superadmin_required
@require_POST
def superadmin_usuario_reenviar_invitacion(request, usuario_id):
    usuario = get_object_or_404(Usuario, id=usuario_id)
    if usuario.retirado_control:
        messages.error(request, "Restaura la cuenta antes de invitar de nuevo al usuario.")
        return redirect("superadmin_usuarios")
    if not usuario.email:
        messages.error(request, "El usuario necesita un correo antes de poder recibir una invitacion.")
        return redirect("superadmin_usuario_edit", usuario_id=usuario.id)
    if usuario.is_active or usuario.has_usable_password():
        messages.error(
            request,
            "Esta cuenta ya tiene acceso configurado. Si esta bloqueada, habilitala desde Editar; para cambiar la contrasena utiliza la recuperacion de acceso.",
        )
        return redirect("superadmin_usuarios")

    token_raw, token = emitir_token_acceso(
        usuario,
        TokenAccesoUsuario.TIPO_INVITACION,
        creado_por=request.user,
        request=request,
        horas=48,
    )
    try:
        enviar_correo_acceso(
            request,
            usuario,
            token_raw,
            token,
            TokenAccesoUsuario.TIPO_INVITACION,
        )
    except Exception:
        logger.exception("No se pudo reenviar la invitacion del usuario %s", usuario.pk)
        messages.error(
            request,
            f"No se pudo enviar el correo a {usuario.email}. Revisa la configuracion SMTP. Las invitaciones anteriores que sigan vigentes se conservan.",
        )
    else:
        messages.success(request, f"Invitacion reenviada a {usuario.email}.")
    return redirect("superadmin_usuarios")
