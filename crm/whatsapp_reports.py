"""Consulta de uso de WhatsApp por empresa, sin acciones de envío ni guardado."""

from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models.functions import Trim
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.http import require_safe

from core.access import interfaz_clinica_activa
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
from core.models import Empresa

from .mobile_crm_configuration import configuracion_crm_disponible_app
from .models import ConfiguracionCRM
from .whatsapp_analytics import obtener_resumen_whatsapp


HONDURAS = ZoneInfo("America/Tegucigalpa")


def puede_ver_resumen_whatsapp(usuario, empresa):
    """Mantiene permisos, licencia y aislamiento antes de leer la conexión."""
    return bool(
        empresa and empresa.activa
        and getattr(usuario, "is_authenticated", False)
        and getattr(usuario, "is_active", False)
        and usuario.puede_acceder_empresa(empresa)
        and (usuario.is_superuser or empresa.licencia_operativa)
        and empresa.tiene_modulo_activo("crm_marketing")
        and (
            usuario.is_superuser or usuario.es_administrador_empresa
            or usuario.tiene_permiso_erp("puede_crm", empresa)
            or usuario.tiene_permiso_erp("puede_configuracion_crm", empresa)
        )
    )


def _fecha_visible(value, *, hora=False):
    if isinstance(value, str):
        value = parse_datetime(value) or parse_date(value)
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            value = timezone.make_aware(value, HONDURAS)
        value = value.astimezone(HONDURAS)
        return value.strftime("%d/%m/%Y %I:%M %p" if hora else "%d/%m/%Y")
    return value.strftime("%d/%m/%Y") if isinstance(value, date) else ""


def _presentacion(resumen):
    """Sólo totales y fechas llegan a las plantillas; nunca la configuración."""
    return {
        "status": resumen.get("status", "unavailable"),
        "message": resumen.get("message", ""),
        "updated_display": _fecha_visible(resumen.get("updated_at"), hora=True),
        "through_display": _fecha_visible(resumen.get("data_through"), hora=True),
        "periods": [
            {
                "key": item.get("key", ""), "label": item.get("label", ""),
                "start_display": _fecha_visible(item.get("start")),
                "sent": item.get("sent"), "delivered": item.get("delivered"),
            }
            for item in resumen.get("periods", [])
        ],
        "days": [
            {
                "date_display": _fecha_visible(item.get("date")),
                "sent": item.get("sent"), "delivered": item.get("delivered"),
            }
            for item in resumen.get("days", [])
        ],
    }


@login_required
@require_safe
def crm_whatsapp_report(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug, activa=True)
    if not puede_ver_resumen_whatsapp(request.user, empresa):
        raise PermissionDenied("No tiene permiso para consultar el resumen de WhatsApp de esta empresa.")
    if set(request.GET) - {"app"} or ("app" in request.GET and request.GET.getlist("app") != ["1"]):
        response = HttpResponseBadRequest("Parámetros del resumen de WhatsApp inválidos.")
        response["Cache-Control"] = "private, no-store"
        return response
    modo_app = request.GET.get("app") == "1"
    if modo_app and (
        empresa.slug not in EMPRESAS_CLINICAS_CON_ROLES or not interfaz_clinica_activa(empresa)
    ):
        raise PermissionDenied("El resumen móvil no está disponible para esta empresa.")
    # HEAD verifica el acceso sin consultar credenciales ni contactar a Meta.
    if request.method == "HEAD":
        response = HttpResponse()
    else:
        config = ConfiguracionCRM.objects.filter(empresa=empresa).first()
        compartida = bool(
            config and (config.whatsapp_business_account_id or "").strip()
            and (config.whatsapp_phone_number_id or "").strip()
            and ConfiguracionCRM.objects.alias(
                _wa_report_waba=Trim("whatsapp_business_account_id"),
                _wa_report_phone=Trim("whatsapp_phone_number_id"),
            ).filter(
                _wa_report_waba=config.whatsapp_business_account_id.strip(),
                _wa_report_phone=config.whatsapp_phone_number_id.strip(),
            ).exclude(empresa_id=empresa.pk).exists()
        )
        resumen = _presentacion({
            "status": "unavailable",
            "message": "La conexión de WhatsApp necesita revisión para identificar los mensajes de esta empresa. Consulte con administración.",
        } if compartida else obtener_resumen_whatsapp(config))
        propia_url = reverse("crm_whatsapp_report", args=[empresa.slug]) + ("?app=1" if modo_app else "")
        config_autorizada = (
            configuracion_crm_disponible_app(request, empresa) if modo_app else (
                request.user.is_superuser or request.user.es_administrador_empresa
                or request.user.tiene_permiso_erp("puede_configuracion_crm", empresa)
            )
        )
        config_url = reverse("crm_configuracion", args=[empresa.slug]) + ("?app=1" if modo_app else "") if config_autorizada else ""
        dashboard_url = reverse("crm_dashboard", args=[empresa.slug])
        contexto = {
            "empresa": SimpleNamespace(
                pk=empresa.pk, id=empresa.pk, nombre=empresa.nombre, slug=empresa.slug,
                tipo_solucion=empresa.tipo_solucion, activa=empresa.activa, logo=empresa.logo,
            ),
            "resumen_whatsapp": resumen, "whatsapp_refresh_url": propia_url,
            "whatsapp_configuration_url": config_url,
            "whatsapp_dashboard_url": dashboard_url if not modo_app else "",
            "whatsapp_back_url": config_url or propia_url,
            "modo_app": modo_app, "app_home_disponible": False, "app_base_url": "",
        }
        response = render(request, "crm/mobile_whatsapp_report.html" if modo_app else "crm/whatsapp_report.html", contexto)
    response["Cache-Control"] = "private, no-store"
    return response
