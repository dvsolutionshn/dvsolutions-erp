from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.conf import settings
from decimal import Decimal, InvalidOperation
from django.core.mail import EmailMessage
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from weasyprint import HTML

from core.models import Empresa
from core.clinical_permissions import rol_acciones_v3
from contabilidad.models import AsientoContable, CuentaFinanciera
from contabilidad.services import registrar_asiento_planilla_cerrada, registrar_asiento_planilla_pagada
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError, enviar_mensaje_whatsapp_texto

from .forms import (
    ConfiguracionRRHHEmpresaForm,
    DetallePlanillaForm,
    EditoresPlanillaForm,
    EmpleadoForm,
    MovimientoPlanillaForm,
    PeriodoPlanillaForm,
    VacacionEmpleadoForm,
)
from .models import ConfiguracionRRHHEmpresa, DetallePlanilla, Empleado, MovimientoPlanilla, PeriodoPlanilla, VacacionEmpleado
from .services import configuracion_rrhh, generar_planilla, recalcular_detalle_planilla, dias_pagables_empleado


def _empresa_desde_slug(empresa_slug):
    return get_object_or_404(Empresa, slug=empresa_slug, activa=True)


def _configuracion_crm(empresa):
    return ConfiguracionCRM.objects.get_or_create(empresa=empresa)[0]


def _puede_borrar_rrhh(request):
    email = (getattr(request.user, "email", "") or "").strip().lower()
    username = (getattr(request.user, "username", "") or "").strip().lower()
    return email == "dannyvarela25@gmail.com" or username == "dannyvarela25"


def _puede_editar_planillas(request, empresa):
    if rol_acciones_v3(request.user, empresa):
        return request.user.tiene_permiso_erp("puede_editar_planillas", empresa)
    if _puede_borrar_rrhh(request):
        return True
    if not getattr(request.user, "pk", None):
        return False
    return ConfiguracionRRHHEmpresa.objects.filter(
        empresa=empresa,
        editores_planilla=request.user,
    ).exists()


def _bloquear_si_no_es_dueno_rrhh(request, empresa):
    if _puede_borrar_rrhh(request):
        return False
    messages.error(request, "Esta acción está restringida al dueño del sistema.")
    return True


def _autoriza_v3_o_dueno(request, empresa, permiso):
    if rol_acciones_v3(request.user, empresa):
        return request.user.tiene_permiso_erp(permiso, empresa)
    return _puede_borrar_rrhh(request)


@login_required
def rrhh_dashboard(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    empleados = Empleado.objects.filter(empresa=empresa)
    periodos = PeriodoPlanilla.objects.filter(empresa=empresa)
    config_crm = _configuracion_crm(empresa)
    return render(request, "rrhh/dashboard_rrhh.html", {
        "empresa": empresa,
        "empleados_recientes": empleados.order_by("-fecha_creacion")[:8],
        "periodos_recientes": periodos[:8],
        "config_crm": config_crm,
        "resumen": {
            "empleados": empleados.count(),
            "activos": empleados.filter(estado="activo").count(),
            "periodos": periodos.count(),
            "planillas_abiertas": periodos.exclude(estado__in=["cerrada", "pagada"]).count(),
        },
    })


@login_required
def configuracion_rrhh_view(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    config = configuracion_rrhh(empresa)
    form = ConfiguracionRRHHEmpresaForm(request.POST or None, instance=config)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Configuracion de RRHH actualizada correctamente.")
        return redirect("rrhh_dashboard", empresa_slug=empresa.slug)
    return render(request, "rrhh/form_rrhh.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Configuracion de Planilla",
        "form_kind": "configuracion_rrhh",
    })


@login_required
def empleados_rrhh(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    q = request.GET.get("q", "").strip()
    empleados = Empleado.objects.filter(empresa=empresa).order_by("nombres", "apellidos")
    if q:
        empleados = empleados.filter(nombres__icontains=q) | empleados.filter(apellidos__icontains=q) | empleados.filter(identidad__icontains=q)
    return render(request, "rrhh/empleados.html", {
        "empresa": empresa,
        "empleados": empleados,
        "q": q,
        "puede_borrar_rrhh": _puede_borrar_rrhh(request),
    })


@login_required
def crear_empleado(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form = EmpleadoForm(request.POST or None, request.FILES or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        empleado = form.save(commit=False)
        empleado.empresa = empresa
        empleado.save()
        messages.success(request, f"Empleado {empleado.nombre_completo} creado correctamente.")
        return redirect("empleados_rrhh", empresa_slug=empresa.slug)
    return render(request, "rrhh/form_rrhh.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Nuevo Empleado",
        "form_kind": "empleado",
    })


@login_required
def editar_empleado(request, empresa_slug, empleado_id):
    empresa = _empresa_desde_slug(empresa_slug)
    empleado = get_object_or_404(Empleado, id=empleado_id, empresa=empresa)
    form = EmpleadoForm(request.POST or None, request.FILES or None, instance=empleado, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Empleado {empleado.nombre_completo} actualizado correctamente.")
        return redirect("ver_empleado", empresa_slug=empresa.slug, empleado_id=empleado.id)
    return render(request, "rrhh/form_rrhh.html", {
        "empresa": empresa,
        "form": form,
        "titulo": f"Editar {empleado.nombre_completo}",
        "form_kind": "empleado",
        "empleado": empleado,
    })


@login_required
def ver_empleado(request, empresa_slug, empleado_id):
    empresa = _empresa_desde_slug(empresa_slug)
    empleado = get_object_or_404(Empleado, id=empleado_id, empresa=empresa)
    return render(request, "rrhh/ver_empleado.html", {
        "empresa": empresa,
        "empleado": empleado,
        "puede_borrar_rrhh": _puede_borrar_rrhh(request),
    })


@login_required
def eliminar_empleado_rrhh(request, empresa_slug, empleado_id):
    empresa = _empresa_desde_slug(empresa_slug)
    if not _autoriza_v3_o_dueno(request, empresa, "puede_eliminar_empleados"):
        messages.error(request, "Tu rol no permite eliminar empleados.")
        return redirect("empleados_rrhh", empresa_slug=empresa.slug)
    empleado = get_object_or_404(Empleado, id=empleado_id, empresa=empresa)
    if request.method == "POST":
        if empleado.detalles_planilla.exists():
            messages.error(
                request,
                "No se puede borrar este empleado porque tiene planillas asociadas. Borra primero las planillas de prueba donde aparece.",
            )
            return redirect("ver_empleado", empresa_slug=empresa.slug, empleado_id=empleado.id)
        nombre = empleado.nombre_completo
        empleado.delete()
        messages.success(request, f"Empleado {nombre} eliminado correctamente.")
        return redirect("empleados_rrhh", empresa_slug=empresa.slug)
    return render(request, "rrhh/confirm_delete_rrhh.html", {
        "empresa": empresa,
        "titulo": "Eliminar empleado",
        "objeto": empleado.nombre_completo,
        "descripcion": "Se eliminará el expediente de RRHH del empleado. Esta acción solo está habilitada para Daniel Varela.",
        "cancelar_href": reverse("ver_empleado", args=[empresa.slug, empleado.id]),
    })


@login_required
def planillas_rrhh(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    periodos = PeriodoPlanilla.objects.filter(empresa=empresa)
    return render(request, "rrhh/planillas.html", {
        "empresa": empresa,
        "periodos": periodos,
        "puede_borrar_rrhh": _puede_borrar_rrhh(request),
        "puede_editar_planillas": _puede_editar_planillas(request, empresa),
        "resumen_planillas": {
            "total": periodos.count(),
            "abiertas": periodos.exclude(estado__in=["cerrada", "pagada"]).count(),
        },
    })


@login_required
def configurar_editores_planilla(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    if not _autoriza_v3_o_dueno(request, empresa, "puede_configurar_editores_planilla"):
        messages.error(request, "Tu rol no permite autorizar editores de planilla.")
        return redirect("planillas_rrhh", empresa_slug=empresa.slug)

    config = configuracion_rrhh(empresa)
    form = EditoresPlanillaForm(request.POST or None, instance=config, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Las personas autorizadas para editar planillas se actualizaron correctamente.")
        return redirect("planillas_rrhh", empresa_slug=empresa.slug)
    return render(request, "rrhh/editores_planilla_form.html", {
        "empresa": empresa,
        "form": form,
    })


@login_required
def crear_periodo_planilla(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form = PeriodoPlanillaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        periodo = form.save(commit=False)
        periodo.empresa = empresa
        periodo.creado_por = request.user
        periodo.save()
        messages.success(request, "Periodo de planilla creado correctamente.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)
    return render(request, "rrhh/periodo_planilla_form.html", {"empresa": empresa, "form": form, "titulo": "Nuevo Periodo de Planilla"})


@login_required
def ver_planilla(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    periodo = get_object_or_404(PeriodoPlanilla, id=periodo_id, empresa=empresa)
    config_crm = _configuracion_crm(empresa)
    detalles = periodo.detalles.select_related("empleado", "editado_por")
    detalles_por_empleado = {detalle.empleado_id: detalle for detalle in detalles}
    empleados = Empleado.objects.filter(
        empresa=empresa,
        estado="activo",
        fecha_ingreso__lte=periodo.fecha_fin,
    ).order_by("nombres", "apellidos")
    if periodo.fecha_inicio:
        empleados = empleados.filter(fecha_salida__isnull=True) | empleados.filter(fecha_salida__gte=periodo.fecha_inicio)
    empleados_planilla = []
    for empleado in empleados.distinct().order_by("nombres", "apellidos"):
        detalle = detalles_por_empleado.get(empleado.id)
        empleados_planilla.append({
            "empleado": empleado,
            "detalle": detalle,
            "comision_input": f"{(detalle.comision_manual if detalle else 0):.2f}",
            "dias_sugeridos": detalle.dias_pagados if detalle else dias_pagables_empleado(empleado, periodo),
            "dias_input": f"{(detalle.dias_pagados if detalle else dias_pagables_empleado(empleado, periodo)):.2f}",
        })
    return render(request, "rrhh/ver_planilla.html", {
        "empresa": empresa,
        "periodo": periodo,
        "detalles": detalles,
        "empleados_planilla": empleados_planilla,
        "capturar_comisiones": empresa.slug == "hospital_mia",
        "config_crm": config_crm,
        "cuentas_financieras": CuentaFinanciera.objects.filter(empresa=empresa, activa=True).select_related("cuenta_contable"),
        "metodos_pago_planilla": PeriodoPlanilla.METODO_PAGO_CHOICES,
        "puede_borrar_rrhh": _puede_borrar_rrhh(request),
        "puede_editar_planillas": _puede_editar_planillas(request, empresa),
        "asiento_cierre": AsientoContable.objects.filter(empresa=empresa, documento_tipo="planilla", documento_id=periodo.id, evento="cierre").first(),
        "asiento_pago": AsientoContable.objects.filter(empresa=empresa, documento_tipo="planilla", documento_id=periodo.id, evento="pago").first(),
    })


@login_required
def eliminar_planilla_rrhh(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    if not _autoriza_v3_o_dueno(request, empresa, "puede_eliminar_planillas"):
        messages.error(request, "Tu rol no permite eliminar planillas.")
        return redirect("planillas_rrhh", empresa_slug=empresa.slug)
    periodo = get_object_or_404(PeriodoPlanilla, id=periodo_id, empresa=empresa)
    if request.method == "POST":
        nombre = periodo.nombre
        periodo.delete()
        messages.success(request, f"Planilla {nombre} eliminada correctamente.")
        return redirect("planillas_rrhh", empresa_slug=empresa.slug)
    return render(request, "rrhh/confirm_delete_rrhh.html", {
        "empresa": empresa,
        "titulo": "Eliminar planilla",
        "objeto": periodo.nombre,
        "descripcion": "Se eliminará la planilla y sus detalles de cálculo. Esta acción solo está habilitada para Daniel Varela.",
        "cancelar_href": reverse("ver_planilla", args=[empresa.slug, periodo.id]),
    })


@login_required
@require_POST
def generar_planilla_view(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    periodo = get_object_or_404(PeriodoPlanilla, id=periodo_id, empresa=empresa)
    if periodo.estado in {"cerrada", "pagada"}:
        messages.error(request, "Una planilla cerrada o pagada no puede recalcularse.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)
    dias_por_empleado = {}
    comisiones_por_empleado = {}
    if empresa.slug == "hospital_mia":
        campo_comision = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2)
        try:
            for key, value in request.POST.items():
                if key.startswith("comision_empleado_"):
                    empleado_id = int(key.removeprefix("comision_empleado_"))
                    comisiones_por_empleado[empleado_id] = campo_comision.clean(value or "0")
        except (ValidationError, ValueError):
            messages.error(request, "Revisa las comisiones. Ingresa montos válidos en lempiras con hasta dos decimales.")
            return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)
    errores = []
    for key, value in request.POST.items():
        if not key.startswith("dias_empleado_"):
            continue
        empleado_id = key.replace("dias_empleado_", "", 1)
        try:
            dias = Decimal(value or "0")
            if dias < 0:
                raise InvalidOperation
            dias_por_empleado[int(empleado_id)] = dias
        except (InvalidOperation, ValueError):
            errores.append("Revisa los días trabajados; deben ser números positivos.")
            break
    if errores:
        messages.error(request, errores[0])
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)
    creados = generar_planilla(
        periodo, dias_por_empleado=dias_por_empleado, comisiones_por_empleado=comisiones_por_empleado
    )
    messages.success(request, f"Planilla calculada correctamente para {creados} empleado(s).")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)


@login_required
@require_POST
def cerrar_planilla(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    periodo = get_object_or_404(PeriodoPlanilla, id=periodo_id, empresa=empresa)
    if periodo.estado == "pagada":
        messages.error(request, "La planilla ya fue pagada.")
    elif periodo.estado == "cerrada":
        messages.info(request, "La planilla ya estaba cerrada.")
    elif periodo.estado != "calculada" or not periodo.detalles.exists():
        messages.error(request, "Primero genera y revisa la planilla antes de cerrarla.")
    else:
        try:
            with transaction.atomic():
                periodo.estado = "cerrada"
                periodo.save(update_fields=["estado"])
                registrar_asiento_planilla_cerrada(periodo)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Planilla cerrada y devengada contablemente.")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)


@login_required
@require_POST
def reabrir_planilla(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    if not _autoriza_v3_o_dueno(request, empresa, "puede_reabrir_planillas"):
        messages.error(request, "Tu rol no permite reabrir una planilla cerrada.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo_id)

    try:
        with transaction.atomic():
            periodo = get_object_or_404(
                PeriodoPlanilla.objects.select_for_update(),
                id=periodo_id,
                empresa=empresa,
            )
            if periodo.estado == "pagada":
                messages.error(request, "Una planilla pagada no puede reabrirse sin revertir primero el pago.")
                return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)
            if periodo.estado != "cerrada":
                messages.info(request, "La planilla no está cerrada; no necesita reabrirse.")
                return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)

            asiento_pago = AsientoContable.objects.filter(
                empresa=empresa,
                documento_tipo="planilla",
                documento_id=periodo.id,
                evento="pago",
                estado="contabilizado",
            ).exists()
            if asiento_pago:
                messages.error(request, "La planilla tiene un asiento de pago y no puede reabrirse como una planilla solamente cerrada.")
                return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)

            asiento_cierre = AsientoContable.objects.select_for_update().filter(
                empresa=empresa,
                documento_tipo="planilla",
                documento_id=periodo.id,
                evento="cierre",
            ).first()
            if asiento_cierre:
                asiento_cierre.estado = "borrador"
                asiento_cierre.descripcion = f"Devengo planilla {periodo.nombre} (reabierto para corrección)"[:255]
                asiento_cierre.save(update_fields=["estado", "descripcion"])

            periodo.estado = "calculada"
            periodo.save(update_fields=["estado"])
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, "Planilla reabierta. Ya puedes corregirla y volver a cerrarla cuando esté revisada.")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo_id)


@login_required
@require_POST
def pagar_planilla(request, empresa_slug, periodo_id):
    empresa = _empresa_desde_slug(empresa_slug)
    periodo = get_object_or_404(PeriodoPlanilla, id=periodo_id, empresa=empresa)
    cuenta = CuentaFinanciera.objects.filter(
        empresa=empresa, activa=True, id=request.POST.get("cuenta_financiera")
    ).select_related("cuenta_contable").first()
    metodo_pago = request.POST.get("metodo_pago") or "transferencia"
    metodos_validos = {codigo for codigo, _ in PeriodoPlanilla.METODO_PAGO_CHOICES}
    if periodo.estado == "pagada":
        messages.info(request, "La planilla ya estaba pagada.")
    elif periodo.estado != "cerrada":
        messages.error(request, "La planilla debe estar cerrada antes de pagarla.")
    elif not cuenta:
        messages.error(request, "Selecciona la caja o cuenta bancaria desde la que se pago la planilla.")
    elif metodo_pago not in metodos_validos:
        messages.error(request, "Selecciona un metodo de pago valido para la planilla.")
    else:
        try:
            with transaction.atomic():
                periodo.cuenta_financiera_pago = cuenta
                periodo.metodo_pago = metodo_pago
                periodo.estado = "pagada"
                periodo.save(update_fields=["cuenta_financiera_pago", "metodo_pago", "estado"])
                registrar_asiento_planilla_pagada(periodo, request.user)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Planilla pagada y registrada contablemente.")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=periodo.id)


@login_required
def editar_detalle_planilla(request, empresa_slug, detalle_id):
    empresa = _empresa_desde_slug(empresa_slug)
    if not _puede_editar_planillas(request, empresa):
        messages.error(request, "Tu usuario no está autorizado para editar planillas.")
        return redirect("planillas_rrhh", empresa_slug=empresa.slug)
    detalle = get_object_or_404(
        DetallePlanilla.objects.select_related("periodo", "empleado"),
        id=detalle_id,
        periodo__empresa=empresa,
    )
    if detalle.periodo.estado in ["cerrada", "pagada"]:
        messages.error(request, "Esta planilla ya esta cerrada o pagada. No se pueden editar sus valores.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)

    form = DetallePlanillaForm(request.POST or None, instance=detalle)
    if request.method == "POST" and form.is_valid():
        detalle = form.save(commit=False)
        recalcular_detalle_planilla(detalle)
        detalle.editado_por = request.user
        detalle.fecha_ultima_edicion = timezone.now()
        detalle.save()
        messages.success(request, f"Detalle de {detalle.empleado.nombre_completo} actualizado correctamente.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)

    return render(
        request,
        "rrhh/detalle_planilla_form.html",
        {"empresa": empresa, "periodo": detalle.periodo, "detalle": detalle, "form": form},
    )


@login_required
def movimientos_planilla(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form = MovimientoPlanillaForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Movimiento de planilla registrado correctamente.")
        return redirect("movimientos_planilla", empresa_slug=empresa.slug)
    movimientos = MovimientoPlanilla.objects.filter(empleado__empresa=empresa).select_related("empleado", "periodo")
    return render(request, "rrhh/movimientos_planilla.html", {"empresa": empresa, "form": form, "movimientos": movimientos})


@login_required
def vacaciones_rrhh(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form = VacacionEmpleadoForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        vacacion = form.save(commit=False)
        if vacacion.estado == "aprobada":
            vacacion.aprobado_por = request.user
        vacacion.save()
        messages.success(request, "Registro de vacaciones guardado correctamente.")
        return redirect("vacaciones_rrhh", empresa_slug=empresa.slug)
    vacaciones = VacacionEmpleado.objects.filter(empleado__empresa=empresa).select_related("empleado")
    return render(request, "rrhh/vacaciones.html", {"empresa": empresa, "form": form, "vacaciones": vacaciones})


@login_required
def voucher_planilla_pdf(request, empresa_slug, detalle_id):
    empresa = _empresa_desde_slug(empresa_slug)
    detalle = get_object_or_404(DetallePlanilla.objects.select_related("periodo", "empleado"), id=detalle_id, periodo__empresa=empresa)
    html = render_to_string("rrhh/voucher_pdf.html", {"empresa": empresa, "detalle": detalle})
    pdf = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf()
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="Voucher_{detalle.periodo.nombre}_{detalle.empleado.nombre_completo}.pdf"'
    return response


@login_required
@require_POST
def enviar_voucher_whatsapp_api(request, empresa_slug, detalle_id):
    empresa = _empresa_desde_slug(empresa_slug)
    detalle = get_object_or_404(
        DetallePlanilla.objects.select_related("periodo", "empleado"),
        id=detalle_id,
        periodo__empresa=empresa,
    )
    config = _configuracion_crm(empresa)
    if not config.whatsapp_activo:
        messages.error(request, "Activa WhatsApp Cloud API en CRM antes de enviar vouchers por este canal.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)

    telefono = detalle.telefono_whatsapp_normalizado()
    if not telefono:
        messages.error(request, "Este empleado no tiene telefono valido para WhatsApp.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)

    try:
        enviar_mensaje_whatsapp_texto(config, telefono, detalle.resumen_voucher_texto())
        messages.success(request, f"Voucher enviado por WhatsApp API a {detalle.empleado.nombre_completo}.")
    except WhatsAppAPIError as exc:
        messages.error(request, f"No se pudo enviar el voucher por WhatsApp API. Detalle: {exc}")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)


@login_required
def enviar_voucher_email(request, empresa_slug, detalle_id):
    empresa = _empresa_desde_slug(empresa_slug)
    detalle = get_object_or_404(DetallePlanilla.objects.select_related("periodo", "empleado"), id=detalle_id, periodo__empresa=empresa)
    if not detalle.empleado.correo:
        messages.error(request, "Este empleado no tiene correo registrado.")
        return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)
    html = render_to_string("rrhh/voucher_pdf.html", {"empresa": empresa, "detalle": detalle})
    pdf = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf()
    email = EmailMessage(
        subject=f"Voucher de pago - {detalle.periodo.nombre}",
        body=f"Hola {detalle.empleado.nombres}, adjuntamos tu voucher de pago.",
        to=[detalle.empleado.correo],
    )
    email.attach(f"Voucher_{detalle.periodo.nombre}.pdf", pdf, "application/pdf")
    try:
        email.send(fail_silently=False)
        if settings.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend":
            messages.info(
                request,
                "Voucher generado en modo desarrollo. Para enviarlo a correos reales falta configurar SMTP en el servidor.",
            )
        else:
            messages.success(request, "Voucher enviado por correo correctamente.")
    except Exception as exc:
        messages.error(request, f"No se pudo enviar el correo. Revisa la configuracion SMTP. Detalle: {exc}")
    return redirect("ver_planilla", empresa_slug=empresa.slug, periodo_id=detalle.periodo_id)

# Create your views here.
