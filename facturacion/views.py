from django.shortcuts import render, redirect, get_object_or_404
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.forms import modelform_factory, inlineformset_factory
from django.http import Http404, HttpResponse
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.conf import settings
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.utils.http import url_has_allowed_host_and_scheme
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.db.models import Count, F, Prefetch, Q, Sum
from django.db.models.functions import TruncMonth
from django.urls import reverse
from weasyprint import HTML
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.chart import BarChart, Reference
import os
import logging
import json
import calendar
import io
import tempfile
import zipfile
from uuid import uuid4
from pathlib import Path
from contextlib import nullcontext
from .captura_rapida import calcular_importes, captura_rapida
from .costos_inventario import actualizar_valor_inventario, cantidad_disponible_para_linea, capturar_costos_devolucion, costo_reversion_compra, validar_devoluciones_nota, valor_actual_inventario, valor_contable_linea_inventario, valorar_linea_compra

from core.models import ConfiguracionAvanzadaEmpresa, ConfiguracionPowerBIEmpresa, Empresa, RegistroAuditoria, Usuario
from core.access import puede_imprimir_facturas
from core.phone_prefixes import PHONE_PREFIX_CHOICES, apply_phone_prefix, normalize_phone_prefix
from contabilidad.services import (
    asegurar_cuenta_contable_cliente,
    asegurar_cuentas_financieras_base_honduras,
    cargar_catalogo_base_honduras,
    registrar_asiento_compra_aplicada,
    registrar_asiento_factura_emitida,
    registrar_asiento_nota_credito,
    registrar_asiento_pago_cliente,
    registrar_asiento_pago_comision_proveedor,
    registrar_asiento_pago_proveedor,
    registrar_reversion_documento,
)
from .models import CAI, BitacoraProductoEliminado, BodegaInventario, CategoriaProductoFarmaceutico, CierreCaja, ComprobanteEgresoCompra, CompraInventario, ConfiguracionFacturacionEmpresa, CorreccionNumeroFactura, Cotizacion, EMPRESAS_FACTURACION_SOLO_CONTADO, EMPRESAS_PRECIO_FINAL_CON_IMPUESTO, EntradaInventarioDocumento, ExistenciaLoteBodega, Factura, HistorialCostoRealProducto, InventarioProducto, LineaCompraInventario, LineaCotizacion, LineaEntradaInventario, LineaFactura, LineaNotaCredito, LoteInventario, MovimientoInventario, MovimientoLoteBodega, NotaCredito, PagoComisionProveedor, PagoCompra, PerfilFarmaceuticoProducto, Producto, ProductoPromocionPuntoVenta, PromocionPuntoVenta, Proveedor, ReciboPago, RegistroCompraFiscal, TipoImpuesto, Cliente, PagoFactura
from .forms import AjusteInventarioForm, CAIForm, CategoriaProductoFarmaceuticoForm, ClienteForm, ConfiguracionFacturacionEmpresaForm, ConfiguracionPowerBIForm, CorreccionNumeroFacturaForm, DATE_INPUT_FORMATS_LATAM, EliminarProductoForm, EntradaInventarioForm, ImportarLibroComprasForm, PagoComisionProveedorForm, PagoCompraForm, ProductoForm, PromocionPuntoVentaForm, ProveedorForm, ReciboPagoForm, RegistroCompraFiscalForm, TipoImpuestoForm, configurar_campo_fecha
from .importadores import importar_libro_compras_desde_excel
from .forms import RegistrarLoteInventarioForm
from .mobile_presentation import preparar_historial_factura_mobile
from .lotes import LOT_DUPLICATE_MESSAGE, parse_vencimiento_lote_rapido
from .inventario_edicion import ajustar_inventario_factura_editada
from .edicion_lineas import preparar_lineas_factura_emitida
from contabilidad.models import AsientoContable, ClasificacionCompraFiscal, CuentaFinanciera, bloquear_empresas_contables, validar_fecha_contable_abierta
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError, enviar_documento_whatsapp, subir_documento_whatsapp

logger = logging.getLogger(__name__)

EMPRESAS_COSTO_REAL_INVENTARIO = {"hospital_mia", "medical_spa"}
EMPRESAS_CONTROL_LOTES_FEFO = {
    "hospital_mia",
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
}
EMPRESAS_PAGO_MIXTO_PREDETERMINADO = {
    "hospital_mia",
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
}


def _empresa_muestra_costo_real_inventario(empresa):
    return bool(empresa and empresa.slug in EMPRESAS_COSTO_REAL_INVENTARIO)


def _empresa_usa_pago_mixto_predeterminado(empresa):
    return bool(empresa and empresa.slug in EMPRESAS_PAGO_MIXTO_PREDETERMINADO)


def _registrar_cambio_costo_real(producto, costo_anterior, usuario):
    anterior = Decimal(costo_anterior or 0).quantize(Decimal("0.0001"))
    nuevo = Decimal(producto.costo_real_inventario or 0).quantize(Decimal("0.0001"))
    if anterior == nuevo:
        return
    HistorialCostoRealProducto.objects.create(
        empresa=producto.empresa,
        producto=producto,
        costo_anterior=anterior,
        costo_nuevo=nuevo,
        usuario=usuario if getattr(usuario, "is_authenticated", False) else None,
    )

POS_CLIENTE_OBLIGATORIO_SLUGS = {"hospital_mia", "medical_spa"}
POS_BUSQUEDA_CLIENTES_SLUGS = {
    "hospital_mia",
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
}
CAJA_EXCLUYE_FACTURAS_ANULADAS_SLUGS = {"hospital_mia", "medical_spa"}
USUARIOS_DUENOS_ELIMINAN_COMPRAS_ANULADAS = {"dannyvarela25"}
CORREOS_DUENOS_ELIMINAN_COMPRAS_ANULADAS = {"dannyvarela25@gmail.com"}


def _usuario_puede_eliminar_compra_anulada(usuario):
    username = (getattr(usuario, "username", "") or "").strip().lower()
    email = (getattr(usuario, "email", "") or "").strip().lower()
    return bool(
        getattr(usuario, "is_authenticated", False)
        and (
            username in USUARIOS_DUENOS_ELIMINAN_COMPRAS_ANULADAS
            or email in CORREOS_DUENOS_ELIMINAN_COMPRAS_ANULADAS
        )
    )


def _precios_incluyen_impuesto(empresa):
    debe_incluir = empresa.slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO
    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(
        empresa=empresa,
        defaults={"precios_incluyen_impuesto": debe_incluir},
    )
    if configuracion.precios_incluyen_impuesto != debe_incluir:
        configuracion.precios_incluyen_impuesto = debe_incluir
        configuracion.save(update_fields=["precios_incluyen_impuesto", "fecha_actualizacion"])
    return debe_incluir


def _empresa_permite_cotizaciones(empresa):
    return bool(
        empresa
        and empresa.tiene_modulo_activo("facturacion")
        and empresa.tiene_modulo_activo("cotizaciones")
    )


def _exigir_empresa_cotizaciones(empresa):
    if not _empresa_permite_cotizaciones(empresa):
        raise Http404("Modulo de cotizaciones no habilitado para esta empresa.")


def _empresa_usa_cierre_caja(empresa):
    return bool(
        empresa.tiene_modulo_activo("punto_venta")
        or ConfiguracionAvanzadaEmpresa.para_empresa(empresa).usa_cierre_caja
    )


def _puede_ver_historial_cierres(request, empresa):
    if empresa.slug != "hospital_mia":
        return True
    usuario = request.user
    return bool(usuario.is_superuser or usuario.es_administrador_empresa)


def _fecha_caja_desde_parametro(valor):
    if isinstance(valor, date):
        return valor
    try:
        return datetime.strptime(str(valor), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return timezone.localdate()


def _monto_neto_caja_pago(pago, excluir_anuladas=False):
    monto = Decimal(pago.monto or 0)
    if excluir_anuladas and pago.factura.estado == "anulada":
        return Decimal("0.00")
    return monto


def _total_neto_caja(pagos):
    return sum((Decimal(getattr(pago, "monto_neto_caja", pago.monto) or 0) for pago in pagos), Decimal("0.00"))


def _preparar_pagos_caja(pagos, empresa=None):
    pagos_preparados = list(pagos)
    excluir_anuladas = bool(empresa and empresa.slug in CAJA_EXCLUYE_FACTURAS_ANULADAS_SLUGS)
    for pago in pagos_preparados:
        pago.es_anulacion_caja = pago.factura.estado == "anulada"
        pago.anulacion_no_suma_caja = excluir_anuladas and pago.es_anulacion_caja
        pago.monto_neto_caja = _monto_neto_caja_pago(pago, excluir_anuladas=excluir_anuladas)
    return pagos_preparados


def _desglose_metodo_caja(pagos, metodo_pago):
    pagos_metodo = [pago for pago in pagos if pago.metodo == metodo_pago]
    ventas = sum((Decimal(pago.monto or 0) for pago in pagos_metodo if not pago.anulacion_no_suma_caja), Decimal("0.00"))
    anulaciones = sum((Decimal(pago.monto or 0) for pago in pagos_metodo if pago.anulacion_no_suma_caja), Decimal("0.00"))
    return {
        "ventas": ventas,
        "anulaciones": anulaciones,
        "neto": ventas,
        "cantidad": len(pagos_metodo),
        "cantidad_anulaciones": sum(1 for pago in pagos_metodo if pago.es_anulacion_caja),
    }


def _cuentas_financieras_activas_para_pago(empresa):
    from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi

    modo_catalogo_rumi = usa_catalogo_rumi(empresa)
    if not modo_catalogo_rumi:
        asegurar_cuentas_financieras_base_honduras(empresa)
    cuentas = CuentaFinanciera.objects.filter(
        empresa=empresa,
        activa=True,
    ).select_related("cuenta_contable").order_by("nombre")
    if modo_catalogo_rumi:
        return cuentas.filter(
            cuenta_contable__empresa=empresa,
            cuenta_contable__activa=True,
            cuenta_contable__acepta_movimientos=True,
        )
    if not cuentas.exists():
        cargar_catalogo_base_honduras(empresa)
        cuentas = CuentaFinanciera.objects.filter(
            empresa=empresa,
            activa=True,
        ).select_related("cuenta_contable").order_by("nombre")
    return cuentas


def _avisar_configuracion_cuentas_financieras_rumi(request, empresa, cuentas):
    from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi

    modo_catalogo_rumi = usa_catalogo_rumi(empresa)
    if modo_catalogo_rumi and not cuentas.exists():
        messages.warning(
            request,
            "RUMI no tiene una caja o cuenta financiera activa enlazada a su catálogo. "
            "Configure las cuentas financieras en Contabilidad antes de registrar cobros o pagos.",
        )
    return modo_catalogo_rumi


def _form_data_pago_por_defecto(cuentas_financieras):
    cuenta = cuentas_financieras.first()
    return {
        "cuenta_financiera": str(cuenta.id) if cuenta else "",
        "porcentaje_comision": "0.00",
        "monto_comision": "0.00",
        "proveedor_comision": "",
        "comision_retenida_cliente": False,
    }


def _base_comision_pago(factura, base_aplicada):
    """Define la base comercial usada para calcular la comision del proveedor."""
    if factura and factura.empresa.slug == "digital_planning":
        return Decimal(factura.total or 0).quantize(Decimal("0.01"))
    return Decimal(base_aplicada or 0).quantize(Decimal("0.01"))


def _datos_comision_pago(payload, empresa, base_comision, factura=None):
    porcentaje_raw = str(payload.get("porcentaje_comision", "") or "").strip()
    proveedor_id = str(payload.get("proveedor_comision", "") or "").strip()
    try:
        porcentaje = Decimal(porcentaje_raw or "0").quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValidationError("El porcentaje de comision no es valido.") from exc
    if porcentaje < 0 or porcentaje > 100:
        raise ValidationError("El porcentaje de comision debe estar entre 0 y 100.")
    if payload.get('comision_retenida_cliente') in ('on', '1', 'true', True):
        if empresa.slug != 'digital_planning':
            raise ValidationError('La comisión retenida por el cliente está disponible solo para Digital Planning.')
        if porcentaje <= 0:
            raise ValidationError('Indica un porcentaje de comisión mayor que cero para compensarla.')
    if porcentaje == 0:
        return None, Decimal("0.00"), Decimal("0.00")
    proveedor = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True, id=proveedor_id).first()
    if not proveedor:
        raise ValidationError("Selecciona el proveedor al que se pagara la comision.")
    base = _base_comision_pago(factura, base_comision)
    monto = (base * porcentaje / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return proveedor, porcentaje, monto


def _cuenta_financiera_por_defecto(cuentas_financieras, metodo=None):
    if metodo == "efectivo":
        return cuentas_financieras.filter(tipo="caja").first() or cuentas_financieras.first()
    if metodo == "tarjeta":
        return cuentas_financieras.filter(tipo="banco").first() or cuentas_financieras.first()
    return cuentas_financieras.filter(tipo="banco").first() or cuentas_financieras.first()


def _parsear_decimal_pago(valor, etiqueta):
    if valor in (None, ""):
        return Decimal("0.00")
    try:
        return Decimal(str(valor)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError(f"El valor de {etiqueta} no es valido.") from exc


def _pagos_mixtos_desde_payload(pagos_payload, cuentas_financieras):
    pagos_validos = []
    total_pago = Decimal("0.00")
    etiquetas = {
        "efectivo": "Efectivo",
        "tarjeta": "Tarjeta",
        "transferencia": "Transferencia",
    }

    for pago_payload in pagos_payload or []:
        metodo_mixto = (pago_payload.get("metodo") or "").strip()
        if metodo_mixto not in etiquetas:
            continue

        etiqueta = etiquetas[metodo_mixto]
        monto_decimal = _parsear_decimal_pago(pago_payload.get("monto"), f"monto de {etiqueta}")
        if monto_decimal <= 0:
            continue

        cuenta_id = pago_payload.get("cuenta_financiera")
        cuenta_mixta = cuentas_financieras.filter(id=cuenta_id).first() or _cuenta_financiera_por_defecto(cuentas_financieras, metodo_mixto)
        if not cuenta_mixta:
            raise ValidationError(f"Selecciona la cuenta financiera para {etiqueta}.")

        referencia_mixta = (pago_payload.get("referencia") or "").strip()
        total_pago += monto_decimal
        pagos_validos.append((metodo_mixto, monto_decimal, referencia_mixta, cuenta_mixta))

    return pagos_validos, total_pago


def _pagos_mixtos_desde_post(post_data, cuentas_financieras):
    pagos_payload = [
        {
            "metodo": "efectivo",
            "monto": post_data.get("monto_efectivo", "").strip(),
            "cuenta_financiera": post_data.get("cuenta_efectivo"),
            "referencia": post_data.get("referencia_efectivo", "").strip(),
        },
        {
            "metodo": "tarjeta",
            "monto": post_data.get("monto_tarjeta", "").strip(),
            "cuenta_financiera": post_data.get("cuenta_tarjeta"),
            "referencia": post_data.get("referencia_tarjeta", "").strip(),
        },
        {
            "metodo": "transferencia",
            "monto": post_data.get("monto_transferencia", "").strip(),
            "cuenta_financiera": post_data.get("cuenta_transferencia"),
            "referencia": post_data.get("referencia_transferencia", "").strip(),
        },
    ]
    return _pagos_mixtos_desde_payload(pagos_payload, cuentas_financieras)


def _empresa_factura_solo_contado(empresa):
    return bool(empresa and empresa.slug in EMPRESAS_FACTURACION_SOLO_CONTADO)


def _forzar_factura_emitida_si_contado(post_data, empresa):
    post_data = post_data.copy()
    if _empresa_factura_solo_contado(empresa):
        post_data["estado"] = "emitida"
    return post_data


def _asegurar_pago_contado_factura(factura, usuario=None, referencia=None):
    if not factura or not _empresa_factura_solo_contado(factura.empresa):
        return None
    if factura.estado != "emitida":
        return None

    factura.actualizar_estado_pago()
    saldo = Decimal(factura.saldo_pendiente or 0).quantize(Decimal("0.01"))
    if saldo <= 0:
        return None

    cuentas_financieras = _cuentas_financieras_activas_para_pago(factura.empresa)
    cuenta_financiera = _cuenta_financiera_por_defecto(cuentas_financieras, "efectivo")
    pago = PagoFactura.objects.create(
        factura=factura,
        fecha=factura.fecha_emision or timezone.now().date(),
        monto=saldo,
        metodo="efectivo",
        referencia=(referencia or f"Contado automatico {factura.numero_factura or factura.id}")[:100],
        cuenta_financiera=cuenta_financiera,
        cajero=usuario if getattr(usuario, "is_authenticated", False) else None,
    )
    registrar_asiento_pago_cliente(pago)
    factura.actualizar_estado_pago()
    return pago


def _empresa_usa_perfil_farmaceutico(empresa):
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    return bool(
        empresa.tiene_modulo_activo("clinica_medica")
        and config.usa_inventario_farmaceutico
    )


def _empresa_usa_control_lotes_fefo(empresa):
    return bool(empresa and empresa.slug in EMPRESAS_CONTROL_LOTES_FEFO)


def _empresa_usa_inventario_por_lotes(empresa):
    return _empresa_usa_control_lotes_fefo(empresa) or _empresa_usa_perfil_farmaceutico(empresa)


# =====================================================
# DASHBOARD
# =====================================================


def _parsear_fecha_latam(valor):
    if isinstance(valor, date):
        return valor
    valor = (valor or "").strip()
    if not valor:
        return None
    for formato in DATE_INPUT_FORMATS_LATAM:
        try:
            return datetime.strptime(valor, formato).date()
        except ValueError:
            continue
    return None

@login_required
def facturacion_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    return render(request, "facturacion/dashboard_modulo_cxp_premium.html", {
        "empresa": empresa,
    })


@login_required
def configuracion_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    precios_incluyen_impuesto = _precios_incluyen_impuesto(empresa)
    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(
        empresa=empresa,
        defaults={"precios_incluyen_impuesto": precios_incluyen_impuesto},
    )
    permite_plantilla_notas_extensas = _empresa_permite_plantilla_notas_extensas(empresa)
    permite_plantilla_independiente = _empresa_permite_plantilla_independiente(empresa)
    permite_plantilla_amkt = _empresa_permite_plantilla_amkt(empresa)
    form = ConfiguracionFacturacionEmpresaForm(
        request.POST or None,
        instance=configuracion,
        permite_plantilla_notas_extensas=permite_plantilla_notas_extensas,
        permite_plantilla_independiente=permite_plantilla_independiente,
    )

    if request.method == "POST" and form.is_valid():
        configuracion = form.save(commit=False)
        configuracion.empresa = empresa
        configuracion.precios_incluyen_impuesto = precios_incluyen_impuesto
        configuracion.save()
        messages.success(request, "Configuracion de facturacion actualizada correctamente.")
        return redirect("configuracion_facturacion", empresa_slug=empresa.slug)

    return render(request, "facturacion/configuracion_facturacion.html", {
        "empresa": empresa,
        "form": form,
        "configuracion": configuracion,
        "permite_plantilla_notas_extensas": permite_plantilla_notas_extensas,
        "permite_plantilla_independiente": permite_plantilla_independiente,
        "permite_plantilla_amkt": permite_plantilla_amkt,
        "precios_incluyen_impuesto": precios_incluyen_impuesto,
    })


@login_required
def facturas_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    q = request.GET.get("q", "").strip()
    facturas = Factura.objects.filter(empresa=empresa).select_related('cliente').order_by('-fecha_creacion')

    if q:
        facturas = facturas.filter(
            Q(cliente__nombre__icontains=q) |
            Q(numero_factura__icontains=q)
        )

    resumen = {
        "total_documentos": facturas.count(),
        "borradores": facturas.filter(estado='borrador').count(),
        "por_cobrar": facturas.filter(estado_pago__in=['pendiente', 'parcial']).count(),
        "monto_total": sum((factura.total for factura in facturas), Decimal('0.00')),
    }

    factura_editada = None
    if empresa.slug == "iss":
        factura_editada_id = request.session.pop(f"factura_editada_pdf_{empresa.pk}", None)
        if factura_editada_id:
            factura_editada = Factura.objects.filter(empresa=empresa, pk=factura_editada_id).first()

    return render(request, "facturacion/facturas_premium.html", {
        "factura_editada": factura_editada,
        "empresa": empresa,
        "facturas": facturas,
        "resumen": resumen,
        "q": q,
        "clientes_sugeridos": Cliente.objects.filter(empresa=empresa).order_by('nombre').values_list('nombre', flat=True).distinct(),
        "permite_gestion_fiscal_historica": config_avanzada.permite_gestion_fiscal_historica,
    })


def _guardar_venta_pos(empresa, usuario, payload, *, productos_qs, impuesto_default,
                       cuentas_financieras, modo_catalogo_rumi, cliente_obligatorio,
                       precios_incluyen_impuesto):
    """Proceso POS original compartido; sin otra emision fiscal."""
    items = payload.get("items") or []
    metodo = (payload.get("metodo") or "efectivo").strip()
    cuenta_id = payload.get("cuenta_financiera")
    referencia = (payload.get("referencia") or "").strip()
    monto_recibido_raw = payload.get("monto_recibido")
    pagos_mixtos_payload = payload.get("pagos_mixtos") or []
    usa_pago_mixto_pos = bool(payload.get("usa_pago_mixto") and pagos_mixtos_payload)
    cliente_id = payload.get("cliente_id")
    fecha_venta_raw = (payload.get("fecha") or "").strip()
    fecha_venta = _parsear_fecha_latam(fecha_venta_raw) if fecha_venta_raw else timezone.localdate()

    if modo_catalogo_rumi and not cuentas_financieras.exists():
        raise ValidationError(
            "Configure una caja o cuenta financiera de RUMI enlazada a su catálogo antes de cobrar esta venta."
        )
    if fecha_venta_raw and not fecha_venta:
        raise ValidationError("Selecciona una fecha de factura valida.")
    if not usa_pago_mixto_pos and metodo not in dict(PagoFactura.METODOS):
        raise ValidationError("Selecciona un metodo de pago valido.")
    if not impuesto_default and any(not p.impuesto_predeterminado_id for p in productos_qs):
        raise ValidationError("Configura al menos un impuesto activo antes de usar el punto de venta.")
    if not items:
        raise ValidationError("Agrega al menos un producto al carrito.")
    if cliente_obligatorio and not cliente_id:
        raise ValidationError("Selecciona o crea el cliente antes de cobrar esta venta.")

    pagos_mixtos_validos = []
    total_pago_mixto = Decimal("0.00")
    cuenta_financiera = None
    if usa_pago_mixto_pos:
        pagos_mixtos_validos, total_pago_mixto = _pagos_mixtos_desde_payload(pagos_mixtos_payload, cuentas_financieras)
        if not pagos_mixtos_validos:
            raise ValidationError("Ingresa al menos un monto valido para el pago mixto.")
    else:
        cuenta_financiera = cuentas_financieras.filter(id=cuenta_id).first() or _cuenta_financiera_por_defecto(cuentas_financieras, metodo)
        if not cuenta_financiera:
            raise ValidationError("Configura una caja o cuenta bancaria activa para cobrar en punto de venta.")

    producto_ids = []
    for item in items:
        try:
            producto_ids.append(int(item.get("producto_id")))
        except (TypeError, ValueError):
            raise ValidationError("El carrito contiene un producto invalido.")

    productos = {producto.id: producto for producto in productos_qs.filter(id__in=producto_ids)}
    lineas_preparadas = []
    for item in items:
        producto_id = int(item.get("producto_id"))
        producto = productos.get(producto_id)
        if not producto:
            raise ValidationError("Uno de los productos del carrito ya no esta disponible.")
        cantidad = Decimal(str(item.get("cantidad") or "0")).quantize(Decimal("0.01"))
        precio_unitario = Decimal(str(item.get("precio_unitario") or producto.precio)).quantize(Decimal("0.01"))
        if cantidad <= 0:
            raise ValidationError(f"La cantidad de {producto.nombre} debe ser mayor que cero.")
        if precio_unitario < 0:
            raise ValidationError(f"El precio de {producto.nombre} no puede ser negativo.")
        impuesto = producto.impuesto_predeterminado or impuesto_default
        if not impuesto:
            raise ValidationError(f"El producto {producto.nombre} no tiene impuesto asignado.")
        lineas_preparadas.append({
            "producto": producto,
            "cantidad": cantidad,
            "precio_unitario": precio_unitario,
            "impuesto": impuesto,
            "comentario": (item.get("comentario") or "").strip(),
        })
    regalos_promocion, promocion_pos = _calcular_regalos_promocion_pos(
        empresa,
        lineas_preparadas,
        fecha_venta,
        payload.get("promocion_regalos") or [],
    )

    with transaction.atomic():
        cliente = None
        if cliente_id:
            cliente = Cliente.objects.filter(empresa=empresa, id=cliente_id, activo=True).first()
        if cliente_obligatorio and not cliente:
            raise ValidationError("El cliente seleccionado ya no esta disponible. Vuelve a buscarlo o crealo nuevamente.")
        if not cliente:
            cliente = Cliente.objects.filter(
                empresa=empresa,
                nombre__iexact="Consumidor Final",
            ).first()
            if not cliente:
                cliente = Cliente.objects.create(
                    empresa=empresa,
                    nombre="Consumidor Final",
                    rtn="",
                    ciudad=empresa.ciudad or "",
                )
        asegurar_cuenta_contable_cliente(cliente)

        factura = Factura.objects.create(
            empresa=empresa,
            cliente=cliente,
            vendedor=usuario,
            estado="emitida",
            fecha_emision=fecha_venta,
            fecha_vencimiento=fecha_venta,
            moneda="HNL",
            tipo_cambio=Decimal("1.0000"),
        )

        lineas = [
            LineaFactura(
                factura=factura,
                producto=linea["producto"],
                cantidad=linea["cantidad"],
                precio_unitario=linea["precio_unitario"],
                impuesto=linea["impuesto"],
                precio_incluye_impuesto=precios_incluyen_impuesto,
                comentario=linea["comentario"],
            )
            for linea in lineas_preparadas
        ]
        if promocion_pos and regalos_promocion:
            for producto_id, cantidad_gratis in regalos_promocion.items():
                if cantidad_gratis <= 0:
                    continue
                producto = Producto.objects.filter(
                    empresa=empresa,
                    activo=True,
                    eliminado=False,
                    tipo_item="producto",
                    id=producto_id,
                ).first()
                if not producto:
                    continue
                impuesto = producto.impuesto_predeterminado or impuesto_default
                lineas.append(LineaFactura(
                    factura=factura,
                    producto=producto,
                    cantidad=cantidad_gratis,
                    precio_unitario=producto.precio,
                    impuesto=impuesto,
                    precio_incluye_impuesto=precios_incluyen_impuesto,
                    descuento_porcentaje=Decimal("100.00"),
                    comentario=f"{promocion_pos.nombre}: unidad gratis aplicada automaticamente.",
                ))
        for linea in lineas:
            linea.save()

        _validar_stock_disponible_para_lineas(lineas)
        _actualizar_totales_factura(factura)
        _registrar_salida_factura(factura, usuario=usuario)
        registrar_asiento_factura_emitida(factura)

        monto_recibido = None
        cambio = Decimal("0.00")
        if usa_pago_mixto_pos:
            total_pago_mixto = total_pago_mixto.quantize(Decimal("0.01"))
            total_factura = Decimal(factura.total_documento_ajustado or factura.total or 0).quantize(Decimal("0.01"))
            if total_pago_mixto != total_factura:
                raise ValidationError("La suma de los pagos mixtos debe ser igual al total de la venta.")
        elif metodo == "efectivo" and monto_recibido_raw not in (None, ""):
            monto_recibido = Decimal(str(monto_recibido_raw)).quantize(Decimal("0.01"))
            if monto_recibido < factura.total_documento_ajustado:
                raise ValidationError("El efectivo recibido es menor que el total de la venta.")
            cambio = monto_recibido - factura.total_documento_ajustado

        referencia_pago = referencia or f"POS {factura.numero_factura or factura.id}"
        if monto_recibido is not None:
            referencia_pago = (
                f"{referencia_pago} | Recibido L. {monto_recibido:.2f} | Cambio L. {cambio:.2f}"
            )[:100]

        pagos_creados = []
        if usa_pago_mixto_pos:
            for metodo_mixto, monto_decimal, referencia_mixta, cuenta_mixta in pagos_mixtos_validos:
                pago = PagoFactura.objects.create(
                    factura=factura,
                    fecha=fecha_venta,
                    monto=monto_decimal,
                    metodo=metodo_mixto,
                    referencia=(referencia_mixta or referencia_pago)[:100],
                    cuenta_financiera=cuenta_mixta,
                    cajero=usuario,
                )
                registrar_asiento_pago_cliente(pago)
                pagos_creados.append(pago)
        else:
            pago = PagoFactura.objects.create(
                factura=factura,
                fecha=fecha_venta,
                monto=factura.total_documento_ajustado,
                metodo=metodo,
                referencia=referencia_pago,
                cuenta_financiera=cuenta_financiera,
                cajero=usuario,
            )
            registrar_asiento_pago_cliente(pago)
            pagos_creados.append(pago)

    return factura, pagos_creados, cambio


@login_required
def punto_venta(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    permite_imprimir = puede_imprimir_facturas(request.user, empresa)
    precios_incluyen_impuesto = _precios_incluyen_impuesto(empresa)
    solicitud_pos_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    if not empresa.tiene_modulo_activo("punto_venta"):
        if solicitud_pos_ajax:
            return JsonResponse(
                {"ok": False, "error": "El modulo Punto de Venta no esta activo para esta empresa."},
                status=403,
            )
        messages.error(request, "El modulo Punto de Venta no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)

    productos_qs = (
        Producto.objects.filter(empresa=empresa, activo=True, eliminado=False)
        .select_related("impuesto_predeterminado", "inventario")
        .order_by("nombre")
    )
    impuestos_qs = TipoImpuesto.objects.filter(activo=True).order_by("nombre")
    impuesto_default = impuestos_qs.first()
    cuentas_financieras = _cuentas_financieras_activas_para_pago(empresa)
    modo_catalogo_rumi = _avisar_configuracion_cuentas_financieras_rumi(
        request, empresa, cuentas_financieras,
    )
    cliente_obligatorio = _pos_cliente_obligatorio(empresa)
    bodegas_pos = []
    if empresa.slug in POS_CLIENTE_OBLIGATORIO_SLUGS:
        bodegas_pos = list(
            BodegaInventario.objects.filter(
                empresa=empresa,
                activa=True,
            ).order_by("tipo", "nombre")
        )
        if not bodegas_pos:
            bodegas_pos = list(_asegurar_bodegas_farmaceuticas(empresa).values())

    if request.method == "POST":
        try:
            payload = json.loads(request.POST.get("payload") or "{}")
        except json.JSONDecodeError:
            payload = {}

        try:
            factura, pagos_creados, cambio = _guardar_venta_pos(
                empresa, request.user, payload, productos_qs=productos_qs,
                impuesto_default=impuesto_default, cuentas_financieras=cuentas_financieras,
                modo_catalogo_rumi=modo_catalogo_rumi, cliente_obligatorio=cliente_obligatorio,
                precios_incluyen_impuesto=precios_incluyen_impuesto,
            )
            recibos_numero = [
                pago.recibo.numero_recibo
                for pago in pagos_creados
                if hasattr(pago, "recibo")
            ]
            recibo_numero = ", ".join(recibos_numero) or "sin numero"
            if solicitud_pos_ajax:
                return JsonResponse({
                    "ok": True,
                    "mensaje": "Venta cobrada y facturada correctamente.",
                    "factura_id": factura.id,
                    "numero_factura": factura.numero_factura,
                    "numero_recibo": recibo_numero,
                    "total": f"{factura.total:.2f}",
                    "cambio": f"{cambio:.2f}",
                    "factura_url": reverse("ver_factura", args=[empresa.slug, factura.id]),
                    "ticket_url": reverse("imprimir_factura_pos", args=[empresa.slug, factura.id]) if permite_imprimir else None,
                    "whatsapp_url": reverse("pos_enviar_factura_whatsapp", args=[empresa.slug, factura.id]),
                })
            messages.success(
                request,
                f"Venta POS registrada. Factura {factura.numero_factura}; recibo {recibo_numero}; total L. {factura.total:.2f}.",
            )
            return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)
        except (InvalidOperation, ValueError) as exc:
            if solicitud_pos_ajax:
                return JsonResponse(
                    {"ok": False, "error": f"No se pudo registrar la venta: {exc}"},
                    status=400,
                )
            messages.error(request, f"No se pudo registrar la venta: {exc}")
        except ValidationError as exc:
            if solicitud_pos_ajax:
                return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
            messages.error(request, "; ".join(exc.messages))
        except Exception as exc:
            logger.exception("Error registrando venta POS para empresa %s", empresa.id)
            if solicitud_pos_ajax:
                return JsonResponse(
                    {"ok": False, "error": "No se pudo completar la venta. Revisa la configuracion fiscal y vuelve a intentar."},
                    status=500,
                )
            messages.error(request, f"No se pudo registrar la venta POS: {exc}")

    productos_payload = [_pos_producto_payload(producto, impuesto_default) for producto in productos_qs]
    impuestos_payload = [
        {
            "id": impuesto.id,
            "nombre": impuesto.nombre,
            "porcentaje": float(impuesto.porcentaje or Decimal("0.00")),
        }
        for impuesto in impuestos_qs
    ]
    clientes_payload = [
        _pos_cliente_payload(cliente)
        for cliente in Cliente.objects.filter(empresa=empresa, activo=True)
        .exclude(nombre__iexact="Consumidor Final")
        .order_by("nombre")[:250]
    ]
    promocion_pos_payload = _promocion_pos_payload(empresa, timezone.localdate())

    return render(request, "facturacion/punto_venta.html", {
        "empresa": empresa,
        "productos_payload": productos_payload,
        "impuestos_payload": impuestos_payload,
        "clientes_payload": clientes_payload,
        "bodegas_payload": [_pos_bodega_payload(bodega) for bodega in bodegas_pos],
        "promocion_pos_payload": promocion_pos_payload,
        "productos_count": len(productos_payload),
        "cuentas_financieras": cuentas_financieras,
        "fecha_hoy": timezone.localdate().strftime("%Y-%m-%d"),
        "metodos_pago": PagoFactura.METODOS,
        "cliente_obligatorio": cliente_obligatorio,
        "permite_imprimir": permite_imprimir,
        "precios_incluyen_impuesto": precios_incluyen_impuesto,
        "phone_prefix_choices": PHONE_PREFIX_CHOICES,
    })


@login_required
def configurar_promocion_pos(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not empresa.tiene_modulo_activo("punto_venta"):
        messages.error(request, "El modulo de punto de venta no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)

    promocion = PromocionPuntoVenta.objects.filter(empresa=empresa).order_by("-activa", "-fecha_actualizacion").first()
    if not promocion:
        promocion = PromocionPuntoVenta.objects.create(
            empresa=empresa,
            nombre="Promocion 3 + 1 gratis",
            cantidad_pagada=3,
            cantidad_gratis=1,
        )
    productos = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        eliminado=False,
        tipo_item="producto",
    ).order_by("nombre")
    productos_seleccionados = set(
        promocion.productos_configurados.filter(activo=True).values_list("producto_id", flat=True)
    )

    if request.method == "POST":
        form = PromocionPuntoVentaForm(request.POST, instance=promocion)
        productos_post = {
            int(producto_id)
            for producto_id in request.POST.getlist("productos")
            if str(producto_id).isdigit()
        }
        productos_validos = set(productos.filter(id__in=productos_post).values_list("id", flat=True))
        if form.is_valid():
            promocion = form.save()
            ProductoPromocionPuntoVenta.objects.filter(promocion=promocion).exclude(
                producto_id__in=productos_validos
            ).update(activo=False)
            for producto_id in productos_validos:
                ProductoPromocionPuntoVenta.objects.update_or_create(
                    promocion=promocion,
                    producto_id=producto_id,
                    defaults={"activo": True},
                )
            messages.success(request, "Promocion de punto de venta actualizada correctamente.")
            return redirect("configurar_promocion_pos", empresa_slug=empresa.slug)
    else:
        form = PromocionPuntoVentaForm(instance=promocion)

    return render(request, "facturacion/promociones_pos.html", {
        "empresa": empresa,
        "form": form,
        "promocion": promocion,
        "productos": productos,
        "productos_seleccionados": productos_seleccionados,
    })


@login_required
def pos_buscar_clientes(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if empresa.slug not in POS_BUSQUEDA_CLIENTES_SLUGS:
        return JsonResponse({"ok": False, "error": "La busqueda rapida POS no esta activa para esta empresa."}, status=403)

    termino = request.GET.get("q", "")
    clientes = [_pos_cliente_payload(cliente) for cliente in _buscar_clientes_pos(empresa, termino)]
    return JsonResponse({"ok": True, "clientes": clientes})


@login_required
@require_POST
def pos_crear_cliente_rapido(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if empresa.slug not in POS_CLIENTE_OBLIGATORIO_SLUGS:
        return JsonResponse({"ok": False, "error": "La creacion rapida POS no esta activa para esta empresa."}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        payload = {}

    nombre = (payload.get("nombre") or "").strip()
    rtn = (payload.get("rtn") or "").strip()
    prefijo_telefono = normalize_phone_prefix(payload.get("prefijo_telefono"))
    prefijo_whatsapp = normalize_phone_prefix(payload.get("prefijo_whatsapp") or prefijo_telefono)
    telefono = apply_phone_prefix(payload.get("telefono"), prefijo_telefono)
    correo = (payload.get("correo") or "").strip().lower()
    telefono_whatsapp = apply_phone_prefix(payload.get("telefono_whatsapp") or telefono, prefijo_whatsapp)
    ciudad = (payload.get("ciudad") or empresa.ciudad or "").strip()
    direccion = (payload.get("direccion") or "").strip()
    fecha_nacimiento = _parsear_fecha_latam(payload.get("fecha_nacimiento"))

    errores = []
    if not nombre:
        errores.append("Ingresa el nombre del cliente.")
    if not rtn:
        errores.append("Ingresa el numero de identidad o RTN.")
    if not telefono:
        errores.append("Ingresa el numero de telefono.")
    if errores:
        return JsonResponse({"ok": False, "error": " ".join(errores)}, status=400)

    try:
        with transaction.atomic():
            # Serializa las altas rápidas de una misma empresa para que dos cajas
            # no intenten reservar simultáneamente el mismo código contable.
            Empresa.objects.select_for_update().get(pk=empresa.pk)
            cliente = Cliente.objects.create(
                empresa=empresa,
                nombre=nombre,
                rtn=rtn,
                telefono=telefono,
                telefono_whatsapp=telefono_whatsapp,
                correo=correo,
                ciudad=ciudad,
                direccion=direccion,
                fecha_nacimiento=fecha_nacimiento,
                acepta_promociones=bool(payload.get("acepta_promociones", True)),
                canal_preferido=payload.get("canal_preferido") or "whatsapp",
                activo=True,
            )
            asegurar_cuenta_contable_cliente(cliente)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    except IntegrityError:
        logger.exception("Conflicto de integridad creando cliente rápido POS para %s", empresa.slug)
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "No se pudo guardar porque otro cliente o cuenta contable utiliza "
                    "los mismos datos. Verifica el DNI/RTN e intenta nuevamente."
                ),
            },
            status=409,
        )
    except Exception:
        logger.exception("Error creando cliente rápido POS para %s", empresa.slug)
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "El servidor no pudo completar el registro del cliente. "
                    "Intenta nuevamente; si continúa, revisa el registro de errores."
                ),
            },
            status=500,
        )

    return JsonResponse({"ok": True, "cliente": _pos_cliente_payload(cliente)})


def _guardar_producto_rapido_pos(empresa, usuario, payload):
    """Alta rapida POS original compartida con su distribucion de inventario."""
    nombre = (payload.get("nombre") or "").strip()
    codigo = (payload.get("codigo") or "").strip()
    try:
        precio = Decimal(str(payload.get("precio") or "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValidationError("El precio del producto no es valido.")
    if not nombre:
        raise ValidationError("Ingresa el nombre del producto.")
    if precio < 0:
        raise ValidationError("El precio no puede ser negativo.")

    impuesto_default = TipoImpuesto.objects.filter(activo=True).order_by("nombre").first()
    impuesto = impuesto_default
    impuesto_id = payload.get("impuesto_id")
    if impuesto_id:
        impuesto = TipoImpuesto.objects.filter(id=impuesto_id, activo=True).first() or impuesto_default
    if not impuesto:
        raise ValidationError("Configura al menos un impuesto activo antes de crear productos desde POS.")

    distribucion = payload.get("bodegas") or {}
    lote_inicial = (payload.get("lote_inicial") or "").strip()
    fecha_vencimiento = _parsear_fecha_latam(payload.get("vencimiento_lote"))

    with transaction.atomic():
        producto = Producto.objects.create(
            empresa=empresa,
            nombre=nombre,
            codigo=codigo or None,
            tipo_item=payload.get("tipo_item") or "producto",
            unidad_medida=payload.get("unidad_medida") or "unidad",
            precio=precio,
            impuesto_predeterminado=impuesto,
            controla_inventario=bool(payload.get("controla_inventario", True)),
            descripcion=(payload.get("descripcion") or "").strip(),
            activo=True,
        )
        if producto.controla_inventario:
            _obtener_inventario_producto(producto)
            for bodega_id, cantidad_raw in distribucion.items():
                try:
                    cantidad = Decimal(str(cantidad_raw or "0")).quantize(Decimal("0.01"))
                except (InvalidOperation, ValueError):
                    raise ValidationError("Una de las cantidades por bodega no es valida.")
                if cantidad <= 0:
                    continue
                bodega = BodegaInventario.objects.filter(empresa=empresa, activa=True, id=bodega_id).first()
                if not bodega:
                    raise ValidationError("Una de las bodegas seleccionadas ya no esta disponible.")
                _ajustar_existencia_producto_bodega(
                    producto,
                    bodega,
                    cantidad,
                    numero_lote=lote_inicial,
                    fecha_vencimiento=fecha_vencimiento,
                    observacion="Alta rapida de producto desde punto de venta.",
                    usuario=usuario,
                )
            _sincronizar_existencia_general_producto(producto)
    return producto, impuesto_default


@login_required
@require_POST
def pos_crear_producto_rapido(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if empresa.slug not in POS_BUSQUEDA_CLIENTES_SLUGS:
        return JsonResponse({"ok": False, "error": "La creacion rapida POS no esta activa para esta empresa."}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        payload = {}

    try:
        producto, impuesto_default = _guardar_producto_rapido_pos(empresa, request.user, payload)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    except IntegrityError:
        return JsonResponse({"ok": False, "error": "Ya existe un producto con esos datos. Revisa el codigo o nombre."}, status=409)

    return JsonResponse({"ok": True, "producto": _pos_producto_payload(producto, impuesto_default)})


def _compra_proveedor_payload(proveedor):
    return {
        "id": proveedor.id,
        "nombre": proveedor.nombre,
        "condicion_pago": proveedor.condicion_pago,
        "dias_credito": proveedor.dias_credito,
    }


@login_required
@require_POST
def compra_crear_proveedor_rapido(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_purchases import datos_alta_rapida_compra_app, es_alta_rapida_compra_app, respuesta_compras_app

    modo_app = es_alta_rapida_compra_app(request, empresa)

    def responder(datos, status=200):
        respuesta = JsonResponse(datos, status=status)
        return respuesta_compras_app(respuesta) if modo_app else respuesta

    if modo_app:
        try:
            payload = datos_alta_rapida_compra_app(request, empresa, "proveedor")
        except PermissionDenied as exc:
            return responder({"ok": False, "error": str(exc)}, status=403)
        except ValidationError as exc:
            return responder({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    else:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}

    nombre = (payload.get("nombre") or "").strip()
    if not nombre:
        return responder({"ok": False, "error": "Ingresa el nombre del proveedor."}, status=400)

    try:
        dias_credito = int(payload.get("dias_credito") or 0)
    except (TypeError, ValueError):
        dias_credito = 0

    try:
        with transaction.atomic() if modo_app else nullcontext():
            proveedor = Proveedor.objects.create(
                empresa=empresa,
                nombre=nombre,
                rtn=(payload.get("rtn") or "").strip() or None,
                contacto=(payload.get("contacto") or "").strip(),
                telefono=(payload.get("telefono") or "").strip(),
                correo=(payload.get("correo") or "").strip().lower(),
                ciudad=(payload.get("ciudad") or "").strip(),
                condicion_pago=payload.get("condicion_pago") or "contado",
                dias_credito=dias_credito if dias_credito > 0 else 0,
                activo=True,
            )
    except ValidationError as exc:
        if not modo_app:
            raise
        return responder({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    except Exception:
        if not modo_app:
            raise
        logger.exception("No se pudo crear el proveedor desde la compra móvil en empresa %s.", empresa.pk)
        return responder({"ok": False, "error": "No se pudo crear el proveedor. Revise los datos e intente de nuevo."}, status=500)
    return responder({"ok": True, "proveedor": _compra_proveedor_payload(proveedor)})


@login_required
@require_POST
def compra_crear_producto_rapido(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_purchases import datos_alta_rapida_compra_app, es_alta_rapida_compra_app, respuesta_compras_app

    modo_app = es_alta_rapida_compra_app(request, empresa)

    def responder(datos, status=200):
        respuesta = JsonResponse(datos, status=status)
        return respuesta_compras_app(respuesta) if modo_app else respuesta

    if modo_app:
        try:
            payload = datos_alta_rapida_compra_app(request, empresa, "producto")
        except PermissionDenied as exc:
            return responder({"ok": False, "error": str(exc)}, status=403)
        except ValidationError as exc:
            return responder({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    else:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}

    nombre = (payload.get("nombre") or "").strip()
    codigo = (payload.get("codigo") or "").strip()
    try:
        precio = Decimal(str(payload.get("precio") or "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return responder({"ok": False, "error": "El precio de venta no es valido."}, status=400)
    if not nombre:
        return responder({"ok": False, "error": "Ingresa el nombre del producto."}, status=400)
    if precio < 0:
        return responder({"ok": False, "error": "El precio no puede ser negativo."}, status=400)

    impuesto_default = TipoImpuesto.objects.filter(activo=True).order_by("nombre").first()
    impuesto = impuesto_default
    impuesto_id = payload.get("impuesto_id")
    if impuesto_id:
        impuesto = TipoImpuesto.objects.filter(id=impuesto_id, activo=True).first()
        if not modo_app:
            impuesto = impuesto or impuesto_default
    if not impuesto:
        return responder({"ok": False, "error": "Configura al menos un impuesto activo antes de crear productos."}, status=400)

    try:
        with transaction.atomic() if modo_app else nullcontext():
            producto = Producto.objects.create(
                empresa=empresa,
                nombre=nombre,
                codigo=codigo or None,
                tipo_item="producto",
                unidad_medida=payload.get("unidad_medida") or "unidad",
                precio=precio,
                impuesto_predeterminado=impuesto,
                controla_inventario=True,
                activo=True,
            )
            _obtener_inventario_producto(producto)
    except ValidationError as exc:
        return responder({"ok": False, "error": "; ".join(exc.messages)}, status=400)
    except IntegrityError:
        return responder({"ok": False, "error": "Ya existe un producto con esos datos. Revisa el codigo o nombre."}, status=400 if modo_app else 409)
    except Exception:
        if not modo_app:
            raise
        logger.exception("No se pudo crear el producto desde la compra móvil en empresa %s.", empresa.pk)
        return responder({"ok": False, "error": "No se pudo crear el producto. Revise los datos e intente de nuevo."}, status=500)

    return responder({"ok": True, "producto": _pos_producto_payload(producto, impuesto_default)})


@login_required
def prefijo_factura_manual(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    fecha_referencia = _parsear_fecha_latam(request.GET.get("fecha")) or timezone.localdate()

    if not config_avanzada.permite_gestion_fiscal_historica:
        return JsonResponse({"ok": False, "error": "Empresa sin numeracion manual historica."}, status=403)

    factura_tmp = Factura(empresa=empresa, fecha_emision=fecha_referencia)
    cai = factura_tmp._obtener_queryset_cai_factura(
        fecha_referencia=factura_tmp._obtener_fecha_referencia_cai()
    ).first()

    if not cai:
        return JsonResponse({
            "ok": False,
            "prefijo": "",
            "detalle": "No existe un CAI disponible para la fecha seleccionada.",
        })

    prefijo = (
        f"{cai.establecimiento}-"
        f"{cai.punto_emision}-"
        f"{cai.tipo_documento}-"
        f"{str(cai.rango_inicial).zfill(8)[:5]}"
    )
    return JsonResponse({
        "ok": True,
        "prefijo": prefijo,
        "detalle": (
            f"CAI {cai.numero_cai} | Rango {str(cai.rango_inicial).zfill(8)} a "
            f"{str(cai.rango_final).zfill(8)} | Vigencia {cai.fecha_activacion.strftime('%d/%m/%Y')} "
            f"al {cai.fecha_limite.strftime('%d/%m/%Y')}"
        ),
    })


def _redirect_seguro(request, fallback, *args, **kwargs):
    next_url = request.POST.get("next") or request.GET.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect(fallback, *args, **kwargs)


def _recalcular_correlativo_cai_factura(cai_id):
    cai = CAI.objects.select_for_update().get(pk=cai_id)
    maximo_utilizado = cai.rango_inicial - 1

    numeros = (
        Factura.objects.filter(cai_id=cai_id, estado="emitida")
        .exclude(numero_factura__isnull=True)
        .exclude(numero_factura__exact="")
        .values_list("numero_factura", flat=True)
    )

    for numero in numeros:
        coincidencia = Factura.NUMERO_FACTURA_REGEX.match((numero or "").strip())
        if not coincidencia:
            continue
        correlativo = int(coincidencia.group("correlativo"))
        if correlativo > maximo_utilizado:
            maximo_utilizado = correlativo

    if cai.correlativo_actual != maximo_utilizado:
        cai.correlativo_actual = maximo_utilizado
        cai.save(update_fields=["correlativo_actual"])


def _puede_configurar_power_bi(usuario):
    return bool(
        usuario.is_superuser
        or usuario.es_administrador_empresa
    )


def _decimal_reporte(valor):
    return Decimal(str(valor or 0))


def _tasa_factura_reporte(factura):
    from contabilidad.moneda import validar_moneda_tipo_cambio
    return validar_moneda_tipo_cambio(factura.moneda, factura.tipo_cambio)[1]


def _convertir_factura_a_lempiras(factura, valor):
    from contabilidad.moneda import convertir_a_lempiras
    return convertir_a_lempiras(valor, factura.moneda, factura.tipo_cambio)


def _preparar_factura_para_reporte(factura):
    resumen = factura.resumen_fiscal()
    factura.reporte_simbolo = "$" if factura.moneda == "USD" else "L."
    factura.reporte_tasa_cambio = _tasa_factura_reporte(factura)
    factura.reporte_subtotal_hnl = _convertir_factura_a_lempiras(
        factura, factura.subtotal_documento_ajustado
    )
    factura.reporte_impuesto_hnl = _convertir_factura_a_lempiras(
        factura, factura.impuesto_documento_ajustado
    )
    factura.reporte_total_hnl = _convertir_factura_a_lempiras(
        factura, factura.total_documento_ajustado
    )
    factura.reporte_saldo_hnl = _convertir_factura_a_lempiras(
        factura, factura.saldo_pendiente
    )
    for campo in (
        "base_15",
        "isv_15",
        "base_18",
        "isv_18",
        "base_exento",
        "base_exonerado",
        "descuento_total",
    ):
        setattr(
            factura,
            f"reporte_{campo}_hnl",
            _convertir_factura_a_lempiras(factura, resumen.get(campo, 0)),
        )
    return factura


def _preparar_facturas_para_reporte(facturas):
    return [_preparar_factura_para_reporte(factura) for factura in facturas]


def _construir_bi_interno_facturacion(facturas):
    hoy = timezone.localdate()
    inicio_ventana = date(hoy.year, hoy.month, 1) - timedelta(days=150)
    facturas_emitidas = [factura for factura in facturas if factura.estado != "anulada"]

    ventas_por_mes = {}
    clientes = {}
    productos = {}
    estados = {
        "pagado": {"etiqueta": "Pagado", "cantidad": 0, "total": Decimal("0.00")},
        "parcial": {"etiqueta": "Parcial", "cantidad": 0, "total": Decimal("0.00")},
        "pendiente": {"etiqueta": "Pendiente", "cantidad": 0, "total": Decimal("0.00")},
    }

    for factura in facturas_emitidas:
        total_hnl = factura.reporte_total_hnl
        saldo_hnl = factura.reporte_saldo_hnl
        if factura.fecha_emision >= inicio_ventana:
            periodo = factura.fecha_emision.replace(day=1)
            dato_mes = ventas_por_mes.setdefault(
                periodo,
                {"periodo": periodo, "total": Decimal("0.00"), "saldo": Decimal("0.00"), "documentos": 0},
            )
            dato_mes["total"] += total_hnl
            dato_mes["saldo"] += saldo_hnl
            dato_mes["documentos"] += 1

        nombre_cliente = factura.cliente.nombre or "Cliente sin nombre"
        dato_cliente = clientes.setdefault(
            nombre_cliente,
            {"nombre": nombre_cliente, "total": Decimal("0.00"), "documentos": 0},
        )
        dato_cliente["total"] += total_hnl
        dato_cliente["documentos"] += 1

        estado = estados.get(factura.estado_pago, estados["pendiente"])
        estado["cantidad"] += 1
        estado["total"] += total_hnl

        tasa = factura.reporte_tasa_cambio
        for linea in factura.lineas.all():
            nombre_producto = linea.producto.nombre if linea.producto else "Producto sin nombre"
            dato_producto = productos.setdefault(
                nombre_producto,
                {"nombre": nombre_producto, "total": Decimal("0.00"), "cantidad": Decimal("0.00")},
            )
            total_linea = _decimal_reporte(linea.subtotal) + _decimal_reporte(linea.impuesto_monto)
            dato_producto["total"] += (total_linea * tasa).quantize(Decimal("0.01"))
            dato_producto["cantidad"] += _decimal_reporte(linea.cantidad)

    ventas_mensuales = [ventas_por_mes[periodo] for periodo in sorted(ventas_por_mes)]
    max_total_mes = Decimal("0.00")
    for item in ventas_mensuales:
        max_total_mes = max(max_total_mes, item["total"])
    for item in ventas_mensuales:
        item["ancho"] = float((item["total"] / max_total_mes) * 100) if max_total_mes else 0

    top_clientes = sorted(clientes.values(), key=lambda item: item["total"], reverse=True)[:6]
    max_cliente = max((item["total"] for item in top_clientes), default=Decimal("0.00"))
    for item in top_clientes:
        item["ancho"] = float((item["total"] / max_cliente) * 100) if max_cliente else 0

    top_productos = sorted(productos.values(), key=lambda item: item["total"], reverse=True)[:6]
    max_producto = max((item["total"] for item in top_productos), default=Decimal("0.00"))
    for item in top_productos:
        item["ancho"] = float((item["total"] / max_producto) * 100) if max_producto else 0

    estado_cobro = list(estados.values())
    max_estado = max((item["total"] for item in estado_cobro), default=Decimal("0.00"))
    for item in estado_cobro:
        item["ancho"] = float((item["total"] / max_estado) * 100) if max_estado else 0

    return {
        "ventas_mensuales": ventas_mensuales,
        "top_clientes": top_clientes,
        "top_productos": top_productos,
        "estado_cobro": estado_cobro,
    }


def _calcular_variacion_porcentual(actual, anterior):
    actual = actual or Decimal("0.00")
    anterior = anterior or Decimal("0.00")
    if anterior == 0:
        if actual == 0:
            return Decimal("0.00")
        return Decimal("100.00")
    return ((actual - anterior) / anterior) * Decimal("100.00")


def _nombre_archivo_pdf(prefijo, numero_documento, nombre_cliente):
    numero = numero_documento or "sin_numero"
    cliente = slugify(nombre_cliente or "cliente")
    return f"{prefijo}_{numero} ({cliente}).pdf"


def _empresa_permite_plantilla_notas_extensas(empresa):
    identificadores = [
        slugify(empresa.nombre or ""),
        (empresa.slug or "").strip().lower(),
    ]
    return any(
        "digital-planning" in identificador or "diggital-planning" in identificador
        for identificador in identificadores
    )


def _empresa_permite_plantilla_independiente(empresa):
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    return bool(config.permite_plantilla_factura_independiente)


def _empresa_permite_plantilla_amkt(empresa):
    identificador = f"{empresa.slug or ''} {empresa.nombre or ''}".strip().lower()
    return "amkt" in identificador


def _resolver_plantilla_factura(configuracion, empresa, plantilla_forzada=None):
    plantilla_activa = plantilla_forzada or configuracion.plantilla_factura_pdf
    if plantilla_activa == "termica_80mm" and empresa.slug in {"hospital_mia", "medical_spa", "demo_1"}:
        return "facturacion/factura_pdf_termica_80mm.html"
    if plantilla_activa == "ejecutiva_amkt" and _empresa_permite_plantilla_amkt(empresa):
        return "facturacion/factura_pdf_ejecutiva_amkt.html"
    if plantilla_activa == "independiente" and _empresa_permite_plantilla_independiente(empresa):
        return "facturacion/factura_pdf_independiente.html"
    if plantilla_activa == "alternativa":
        return "facturacion/factura_pdf_alternativa.html"
    if plantilla_activa == "notas_extensas" and _empresa_permite_plantilla_notas_extensas(empresa):
        return "facturacion/factura_pdf_notas_extensas.html"
    return "facturacion/factura_pdf.html"


def _obtener_logo_url(empresa):
    if not empresa.logo:
        return None
    try:
        return Path(settings.MEDIA_ROOT, empresa.logo.name).resolve().as_uri()
    except Exception:
        logo_path = os.path.join(settings.MEDIA_ROOT, empresa.logo.name)
        logo_path = logo_path.replace("\\", "/")
        return "file:///" + logo_path


def _resumen_detallado(subtotal_neto, resumen_fiscal):
    subtotal_bruto = subtotal_neto + Decimal(str(resumen_fiscal.get("descuento_total", 0) or 0))
    return {
        "subtotal_bruto": subtotal_bruto,
        "descuento_total": Decimal(str(resumen_fiscal.get("descuento_total", 0) or 0)),
        "subtotal_antes_impuesto": subtotal_neto,
        "base_15": Decimal(str(resumen_fiscal.get("base_15", 0) or 0)),
        "base_18": Decimal(str(resumen_fiscal.get("base_18", 0) or 0)),
        "base_exento": Decimal(str(resumen_fiscal.get("base_exento", 0) or 0)),
        "base_exonerado": Decimal(str(resumen_fiscal.get("base_exonerado", 0) or 0)),
        "isv_15": Decimal(str(resumen_fiscal.get("isv_15", 0) or 0)),
        "isv_18": Decimal(str(resumen_fiscal.get("isv_18", 0) or 0)),
    }


def _filtrar_facturas_reporte(empresa, params):
    facturas = Factura.objects.filter(empresa=empresa).select_related("cliente").prefetch_related("lineas", "lineas__impuesto")

    if empresa.slug == "demo_1":
        from .reportes_demo import filter_invoices
        return filter_invoices(empresa, params, facturas)

    cliente_id = (params.get("cliente") or "").strip()
    estado_pago = (params.get("estado_pago") or "").strip()
    fecha_desde = (params.get("fecha_desde") or "").strip()
    fecha_hasta = (params.get("fecha_hasta") or "").strip()
    impuesto = (params.get("impuesto") or "").strip()

    if cliente_id:
        facturas = facturas.filter(cliente_id=cliente_id)

    if estado_pago:
        facturas = facturas.filter(estado_pago=estado_pago)

    if fecha_desde:
        facturas = facturas.filter(fecha_emision__gte=fecha_desde)

    if fecha_hasta:
        facturas = facturas.filter(fecha_emision__lte=fecha_hasta)

    if impuesto:
        facturas = facturas.filter(lineas__impuesto__porcentaje=impuesto).distinct()

    return facturas


def _construir_reporte_cxc(empresa, params):
    facturas = (
        Factura.objects.filter(empresa=empresa, estado="emitida")
        .select_related("cliente")
        .order_by("fecha_vencimiento", "fecha_emision", "id")
    )

    hoy = date.today()
    cliente_id = (params.get("cliente") or "").strip()
    q = (params.get("q") or "").strip()
    q_normalizado = q.lower()

    facturas_con_saldo = []
    for factura in facturas:
        saldo = factura.saldo_pendiente
        if saldo <= 0:
            continue
        if cliente_id and str(factura.cliente_id) != cliente_id:
            continue
        if q_normalizado and q_normalizado not in factura.cliente.nombre.lower():
            continue
        facturas_con_saldo.append(_preparar_factura_para_reporte(factura))

    data = {}
    for factura in facturas_con_saldo:
        saldo = factura.reporte_saldo_hnl
        cliente = factura.cliente
        dias = (hoy - (factura.fecha_vencimiento or factura.fecha_emision)).days

        if cliente.id not in data:
            data[cliente.id] = {
                "cliente": cliente,
                "0_30": Decimal("0.00"),
                "31_60": Decimal("0.00"),
                "61_90": Decimal("0.00"),
                "90_mas": Decimal("0.00"),
                "total": Decimal("0.00"),
            }

        if dias <= 30:
            data[cliente.id]["0_30"] += saldo
        elif dias <= 60:
            data[cliente.id]["31_60"] += saldo
        elif dias <= 90:
            data[cliente.id]["61_90"] += saldo
        else:
            data[cliente.id]["90_mas"] += saldo

        data[cliente.id]["total"] += saldo

    cliente_seleccionado = None
    facturas_pendientes_cliente = None
    cliente_resumen = None

    if cliente_id:
        try:
            cliente_id_int = int(cliente_id)
            cliente_seleccionado = Cliente.objects.filter(id=cliente_id_int, empresa=empresa).first()
            if cliente_seleccionado:
                facturas_pendientes_cliente = [f for f in facturas_con_saldo if f.cliente_id == cliente_id_int]
                if facturas_pendientes_cliente:
                    cliente_resumen = {
                        "facturas": len(facturas_pendientes_cliente),
                        "saldo_total": sum((f.reporte_saldo_hnl for f in facturas_pendientes_cliente), Decimal("0.00")),
                        "vencidas": sum(1 for f in facturas_pendientes_cliente if (f.fecha_vencimiento or f.fecha_emision) < hoy),
                        "proxima_fecha": min((f.fecha_vencimiento or f.fecha_emision for f in facturas_pendientes_cliente)),
                    }
        except (TypeError, ValueError):
            cliente_seleccionado = None
            facturas_pendientes_cliente = None
            cliente_resumen = None

    data_lista = list(data.values())
    total_cartera = sum((item["total"] for item in data_lista), Decimal("0.00"))
    resumen = {
        "clientes_con_saldo": len(data_lista),
        "total_cartera": total_cartera,
        "facturas_pendientes": len(facturas_con_saldo),
    }

    return {
        "data": data_lista,
        "resumen": resumen,
        "cliente_seleccionado": cliente_seleccionado,
        "cliente_resumen": cliente_resumen,
        "facturas_pendientes_cliente": facturas_pendientes_cliente,
        "facturas_con_saldo": facturas_con_saldo,
        "q": q,
        "cliente_id": cliente_id,
        "clientes_sugeridos": list(
            Cliente.objects.filter(empresa=empresa)
            .order_by("nombre")
            .values_list("nombre", flat=True)
            .distinct()
        ),
        "clientes_preview": list(
            Cliente.objects.filter(empresa=empresa)
            .order_by("nombre")
            .values("id", "nombre", "rtn")
        ),
    }


def _actualizar_totales_factura(factura):
    factura.calcular_totales()
    factura.save(update_fields=[
        'subtotal',
        'impuesto',
        'total',
        'total_lempiras',
    ])


def _validar_inventario_local_gasto_adicional(factura, lineas):
    if not getattr(factura, "gasto_adicional_origen", None):
        return
    for linea in lineas:
        producto = getattr(linea, "producto", None)
        if producto and producto.controla_inventario and producto.empresa_id != factura.empresa_id:
            raise ValidationError(
                f"El producto «{producto.nombre}» controla inventario de otra empresa. "
                "Revise la línea y seleccione un producto de la empresa actual antes de emitir la factura."
            )


def _emitir_factura_desde_borrador(factura, usuario=None):
    if factura.estado == 'anulada':
        raise ValidationError("No se puede validar una factura anulada.")
    if factura.estado == 'emitida':
        raise ValidationError("Esta factura ya fue validada previamente.")

    lineas = list(factura.lineas.select_related('producto').all())
    if not lineas:
        raise ValidationError("La factura debe tener al menos una linea para poder validarse.")

    _validar_inventario_local_gasto_adicional(factura, lineas)
    _validar_stock_disponible_para_lineas(lineas)

    factura.estado = 'emitida'
    factura.save(update_fields=['estado'])
    _actualizar_totales_factura(factura)

    _registrar_salida_factura(factura, usuario=usuario)
    registrar_asiento_factura_emitida(factura)
    _asegurar_pago_contado_factura(factura, usuario)


def _contexto_documento_factura(empresa, factura):
    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)
    resumen = factura.resumen_fiscal()
    resumen_detallado = _resumen_detallado(factura.subtotal, resumen)
    lineas = list(factura.lineas.select_related("producto", "impuesto").all())
    bloques_comentario = sum(
        max(1, len((linea.comentario or "").strip()) // 42 + 1)
        for linea in lineas
        if (linea.comentario or "").strip()
    )
    alto_ticket_mm = min(2000, max(132, 122 + (len(lineas) * 8) + (bloques_comentario * 4)))
    return {
        "empresa": empresa,
        "factura": factura,
        "resumen": resumen,
        "resumen_detallado": resumen_detallado,
        "lineas_factura": lineas,
        "alto_ticket_mm": alto_ticket_mm,
        "logo_url": _obtener_logo_url(empresa),
        "configuracion_facturacion": configuracion,
    }


def _pos_cliente_obligatorio(empresa):
    return empresa.slug in POS_CLIENTE_OBLIGATORIO_SLUGS


def _pos_cliente_payload(cliente):
    return {
        "id": cliente.id,
        "nombre": cliente.nombre,
        "rtn": cliente.rtn or "",
        "telefono": cliente.telefono or "",
        "telefono_whatsapp": cliente.telefono_whatsapp or "",
        "correo": cliente.correo or "",
        "ciudad": cliente.ciudad or "",
    }


def _solo_digitos(valor):
    return "".join(caracter for caracter in str(valor or "") if caracter.isdigit())


def _buscar_clientes_pos(empresa, termino, limite=12):
    termino = (termino or "").strip()
    if len(termino) < 2:
        return []

    clientes_base = (
        Cliente.objects.filter(empresa=empresa, activo=True)
        .exclude(nombre__iexact="Consumidor Final")
        .order_by("nombre", "id")
    )
    clientes = []
    ids = set()
    termino_digitos = _solo_digitos(termino)

    if termino_digitos:
        for cliente in clientes_base.iterator(chunk_size=500):
            valores = [
                cliente.rtn,
                cliente.telefono,
                cliente.telefono_whatsapp,
            ]
            if any(_solo_digitos(valor) == termino_digitos for valor in valores):
                clientes.append(cliente)
                ids.add(cliente.id)
                if len(clientes) >= limite:
                    break

    filtro = (
        Q(nombre__icontains=termino)
        | Q(rtn__icontains=termino)
        | Q(telefono__icontains=termino)
        | Q(telefono_whatsapp__icontains=termino)
        | Q(correo__icontains=termino)
    )
    for cliente in clientes_base.filter(filtro)[:limite]:
        if cliente.id not in ids:
            clientes.append(cliente)
            ids.add(cliente.id)
            if len(clientes) >= limite:
                break

    if termino_digitos and len(clientes) < limite:
        for cliente in clientes_base.iterator(chunk_size=500):
            if cliente.id in ids:
                continue
            valores = [
                cliente.rtn,
                cliente.telefono,
                cliente.telefono_whatsapp,
            ]
            if any(termino_digitos in _solo_digitos(valor) for valor in valores):
                clientes.append(cliente)
                ids.add(cliente.id)
                if len(clientes) >= limite:
                    break

    if len(clientes) < limite:
        try:
            from clinica.models import Paciente
        except Exception:
            Paciente = None
        if Paciente:
            pacientes_base = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre", "id")
            pacientes = []
            paciente_ids = set()
            if termino_digitos:
                for paciente in pacientes_base.iterator(chunk_size=500):
                    valores = [paciente.identidad, paciente.telefono, paciente.whatsapp, paciente.celular_2]
                    if any(_solo_digitos(valor) == termino_digitos for valor in valores):
                        pacientes.append(paciente)
                        paciente_ids.add(paciente.id)
                        if len(pacientes) >= limite:
                            break
            filtro_paciente = (
                Q(nombre__icontains=termino)
                | Q(primer_nombre__icontains=termino)
                | Q(segundo_nombre__icontains=termino)
                | Q(primer_apellido__icontains=termino)
                | Q(segundo_apellido__icontains=termino)
                | Q(identidad__icontains=termino)
                | Q(telefono__icontains=termino)
                | Q(whatsapp__icontains=termino)
                | Q(celular_2__icontains=termino)
                | Q(correo__icontains=termino)
            )
            for paciente in pacientes_base.filter(filtro_paciente)[:limite]:
                if paciente.id not in paciente_ids:
                    pacientes.append(paciente)
                    paciente_ids.add(paciente.id)
                    if len(pacientes) >= limite:
                        break
            if termino_digitos and len(pacientes) < limite:
                for paciente in pacientes_base.iterator(chunk_size=500):
                    if paciente.id in paciente_ids:
                        continue
                    valores = [paciente.identidad, paciente.telefono, paciente.whatsapp, paciente.celular_2]
                    if any(termino_digitos in _solo_digitos(valor) for valor in valores):
                        pacientes.append(paciente)
                        paciente_ids.add(paciente.id)
                        if len(pacientes) >= limite:
                            break

            for paciente in pacientes:
                if len(clientes) >= limite:
                    break
                cliente = _cliente_desde_paciente_pos(paciente)
                if cliente.id not in ids:
                    clientes.append(cliente)
                    ids.add(cliente.id)

    return clientes[:limite]


def _cliente_desde_paciente_pos(paciente):
    cliente = paciente.cliente if paciente.cliente_id and paciente.cliente.empresa_id == paciente.empresa_id else None
    identidad = (paciente.identidad or "").strip()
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


def _pos_producto_payload(producto, impuesto_default=None):
    impuesto = producto.impuesto_predeterminado or impuesto_default
    return {
        "id": producto.id,
        "nombre": producto.nombre,
        "codigo": producto.codigo or "",
        "foto_url": producto.foto.url if producto.foto else "",
        "precio": float(producto.precio or Decimal("0.00")),
        "impuesto_id": impuesto.id if impuesto else "",
        "impuesto": float(impuesto.porcentaje if impuesto else Decimal("0.00")),
        "stock": float(producto.stock_actual),
        "unidad": producto.get_unidad_medida_display(),
        "tipo_item": producto.tipo_item,
        "controla_inventario": producto.controla_inventario,
    }


def _pos_bodega_payload(bodega):
    return {
        "id": bodega.id,
        "nombre": bodega.nombre,
        "tipo": bodega.tipo,
    }


def _promocion_pos_vigente(empresa, fecha):
    promocion = (
        PromocionPuntoVenta.objects.filter(empresa=empresa)
        .prefetch_related("productos_configurados")
        .order_by("-activa", "-fecha_actualizacion")
        .first()
    )
    if not promocion or not promocion.vigente_en(fecha):
        return None
    if not promocion.productos_configurados.filter(
        activo=True,
        producto__activo=True,
        producto__eliminado=False,
        producto__tipo_item="producto",
    ).exists():
        return None
    return promocion


def _promocion_pos_payload(empresa, fecha):
    promocion = _promocion_pos_vigente(empresa, fecha)
    if not promocion:
        return {
            "activa": False,
            "nombre": "",
            "cantidad_pagada": 3,
            "cantidad_gratis": 1,
            "productos": [],
        }
    productos_ids = list(
        promocion.productos_configurados.filter(
            activo=True,
            producto__activo=True,
            producto__eliminado=False,
            producto__tipo_item="producto",
        ).values_list("producto_id", flat=True)
    )
    return {
        "activa": True,
        "nombre": promocion.nombre,
        "cantidad_pagada": promocion.cantidad_pagada,
        "cantidad_gratis": promocion.cantidad_gratis,
        "productos": productos_ids,
    }


def _calcular_regalos_promocion_pos(empresa, lineas_preparadas, fecha_venta, regalos_solicitados=None):
    promocion = _promocion_pos_vigente(empresa, fecha_venta)
    if not promocion:
        return {}, None

    productos_regalia = set(
        promocion.productos_configurados.filter(
            activo=True,
            producto__activo=True,
            producto__eliminado=False,
            producto__tipo_item="producto",
        ).values_list("producto_id", flat=True)
    )
    if not productos_regalia:
        return {}, promocion

    cantidad_pagada = Decimal(str(promocion.cantidad_pagada))
    cantidad_gratis = Decimal(str(promocion.cantidad_gratis))
    total_pagado = sum(
        (
            linea["cantidad"]
            for linea in lineas_preparadas
            if linea["producto"].tipo_item == "producto" and linea["cantidad"] > 0
        ),
        Decimal("0.00"),
    )
    grupos = (total_pagado / cantidad_pagada).to_integral_value(rounding=ROUND_FLOOR)
    total_gratis = grupos * cantidad_gratis
    if total_gratis <= 0:
        return {}, promocion

    regalos = {}
    for item in regalos_solicitados or []:
        try:
            producto_id = int(item.get("producto_id"))
            cantidad = Decimal(str(item.get("cantidad") or "0")).quantize(Decimal("0.01"))
        except (TypeError, ValueError, InvalidOperation):
            raise ValidationError("Selecciona productos de regalia validos para aplicar la promocion.")
        if cantidad <= 0:
            continue
        if producto_id not in productos_regalia:
            raise ValidationError("Uno de los productos seleccionados como regalia no pertenece a la promocion activa.")
        regalos[producto_id] = regalos.get(producto_id, Decimal("0.00")) + cantidad

    total_solicitado = sum(regalos.values(), Decimal("0.00"))
    if total_solicitado != total_gratis:
        raise ValidationError(f"Esta venta permite {int(total_gratis)} producto(s) gratis. Selecciona exactamente esa cantidad en la promocion.")

    return regalos, promocion


def _generar_factura_pdf_bytes(empresa, factura, plantilla):
    contexto = _contexto_documento_factura(empresa, factura)
    html_string = render_to_string(
        plantilla,
        contexto,
    )
    return HTML(
        string=html_string,
        base_url=str(settings.BASE_DIR)
    ).write_pdf()


def _nombre_factura_pdf(factura, prefijo_archivo="Factura"):
    nombre_archivo = _nombre_archivo_pdf(
        prefijo_archivo,
        factura.numero_factura or f"factura_{factura.id}",
        factura.cliente.nombre,
    )
    return nombre_archivo


def _render_factura_pdf_response(empresa, factura, plantilla, inline=False, prefijo_archivo="Factura"):
    pdf_file = _generar_factura_pdf_bytes(empresa, factura, plantilla)
    nombre_archivo = _nombre_factura_pdf(factura, prefijo_archivo)

    response = HttpResponse(pdf_file, content_type="application/pdf")
    disposition = "inline" if inline else "attachment"
    response["Content-Disposition"] = f'{disposition}; filename="{nombre_archivo}"'
    return response


def _obtener_inventario_producto(producto):
    return InventarioProducto.objects.get_or_create(
        empresa=producto.empresa,
        producto=producto,
        defaults={'stock_minimo': Decimal('0.00')}
    )[0]


def _asegurar_bodegas_farmaceuticas(empresa):
    if empresa.slug == "luque_aestetic":
        bodegas_base = [
            ("Bodega Principal", "principal"),
            ("Bodega Clinica", "provisional"),
        ]
    elif empresa.slug in {"hospital_mia", "medical_spa"}:
        bodegas_base = [
            ("Bodega General", "principal"),
            ("Bodega Hospital", "provisional"),
            ("Vitrina", "vitrina"),
        ]
    else:
        bodegas_base = [
            ("Bodega principal", "principal"),
            ("Bodega provisional", "provisional"),
            ("Vitrina", "vitrina"),
        ]
    bodegas = {}
    for nombre, tipo in bodegas_base:
        bodega = (
            BodegaInventario.objects.filter(empresa=empresa, nombre__iexact=nombre).first()
            or BodegaInventario.objects.filter(empresa=empresa, tipo=tipo).order_by("id").first()
        )
        if not bodega:
            bodega = BodegaInventario.objects.create(
                empresa=empresa,
                nombre=nombre,
                tipo=tipo,
                activa=True,
            )
        cambios = []
        if bodega.nombre != nombre and not BodegaInventario.objects.filter(
            empresa=empresa,
            nombre__iexact=nombre,
        ).exclude(id=bodega.id).exists():
            bodega.nombre = nombre
            cambios.append("nombre")
        if bodega.tipo != tipo:
            bodega.tipo = tipo
            cambios.append("tipo")
        if not bodega.activa:
            bodega.activa = True
            cambios.append("activa")
        if cambios:
            bodega.save(update_fields=cambios)
        bodegas[tipo] = bodega
    if empresa.slug == "luque_aestetic":
        for bodega_extra in BodegaInventario.objects.filter(
            empresa=empresa,
            activa=True,
        ).exclude(id__in=[bodega.id for bodega in bodegas.values()]):
            if not ExistenciaLoteBodega.objects.filter(
                empresa=empresa,
                bodega=bodega_extra,
                cantidad__gt=0,
            ).exists():
                bodega_extra.activa = False
                bodega_extra.save(update_fields=["activa"])
    return bodegas


def _obtener_bodega_venta(empresa):
    bodegas = _asegurar_bodegas_farmaceuticas(empresa)
    return bodegas.get("vitrina")


def _obtener_bodega_destino_compra(empresa):
    if not _empresa_usa_inventario_por_lotes(empresa):
        return None
    bodegas = _asegurar_bodegas_farmaceuticas(empresa)
    if empresa.slug == "hospital_mia":
        return bodegas.get("vitrina") or bodegas.get("principal")
    return bodegas.get("principal") or bodegas.get("vitrina")


def _obtener_lote_generico(producto):
    lote, _ = LoteInventario.objects.get_or_create(
        empresa=producto.empresa,
        producto=producto,
        numero_lote=f"SIN-LOTE-{producto.id}",
        defaults={"activo": True},
    )
    return lote


@transaction.atomic
def _registrar_movimiento_lote_bodega(
    *, empresa, bodega, lote, tipo, cantidad, referencia="", observacion="", factura=None, usuario=None
):
    if not empresa or bodega.empresa_id != empresa.id or lote.empresa_id != empresa.id:
        raise ValidationError("La empresa, la bodega y el lote deben pertenecer a la misma empresa.")
    if lote.producto.empresa_id != empresa.id:
        raise ValidationError("El producto del lote no pertenece a la empresa activa.")
    existencia, _ = ExistenciaLoteBodega.objects.select_for_update().get_or_create(
        empresa=empresa,
        bodega=bodega,
        lote=lote,
        defaults={"cantidad": Decimal("0.00")},
    )
    anterior = existencia.cantidad
    if tipo in ["entrada", "traslado_entrada", "reversion", "ajuste"]:
        resultante = anterior + cantidad
    else:
        resultante = anterior - cantidad
    if resultante < 0:
        raise ValidationError(f"Stock insuficiente en {bodega.nombre} para el lote {lote.numero_lote}.")

    existencia.cantidad = resultante
    existencia.save(update_fields=["cantidad", "fecha_actualizacion"])
    return MovimientoLoteBodega.objects.create(
        empresa=empresa,
        bodega=bodega,
        lote=lote,
        tipo=tipo,
        cantidad=cantidad,
        existencia_anterior=anterior,
        existencia_resultante=resultante,
        referencia=referencia,
        observacion=observacion,
        factura=factura,
        usuario=usuario if getattr(usuario, "is_authenticated", False) else None,
    )


def _entrada_farmaceutica_generica(empresa, producto, cantidad, referencia="", observacion="", bodega_destino=None, *, usuario=None):
    if not _empresa_usa_inventario_por_lotes(empresa) or not producto.controla_inventario:
        return
    bodega = bodega_destino or _asegurar_bodegas_farmaceuticas(empresa)["principal"]
    lote = _obtener_lote_generico(producto)
    _registrar_movimiento_lote_bodega(
        empresa=empresa,
        bodega=bodega,
        lote=lote,
        tipo="entrada",
        cantidad=cantidad,
        referencia=referencia,
        observacion=observacion or f"Entrada automatica a {bodega.nombre}.",
        usuario=usuario,
    )


def _anotar_existencias_por_bodega(productos, empresa):
    productos_lista = list(productos)
    producto_ids = [producto.id for producto in productos_lista if producto.controla_inventario]
    mapa = {producto.id: [] for producto in productos_lista}
    if producto_ids:
        existencias = (
            ExistenciaLoteBodega.objects.filter(
                empresa=empresa,
                lote__producto_id__in=producto_ids,
            )
            .values("lote__producto_id", "bodega__nombre", "bodega__tipo")
            .annotate(total=Sum("cantidad"))
            .order_by("bodega__tipo", "bodega__nombre")
        )
        for item in existencias:
            total = item["total"] or Decimal("0.00")
            if total <= 0:
                continue
            mapa.setdefault(item["lote__producto_id"], []).append({
                "nombre": item["bodega__nombre"],
                "tipo": item["bodega__tipo"],
                "cantidad": total,
            })
    for producto in productos_lista:
        producto.existencias_por_bodega = mapa.get(producto.id, [])
    return productos_lista


def _registrar_entrada_inicial_producto(producto, *, bodega, cantidad, numero_lote="", fecha_vencimiento=None, usuario=None):
    if not producto.controla_inventario or not bodega or cantidad <= 0:
        return
    inventario = _obtener_inventario_producto(producto)
    inventario.existencias += cantidad
    inventario.save(update_fields=["existencias", "fecha_actualizacion"])

    lote, _ = LoteInventario.objects.get_or_create(
        empresa=producto.empresa,
        producto=producto,
        numero_lote=numero_lote or f"INICIAL-{producto.id}",
        defaults={
            "fecha_vencimiento": fecha_vencimiento,
            "activo": True,
        },
    )
    if fecha_vencimiento and lote.fecha_vencimiento != fecha_vencimiento:
        lote.fecha_vencimiento = fecha_vencimiento
        lote.save(update_fields=["fecha_vencimiento"])

    _registrar_movimiento_lote_bodega(
        empresa=producto.empresa,
        bodega=bodega,
        lote=lote,
        tipo="entrada",
        cantidad=cantidad,
        referencia=f"Producto {producto.id}",
        observacion="Entrada inicial registrada al crear producto.",
        usuario=usuario,
    )


def _sincronizar_existencia_general_producto(producto):
    inventario = _obtener_inventario_producto(producto)
    total = ExistenciaLoteBodega.objects.filter(
        empresa=producto.empresa,
        lote__producto=producto,
    ).aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00")
    inventario.existencias = total
    inventario.save(update_fields=["existencias", "fecha_actualizacion"])
    return total


def _registrar_ajuste_existencia_bodega(*, empresa, bodega, lote, cantidad_resultante, referencia, observacion, usuario=None):
    existencia, _ = ExistenciaLoteBodega.objects.get_or_create(
        empresa=empresa,
        bodega=bodega,
        lote=lote,
        defaults={"cantidad": Decimal("0.00")},
    )
    anterior = existencia.cantidad
    if cantidad_resultante < 0:
        raise ValidationError(f"La existencia en {bodega.nombre} no puede quedar negativa.")
    delta = cantidad_resultante - anterior
    if delta == 0:
        return None
    existencia.cantidad = cantidad_resultante
    existencia.save(update_fields=["cantidad", "fecha_actualizacion"])
    return MovimientoLoteBodega.objects.create(
        empresa=empresa,
        bodega=bodega,
        lote=lote,
        tipo="ajuste",
        cantidad=delta,
        existencia_anterior=anterior,
        existencia_resultante=cantidad_resultante,
        referencia=referencia,
        observacion=observacion,
        usuario=usuario if getattr(usuario, "is_authenticated", False) else None,
    )


def _ajustar_existencia_producto_bodega(producto, bodega, cantidad_objetivo, *, numero_lote="", fecha_vencimiento=None, observacion="", usuario=None):
    cantidad_objetivo = cantidad_objetivo or Decimal("0.00")
    if cantidad_objetivo < 0:
        raise ValidationError("La cantidad por bodega no puede ser negativa.")

    actual = ExistenciaLoteBodega.objects.filter(
        empresa=producto.empresa,
        bodega=bodega,
        lote__producto=producto,
    ).aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00")
    delta = cantidad_objetivo - actual
    if delta == 0:
        return

    referencia = f"Producto {producto.id}"
    observacion = observacion or "Ajuste de distribucion por bodega desde producto."
    if delta > 0:
        lote, _ = LoteInventario.objects.get_or_create(
            empresa=producto.empresa,
            producto=producto,
            numero_lote=numero_lote or f"AJUSTE-{producto.id}",
            defaults={
                "fecha_vencimiento": fecha_vencimiento,
                "activo": True,
            },
        )
        if fecha_vencimiento and lote.fecha_vencimiento != fecha_vencimiento:
            lote.fecha_vencimiento = fecha_vencimiento
            lote.save(update_fields=["fecha_vencimiento"])
        existencia, _ = ExistenciaLoteBodega.objects.get_or_create(
            empresa=producto.empresa,
            bodega=bodega,
            lote=lote,
            defaults={"cantidad": Decimal("0.00")},
        )
        _registrar_ajuste_existencia_bodega(
            empresa=producto.empresa,
            bodega=bodega,
            lote=lote,
            cantidad_resultante=existencia.cantidad + delta,
            referencia=referencia,
            observacion=observacion,
            usuario=usuario,
        )
        return

    restante = abs(delta)
    existencias = (
        ExistenciaLoteBodega.objects.filter(
            empresa=producto.empresa,
            bodega=bodega,
            lote__producto=producto,
            cantidad__gt=0,
        )
        .select_related("lote")
        .order_by("lote__fecha_vencimiento", "lote__fecha_creacion", "id")
    )
    for existencia in existencias:
        if restante <= 0:
            break
        salida = min(restante, existencia.cantidad)
        _registrar_ajuste_existencia_bodega(
            empresa=producto.empresa,
            bodega=bodega,
            lote=existencia.lote,
            cantidad_resultante=existencia.cantidad - salida,
            referencia=referencia,
            observacion=observacion,
            usuario=usuario,
        )
        restante -= salida
    if restante > 0:
        raise ValidationError(f"No hay suficiente existencia en {bodega.nombre} para ajustar {producto.nombre}.")


def _aplicar_distribucion_bodegas_producto(producto, form, *, usuario=None):
    if not getattr(form, "mostrar_bodega_inicial", False):
        return
    if not producto.controla_inventario:
        return
    numero_lote = (form.cleaned_data.get("lote_inicial") or "").strip()
    fecha_vencimiento = form.cleaned_data.get("vencimiento_lote_inicial")
    for item in form.distribucion_bodegas():
        _ajustar_existencia_producto_bodega(
            producto,
            item["bodega"],
            item["cantidad"] or Decimal("0.00"),
            numero_lote=numero_lote,
            fecha_vencimiento=fecha_vencimiento,
            usuario=usuario,
        )
    _sincronizar_existencia_general_producto(producto)


def _parse_vencimiento_lote_rapido(valor):
    return parse_vencimiento_lote_rapido(valor)


def _existencias_lote_para_salida(empresa, producto, bodega, *, incluir_vencidos=False):
    existencias = ExistenciaLoteBodega.objects.filter(
        empresa=empresa,
        lote__producto=producto,
        lote__activo=True,
        cantidad__gt=0,
    )
    if bodega is not None:
        existencias = existencias.filter(bodega=bodega)
    if not incluir_vencidos:
        existencias = existencias.filter(
            Q(lote__fecha_vencimiento__isnull=True)
            | Q(lote__fecha_vencimiento__gte=timezone.localdate())
        )
    return existencias


def _validar_stock_vitrina_para_lineas(empresa, cantidades_por_producto, *, para_venta=True):
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    usa_fefo = _empresa_usa_control_lotes_fefo(empresa)
    if not usa_fefo and not config.ventas_solo_desde_vitrina:
        return []
    bodega_venta = _obtener_bodega_venta(empresa) if config.ventas_solo_desde_vitrina else None
    faltantes = []
    for item in cantidades_por_producto.values():
        producto = item["producto"]
        cantidad = item["cantidad"]
        incluir_vencidos = para_venta and producto.permitir_venta_lotes_vencidos
        existencias = _existencias_lote_para_salida(
            empresa, producto, bodega_venta, incluir_vencidos=incluir_vencidos,
        )
        disponible = existencias.aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00")
        if cantidad > disponible:
            ubicacion = "Vitrina" if bodega_venta else ("lotes activos" if incluir_vencidos else "lotes vigentes")
            faltantes.append(
                f"{producto.nombre}: en {ubicacion} {disponible:.2f}, solicitado {cantidad:.2f}"
            )
    return faltantes


def _registrar_salida_fefo_factura(factura, *, forzar=False, observacion=None, usuario=None, cantidades_por_producto=None):
    """Descuenta por FEFO y deja trazabilidad exacta por lote y bodega."""
    if not _empresa_usa_control_lotes_fefo(factura.empresa):
        return False
    if not forzar and MovimientoLoteBodega.objects.filter(
        factura=factura,
        tipo="salida_factura",
    ).exists():
        return True

    config = ConfiguracionAvanzadaEmpresa.para_empresa(factura.empresa)
    bodega_venta = _obtener_bodega_venta(factura.empresa) if config.ventas_solo_desde_vitrina else None
    observacion = observacion or "Salida automatica por FEFO desde el lote con vencimiento mas cercano."
    cantidades = cantidades_por_producto
    if cantidades is None:
        cantidades = {}
        for linea in factura.lineas.select_related("producto").all():
            producto = linea.producto
            if not producto or not producto.controla_inventario:
                continue
            cantidades.setdefault(producto.id, {"producto": producto, "cantidad": Decimal("0.00")})
            cantidades[producto.id]["cantidad"] += linea.cantidad

    # Validar todo antes de descontar evita que una factura deje salidas parciales.
    faltantes = _validar_stock_vitrina_para_lineas(factura.empresa, cantidades)
    if faltantes:
        raise ValidationError("Stock FEFO insuficiente: " + "; ".join(faltantes) + ".")

    for item in cantidades.values():
        producto = item["producto"]
        pendiente = item["cantidad"]
        existencias = (
            _existencias_lote_para_salida(
                factura.empresa, producto, bodega_venta,
                incluir_vencidos=producto.permitir_venta_lotes_vencidos,
            )
            .select_for_update()
            .select_related("lote", "bodega")
            .order_by(F("lote__fecha_vencimiento").asc(nulls_last=True), "lote__fecha_creacion", "id")
        )
        for existencia in existencias:
            if pendiente <= 0:
                break
            salida = min(pendiente, existencia.cantidad)
            _registrar_movimiento_lote_bodega(
                empresa=factura.empresa,
                bodega=existencia.bodega,
                lote=existencia.lote,
                tipo="salida_factura",
                cantidad=salida,
                referencia=factura.numero_factura or f"Factura {factura.id}",
                observacion=observacion,
                factura=factura,
                usuario=usuario,
            )
            pendiente -= salida
        if pendiente > 0:
            raise ValidationError(f"No hay suficiente inventario por lotes para {producto.nombre}.")
    return True


def _registrar_ajuste_salida_fefo(*, empresa, producto, cantidad, referencia, observacion, usuario=None):
    """Consume existencias por FEFO para ajustes/salidas no asociados a factura."""
    if not _empresa_usa_control_lotes_fefo(empresa) or not producto.controla_inventario:
        return

    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    bodega_venta = _obtener_bodega_venta(empresa) if config.ventas_solo_desde_vitrina else None
    cantidades = {producto.id: {"producto": producto, "cantidad": cantidad}}
    faltantes = _validar_stock_vitrina_para_lineas(empresa, cantidades, para_venta=False)
    if faltantes:
        raise ValidationError("Stock FEFO insuficiente: " + "; ".join(faltantes) + ".")

    hoy = timezone.localdate()
    pendiente = cantidad
    existencias = ExistenciaLoteBodega.objects.select_for_update().filter(
        empresa=empresa,
        lote__producto=producto,
        lote__activo=True,
        cantidad__gt=0,
    ).filter(
        Q(lote__fecha_vencimiento__isnull=True) | Q(lote__fecha_vencimiento__gte=hoy)
    )
    if bodega_venta:
        existencias = existencias.filter(bodega=bodega_venta)
    existencias = existencias.select_related("lote", "bodega").order_by(
        F("lote__fecha_vencimiento").asc(nulls_last=True),
        "lote__fecha_creacion",
        "id",
    )
    for existencia in existencias:
        if pendiente <= 0:
            break
        salida = min(pendiente, existencia.cantidad)
        _registrar_movimiento_lote_bodega(
            empresa=empresa,
            bodega=existencia.bodega,
            lote=existencia.lote,
            tipo="ajuste_salida",
            cantidad=salida,
            referencia=referencia,
            observacion=observacion,
            usuario=usuario,
        )
        pendiente -= salida


def _registrar_salida_vitrina_factura(factura, *, forzar=False, observacion=None, usuario=None, cantidades_por_producto=None):
    config = ConfiguracionAvanzadaEmpresa.para_empresa(factura.empresa)
    if not config.ventas_solo_desde_vitrina:
        return
    if not forzar and MovimientoLoteBodega.objects.filter(factura=factura, tipo="salida_factura").exists():
        return

    bodega_venta = _obtener_bodega_venta(factura.empresa)
    observacion = observacion or "Salida automatica desde Vitrina por factura emitida."
    cantidades = cantidades_por_producto
    if cantidades is None:
        cantidades = {}
        for linea in factura.lineas.select_related("producto").all():
            if not linea.producto_id or not linea.producto.controla_inventario:
                continue
            cantidades.setdefault(linea.producto_id, {"producto": linea.producto, "cantidad": Decimal("0.00")})
            cantidades[linea.producto_id]["cantidad"] += linea.cantidad
    for item in cantidades.values():
        producto = item["producto"]
        pendiente = item["cantidad"]
        existencias = (
            _existencias_lote_para_salida(
                factura.empresa, producto, bodega_venta,
                incluir_vencidos=producto.permitir_venta_lotes_vencidos,
            )
            .select_related("lote")
            .order_by("lote__fecha_vencimiento", "lote__fecha_creacion", "id")
        )
        for existencia in existencias:
            if pendiente <= 0:
                break
            salida = min(pendiente, existencia.cantidad)
            _registrar_movimiento_lote_bodega(
                empresa=factura.empresa,
                bodega=bodega_venta,
                lote=existencia.lote,
                tipo="salida_factura",
                cantidad=salida,
                referencia=factura.numero_factura or f"Factura {factura.id}",
                observacion=observacion,
                factura=factura,
                usuario=usuario,
            )
            pendiente -= salida
        if pendiente > 0:
            raise ValidationError(f"No hay suficiente inventario en Vitrina para {producto.nombre}.")


@transaction.atomic
def _registrar_movimiento_inventario(
    *,
    empresa,
    producto,
    tipo,
    cantidad,
    referencia="",
    observacion="",
    factura=None,
    nota_credito=None,
    entrada_documento=None,
    compra_documento=None,
    bodega=None,
    usuario=None,
    valor_contable=None,
):
    from contabilidad.services import contabilidad_activa_para_empresa, registrar_asiento_movimiento_inventario_manual

    bloquear_empresas_contables([empresa.pk])
    if producto.empresa_id != empresa.pk:
        raise ValidationError('El producto del movimiento debe pertenecer a la misma empresa.')
    if not producto.controla_inventario:
        return None
    manual = tipo in ['entrada', 'ajuste_entrada', 'ajuste_salida', 'regalia']
    fecha_efectiva = entrada_documento.fecha_documento if entrada_documento else timezone.localdate()
    if manual and contabilidad_activa_para_empresa(empresa):
        validar_fecha_contable_abierta(empresa.pk, fecha_efectiva)

    producto_guardado = Producto.objects.select_for_update().get(pk=producto.pk, empresa=empresa)
    producto.costo_promedio = producto_guardado.costo_promedio

    inventario = _obtener_inventario_producto(producto)
    existencia_anterior = inventario.existencias
    es_entrada = tipo in ['entrada', 'entrada_compra', 'ajuste_entrada', 'devolucion_nota_credito', 'reversion_factura']
    valor_anterior = valor_actual_inventario(inventario, producto)
    if valor_contable is not None:
        inventario.valor_contable = actualizar_valor_inventario(
            producto, existencia_anterior, cantidad, valor_contable,
            entrada=es_entrada, permitir_saldo_negativo=tipo == 'salida_factura',
            valor_anterior=valor_anterior,
        )
    else:
        # Los ajustes y entradas sin factura conservan el promedio vigente y
        # actualizan el saldo monetario; nunca dejan una captura obsoleta.
        importe = (
            valor_anterior * Decimal(cantidad) / Decimal(existencia_anterior)
            if existencia_anterior > 0 else Decimal(cantidad) * Decimal(producto.costo_promedio or 0)
        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        inventario.valor_contable = valor_anterior + importe if es_entrada else valor_anterior - importe
        if manual:
            valor_contable = importe
            inventario.valor_contable = actualizar_valor_inventario(
                producto, existencia_anterior, cantidad, importe,
                entrada=es_entrada, valor_anterior=valor_anterior,
            )

    if es_entrada:
        existencia_resultante = existencia_anterior + cantidad
    else:
        existencia_resultante = existencia_anterior - cantidad

    inventario.existencias = existencia_resultante
    inventario.save(update_fields=['existencias', 'valor_contable', 'fecha_actualizacion'])

    movimiento = MovimientoInventario.objects.create(
        empresa=empresa,
        producto=producto,
        bodega=bodega,
        tipo=tipo,
        cantidad=cantidad,
        existencia_anterior=existencia_anterior,
        existencia_resultante=existencia_resultante,
        referencia=referencia,
        observacion=observacion,
        factura=factura,
        nota_credito=nota_credito,
        entrada_documento=entrada_documento,
        compra_documento=compra_documento,
        usuario=usuario if getattr(usuario, "is_authenticated", False) else None,
        valor_contable=valor_contable,
        fecha=timezone.make_aware(datetime.combine(fecha_efectiva, datetime.min.time())) if entrada_documento else timezone.now(),
    )
    if manual:
        registrar_asiento_movimiento_inventario_manual(movimiento)
    return movimiento


@transaction.atomic
def _registrar_salida_factura(factura, *, forzar=False, observacion=None, usuario=None):
    bloquear_empresas_contables([factura.empresa_id])
    if not forzar and MovimientoInventario.objects.filter(factura=factura, tipo='salida_factura').exists():
        return
    validar_fecha_contable_abierta(factura.empresa_id, factura.fecha_emision)

    asiento_publicado = AsientoContable.objects.filter(
        empresa=factura.empresa, documento_tipo='factura', documento_id=factura.pk,
        evento='emision', estado='contabilizado',
    ).exists()
    lineas = list(factura.lineas.select_related('producto'))
    if not asiento_publicado:
        costos = dict(Producto.objects.select_for_update().filter(
            empresa=factura.empresa, pk__in=[linea.producto_id for linea in lineas if linea.producto_id],
        ).values_list('pk', 'costo_promedio'))
        grupos = {}
        for linea in lineas:
            if linea.producto_id and linea.producto.controla_inventario:
                grupos.setdefault(linea.producto_id, []).append(linea)
        for producto_id, lineas_producto in grupos.items():
            costo = costos.get(producto_id, Decimal('0.00')) or Decimal('0.00')
            producto = lineas_producto[0].producto
            producto.costo_promedio = costo
            inventario = _obtener_inventario_producto(producto)
            cantidad_stock = Decimal(inventario.existencias or 0)
            costo_exacto = valor_actual_inventario(inventario, producto) / cantidad_stock if cantidad_stock > 0 else Decimal(costo)
            total_cantidad = sum((Decimal(linea.cantidad) for linea in lineas_producto), Decimal('0.00'))
            costo_total = (total_cantidad * costo_exacto).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            acumulado = Decimal('0.00')
            cantidad_acumulada = Decimal('0.00')
            for linea in lineas_producto:
                linea.costo_unitario = costo
                cantidad_acumulada += Decimal(linea.cantidad)
                objetivo_acumulado = (costo_total * cantidad_acumulada / total_cantidad).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                linea.costo_contable_total = objetivo_acumulado - acumulado
                acumulado += linea.costo_contable_total
                linea.save(update_fields=['costo_unitario', 'costo_contable_total'])

    observacion = observacion or 'Salida generada automaticamente por emision de factura.'
    if not _registrar_salida_fefo_factura(factura, forzar=forzar, observacion=observacion, usuario=usuario):
        _registrar_salida_vitrina_factura(factura, forzar=forzar, observacion=observacion, usuario=usuario)

    for linea in lineas:
        if not linea.producto_id or not linea.producto:
            continue
        if not linea.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=factura.empresa,
            producto=linea.producto,
            tipo='salida_factura',
            cantidad=linea.cantidad,
            referencia=factura.numero_factura or f"Factura {factura.id}",
            observacion=observacion,
            factura=factura,
            valor_contable=valor_contable_linea_inventario(linea),
            usuario=usuario,
        )


@transaction.atomic
def _revertir_salida_factura(factura, *, forzar=False, observacion=None, usuario=None):
    bloquear_empresas_contables([factura.empresa_id])
    if not MovimientoInventario.objects.filter(factura=factura, tipo='salida_factura').exists():
        return
    validar_fecha_contable_abierta(factura.empresa_id, factura.fecha_emision)

    observacion = observacion or 'Reversion automatica por anulacion de factura.'

    movimientos_lote = (
        MovimientoLoteBodega.objects
        .filter(factura=factura, tipo__in=["salida_factura", "reversion"])
        .values("bodega_id", "lote_id")
        .annotate(
            salida=Sum("cantidad", filter=Q(tipo="salida_factura")),
            reversion=Sum("cantidad", filter=Q(tipo="reversion")),
        )
    )
    for resumen in movimientos_lote:
        cantidad_activa = Decimal(resumen.get("salida") or 0) - Decimal(resumen.get("reversion") or 0)
        if cantidad_activa <= 0:
            continue
        bodega = BodegaInventario.objects.get(pk=resumen["bodega_id"])
        lote = LoteInventario.objects.get(pk=resumen["lote_id"])
        _registrar_movimiento_lote_bodega(
            empresa=factura.empresa,
            bodega=bodega,
            lote=lote,
            tipo="reversion",
            cantidad=cantidad_activa,
            referencia=factura.numero_factura or f"Factura {factura.id}",
            observacion=observacion,
            factura=factura,
            usuario=usuario,
        )

    movimientos_producto = (
        MovimientoInventario.objects
        .filter(factura=factura, tipo__in=["salida_factura", "reversion_factura"])
        .values("producto_id")
        .annotate(
            salida=Sum("cantidad", filter=Q(tipo="salida_factura")),
            reversion=Sum("cantidad", filter=Q(tipo="reversion_factura")),
            valor_salida=Sum("valor_contable", filter=Q(tipo="salida_factura")),
            valor_reversion=Sum("valor_contable", filter=Q(tipo="reversion_factura")),
            salidas_sin_valor=Count("id", filter=Q(tipo="salida_factura", valor_contable__isnull=True)),
        )
    )
    for resumen in movimientos_producto:
        cantidad_activa = Decimal(resumen.get("salida") or 0) - Decimal(resumen.get("reversion") or 0)
        if cantidad_activa <= 0:
            continue
        producto = Producto.objects.get(pk=resumen["producto_id"])
        if not producto.controla_inventario:
            continue
        if resumen["salidas_sin_valor"]:
            # SUM ignora los valores nulos de ventas históricas. Tras ajustes
            # parciales, el costo pendiente está congelado en las líneas vigentes.
            valor_pendiente = sum((
                valor_contable_linea_inventario(linea)
                for linea in factura.lineas.filter(producto=producto)
            ), Decimal("0.00"))
        else:
            valor_pendiente = (
                Decimal(resumen['valor_salida']) - Decimal(resumen.get('valor_reversion') or 0)
                if resumen.get('valor_salida') is not None else None
            )
        _registrar_movimiento_inventario(
            empresa=factura.empresa,
            producto=producto,
            tipo='reversion_factura',
            cantidad=cantidad_activa,
            referencia=factura.numero_factura or f"Factura {factura.id}",
            observacion=observacion,
            factura=factura,
            valor_contable=valor_pendiente,
            usuario=usuario,
        )


@transaction.atomic
def _registrar_entrada_nota_credito(nota, *, usuario=None):
    bloquear_empresas_contables([nota.empresa_id])
    if MovimientoInventario.objects.filter(nota_credito=nota, tipo='devolucion_nota_credito').exists():
        return
    validar_fecha_contable_abierta(nota.empresa_id, nota.fecha_emision)

    validar_devoluciones_nota(nota)
    if not AsientoContable.objects.filter(empresa=nota.empresa, documento_tipo='nota_credito', documento_id=nota.pk, evento='emision', estado='contabilizado').exists():
        capturar_costos_devolucion(nota)
    for linea in nota.lineas.select_related('producto').all():
        if not linea.producto_id or not linea.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=nota.empresa,
            producto=linea.producto,
            tipo='devolucion_nota_credito',
            cantidad=linea.cantidad,
            referencia=nota.numero_nota or f"NC {nota.id}",
            observacion='Entrada generada automaticamente por nota de credito emitida.',
            nota_credito=nota,
            valor_contable=valor_contable_linea_inventario(linea),
            usuario=usuario,
        )


@transaction.atomic
def _revertir_entrada_nota_credito(nota, *, usuario=None):
    bloquear_empresas_contables([nota.empresa_id])
    if not MovimientoInventario.objects.filter(nota_credito=nota, tipo='devolucion_nota_credito').exists():
        return
    if MovimientoInventario.objects.filter(nota_credito=nota, tipo='reversion_nota_credito').exists():
        return
    validar_fecha_contable_abierta(nota.empresa_id, nota.fecha_emision)

    for movimiento in MovimientoInventario.objects.filter(nota_credito=nota, tipo='devolucion_nota_credito').select_related('producto'):
        if not movimiento.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=nota.empresa,
            producto=movimiento.producto,
            tipo='reversion_nota_credito',
            cantidad=movimiento.cantidad,
            referencia=nota.numero_nota or f"NC {nota.id}",
            observacion='Reversion automatica por anulacion de nota de credito.',
            nota_credito=nota,
            valor_contable=movimiento.valor_contable,
            usuario=usuario,
        )


@transaction.atomic
def _reconstruir_nota_credito_emitida(nota, *, usuario=None):
    _revertir_entrada_nota_credito(nota, usuario=usuario)
    MovimientoInventario.objects.filter(
        nota_credito=nota,
        tipo__in=["devolucion_nota_credito", "reversion_nota_credito"],
    ).delete()
    AsientoContable.objects.filter(
        empresa=nota.empresa,
        documento_tipo="nota_credito",
        documento_id=nota.id,
        evento="emision",
    ).delete()
    _registrar_entrada_nota_credito(nota, usuario=usuario)
    registrar_asiento_nota_credito(nota)


@transaction.atomic
def _aplicar_entrada_documento(entrada, *, usuario=None):
    bloquear_empresas_contables([entrada.empresa_id])
    if MovimientoInventario.objects.filter(entrada_documento=entrada).exists():
        return

    for linea in entrada.lineas.select_related('producto').all():
        if not linea.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=entrada.empresa,
            producto=linea.producto,
            tipo='entrada',
            cantidad=linea.cantidad,
            referencia=entrada.referencia,
            observacion=linea.comentario or entrada.observacion or 'Entrada formal de inventario.',
            entrada_documento=entrada,
            usuario=usuario,
        )
        _entrada_farmaceutica_generica(
            empresa=entrada.empresa,
            producto=linea.producto,
            cantidad=linea.cantidad,
            referencia=entrada.referencia,
            observacion=linea.comentario or entrada.observacion,
            usuario=usuario,
        )


@transaction.atomic
def _aplicar_compra_documento(compra, *, usuario=None):
    bloquear_empresas_contables([compra.empresa_id])
    if MovimientoInventario.objects.filter(compra_documento=compra).exists():
        return
    validar_fecha_contable_abierta(compra.empresa_id, compra.fecha_documento)

    bodega_destino = _obtener_bodega_destino_compra(compra.empresa)
    for linea in compra.lineas.select_related('producto', 'compra', 'impuesto').all():
        valor = valorar_linea_compra(linea, capturar=True)
        if not linea.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=compra.empresa,
            producto=linea.producto,
            tipo='entrada_compra',
            cantidad=linea.cantidad,
            referencia=compra.numero_compra or compra.referencia_documento or f"Compra {compra.id}",
            observacion=linea.comentario or compra.observacion or f'Ingreso por compra a {compra.proveedor_nombre}.',
            compra_documento=compra,
            bodega=bodega_destino,
            valor_contable=valor['costo_total'],
            usuario=usuario,
        )
        _entrada_farmaceutica_generica(
            empresa=compra.empresa,
            producto=linea.producto,
            cantidad=linea.cantidad,
            referencia=compra.numero_compra or compra.referencia_documento or f"Compra {compra.id}",
            observacion=linea.comentario or compra.observacion,
            bodega_destino=bodega_destino,
            usuario=usuario,
        )


@transaction.atomic
def _revertir_compra_documento(compra, *, usuario=None):
    bloquear_empresas_contables([compra.empresa_id])
    if not MovimientoInventario.objects.filter(compra_documento=compra, tipo='entrada_compra').exists():
        return
    if MovimientoInventario.objects.filter(compra_documento=compra, tipo='reversion_compra').exists():
        return
    validar_fecha_contable_abierta(compra.empresa_id, compra.fecha_documento)

    for linea in compra.lineas.select_related('producto').all():
        if not linea.producto.controla_inventario:
            continue
        _registrar_movimiento_inventario(
            empresa=compra.empresa,
            producto=linea.producto,
            tipo='reversion_compra',
            cantidad=linea.cantidad,
            referencia=compra.numero_compra or compra.referencia_documento or f"Compra {compra.id}",
            observacion=f'Reversion automatica por anulacion de compra a {compra.proveedor_nombre}.',
            compra_documento=compra,
            valor_contable=costo_reversion_compra(linea),
            usuario=usuario,
        )


def _registrar_asiento_compra_aplicada_seguro(compra):
    try:
        return registrar_asiento_compra_aplicada(compra)
    except Exception as exc:
        logger.exception(
            "No se pudo registrar el asiento contable automatico de la compra %s en empresa %s.",
            compra.id,
            compra.empresa_id,
        )
        return exc


def _configurar_fechas_compra_form(form):
    for campo in ("fecha_documento", "fecha_vencimiento"):
        if campo not in form.fields:
            continue
        form.fields[campo].input_formats = DATE_INPUT_FORMATS_LATAM
        form.fields[campo].widget = forms.DateInput(
            format="%d/%m/%Y",
            attrs={
                "type": "text",
                "class": "erp-select-search",
                "placeholder": "dd/mm/aaaa",
                "autocomplete": "off",
            },
        )
    return form


def _configurar_compra_form(form, empresa, estados_disponibles, proveedores_qs, cuentas_financieras):
    form.instance.empresa = empresa
    _configurar_fechas_compra_form(form)
    form.fields['estado'].choices = estados_disponibles
    form.fields['proveedor'].queryset = proveedores_qs
    form.fields['proveedor_nombre'].required = False
    form.fields['fecha_vencimiento'].required = False
    if 'cuenta_financiera_pago' in form.fields:
        form.fields['cuenta_financiera_pago'].queryset = cuentas_financieras
        form.fields['cuenta_financiera_pago'].required = False
        form.fields['cuenta_financiera_pago'].label = "Cuenta financiera"
        form.fields['cuenta_financiera_pago'].empty_label = "Seleccione caja, banco o tarjeta"
        form.fields['cuenta_financiera_pago'].widget.attrs.update({"class": "erp-select-search"})
    return form


def _registrar_pago_contado_compra_si_aplica(compra, usuario=None):
    if compra.condicion_pago != 'contado' or compra.estado != 'aplicada':
        return None, None
    if compra.total_documento <= 0 or compra.saldo_pendiente <= 0:
        return None, None
    if not compra.cuenta_financiera_pago_id:
        raise ValidationError({'cuenta_financiera_pago': 'Seleccione la cuenta financiera para cancelar la compra de contado.'})

    pago = PagoCompra.objects.create(
        compra=compra,
        fecha=compra.fecha_documento or timezone.now().date(),
        monto=compra.saldo_pendiente,
        metodo=compra.metodo_pago or 'efectivo',
        cuenta_financiera=compra.cuenta_financiera_pago,
        referencia=compra.referencia_documento or compra.numero_compra or f"Compra {compra.id}",
        observacion="Pago automático por compra de contado.",
    )
    try:
        registrar_asiento_pago_proveedor(pago)
    except Exception as exc:
        logger.exception(
            "No se pudo registrar el asiento contable automatico del pago de compra %s en empresa %s.",
            pago.id,
            compra.empresa_id,
        )
        return pago, exc
    return pago, None


def _configurar_lineas_compra_formset(formset, productos_qs, impuestos_qs):
    for f in formset.forms:
        f.fields['producto'].queryset = productos_qs
        f.fields['impuesto'].queryset = impuestos_qs
        f.fields['impuesto'].required = False
        f.fields['descuento_porcentaje'].required = False
        f.fields['descuento_porcentaje'].initial = 0
        f.fields['cantidad'].widget.attrs.update({
            "step": "0.01",
            "min": "0",
            "inputmode": "decimal",
        })
        f.fields['costo_unitario'].widget.attrs.update({
            "step": "0.0001",
            "min": "0",
            "inputmode": "decimal",
        })
        f.fields['descuento_porcentaje'].widget.attrs.update({
            "step": "0.01",
            "min": "0",
            "max": "100",
            "inputmode": "decimal",
        })
    return formset


def _normalizar_lineas_compra_post(post_data):
    try:
        total_formularios = int(post_data.get("lineas_compra-TOTAL_FORMS") or 0)
    except (TypeError, ValueError):
        total_formularios = 0

    for indice in range(total_formularios):
        prefijo = f"lineas_compra-{indice}"
        campos_linea = [
            f"{prefijo}-producto",
            f"{prefijo}-cantidad",
            f"{prefijo}-costo_unitario",
            f"{prefijo}-descuento_porcentaje",
            f"{prefijo}-impuesto",
            f"{prefijo}-comentario",
        ]
        tiene_datos = any((post_data.get(campo) or "").strip() for campo in campos_linea)
        if tiene_datos and not (post_data.get(f"{prefijo}-descuento_porcentaje") or "").strip():
            post_data[f"{prefijo}-descuento_porcentaje"] = "0"
    return post_data


def _validar_stock_disponible_para_lineas(lineas):
    cantidades_por_producto = {}

    for linea in lineas:
        producto = getattr(linea, 'producto', None)
        cantidad = getattr(linea, 'cantidad', None)

        if not producto or not producto.controla_inventario:
            continue

        if cantidad is None or cantidad <= 0:
            continue

        cantidades_por_producto.setdefault(producto.id, {
            'producto': producto,
            'cantidad': Decimal('0.00'),
        })
        cantidades_por_producto[producto.id]['cantidad'] += cantidad

    faltantes = []
    faltantes_vitrina = _validar_stock_vitrina_para_lineas(
        empresa=lineas[0].producto.empresa if lineas else None,
        cantidades_por_producto=cantidades_por_producto,
    ) if cantidades_por_producto else []
    if faltantes_vitrina:
        raise ValueError(
            "Stock insuficiente en Vitrina para emitir la factura. "
            "Revisa estas lineas: " + "; ".join(faltantes_vitrina) + "."
        )

    for item in cantidades_por_producto.values():
        producto = item['producto']
        cantidad_solicitada = item['cantidad']
        inventario = _obtener_inventario_producto(producto)
        disponible = inventario.existencias

        if cantidad_solicitada > disponible:
            faltantes.append(
                f"{producto.nombre}: disponible {disponible:.2f}, solicitado {cantidad_solicitada:.2f}"
            )

    if faltantes:
        raise ValueError(
            "Stock insuficiente para emitir la factura. "
            "Revisa estas lineas: " + "; ".join(faltantes) + "."
        )


def _factura_modo_app(request):
    return request.GET.get("app") == "1" or request.POST.get("app") == "1"


def _redirect_factura(request, empresa, factura_id=None, *, destino="ver_factura"):
    """Conserva la navegación móvil al usar las mismas acciones del ERP."""
    if _factura_modo_app(request):
        if factura_id is None:
            return redirect(f"{reverse('agenda_mobile', args=[empresa.slug])}#facturas-app")
        if destino == "facturas_dashboard":
            destino = "ver_factura"
        return redirect(f"{reverse(destino, args=[empresa.slug, factura_id])}?app=1")
    kwargs = {"empresa_slug": empresa.slug}
    if factura_id is not None and destino != "facturas_dashboard":
        kwargs["factura_id"] = factura_id
    return redirect(destino, **kwargs)


def _contexto_factura_app(request, empresa, factura, config_avanzada=None):
    from .mobile_payments import contexto_pagos_factura_app

    config_avanzada = config_avanzada or ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    permiso = lambda nombre: request.user.tiene_permiso_erp(nombre, empresa)
    borrador_eliminable = factura.estado == "borrador" and not factura.numero_factura
    puede_eliminar_borrador = borrador_eliminable and permiso("puede_eliminar_borradores")
    puede_eliminar_historica = bool(
        permiso("puede_eliminar_facturas")
        and (
            borrador_eliminable
            or (
                config_avanzada.permite_gestion_fiscal_historica
                and not factura.tiene_pagos_registrados
                and not factura.recibos_pago.exists()
                and not factura.tiene_notas_credito_activas
                and not factura.correcciones_numero.exists()
            )
        )
    )
    app_base_url = reverse("agenda_mobile", args=[empresa.slug])
    contexto = {
        "modo_app": True,
        "app_base_url": app_base_url,
        "app_invoices_url": f"{app_base_url}#facturas-app",
        "can_edit_invoice": permiso("puede_editar_facturas") and not _factura_bloqueada_para_edicion(factura, request.user),
        "can_change_invoice_date": permiso("puede_cambiar_fecha_factura") and factura.estado != "anulada",
        "can_correct_invoice_fiscal": bool(permiso("puede_editar_facturas") and config_avanzada.permite_gestion_fiscal_historica and factura.estado == "emitida"),
        "can_void_invoice": permiso("puede_anular_facturas") and factura.estado != "anulada",
        "can_delete_invoice": bool(puede_eliminar_borrador or puede_eliminar_historica),
        "app_delete_url": reverse("eliminar_factura_borrador" if puede_eliminar_borrador else "eliminar_factura", args=[empresa.slug, factura.pk]) + "?app=1",
    }
    for clave, vista in {
        "app_detail_url": "ver_factura",
        "app_edit_url": "editar_factura",
        "app_date_url": "cambiar_fecha_factura",
        "app_fiscal_url": "corregir_numero_factura",
        "app_void_url": "anular_factura",
    }.items():
        contexto[clave] = reverse(vista, args=[empresa.slug, factura.pk]) + "?app=1"
    contexto.update(contexto_pagos_factura_app(request, empresa, factura))
    return contexto


def _adaptar_fechas_factura_app(form):
    for nombre in ("fecha_emision", "fecha_vencimiento"):
        if nombre in form.fields:
            form.fields[nombre].widget = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


def _render_factura(request, template_name, contexto):
    response = render(request, template_name, contexto)
    if _factura_modo_app(request):
        response["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
    return response


def _validar_confirmacion_eliminacion_app(request):
    if not _factura_modo_app(request):
        return True
    motivo = (request.POST.get("motivo") or "").strip()
    if request.POST.get("confirmacion") != "ELIMINAR" or not 8 <= len(motivo) <= 500:
        messages.error(request, "Escribe ELIMINAR y un motivo de al menos 8 caracteres para confirmar la eliminación.")
        return False
    return True


def _guardar_cambio_fecha_factura(request, empresa, factura, form, anterior):
    """Original fiscal/date save shared by web and native."""
    with transaction.atomic():
        factura.fecha_emision = form.cleaned_data['fecha_emision']
        factura.save()  # Conserva full_clean y las validaciones fiscales/CAI.
        if factura.estado == 'emitida':
            AsientoContable.objects.filter(
                empresa=empresa, documento_tipo='factura',
                documento_id=factura.pk, evento='emision',
            ).delete()
            registrar_asiento_factura_emitida(factura)
        _auditar_cambio_factura(request, factura, anterior, 'cambiar_fecha', form.cleaned_data['motivo_auditoria'])


@login_required
@transaction.atomic
def cambiar_fecha_factura(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_cambiar_fecha_factura")
    factura = get_object_or_404(Factura.objects.select_for_update(), pk=factura_id, empresa=empresa)
    if factura.estado == 'anulada':
        raise PermissionDenied("No se puede modificar una factura anulada.")
    anterior = _estado_auditoria_factura(factura)
    # Formulario limitado: ningún otro campo enviado por URL/POST se puede guardar.
    form = forms.Form(request.POST if request.method == 'POST' else None, initial={
        'fecha_emision': factura.fecha_emision,
    })
    form.fields['fecha_emision'] = forms.DateField(label='Fecha de factura')
    configurar_campo_fecha(form.fields['fecha_emision'])
    form.fields['motivo_auditoria'] = forms.CharField(
        label='Motivo de la modificación', min_length=8, max_length=500,
        widget=forms.Textarea(attrs={'rows': 3}),
    )
    if request.method == 'POST' and form.is_valid():
        try:
            _guardar_cambio_fecha_factura(request, empresa, factura, form, anterior)
            messages.success(request, 'Fecha de factura actualizada.')
            return _redirect_factura(request, empresa, factura.pk)
        except (ValidationError, ValueError) as exc:
            form.add_error(None, '; '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
    contexto = {'empresa': empresa, 'factura': factura, 'form': form}
    template_name = 'facturacion/cambiar_fecha_factura.html'
    if _factura_modo_app(request):
        _adaptar_fechas_factura_app(form)
        contexto.update(_contexto_factura_app(request, empresa, factura))
        template_name = 'facturacion/mobile_invoice_date.html'
    return _render_factura(request, template_name, contexto)


def _autorizar_cambio_factura(request, empresa, permiso):
    if not request.user.puede_acceder_empresa(empresa) or not request.user.tiene_permiso_erp(permiso, empresa):
        raise PermissionDenied("No tiene permiso para modificar facturas de esta empresa.")


def _estado_auditoria_factura(factura):
    from core.audit_signals import _snapshot
    return {
        **_snapshot(factura),
        "lineas": [{"id": linea.pk, **_snapshot(linea)} for linea in factura.lineas.order_by("pk")],
    }


def _auditar_cambio_factura(request, factura, anterior, accion, motivo):
    # Obligatorio: si falla este registro, la transacción completa se revierte.
    from core.audit_signals import _changes
    nuevo = _estado_auditoria_factura(factura)
    RegistroAuditoria.objects.create(
        empresa=factura.empresa, usuario=request.user, accion="modificar",
        modulo="Facturacion", app_label="facturacion", modelo="factura",
        objeto_id=str(factura.pk), objeto_representacion=str(factura)[:300],
        motivo=motivo, ruta=request.path[:500], metodo_http=request.method,
        cambios={
            **_changes(anterior, nuevo),
            "accion_factura": {"anterior": None, "nuevo": accion},
            "factura": {"anterior": anterior, "nuevo": nuevo},
        },
    )


def _factura_bloqueada_para_edicion(factura, usuario=None):
    if factura.estado == 'anulada':
        return True
    if usuario and usuario.tiene_permiso_erp("puede_editar_facturas", factura.empresa):
        return factura.tiene_notas_credito_activas
    if factura.estado != 'emitida':
        return False
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(factura.empresa)
    if config_avanzada.permite_gestion_fiscal_historica and not factura.tiene_notas_credito_activas:
        return False
    return not factura.puede_editar_emitida


@login_required
def clientes_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    q = request.GET.get("q", "").strip()
    clientes = Cliente.objects.filter(empresa=empresa).order_by('nombre')
    if q:
        clientes = clientes.filter(
            Q(nombre__icontains=q) |
            Q(rtn__icontains=q) |
            Q(ciudad__icontains=q)
        )
    resumen = {
        "total": clientes.count(),
        "activos": clientes.filter(activo=True).count(),
        "inactivos": clientes.filter(activo=False).count(),
        "con_rtn": clientes.exclude(rtn__isnull=True).exclude(rtn__exact="").count(),
    }

    return render(request, "facturacion/clientes_premium.html", {
        "empresa": empresa,
        "clientes": clientes,
        "resumen": resumen,
        "q": q,
        "clientes_sugeridos": Cliente.objects.filter(empresa=empresa).order_by('nombre').values_list('nombre', flat=True).distinct(),
    })


@login_required
@xframe_options_sameorigin
def crear_cliente(request, empresa_slug):
    from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    quick_mode = request.GET.get("modal") == "1" or request.POST.get("quick_mode") == "1"

    if request.method == "POST":
        form = ClienteForm(request.POST, empresa=empresa)
        if form.is_valid():
            try:
                cliente = form.save(commit=False)
                cliente.empresa = empresa
                cliente.save()
                if not usa_catalogo_rumi(empresa):
                    asegurar_cuenta_contable_cliente(cliente)
                if quick_mode:
                    return render(request, "facturacion/crear_cliente_rapido_modal.html", {
                        "empresa": empresa,
                        "success_payload": {
                            "type": "erp-cliente-creado",
                            "cliente": {
                                "id": cliente.id,
                                "nombre": cliente.nombre,
                                "rtn": cliente.rtn or "",
                                "direccion": cliente.direccion or "",
                            },
                        },
                    })
                messages.success(request, "Cliente creado correctamente.")
                return _redirect_seguro(request, "clientes_facturacion", empresa_slug=empresa.slug)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
    else:
        form = ClienteForm(empresa=empresa)
        nombre_prefill = (request.GET.get("nombre") or "").strip()
        if nombre_prefill:
            form.fields["nombre"].initial = nombre_prefill

    template_name = "facturacion/crear_cliente_rapido_modal.html" if quick_mode else "facturacion/crear_cliente.html"
    return render(request, template_name, {
        "empresa": empresa,
        "form": form,
        "quick_mode": quick_mode,
        "next": request.GET.get("next", ""),
        "titulo": "Nuevo Cliente",
        "texto_boton": "Guardar Cliente",
    })


@login_required
def editar_cliente(request, empresa_slug, cliente_id):
    from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa)

    if request.method == "POST":
        form = ClienteForm(request.POST, instance=cliente, empresa=empresa)
        if form.is_valid():
            try:
                cliente = form.save()
                if not usa_catalogo_rumi(empresa):
                    asegurar_cuenta_contable_cliente(cliente)
                messages.success(request, "Cliente actualizado correctamente.")
                return redirect("clientes_facturacion", empresa_slug=empresa.slug)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
    else:
        form = ClienteForm(instance=cliente, empresa=empresa)

    return render(request, "facturacion/crear_cliente.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Editar Cliente",
        "texto_boton": "Guardar Cambios",
    })


@login_required
@require_POST
def eliminar_cliente(request, empresa_slug, cliente_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa)

    if Factura.objects.filter(empresa=empresa, cliente=cliente).exists():
        messages.error(request, "No se puede eliminar este cliente porque tiene facturas registradas.")
    else:
        cliente.delete()
        messages.success(request, "Cliente eliminado correctamente.")

    return redirect("clientes_facturacion", empresa_slug=empresa.slug)


def _puede_gestionar_catalogo_productos(usuario, empresa):
    from core.clinical_permissions import rol_clinico_granular

    return not rol_clinico_granular(usuario, empresa) or usuario.tiene_permiso_erp("puede_editar_productos", empresa)


@login_required
def productos_facturacion(request, empresa_slug):
    from .mobile_products import (
        autorizar_productos_app, es_productos_app, render_productos_app,
        validar_relaciones_productos_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_productos_app(request, empresa)
    if modo_app:
        autorizar_productos_app(request, empresa)
    q = request.GET.get("q", "").strip()
    categoria_id = request.GET.get("categoria", "").strip()
    tipo_item = request.GET.get("tipo", "todos").strip().lower()
    if tipo_item not in {"todos", "producto", "servicio"}:
        tipo_item = "todos"
    productos = Producto.objects.filter(empresa=empresa, eliminado=False).select_related(
        'impuesto_predeterminado',
        'perfil_farmaceutico__categoria',
    ).order_by('nombre')
    if modo_app:
        categoria_seleccionada = validar_relaciones_productos_app(empresa, productos, categoria_id)
    if q:
        productos = productos.filter(
            Q(nombre__icontains=q) |
            Q(codigo__icontains=q) |
            Q(descripcion__icontains=q) |
            Q(perfil_farmaceutico__principio_activo__icontains=q) |
            Q(perfil_farmaceutico__laboratorio__icontains=q) |
            Q(perfil_farmaceutico__registro_sanitario__icontains=q)
        )
    if categoria_id:
        productos = productos.filter(perfil_farmaceutico__categoria_id=categoria_id)
    productos_filtrados = productos
    if tipo_item != "todos":
        productos_filtrados = productos_filtrados.filter(tipo_item=tipo_item)
    resumen = {
        "total": productos_filtrados.count(),
        "total_catalogo": productos.count(),
        "productos": productos.filter(tipo_item='producto').count(),
        "servicios": productos.filter(tipo_item='servicio').count(),
        "activos": productos_filtrados.filter(activo=True).count(),
        "inactivos": productos_filtrados.filter(activo=False).count(),
        "valor_catalogo": sum((producto.precio for producto in productos_filtrados), Decimal('0.00')),
        "con_foto": productos_filtrados.exclude(foto__isnull=True).exclude(foto__exact="").count(),
        "con_inventario": productos_filtrados.filter(controla_inventario=True).count(),
        "controlados": productos_filtrados.filter(perfil_farmaceutico__producto_controlado=True).count(),
        "refrigerados": productos_filtrados.filter(perfil_farmaceutico__requiere_refrigeracion=True).count(),
    }

    if modo_app:
        return render_productos_app(
            request, empresa, productos_filtrados, resumen, q, categoria_id,
            tipo_item, categoria_seleccionada,
        )

    productos_filtrados = _anotar_existencias_por_bodega(productos_filtrados, empresa)

    return render(request, "facturacion/productos_premium.html", {
        "empresa": empresa,
        "productos": productos_filtrados,
        "resumen": resumen,
        "q": q,
        "categoria_id": categoria_id,
        "tipo_item": tipo_item,
        "puede_gestionar_catalogo": _puede_gestionar_catalogo_productos(request.user, empresa),
        "categorias_farmaceuticas": CategoriaProductoFarmaceutico.objects.filter(empresa=empresa, activa=True).order_by('nombre'),
        "productos_sugeridos": Producto.objects.filter(empresa=empresa, eliminado=False).order_by('nombre').values_list('nombre', flat=True).distinct(),
        "ultimas_bajas": BitacoraProductoEliminado.objects.filter(empresa=empresa).select_related('usuario', 'producto')[:8],
    })


@login_required
def codigos_barras_productos(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _puede_gestionar_catalogo_productos(request.user, empresa):
        raise PermissionDenied("No tiene permiso para asignar códigos de barras.")

    if request.method == "POST":
        producto = get_object_or_404(
            Producto,
            id=request.POST.get("producto_id"),
            empresa=empresa,
            eliminado=False,
        )
        codigo = (request.POST.get("codigo") or "").strip()
        if not codigo:
            return JsonResponse({"ok": False, "error": "Escanea o escribe un codigo de barras."}, status=400)
        if len(codigo) > 50:
            return JsonResponse({"ok": False, "error": "El codigo no puede superar 50 caracteres."}, status=400)

        producto.codigo = codigo
        try:
            producto.save(update_fields=["codigo"])
        except ValidationError as exc:
            errores = exc.message_dict.get("codigo", exc.messages) if hasattr(exc, "message_dict") else exc.messages
            return JsonResponse({"ok": False, "error": " ".join(errores)}, status=400)

        return JsonResponse({
            "ok": True,
            "producto_id": producto.id,
            "producto": producto.nombre,
            "codigo": producto.codigo,
        })

    q = (request.GET.get("q") or "").strip()
    solo_sin_codigo = request.GET.get("estado", "sin-codigo") != "todos"
    productos = Producto.objects.filter(
        empresa=empresa,
        eliminado=False,
    ).order_by("nombre")
    if q:
        productos = productos.filter(
            Q(nombre__icontains=q) |
            Q(codigo__icontains=q) |
            Q(descripcion__icontains=q)
        )
    if solo_sin_codigo:
        productos = productos.filter(Q(codigo__isnull=True) | Q(codigo__exact=""))

    total_catalogo = Producto.objects.filter(empresa=empresa, eliminado=False).count()
    sin_codigo = Producto.objects.filter(
        empresa=empresa,
        eliminado=False,
    ).filter(Q(codigo__isnull=True) | Q(codigo__exact="")).count()

    return render(request, "facturacion/codigos_barras_productos.html", {
        "empresa": empresa,
        "productos": productos,
        "q": q,
        "solo_sin_codigo": solo_sin_codigo,
        "total_catalogo": total_catalogo,
        "sin_codigo": sin_codigo,
        "con_codigo": total_catalogo - sin_codigo,
    })


@login_required
def proveedores_facturacion(request, empresa_slug):
    from .mobile_suppliers import autorizar_proveedores_app, es_proveedores_app, listar_proveedores_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if es_proveedores_app(request, empresa):
        autorizar_proveedores_app(request, empresa)
        return listar_proveedores_app(request, empresa)
    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "").strip()
    proveedores = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa).order_by('nombre')

    if q:
        proveedores = proveedores.filter(
            Q(nombre__icontains=q) |
            Q(rtn__icontains=q) |
            Q(contacto__icontains=q) |
            Q(ciudad__icontains=q)
        )
    if estado == "activos":
        proveedores = proveedores.filter(activo=True)
    elif estado == "inactivos":
        proveedores = proveedores.filter(activo=False)

    resumen = {
        "total": proveedores.count(),
        "activos": proveedores.filter(activo=True).count(),
        "inactivos": proveedores.filter(activo=False).count(),
        "con_rtn": proveedores.exclude(rtn__isnull=True).exclude(rtn__exact="").count(),
    }

    return render(request, "facturacion/proveedores_filtros_premium.html", {
        "empresa": empresa,
        "proveedores": proveedores,
        "resumen": resumen,
        "q": q,
        "estado": estado,
    })


@login_required
def ver_proveedor(request, empresa_slug, proveedor_id):
    from .mobile_suppliers import (
        autorizar_proveedores_app, es_proveedores_app, render_proveedor_app,
        validar_compras_proveedor_app, validar_proveedor_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_proveedores_app(request, empresa)
    if modo_app:
        autorizar_proveedores_app(request, empresa, proveedor_id=proveedor_id)
    proveedor = get_object_or_404(Proveedor, cliente_contable__isnull=True, id=proveedor_id, empresa=empresa)
    if modo_app:
        validar_proveedor_app(empresa, proveedor)
        validar_compras_proveedor_app(empresa, proveedor)
    compras = (
        CompraInventario.objects.filter(empresa=empresa, proveedor=proveedor)
        .prefetch_related('lineas', 'pagos_compra')
        .order_by('-fecha_documento', '-id')
    )
    resumen = {
        "compras": compras.count(),
        "aplicadas": compras.filter(estado='aplicada').count(),
        "borradores": compras.filter(estado='borrador').count(),
        "monto": sum((compra.total_documento for compra in compras), Decimal('0.00')),
        "saldo_pendiente": sum((compra.saldo_pendiente for compra in compras), Decimal('0.00')),
        "por_pagar": sum(1 for compra in compras if compra.saldo_pendiente > 0),
        "vencidas": sum(1 for compra in compras if compra.esta_vencida),
    }

    if modo_app:
        return render_proveedor_app(request, empresa, {
            "empresa": empresa, "proveedor": proveedor, "compras": compras[:20], "resumen": resumen,
        })
    return render(request, "facturacion/ver_proveedor_cxp_premium.html", {
        "empresa": empresa,
        "proveedor": proveedor,
        "compras": compras[:20],
        "resumen": resumen,
    })


def _guardar_proveedor_formulario(form, empresa):
    """Shared original supplier save; no catalog or accounting initialization."""
    proveedor = form.save(commit=False)
    proveedor.empresa = empresa
    proveedor.save()
    return proveedor


@login_required
def crear_proveedor(request, empresa_slug):
    from .mobile_suppliers import autorizar_proveedores_app, es_proveedores_app, render_proveedor_app, volver_proveedor_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_proveedores_app(request, empresa)
    if modo_app:
        autorizar_proveedores_app(request, empresa, "crear", campos=ProveedorForm.base_fields)

    if request.method == "POST":
        post_data = request.POST.copy()
        post_data.setdefault('condicion_pago', 'contado')
        post_data.setdefault('metodo_pago', 'efectivo')
        post_data.setdefault('dias_credito', '0')
        form = ProveedorForm(post_data)
        if form.is_valid():
            try:
                proveedor = _guardar_proveedor_formulario(form, empresa)
                messages.success(request, "Proveedor creado correctamente.")
                if modo_app:
                    return volver_proveedor_app(request, empresa, proveedor)
                return _redirect_seguro(request, "proveedores_facturacion", empresa_slug=empresa.slug)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
    else:
        form = ProveedorForm()

    if modo_app:
        return render_proveedor_app(request, empresa, {
            "empresa": empresa, "form": form, "titulo": "Nuevo Proveedor", "texto_boton": "Guardar Proveedor",
        }, formulario=True)
    return render(request, "facturacion/crear_proveedor.html", {
        "empresa": empresa,
        "form": form,
        "next": request.GET.get("next", ""),
        "titulo": "Nuevo Proveedor",
        "texto_boton": "Guardar Proveedor",
    })


@login_required
def editar_proveedor(request, empresa_slug, proveedor_id):
    from .mobile_suppliers import (
        autorizar_proveedores_app, errores_guardado_proveedor_app, es_proveedores_app,
        render_proveedor_app, validar_proveedor_app, volver_proveedor_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_proveedores_app(request, empresa)
    if modo_app:
        autorizar_proveedores_app(request, empresa, "editar", proveedor_id, ProveedorForm.base_fields)
    proveedor = get_object_or_404(Proveedor, cliente_contable__isnull=True, id=proveedor_id, empresa=empresa)
    if modo_app:
        validar_proveedor_app(empresa, proveedor)

    if request.method == "POST":
        post_data = request.POST.copy()
        post_data.setdefault('condicion_pago', proveedor.condicion_pago or 'contado')
        post_data.setdefault('dias_credito', str(proveedor.dias_credito or 0))
        form = ProveedorForm(post_data, instance=proveedor)
        if form.is_valid():
            try:
                _guardar_proveedor_formulario(form, empresa)
            except ValidationError as exc:
                if not modo_app:
                    raise
                errores_guardado_proveedor_app(form, exc)
            else:
                messages.success(request, "Proveedor actualizado correctamente.")
                if modo_app:
                    return volver_proveedor_app(request, empresa, proveedor, editar=True)
                return redirect("proveedores_facturacion", empresa_slug=empresa.slug)
    else:
        form = ProveedorForm(instance=proveedor)

    if modo_app:
        return render_proveedor_app(request, empresa, {
            "empresa": empresa, "proveedor": proveedor, "form": form,
            "titulo": "Editar Proveedor", "texto_boton": "Guardar Cambios",
        }, formulario=True)
    return render(request, "facturacion/crear_proveedor.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Editar Proveedor",
        "texto_boton": "Guardar Cambios",
    })


@login_required
def inventario_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    control_lotes_fefo = _empresa_usa_control_lotes_fefo(empresa)
    mostrar_costo_real = _empresa_muestra_costo_real_inventario(empresa)
    q = (request.GET.get("q") or "").strip()
    estado_inventario = (request.GET.get("estado") or "").strip().lower()
    if request.method == "POST" and request.POST.get("accion") == "actualizar_costo_real":
        if not mostrar_costo_real:
            messages.error(request, "El costo real de inventario no esta habilitado para esta empresa.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
        producto = get_object_or_404(
            Producto,
            id=request.POST.get("producto_id"),
            empresa=empresa,
            controla_inventario=True,
            eliminado=False,
        )
        valor_raw = (request.POST.get("costo_real_inventario") or "0").strip()
        try:
            costo_real = Decimal(valor_raw or "0").quantize(Decimal("0.0001"))
        except (InvalidOperation, ValueError):
            messages.error(request, "Ingrese un costo real valido.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
        if costo_real < 0:
            messages.error(request, "El costo real no puede ser negativo.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
        costo_anterior = producto.costo_real_inventario
        with transaction.atomic():
            producto.costo_real_inventario = costo_real
            producto.save(update_fields=["costo_real_inventario"])
            _registrar_cambio_costo_real(producto, costo_anterior, request.user)
        messages.success(request, f"Costo real actualizado para {producto.nombre}.")
        return redirect(f"{reverse('inventario_facturacion', args=[empresa.slug])}?producto={producto.id}")

    productos_base = Producto.objects.filter(
        empresa=empresa,
        controla_inventario=True,
        eliminado=False,
    ).select_related('impuesto_predeterminado').order_by('nombre')
    for producto in productos_base:
        _obtener_inventario_producto(producto)

    productos_todos = Producto.objects.filter(
        empresa=empresa,
        controla_inventario=True,
        eliminado=False,
    ).select_related('impuesto_predeterminado', 'inventario').prefetch_related(
        Prefetch(
            'historial_costos_reales',
            queryset=HistorialCostoRealProducto.objects.select_related('usuario'),
            to_attr='historial_costos_recientes',
        )
    ).order_by('nombre')
    productos = productos_todos
    if q:
        productos = productos.filter(
            Q(nombre__icontains=q) |
            Q(codigo__icontains=q) |
            Q(descripcion__icontains=q)
        )
    if estado_inventario == "alerta":
        productos = productos.filter(inventario__existencias__lte=F("inventario__stock_minimo"))
    elif estado_inventario == "agotados":
        productos = productos.filter(inventario__existencias__lte=0)

    producto_id = request.GET.get('producto')
    producto_seleccionado = None
    movimientos = None

    if producto_id:
        try:
            producto_seleccionado = productos.get(id=int(producto_id))
            movimientos = MovimientoInventario.objects.filter(
                empresa=empresa,
                producto=producto_seleccionado
            ).select_related('factura', 'nota_credito')[:20]
        except (Producto.DoesNotExist, ValueError, TypeError):
            producto_seleccionado = None
            movimientos = None

    resumen = {
        'productos_controlados': productos_todos.count(),
        'stock_total': sum((p.stock_actual for p in productos_todos), Decimal('0.00')),
        'con_alerta': sum(
            1 for p in productos_todos
            if hasattr(p, 'inventario') and p.inventario.existencias <= p.inventario.stock_minimo
        ),
        'agotados': sum(
            1 for p in productos_todos
            if hasattr(p, 'inventario') and p.inventario.existencias <= 0
        ),
        'movimientos': MovimientoInventario.objects.filter(empresa=empresa).count(),
    }
    productos_alerta = [
        p for p in productos_todos
        if hasattr(p, 'inventario') and p.inventario.existencias <= p.inventario.stock_minimo
    ][:8]
    productos = _anotar_existencias_por_bodega(productos, empresa)

    return render(request, "facturacion/inventario_premium.html", {
        "empresa": empresa,
        "productos": productos,
        "resumen": resumen,
        "producto_seleccionado": producto_seleccionado,
        "movimientos": movimientos,
        "productos_alerta": productos_alerta,
        "mostrar_costo_real_inventario": mostrar_costo_real,
        "q": q,
        "estado_inventario": estado_inventario,
        "control_lotes_fefo": control_lotes_fefo,
        "productos_sugeridos": Producto.objects.filter(
            empresa=empresa,
            controla_inventario=True,
            eliminado=False,
        ).order_by('nombre').values_list('nombre', flat=True).distinct(),
    })


@login_required
def inventario_farmaceutico(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_usa_inventario_por_lotes(empresa):
        messages.error(request, "El control de inventario por lotes no esta activo para esta empresa.")
        return redirect("inventario_facturacion", empresa_slug=empresa.slug)

    bodegas = _asegurar_bodegas_farmaceuticas(empresa)
    hoy = timezone.localdate()
    fecha_alerta = hoy + timezone.timedelta(days=60)
    existencias_qs = (
        ExistenciaLoteBodega.objects.filter(empresa=empresa, cantidad__gt=0)
        .select_related("bodega", "lote", "lote__producto")
        .order_by(
            "lote__producto__nombre",
            F("lote__fecha_vencimiento").asc(nulls_last=True),
            "lote__numero_lote",
            "bodega__tipo",
        )
    )
    lotes_alerta = existencias_qs.filter(
        lote__fecha_vencimiento__isnull=False,
        lote__fecha_vencimiento__lte=fecha_alerta,
    )
    # El cuadro FEFO debe reflejar todos los lotes activos del producto. Un
    # recorte global haria que el total visual no coincidiera con inventario.
    existencias = list(existencias_qs)
    productos_lotes = []
    grupos = {}
    for existencia in existencias:
        producto = existencia.lote.producto
        grupo = grupos.get(producto.id)
        if grupo is None:
            grupo = {
                "producto": producto,
                "total": Decimal("0.00"),
                "lotes": [],
                "lotes_ids": set(),
            }
            grupos[producto.id] = grupo
            productos_lotes.append(grupo)
        grupo["total"] += existencia.cantidad
        grupo["lotes"].append(existencia)
        grupo["lotes_ids"].add(existencia.lote_id)
    for grupo in productos_lotes:
        grupo["cantidad_lotes"] = len(grupo.pop("lotes_ids"))

    movimientos_recientes = (
        MovimientoLoteBodega.objects.filter(empresa=empresa)
        .select_related("bodega", "lote", "lote__producto", "factura")[:40]
    )
    resumen_bodegas = []
    for bodega in BodegaInventario.objects.filter(empresa=empresa, activa=True):
        total = existencias_qs.filter(bodega=bodega).aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00")
        resumen_bodegas.append({"bodega": bodega, "total": total})

    return render(request, "facturacion/inventario_farmaceutico.html", {
        "empresa": empresa,
        "bodegas_base": bodegas,
        "existencias": existencias,
        "productos_lotes": productos_lotes,
        "movimientos_recientes": movimientos_recientes,
        "lotes_alerta": lotes_alerta[:30],
        "resumen_bodegas": resumen_bodegas,
        "resumen": {
            "lotes": LoteInventario.objects.filter(empresa=empresa, activo=True).count(),
            "bodegas": BodegaInventario.objects.filter(empresa=empresa, activa=True).count(),
            "unidades": existencias_qs.aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00"),
            "por_vencer": lotes_alerta.values("lote_id").distinct().count(),
        },
        "control_lotes_fefo": _empresa_usa_control_lotes_fefo(empresa),
    })


@login_required
def bodegas_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if not config_avanzada.usa_bodegas_internas:
        messages.error(request, "El modulo de bodegas internas no esta activo para esta empresa.")
        return redirect("inventario_facturacion", empresa_slug=empresa.slug)

    _asegurar_bodegas_farmaceuticas(empresa)
    bodegas = BodegaInventario.objects.filter(empresa=empresa, activa=True).order_by("tipo", "nombre")
    resumen_bodegas = []
    productos_unicos = set()
    for bodega in bodegas:
        existencias = list(
            ExistenciaLoteBodega.objects.filter(
                empresa=empresa,
                bodega=bodega,
                cantidad__gt=0,
            ).select_related("lote__producto")
        )
        producto_ids = {existencia.lote.producto_id for existencia in existencias}
        productos_unicos.update(producto_ids)
        unidades = sum((existencia.cantidad for existencia in existencias), Decimal("0.00"))
        costo_real = sum(
            (
                existencia.cantidad * Decimal(existencia.lote.producto.costo_real_inventario or 0)
                for existencia in existencias
            ),
            Decimal("0.00"),
        )
        valor_venta = sum(
            (
                existencia.cantidad * Decimal(existencia.lote.producto.precio or 0)
                for existencia in existencias
            ),
            Decimal("0.00"),
        )
        resumen_bodegas.append({
            "bodega": bodega,
            "unidades": unidades,
            "productos": len(producto_ids),
            "lotes": len({existencia.lote_id for existencia in existencias}),
            "costo_real": costo_real,
            "valor_venta": valor_venta,
        })

    servicios = Producto.objects.filter(
        empresa=empresa,
        tipo_item="servicio",
        activo=True,
        eliminado=False,
    ).count()
    return render(request, "facturacion/bodegas_dashboard.html", {
        "empresa": empresa,
        "control_lotes_fefo": _empresa_usa_control_lotes_fefo(empresa),
        "resumen_bodegas": resumen_bodegas,
        "mostrar_resumen_comercial": empresa.slug in {"medical_spa", "luque_aestetic"},
        "resumen": {
            "bodegas": bodegas.count(),
            "unidades": sum((item["unidades"] for item in resumen_bodegas), Decimal("0.00")),
            "productos": len(productos_unicos),
            "servicios": servicios,
            "lotes": sum((item["lotes"] for item in resumen_bodegas), 0),
            "costo_real": sum((item["costo_real"] for item in resumen_bodegas), Decimal("0.00")),
            "valor_venta": sum((item["valor_venta"] for item in resumen_bodegas), Decimal("0.00")),
        },
    })


@login_required
def ver_bodega_inventario(request, empresa_slug, bodega_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if not config_avanzada.usa_bodegas_internas:
        messages.error(request, "El modulo de bodegas internas no esta activo para esta empresa.")
        return redirect("inventario_facturacion", empresa_slug=empresa.slug)

    _asegurar_bodegas_farmaceuticas(empresa)
    bodega = get_object_or_404(BodegaInventario, empresa=empresa, id=bodega_id, activa=True)
    existencias = (
        ExistenciaLoteBodega.objects.filter(
            empresa=empresa,
            bodega=bodega,
            cantidad__gt=0,
        )
        .select_related("lote", "lote__producto")
        .order_by("lote__producto__nombre", "lote__fecha_vencimiento", "lote__numero_lote")
    )
    productos = (
        existencias.values(
            "lote__producto",
            "lote__producto__nombre",
            "lote__producto__codigo",
            "lote__producto__unidad_medida",
        )
        .annotate(total=Sum("cantidad"), lotes=Count("lote", distinct=True))
        .order_by("lote__producto__nombre")
    )

    return render(request, "facturacion/ver_bodega_inventario.html", {
        "empresa": empresa,
        "bodega": bodega,
        "productos": productos,
        "existencias": existencias,
        "resumen": {
            "unidades": existencias.aggregate(total=Sum("cantidad"))["total"] or Decimal("0.00"),
            "productos": productos.count(),
            "lotes": existencias.values("lote").distinct().count(),
        },
    })


@transaction.atomic
def _crear_lote_con_movimiento_inicial(*, empresa, datos, usuario):
    """Crea el lote y ambos kardex juntos, sin reutilizar lotes existentes."""
    bloquear_empresas_contables([empresa.pk])
    # Serializar las entradas del producto evita perder incrementos de stock.
    producto = Producto.objects.select_for_update().filter(
        pk=datos["producto"].pk, empresa=empresa,
        activo=True, eliminado=False, controla_inventario=True,
    ).first()
    if not producto:
        raise ValidationError({"producto": "Selecciona un producto disponible de la empresa activa."})
    bodega = BodegaInventario.objects.select_for_update().filter(
        pk=datos["bodega"].pk, empresa=empresa, activa=True,
    ).first()
    if not bodega:
        raise ValidationError({"bodega": "Selecciona una bodega activa de esta empresa."})
    proveedor = datos.get("proveedor")
    if proveedor and not Proveedor.objects.filter(
        pk=proveedor.pk, empresa=empresa, activo=True, cliente_contable__isnull=True,
    ).exists():
        raise ValidationError({"proveedor": "Selecciona un proveedor activo de esta empresa o Sin proveedor."})
    numero_lote = datos["numero_lote"]
    if LoteInventario.objects.filter(
        empresa=empresa, producto=producto, numero_lote=numero_lote,
    ).exists():
        raise ValidationError({"numero_lote": LOT_DUPLICATE_MESSAGE})

    lote = LoteInventario(
        empresa=empresa, producto=producto, numero_lote=numero_lote,
        fecha_vencimiento=datos["fecha_vencimiento"], proveedor=proveedor, activo=True,
    )
    lote.full_clean(validate_unique=False)
    cantidad = datos["cantidad"]
    inventario = _obtener_inventario_producto(producto)
    # La cantidad individual puede ser válida y exceder la capacidad del saldo.
    try:
        InventarioProducto._meta.get_field("existencias").clean(
            inventario.existencias + cantidad, inventario,
        )
    except ValidationError as exc:
        raise ValidationError({"cantidad": "La cantidad supera el saldo máximo permitido para este producto."}) from exc
    lote.save(force_insert=True)
    observacion = datos.get("observacion") or "Entrada manual de lote farmaceutico."
    _registrar_movimiento_lote_bodega(
        empresa=empresa, bodega=bodega, lote=lote, tipo="entrada", cantidad=cantidad,
        referencia=f"Lote {numero_lote}", observacion=observacion, usuario=usuario,
    )
    _registrar_movimiento_inventario(
        empresa=empresa, producto=producto, bodega=bodega, tipo="entrada", cantidad=cantidad,
        referencia=f"Lote {numero_lote}", observacion=observacion, usuario=usuario,
    )
    return lote


def _agregar_error_validacion_lote(form, error):
    """No enviar al navegador mensajes técnicos de modelos o servicios."""
    mensajes = {
        "producto": "Selecciona un producto disponible de la empresa activa.",
        "bodega": "Selecciona una bodega activa de esta empresa.",
        "proveedor": "Selecciona un proveedor activo de esta empresa o Sin proveedor.",
        "numero_lote": "Revisa el número de lote; debe tener entre 1 y 80 caracteres.",
        "fecha_vencimiento": "Ingresa una fecha de vencimiento válida.",
        "cantidad": "Revisa la cantidad; debe ser mayor que cero y no exceder el saldo máximo permitido.",
        "observacion": "Revisa la observación ingresada.",
    }
    if hasattr(error, "message_dict"):
        for campo, errores in error.message_dict.items():
            if campo in mensajes:
                mensaje = LOT_DUPLICATE_MESSAGE if campo == "numero_lote" and LOT_DUPLICATE_MESSAGE in errores else mensajes[campo]
                form.add_error(campo, mensaje)
            else:
                form.add_error(None, "No fue posible registrar el movimiento inicial. Revise los datos del lote.")
    else:
        form.add_error(None, "No fue posible registrar el movimiento inicial. Revise los datos del lote.")


@login_required
def crear_lote_inventario(request, empresa_slug):
    from .mobile_stock_operations import (
        autorizar_stock_app, errores_estructura_stock_app, es_stock_app,
        render_stock_app, validar_relaciones_stock_app, volver_stock_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_stock_app(request, empresa)
    if modo_app:
        # El flujo móvil conserva el contrato y las validaciones originales.
        # La autorización debe ocurrir antes de crear configuración o bodegas.
        autorizar_stock_app(request, empresa, "entrada_lote")
        validar_relaciones_stock_app(empresa)
        if not _empresa_usa_inventario_por_lotes(empresa):
            messages.error(request, "El control de inventario por lotes no esta activo para esta empresa.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)

        bodegas = _asegurar_bodegas_farmaceuticas(empresa)
        productos = Producto.objects.filter(
            empresa=empresa, activo=True, controla_inventario=True,
        ).order_by("nombre")
        proveedores = Proveedor.objects.filter(
            cliente_contable__isnull=True, empresa=empresa, activo=True,
        ).order_by("nombre")
        bodegas_activas = BodegaInventario.objects.filter(
            empresa=empresa, activa=True,
        ).order_by("tipo", "nombre")
        errores_app = errores_estructura_stock_app(request, empresa, "entrada_lote")
        if errores_app:
            return render_stock_app(
                request, empresa, "entrada_lote", productos=productos,
                proveedores=proveedores, bodegas=bodegas_activas,
                bodega_principal=bodegas["principal"], errores=errores_app,
            )

        if request.method == "POST":
            producto = productos.filter(id=request.POST.get("producto")).first()
            bodega = bodegas_activas.filter(id=request.POST.get("bodega")).first()
            numero_lote = request.POST.get("numero_lote", "").strip()
            cantidad_raw = request.POST.get("cantidad", "").strip()
            fecha_vencimiento = request.POST.get("fecha_vencimiento") or None
            vencimiento_rapido = request.POST.get("fecha_vencimiento_rapida", "").strip()
            proveedor = proveedores.filter(id=request.POST.get("proveedor") or None).first()
            try:
                cantidad = Decimal(cantidad_raw)
            except InvalidOperation:
                cantidad = Decimal("0.00")
            try:
                fecha_vencimiento = fecha_vencimiento or _parse_vencimiento_lote_rapido(vencimiento_rapido)
            except ValidationError as exc:
                messages.error(request, str(exc))
                fecha_vencimiento = "__invalida__"

            if fecha_vencimiento == "__invalida__":
                pass
            elif _empresa_usa_control_lotes_fefo(empresa) and not fecha_vencimiento:
                messages.error(request, "La fecha de vencimiento es obligatoria para registrar un lote FEFO.")
            elif not producto or not bodega or not numero_lote or cantidad <= 0:
                messages.error(request, "Completa producto, bodega, lote y cantidad mayor que cero.")
            else:
                try:
                    # El flujo móvil histórico no promete una transacción única:
                    # cada movimiento conserva su atomicidad propia.
                    bloquear_empresas_contables([empresa.pk])
                    lote, _ = LoteInventario.objects.get_or_create(
                        empresa=empresa,
                        producto=producto,
                        numero_lote=numero_lote,
                        defaults={
                            "fecha_vencimiento": fecha_vencimiento,
                            "proveedor": proveedor,
                            "activo": True,
                        },
                    )
                    lote.fecha_vencimiento = fecha_vencimiento
                    lote.proveedor = proveedor
                    lote.activo = True
                    lote.save(update_fields=["fecha_vencimiento", "proveedor", "activo"])
                    observacion = (
                        request.POST.get("observacion", "").strip()
                        or "Entrada manual de lote farmaceutico."
                    )
                    _registrar_movimiento_lote_bodega(
                        empresa=empresa, bodega=bodega, lote=lote, tipo="entrada",
                        cantidad=cantidad, referencia=f"Lote {numero_lote}",
                        observacion=observacion,
                        usuario=request.user,
                    )
                    _registrar_movimiento_inventario(
                        empresa=empresa, producto=producto, tipo="entrada",
                        cantidad=cantidad, referencia=f"Lote {numero_lote}",
                        observacion=observacion,
                        usuario=request.user,
                    )
                except ValidationError as exc:
                    messages.error(request, "; ".join(exc.messages))
                else:
                    messages.success(request, "Lote registrado correctamente.")
                    return volver_stock_app(empresa)

        return render_stock_app(
            request, empresa, "entrada_lote", productos=productos,
            proveedores=proveedores, bodegas=bodegas_activas,
            bodega_principal=bodegas["principal"],
        )

    form = RegistrarLoteInventarioForm(
        request.POST if request.method == "POST" else None, empresa=empresa,
    )
    if not form.is_bound:
        # add_error también se usa si falla la preparación de un GET.
        form.cleaned_data = {}
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    referencia_error = uuid4().hex[:12].upper()
    try:
        if not _empresa_usa_inventario_por_lotes(empresa):
            messages.error(request, "El control de inventario por lotes no esta activo para esta empresa.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
        # La preparación del GET también puede fallar: revertir las bodegas base.
        with transaction.atomic():
            bodegas = _asegurar_bodegas_farmaceuticas(empresa)
        if request.method == "POST":
            if form.is_valid():
                _crear_lote_con_movimiento_inicial(
                    empresa=empresa, datos=form.cleaned_data, usuario=request.user,
                )
                messages.success(request, "Lote registrado correctamente.")
                if next_url and url_has_allowed_host_and_scheme(
                    next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
                ):
                    return redirect(next_url)
                return redirect("inventario_farmaceutico", empresa_slug=empresa.slug)
            logger.warning(
                "Validación de lote rechazada empresa=%s usuario=%s referencia=%s errores=%s",
                empresa.pk, request.user.pk, referencia_error, form.errors.as_json(),
            )
        else:
            form.initial["bodega"] = bodegas["principal"].pk
            if request.GET.get("producto"):
                try:
                    producto = form.fields["producto"].clean(request.GET["producto"])
                    form.initial["producto"] = producto.pk
                except ValidationError:
                    logger.warning(
                        "Producto preseleccionado inválido empresa=%s usuario=%s referencia=%s",
                        empresa.pk, request.user.pk, referencia_error, exc_info=True,
                    )
                    form.add_error("producto", "Selecciona un producto disponible de la empresa activa.")
    except ValidationError as exc:
        logger.warning(
            "Validación al registrar lote empresa=%s usuario=%s referencia=%s",
            empresa.pk, request.user.pk, referencia_error, exc_info=True,
        )
        _agregar_error_validacion_lote(form, exc)
    except IntegrityError:
        logger.warning(
            "Integridad al registrar lote empresa=%s usuario=%s referencia=%s",
            empresa.pk, request.user.pk, referencia_error, exc_info=True,
        )
        # Consultar después de salir de atomic: la conexión ya no está rota.
        producto = form.cleaned_data.get("producto") if hasattr(form, "cleaned_data") else None
        numero_lote = form.cleaned_data.get("numero_lote") if hasattr(form, "cleaned_data") else None
        duplicado = False
        if producto and numero_lote:
            try:
                duplicado = LoteInventario.objects.filter(
                    empresa=empresa, producto=producto, numero_lote=numero_lote,
                ).exists()
            except Exception:
                logger.exception("Error comprobando lote duplicado referencia=%s", referencia_error)
        if duplicado:
            form.add_error("numero_lote", LOT_DUPLICATE_MESSAGE)
        else:
            form.add_error(None, "No fue posible registrar el movimiento inicial. Revise los datos del lote e intente nuevamente.")
    except (ValueError, InvalidOperation):
        logger.warning(
            "Formato inválido al registrar lote empresa=%s usuario=%s referencia=%s",
            empresa.pk, request.user.pk, referencia_error, exc_info=True,
        )
        form.add_error(None, "Hay datos con un formato no válido. Revise los datos del lote e intente nuevamente.")
    except Exception:
        logger.exception(
            "Error inesperado al registrar lote empresa=%s usuario=%s referencia=%s",
            empresa.pk, request.user.pk, referencia_error,
        )
        form.add_error(None, "No fue posible registrar el lote. Revise los datos o contacte soporte. "
                       f"Código de referencia: {referencia_error}")

    return render(request, "facturacion/crear_lote_inventario.html", {
        "empresa": empresa,
        "form": form,
        "next": next_url,
        "valores": request.POST if request.method == "POST" else {},
    })


@login_required
def traslado_inventario_farmaceutico(request, empresa_slug):
    from .mobile_stock_operations import (
        autorizar_stock_app, errores_estructura_stock_app, es_stock_app,
        render_stock_app, validar_relaciones_stock_app, volver_stock_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_stock_app(request, empresa)
    if modo_app:
        autorizar_stock_app(request, empresa, "transferencia")
        validar_relaciones_stock_app(empresa)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if not config_avanzada.usa_bodegas_internas:
        if modo_app:
            return render_stock_app(request, empresa, "transferencia", readiness_reason="Los traslados internos no están habilitados. Revise la configuración existente con un administrador autorizado.")
        messages.error(request, "Los traslados internos no estan activos para esta empresa.")
        return redirect("inventario_facturacion", empresa_slug=empresa.slug)

    _asegurar_bodegas_farmaceuticas(empresa)
    bodegas = BodegaInventario.objects.filter(empresa=empresa, activa=True).order_by("tipo", "nombre")
    existencias = (
        ExistenciaLoteBodega.objects.filter(empresa=empresa, cantidad__gt=0)
        .select_related("bodega", "lote", "lote__producto")
        .order_by("lote__producto__nombre", "lote__fecha_vencimiento")
    )

    if modo_app:
        errores_app = errores_estructura_stock_app(request, empresa, "transferencia")
        if errores_app:
            return render_stock_app(request, empresa, "transferencia", bodegas=bodegas, existencias=existencias, errores=errores_app)
    if request.method == "POST":
        existencia = existencias.filter(id=request.POST.get("existencia")).first()
        bodega_destino = bodegas.filter(id=request.POST.get("bodega_destino")).first()
        cantidad_raw = request.POST.get("cantidad", "").strip()
        try:
            cantidad = Decimal(cantidad_raw)
        except InvalidOperation:
            cantidad = Decimal("0.00")

        if not existencia or not bodega_destino or cantidad <= 0:
            messages.error(request, "Selecciona lote, destino y cantidad mayor que cero.")
        elif existencia.bodega_id == bodega_destino.id:
            messages.error(request, "La bodega destino debe ser diferente a la bodega origen.")
        elif cantidad > existencia.cantidad:
            messages.error(request, "No puedes trasladar mas unidades que las disponibles.")
        else:
            referencia = f"Traslado {existencia.bodega.nombre} -> {bodega_destino.nombre}"
            observacion = request.POST.get("observacion", "").strip()
            with transaction.atomic():
                _registrar_movimiento_lote_bodega(
                    empresa=empresa,
                    bodega=existencia.bodega,
                    lote=existencia.lote,
                    tipo="traslado_salida",
                    cantidad=cantidad,
                    referencia=referencia,
                    observacion=observacion,
                    usuario=request.user,
                )
                _registrar_movimiento_lote_bodega(
                    empresa=empresa,
                    bodega=bodega_destino,
                    lote=existencia.lote,
                    tipo="traslado_entrada",
                    cantidad=cantidad,
                    referencia=referencia,
                    observacion=observacion,
                    usuario=request.user,
                )
            messages.success(request, "Traslado registrado correctamente.")
            if modo_app:
                return volver_stock_app(empresa)
            return redirect("inventario_farmaceutico", empresa_slug=empresa.slug)

    if modo_app:
        return render_stock_app(request, empresa, "transferencia", bodegas=bodegas, existencias=existencias)
    return render(request, "facturacion/traslado_inventario_farmaceutico.html", {
        "empresa": empresa,
        "existencias": existencias,
        "bodegas": bodegas,
    })


@login_required
def traslado_rapido_farmaceutico(request, empresa_slug):
    from .mobile_transfers import (
        EMPRESAS_TRANSFERENCIA_SELECTORES,
        es_transferencia_app,
        preparar_transferencia_app,
        render_transferencia_app,
        validar_cantidad_transferencia_app,
        volver_transferencia_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_transferencia_app(request, empresa)
    if modo_app:
        preparacion = preparar_transferencia_app(request, empresa)
        if not preparacion["ready"]:
            return render_transferencia_app(request, {
                "empresa": empresa, "rutas": {}, "ruta_key": "", "ruta": {},
                "existencias": (), "bodegas": (),
                "usar_selectores_bodega": empresa.slug in EMPRESAS_TRANSFERENCIA_SELECTORES,
                "mobile_transfer_ready": False,
                "mobile_transfer_unavailable_reason": preparacion["reason"],
            })
        config_avanzada = preparacion["config_avanzada"]
        bodegas_base = preparacion["bodegas_base"]
    else:
        config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
        if not config_avanzada.usa_bodegas_internas:
            messages.error(request, "Los traslados internos no estan activos para esta empresa.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)

        bodegas_base = _asegurar_bodegas_farmaceuticas(empresa)
    usar_selectores_bodega = empresa.slug in EMPRESAS_TRANSFERENCIA_SELECTORES
    filtros_existencias_transferibles = {
        "empresa": empresa,
        "cantidad__gt": 0,
        "lote__activo": True,
        "lote__producto__tipo_item": "producto",
        "lote__producto__controla_inventario": True,
        "lote__producto__activo": True,
        "lote__producto__eliminado": False,
    }
    if usar_selectores_bodega:
        bodegas_activas = BodegaInventario.objects.filter(
            empresa=empresa,
            activa=True,
        ).order_by("tipo", "nombre")
        origen_id = request.POST.get("bodega_origen") or request.GET.get("bodega_origen")
        destino_id = request.POST.get("bodega_destino") or request.GET.get("bodega_destino")
        if modo_app and request.method == "POST":
            origen_id = request.POST.get("bodega_origen") or None
            destino_id = request.POST.get("bodega_destino") or None
        bodega_origen = bodegas_activas.filter(
            id=origen_id
        ).first()
        if not bodega_origen and request.method != "POST":
            bodega_con_stock_id = (
                ExistenciaLoteBodega.objects.filter(
                    **filtros_existencias_transferibles,
                    bodega__activa=True,
                )
                .order_by("bodega__tipo", "bodega__nombre", "bodega_id")
                .values_list("bodega_id", flat=True)
                .first()
            )
            bodega_origen = (
                bodegas_activas.filter(id=bodega_con_stock_id).first()
                or bodegas_activas.first()
            )

        bodega_destino = bodegas_activas.filter(
            id=destino_id
        ).first()
        if request.method != "POST" and (
            not bodega_destino or bodega_destino.id == bodega_origen.id
        ):
            bodega_destino = bodegas_activas.exclude(id=bodega_origen.id).first()

        ruta = {
            "label": (
                f"{bodega_origen.nombre} -> {bodega_destino.nombre}"
                if bodega_origen and bodega_destino
                else "Selecciona origen y destino"
            ),
            "origen": bodega_origen,
            "destino": bodega_destino,
        }
        ruta_key = ""
        rutas = {}
    elif empresa.slug == "luque_aestetic":
        rutas = {
            "principal_clinica": {
                "label": "Principal -> Clinica",
                "origen": bodegas_base["principal"],
                "destino": bodegas_base["provisional"],
            },
            "clinica_principal": {
                "label": "Clinica -> Principal",
                "origen": bodegas_base["provisional"],
                "destino": bodegas_base["principal"],
            },
        }
        ruta_default = "principal_clinica"
    else:
        rutas = {
            "principal_provisional": {
                "label": "Principal -> Provisional",
                "origen": bodegas_base["principal"],
                "destino": bodegas_base["provisional"],
            },
            "principal_vitrina": {
                "label": "Principal -> Vitrina",
                "origen": bodegas_base["principal"],
                "destino": bodegas_base["vitrina"],
            },
            "provisional_vitrina": {
                "label": "Provisional -> Vitrina",
                "origen": bodegas_base["provisional"],
                "destino": bodegas_base["vitrina"],
            },
        }
        ruta_default = "principal_vitrina"

    if not usar_selectores_bodega:
        ruta_key = request.POST.get("ruta") or request.GET.get("ruta") or ruta_default
        ruta = rutas.get(ruta_key, rutas[ruta_default])
    existencias = (
        ExistenciaLoteBodega.objects.filter(
            bodega=ruta["origen"],
            **filtros_existencias_transferibles,
        )
        .select_related("lote", "lote__producto", "bodega")
        .order_by("lote__producto__nombre", "lote__fecha_vencimiento", "lote__numero_lote", "id")
    )
    productos_por_id = {}
    for existencia_item in existencias:
        producto = existencia_item.lote.producto
        item = productos_por_id.get(producto.id)
        if item is None:
            item = {
                "producto": producto,
                "disponible": Decimal("0.00"),
                "lotes": 0,
            }
            productos_por_id[producto.id] = item
        item["disponible"] += existencia_item.cantidad
        item["lotes"] += 1
    productos_transferencia = []
    productos_catalogo = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        eliminado=False,
        tipo_item="producto",
    ).order_by("nombre", "codigo", "id")
    for producto in productos_catalogo:
        productos_transferencia.append(productos_por_id.get(producto.id) or {
            "producto": producto,
            "disponible": Decimal("0.00"),
            "lotes": 0,
        })

    producto_seleccionado_id = request.POST.get("producto", "")
    if not producto_seleccionado_id and request.POST.get("existencia"):
        existencia_seleccionada = existencias.filter(id=request.POST.get("existencia")).first()
        if existencia_seleccionada:
            producto_seleccionado_id = str(existencia_seleccionada.lote.producto_id)
    contexto = {
        "empresa": empresa,
        "rutas": rutas,
        "ruta_key": ruta_key,
        "ruta": ruta,
        "existencias": existencias,
        "productos_transferencia": productos_transferencia,
        "producto_seleccionado_id": str(producto_seleccionado_id),
        "bodegas": bodegas_activas if usar_selectores_bodega else (),
        "usar_selectores_bodega": usar_selectores_bodega,
    }

    if request.method == "POST":
        if modo_app and ruta["origen"] and ruta["destino"] and ruta["origen"].id != ruta["destino"].id:
            error_cantidad = validar_cantidad_transferencia_app(request, contexto)
            if error_cantidad:
                messages.error(request, error_cantidad)
                return render_transferencia_app(request, contexto)
        existencia_id = request.POST.get("existencia")
        if modo_app and not existencia_id:
            existencia_id = None
        existencia = existencias.filter(id=existencia_id).first()
        cantidad_raw = request.POST.get("cantidad", "").strip()
        try:
            cantidad = Decimal(cantidad_raw)
        except InvalidOperation:
            cantidad = Decimal("0.00")

        if usar_selectores_bodega and (not ruta["origen"] or not ruta["destino"]):
            messages.error(request, "Selecciona bodegas de origen y destino activas.")
        elif usar_selectores_bodega and ruta["origen"].id == ruta["destino"].id:
            messages.error(request, "La bodega destino debe ser diferente a la bodega origen.")
        elif not existencia or cantidad <= 0:
            messages.error(request, "Selecciona un lote disponible y una cantidad mayor que cero.")
        elif cantidad > existencia.cantidad:
            messages.error(request, "La cantidad supera lo disponible en la bodega origen.")
        else:
            referencia = f"Rapido {ruta['origen'].nombre} -> {ruta['destino'].nombre}"
            observacion = request.POST.get("observacion", "").strip() or "Traslado rapido de inventario farmaceutico."
            _guardar_traslado_rapido_inventario(
                empresa=empresa, existencia=existencia, destino=ruta["destino"],
                cantidad=cantidad, referencia=referencia, observacion=observacion,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Traslado rapido realizado: {cantidad:.2f} unidad(es) de {existencia.lote.producto.nombre} hacia {ruta['destino'].nombre}."
            )
            if modo_app:
                return volver_transferencia_app(empresa, ruta, ruta_key, usar_selectores_bodega)
            if usar_selectores_bodega:
                return redirect(
                    f"{request.path}?bodega_origen={ruta['origen'].id}&bodega_destino={ruta['destino'].id}"
                )
            return redirect(f"{request.path}?ruta={ruta_key}")

    if modo_app:
        return render_transferencia_app(request, contexto)
    return render(request, "facturacion/traslado_rapido_farmaceutico.html", contexto)


@transaction.atomic
def _guardar_traslado_rapido_inventario(*, empresa, existencia, destino, cantidad,
                                      referencia, observacion, usuario):
    """Original paired lot movements; presentation and permissions stay outside."""
    _registrar_movimiento_lote_bodega(
        empresa=empresa, bodega=existencia.bodega, lote=existencia.lote,
        tipo="traslado_salida", cantidad=cantidad, referencia=referencia,
        observacion=observacion, usuario=usuario,
    )
    return _registrar_movimiento_lote_bodega(
        empresa=empresa, bodega=destino, lote=existencia.lote,
        tipo="traslado_entrada", cantidad=cantidad, referencia=referencia,
        observacion=observacion, usuario=usuario,
    )


def _existencias_regalia_producto(empresa, producto, bodega):
    existencias = ExistenciaLoteBodega.objects.select_for_update().filter(
        empresa=empresa,
        bodega=bodega,
        lote__producto=producto,
        lote__activo=True,
        cantidad__gt=0,
    )
    if _empresa_usa_control_lotes_fefo(empresa):
        hoy = timezone.localdate()
        existencias = existencias.filter(
            Q(lote__fecha_vencimiento__isnull=True) | Q(lote__fecha_vencimiento__gte=hoy)
        )
    return existencias.select_related("lote", "bodega").order_by(
        F("lote__fecha_vencimiento").asc(nulls_last=True),
        "lote__fecha_creacion",
        "id",
    )


@login_required
def regalias_buscar_productos(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    q = (request.GET.get("q") or "").strip()
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    bodega = None
    if config.usa_bodegas_internas and request.GET.get("bodega"):
        bodega = BodegaInventario.objects.filter(
            id=request.GET.get("bodega"), empresa=empresa, activa=True
        ).first()
        if not bodega:
            return JsonResponse({"resultados": []})
    return JsonResponse({"resultados": _datos_productos_regalia(empresa, q=q, bodega=bodega)})


def _datos_productos_regalia(empresa, *, q="", bodega=None, limite=None):
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    productos = Producto.objects.filter(
        empresa=empresa,
        tipo_item="producto",
        controla_inventario=True,
        activo=True,
        eliminado=False,
    )
    if q:
        productos = productos.filter(
            Q(nombre__icontains=q) | Q(codigo__icontains=q) | Q(descripcion__icontains=q)
        )

    if config.usa_bodegas_internas:
        filtro_existencias = Q(
            lotes_inventario__existencias_bodega__empresa=empresa,
            lotes_inventario__existencias_bodega__bodega__activa=True,
            lotes_inventario__existencias_bodega__cantidad__gt=0,
            lotes_inventario__activo=True,
        )
        if bodega:
            filtro_existencias &= Q(lotes_inventario__existencias_bodega__bodega=bodega)
        if _empresa_usa_control_lotes_fefo(empresa):
            hoy = timezone.localdate()
            filtro_existencias &= (
                Q(lotes_inventario__fecha_vencimiento__isnull=True)
                | Q(lotes_inventario__fecha_vencimiento__gte=hoy)
            )
        productos = productos.annotate(
            disponible=Sum("lotes_inventario__existencias_bodega__cantidad", filter=filtro_existencias)
        )
    else:
        productos = productos.select_related("inventario")

    productos = productos.order_by("nombre")
    if limite:
        productos = productos[:limite]
    resultados = []
    for producto in productos:
        disponible = (
            producto.disponible or Decimal("0.00")
            if config.usa_bodegas_internas
            else getattr(getattr(producto, "inventario", None), "existencias", Decimal("0.00"))
        )
        resultados.append({
            "id": producto.id,
            "nombre": producto.nombre,
            "codigo": producto.codigo or "",
            "descripcion": (producto.descripcion or "")[:100],
            "disponible": f"{disponible:.2f}",
            "unidad": producto.get_unidad_medida_display(),
            "alcance": "bodega" if config.usa_bodegas_internas and bodega else "total",
        })
    return resultados


@login_required
def regalias_inventario(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    usa_bodegas = config.usa_bodegas_internas
    bodegas = BodegaInventario.objects.none()
    if usa_bodegas:
        _asegurar_bodegas_farmaceuticas(empresa)
        bodegas = BodegaInventario.objects.filter(empresa=empresa, activa=True).order_by("tipo", "nombre")

    lineas_regalia = [{"producto_id": "", "cantidad": ""}]
    if request.method == "POST":
        producto_ids_raw = request.POST.getlist("producto_id")
        cantidades_raw = request.POST.getlist("cantidad")
        lineas_regalia = [
            {"producto_id": producto_id, "cantidad": cantidades_raw[indice] if indice < len(cantidades_raw) else ""}
            for indice, producto_id in enumerate(producto_ids_raw)
        ] or [{"producto_id": "", "cantidad": ""}]
        bodega = None
        if usa_bodegas:
            bodega = bodegas.filter(id=request.POST.get("bodega")).first()

        error_validacion = None
        cantidades_por_producto = {}
        ids_validos = []
        for indice, linea in enumerate(lineas_regalia, start=1):
            producto_id = (linea["producto_id"] or "").strip()
            cantidad_raw = (linea["cantidad"] or "").strip()
            if not producto_id and not cantidad_raw:
                continue
            if not producto_id.isdigit():
                error_validacion = f"Selecciona un producto valido en la linea {indice}."
                break
            try:
                cantidad = Decimal(cantidad_raw)
            except InvalidOperation:
                cantidad = Decimal("0.00")
            if not cantidad.is_finite() or cantidad <= 0:
                error_validacion = f"La cantidad de la linea {indice} debe ser mayor que cero."
                break
            producto_id_int = int(producto_id)
            ids_validos.append(producto_id_int)
            cantidades_por_producto[producto_id_int] = (
                cantidades_por_producto.get(producto_id_int, Decimal("0.00")) + cantidad
            )

        productos = {
            producto.id: producto
            for producto in Producto.objects.filter(
                id__in=set(ids_validos),
                empresa=empresa,
                tipo_item="producto",
                controla_inventario=True,
                activo=True,
                eliminado=False,
            )
        }
        if not error_validacion and not cantidades_por_producto:
            error_validacion = "Agrega al menos un producto a la regalia."
        elif not error_validacion and len(productos) != len(set(ids_validos)):
            error_validacion = "Una de las lineas contiene un producto invalido o un servicio."
        elif not error_validacion and usa_bodegas and not bodega:
            error_validacion = "Selecciona la bodega de origen."

        if error_validacion:
            messages.error(request, error_validacion)
        else:
            observacion = (request.POST.get("observacion") or "").strip()
            referencia = f"Regalia {timezone.localtime():%Y%m%d-%H%M%S-%f}"
            try:
                with transaction.atomic():
                    bloquear_empresas_contables([empresa.pk])
                    inventarios = {
                        inventario.producto_id: inventario
                        for inventario in InventarioProducto.objects.select_for_update().filter(
                            empresa=empresa, producto_id__in=cantidades_por_producto
                        )
                    }
                    existencias_preparadas = {}
                    # Se valida el documento completo antes de realizar la primera rebaja.
                    for producto_id, cantidad in cantidades_por_producto.items():
                        producto = productos[producto_id]
                        inventario = inventarios.get(producto_id)
                        disponible_general = inventario.existencias if inventario else Decimal("0.00")
                        if cantidad > disponible_general:
                            raise ValidationError(
                                f"{producto.nombre}: solicitado {cantidad:.2f}, disponible {disponible_general:.2f}."
                            )
                        if not bodega:
                            continue
                        existencias = list(_existencias_regalia_producto(empresa, producto, bodega))
                        disponible_bodega = sum(
                            (existencia.cantidad for existencia in existencias), Decimal("0.00")
                        )
                        if cantidad > disponible_bodega:
                            raise ValidationError(
                                f"{producto.nombre}: solicitado {cantidad:.2f}, en {bodega.nombre} hay {disponible_bodega:.2f}."
                            )
                        existencias_preparadas[producto_id] = existencias

                    for producto_id, cantidad in cantidades_por_producto.items():
                        producto = productos[producto_id]
                        pendiente = cantidad
                        for existencia in existencias_preparadas.get(producto_id, []):
                            if pendiente <= 0:
                                break
                            salida = min(pendiente, existencia.cantidad)
                            _registrar_movimiento_lote_bodega(
                                empresa=empresa,
                                bodega=bodega,
                                lote=existencia.lote,
                                tipo="regalia",
                                cantidad=salida,
                                referencia=referencia,
                                observacion=observacion or "Salida de inventario sin factura por regalia.",
                                usuario=request.user,
                            )
                            pendiente -= salida
                        _registrar_movimiento_inventario(
                            empresa=empresa,
                            producto=producto,
                            bodega=bodega,
                            tipo="regalia",
                            cantidad=cantidad,
                            referencia=referencia,
                            observacion=observacion or "Salida de inventario sin factura por regalia.",
                            usuario=request.user,
                        )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            else:
                messages.success(
                    request,
                    f"Regalia registrada correctamente con {len(cantidades_por_producto)} producto(s).",
                )
                return redirect("regalias_inventario", empresa_slug=empresa.slug)

    historial_lotes = MovimientoLoteBodega.objects.filter(
        empresa=empresa, tipo="regalia"
    ).select_related("lote", "lote__producto", "bodega", "usuario")[:100]
    historial_general = MovimientoInventario.objects.filter(
        empresa=empresa, tipo="regalia", bodega__isnull=True
    ).select_related("producto", "usuario")[:100]
    return render(request, "facturacion/regalias_inventario.html", {
        "empresa": empresa,
        "usa_bodegas": usa_bodegas,
        "bodegas": bodegas,
        "historial_lotes": historial_lotes,
        "historial_general": historial_general,
        "control_lotes_fefo": _empresa_usa_control_lotes_fefo(empresa),
        "productos_regalia": _datos_productos_regalia(empresa),
        "lineas_regalia": lineas_regalia,
    })


@login_required
def ajustar_inventario(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    if request.method == "POST":
        form = AjusteInventarioForm(request.POST, empresa=empresa)
        if form.is_valid():
            producto = form.cleaned_data['producto']
            tipo_ajuste = form.cleaned_data['tipo_ajuste']
            cantidad = form.cleaned_data['cantidad']
            observacion = form.cleaned_data['observacion']
            stock_minimo = form.cleaned_data['stock_minimo']

            if _empresa_usa_control_lotes_fefo(empresa) and tipo_ajuste == 'ajuste_entrada':
                messages.error(
                    request,
                    "Para sumar existencias registra el lote, vencimiento y bodega desde Lotes y Vencimientos.",
                )
                return redirect("crear_lote_inventario", empresa_slug=empresa.slug)

            referencia = f"Ajuste manual {timezone.now().strftime('%Y-%m-%d')}"
            observacion_final = observacion or 'Ajuste manual de inventario.'
            try:
                _guardar_ajuste_inventario(
                    empresa=empresa, producto=producto, tipo_ajuste=tipo_ajuste,
                    cantidad=cantidad, stock_minimo=stock_minimo,
                    referencia=referencia, observacion=observacion_final,
                    usuario=request.user,
                )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
                return render(request, "facturacion/ajustar_inventario.html", {
                    "empresa": empresa,
                    "form": form,
                })
            messages.success(request, "Inventario ajustado correctamente.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
    else:
        form = AjusteInventarioForm(empresa=empresa)

    return render(request, "facturacion/ajustar_inventario.html", {
        "empresa": empresa,
        "form": form,
    })


@transaction.atomic
def _guardar_ajuste_inventario(*, empresa, producto, tipo_ajuste, cantidad,
                               stock_minimo, referencia, observacion, usuario):
    """Original stock-minimum, FEFO and manual-movement save in one transaction."""
    bloquear_empresas_contables([empresa.pk])
    inventario = _obtener_inventario_producto(producto)
    if stock_minimo is not None:
        inventario.stock_minimo = stock_minimo
        inventario.save(update_fields=['stock_minimo', 'fecha_actualizacion'])
    if _empresa_usa_control_lotes_fefo(empresa) and tipo_ajuste == 'ajuste_salida':
        _registrar_ajuste_salida_fefo(
            empresa=empresa, producto=producto, cantidad=cantidad,
            referencia=referencia, observacion=observacion, usuario=usuario,
        )
    return _registrar_movimiento_inventario(
        empresa=empresa, producto=producto, tipo=tipo_ajuste,
        cantidad=cantidad, referencia=referencia, observacion=observacion, usuario=usuario,
    )


@login_required
def entrada_inventario(request, empresa_slug):
    from .mobile_stock_operations import autorizar_stock_app, es_stock_app, url_stock_app, validar_relaciones_stock_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_stock_app(request, empresa)
    if modo_app:
        autorizar_stock_app(request, empresa, "entrada")
        validar_relaciones_stock_app(empresa)
    if _empresa_usa_control_lotes_fefo(empresa):
        messages.info(request, "Registra la entrada con su lote y vencimiento para mantener el control FEFO.")
        if modo_app:
            return redirect(url_stock_app(empresa, **({"producto": request.GET["producto"]} if "producto" in request.GET else {})))
        return redirect("crear_lote_inventario", empresa_slug=empresa.slug)
    if empresa.slug in {"hospital_mia", "medical_spa"}:
        _asegurar_bodegas_farmaceuticas(empresa)

    if request.method == "POST":
        form = EntradaInventarioForm(request.POST, empresa=empresa)
        if form.is_valid():
            producto = form.cleaned_data['producto']
            bodega = form.cleaned_data.get('bodega')
            cantidad = form.cleaned_data['cantidad']
            referencia = form.cleaned_data['referencia']
            observacion = form.cleaned_data['observacion']
            stock_minimo = form.cleaned_data['stock_minimo']

            try:
                with transaction.atomic():
                    bloquear_empresas_contables([empresa.pk])
                    inventario = _obtener_inventario_producto(producto)
                    if stock_minimo is not None:
                        inventario.stock_minimo = stock_minimo
                        inventario.save(update_fields=['stock_minimo', 'fecha_actualizacion'])

                    _registrar_movimiento_inventario(
                        empresa=empresa,
                        producto=producto,
                        bodega=bodega,
                        tipo='entrada',
                        cantidad=cantidad,
                        referencia=referencia,
                        observacion=observacion or 'Entrada formal de inventario.',
                        usuario=request.user,
                    )
                    if bodega:
                        _registrar_movimiento_lote_bodega(
                            empresa=empresa,
                            bodega=bodega,
                            lote=_obtener_lote_generico(producto),
                            tipo='entrada',
                            cantidad=cantidad,
                            referencia=referencia,
                            observacion=observacion or 'Entrada formal de inventario.',
                            usuario=request.user,
                        )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
                return render(request, "facturacion/entrada_inventario.html", {"empresa": empresa, "form": form})
            destino = f" en {bodega.nombre}" if bodega else ""
            messages.success(request, f"Entrada de inventario registrada correctamente{destino}.")
            return redirect("inventario_facturacion", empresa_slug=empresa.slug)
    else:
        form = EntradaInventarioForm(empresa=empresa)

    return render(request, "facturacion/entrada_inventario.html", {
        "empresa": empresa,
        "form": form,
    })


@login_required
@require_POST
def entrada_inventario_rapida_app(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug, activa=True)
    if empresa.slug != "hospital_mia":
        return JsonResponse({"ok": False, "error": "Esta entrada rápida solo está disponible en Hospital Mía."}, status=404)
    if not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"ok": False, "error": "Acceso no autorizado."}, status=403)
    if not request.user.tiene_permiso_erp("puede_ajustar_inventario", empresa):
        return JsonResponse({"ok": False, "error": "Tu usuario no puede ajustar inventario."}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Los datos enviados no son válidos."}, status=400)

    producto = Producto.objects.filter(
        id=payload.get("producto_id"),
        empresa=empresa,
        activo=True,
        eliminado=False,
        controla_inventario=True,
        tipo_item="producto",
    ).first()
    bodega = BodegaInventario.objects.filter(
        id=payload.get("bodega_id"),
        empresa=empresa,
        activa=True,
    ).first()
    numero_lote = " ".join(str(payload.get("numero_lote") or "").split())[:80]
    fecha_vencimiento_raw = str(payload.get("fecha_vencimiento") or "").strip()
    referencia = " ".join(str(payload.get("referencia") or "").split())[:120]
    observacion = str(payload.get("observacion") or "").strip()
    try:
        cantidad = Decimal(str(payload.get("cantidad") or "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        cantidad = Decimal("0.00")
    try:
        fecha_vencimiento = date.fromisoformat(fecha_vencimiento_raw) if fecha_vencimiento_raw else None
    except ValueError:
        fecha_vencimiento = None

    if not producto:
        return JsonResponse({"ok": False, "error": "El producto no existe o no controla inventario."}, status=400)
    if not bodega:
        return JsonResponse({"ok": False, "error": "Selecciona una bodega activa de Hospital Mía."}, status=400)
    if cantidad <= 0:
        return JsonResponse({"ok": False, "error": "La cantidad debe ser mayor que cero."}, status=400)
    if not numero_lote:
        return JsonResponse({"ok": False, "error": "Escribe el número de lote."}, status=400)
    if _empresa_usa_control_lotes_fefo(empresa) and not fecha_vencimiento:
        return JsonResponse({"ok": False, "error": "La fecha de vencimiento es obligatoria para FEFO."}, status=400)

    referencia_final = referencia or f"Carga rápida app · lote {numero_lote}"
    observacion_final = observacion or "Entrada rápida registrada desde la app móvil."
    try:
        with transaction.atomic():
            bloquear_empresas_contables([empresa.pk])
            lote, creado = LoteInventario.objects.get_or_create(
                empresa=empresa,
                producto=producto,
                numero_lote=numero_lote,
                defaults={"fecha_vencimiento": fecha_vencimiento, "activo": True},
            )
            if not creado and lote.fecha_vencimiento and lote.fecha_vencimiento != fecha_vencimiento:
                raise ValidationError(
                    f"El lote {numero_lote} ya existe con vencimiento {lote.fecha_vencimiento.strftime('%d/%m/%Y')}."
                )
            campos_lote = []
            if lote.fecha_vencimiento != fecha_vencimiento:
                lote.fecha_vencimiento = fecha_vencimiento
                campos_lote.append("fecha_vencimiento")
            if not lote.activo:
                lote.activo = True
                campos_lote.append("activo")
            if campos_lote:
                lote.save(update_fields=campos_lote)
            _registrar_movimiento_lote_bodega(
                empresa=empresa,
                bodega=bodega,
                lote=lote,
                tipo="entrada",
                cantidad=cantidad,
                referencia=referencia_final,
                observacion=observacion_final,
                usuario=request.user,
            )
            movimiento = _registrar_movimiento_inventario(
                empresa=empresa,
                producto=producto,
                bodega=bodega,
                tipo="entrada",
                cantidad=cantidad,
                referencia=referencia_final,
                observacion=observacion_final,
                usuario=request.user,
            )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "mensaje": f"Se agregaron {cantidad:.2f} unidades de {producto.nombre} en {bodega.nombre}.",
            "existencia": float(movimiento.existencia_resultante),
        }
    )


@login_required
def entradas_inventario_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    entradas = EntradaInventarioDocumento.objects.filter(empresa=empresa).prefetch_related('lineas').order_by('-fecha_documento', '-id')
    resumen = {
        "total": entradas.count(),
        "aplicadas": entradas.filter(estado='aplicada').count(),
        "borradores": entradas.filter(estado='borrador').count(),
        "unidades": sum(
            (sum((linea.cantidad for linea in entrada.lineas.all()), Decimal('0.00')) for entrada in entradas),
            Decimal('0.00')
        ),
    }

    return render(request, "facturacion/entradas_inventario_premium.html", {
        "empresa": empresa,
        "entradas": entradas,
        "resumen": resumen,
    })


@login_required
def crear_entrada_inventario_documento(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    EntradaForm = modelform_factory(
        EntradaInventarioDocumento,
        fields=['referencia', 'fecha_documento', 'observacion', 'estado']
    )
    LineaFormSet = inlineformset_factory(
        EntradaInventarioDocumento,
        LineaEntradaInventario,
        fields=['producto', 'cantidad', 'comentario'],
        extra=1,
        can_delete=True
    )

    productos_qs = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        controla_inventario=True
    ).order_by('nombre')

    if request.method == "POST":
        form = EntradaForm(request.POST)
        entrada_temp = EntradaInventarioDocumento(empresa=empresa)
        formset = LineaFormSet(request.POST, instance=entrada_temp, prefix='lineas_entrada')

        for f in formset.forms:
            f.fields['producto'].queryset = productos_qs

        lineas_validas = []
        for f in formset.forms:
            prefix = f.prefix
            producto_raw = (request.POST.get(f"{prefix}-producto") or "").strip()
            cantidad_raw = (request.POST.get(f"{prefix}-cantidad") or "").strip()
            comentario_raw = (request.POST.get(f"{prefix}-comentario") or "").strip()
            delete_raw = request.POST.get(f"{prefix}-DELETE")
            fila_vacia = not producto_raw and not cantidad_raw and not comentario_raw
            if delete_raw or fila_vacia:
                continue
            if f.is_valid():
                lineas_validas.append(f)

        if form.is_valid() and lineas_validas:
            try:
                with transaction.atomic():
                    estado_destino = form.cleaned_data['estado']
                    entrada = form.save(commit=False)
                    entrada.empresa = empresa
                    entrada.estado = 'borrador'
                    entrada.save()

                    for f in lineas_validas:
                        linea = f.save(commit=False)
                        linea.entrada = entrada
                        linea.save()

                    if estado_destino == 'aplicada':
                        _aplicar_entrada_documento(entrada, usuario=request.user)
                        entrada.estado = 'aplicada'
                        entrada.save(update_fields=['estado'])

            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
                return render(request, "facturacion/crear_entrada_inventario_premium.html", {
                    "empresa": empresa, "form": form, "formset": formset, "productos": productos_qs,
                })
            messages.success(request, "Entrada de inventario guardada correctamente.")
            return redirect("ver_entrada_inventario", empresa_slug=empresa.slug, entrada_id=entrada.id)
        elif form.is_valid():
            messages.error(request, "Debe agregar al menos una linea valida en la entrada.")
    else:
        form = EntradaForm()
        formset = LineaFormSet(prefix='lineas_entrada')
        for f in formset:
            f.fields['producto'].queryset = productos_qs

    return render(request, "facturacion/crear_entrada_inventario_premium.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
    })


@login_required
def ver_entrada_inventario(request, empresa_slug, entrada_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    entrada = get_object_or_404(
        EntradaInventarioDocumento.objects.prefetch_related('lineas__producto'),
        id=entrada_id,
        empresa=empresa,
    )
    total_unidades = sum((linea.cantidad for linea in entrada.lineas.all()), Decimal('0.00'))
    movimientos = MovimientoInventario.objects.filter(entrada_documento=entrada).select_related('producto')

    return render(request, "facturacion/ver_entrada_inventario_premium.html", {
        "empresa": empresa,
        "entrada": entrada,
        "total_unidades": total_unidades,
        "movimientos": movimientos,
    })


@login_required
def compras_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_purchases import (
        autorizar_compras_app, es_compras_app, render_compras_app, validar_relaciones_compras_app,
    )

    modo_app = es_compras_app(request, empresa)
    if modo_app:
        autorizar_compras_app(request, empresa)
        validar_relaciones_compras_app(empresa, CompraInventario.objects.filter(empresa=empresa))
    q = request.GET.get("q", "").strip()
    estado_filtro = request.GET.get("estado", "").strip()
    pago_filtro = request.GET.get("pago", "").strip()
    compras = (
        CompraInventario.objects.filter(empresa=empresa)
        .select_related('proveedor')
        .prefetch_related('lineas', 'pagos_compra')
        .order_by('-fecha_documento', '-id')
    )

    if q:
        compras = compras.filter(
            Q(numero_compra__icontains=q) |
            Q(proveedor_nombre__icontains=q) |
            Q(referencia_documento__icontains=q)
        )
    if estado_filtro in {"borrador", "aplicada", "anulada"}:
        compras = compras.filter(estado=estado_filtro)

    compras_lista = list(compras)
    if pago_filtro in {"pendiente", "parcial", "pagado"}:
        compras_lista = [compra for compra in compras_lista if compra.estado_pago == pago_filtro]

    resumen = {
        "total": len(compras_lista),
        "aplicadas": sum(1 for compra in compras_lista if compra.estado == 'aplicada'),
        "borradores": sum(1 for compra in compras_lista if compra.estado == 'borrador'),
        "unidades": sum((compra.total_unidades for compra in compras_lista), Decimal('0.00')),
        "monto": sum((compra.total_documento for compra in compras_lista), Decimal('0.00')),
        "saldo_total": sum((compra.saldo_pendiente for compra in compras_lista), Decimal('0.00')),
        "por_pagar": sum(1 for compra in compras_lista if compra.saldo_pendiente > 0),
    }

    if modo_app:
        return render_compras_app(request, empresa, {
            "empresa": empresa, "compras": compras_lista, "resumen": resumen,
            "q": q, "estado_filtro": estado_filtro, "pago_filtro": pago_filtro,
        })
    return render(request, "facturacion/compras_cxp_premium.html", {
        "empresa": empresa,
        "compras": compras_lista,
        "resumen": resumen,
        "q": q,
        "estado_filtro": estado_filtro,
        "pago_filtro": pago_filtro,
    })


@login_required
def libro_compras_fiscal(request, empresa_slug, compras_propias=False):
    if compras_propias and empresa_slug != 'dubon_asociados':
        raise Http404
    if empresa_slug in ('demo_1', 'dubon_asociados') and not compras_propias:
        return captura_rapida(request, empresa_slug)
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    registros_activos = RegistroCompraFiscal.objects.filter(cliente_contable__isnull=True, empresa=empresa).exclude(estado="anulada")
    periodos = (
        registros_activos.values("periodo_anio", "periodo_mes")
        .annotate(
            documentos=Count("id"),
            subtotal=Sum("subtotal"),
            base_15=Sum("base_15"),
            isv_15=Sum("isv_15"),
            base_18=Sum("base_18"),
            isv_18=Sum("isv_18"),
            exento=Sum("exento"),
            total=Sum("total"),
        )
        .order_by("-periodo_anio", "-periodo_mes")
    )
    resumen = registros_activos.aggregate(
        subtotal=Sum("subtotal"),
        base_15=Sum("base_15"),
        isv_15=Sum("isv_15"),
        base_18=Sum("base_18"),
        isv_18=Sum("isv_18"),
        exento=Sum("exento"),
        exonerado=Sum("exonerado"),
        total=Sum("total"),
    )
    resumen = {clave: valor or Decimal("0.00") for clave, valor in resumen.items()}
    resumen["documentos"] = registros_activos.count()
    resumen["isv_total"] = resumen["isv_15"] + resumen["isv_18"]

    importar_form = ImportarLibroComprasForm(initial={
        "periodo_anio": timezone.now().year,
        "periodo_mes": timezone.now().month,
    })
    return render(request, "facturacion/libro_compras_meses_premium.html", {
        "empresa": empresa,
        "periodos": periodos,
        "resumen": resumen,
        "importar_form": importar_form,
    })


@login_required
def libro_compras_fiscal_detalle(request, empresa_slug, anio, mes):
    if empresa_slug == 'demo_1':
        return redirect('captura_rapida_compras_periodo', empresa_slug=empresa_slug, anio=anio, mes=mes)
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    q = request.GET.get("q", "").strip()
    registros = RegistroCompraFiscal.objects.filter(cliente_contable__isnull=True,
        empresa=empresa,
        periodo_anio=anio,
        periodo_mes=mes,
    ).select_related("proveedor", "clasificacion_contable").order_by("fecha_documento", "id")
    if q:
        registros = registros.filter(
            Q(proveedor_nombre__icontains=q) |
            Q(proveedor_rtn__icontains=q) |
            Q(numero_factura__icontains=q) |
            Q(cai__icontains=q)
        )
    resumen_base = registros.exclude(estado="anulada")
    resumen = resumen_base.aggregate(
        subtotal=Sum("subtotal"),
        base_15=Sum("base_15"),
        isv_15=Sum("isv_15"),
        base_18=Sum("base_18"),
        isv_18=Sum("isv_18"),
        exento=Sum("exento"),
        exonerado=Sum("exonerado"),
        total=Sum("total"),
    )
    resumen = {clave: valor or Decimal("0.00") for clave, valor in resumen.items()}
    resumen["documentos"] = resumen_base.count()
    resumen["isv_total"] = resumen["isv_15"] + resumen["isv_18"]
    return render(request, "facturacion/libro_compras_fiscal_detalle_premium.html", {
        "empresa": empresa,
        "registros": registros,
        "resumen": resumen,
        "periodo": {"anio": anio, "mes": mes},
        "q": q,
    })


@login_required
def importar_libro_compras_fiscal(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if request.method != "POST":
        return redirect("libro_compras_fiscal", empresa_slug=empresa.slug)

    form = ImportarLibroComprasForm(request.POST, request.FILES)
    if form.is_valid():
        try:
            resultado = importar_libro_compras_desde_excel(
                empresa,
                form.cleaned_data["archivo"],
                form.cleaned_data["periodo_anio"],
                form.cleaned_data["periodo_mes"],
            )
            messages.success(request, f"Libro importado: {resultado['creadas']} compras fiscales creadas.")
            if resultado["duplicadas"]:
                messages.warning(request, f"Se omitieron {len(resultado['duplicadas'])} posibles facturas duplicadas.")
            if resultado["omitidas"]:
                messages.warning(request, f"Se omitieron {len(resultado['omitidas'])} filas incompletas.")
        except Exception as exc:
            messages.error(request, f"No se pudo importar el libro de compras: {exc}")
    else:
        messages.error(request, "Revisa el archivo y el periodo antes de importar.")
    periodo_anio = request.POST.get("periodo_anio")
    periodo_mes = request.POST.get("periodo_mes")
    if periodo_anio and periodo_mes:
        return redirect("libro_compras_fiscal_detalle", empresa_slug=empresa.slug, anio=periodo_anio, mes=periodo_mes)
    return redirect("libro_compras_fiscal", empresa_slug=empresa.slug)


def _decimal_desde_fila(valor):
    try:
        return Decimal(str(valor or "0").replace(",", "")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def _centavos(valor):
    return valor.quantize(Decimal("0.01"))


def _fecha_desde_fila(valor):
    valor = (valor or "").strip()
    if not valor:
        return None
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(valor, formato).date()
        except ValueError:
            continue
    return None


@login_required
def crear_registro_compra_fiscal(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    filas = [{
        "fecha_documento": timezone.now().date().isoformat(),
        "clasificacion_id": "",
        "proveedor_nombre": "",
        "numero_factura": "",
        "exento": "",
        "base_15": "",
        "base_18": "",
        "isv_15": "0.00",
        "isv_18": "0.00",
        "total": "0.00",
    }]
    errores = []

    if request.method == "POST":
        fechas = request.POST.getlist("fecha_documento[]")
        proveedores = request.POST.getlist("proveedor_nombre[]")
        facturas = request.POST.getlist("numero_factura[]")
        clasificaciones = request.POST.getlist("clasificacion_id[]")
        exentos = request.POST.getlist("exento[]")
        bases_15 = request.POST.getlist("base_15[]")
        bases_18 = request.POST.getlist("base_18[]")
        total_filas = max(len(fechas), len(proveedores), len(facturas), len(clasificaciones), len(exentos), len(bases_15), len(bases_18))
        filas = []
        registros = []
        claves_en_pantalla = set()

        for index in range(total_filas):
            fila = {
                "fecha_documento": fechas[index] if index < len(fechas) else "",
                "clasificacion_id": clasificaciones[index] if index < len(clasificaciones) else "",
                "proveedor_nombre": proveedores[index].strip() if index < len(proveedores) else "",
                "numero_factura": facturas[index].strip() if index < len(facturas) else "",
                "exento": exentos[index] if index < len(exentos) else "",
                "base_15": bases_15[index] if index < len(bases_15) else "",
                "base_18": bases_18[index] if index < len(bases_18) else "",
            }
            exento = _decimal_desde_fila(fila["exento"])
            base_15 = _decimal_desde_fila(fila["base_15"])
            base_18 = _decimal_desde_fila(fila["base_18"])
            importes = calcular_importes(exento, base_15, base_18)
            isv_15, isv_18, total = importes['isv_15'], importes['isv_18'], importes['total']
            fila.update({"isv_15": isv_15, "isv_18": isv_18, "total": total})
            filas.append(fila)

            fila_vacia = not fila["fecha_documento"] and not fila["proveedor_nombre"] and not fila["numero_factura"] and total == 0
            if fila_vacia:
                continue

            fecha_documento = _fecha_desde_fila(fila["fecha_documento"])
            if not fecha_documento or not fila["proveedor_nombre"] or not fila["numero_factura"]:
                errores.append(f"Fila {index + 1}: fecha, proveedor y numero de factura son obligatorios.")
                continue
            if total <= 0:
                errores.append(f"Fila {index + 1}: el total de la factura debe ser mayor que cero.")
                continue

            registro = RegistroCompraFiscal(
                empresa=empresa,
                clasificacion_contable_id=fila["clasificacion_id"] or None,
                proveedor_nombre=fila["proveedor_nombre"],
                numero_factura=fila["numero_factura"],
                fecha_documento=fecha_documento,
                periodo_anio=fecha_documento.year,
                periodo_mes=fecha_documento.month,
                subtotal=exento + base_15 + base_18,
                exento=exento,
                base_15=base_15,
                isv_15=isv_15,
                base_18=base_18,
                isv_18=isv_18,
                total=total,
            )
            duplicada = registro.buscar_duplicada()
            if duplicada:
                errores.append(
                    f"Fila {index + 1}: la factura {registro.numero_factura} ya existe en "
                    f"{duplicada.periodo_mes}/{duplicada.periodo_anio}."
                )
                continue
            clave_pantalla = (registro.proveedor_nombre.lower(), registro.numero_factura.lower())
            if clave_pantalla in claves_en_pantalla:
                errores.append(f"Fila {index + 1}: esta factura ya esta repetida en las lineas que estas guardando.")
                continue
            claves_en_pantalla.add(clave_pantalla)
            registros.append(registro)

        if not errores and registros:
            with transaction.atomic():
                for registro in registros:
                    registro.save()
            primer_registro = registros[0]
            messages.success(request, f"Libro actualizado: {len(registros)} facturas guardadas correctamente.")
            return redirect(
                "libro_compras_fiscal_detalle",
                empresa_slug=empresa.slug,
                anio=primer_registro.periodo_anio,
                mes=primer_registro.periodo_mes,
            )
        if not registros and not errores:
            errores.append("Agrega al menos una linea valida al libro de compras.")

    return render(request, "facturacion/registro_compra_fiscal_table_form.html", {
        "empresa": empresa,
        "filas": filas,
        "errores": errores,
        "clasificaciones": ClasificacionCompraFiscal.objects.filter(empresa=empresa, activa=True).select_related("cuenta_contable").order_by("nombre"),
    })


@login_required
@require_POST
def anular_registro_compra_fiscal(request, empresa_slug, registro_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    registro = get_object_or_404(RegistroCompraFiscal, cliente_contable__isnull=True, id=registro_id, empresa=empresa)
    registro.estado = "anulada"
    registro.save(update_fields=["estado"])
    messages.success(request, "Registro fiscal anulado correctamente.")
    return redirect("libro_compras_fiscal", empresa_slug=empresa.slug)


def _guardar_compra_formulario(form, lineas_validas, empresa, usuario, proveedor_nombre):
    """Exact creation orchestration shared by the existing and native forms."""
    error_asiento = error_pago = None
    with transaction.atomic():
        estado_destino = form.cleaned_data['estado']
        compra = form.save(commit=False)
        compra.empresa = empresa
        if compra.proveedor:
            compra.proveedor_nombre = compra.proveedor.nombre
            if not compra.pk:
                compra.condicion_pago = compra.condicion_pago or compra.proveedor.condicion_pago
        else:
            compra.proveedor_nombre = proveedor_nombre
        compra.estado = 'borrador'
        compra.save()
        for f in lineas_validas:
            linea = f.save(commit=False)
            linea.compra = compra
            if not linea.impuesto_id and linea.producto_id and linea.producto.impuesto_predeterminado_id:
                linea.impuesto = linea.producto.impuesto_predeterminado
            linea.save()
        if estado_destino == 'aplicada':
            _aplicar_compra_documento(compra, usuario=usuario)
            compra.estado = 'aplicada'
            compra.save(update_fields=['estado'])
            error_asiento = _registrar_asiento_compra_aplicada_seguro(compra)
            if compra.condicion_pago == 'contado':
                _pago_contado, error_pago = _registrar_pago_contado_compra_si_aplica(compra, usuario)
    return compra, error_asiento, error_pago


@login_required
def crear_compra(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
    from .mobile_purchases import (
        autorizar_crear_compra_app, compras_disponibles_app, cuentas_compra_app,
        es_compras_app, puede_aplicar_compra_app, render_crear_compra_app, url_compra_app,
    )

    # An invalid mobile marker must not fall through to the desktop saver.
    modo_app = es_compras_app(request, empresa) or (
        empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and ("app" in request.GET or "app" in request.POST)
    )
    if modo_app:
        autorizar_crear_compra_app(request, empresa)
    estados_disponibles = [estado for estado in CompraInventario.ESTADOS if estado[0] != 'anulada']
    if modo_app and not puede_aplicar_compra_app(request, empresa):
        estados_disponibles = [estado for estado in estados_disponibles if estado[0] == 'borrador']
    proveedores_qs = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True).order_by('nombre')
    cuentas_financieras = cuentas_compra_app(empresa) if modo_app else _cuentas_financieras_activas_para_pago(empresa)

    CompraForm = modelform_factory(
        CompraInventario,
        fields=[
            'proveedor',
            'proveedor_nombre',
            'referencia_documento',
            'fecha_documento',
            'condicion_pago',
            'metodo_pago',
            'cuenta_financiera_pago',
            'dias_credito',
            'fecha_vencimiento',
            'observacion',
            'estado',
        ]
    )
    LineaFormSet = inlineformset_factory(
        CompraInventario,
        LineaCompraInventario,
        fields=['producto', 'cantidad', 'costo_unitario', 'descuento_porcentaje', 'comentario', 'impuesto'],
        extra=1,
        can_delete=True,
        max_num=100 if modo_app else 1000,
        validate_max=modo_app,
    )

    productos_qs = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        controla_inventario=True
    ).order_by('nombre')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True).order_by('nombre')

    if request.method == "POST":
        post_data = request.POST.copy()
        _normalizar_lineas_compra_post(post_data)
        post_data.setdefault('condicion_pago', 'contado')
        post_data.setdefault('metodo_pago', 'efectivo')
        post_data.setdefault('dias_credito', '0')
        if post_data.get('condicion_pago') == 'contado' and not post_data.get('cuenta_financiera_pago'):
            cuenta_defecto = _cuenta_financiera_por_defecto(
                cuentas_financieras,
                post_data.get('metodo_pago') or "efectivo",
            )
            if cuenta_defecto:
                post_data['cuenta_financiera_pago'] = str(cuenta_defecto.id)
        proveedor_busqueda = (post_data.get('proveedor_busqueda') or '').strip()
        form = CompraForm(post_data)
        _configurar_compra_form(form, empresa, estados_disponibles, proveedores_qs, cuentas_financieras)
        compra_temp = CompraInventario(empresa=empresa)
        formset = LineaFormSet(post_data, instance=compra_temp, prefix='lineas_compra')
        _configurar_lineas_compra_formset(formset, productos_qs, impuestos_qs)

        lineas_validas = []
        for f in formset.forms:
            prefix = f.prefix
            producto_raw = (post_data.get(f"{prefix}-producto") or "").strip()
            cantidad_raw = (post_data.get(f"{prefix}-cantidad") or "").strip()
            costo_raw = (post_data.get(f"{prefix}-costo_unitario") or "").strip()
            descuento_raw = (post_data.get(f"{prefix}-descuento_porcentaje") or "").strip()
            impuesto_raw = (post_data.get(f"{prefix}-impuesto") or "").strip()
            comentario_raw = (post_data.get(f"{prefix}-comentario") or "").strip()
            delete_raw = post_data.get(f"{prefix}-DELETE")
            fila_vacia = not producto_raw and not cantidad_raw and not costo_raw and not descuento_raw and not impuesto_raw and not comentario_raw
            if delete_raw or fila_vacia:
                continue
            if f.is_valid():
                lineas_validas.append(f)

        if form.is_valid():
            proveedor = form.cleaned_data.get('proveedor')
            if modo_app and proveedor:
                from .mobile_suppliers import validar_proveedor_app

                validar_proveedor_app(empresa, proveedor)
            proveedor_nombre = (form.cleaned_data.get('proveedor_nombre') or proveedor_busqueda or '').strip()
            if proveedor:
                proveedor_nombre = proveedor.nombre
            if not proveedor_nombre:
                form.add_error('proveedor', 'Seleccione o escriba el proveedor de la compra.')
            if (
                form.cleaned_data.get('condicion_pago') == 'contado'
                and form.cleaned_data.get('estado') == 'aplicada'
                and not form.cleaned_data.get('cuenta_financiera_pago')
            ):
                form.add_error('cuenta_financiera_pago', 'Seleccione la cuenta financiera para cancelar esta compra de contado.')

        if form.is_valid() and lineas_validas and (not modo_app or formset.is_valid()):
            error_asiento = None
            error_pago = None
            try:
                compra, error_asiento, error_pago = _guardar_compra_formulario(
                    form, lineas_validas, empresa, request.user, proveedor_nombre,
                )
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        for error in errores:
                            form.add_error(campo if campo in form.fields else None, error)
                else:
                    form.add_error(None, exc.messages[0] if exc.messages else "No se pudo guardar la compra.")
            except Exception as exc:
                logger.exception(
                    "No se pudo guardar la compra de inventario en empresa %s.",
                    empresa.id,
                )
                form.add_error(None, "No se pudo guardar la compra. Revise proveedor, productos, impuestos y cuenta financiera; si persiste, contacte al administrador DV Solutions.")
            else:
                messages.success(request, "Compra guardada correctamente.")
                if error_asiento:
                    messages.warning(request, "La compra se guardo y el inventario fue actualizado, pero no se pudo crear el asiento contable automatico. Revise la configuracion contable de la empresa.")
                if error_pago:
                    messages.warning(request, "La compra de contado quedo pagada, pero no se pudo crear el asiento contable del pago. Revise la cuenta financiera y la configuracion contable.")
                if modo_app:
                    if compras_disponibles_app(request, empresa):
                        return redirect(url_compra_app("ver_compra", empresa, compra))
                    return redirect("agenda_mobile_modules_screen", empresa_slug=empresa.slug)
                return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)
        elif form.is_valid() and (not modo_app or not lineas_validas):
            messages.error(request, "Debe agregar al menos una linea valida en la compra.")
    else:
        form = CompraForm(initial={"estado": "borrador"}) if modo_app else CompraForm()
        _configurar_compra_form(form, empresa, estados_disponibles, proveedores_qs, cuentas_financieras)
        cuenta_defecto = _cuenta_financiera_por_defecto(cuentas_financieras, "efectivo")
        if cuenta_defecto:
            form.fields['cuenta_financiera_pago'].initial = cuenta_defecto.id
        formset = LineaFormSet(prefix='lineas_compra')
        _configurar_lineas_compra_formset(formset, productos_qs, impuestos_qs)

    contexto = {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "proveedores": proveedores_qs,
        "cuentas_financieras": cuentas_financieras,
        "proveedores_sugeridos": proveedores_qs.values_list('nombre', flat=True).distinct(),
        "proveedores_config": {
            str(proveedor.id): {
                "condicion_pago": proveedor.condicion_pago,
                "dias_credito": proveedor.dias_credito,
            }
            for proveedor in proveedores_qs
        },
        "impuestos_payload": [
            {"id": impuesto.id, "porcentaje": str(impuesto.porcentaje)}
            for impuesto in impuestos_qs
        ],
        "productos_payload": [
            {
                "id": producto.id,
                "impuesto_id": producto.impuesto_predeterminado_id or "",
            }
            for producto in productos_qs
        ],
        "modo_edicion": False,
    }
    if modo_app:
        return render_crear_compra_app(request, empresa, contexto)
    return render(request, "facturacion/crear_compra_premium.html", contexto)


@login_required
def editar_compra(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compra = get_object_or_404(CompraInventario, id=compra_id, empresa=empresa)
    estados_disponibles = [estado for estado in CompraInventario.ESTADOS if estado[0] != 'anulada']
    proveedores_qs = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True).order_by('nombre')
    cuentas_financieras = _cuentas_financieras_activas_para_pago(empresa)

    if compra.estado == 'anulada':
        messages.error(request, "No se puede editar una compra anulada.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    if compra.estado == 'aplicada':
        messages.error(request, "No se puede editar una compra aplicada porque ya impactó el inventario.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    CompraForm = modelform_factory(
        CompraInventario,
        fields=[
            'proveedor',
            'proveedor_nombre',
            'referencia_documento',
            'fecha_documento',
            'condicion_pago',
            'metodo_pago',
            'cuenta_financiera_pago',
            'dias_credito',
            'fecha_vencimiento',
            'observacion',
            'estado',
        ]
    )
    LineaFormSet = inlineformset_factory(
        CompraInventario,
        LineaCompraInventario,
        fields=['producto', 'cantidad', 'costo_unitario', 'descuento_porcentaje', 'comentario', 'impuesto'],
        extra=0,
        can_delete=True
    )

    productos_qs = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        controla_inventario=True
    ).order_by('nombre')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True).order_by('nombre')

    if request.method == "POST":
        post_data = request.POST.copy()
        _normalizar_lineas_compra_post(post_data)
        post_data.setdefault('condicion_pago', compra.condicion_pago or 'contado')
        post_data.setdefault('metodo_pago', compra.metodo_pago or 'efectivo')
        post_data.setdefault('dias_credito', str(compra.dias_credito or 0))
        if post_data.get('condicion_pago') == 'contado' and not post_data.get('cuenta_financiera_pago'):
            cuenta_defecto = _cuenta_financiera_por_defecto(
                cuentas_financieras,
                post_data.get('metodo_pago') or "efectivo",
            )
            if cuenta_defecto:
                post_data['cuenta_financiera_pago'] = str(cuenta_defecto.id)
        proveedor_busqueda = (post_data.get('proveedor_busqueda') or '').strip()
        form = CompraForm(post_data, instance=compra)
        _configurar_compra_form(form, empresa, estados_disponibles, proveedores_qs, cuentas_financieras)
        formset = LineaFormSet(post_data, instance=compra, prefix='lineas_compra')
        _configurar_lineas_compra_formset(formset, productos_qs, impuestos_qs)

        lineas_validas = []
        for f in formset.forms:
            prefix = f.prefix
            producto_raw = (post_data.get(f"{prefix}-producto") or "").strip()
            cantidad_raw = (post_data.get(f"{prefix}-cantidad") or "").strip()
            costo_raw = (post_data.get(f"{prefix}-costo_unitario") or "").strip()
            descuento_raw = (post_data.get(f"{prefix}-descuento_porcentaje") or "").strip()
            impuesto_raw = (post_data.get(f"{prefix}-impuesto") or "").strip()
            comentario_raw = (post_data.get(f"{prefix}-comentario") or "").strip()
            delete_raw = post_data.get(f"{prefix}-DELETE")
            fila_vacia = not producto_raw and not cantidad_raw and not costo_raw and not descuento_raw and not impuesto_raw and not comentario_raw
            if delete_raw or fila_vacia:
                continue
            if f.is_valid():
                lineas_validas.append(f)

        if form.is_valid():
            proveedor = form.cleaned_data.get('proveedor')
            proveedor_nombre = (form.cleaned_data.get('proveedor_nombre') or proveedor_busqueda or '').strip()
            if proveedor:
                proveedor_nombre = proveedor.nombre
            if not proveedor_nombre:
                form.add_error('proveedor', 'Seleccione o escriba el proveedor de la compra.')

        if form.is_valid() and formset.is_valid() and lineas_validas:
            with transaction.atomic():
                compra = form.save(commit=False)
                if compra.proveedor:
                    compra.proveedor_nombre = compra.proveedor.nombre
                else:
                    compra.proveedor_nombre = proveedor_nombre
                compra.estado = 'borrador'
                compra.save()
                formset.save()
                for linea in compra.lineas.select_related('producto').filter(impuesto__isnull=True):
                    if linea.producto_id and linea.producto.impuesto_predeterminado_id:
                        linea.impuesto = linea.producto.impuesto_predeterminado
                        linea.save(update_fields=["impuesto", "descuento_monto", "subtotal", "impuesto_monto"])
            messages.success(request, "Compra actualizada correctamente.")
            return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)
        elif form.is_valid() and formset.is_valid():
            messages.error(request, "Debe agregar al menos una linea valida en la compra.")
    else:
        form = CompraForm(instance=compra)
        _configurar_compra_form(form, empresa, estados_disponibles, proveedores_qs, cuentas_financieras)
        formset = LineaFormSet(instance=compra, prefix='lineas_compra')
        _configurar_lineas_compra_formset(formset, productos_qs, impuestos_qs)

    return render(request, "facturacion/crear_compra_premium.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "proveedores": proveedores_qs,
        "cuentas_financieras": cuentas_financieras,
        "proveedores_sugeridos": proveedores_qs.values_list('nombre', flat=True).distinct(),
        "proveedores_config": {
            str(proveedor.id): {
                "condicion_pago": proveedor.condicion_pago,
                "dias_credito": proveedor.dias_credito,
            }
            for proveedor in proveedores_qs
        },
        "impuestos_payload": [
            {"id": impuesto.id, "porcentaje": str(impuesto.porcentaje)}
            for impuesto in impuestos_qs
        ],
        "productos_payload": [
            {
                "id": producto.id,
                "impuesto_id": producto.impuesto_predeterminado_id or "",
            }
            for producto in productos_qs
        ],
        "modo_edicion": True,
        "compra": compra,
    })


@login_required
@require_POST
def aplicar_compra(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compra = get_object_or_404(CompraInventario, id=compra_id, empresa=empresa)

    if compra.estado == 'anulada':
        messages.error(request, "No se puede aplicar una compra anulada.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    if compra.estado == 'aplicada':
        messages.info(request, "La compra ya estaba aplicada.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    if not compra.lineas.exists():
        messages.error(request, "No se puede aplicar una compra sin lineas.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    error_asiento = None
    error_pago = None
    try:
        with transaction.atomic():
            _aplicar_compra_documento(compra, usuario=request.user)
            compra.estado = 'aplicada'
            compra.save(update_fields=['estado'])
            error_asiento = _registrar_asiento_compra_aplicada_seguro(compra)
            if compra.condicion_pago == 'contado':
                if not compra.cuenta_financiera_pago_id:
                    messages.error(request, "Seleccione una cuenta financiera antes de aplicar una compra de contado.")
                    return redirect("editar_compra", empresa_slug=empresa.slug, compra_id=compra.id)
                _pago_contado, error_pago = _registrar_pago_contado_compra_si_aplica(compra, request.user)
    except Exception:
        logger.exception(
            "No se pudo aplicar la compra %s en empresa %s.",
            compra.id,
            empresa.id,
        )
        messages.error(request, "No se pudo aplicar la compra. Revise productos, impuestos y cuenta financiera; si persiste, contacte al administrador DV Solutions.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    messages.success(request, "Compra aplicada correctamente e inventario actualizado.")
    if error_asiento:
        messages.warning(request, "La compra fue aplicada, pero no se pudo crear el asiento contable automatico. Revise la configuracion contable de la empresa.")
    if error_pago:
        messages.warning(request, "La compra de contado quedo pagada, pero no se pudo crear el asiento contable del pago. Revise la cuenta financiera y la configuracion contable.")
    return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)


@login_required
@require_POST
def anular_compra(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compra = get_object_or_404(CompraInventario, id=compra_id, empresa=empresa)

    if compra.estado == 'anulada':
        messages.info(request, "La compra ya estaba anulada.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    with transaction.atomic():
        if compra.estado == 'aplicada':
            _revertir_compra_documento(compra, usuario=request.user)
            registrar_reversion_documento(
                empresa=compra.empresa,
                documento_tipo='compra',
                documento_id=compra.id,
                evento_origen='aplicacion',
                evento_reversion='anulacion',
                fecha=timezone.now().date(),
                descripcion=f"Reversion compra {compra.numero_compra or compra.id}",
                referencia=compra.numero_compra or compra.referencia_documento or str(compra.id),
                origen_modulo='compras',
            )
        compra.estado = 'anulada'
        compra.save(update_fields=['estado'])

    messages.success(request, "Compra anulada correctamente.")
    return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)


@login_required
@require_POST
def eliminar_compra_anulada(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compra = get_object_or_404(CompraInventario, id=compra_id, empresa=empresa)

    if not _usuario_puede_eliminar_compra_anulada(request.user):
        messages.error(request, "Solo el propietario autorizado del ERP puede eliminar compras anuladas.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    if compra.estado != "anulada":
        messages.error(request, "Solo se pueden eliminar compras que ya estan anuladas.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    numero_compra = compra.numero_compra or compra.referencia_documento or f"Compra {compra.id}"
    pago_ids = list(compra.pagos_compra.values_list("id", flat=True))

    try:
        with transaction.atomic():
            MovimientoInventario.objects.filter(compra_documento=compra).delete()
            compra.comprobantes_egreso.all().delete()
            compra.pagos_compra.all().delete()
            AsientoContable.objects.filter(
                empresa=empresa,
                documento_tipo="compra",
                documento_id=compra.id,
            ).delete()
            if pago_ids:
                AsientoContable.objects.filter(
                    empresa=empresa,
                    documento_tipo="pago_compra",
                    documento_id__in=pago_ids,
                ).delete()
            compra.delete()
    except ProtectedError:
        logger.exception(
            "No se pudo eliminar la compra anulada %s por relaciones protegidas.",
            compra.id,
        )
        messages.error(
            request,
            "No se pudo eliminar esta compra anulada porque tiene documentos protegidos relacionados.",
        )
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    messages.success(request, f"{numero_compra} fue eliminada del historial de compras anuladas.")
    return redirect("compras_dashboard", empresa_slug=empresa.slug)


@login_required
def registrar_pago_compra(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cuentas_financieras = _cuentas_financieras_activas_para_pago(empresa)
    modo_catalogo_rumi = _avisar_configuracion_cuentas_financieras_rumi(
        request, empresa, cuentas_financieras,
    )
    compra = get_object_or_404(
        CompraInventario.objects.select_related('proveedor').prefetch_related('pagos_compra'),
        id=compra_id,
        empresa=empresa,
    )

    if not compra.puede_registrar_pago:
        messages.error(request, compra.motivo_bloqueo_pago or "No se puede registrar un pago para esta compra.")
        return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)

    if request.method == "POST":
        post_data = request.POST.copy()
        if not post_data.get("cuenta_financiera"):
            cuenta_defecto = _cuenta_financiera_por_defecto(
                cuentas_financieras,
                post_data.get("metodo") or "efectivo",
            )
            if cuenta_defecto:
                post_data["cuenta_financiera"] = str(cuenta_defecto.id)

        form = PagoCompraForm(post_data, empresa=empresa)
        if modo_catalogo_rumi:
            form.fields["cuenta_financiera"].queryset = cuentas_financieras
        form.instance.compra = compra
        if form.is_valid():
            try:
                with transaction.atomic():
                    pago = form.save(commit=False)
                    pago.compra = compra
                    pago.save()
                    registrar_asiento_pago_proveedor(pago)
                messages.success(request, "Pago de compra registrado correctamente.")
                return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        for error in errores:
                            form.add_error(campo if campo != "__all__" else None, error)
                else:
                    form.add_error(None, exc.messages[0] if exc.messages else "No se pudo registrar el pago.")
        for campo, errores in form.errors.items():
            etiqueta = form.fields[campo].label if campo in form.fields else "Formulario"
            for error in errores:
                messages.error(request, f"{etiqueta}: {error}")
        if not form.errors:
            messages.error(request, "Revisa la informacion del pago antes de continuar.")
    else:
        cuenta_defecto = _cuenta_financiera_por_defecto(cuentas_financieras, "efectivo")
        form = PagoCompraForm(
            initial={
                "fecha": timezone.now().date(),
                "cuenta_financiera": cuenta_defecto.id if cuenta_defecto else None,
            },
            empresa=empresa,
        )
        if modo_catalogo_rumi:
            form.fields["cuenta_financiera"].queryset = cuentas_financieras

    historial = compra.pagos_compra.all()
    return render(request, "facturacion/registrar_pago_compra.html", {
        "empresa": empresa,
        "compra": compra,
        "form": form,
        "historial": historial,
        "cuentas_financieras": cuentas_financieras,
    })


@login_required
@require_POST
def revertir_pago_compra(request, empresa_slug, compra_id, pago_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compra = get_object_or_404(CompraInventario, id=compra_id, empresa=empresa)
    pago = get_object_or_404(PagoCompra, id=pago_id, compra=compra)

    with transaction.atomic():
        registrar_reversion_documento(
            empresa=compra.empresa,
            documento_tipo='pago_compra',
            documento_id=pago.id,
            evento_origen='egreso',
            evento_reversion='reversion',
            fecha=timezone.now().date(),
            descripcion=f"Reversion pago compra {compra.numero_compra or compra.id}",
            referencia=pago.referencia or (compra.numero_compra or str(compra.id)),
            origen_modulo='compras',
        )
        pago.delete()

    messages.success(request, "Pago de compra revertido correctamente.")
    return redirect("ver_compra", empresa_slug=empresa.slug, compra_id=compra.id)


@login_required
def registrar_pago_comision_proveedor(request, empresa_slug, pago_factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    comision = get_object_or_404(
        PagoFactura.objects.select_related('factura', 'proveedor_comision').prefetch_related(
            'pagos_comision_proveedor__cuenta_financiera'
        ),
        id=pago_factura_id,
        factura__empresa=empresa,
        anulado=False,
        proveedor_comision__isnull=False,
        monto_comision__gt=0,
    )
    if comision.factura.estado == 'anulada':
        messages.error(request, "No se puede pagar una comision originada en una factura anulada.")
        return redirect("reporte_cxp", empresa_slug=empresa.slug)
    if comision.saldo_comision_pendiente <= 0 and not (request.method == 'GET' and comision.comision_retenida_cliente):
        messages.info(request, "Esta comision ya fue pagada en su totalidad.")
        return redirect("reporte_cxp", empresa_slug=empresa.slug)

    cuentas = _cuentas_financieras_activas_para_pago(empresa)
    modo_catalogo_rumi = _avisar_configuracion_cuentas_financieras_rumi(request, empresa, cuentas)
    if request.method == 'POST':
        post_data = request.POST.copy()
        if not post_data.get('cuenta_financiera'):
            cuenta_defecto = _cuenta_financiera_por_defecto(cuentas, post_data.get('metodo'))
            if cuenta_defecto:
                post_data['cuenta_financiera'] = str(cuenta_defecto.id)
        form = PagoComisionProveedorForm(post_data, empresa=empresa)
        if modo_catalogo_rumi:
            form.fields["cuenta_financiera"].queryset = cuentas
        form.instance.comision_origen = comision
        form.instance.registrado_por = request.user
        if form.is_valid():
            try:
                with transaction.atomic():
                    pago = form.save(commit=False)
                    pago.comision_origen = comision
                    pago.registrado_por = request.user
                    pago.save()
                    registrar_asiento_pago_comision_proveedor(pago)
                messages.success(request, "Pago de comision registrado y contabilizado correctamente.")
                return redirect(f"{reverse('reporte_cxp', args=[empresa.slug])}?proveedor={comision.proveedor_comision_id}")
            except ValidationError as exc:
                if hasattr(exc, 'message_dict'):
                    for campo, errores in exc.message_dict.items():
                        for error in errores:
                            form.add_error(campo if campo in form.fields else None, error)
                else:
                    form.add_error(None, exc.messages[0] if exc.messages else str(exc))
    else:
        cuenta_defecto = _cuenta_financiera_por_defecto(cuentas, 'transferencia')
        form = PagoComisionProveedorForm(
            initial={
                'fecha': timezone.localdate(),
                'monto': comision.saldo_comision_pendiente,
                'tipo_cambio': comision.tipo_cambio or comision.factura.tipo_cambio,
                'metodo': 'transferencia',
                'cuenta_financiera': cuenta_defecto.id if cuenta_defecto else None,
            },
            empresa=empresa,
        )

    if modo_catalogo_rumi:
        form.fields["cuenta_financiera"].queryset = cuentas

    return render(request, 'facturacion/registrar_pago_comision_proveedor.html', {
        'empresa': empresa,
        'comision': comision,
        'form': form,
        'historial': comision.pagos_comision_proveedor.all(),
    })


@login_required
@require_POST
def revertir_pago_comision_proveedor(request, empresa_slug, pago_factura_id, pago_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    comision = get_object_or_404(PagoFactura, id=pago_factura_id, factura__empresa=empresa, anulado=False)
    pago = get_object_or_404(PagoComisionProveedor, id=pago_id, comision_origen=comision)
    proveedor_id = comision.proveedor_comision_id
    if pago.metodo == 'compensacion':
        messages.error(request, 'La compensación se modifica desde el cobro de la factura; no se revierte como un egreso bancario.')
        return redirect('editar_pago_factura', empresa_slug=empresa.slug, factura_id=comision.factura_id, pago_id=comision.pk)
    with transaction.atomic():
        registrar_reversion_documento(
            empresa=empresa,
            documento_tipo='pago_comision_proveedor',
            documento_id=pago.id,
            evento_origen='egreso',
            evento_reversion='reversion',
            fecha=timezone.localdate(),
            descripcion=f"Reversion pago de comision a {comision.proveedor_comision.nombre}",
            referencia=pago.referencia or f"COMISION-{comision.id}",
            origen_modulo='cuentas_por_pagar',
        )
        pago.delete()
    messages.success(request, "Pago de comision revertido correctamente.")
    return redirect(f"{reverse('reporte_cxp', args=[empresa.slug])}?proveedor={proveedor_id}")


@login_required
def ver_compra(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_purchases import autorizar_compras_app, es_compras_app, render_compra_app, validar_compra_app

    modo_app = es_compras_app(request, empresa)
    if modo_app:
        autorizar_compras_app(request, empresa, compra_id)
        validar_compra_app(empresa, compra_id)
    compra = get_object_or_404(
        CompraInventario.objects.select_related('proveedor').prefetch_related('lineas__producto', 'pagos_compra'),
        id=compra_id,
        empresa=empresa,
    )
    movimientos = MovimientoInventario.objects.filter(compra_documento=compra).select_related('producto')
    pagos = compra.pagos_compra.select_related('comprobante').all()

    if modo_app:
        return render_compra_app(request, empresa, {"empresa": empresa, "compra": compra, "movimientos": movimientos, "pagos": pagos})
    return render(request, "facturacion/ver_compra_cxp_premium.html", {
        "empresa": empresa,
        "compra": compra,
        "movimientos": movimientos,
        "pagos": pagos,
        "puede_eliminar_compra_anulada": _usuario_puede_eliminar_compra_anulada(request.user),
    })


@login_required
def descargar_compra_pdf(request, empresa_slug, compra_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_purchases import autorizar_compras_app, es_compras_app, respuesta_compras_app, validar_compra_app

    modo_app = es_compras_app(request, empresa)
    if modo_app:
        autorizar_compras_app(request, empresa, compra_id)
        validar_compra_app(empresa, compra_id)
    compra = get_object_or_404(
        CompraInventario.objects.select_related('proveedor').prefetch_related(
            'lineas__producto',
            'lineas__impuesto',
            'pagos_compra',
        ),
        id=compra_id,
        empresa=empresa,
    )

    lineas = compra.lineas.select_related('producto', 'impuesto').all()
    pagos = compra.pagos_compra.all()
    resumen_impuestos = []
    impuestos_por_nombre = {}
    for linea in lineas:
        nombre = linea.impuesto.nombre if linea.impuesto_id else "Exento"
        impuestos_por_nombre.setdefault(nombre, Decimal("0.00"))
        impuestos_por_nombre[nombre] += Decimal(linea.impuesto_monto or 0)
    for nombre, monto in impuestos_por_nombre.items():
        resumen_impuestos.append({"nombre": nombre, "monto": monto.quantize(Decimal("0.01"))})

    logo_url = _obtener_logo_url(empresa)
    html_string = render_to_string(
        "facturacion/compra_pdf.html",
        {
            "empresa": empresa,
            "compra": compra,
            "lineas": lineas,
            "pagos": pagos,
            "resumen_impuestos": resumen_impuestos,
            "logo_url": logo_url,
        },
    )

    pdf_file = HTML(string=html_string, base_url=str(settings.BASE_DIR)).write_pdf()
    nombre_archivo = _nombre_archivo_pdf(
        "Compra",
        compra.numero_compra or f"compra_{compra.id}",
        compra.proveedor_nombre,
    )

    response = HttpResponse(pdf_file, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{nombre_archivo}"'
    if modo_app:
        return respuesta_compras_app(response)
    return response


@login_required
def kardex_inventario(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .kardex import anotar_usuarios_kardex
    from .mobile_kardex import autorizar_kardex_app, es_kardex_app, render_kardex_app, validar_relaciones_kardex_app

    modo_app = es_kardex_app(request, empresa)
    producto_seleccionado_app = None
    if modo_app:
        autorizar_kardex_app(request, empresa)
        producto_seleccionado_app = validar_relaciones_kardex_app(empresa, request.GET.get("producto"))
    producto_id = request.GET.get("producto")
    tipo = request.GET.get("tipo", "").strip()
    fecha_desde = request.GET.get("fecha_desde", "").strip()
    fecha_hasta = request.GET.get("fecha_hasta", "").strip()

    productos = Producto.objects.filter(
        empresa=empresa,
        controla_inventario=True
    ).order_by('nombre')

    movimientos_generales = MovimientoInventario.objects.filter(
        empresa=empresa
    ).select_related('producto', 'bodega', 'factura', 'nota_credito', 'compra_documento', 'usuario')
    movimientos_lotes = MovimientoLoteBodega.objects.filter(
        empresa=empresa,
        tipo__in=['traslado_salida', 'traslado_entrada', 'regalia'],
    ).select_related('lote', 'lote__producto', 'bodega', 'usuario')

    if producto_id:
        try:
            producto_id_int = int(producto_id)
            movimientos_generales = movimientos_generales.filter(producto_id=producto_id_int)
            movimientos_lotes = movimientos_lotes.filter(lote__producto_id=producto_id_int)
        except (TypeError, ValueError):
            producto_id = ""

    if tipo:
        movimientos_generales = movimientos_generales.filter(tipo=tipo)
        movimientos_lotes = movimientos_lotes.filter(tipo=tipo)

    if fecha_desde:
        movimientos_generales = movimientos_generales.filter(fecha__date__gte=fecha_desde)
        movimientos_lotes = movimientos_lotes.filter(fecha__date__gte=fecha_desde)

    if fecha_hasta:
        movimientos_generales = movimientos_generales.filter(fecha__date__lte=fecha_hasta)
        movimientos_lotes = movimientos_lotes.filter(fecha__date__lte=fecha_hasta)

    movimientos_generales = list(movimientos_generales)
    referencias_regalia_registradas = {
        (movimiento.producto_id, movimiento.bodega_id, movimiento.referencia)
        for movimiento in movimientos_generales
        if movimiento.tipo == 'regalia' and movimiento.referencia
    }

    movimientos = []
    for movimiento in movimientos_generales:
        movimiento.producto_kardex = movimiento.producto
        movimiento.lote_kardex = None
        movimientos.append(movimiento)

    for movimiento in movimientos_lotes:
        clave_regalia = (
            movimiento.lote.producto_id,
            movimiento.bodega_id,
            movimiento.referencia,
        )
        if (
            movimiento.tipo == 'regalia'
            and movimiento.referencia
            and clave_regalia in referencias_regalia_registradas
        ):
            continue
        movimiento.producto_kardex = movimiento.lote.producto
        movimiento.lote_kardex = movimiento.lote
        movimientos.append(movimiento)

    movimientos.sort(key=lambda movimiento: (movimiento.fecha, movimiento.id), reverse=True)

    resumen = {
        "total_movimientos": len(movimientos),
        "entradas": sum(
            movimiento.tipo in [
                'entrada', 'entrada_compra', 'ajuste_entrada', 'devolucion_nota_credito',
                'reversion_factura', 'traslado_entrada',
            ]
            for movimiento in movimientos
        ),
        "salidas": sum(
            movimiento.tipo in [
                'salida_factura', 'ajuste_salida', 'reversion_nota_credito', 'regalia',
                'traslado_salida',
            ]
            for movimiento in movimientos
        ),
    }

    tipos_movimiento = list(MovimientoInventario.TIPOS)
    tipos_existentes = {valor for valor, _etiqueta in tipos_movimiento}
    tipos_movimiento.extend(
        (valor, etiqueta)
        for valor, etiqueta in MovimientoLoteBodega.TIPOS
        if valor in {'traslado_salida', 'traslado_entrada'} and valor not in tipos_existentes
    )

    if modo_app:
        return render_kardex_app(request, empresa, {
            "empresa": empresa, "productos": productos, "movimientos": movimientos,
            "resumen": resumen, "producto_id": str(producto_id or ""), "tipo": tipo,
            "fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta,
            "tipos_movimiento": tipos_movimiento,
        }, producto_seleccionado_app)
    movimientos = movimientos[:150]
    anotar_usuarios_kardex(movimientos, empresa)
    return render(request, "facturacion/kardex_premium.html", {
        "empresa": empresa,
        "productos": productos,
        "movimientos": movimientos,
        "resumen": resumen,
        "producto_id": str(producto_id or ""),
        "tipo": tipo,
        "fecha_desde": fecha_desde,
        "fecha_hasta": fecha_hasta,
        "tipos_movimiento": tipos_movimiento,
    })


@login_required
def cai_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    uso_documento = request.GET.get("uso_documento", "").strip()
    cais = CAI.objects.filter(empresa=empresa).order_by('-fecha_creacion')
    hoy = timezone.now().date()
    fecha_alerta = hoy + timezone.timedelta(days=15)

    if uso_documento in {"factura", "nota_credito"}:
        cais = cais.filter(uso_documento=uso_documento)

    resumen_base = CAI.objects.filter(empresa=empresa)
    resumen = {
        "total": resumen_base.count(),
        "activos": resumen_base.filter(activo=True).count(),
        "vencidos": resumen_base.filter(fecha_limite__lt=hoy).count(),
        "vigentes": resumen_base.filter(
            fecha_activacion__lte=hoy,
            fecha_limite__gte=hoy,
            activo=True,
        ).count(),
        "por_vencer": resumen_base.filter(
            activo=True,
            fecha_activacion__lte=hoy,
            fecha_limite__gte=hoy,
            fecha_limite__lte=fecha_alerta
        ).count(),
        "agotados": resumen_base.filter(correlativo_actual__gte=F('rango_final')).count(),
    }

    return render(request, "facturacion/cai_premium.html", {
        "empresa": empresa,
        "cais": cais,
        "resumen": resumen,
        "hoy": hoy,
        "fecha_alerta": fecha_alerta,
        "uso_documento": uso_documento,
        "permite_gestion_fiscal_historica": config_avanzada.permite_gestion_fiscal_historica,
    })


@login_required
def crear_cai(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    if request.method == "POST":
        form = CAIForm(request.POST)
        if form.is_valid():
            cai = form.save(commit=False)
            cai.empresa = empresa
            cai.save()
            messages.success(request, "CAI creado correctamente.")
            return redirect("cai_facturacion", empresa_slug=empresa.slug)
    else:
        form = CAIForm()

    return render(request, "facturacion/crear_cai.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Nuevo CAI",
        "texto_boton": "Guardar CAI",
    })


@login_required
def editar_cai(request, empresa_slug, cai_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cai = get_object_or_404(CAI, id=cai_id, empresa=empresa)

    if request.method == "POST":
        form = CAIForm(request.POST, instance=cai)
        if form.is_valid():
            form.save()
            messages.success(request, "CAI actualizado correctamente.")
            return redirect("cai_facturacion", empresa_slug=empresa.slug)
    else:
        form = CAIForm(instance=cai)

    return render(request, "facturacion/crear_cai.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Editar CAI",
        "texto_boton": "Guardar Cambios",
    })


@login_required
@require_POST
def eliminar_cai(request, empresa_slug, cai_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cai = get_object_or_404(CAI, id=cai_id, empresa=empresa)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)

    if not config_avanzada.permite_gestion_fiscal_historica:
        messages.error(request, "Esta empresa no tiene habilitada la correccion fiscal historica.")
    elif cai.factura_set.exists() or cai.notacredito_set.exists():
        messages.error(request, "No se puede eliminar este CAI porque todavia tiene documentos asociados.")
    else:
        cai.delete()
        messages.success(request, "CAI eliminado correctamente.")

    return redirect("cai_facturacion", empresa_slug=empresa.slug)


@login_required
def impuestos_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    impuestos = TipoImpuesto.objects.all().order_by('porcentaje', 'nombre')
    resumen = {
        "total": impuestos.count(),
        "activos": impuestos.filter(activo=True).count(),
        "inactivos": impuestos.filter(activo=False).count(),
        "promedio": (impuestos.aggregate(valor=Sum('porcentaje')).get('valor') or Decimal('0.00')) / impuestos.count() if impuestos.count() else Decimal('0.00'),
    }

    return render(request, "facturacion/impuestos_premium.html", {
        "empresa": empresa,
        "impuestos": impuestos,
        "resumen": resumen,
    })


@login_required
def crear_impuesto(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    if request.method == "POST":
        form = TipoImpuestoForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Impuesto creado correctamente.")
            return redirect("impuestos_facturacion", empresa_slug=empresa.slug)
    else:
        form = TipoImpuestoForm()

    return render(request, "facturacion/crear_impuesto.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Nuevo Impuesto",
        "texto_boton": "Guardar Impuesto",
    })


@login_required
def editar_impuesto(request, empresa_slug, impuesto_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    impuesto = get_object_or_404(TipoImpuesto, id=impuesto_id)

    if request.method == "POST":
        form = TipoImpuestoForm(request.POST, instance=impuesto)
        if form.is_valid():
            form.save()
            messages.success(request, "Impuesto actualizado correctamente.")
            return redirect("impuestos_facturacion", empresa_slug=empresa.slug)
    else:
        form = TipoImpuestoForm(instance=impuesto)

    return render(request, "facturacion/crear_impuesto.html", {
        "empresa": empresa,
        "form": form,
        "titulo": "Editar Impuesto",
        "texto_boton": "Guardar Cambios",
    })


def _guardar_producto_formulario(form, empresa, usuario, *, crear=False, costo_anterior=None, finalizar=None):
    """Original product save/distribution, shared without changing its callers."""
    with transaction.atomic():
        if crear:
            producto = form.save(commit=False)
            producto.empresa = empresa
            producto.save()
        else:
            producto = form.save()
        if _empresa_muestra_costo_real_inventario(empresa):
            _registrar_cambio_costo_real(producto, Decimal("0") if crear else costo_anterior, usuario)
        if getattr(form, "mostrar_perfil_farmaceutico", False):
            form.guardar_perfil_farmaceutico(producto)
        if finalizar is None:
            _aplicar_distribucion_bodegas_producto(producto, form, usuario=usuario)
        else:
            finalizar(producto)
    return producto


from .mobile_product_initial_lot import transaccion_primer_lote_app


@login_required
@xframe_options_sameorigin
@transaccion_primer_lote_app
def crear_producto(request, empresa_slug):
    from .mobile_product_management import (
        autorizar_gestion_producto_app, es_gestion_producto_app,
        render_gestion_producto_app, validar_formulario_producto_app,
        validar_preparacion_bodegas_producto_app, volver_gestion_producto_app,
    )
    from .mobile_product_initial_lot import (
        guardar_lote_inicial_app, preparar_lote_inicial_app,
        validar_lote_inicial_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_gestion_producto_app(request, empresa)
    if modo_app:
        autorizar_gestion_producto_app(request, empresa, "crear")
        validar_preparacion_bodegas_producto_app(empresa)
    quick_mode = request.GET.get("modal") == "1" or request.POST.get("quick_mode") == "1"
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if config_avanzada.usa_bodegas_internas:
        _asegurar_bodegas_farmaceuticas(empresa)

    if request.method == "POST":
        form = ProductoForm(request.POST, request.FILES, empresa=empresa)
        if modo_app:
            validar_formulario_producto_app(request, form)
            preparar_lote_inicial_app(request, empresa, form)
        producto_valido = form.is_valid()
        lote_valido = validar_lote_inicial_app(form) if modo_app else True
        if producto_valido and lote_valido and not form.errors:
            try:
                finalizar = (
                    (lambda producto: guardar_lote_inicial_app(request, empresa, producto, form))
                    if modo_app and getattr(form, "mobile_initial_lot_selected", False) else None
                )
                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True, finalizar=finalizar)
                if quick_mode:
                    return render(request, "facturacion/crear_producto_rapido_modal.html", {
                        "empresa": empresa,
                        "success_payload": {
                            "type": "erp-producto-creado",
                            "producto": {
                                "id": producto.id,
                                "nombre": producto.nombre,
                                "precio": str(producto.precio or "0"),
                                "foto_url": producto.foto.url if producto.foto else "",
                                "impuesto_id": str(producto.impuesto_predeterminado_id or ""),
                                "tipo_item": producto.tipo_item,
                                "unidad_medida": producto.unidad_medida,
                            },
                        },
                    })
                messages.success(
                    request,
                    "Producto, primer lote y existencia inicial registrados correctamente."
                    if modo_app and getattr(form, "mobile_initial_lot_selected", False)
                    else "Producto creado correctamente.",
                )
                if modo_app:
                    return volver_gestion_producto_app(request, empresa, producto)
                return _redirect_seguro(request, "productos_facturacion", empresa_slug=empresa.slug)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
    else:
        form = ProductoForm(empresa=empresa)
        if modo_app:
            preparar_lote_inicial_app(request, empresa, form)
        nombre_prefill = (request.GET.get("nombre") or "").strip()
        if nombre_prefill:
            form.fields["nombre"].initial = nombre_prefill

    if modo_app:
        return render_gestion_producto_app(request, empresa, form)
    template_name = "facturacion/crear_producto_rapido_modal.html" if quick_mode else "facturacion/crear_producto.html"
    return render(request, template_name, {
        "empresa": empresa,
        "form": form,
        "quick_mode": quick_mode,
        "mostrar_perfil_farmaceutico": getattr(form, "mostrar_perfil_farmaceutico", False),
        "mostrar_bodega_inicial": getattr(form, "mostrar_bodega_inicial", False),
        "lector_codigo_activo": getattr(form, "lector_codigo_activo", False),
        "distribucion_bodegas": form.distribucion_bodegas() if getattr(form, "mostrar_bodega_inicial", False) else [],
        "next": request.GET.get("next", ""),
        "titulo": "Nuevo Producto",
        "texto_boton": "Guardar Producto",
    })


@login_required
def editar_producto(request, empresa_slug, producto_id):
    from .mobile_product_management import (
        autorizar_gestion_producto_app, es_gestion_producto_app, identidad_producto_app,
        render_gestion_producto_app, validar_formulario_producto_app,
        validar_relaciones_gestion_producto_app, volver_gestion_producto_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_gestion_producto_app(request, empresa)
    if modo_app:
        autorizar_gestion_producto_app(request, empresa, "editar", producto_id)
    producto = get_object_or_404(Producto, id=producto_id, empresa=empresa, eliminado=False)
    if modo_app:
        validar_relaciones_gestion_producto_app(empresa, producto)
        producto_original = identidad_producto_app(producto)
    puede_configurar_vencimientos = (
        not modo_app
        and producto.controla_inventario
        and request.user.puede_acceder_empresa(empresa)
        and request.user.tiene_permiso_erp("puede_configuracion_facturacion", empresa)
        and (
            _empresa_usa_control_lotes_fefo(empresa)
            or ConfiguracionAvanzadaEmpresa.para_empresa(empresa).ventas_solo_desde_vitrina
        )
    )
    if request.method == "POST" and "venta_lotes_vencidos" in request.POST:
        if not puede_configurar_vencimientos:
            raise PermissionDenied("No tiene permiso para cambiar el bloqueo de vencimientos.")
        accion = request.POST["venta_lotes_vencidos"]
        if accion not in {"permitir", "bloquear"}:
            return HttpResponse("Acción de vencimientos inválida.", status=400)
        producto.permitir_venta_lotes_vencidos = accion == "permitir"
        producto.save(update_fields=["permitir_venta_lotes_vencidos"])
        messages.success(request, "Se actualizó el bloqueo de vencimientos de este producto.")
        return redirect("editar_producto_facturacion", empresa_slug=empresa.slug, producto_id=producto.pk)

    costo_real_anterior = producto.costo_real_inventario

    if request.method == "POST":
        form = ProductoForm(request.POST, request.FILES, instance=producto, empresa=empresa)
        if modo_app:
            validar_formulario_producto_app(request, form)
        if form.is_valid():
            try:
                producto = _guardar_producto_formulario(form, empresa, request.user, costo_anterior=costo_real_anterior)
                messages.success(request, "Producto actualizado correctamente.")
                if modo_app:
                    return volver_gestion_producto_app(request, empresa, producto)
                return redirect("productos_facturacion", empresa_slug=empresa.slug)
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
    else:
        form = ProductoForm(instance=producto, empresa=empresa)

    if modo_app:
        return render_gestion_producto_app(request, empresa, form, producto_original)
    lotes_producto = (
        ExistenciaLoteBodega.objects.filter(
            empresa=empresa,
            lote__producto=producto,
        )
        .select_related("bodega", "lote")
        .order_by("lote__fecha_vencimiento", "bodega__tipo", "bodega__nombre")
    )

    return render(request, "facturacion/crear_producto.html", {
        "empresa": empresa,
        "form": form,
        "mostrar_perfil_farmaceutico": getattr(form, "mostrar_perfil_farmaceutico", False),
        "mostrar_bodega_inicial": getattr(form, "mostrar_bodega_inicial", False),
        "lector_codigo_activo": getattr(form, "lector_codigo_activo", False),
        "distribucion_bodegas": form.distribucion_bodegas() if getattr(form, "mostrar_bodega_inicial", False) else [],
        "lotes_producto": lotes_producto,
        "producto_actual": producto,
        "puede_configurar_vencimientos": puede_configurar_vencimientos,
        "titulo": "Editar Producto",
        "texto_boton": "Guardar Cambios",
    })


@login_required
@require_POST
def eliminar_producto(request, empresa_slug, producto_id):
    from .mobile_product_management import (
        autorizar_gestion_producto_app, es_gestion_producto_app,
        gestion_productos_disponible_app, identidad_producto_app,
        render_gestion_producto_app, validar_relaciones_gestion_producto_app,
        volver_gestion_producto_app,
    )

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_gestion_producto_app(request, empresa)
    if modo_app:
        autorizar_gestion_producto_app(request, empresa, "eliminar", producto_id)
    producto = get_object_or_404(Producto, id=producto_id, empresa=empresa, eliminado=False)
    if modo_app:
        validar_relaciones_gestion_producto_app(empresa, producto)
    form = EliminarProductoForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Indica un motivo claro para dejar registrada la baja del producto.")
        if modo_app:
            if gestion_productos_disponible_app(request, empresa)["editar"]:
                return render_gestion_producto_app(
                    request, empresa, ProductoForm(instance=producto, empresa=empresa),
                    identidad_producto_app(producto), delete_form=form,
                )
            return volver_gestion_producto_app(request, empresa)
        return redirect("productos_facturacion", empresa_slug=empresa.slug)

    motivo = form.cleaned_data["motivo"].strip()
    with transaction.atomic():
        BitacoraProductoEliminado.objects.create(
            empresa=empresa,
            producto=producto,
            usuario=request.user,
            motivo=motivo,
            nombre_producto=producto.nombre,
            codigo_producto=producto.codigo,
            tipo_item=producto.tipo_item,
            precio=producto.precio,
            controlaba_inventario=producto.controla_inventario,
            stock_al_momento=producto.stock_actual,
        )
        producto.activo = False
        producto.eliminado = True
        producto.fecha_eliminacion = timezone.now()
        producto.eliminado_por = request.user
        producto.motivo_eliminacion = motivo
        producto.save(update_fields=[
            "activo",
            "eliminado",
            "fecha_eliminacion",
            "eliminado_por",
            "motivo_eliminacion",
        ])

    messages.success(request, f"Producto {producto.nombre} eliminado del catalogo operativo y registrado en bitacora.")
    if modo_app:
        return volver_gestion_producto_app(request, empresa)
    return redirect("productos_facturacion", empresa_slug=empresa.slug)


@login_required
def categorias_farmaceuticas(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _puede_gestionar_catalogo_productos(request.user, empresa):
        raise PermissionDenied("No tiene permiso para administrar categorías farmacéuticas.")
    if not _empresa_usa_perfil_farmaceutico(empresa):
        messages.error(request, "Las categorias farmaceuticas no estan activas para esta empresa.")
        return redirect("productos_facturacion", empresa_slug=empresa.slug)

    categoria_id = request.GET.get("editar", "").strip()
    categoria = None
    if categoria_id:
        categoria = get_object_or_404(CategoriaProductoFarmaceutico, id=categoria_id, empresa=empresa)

    form = CategoriaProductoFarmaceuticoForm(request.POST or None, instance=categoria)
    if request.method == "POST" and form.is_valid():
        categoria_guardada = form.save(commit=False)
        categoria_guardada.empresa = empresa
        categoria_guardada.save()
        messages.success(request, "Categoria farmaceutica guardada correctamente.")
        return redirect("categorias_farmaceuticas", empresa_slug=empresa.slug)

    categorias = CategoriaProductoFarmaceutico.objects.filter(empresa=empresa).order_by("nombre")
    return render(request, "facturacion/categorias_farmaceuticas.html", {
        "empresa": empresa,
        "form": form,
        "categorias": categorias,
        "categoria": categoria,
    })


@login_required
def notas_credito_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    q = request.GET.get("q", "").strip()
    notas_credito = NotaCredito.objects.filter(empresa=empresa).select_related('cliente', 'factura_origen').order_by('-fecha_creacion')
    if q:
        notas_credito = notas_credito.filter(
            Q(numero_nota__icontains=q) |
            Q(cliente__nombre__icontains=q) |
            Q(factura_origen__numero_factura__icontains=q) |
            Q(motivo__icontains=q)
        )
    resumen = {
        "total": notas_credito.count(),
        "borradores": notas_credito.filter(estado='borrador').count(),
        "emitidas": notas_credito.filter(estado='emitida').count(),
        "monto_total": sum((nota.total for nota in notas_credito), Decimal('0.00')),
    }

    return render(request, "facturacion/notas_credito_premium.html", {
        "empresa": empresa,
        "notas_credito": notas_credito,
        "resumen": resumen,
        "q": q,
        "notas_sugeridas": list(
            NotaCredito.objects.filter(empresa=empresa)
            .select_related('cliente', 'factura_origen')
            .order_by('-fecha_creacion')
            .values_list('numero_nota', flat=True)
        ),
        "clientes_sugeridos": NotaCredito.objects.filter(empresa=empresa).select_related('cliente').values_list('cliente__nombre', flat=True).distinct(),
    })


@login_required
def recibos_dashboard(request, empresa_slug):
    from .mobile_receipts import autorizar_recibos_app, es_recibos_app, listar_recibos_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if es_recibos_app(request, empresa):
        autorizar_recibos_app(request, empresa)
        return listar_recibos_app(request, empresa)
    q = request.GET.get("q", "").strip()
    recibos = ReciboPago.objects.filter(empresa=empresa).select_related('cliente', 'factura', 'pago').order_by('-fecha_creacion')
    if q:
        recibos = recibos.filter(
            Q(numero_recibo__icontains=q) |
            Q(cliente__nombre__icontains=q) |
            Q(referencia__icontains=q) |
            Q(concepto__icontains=q) |
            Q(factura__numero_factura__icontains=q)
        )
    recibos_activos = recibos.filter(pago__anulado=False)
    resumen = {
        "total": recibos.count(),
        "monto_total": sum((recibo.monto for recibo in recibos_activos), Decimal('0.00')),
        "efectivo": recibos_activos.filter(metodo='efectivo').count(),
        "transferencia": recibos_activos.filter(metodo='transferencia').count(),
    }

    return render(request, "facturacion/recibos_premium.html", {
        "empresa": empresa,
        "recibos": recibos,
        "resumen": resumen,
        "q": q,
        "recibos_sugeridos": ReciboPago.objects.filter(empresa=empresa).values_list('numero_recibo', flat=True),
        "clientes_sugeridos": ReciboPago.objects.filter(empresa=empresa).select_related('cliente').values_list('cliente__nombre', flat=True).distinct(),
    })


@login_required
def ver_recibo(request, empresa_slug, recibo_id):
    from .mobile_receipts import autorizar_recibos_app, es_recibos_app, render_recibo_app, validar_recibo_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_recibos_app(request, empresa)
    if modo_app:
        autorizar_recibos_app(request, empresa, recibo_id)
        validar_recibo_app(empresa, recibo_id, detalle=True)
    recibo = get_object_or_404(
        ReciboPago.objects.select_related('cliente', 'factura', 'pago'),
        id=recibo_id,
        empresa=empresa,
    )
    pagos_factura = list(
        recibo.factura.pagos_facturacion.filter(anulado=False).select_related("cuenta_financiera", "cajero").order_by("fecha", "id")
    )
    total_pagos_previos = sum(
        (pago.total_aplicado for pago in pagos_factura if recibo.pago_id and pago.id != recibo.pago_id),
        Decimal("0.00"),
    )
    if modo_app:
        return render_recibo_app(request, empresa, {
            "recibo": recibo, "pagos_factura": pagos_factura,
            "total_pagos_previos": total_pagos_previos,
        })

    return render(request, "facturacion/ver_recibo_premium.html", {
        "empresa": empresa,
        "recibo": recibo,
        "pagos_factura": pagos_factura,
        "total_pagos_previos": total_pagos_previos,
    })


@login_required
def editar_recibo(request, empresa_slug, recibo_id):
    from .mobile_receipts import autorizar_recibos_app, es_recibos_app, render_recibo_app, validar_recibo_app, volver_recibo_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_recibos_app(request, empresa)
    if modo_app:
        autorizar_recibos_app(request, empresa, recibo_id, editar=True, campos=ReciboPagoForm.base_fields)
        validar_recibo_app(empresa, recibo_id)
    recibo = get_object_or_404(
        ReciboPago.objects.select_related('cliente', 'factura', 'pago'),
        id=recibo_id,
        empresa=empresa,
    )
    if recibo.pago.anulado:
        messages.error(request, 'El recibo pertenece a un pago anulado y conserva sus datos originales.')
        return redirect('ver_recibo', empresa_slug=empresa.slug, recibo_id=recibo.pk)
    form = ReciboPagoForm(request.POST or None, instance=recibo)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Recibo {recibo.numero_recibo} actualizado correctamente.")
        if modo_app:
            return volver_recibo_app(empresa, recibo)
        return redirect("ver_recibo", empresa_slug=empresa.slug, recibo_id=recibo.id)

    if modo_app:
        return render_recibo_app(request, empresa, {"recibo": recibo, "form": form}, editar=True)
    return render(request, "facturacion/editar_recibo_premium.html", {
        "empresa": empresa,
        "recibo": recibo,
        "form": form,
    })


@login_required
def descargar_recibo_pdf(request, empresa_slug, recibo_id):
    from .mobile_receipts import autorizar_recibos_app, es_recibos_app, respuesta_recibos_app, validar_recibo_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_recibos_app(request, empresa)
    if modo_app:
        autorizar_recibos_app(request, empresa, recibo_id)
        validar_recibo_app(empresa, recibo_id)
    recibo = get_object_or_404(
        ReciboPago.objects.select_related('cliente', 'factura', 'pago'),
        id=recibo_id,
        empresa=empresa,
    )

    logo_url = _obtener_logo_url(empresa)

    html_string = render_to_string(
        "facturacion/recibo_pdf.html",
        {
            "empresa": empresa,
            "recibo": recibo,
            "logo_url": logo_url,
        }
    )

    html = HTML(string=html_string, base_url=str(settings.BASE_DIR))
    pdf_file = html.write_pdf()

    nombre_archivo = _nombre_archivo_pdf(
        "Recibo",
        recibo.numero_recibo or f"recibo_{recibo.id}",
        recibo.cliente.nombre,
    )

    response = HttpResponse(pdf_file, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    if modo_app:
        return respuesta_recibos_app(response)
    return response


@login_required
def egresos_dashboard(request, empresa_slug):
    from .mobile_egresos import autorizar_egresos_app, es_egresos_app, listar_egresos_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if es_egresos_app(request, empresa):
        autorizar_egresos_app(request, empresa)
        return listar_egresos_app(request, empresa)
    q = request.GET.get("q", "").strip()
    metodo = request.GET.get("metodo", "").strip()
    egresos = (
        ComprobanteEgresoCompra.objects.filter(empresa=empresa)
        .select_related('compra', 'proveedor', 'pago')
        .order_by('-fecha_creacion')
    )
    if q:
        egresos = egresos.filter(
            Q(numero_comprobante__icontains=q) |
            Q(proveedor_nombre__icontains=q) |
            Q(referencia__icontains=q) |
            Q(compra__numero_compra__icontains=q)
        )
    if metodo in {"efectivo", "transferencia", "tarjeta"}:
        egresos = egresos.filter(metodo=metodo)

    resumen = {
        "total": egresos.count(),
        "monto_total": sum((egreso.monto for egreso in egresos), Decimal('0.00')),
        "efectivo": egresos.filter(metodo='efectivo').count(),
        "transferencia": egresos.filter(metodo='transferencia').count(),
    }

    return render(request, "facturacion/egresos_premium.html", {
        "empresa": empresa,
        "egresos": egresos,
        "resumen": resumen,
        "q": q,
        "metodo": metodo,
    })


@login_required
def ver_comprobante_egreso(request, empresa_slug, comprobante_id):
    from .mobile_egresos import autorizar_egresos_app, es_egresos_app, render_egreso_app, validar_egreso_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_egresos_app(request, empresa)
    if modo_app:
        autorizar_egresos_app(request, empresa, comprobante_id)
        validar_egreso_app(empresa, comprobante_id)
    comprobante = get_object_or_404(
        ComprobanteEgresoCompra.objects.select_related('compra', 'proveedor', 'pago'),
        id=comprobante_id,
        empresa=empresa,
    )

    if modo_app:
        return render_egreso_app(request, empresa, {"empresa": empresa, "comprobante": comprobante})
    return render(request, "facturacion/ver_comprobante_egreso_premium.html", {
        "empresa": empresa,
        "comprobante": comprobante,
    })


@login_required
def descargar_comprobante_egreso_pdf(request, empresa_slug, comprobante_id):
    from .mobile_egresos import autorizar_egresos_app, es_egresos_app, respuesta_egresos_app, validar_egreso_app

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_egresos_app(request, empresa)
    if modo_app:
        autorizar_egresos_app(request, empresa, comprobante_id)
        validar_egreso_app(empresa, comprobante_id)
    comprobante = get_object_or_404(
        ComprobanteEgresoCompra.objects.select_related('compra', 'proveedor', 'pago'),
        id=comprobante_id,
        empresa=empresa,
    )

    logo_url = _obtener_logo_url(empresa)
    html_string = render_to_string(
        "facturacion/comprobante_egreso_pdf.html",
        {
            "empresa": empresa,
            "comprobante": comprobante,
            "logo_url": logo_url,
        }
    )

    html = HTML(string=html_string, base_url=str(settings.BASE_DIR))
    pdf_file = html.write_pdf()

    nombre_archivo = _nombre_archivo_pdf(
        "Comprobante_Egreso",
        comprobante.numero_comprobante or f"egreso_{comprobante.id}",
        comprobante.proveedor_nombre,
    )

    response = HttpResponse(pdf_file, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    if modo_app:
        return respuesta_egresos_app(response)
    return response


@login_required
def detalle_factura_para_nota_credito(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura = get_object_or_404(
        Factura.objects.select_related('cliente').prefetch_related('lineas__producto', 'lineas__impuesto'),
        id=factura_id,
        empresa=empresa,
        estado='emitida',
    )

    lineas = []
    for linea in factura.lineas.all():
        disponible = cantidad_disponible_para_linea(linea)
        if disponible <= 0:
            continue
        lineas.append({
            "linea_factura_origen_id": linea.pk,
            "producto_id": linea.producto_id,
            "producto_nombre": linea.descripcion_visual,
            "cantidad": str(disponible),
            "cantidad_original": str(linea.cantidad),
            "precio_unitario": str(linea.precio_unitario),
            "descuento_porcentaje": str(linea.descuento_porcentaje or 0),
            "comentario": linea.comentario or "",
            "impuesto_id": linea.impuesto_id,
            "impuesto_nombre": linea.impuesto.nombre,
            "linea_total": str(linea.subtotal + linea.impuesto_monto),
        })

    return JsonResponse({
        "factura_id": factura.id,
        "numero_factura": factura.numero_factura or str(factura.id),
        "cliente": factura.cliente.nombre,
        "moneda": factura.moneda,
        "total": str(factura.total),
        "saldo_disponible": str(factura.total_documento_ajustado),
        "lineas": lineas,
    })


@login_required
def crear_nota_credito(request, empresa_slug):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    NotaCreditoForm = modelform_factory(
        NotaCredito,
        fields=[
            'factura_origen',
            'fecha_emision',
            'motivo',
            'estado',
        ]
    )

    LineaFormSet = inlineformset_factory(
        NotaCredito,
        LineaNotaCredito,
        fields=[
            'linea_factura_origen',
            'producto',
            'cantidad',
            'precio_unitario',
            'descuento_porcentaje',
            'comentario',
            'impuesto'
        ],
        extra=1,
        can_delete=True,
        widgets={'linea_factura_origen': forms.HiddenInput()},
    )

    productos_qs = Producto.objects.filter(empresa=empresa, activo=True).select_related('impuesto_predeterminado')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True)
    facturas_qs = Factura.objects.filter(empresa=empresa, estado='emitida').order_by('-fecha_emision')

    if request.method == "POST":
        form = NotaCreditoForm(request.POST)
        form.fields['factura_origen'].queryset = facturas_qs

        nota_temp = NotaCredito(empresa=empresa)
        formset = LineaFormSet(request.POST, instance=nota_temp)

        for f in formset.forms:
            f.fields['linea_factura_origen'].queryset = LineaFactura.objects.filter(factura__empresa=empresa)
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs

        lineas_validas = []

        for f in formset.forms:
            prefix = f.prefix
            producto_raw = (request.POST.get(f"{prefix}-producto") or "").strip()
            cantidad_raw = (request.POST.get(f"{prefix}-cantidad") or "").strip()
            precio_raw = (request.POST.get(f"{prefix}-precio_unitario") or "").strip()
            descuento_raw = (request.POST.get(f"{prefix}-descuento_porcentaje") or "").strip()
            comentario_raw = (request.POST.get(f"{prefix}-comentario") or "").strip()
            impuesto_raw = (request.POST.get(f"{prefix}-impuesto") or "").strip()
            delete_raw = request.POST.get(f"{prefix}-DELETE")

            fila_vacia = (
                not producto_raw and
                not cantidad_raw and
                not precio_raw and
                not descuento_raw and
                not comentario_raw and
                not impuesto_raw
            )

            if delete_raw or fila_vacia:
                continue

            if f.is_valid():
                lineas_validas.append(f)

        if form.is_valid() and lineas_validas:
            try:
                with transaction.atomic():
                    estado_destino = form.cleaned_data['estado']
                    nota = form.save(commit=False)
                    nota.empresa = empresa
                    nota.cliente = nota.factura_origen.cliente
                    nota.vendedor = nota.factura_origen.vendedor
                    nota.moneda = nota.factura_origen.moneda
                    nota.tipo_cambio = nota.factura_origen.tipo_cambio
                    nota.estado = 'borrador'
                    nota.save()
                    formset.instance = nota

                    for f in lineas_validas:
                        linea = f.save(commit=False)
                        linea.nota_credito = nota
                        linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        linea.save()

                    nota.calcular_totales()
                    nota.estado = estado_destino
                    nota.full_clean()
                    nota.save(update_fields=['subtotal', 'impuesto', 'total', 'total_lempiras', 'estado'])
                    if estado_destino == 'emitida':
                        _registrar_entrada_nota_credito(nota, usuario=request.user)
                        registrar_asiento_nota_credito(nota)
                    nota.factura_origen.actualizar_estado_pago()

                messages.success(request, "Nota de crédito guardada correctamente.")
                return redirect("notas_credito_dashboard", empresa_slug=empresa.slug)
            except (ValueError, ValidationError) as exc:
                messages.error(request, str(exc))
        elif form.is_valid():
            messages.error(request, "Debe agregar al menos una línea válida en la nota de crédito.")

    else:
        form = NotaCreditoForm()
        form.fields['factura_origen'].queryset = facturas_qs
        formset = LineaFormSet()

        for f in formset:
            f.fields['linea_factura_origen'].queryset = LineaFactura.objects.filter(factura__empresa=empresa)
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs

    return render(request, "facturacion/crear_nota_credito_premium.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "facturas_sugeridas": [
            {
                "id": factura.id,
                "label": f"{factura.numero_factura or factura.id} - {factura.cliente.nombre}"
            }
            for factura in facturas_qs.select_related('cliente')
        ],
        "titulo_documento": "Nota de Crédito",
    })


@login_required
def editar_nota_credito(request, empresa_slug, nota_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    nota = get_object_or_404(NotaCredito, id=nota_id, empresa=empresa)

    NotaCreditoForm = modelform_factory(
        NotaCredito,
        fields=[
            'factura_origen',
            'fecha_emision',
            'motivo',
            'estado',
        ]
    )

    LineaFormSet = inlineformset_factory(
        NotaCredito,
        LineaNotaCredito,
        fields=[
            'linea_factura_origen',
            'producto',
            'cantidad',
            'precio_unitario',
            'descuento_porcentaje',
            'comentario',
            'impuesto'
        ],
        extra=0,
        can_delete=True,
        widgets={'linea_factura_origen': forms.HiddenInput()},
    )

    productos_qs = Producto.objects.filter(empresa=empresa, activo=True).select_related('impuesto_predeterminado')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True)
    facturas_qs = Factura.objects.filter(empresa=empresa, estado='emitida').order_by('-fecha_emision')

    if request.method == "POST":
        estado_original = nota.estado
        form = NotaCreditoForm(request.POST, instance=nota)
        form.fields['factura_origen'].queryset = facturas_qs
        formset = LineaFormSet(request.POST, instance=nota)

        for f in formset.forms:
            f.fields['linea_factura_origen'].queryset = LineaFactura.objects.filter(factura__empresa=empresa)
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs

        if form.is_valid() and formset.is_valid():
            try:
                with transaction.atomic():
                    estado_destino = form.cleaned_data['estado']
                    nota = form.save(commit=False)
                    nota.cliente = nota.factura_origen.cliente
                    nota.vendedor = nota.factura_origen.vendedor
                    nota.moneda = nota.factura_origen.moneda
                    nota.tipo_cambio = nota.factura_origen.tipo_cambio
                    nota.estado = 'borrador' if estado_destino == 'emitida' else estado_destino
                    nota.save()
                    lineas_actualizadas = formset.save(commit=False)
                    for linea in formset.deleted_objects:
                        linea.delete()
                    for linea in lineas_actualizadas:
                        if not linea.pk:
                            linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        linea.save()
                    formset.save_m2m()
                    nota.calcular_totales()
                    nota.estado = estado_destino
                    nota.full_clean()
                    nota.save(update_fields=['subtotal', 'impuesto', 'total', 'total_lempiras', 'estado'])
                    if estado_original != 'emitida' and estado_destino == 'emitida':
                        _registrar_entrada_nota_credito(nota, usuario=request.user)
                        registrar_asiento_nota_credito(nota)
                    elif estado_original == 'emitida' and estado_destino == 'emitida':
                        _reconstruir_nota_credito_emitida(nota, usuario=request.user)
                    elif estado_original == 'emitida' and estado_destino == 'anulada':
                        _revertir_entrada_nota_credito(nota, usuario=request.user)
                        registrar_reversion_documento(
                            empresa=nota.empresa,
                            documento_tipo='nota_credito',
                            documento_id=nota.id,
                            evento_origen='emision',
                            evento_reversion='anulacion',
                            fecha=timezone.now().date(),
                            descripcion=f"Reversion nota de credito {nota.numero_nota or nota.id}",
                            referencia=nota.numero_nota or str(nota.id),
                            origen_modulo='facturacion',
                            creado_por=nota.vendedor,
                        )
                    nota.factura_origen.actualizar_estado_pago()

                messages.success(request, "Nota de crédito actualizada correctamente.")
                return redirect("notas_credito_dashboard", empresa_slug=empresa.slug)
            except (ValueError, ValidationError) as exc:
                messages.error(request, str(exc))

    else:
        form = NotaCreditoForm(instance=nota)
        form.fields['factura_origen'].queryset = facturas_qs
        formset = LineaFormSet(instance=nota)

        for f in formset:
            f.fields['linea_factura_origen'].queryset = LineaFactura.objects.filter(factura__empresa=empresa)
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs

    return render(request, "facturacion/crear_nota_credito_premium.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "facturas_sugeridas": [
            {
                "id": factura.id,
                "label": f"{factura.numero_factura or factura.id} - {factura.cliente.nombre}"
            }
            for factura in facturas_qs.select_related('cliente')
        ],
        "titulo_documento": "Editar Nota de Crédito",
        "nota_credito": nota,
        "modo_edicion": True,
    })


@login_required
def ver_nota_credito(request, empresa_slug, nota_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    nota = get_object_or_404(NotaCredito, id=nota_id, empresa=empresa)
    resumen = nota.resumen_fiscal()

    return render(request, "facturacion/ver_nota_credito_premium.html", {
        "empresa": empresa,
        "nota": nota,
        "resumen": resumen,
    })


@login_required
def descargar_nota_credito_pdf(request, empresa_slug, nota_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    nota = get_object_or_404(NotaCredito, id=nota_id, empresa=empresa)
    resumen = nota.resumen_fiscal()

    logo_url = None

    if empresa.logo:
        logo_path = os.path.join(settings.MEDIA_ROOT, empresa.logo.name)
        logo_path = logo_path.replace("\\", "/")
        logo_url = "file:///" + logo_path

    html_string = render_to_string(
        "facturacion/nota_credito_pdf.html",
        {
            "empresa": empresa,
            "nota": nota,
            "resumen": resumen,
            "logo_url": logo_url,
        }
    )

    html = HTML(string=html_string, base_url=str(settings.BASE_DIR))
    pdf_file = html.write_pdf()

    nombre_archivo = _nombre_archivo_pdf(
        "Nota_Credito",
        nota.numero_nota or f"nota_{nota.id}",
        nota.cliente.nombre,
    )

    response = HttpResponse(pdf_file, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    return response


@login_required
@require_POST
def generar_nota_credito_desde_factura(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)

    nota = NotaCredito.objects.create(
        empresa=empresa,
        factura_origen=factura,
        cliente=factura.cliente,
        vendedor=factura.vendedor,
        moneda=factura.moneda,
        tipo_cambio=factura.tipo_cambio,
        fecha_emision=timezone.now().date(),
        motivo=f"Nota de crédito generada desde factura {factura.numero_factura or factura.id}",
        estado='borrador',
    )

    for linea in factura.lineas.all():
        cantidad_disponible = cantidad_disponible_para_linea(linea)
        if cantidad_disponible <= 0:
            continue
        LineaNotaCredito.objects.create(
            nota_credito=nota,
            linea_factura_origen=linea,
            producto=linea.producto,
            cantidad=cantidad_disponible,
            precio_unitario=linea.precio_unitario,
            precio_incluye_impuesto=linea.precio_incluye_impuesto,
            costo_unitario=linea.costo_unitario,
            descuento_porcentaje=linea.descuento_porcentaje,
            comentario=linea.comentario,
            impuesto=linea.impuesto,
        )

    nota.calcular_totales()
    nota.save(update_fields=['subtotal', 'impuesto', 'total', 'total_lempiras'])

    messages.success(request, "Nota de crédito creada como borrador a partir de la factura.")
    return redirect("editar_nota_credito", empresa_slug=empresa.slug, nota_id=nota.id)


@login_required
@require_POST
def anular_nota_credito(request, empresa_slug, nota_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    try:
        with transaction.atomic():
            bloquear_empresas_contables([empresa.pk])
            nota = get_object_or_404(NotaCredito.objects.select_for_update(), id=nota_id, empresa=empresa)
            if nota.estado == 'anulada':
                messages.info(request, "La nota de crédito ya estaba anulada.")
            else:
                if nota.estado == 'emitida':
                    _revertir_entrada_nota_credito(nota, usuario=request.user)
                    registrar_reversion_documento(
                        empresa=nota.empresa, documento_tipo='nota_credito', documento_id=nota.id,
                        evento_origen='emision', evento_reversion='anulacion', fecha=timezone.localdate(),
                        descripcion=f"Reversión de nota de crédito {nota.numero_nota or nota.id}",
                        referencia=nota.numero_nota or str(nota.id), origen_modulo='facturacion', creado_por=request.user,
                    )
                nota.estado = 'anulada'
                nota.save(update_fields=['estado'])
                nota.factura_origen.actualizar_estado_pago()
                messages.success(request, "Nota de crédito anulada correctamente.")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("ver_nota_credito", empresa_slug=empresa.slug, nota_id=nota_id)


# =====================================================
# COTIZACIONES
# =====================================================

def _preparar_cotizacion_form(form, empresa):
    configurar_campo_fecha(form.fields['fecha'])
    configurar_campo_fecha(form.fields['fecha_vencimiento'])
    form.fields['fecha_vencimiento'].required = False
    form.fields['cliente'].queryset = Cliente.objects.filter(empresa=empresa).order_by('nombre')
    form.fields['vendedor'].queryset = Usuario.objects.filter(Q(empresa=empresa) | Q(empresas_acceso=empresa)).distinct()
    form.fields['condiciones'].required = False
    form.fields['notas'].required = False
    form.fields['asunto'].required = False
    return form


def _preparar_lineas_cotizacion(formset, empresa):
    productos_qs = Producto.objects.filter(empresa=empresa, activo=True).select_related('impuesto_predeterminado')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True)
    for form in formset.forms:
        form.fields['producto'].queryset = productos_qs
        form.fields['producto'].required = False
        form.fields['descripcion_manual'].required = False
        form.fields['comentario'].required = False
        form.fields['descuento_porcentaje'].required = False
        form.fields['impuesto'].queryset = impuestos_qs
    return formset


def _contexto_cotizacion_form(empresa):
    productos_qs = (
        Producto.objects.filter(empresa=empresa, activo=True)
        .select_related("impuesto_predeterminado")
        .order_by("nombre")
    )
    impuestos_qs = TipoImpuesto.objects.filter(activo=True).order_by("nombre")
    clientes_qs = Cliente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
    productos_payload = [
        {
            "id": producto.id,
            "nombre": producto.nombre,
            "codigo": producto.codigo or "",
            "precio": float(producto.precio or Decimal("0.00")),
            "impuesto_id": producto.impuesto_predeterminado_id or "",
        }
        for producto in productos_qs
    ]
    impuestos_payload = [
        {
            "id": impuesto.id,
            "nombre": impuesto.nombre,
            "porcentaje": float(impuesto.porcentaje or Decimal("0.00")),
        }
        for impuesto in impuestos_qs
    ]
    clientes_payload = [
        {
            "id": cliente.id,
            "nombre": cliente.nombre,
            "rtn": cliente.rtn or "",
            "telefono": cliente.telefono or "",
            "correo": cliente.correo or "",
        }
        for cliente in clientes_qs
    ]
    return {
        "productos_payload": productos_payload,
        "impuestos_payload": impuestos_payload,
        "clientes_payload": clientes_payload,
        "precios_incluyen_impuesto": _precios_incluyen_impuesto(empresa),
    }


def _lineas_cotizacion_validas(formset):
    lineas = []
    for form in formset.forms:
        if form.cleaned_data.get('DELETE'):
            continue
        producto = form.cleaned_data.get('producto')
        descripcion = (form.cleaned_data.get('descripcion_manual') or '').strip()
        cantidad = form.cleaned_data.get('cantidad')
        precio = form.cleaned_data.get('precio_unitario')
        impuesto = form.cleaned_data.get('impuesto')
        if producto or descripcion or cantidad or precio or impuesto:
            lineas.append(form)
    return lineas


@login_required
def cotizaciones_dashboard(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizaciones = (
        Cotizacion.objects.filter(empresa=empresa)
        .select_related('cliente', 'vendedor')
        .prefetch_related('facturas_generadas')
        .order_by('-fecha', '-fecha_creacion')
    )
    resumen = cotizaciones.aggregate(total=Sum('total'), cantidad=Count('id'))
    pendientes = cotizaciones.filter(estado__in=['borrador', 'enviada']).count()
    aprobadas = cotizaciones.filter(estado='aprobada').count()
    convertidas = cotizaciones.filter(estado='convertida').count()
    return render(request, "facturacion/cotizaciones_dashboard.html", {
        "empresa": empresa,
        "cotizaciones": cotizaciones,
        "total_cotizado": resumen["total"] or Decimal("0.00"),
        "cantidad_cotizaciones": resumen["cantidad"] or 0,
        "pendientes": pendientes,
        "aprobadas": aprobadas,
        "convertidas": convertidas,
    })


@login_required
def crear_cotizacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)

    CotizacionForm = modelform_factory(
        Cotizacion,
        fields=['cliente', 'fecha', 'fecha_vencimiento', 'vendedor', 'moneda', 'tipo_cambio', 'asunto', 'condiciones', 'notas', 'estado'],
    )
    LineaFormSet = inlineformset_factory(
        Cotizacion,
        LineaCotizacion,
        fields=['producto', 'descripcion_manual', 'cantidad', 'precio_unitario', 'descuento_porcentaje', 'comentario', 'impuesto'],
        extra=5,
        can_delete=True,
    )

    if request.method == "POST":
        form = _preparar_cotizacion_form(CotizacionForm(request.POST), empresa)
        cotizacion_tmp = Cotizacion(empresa=empresa)
        formset = _preparar_lineas_cotizacion(LineaFormSet(request.POST, instance=cotizacion_tmp), empresa)
        if form.is_valid() and formset.is_valid():
            lineas_validas = _lineas_cotizacion_validas(formset)
            if not lineas_validas:
                messages.error(request, "Debe agregar al menos una linea valida a la cotizacion.")
            else:
                with transaction.atomic():
                    cotizacion = form.save(commit=False)
                    cotizacion.empresa = empresa
                    if not cotizacion.vendedor_id:
                        cotizacion.vendedor = request.user
                    cotizacion.save()
                    for linea_form in lineas_validas:
                        linea = linea_form.save(commit=False)
                        linea.cotizacion = cotizacion
                        linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        linea.save()
                    cotizacion.calcular_totales()
                    cotizacion.save(update_fields=['subtotal', 'impuesto', 'total', 'total_lempiras'])
                messages.success(request, "Cotizacion creada correctamente.")
                return redirect("ver_cotizacion", empresa_slug=empresa.slug, cotizacion_id=cotizacion.id)
    else:
        form = _preparar_cotizacion_form(CotizacionForm(initial={
            "fecha": timezone.localdate(),
            "estado": "borrador",
            "tipo_cambio": Decimal("1.0000"),
        }), empresa)
        formset = _preparar_lineas_cotizacion(LineaFormSet(), empresa)

    return render(request, "facturacion/cotizacion_form.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "modo_edicion": False,
        **_contexto_cotizacion_form(empresa),
    })


@login_required
def editar_cotizacion(request, empresa_slug, cotizacion_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizacion = get_object_or_404(Cotizacion, id=cotizacion_id, empresa=empresa)

    if cotizacion.estado == "convertida":
        messages.error(request, "Esta cotizacion ya fue convertida a factura y no puede editarse.")
        return redirect("ver_cotizacion", empresa_slug=empresa.slug, cotizacion_id=cotizacion.id)

    CotizacionForm = modelform_factory(
        Cotizacion,
        fields=['cliente', 'fecha', 'fecha_vencimiento', 'vendedor', 'moneda', 'tipo_cambio', 'asunto', 'condiciones', 'notas', 'estado'],
    )
    LineaFormSet = inlineformset_factory(
        Cotizacion,
        LineaCotizacion,
        fields=['producto', 'descripcion_manual', 'cantidad', 'precio_unitario', 'descuento_porcentaje', 'comentario', 'impuesto'],
        extra=2,
        can_delete=True,
    )

    if request.method == "POST":
        form = _preparar_cotizacion_form(CotizacionForm(request.POST, instance=cotizacion), empresa)
        formset = _preparar_lineas_cotizacion(LineaFormSet(request.POST, instance=cotizacion), empresa)
        if form.is_valid() and formset.is_valid():
            lineas_validas = _lineas_cotizacion_validas(formset)
            if not lineas_validas:
                messages.error(request, "Debe mantener al menos una linea valida.")
            else:
                with transaction.atomic():
                    cotizacion = form.save()
                    guardadas = formset.save(commit=False)
                    for borrada in formset.deleted_objects:
                        borrada.delete()
                    for linea in guardadas:
                        linea.cotizacion = cotizacion
                        if not linea.pk:
                            linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        linea.save()
                    cotizacion.calcular_totales()
                    cotizacion.save(update_fields=['subtotal', 'impuesto', 'total', 'total_lempiras', 'fecha_actualizacion'])
                messages.success(request, "Cotizacion actualizada correctamente.")
                return redirect("ver_cotizacion", empresa_slug=empresa.slug, cotizacion_id=cotizacion.id)
    else:
        form = _preparar_cotizacion_form(CotizacionForm(instance=cotizacion), empresa)
        formset = _preparar_lineas_cotizacion(LineaFormSet(instance=cotizacion), empresa)

    return render(request, "facturacion/cotizacion_form.html", {
        "empresa": empresa,
        "cotizacion": cotizacion,
        "form": form,
        "formset": formset,
        "modo_edicion": True,
        **_contexto_cotizacion_form(empresa),
    })


@login_required
def ver_cotizacion(request, empresa_slug, cotizacion_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizacion = get_object_or_404(
        Cotizacion.objects.select_related('cliente', 'vendedor').prefetch_related('lineas__producto', 'lineas__impuesto', 'facturas_generadas'),
        id=cotizacion_id,
        empresa=empresa,
    )
    return render(request, "facturacion/ver_cotizacion.html", {
        "empresa": empresa,
        "cotizacion": cotizacion,
        "factura_generada": cotizacion.factura_generada,
    })


@login_required
@require_POST
def aprobar_cotizacion(request, empresa_slug, cotizacion_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizacion = get_object_or_404(Cotizacion, id=cotizacion_id, empresa=empresa)
    if cotizacion.estado == "convertida":
        messages.info(request, "La cotizacion ya fue convertida a factura.")
    else:
        cotizacion.estado = "aprobada"
        cotizacion.save(update_fields=["estado", "fecha_actualizacion"])
        messages.success(request, "Cotizacion marcada como aprobada.")
    return redirect("ver_cotizacion", empresa_slug=empresa.slug, cotizacion_id=cotizacion.id)


@login_required
@require_POST
def convertir_cotizacion_factura(request, empresa_slug, cotizacion_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizacion = get_object_or_404(
        Cotizacion.objects.select_related('cliente', 'vendedor').prefetch_related('lineas__producto', 'lineas__impuesto'),
        id=cotizacion_id,
        empresa=empresa,
    )
    factura_existente = cotizacion.factura_generada
    if factura_existente:
        messages.info(request, "Esta cotizacion ya tiene una factura generada.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura_existente.id)
    if cotizacion.estado != "aprobada":
        messages.error(request, "Primero debes aprobar la cotizacion antes de convertirla en factura.")
        return redirect("ver_cotizacion", empresa_slug=empresa.slug, cotizacion_id=cotizacion.id)

    with transaction.atomic():
        estado_factura = "emitida" if _empresa_factura_solo_contado(empresa) else "borrador"
        factura = Factura.objects.create(
            empresa=empresa,
            cliente=cotizacion.cliente,
            vendedor=cotizacion.vendedor or request.user,
            moneda=cotizacion.moneda,
            tipo_cambio=cotizacion.tipo_cambio,
            fecha_emision=timezone.localdate(),
            fecha_vencimiento=cotizacion.fecha_vencimiento,
            estado=estado_factura,
            cotizacion_origen=cotizacion,
        )
        lineas_guardadas = []
        for linea in cotizacion.lineas.all():
            lineas_guardadas.append(LineaFactura.objects.create(
                factura=factura,
                producto=linea.producto,
                descripcion_manual=linea.descripcion_manual,
                cantidad=linea.cantidad,
                precio_unitario=linea.precio_unitario,
                precio_incluye_impuesto=linea.precio_incluye_impuesto,
                costo_unitario=linea.costo_unitario,
                comentario=linea.comentario,
                descuento_porcentaje=linea.descuento_porcentaje,
                impuesto=linea.impuesto,
            ))
        _actualizar_totales_factura(factura)
        if factura.estado == "emitida":
            _validar_stock_disponible_para_lineas(lineas_guardadas)
            _registrar_salida_factura(factura, usuario=request.user)
            registrar_asiento_factura_emitida(factura)
            _asegurar_pago_contado_factura(
                factura,
                request.user,
                referencia=f"Contado automatico cotizacion {cotizacion.numero}",
            )
        cotizacion.estado = "convertida"
        cotizacion.save(update_fields=["estado", "fecha_actualizacion"])

    if _empresa_factura_solo_contado(empresa):
        messages.success(request, f"Cotizacion {cotizacion.numero} convertida en factura emitida y pagada.")
    else:
        messages.success(request, f"Cotizacion {cotizacion.numero} convertida en factura borrador.")
    return redirect(f"{redirect('ver_factura', empresa_slug=empresa.slug, factura_id=factura.id).url}?nueva=1")


@login_required
def descargar_cotizacion_pdf(request, empresa_slug, cotizacion_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _exigir_empresa_cotizaciones(empresa)
    cotizacion = get_object_or_404(
        Cotizacion.objects.select_related('cliente', 'vendedor').prefetch_related('lineas__producto', 'lineas__impuesto'),
        id=cotizacion_id,
        empresa=empresa,
    )
    html_string = render_to_string("facturacion/cotizacion_pdf.html", {
        "empresa": empresa,
        "cotizacion": cotizacion,
        "configuracion_facturacion": ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)[0],
    })
    pdf_file = HTML(string=html_string, base_url=str(settings.BASE_DIR)).write_pdf()
    nombre_archivo = _nombre_archivo_pdf("Cotizacion", cotizacion.numero, cotizacion.cliente.nombre)
    response = HttpResponse(pdf_file, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    return response


# =====================================================
# CREAR FACTURA
# =====================================================

@login_required
def crear_factura(request, empresa_slug):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    campos_factura = [
        'cliente',
        'fecha_emision',
        'fecha_vencimiento',
        'vendedor',
        'tipo_cambio',
        'moneda',
        'estado',
        'orden_compra_exenta',
        'registro_exonerado',
        'registro_sag',
    ]
    if config_avanzada.permite_gestion_fiscal_historica:
        campos_factura.insert(6, 'numero_factura')

    FacturaForm = modelform_factory(
        Factura,
        fields=campos_factura
    )

    LineaFormSet = inlineformset_factory(
        Factura,
        LineaFactura,
        fields=[
            'producto',
            'descripcion_manual',
            'cantidad',
            'precio_unitario',
            'descuento_porcentaje',
            'comentario',
            'impuesto'
        ],
        extra=1,
        can_delete=True
    )

    productos_qs = Producto.objects.filter(empresa=empresa, activo=True).select_related('impuesto_predeterminado')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True)
    clientes_qs = Cliente.objects.filter(empresa=empresa)
    vendedores_qs = Usuario.objects.filter(Q(empresa=empresa) | Q(empresas_acceso=empresa)).distinct()

    def obtener_prefijo_manual(fecha_referencia=None, numero_actual=""):
        numero_actual = (numero_actual or "").strip()
        if numero_actual:
            return numero_actual[:-3], numero_actual[-3:]

        if not config_avanzada.permite_gestion_fiscal_historica:
            return "", ""

        fecha_referencia = fecha_referencia or timezone.localdate()
        factura_tmp = Factura(empresa=empresa, fecha_emision=fecha_referencia)
        cai = factura_tmp._obtener_queryset_cai_factura(
            fecha_referencia=factura_tmp._obtener_fecha_referencia_cai()
        ).first()
        if not cai:
            return "", ""
        prefijo = (
            f"{cai.establecimiento}-"
            f"{cai.punto_emision}-"
            f"{cai.tipo_documento}-"
            f"{str(cai.rango_inicial).zfill(8)[:5]}"
        )
        return prefijo, ""

    def preparar_post_factura(post_data):
        post_data = _forzar_factura_emitida_si_contado(post_data, empresa)
        if not config_avanzada.permite_gestion_fiscal_historica:
            return post_data

        fecha_referencia = _parsear_fecha_latam(post_data.get("fecha_emision")) or timezone.localdate()
        prefijo, _ = obtener_prefijo_manual(
            fecha_referencia=fecha_referencia,
            numero_actual=post_data.get("numero_factura"),
        )
        sufijo = (post_data.get("numero_factura_sufijo") or "").strip()
        if sufijo:
            post_data["numero_factura"] = f"{prefijo}{sufijo.zfill(3)}"
        else:
            post_data["numero_factura"] = ""
        return post_data

    def preparar_factura_form(form, numero_prefijo="", numero_sufijo=""):
        configurar_campo_fecha(form.fields['fecha_emision'])
        configurar_campo_fecha(form.fields['fecha_vencimiento'])
        form.fields['fecha_vencimiento'].required = False
        if 'tipo_cambio' in form.fields:
            form.fields['tipo_cambio'] = forms.DecimalField(
                max_digits=10,
                decimal_places=4,
                required=False,
                initial=form.initial.get('tipo_cambio', getattr(form.instance, 'tipo_cambio', Decimal("1.0000"))),
                widget=forms.NumberInput(attrs={
                    'step': '0.0001',
                    'min': '0.0001',
                    'placeholder': '1.0000',
                    'inputmode': 'decimal',
                }),
                label=form.fields['tipo_cambio'].label,
            )
        if 'estado' in form.fields:
            if _empresa_factura_solo_contado(empresa):
                form.fields['estado'].choices = [('emitida', 'Emitida')]
                form.fields['estado'].initial = 'emitida'
                form.initial['estado'] = 'emitida'
                form.fields['estado'].help_text = (
                    'Esta empresa factura al contado: las facturas se emiten automaticamente.'
                )
            else:
                form.fields['estado'].choices = [
                    ('borrador', 'Borrador'),
                    ('emitida', 'Emitida'),
                ]
        if 'numero_factura' in form.fields:
            form.fields['numero_factura'].required = False
            if config_avanzada.permite_gestion_fiscal_historica:
                form.fields['numero_factura'].widget = forms.HiddenInput()
                form.fields['numero_factura_sufijo'] = forms.RegexField(
                    regex=r'^\d{0,3}$',
                    required=False,
                    label='Ultimos 3 digitos',
                    error_messages={"invalid": "Ingresa solo los ultimos 3 digitos."},
                    widget=forms.TextInput(attrs={
                        "placeholder": "461",
                        "maxlength": "3",
                        "autocomplete": "off",
                        "inputmode": "numeric",
                    }),
                )
                if not form.is_bound:
                    form.initial['numero_factura_sufijo'] = numero_sufijo
            else:
                form.fields['numero_factura'].widget.attrs.update({
                    'placeholder': '000-000-00-00000000',
                    'autocomplete': 'off',
                })
                form.fields['numero_factura'].help_text = (
                    "Opcional. Si lo completas, el ERP validara que pertenezca al CAI activo para la fecha de esta factura."
                )
        return form

    if request.method == "POST":

        post_data = preparar_post_factura(request.POST)
        prefijo_manual, sufijo_manual = obtener_prefijo_manual(
            fecha_referencia=_parsear_fecha_latam(post_data.get("fecha_emision")),
            numero_actual=post_data.get("numero_factura"),
        )
        form = preparar_factura_form(
            FacturaForm(post_data),
            numero_prefijo=prefijo_manual,
            numero_sufijo=sufijo_manual,
        )
        form.fields['cliente'].queryset = clientes_qs
        form.fields['vendedor'].queryset = vendedores_qs

        factura_temp = Factura(empresa=empresa)
        formset = LineaFormSet(request.POST, instance=factura_temp)

        for f in formset.forms:
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs
            f.fields['descripcion_manual'].required = False
            f.fields['descripcion_manual'].widget = forms.HiddenInput()

        lineas_validas = []

        for f in formset.forms:
            prefix = f.prefix

            producto_raw = (request.POST.get(f"{prefix}-producto") or "").strip()
            descripcion_manual_raw = (request.POST.get(f"{prefix}-descripcion_manual") or "").strip()
            cantidad_raw = (request.POST.get(f"{prefix}-cantidad") or "").strip()
            precio_raw = (request.POST.get(f"{prefix}-precio_unitario") or "").strip()
            descuento_raw = (request.POST.get(f"{prefix}-descuento_porcentaje") or "").strip()
            comentario_raw = (request.POST.get(f"{prefix}-comentario") or "").strip()
            impuesto_raw = (request.POST.get(f"{prefix}-impuesto") or "").strip()
            delete_raw = request.POST.get(f"{prefix}-DELETE")

            fila_vacia = (
                not producto_raw and
                not descripcion_manual_raw and
                not cantidad_raw and
                not precio_raw and
                not descuento_raw and
                not comentario_raw and
                not impuesto_raw
            )

            if delete_raw:
                continue

            if fila_vacia:
                continue

            if not f.is_valid():
                continue
            else:
                lineas_validas.append(f)

        if form.is_valid() and lineas_validas:

            try:
                with transaction.atomic():
                    estado_emitida = form.cleaned_data.get('estado') == 'emitida'
                    factura = form.save(commit=False)
                    factura.empresa = empresa
                    factura.save()
                    formset.instance = factura

                    lineas_guardadas = []
                    for f in lineas_validas:
                        linea = f.save(commit=False)
                        linea.factura = factura
                        linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        linea.save()
                        lineas_guardadas.append(linea)

                    if estado_emitida:
                        _validar_stock_disponible_para_lineas(lineas_guardadas)

                    _actualizar_totales_factura(factura)

                    if estado_emitida:
                        _registrar_salida_factura(factura, usuario=request.user)
                        registrar_asiento_factura_emitida(factura)
                        _asegurar_pago_contado_factura(factura, request.user)

                messages.success(request, "Factura guardada correctamente.")
                return redirect(f"{redirect('ver_factura', empresa_slug=empresa.slug, factura_id=factura.id).url}?nueva=1")
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
            except ValueError as exc:
                messages.error(request, str(exc))
        elif form.is_valid():
            messages.error(request, "Debe agregar al menos una línea de producto válida.")

    else:
        prefijo_manual, sufijo_manual = obtener_prefijo_manual()
        form = preparar_factura_form(
            FacturaForm(),
            numero_prefijo=prefijo_manual,
            numero_sufijo=sufijo_manual,
        )
        form.fields['cliente'].queryset = clientes_qs
        form.fields['vendedor'].queryset = vendedores_qs

        formset = LineaFormSet()

        for f in formset:
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs
            f.fields['descripcion_manual'].required = False
            f.fields['descripcion_manual'].widget = forms.HiddenInput()

    return render(request, "facturacion/crear_factura_premium.html", {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "clientes_sugeridos": clientes_qs.order_by('nombre').values_list('nombre', flat=True).distinct(),
        "clientes_preview": list(
            clientes_qs.order_by('nombre').values(
                'id',
                'nombre',
                'rtn',
                'direccion',
            )
        ),
        "permite_gestion_fiscal_historica": config_avanzada.permite_gestion_fiscal_historica,
        "numero_factura_prefijo_manual": prefijo_manual,
        "prefijo_factura_manual_url": reverse("prefijo_factura_manual", args=[empresa.slug]),
        "precios_incluyen_impuesto": _precios_incluyen_impuesto(empresa),
    })

# =====================================================
# EDITAR FACTURA
# =====================================================

def _guardar_correccion_numero_factura(request, empresa, factura, form):
    """Original correction keeps payment/totals/receipt and audit models intact."""
    with transaction.atomic():
        factura_bloqueada = Factura.objects.select_for_update().get(
            id=factura.id,
            empresa=empresa,
        )
        numero_anterior = (factura_bloqueada.numero_factura or "").strip()
        numero_nuevo = form.cleaned_data["numero_factura"]

        if numero_nuevo == numero_anterior:
            form.add_error("numero_factura", "El nuevo numero es igual al numero actual.")
        else:
            cai_anterior = factura_bloqueada.cai_numero_historico
            factura_bloqueada.numero_factura = numero_nuevo
            factura_bloqueada.save(update_fields=[
                "numero_factura",
                "cai",
                "cai_numero",
                "cai_establecimiento",
                "cai_punto_emision",
                "cai_tipo_documento",
                "cai_rango_inicial",
                "cai_rango_final",
                "cai_fecha_limite",
            ])

            AsientoContable.objects.filter(
                empresa=empresa,
                documento_tipo="factura",
                documento_id=factura_bloqueada.id,
                evento="emision",
            ).update(
                referencia=numero_nuevo,
                descripcion=f"Emision factura {numero_nuevo}",
            )
            MovimientoInventario.objects.filter(
                empresa=empresa,
                factura=factura_bloqueada,
            ).update(referencia=numero_nuevo)

            CorreccionNumeroFactura.objects.create(
                empresa=empresa,
                factura=factura_bloqueada,
                numero_anterior=numero_anterior,
                numero_nuevo=numero_nuevo,
                cai_anterior=cai_anterior,
                cai_nuevo=factura_bloqueada.cai_numero_historico,
                motivo=form.cleaned_data["motivo"],
                realizado_por=request.user,
            )

            return factura_bloqueada, numero_anterior, numero_nuevo
        return None


@login_required
def corregir_numero_factura(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_editar_facturas")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)

    if not config_avanzada.permite_gestion_fiscal_historica:
        messages.error(request, "La correccion fiscal historica no esta habilitada para esta empresa.")
        return _redirect_factura(request, empresa, factura.id)

    if factura.estado != "emitida":
        messages.info(request, "Los borradores se corrigen desde la edicion normal de la factura.")
        return _redirect_factura(request, empresa, factura.id, destino="editar_factura")

    form = CorreccionNumeroFacturaForm(
        request.POST or None,
        initial={"numero_factura": factura.numero_factura},
    )

    if request.method == "POST" and form.is_valid():
        try:
            factura_corregida = _guardar_correccion_numero_factura(request, empresa, factura, form)
            if factura_corregida is not None:
                factura_corregida, numero_anterior, numero_nuevo = factura_corregida
                messages.success(
                    request,
                    f"Numero fiscal corregido de {numero_anterior} a {numero_nuevo}. "
                    "Los pagos, totales y recibos no fueron modificados.",
                )
                return _redirect_factura(request, empresa, factura_corregida.id)
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for error in exc.message_dict.get("numero_factura", []):
                    form.add_error("numero_factura", error)
                for campo, errores in exc.message_dict.items():
                    if campo != "numero_factura":
                        for error in errores:
                            form.add_error(None, error)
            else:
                form.add_error("numero_factura", str(exc))
        except ValueError as exc:
            form.add_error("numero_factura", str(exc))

    contexto = {
        "empresa": empresa,
        "factura": factura,
        "form": form,
    }
    template_name = "facturacion/corregir_numero_factura.html"
    if _factura_modo_app(request):
        contexto.update(_contexto_factura_app(request, empresa, factura, config_avanzada))
        contexto["correcciones_numero"] = factura.correcciones_numero.select_related("realizado_por")[:10]
        template_name = "facturacion/mobile_invoice_fiscal.html"
    return _render_factura(request, template_name, contexto)


def _procesar_edicion_factura(request, empresa, factura, *, data=None, config_avanzada=None):
    """Shared original form/formset and transactional edit; no rendering or transport."""
    gasto_adicional_origen = getattr(factura, "gasto_adicional_origen", None)
    anterior = _estado_auditoria_factura(factura)
    fecha_original = factura.fecha_emision
    config_avanzada = config_avanzada or ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    error_guardado = None
    campos_factura = [
        'cliente',
        'fecha_emision',
        'fecha_vencimiento',
        'vendedor',
        'tipo_cambio',
        'moneda',
        'estado',
        'orden_compra_exenta',
        'registro_exonerado',
        'registro_sag',
    ]
    if config_avanzada.permite_gestion_fiscal_historica:
        campos_factura.insert(6, 'numero_factura')

    FacturaForm = modelform_factory(Factura, fields=campos_factura)

    LineaFormSet = inlineformset_factory(
        Factura,
        LineaFactura,
        fields=[
            'producto',
            'descripcion_manual',
            'cantidad',
            'precio_unitario',
            'descuento_porcentaje',
            'comentario',
            'impuesto'
        ],
        extra=0,
        can_delete=True
    )

    productos_qs = Producto.objects.filter(empresa=empresa, activo=True).select_related('impuesto_predeterminado')
    if gasto_adicional_origen:
        from clinica.catalogo_gastos_adicionales import productos_gastos_adicionales

        # La revisión conserva las referencias compartidas que ya llegaron
        # desde el GA, sin abrir el catálogo externo en Facturación.
        productos_originales_ga = productos_gastos_adicionales(
            empresa, solo_disponibles=False,
        ).filter(pk__in=gasto_adicional_origen.lineas.values_list("producto_id", flat=True))
        productos_qs = Producto.objects.filter(
            (
                Q(empresa=empresa)
                & (Q(activo=True) | Q(pk__in=factura.lineas.values_list("producto_id", flat=True)))
            )
            | Q(pk__in=productos_originales_ga.values_list("pk", flat=True))
        ).select_related('impuesto_predeterminado')
    impuestos_qs = TipoImpuesto.objects.filter(activo=True)
    clientes_qs = Cliente.objects.filter(empresa=empresa)
    vendedores_qs = Usuario.objects.filter(Q(empresa=empresa) | Q(empresas_acceso=empresa)).distinct()

    def obtener_prefijo_manual(fecha_referencia=None, numero_actual=""):
        numero_actual = (numero_actual or "").strip()
        if numero_actual:
            return numero_actual[:-3], numero_actual[-3:]

        if not config_avanzada.permite_gestion_fiscal_historica:
            return "", ""

        fecha_referencia = fecha_referencia or factura.fecha_emision or timezone.localdate()
        factura_tmp = Factura(empresa=empresa, fecha_emision=fecha_referencia)
        cai = factura_tmp._obtener_queryset_cai_factura(
            fecha_referencia=factura_tmp._obtener_fecha_referencia_cai()
        ).first()
        if not cai:
            return "", ""
        prefijo = (
            f"{cai.establecimiento}-"
            f"{cai.punto_emision}-"
            f"{cai.tipo_documento}-"
            f"{str(cai.rango_inicial).zfill(8)[:5]}"
        )
        return prefijo, ""

    def preparar_post_factura(post_data):
        # Los GA llegan como borradores y requieren selección expresa de Emitida.
        # El resto de facturas conserva el comportamiento de contado existente.
        post_data = post_data.copy() if gasto_adicional_origen else _forzar_factura_emitida_si_contado(post_data, empresa)
        if not config_avanzada.permite_gestion_fiscal_historica:
            return post_data

        fecha_referencia = _parsear_fecha_latam(post_data.get("fecha_emision")) or factura.fecha_emision or timezone.localdate()
        prefijo, _ = obtener_prefijo_manual(
            fecha_referencia=fecha_referencia,
            numero_actual=post_data.get("numero_factura"),
        )
        sufijo = (post_data.get("numero_factura_sufijo") or "").strip()
        if sufijo:
            post_data["numero_factura"] = f"{prefijo}{sufijo.zfill(3)}"
        else:
            post_data["numero_factura"] = ""
        return post_data

    def preparar_factura_form(form, numero_prefijo="", numero_sufijo=""):
        configurar_campo_fecha(form.fields['fecha_emision'])
        form.fields['fecha_emision'].disabled = not request.user.tiene_permiso_erp('puede_cambiar_fecha_factura', empresa)
        configurar_campo_fecha(form.fields['fecha_vencimiento'])
        form.fields['fecha_vencimiento'].required = False
        if 'tipo_cambio' in form.fields:
            form.fields['tipo_cambio'] = forms.DecimalField(
                max_digits=10,
                decimal_places=4,
                required=False,
                initial=form.initial.get('tipo_cambio', getattr(form.instance, 'tipo_cambio', Decimal("1.0000"))),
                widget=forms.NumberInput(attrs={
                    'step': '0.0001',
                    'min': '0.0001',
                    'placeholder': '1.0000',
                    'inputmode': 'decimal',
                }),
                label=form.fields['tipo_cambio'].label,
            )
        if 'estado' in form.fields:
            if factura.estado == 'emitida':
                form.fields['estado'].disabled = True
            if _empresa_factura_solo_contado(empresa) and not gasto_adicional_origen:
                form.fields['estado'].choices = [('emitida', 'Emitida')]
                form.fields['estado'].initial = 'emitida'
                form.initial['estado'] = 'emitida'
                form.fields['estado'].help_text = (
                    'Esta empresa factura al contado: las facturas se emiten automaticamente.'
                )
            else:
                form.fields['estado'].choices = [
                    ('borrador', 'Borrador'),
                    ('emitida', 'Emitida'),
                ]
        if 'numero_factura' in form.fields:
            form.fields['numero_factura'].required = False
            if config_avanzada.permite_gestion_fiscal_historica:
                form.fields['numero_factura'].widget = forms.HiddenInput()
                form.fields['numero_factura_sufijo'] = forms.RegexField(
                    regex=r'^\d{0,3}$',
                    required=False,
                    label='Ultimos 3 digitos',
                    error_messages={"invalid": "Ingresa solo los ultimos 3 digitos."},
                    widget=forms.TextInput(attrs={
                        "placeholder": "461",
                        "maxlength": "3",
                        "autocomplete": "off",
                        "inputmode": "numeric",
                    }),
                )
                if not form.is_bound:
                    form.initial['numero_factura_sufijo'] = numero_sufijo
            else:
                form.fields['numero_factura'].widget.attrs.update({
                    'placeholder': '000-000-00-00000000',
                    'autocomplete': 'off',
                })
                form.fields['numero_factura'].help_text = (
                    "Opcional. Si lo completas, el ERP validara que pertenezca al CAI activo para la fecha de esta factura."
                )
        if empresa.slug != "iss":
            form.fields['motivo_auditoria'] = forms.CharField(
                required=True,
                min_length=8,
                max_length=500,
                label='Motivo de la modificacion',
                help_text='Explica brevemente por que se modifica esta factura. Quedara en la bitacora permanente.',
                widget=forms.Textarea(attrs={
                    'rows': 2,
                    'placeholder': 'Ejemplo: Correccion solicitada por el cliente.',
                }),
            )
        return form

    if data is not None:
        estado_original = factura.estado
        # El formset modifica sus instancias durante is_valid(); conservar una
        # lectura independiente para comparar cantidades y costos originales.
        lineas_originales = list(factura.lineas.select_related('producto').order_by('pk'))
        if not request.user.tiene_permiso_erp("puede_cambiar_fecha_factura", empresa):
            fecha_solicitada = data.get("fecha_emision")
            if fecha_solicitada and _parsear_fecha_latam(fecha_solicitada) != fecha_original:
                raise PermissionDenied("No tiene permiso para cambiar la fecha de factura.")

        post_data = preparar_post_factura(data)
        prefijo_manual, sufijo_manual = obtener_prefijo_manual(
            fecha_referencia=_parsear_fecha_latam(post_data.get("fecha_emision")) or factura.fecha_emision,
            numero_actual=post_data.get("numero_factura"),
        )
        form = preparar_factura_form(
            FacturaForm(post_data, instance=factura),
            numero_prefijo=prefijo_manual,
            numero_sufijo=sufijo_manual,
        )
        form.fields['cliente'].queryset = clientes_qs
        form.fields['vendedor'].queryset = vendedores_qs

        formset = LineaFormSet(data, instance=factura)

        for f in formset.forms:
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs
            f.fields['descripcion_manual'].required = False
            f.fields['descripcion_manual'].widget = forms.HiddenInput()

        if form.is_valid() and formset.is_valid():

            try:
                with transaction.atomic():
                    plan_edicion = (
                        preparar_lineas_factura_emitida(factura, lineas_originales, formset)
                        if estado_original == 'emitida' else None
                    )
                    if gasto_adicional_origen and form.cleaned_data['estado'] == 'emitida':
                        lineas_conservadas = {
                            linea.pk: linea
                            for linea in factura.lineas.select_related('producto').all()
                        }
                        lineas_nuevas = []
                        for f in formset.forms:
                            if not f.cleaned_data:
                                continue
                            if f.cleaned_data.get('DELETE', False):
                                lineas_conservadas.pop(f.instance.pk, None)
                            elif f.instance.pk:
                                lineas_conservadas[f.instance.pk] = f.instance
                            else:
                                lineas_nuevas.append(f.instance)
                        _validar_inventario_local_gasto_adicional(
                            factura,
                            list(lineas_conservadas.values()) + lineas_nuevas,
                        )
                    factura = form.save()
                    editar_factura_emitida = estado_original == 'emitida' and factura.estado == 'emitida'

                    lineas_actualizadas = plan_edicion.guardar if editar_factura_emitida else formset.save(commit=False)
                    productos_originales = {linea.pk: linea.producto_id for linea in lineas_originales}
                    for linea in (plan_edicion.eliminar if editar_factura_emitida else formset.deleted_objects):
                        linea.delete()
                    for linea in lineas_actualizadas:
                        if not linea.pk:
                            linea.precio_incluye_impuesto = _precios_incluyen_impuesto(empresa)
                        elif productos_originales.get(linea.pk) != linea.producto_id:
                            # El costo congelado pertenece al producto anterior.
                            # Los productos inventariados se valoran por su delta.
                            linea.costo_contable_total = None
                            linea.costo_unitario = (linea.producto.costo_promedio or Decimal("0")) if linea.producto_id else Decimal("0")
                        linea.save()
                    if not editar_factura_emitida:
                        formset.save_m2m()

                    if estado_original != 'emitida' and factura.estado == 'emitida':
                        _validar_stock_disponible_para_lineas(
                            factura.lineas.select_related('producto').all()
                        )

                    _actualizar_totales_factura(factura)

                    if editar_factura_emitida:
                        total_pagado_actual = Decimal(factura.total_pagado or 0).quantize(Decimal("0.01"))
                        total_documento_actual = Decimal(factura.total_documento_ajustado or 0).quantize(Decimal("0.01"))
                        if total_pagado_actual > total_documento_actual:
                            raise ValidationError(
                                "El nuevo total de la factura no puede ser menor que los pagos ya registrados. "
                                "Primero ajusta el pago o conserva el total cobrado."
                            )
                        ajustar_inventario_factura_editada(
                            factura, lineas_originales, usuario=request.user, plan=plan_edicion.inventario,
                        )
                        AsientoContable.objects.filter(
                            empresa=factura.empresa,
                            documento_tipo="factura",
                            documento_id=factura.id,
                            evento="emision",
                        ).delete()
                        # Al eliminar la última línea no quedan importes ni
                        # costo de venta para generar una partida contable.
                        if factura.lineas.exists():
                            registrar_asiento_factura_emitida(factura)
                        _recalcular_y_recontabilizar_pagos_factura(factura)
                    elif estado_original != 'emitida' and factura.estado == 'emitida':
                        _registrar_salida_factura(factura, usuario=request.user)
                        registrar_asiento_factura_emitida(factura)
                        _asegurar_pago_contado_factura(factura, request.user)
                    elif estado_original == 'emitida' and factura.estado == 'anulada':
                        _revertir_salida_factura(factura, usuario=request.user)
                        registrar_reversion_documento(
                            empresa=factura.empresa,
                            documento_tipo='factura',
                            documento_id=factura.id,
                            evento_origen='emision',
                            evento_reversion='anulacion',
                            fecha=timezone.now().date(),
                            descripcion=f"Reversion factura {factura.numero_factura or factura.id}",
                            referencia=factura.numero_factura or str(factura.id),
                            origen_modulo='facturacion',
                            creado_por=factura.vendedor,
                        )

                    _auditar_cambio_factura(
                        request, factura, anterior, "editar",
                        "Factura modificada desde el formulario de edicion."
                        if empresa.slug == "iss" else form.cleaned_data['motivo_auditoria'],
                    )

                if empresa.slug == "iss":
                    request.session[f"factura_editada_pdf_{empresa.pk}"] = factura.pk
                return {"saved": True, "factura": factura, "form": form, "formset": formset}
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for campo, errores in exc.message_dict.items():
                        destino = campo if campo in form.fields else None
                        for error in errores:
                            form.add_error(destino, error)
                else:
                    form.add_error(None, str(exc))
            except ValueError as exc:
                error_guardado = str(exc)

    else:
        prefijo_manual, sufijo_manual = obtener_prefijo_manual(numero_actual=factura.numero_factura)
        form = preparar_factura_form(
            FacturaForm(instance=factura),
            numero_prefijo=prefijo_manual,
            numero_sufijo=sufijo_manual,
        )
        form.fields['cliente'].queryset = clientes_qs
        form.fields['vendedor'].queryset = vendedores_qs

        formset = LineaFormSet(instance=factura)

        for f in formset:
            f.fields['producto'].queryset = productos_qs
            f.fields['impuesto'].queryset = impuestos_qs
            f.fields['descripcion_manual'].required = False
            f.fields['descripcion_manual'].widget = forms.HiddenInput()

    return {"saved": False, "factura": factura, "form": form, "formset": formset,
        "productos_qs": productos_qs, "impuestos_qs": impuestos_qs, "clientes_qs": clientes_qs,
        "prefijo_manual": prefijo_manual, "error_guardado": error_guardado}


@login_required
@transaction.atomic
def editar_factura(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_editar_facturas")
    factura = get_object_or_404(Factura.objects.select_for_update(), id=factura_id, empresa=empresa)
    gasto_adicional_origen = getattr(factura, "gasto_adicional_origen", None)
    anterior = _estado_auditoria_factura(factura)
    fecha_original = factura.fecha_emision
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)

    if _factura_bloqueada_para_edicion(factura, request.user):
        messages.error(
            request,
            f"No se puede editar esta factura emitida. {factura.motivo_bloqueo_edicion}"
        )
        return _redirect_factura(request, empresa, factura.id)

    resultado = _procesar_edicion_factura(request, empresa, factura,
        data=request.POST if request.method == "POST" else None, config_avanzada=config_avanzada)
    if resultado["saved"]:
        messages.success(request, "Factura actualizada correctamente.")
        if _factura_modo_app(request):
            return _redirect_factura(request, empresa, factura.id)
        return redirect("facturas_dashboard", empresa_slug=empresa.slug)
    if resultado["error_guardado"]:
        messages.error(request, resultado["error_guardado"])
    form, formset = resultado["form"], resultado["formset"]
    productos_qs, impuestos_qs, clientes_qs = (resultado[key] for key in ("productos_qs", "impuestos_qs", "clientes_qs"))
    prefijo_manual = resultado["prefijo_manual"]

    contexto = {
        "empresa": empresa,
        "form": form,
        "formset": formset,
        "productos": productos_qs,
        "impuestos": impuestos_qs,
        "clientes_sugeridos": clientes_qs.order_by('nombre').values_list('nombre', flat=True).distinct(),
        "clientes_preview": list(
            clientes_qs.order_by('nombre').values(
                'id',
                'nombre',
                'rtn',
                'direccion',
            )
        ),
        "modo_edicion": True,
        "factura": factura,
        "permite_gestion_fiscal_historica": config_avanzada.permite_gestion_fiscal_historica,
        "numero_factura_prefijo_manual": prefijo_manual,
        "prefijo_factura_manual_url": reverse("prefijo_factura_manual", args=[empresa.slug]),
        "precios_incluyen_impuesto": _precios_incluyen_impuesto(empresa),
    }
    template_name = "facturacion/crear_factura_premium.html"
    if _factura_modo_app(request):
        _adaptar_fechas_factura_app(form)
        contexto.update(_contexto_factura_app(request, empresa, factura, config_avanzada))
        contexto["mobile_invoice_products"] = [
            {
                "id": producto.pk,
                "nombre": producto.nombre,
                "codigo": producto.codigo or "",
                "precio": str(producto.precio),
                "impuesto_id": producto.impuesto_predeterminado_id,
                "price_includes_tax": contexto["precios_incluyen_impuesto"],
            }
            for producto in productos_qs
        ]
        contexto["mobile_invoice_taxes"] = [
            {"id": impuesto.pk, "porcentaje": str(impuesto.porcentaje)}
            for impuesto in impuestos_qs
        ]
        contexto["mobile_invoice_lines_tax_mode"] = [
            {"id": linea.pk, "price_includes_tax": linea.precio_incluye_impuesto}
            for linea in factura.lineas.all()
        ]
        empty_line_form = formset.empty_form
        empty_line_form.fields["producto"].queryset = productos_qs
        empty_line_form.fields["impuesto"].queryset = impuestos_qs
        empty_line_form.fields["descripcion_manual"].required = False
        empty_line_form.fields["descripcion_manual"].widget = forms.HiddenInput()
        contexto["mobile_empty_line_form"] = empty_line_form
        template_name = "facturacion/mobile_invoice_edit.html"
    return _render_factura(request, template_name, contexto)

# =====================================================
# REGISTRAR PAGO
# =====================================================

def _procesar_registro_pago(request, empresa, factura, cuentas_financieras, *, data, modo_app=False, modo_catalogo_rumi=False):
    """Shared original payment parser and saves; returns data, never HTML."""
    from .mobile_payments import presentar_mensaje_cobro_app
    from contabilidad.moneda import validar_moneda_tipo_cambio
    simbolo_moneda = "$" if factura.moneda == "USD" else "L."
    monto = data.get("monto", "").strip()
    metodo = data.get("metodo")
    referencia = data.get("referencia", "").strip()
    fecha_pago = data.get("fecha")
    cuenta_financiera_id = data.get("cuenta_financiera")
    if (modo_app or modo_catalogo_rumi) and cuenta_financiera_id == "":
        cuenta_financiera_id = None
    retencion_isr_raw = data.get("retencion_isr", "").strip()
    retencion_isv_raw = data.get("retencion_isv", "").strip()
    separar_isv = data.get("separar_isv") == "on"
    comision_retenida_cliente = data.get("comision_retenida_cliente") in ("on", "1", "true")
    cuenta_financiera_impuesto_id = data.get("cuenta_financiera_impuesto")
    error = None
    usa_pago_mixto = any(
        nombre in data
        for nombre in ("monto_efectivo", "monto_tarjeta", "monto_transferencia")
    )

    def _parsear_decimal(valor, etiqueta):
        if not valor:
            return Decimal('0.00')
        try:
            return Decimal(valor)
        except InvalidOperation as exc:
            raise ValidationError(f"El valor de {etiqueta} no es valido.") from exc

    try:
        _moneda, tasa_cobro = validar_moneda_tipo_cambio(
            factura.moneda, data.get("tipo_cambio") or factura.tipo_cambio
        )
    except ValidationError as exc:
        return {"saved": False, "error": "; ".join(exc.messages)}

    if usa_pago_mixto:
        try:
            fecha_convertida = datetime.strptime(fecha_pago, "%Y-%m-%d").date() if fecha_pago else timezone.now().date()
        except ValueError:
            fecha_convertida = timezone.now().date()
            error = "Ingrese una fecha valida."

        pagos_solicitados = [
            ("efectivo", "Efectivo", data.get("monto_efectivo", "").strip(), data.get("cuenta_efectivo"), data.get("referencia_efectivo", "").strip()),
            ("tarjeta", "Tarjeta", data.get("monto_tarjeta", "").strip(), data.get("cuenta_tarjeta"), data.get("referencia_tarjeta", "").strip()),
            ("transferencia", "Transferencia", data.get("monto_transferencia", "").strip(), data.get("cuenta_transferencia"), data.get("referencia_transferencia", "").strip()),
        ]
        pagos_validos = []
        total_pago = Decimal('0.00')
        retencion_isr = Decimal('0.00')
        retencion_isv = Decimal('0.00')

        if not error:
            try:
                retencion_isr = _parsear_decimal(retencion_isr_raw, "retencion ISR")
                retencion_isv = _parsear_decimal(retencion_isv_raw, "retencion ISV")
            except ValidationError as exc:
                error = "; ".join(exc.messages)

        if not error:
            for metodo_mixto, etiqueta, monto_raw, cuenta_id, referencia_mixta in pagos_solicitados:
                if not monto_raw:
                    continue
                try:
                    monto_decimal = Decimal(monto_raw)
                except InvalidOperation:
                    error = f"El monto de {etiqueta} no es valido."
                    break
                if monto_decimal <= 0:
                    error = f"El monto de {etiqueta} debe ser mayor que cero."
                    break
                if (modo_app or modo_catalogo_rumi) and cuenta_id == "":
                    cuenta_id = None
                cuenta_mixta = cuentas_financieras.filter(id=cuenta_id).first() or _cuenta_financiera_por_defecto(cuentas_financieras, metodo_mixto)
                if not cuenta_mixta:
                    error = f"Selecciona la cuenta financiera para {etiqueta}."
                    break
                total_pago += monto_decimal
                pagos_validos.append((metodo_mixto, monto_decimal, referencia_mixta, cuenta_mixta))

        if not error:
            if not pagos_validos and retencion_isr <= 0 and retencion_isv <= 0:
                error = "Ingresa al menos un monto o una retencion para registrar el pago."
            elif not pagos_validos:
                error = "Con pagos mixtos debes registrar al menos un cobro recibido. Si solo deseas aplicar retenciones, usa monto 0.00 en el flujo simple."
            elif retencion_isr < 0 or retencion_isv < 0:
                error = "Las retenciones no pueden ser negativas."
            elif total_pago + retencion_isr + retencion_isv > factura.saldo_pendiente:
                error = "La suma aplicada no puede ser mayor que el saldo pendiente."
            else:
                recibos = []
                try:
                    proveedor_comision, porcentaje_comision, monto_comision = _datos_comision_pago(
                        data, empresa, total_pago + retencion_isr + retencion_isv, factura=factura
                    )
                    total_aplicado = total_pago + retencion_isr + retencion_isv + (monto_comision if comision_retenida_cliente else Decimal('0.00'))
                    if total_aplicado > factura.saldo_pendiente:
                        raise ValidationError('El cobro y la comisión compensada no pueden superar el saldo pendiente.')
                    with transaction.atomic():
                        cuenta_financiera_impuesto = cuentas_financieras.filter(id=cuenta_financiera_impuesto_id).first() if cuenta_financiera_impuesto_id else None
                        for indice, (metodo_mixto, monto_decimal, referencia_mixta, cuenta_mixta) in enumerate(pagos_validos, start=1):
                            pago = PagoFactura.objects.create(
                                factura=factura,
                                tipo_cambio=tasa_cobro,
                                monto=monto_decimal,
                                retencion_isr=retencion_isr if indice == 1 else Decimal('0.00'),
                                retencion_isv=retencion_isv if indice == 1 else Decimal('0.00'),
                                proveedor_comision=proveedor_comision if indice == 1 else None,
                                porcentaje_comision=porcentaje_comision if indice == 1 else Decimal('0.00'),
                                monto_comision=monto_comision if indice == 1 else Decimal('0.00'),
                                comision_retenida_cliente=comision_retenida_cliente if indice == 1 else False,
                                separar_isv=separar_isv,
                                cuenta_financiera_impuesto=cuenta_financiera_impuesto,
                                metodo=metodo_mixto,
                                referencia=referencia_mixta,
                                cuenta_financiera=cuenta_mixta,
                                cajero=request.user,
                                fecha=fecha_convertida
                            )
                            registrar_asiento_pago_cliente(pago)
                            if hasattr(pago, 'recibo'):
                                recibos.append(pago.recibo.numero_recibo)
                    return {"saved": True, "message": presentar_mensaje_cobro_app(factura, f"Pago mixto registrado correctamente. Cobro recibido: {simbolo_moneda} {total_pago:.2f}. Aplicado total: {simbolo_moneda} {total_aplicado:.2f}. Recibos: {', '.join(recibos) or 'sin numero'}.", modo_app),
                        "modal_message": f"Cobro recibido: {simbolo_moneda} {total_pago:.2f}. Aplicado total: {simbolo_moneda} {total_aplicado:.2f}."}
                except ValidationError as exc:
                    error = "; ".join(exc.messages)
                except Exception as exc:
                    logger.exception("Error registrando pago mixto en factura %s", factura.id)
                    error = f"No se pudo completar el cobro: {exc}"

        return {"saved": False, "error": error}

    try:
        monto_decimal = _parsear_decimal(monto, "monto recibido")
        retencion_isr = _parsear_decimal(retencion_isr_raw, "retencion ISR")
        retencion_isv = _parsear_decimal(retencion_isv_raw, "retencion ISV")
        proveedor_comision, porcentaje_comision, monto_comision = _datos_comision_pago(
            data, empresa, monto_decimal + retencion_isr + retencion_isv, factura=factura
        )

        total_aplicado = monto_decimal + retencion_isr + retencion_isv + (monto_comision if comision_retenida_cliente else Decimal('0.00'))
        if monto_decimal < 0:
            error = "El monto recibido no puede ser negativo."
        elif retencion_isr < 0 or retencion_isv < 0:
            error = "Las retenciones no pueden ser negativas."
        elif total_aplicado <= 0:
            error = "Debes registrar un monto o una retencion mayor que cero."
        elif total_aplicado > factura.saldo_pendiente:
            error = "El pago aplicado no puede ser mayor que el saldo pendiente."
        else:
            cuenta_financiera = cuentas_financieras.filter(id=cuenta_financiera_id).first() or _cuenta_financiera_por_defecto(cuentas_financieras, metodo)
            cuenta_financiera_impuesto = cuentas_financieras.filter(id=cuenta_financiera_impuesto_id).first() if cuenta_financiera_impuesto_id else None
            pago_borrador = PagoFactura(
                factura=factura,
                tipo_cambio=tasa_cobro,
                monto=monto_decimal,
                retencion_isr=retencion_isr,
                retencion_isv=retencion_isv,
                proveedor_comision=proveedor_comision,
                porcentaje_comision=porcentaje_comision,
                monto_comision=monto_comision,
                comision_retenida_cliente=comision_retenida_cliente,
                separar_isv=separar_isv,
                cuenta_financiera=cuenta_financiera,
                cuenta_financiera_impuesto=cuenta_financiera_impuesto,
                metodo=metodo,
                referencia=referencia,
                cajero=request.user,
            )
            pago_borrador.recalcular_componentes_pago()
            requiere_cuenta_principal = pago_borrador.subtotal_recibido > 0 or (
                pago_borrador.impuesto_recibido > 0 and not cuenta_financiera_impuesto
            )
            if requiere_cuenta_principal and not cuenta_financiera and modo_catalogo_rumi:
                raise ValidationError(
                    "Configure una caja o cuenta financiera de RUMI enlazada a su catálogo antes de registrar este cobro."
                )
            if requiere_cuenta_principal and not cuenta_financiera:
                raise ValidationError("Selecciona la cuenta bancaria o caja donde entro el dinero recibido.")

            fecha_convertida = datetime.strptime(fecha_pago, "%Y-%m-%d").date() if fecha_pago else timezone.now().date()

            with transaction.atomic():
                pago = PagoFactura.objects.create(
                    factura=factura,
                    tipo_cambio=tasa_cobro,
                    monto=monto_decimal,
                    retencion_isr=retencion_isr,
                    retencion_isv=retencion_isv,
                    proveedor_comision=proveedor_comision,
                    porcentaje_comision=porcentaje_comision,
                    monto_comision=monto_comision,
                    comision_retenida_cliente=comision_retenida_cliente,
                    separar_isv=separar_isv,
                    cuenta_financiera_impuesto=cuenta_financiera_impuesto,
                    metodo=metodo,
                    referencia=referencia,
                    cuenta_financiera=cuenta_financiera,
                    cajero=request.user,
                    fecha=fecha_convertida
                )
                registrar_asiento_pago_cliente(pago)
            recibo_numero = pago.recibo.numero_recibo if hasattr(pago, 'recibo') else None
            if recibo_numero:
                mensaje = presentar_mensaje_cobro_app(factura, f"Pago registrado correctamente. Cobro recibido: {simbolo_moneda} {monto_decimal:.2f}. Aplicado total: {simbolo_moneda} {pago.total_aplicado:.2f}. Recibo generado: {recibo_numero}.", modo_app)
            else:
                mensaje = presentar_mensaje_cobro_app(factura, f"Pago registrado correctamente. Aplicado total: {simbolo_moneda} {pago.total_aplicado:.2f}.", modo_app)
            return {"saved": True, "message": mensaje,
                "modal_message": f"Cobro recibido: {simbolo_moneda} {monto_decimal:.2f}. Aplicado total: {simbolo_moneda} {pago.total_aplicado:.2f}."}
    except (InvalidOperation, ValueError):
        error = "Ingrese un monto y una fecha validos."
    except ValidationError as exc:
        error = "; ".join(exc.messages)
    except Exception as exc:
        logger.exception("Error registrando pago en factura %s", factura.id)
        error = f"No se pudo completar el cobro: {exc}"

    return {"saved": False, "error": error}


@login_required
@xframe_options_sameorigin
def registrar_pago(request, empresa_slug, factura_id):
    from .mobile_payments import (
        autorizar_cobros_app, cuentas_cobro_app, errores_numericos_cobro_app,
        es_cobros_app, presentar_mensaje_cobro_app, render_cobro_app, validar_factura_cobro_app,
        validar_selecciones_cobro_app, volver_cobro_app,
    )

    from contabilidad.moneda import validar_moneda_tipo_cambio

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_cobros_app(request, empresa)
    if modo_app:
        autorizar_cobros_app(request, empresa, factura_id)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    if modo_app:
        validar_factura_cobro_app(empresa, factura)
    es_modal = not modo_app and request.GET.get("modal") == "1"
    template_name = "facturacion/registrar_pago_modal.html" if es_modal else "facturacion/registrar_pago.html"
    config_avanzada = None if modo_app else ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    cuentas_financieras = cuentas_cobro_app(empresa) if modo_app else _cuentas_financieras_activas_para_pago(empresa)
    if modo_app:
        from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi
        if usa_catalogo_rumi(empresa):
            cuentas_financieras = _cuentas_financieras_activas_para_pago(empresa)
    modo_catalogo_rumi = _avisar_configuracion_cuentas_financieras_rumi(
        request, empresa, cuentas_financieras,
    )
    if modo_app:
        validar_selecciones_cobro_app(request, empresa, cuentas_financieras)
    cajas = cuentas_financieras.filter(tipo='caja')
    bancos = cuentas_financieras.filter(tipo='banco')
    tarjetas = cuentas_financieras.filter(tipo='tarjeta_credito')
    cuentas_tarjeta = tarjetas if tarjetas.exists() else cuentas_financieras
    proveedores_comision = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True).order_by("nombre")

    simbolo_moneda = "$" if factura.moneda == "USD" else "L."

    def _contexto_pago(form_data=None):
        datos_formulario = form_data or _form_data_pago_por_defecto(cuentas_financieras)
        if request.method == "GET" and empresa.slug == "digital_planning":
            datos_formulario = {**datos_formulario, "monto": f"{factura.saldo_pendiente:.2f}"}
        return {
            "factura": factura,
            "tipo_cambio_cobro": factura.tipo_cambio,
            "empresa": empresa,
            "cuentas_financieras": cuentas_financieras,
            "cajas": cajas,
            "bancos": bancos,
            "cuentas_tarjeta": cuentas_tarjeta,
            "proveedores_comision": proveedores_comision,
            "usa_pagos_mixtos": _empresa_usa_pago_mixto_predeterminado(empresa),
            "modal_heading": (
                "Pago rapido"
                if _empresa_usa_pago_mixto_predeterminado(empresa)
                else "Registrar pago"
            ),
            "subtotal_pendiente": factura.subtotal_pendiente_cobro,
            "impuesto_pendiente": factura.impuesto_pendiente_cobro,
            "today": timezone.now().date(),
            "form_data": datos_formulario,
            "saldo_disponible_pago": factura.saldo_pendiente,
            "es_modal": es_modal,
            "comision_sobre_total_factura": empresa.slug == "digital_planning",
            "base_comision": _base_comision_pago(factura, factura.saldo_pendiente),
        }

    def _respuesta_modal_exito(mensaje):
        if not es_modal:
            return None
        mensaje_seguro = json.dumps(mensaje)
        html = f"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="utf-8">
    <title>Pago registrado</title>
    <style>
        body {{
            margin: 0;
            font-family: "Segoe UI", Roboto, Arial, sans-serif;
            background: #f5f8fc;
            color: #102338;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
        }}
        .card {{
            max-width: 460px;
            margin: 24px;
            padding: 28px;
            border-radius: 18px;
            background: #ffffff;
            border: 1px solid #d9e3f0;
            box-shadow: 0 16px 50px rgba(12, 28, 48, 0.12);
            text-align: center;
        }}
        h2 {{ margin: 0 0 10px; font-size: 24px; }}
        p {{ margin: 0; line-height: 1.6; color: #51657d; }}
    </style>
</head>
<body>
    <div class="card">
        <h2>Pago registrado</h2>
        <p>{mensaje}</p>
    </div>
    <script>
        if (window.parent && window.parent !== window) {{
            window.parent.postMessage({{
                type: "erp-pago-guardado",
                facturaId: "{factura.id}",
                mensaje: {mensaje_seguro}
            }}, "*");
        }}
    </script>
</body>
</html>
        """.strip()
        return HttpResponse(html)

    if factura.estado == 'anulada':
        messages.error(request, "No se pueden registrar pagos en una factura anulada.")
        if modo_app:
            return render_cobro_app(request, empresa, _contexto_pago(), readonly_reason="La factura está anulada. No permite registrar cobros.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    if factura.saldo_pendiente <= 0:
        messages.info(request, "Esta factura no tiene saldo pendiente.")
        if modo_app:
            return render_cobro_app(request, empresa, _contexto_pago(), readonly_reason="Esta factura no tiene saldo pendiente. No hay un nuevo cobro que registrar.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    if modo_app:
        errores_app = errores_numericos_cobro_app(request)
        if errores_app:
            messages.error(request, "Revise los valores numéricos del cobro. Los datos ingresados se conservan.")
            return render_cobro_app(request, empresa, _contexto_pago(request.POST), errores=errores_app)

    if request.method == "POST":
        resultado = _procesar_registro_pago(request, empresa, factura, cuentas_financieras,
            data=request.POST, modo_app=modo_app, modo_catalogo_rumi=modo_catalogo_rumi)
        if resultado["saved"]:
            messages.success(request, resultado["message"])
            respuesta_modal = _respuesta_modal_exito(resultado["modal_message"])
            if respuesta_modal:
                return respuesta_modal
            if modo_app:
                return volver_cobro_app(request, empresa, factura)
            return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)
        messages.error(request, resultado["error"])

    if modo_app:
        return render_cobro_app(request, empresa, _contexto_pago(request.POST if request.method == "POST" else {}))
    return render(request, template_name, _contexto_pago(request.POST if request.method == "POST" else {}))


def _recalcular_y_recontabilizar_pagos_factura(factura):
    pagos = list(
        factura.pagos_facturacion.filter(anulado=False).select_related(
            "cuenta_financiera",
            "cuenta_financiera_impuesto",
            "factura__cliente",
            "factura__vendedor",
        ).order_by("fecha", "id")
    )
    if not pagos:
        factura.actualizar_estado_pago()
        return

    subtotal_pendiente = Decimal(factura.subtotal_documento_ajustado or 0).quantize(Decimal("0.01"))
    impuesto_pendiente = Decimal(factura.impuesto_documento_ajustado or 0).quantize(Decimal("0.01"))
    ids_pagos = [p.id for p in pagos]
    from contabilidad.models import MovimientoBancario, RegularizacionMonedaFactura
    revision = RegularizacionMonedaFactura.objects.filter(factura=factura, empresa=factura.empresa).first()
    preservados = set()
    if revision:
        preservados = set(AsientoContable.objects.filter(
            empresa=factura.empresa, documento_tipo='pago_factura', documento_id__in=ids_pagos,
            evento='cobro', fecha_creacion__lte=revision.fecha_creacion, estado='contabilizado',
        ).values_list('documento_id', flat=True))

    asientos_reconstruidos = AsientoContable.objects.filter(
        empresa=factura.empresa,
        documento_tipo="pago_factura",
        documento_id__in=ids_pagos,
        evento="cobro",
    ).exclude(documento_id__in=preservados)
    if MovimientoBancario.objects.filter(empresa=factura.empresa).filter(
        Q(asiento_id__in=asientos_reconstruidos.values('pk'))
        | Q(pago_factura_id__in=[pk for pk in ids_pagos if pk not in preservados])
    ).exists():
        raise ValidationError('Hay cobros vinculados a movimientos bancarios. Desenlaza su conciliación bancaria antes de corregirlos para conservar el respaldo del banco.')
    asientos_reconstruidos.delete()

    for pago in pagos:
        if pago.pk in preservados:
            subtotal_pendiente = max(subtotal_pendiente - pago.subtotal_aplicado, Decimal('0.00'))
            impuesto_pendiente = max(impuesto_pendiente - pago.impuesto_aplicado, Decimal('0.00'))
            continue
        total_aplicado = Decimal(pago.total_aplicado or 0).quantize(Decimal("0.01"))
        total_pendiente = (subtotal_pendiente + impuesto_pendiente).quantize(Decimal("0.01"))

        if total_aplicado <= 0 or total_pendiente <= 0:
            subtotal_aplicado = Decimal("0.00")
            impuesto_aplicado = Decimal("0.00")
        elif subtotal_pendiente <= 0:
            subtotal_aplicado = Decimal("0.00")
            impuesto_aplicado = min(total_aplicado, impuesto_pendiente).quantize(Decimal("0.01"))
        elif impuesto_pendiente <= 0:
            subtotal_aplicado = min(total_aplicado, subtotal_pendiente).quantize(Decimal("0.01"))
            impuesto_aplicado = Decimal("0.00")
        else:
            proporcion_impuesto = impuesto_pendiente / total_pendiente
            impuesto_aplicado = min((total_aplicado * proporcion_impuesto).quantize(Decimal("0.01")), impuesto_pendiente)
            subtotal_aplicado = (total_aplicado - impuesto_aplicado).quantize(Decimal("0.01"))

            if subtotal_aplicado > subtotal_pendiente:
                excedente = subtotal_aplicado - subtotal_pendiente
                subtotal_aplicado = subtotal_pendiente
                impuesto_aplicado = (impuesto_aplicado + excedente).quantize(Decimal("0.01"))

            if impuesto_aplicado > impuesto_pendiente:
                excedente = impuesto_aplicado - impuesto_pendiente
                impuesto_aplicado = impuesto_pendiente
                subtotal_aplicado = (subtotal_aplicado + excedente).quantize(Decimal("0.01"))

        PagoFactura.objects.filter(pk=pago.pk, anulado=False).update(
            subtotal_aplicado=subtotal_aplicado,
            impuesto_aplicado=impuesto_aplicado,
        )
        pago.subtotal_aplicado = subtotal_aplicado
        pago.impuesto_aplicado = impuesto_aplicado
        registrar_asiento_pago_cliente(pago)

        subtotal_pendiente = max((subtotal_pendiente - subtotal_aplicado).quantize(Decimal("0.01")), Decimal("0.00"))
        impuesto_pendiente = max((impuesto_pendiente - impuesto_aplicado).quantize(Decimal("0.01")), Decimal("0.00"))

    factura.actualizar_estado_pago()


def _procesar_edicion_pago(request, empresa, factura, pago, cuentas_financieras, *, data, modo_app=False, modo_catalogo_rumi=False):
    """Shared original correction parser and saves; no rendering or transport."""
    from .mobile_payments import presentar_mensaje_cobro_app
    from contabilidad.moneda import validar_moneda_tipo_cambio
    simbolo_moneda = "$" if factura.moneda == "USD" else "L."
    monto = data.get("monto", "").strip()
    metodo = data.get("metodo")
    referencia = data.get("referencia", "").strip()
    fecha_pago = data.get("fecha")
    cuenta_financiera_id = data.get("cuenta_financiera")
    if (modo_app or modo_catalogo_rumi) and cuenta_financiera_id == "":
        cuenta_financiera_id = None
    retencion_isr_raw = data.get("retencion_isr", "").strip()
    retencion_isv_raw = data.get("retencion_isv", "").strip()
    separar_isv = data.get("separar_isv") == "on"
    comision_retenida_cliente = data.get("comision_retenida_cliente") in ("on", "1", "true")
    cuenta_financiera_impuesto_id = data.get("cuenta_financiera_impuesto")
    error = None

    def _parsear_decimal(valor, etiqueta):
        if not valor:
            return Decimal('0.00')
        try:
            return Decimal(valor)
        except InvalidOperation as exc:
            raise ValidationError(f"El valor de {etiqueta} no es valido.") from exc

    usa_pago_mixto = any(
        nombre in data
        for nombre in ("monto_efectivo", "monto_tarjeta", "monto_transferencia")
    )

    try:
        _moneda, tasa_cobro = validar_moneda_tipo_cambio(
            factura.moneda, data.get("tipo_cambio") or (pago.tipo_cambio or factura.tipo_cambio)
        )
        if usa_pago_mixto:
            try:
                fecha_convertida = datetime.strptime(fecha_pago, "%Y-%m-%d").date() if fecha_pago else timezone.now().date()
            except ValueError as exc:
                raise ValidationError("Ingrese una fecha valida.") from exc

            retencion_isr = _parsear_decimal(retencion_isr_raw, "retencion ISR")
            retencion_isv = _parsear_decimal(retencion_isv_raw, "retencion ISV")
            if retencion_isr < 0 or retencion_isv < 0:
                raise ValidationError("Las retenciones no pueden ser negativas.")

            datos_pagos_mixtos = data
            if modo_app or modo_catalogo_rumi:
                datos_pagos_mixtos = data.copy()
                for campo_cuenta in ("cuenta_efectivo", "cuenta_tarjeta", "cuenta_transferencia"):
                    if datos_pagos_mixtos.get(campo_cuenta) == "":
                        datos_pagos_mixtos.pop(campo_cuenta)
            pagos_validos, total_pago = _pagos_mixtos_desde_post(datos_pagos_mixtos, cuentas_financieras)
            if not pagos_validos:
                raise ValidationError("Ingresa al menos un monto valido para dividir el cobro.")
            proveedor_comision, porcentaje_comision, monto_comision = _datos_comision_pago(
                data, empresa, total_pago + retencion_isr + retencion_isv, factura=factura
            )

            saldo_editable = (Decimal(factura.saldo_pendiente or 0) + Decimal(pago.total_aplicado or 0)).quantize(Decimal("0.01"))
            if (total_pago + retencion_isr + retencion_isv + (monto_comision if comision_retenida_cliente else Decimal("0.00"))).quantize(Decimal("0.01")) > saldo_editable:
                raise ValidationError("La suma aplicada no puede ser mayor que el saldo disponible de la factura.")

            cuenta_financiera_impuesto = cuentas_financieras.filter(id=cuenta_financiera_impuesto_id).first() if cuenta_financiera_impuesto_id else None
            with transaction.atomic():
                metodo_principal, monto_principal, referencia_principal, cuenta_principal = pagos_validos[0]
                pago.tipo_cambio = tasa_cobro
                pago.fecha = fecha_convertida
                pago.monto = monto_principal
                pago.retencion_isr = retencion_isr
                pago.retencion_isv = retencion_isv
                pago.proveedor_comision = proveedor_comision
                pago.porcentaje_comision = porcentaje_comision
                pago.monto_comision = monto_comision
                pago.comision_retenida_cliente = comision_retenida_cliente
                pago.separar_isv = separar_isv
                pago.cuenta_financiera = cuenta_principal
                pago.cuenta_financiera_impuesto = cuenta_financiera_impuesto
                pago.metodo = metodo_principal
                pago.referencia = referencia_principal
                pago.save()

                for metodo_mixto, monto_decimal, referencia_mixta, cuenta_mixta in pagos_validos[1:]:
                    PagoFactura.objects.create(
                        factura=factura,
                        tipo_cambio=tasa_cobro,
                        monto=monto_decimal,
                        retencion_isr=Decimal("0.00"),
                        retencion_isv=Decimal("0.00"),
                        separar_isv=separar_isv,
                        cuenta_financiera_impuesto=cuenta_financiera_impuesto,
                        metodo=metodo_mixto,
                        referencia=referencia_mixta,
                        cuenta_financiera=cuenta_mixta,
                        cajero=request.user,
                        fecha=fecha_convertida,
                    )
                _recalcular_y_recontabilizar_pagos_factura(factura)

            pago.refresh_from_db()
            return {"saved": True, "message": presentar_mensaje_cobro_app(factura, f"Pago mixto actualizado correctamente. Cobro recibido: {simbolo_moneda} {total_pago:.2f}.", modo_app),
                "modal_message": f"Pago mixto actualizado. Cobro recibido: {simbolo_moneda} {total_pago:.2f}. Movimientos: {len(pagos_validos)}."}

        monto_decimal = _parsear_decimal(monto, "monto recibido")
        retencion_isr = _parsear_decimal(retencion_isr_raw, "retencion ISR")
        retencion_isv = _parsear_decimal(retencion_isv_raw, "retencion ISV")
        proveedor_comision, porcentaje_comision, monto_comision = _datos_comision_pago(
            data, empresa, monto_decimal + retencion_isr + retencion_isv, factura=factura
        )
        cuenta_financiera = cuentas_financieras.filter(id=cuenta_financiera_id).first() or _cuenta_financiera_por_defecto(cuentas_financieras, metodo)
        cuenta_financiera_impuesto = cuentas_financieras.filter(id=cuenta_financiera_impuesto_id).first() if cuenta_financiera_impuesto_id else None

        pago_borrador = PagoFactura(
            pk=pago.pk,
            factura=factura,
            tipo_cambio=tasa_cobro,
            monto=monto_decimal,
            retencion_isr=retencion_isr,
            retencion_isv=retencion_isv,
            proveedor_comision=proveedor_comision,
            porcentaje_comision=porcentaje_comision,
            monto_comision=monto_comision,
            comision_retenida_cliente=comision_retenida_cliente,
            separar_isv=separar_isv,
            cuenta_financiera=cuenta_financiera,
            cuenta_financiera_impuesto=cuenta_financiera_impuesto,
            metodo=metodo,
            referencia=referencia,
            cajero=pago.cajero,
            fecha=pago.fecha,
        )
        pago_borrador.recalcular_componentes_pago()
        requiere_cuenta_principal = pago_borrador.subtotal_recibido > 0 or (
            pago_borrador.impuesto_recibido > 0 and not cuenta_financiera_impuesto
        )
        if requiere_cuenta_principal and not cuenta_financiera and modo_catalogo_rumi:
            raise ValidationError(
                "Configure una caja o cuenta financiera de RUMI enlazada a su catálogo antes de actualizar este cobro."
            )
        if requiere_cuenta_principal and not cuenta_financiera:
            raise ValidationError("Selecciona la cuenta bancaria o caja donde entro el dinero recibido.")

        fecha_convertida = datetime.strptime(fecha_pago, "%Y-%m-%d").date() if fecha_pago else timezone.now().date()

        with transaction.atomic():
            pago.tipo_cambio = tasa_cobro
            pago.fecha = fecha_convertida
            pago.monto = monto_decimal
            pago.retencion_isr = retencion_isr
            pago.retencion_isv = retencion_isv
            pago.proveedor_comision = proveedor_comision
            pago.porcentaje_comision = porcentaje_comision
            pago.monto_comision = monto_comision
            pago.comision_retenida_cliente = comision_retenida_cliente
            pago.separar_isv = separar_isv
            pago.cuenta_financiera = cuenta_financiera
            pago.cuenta_financiera_impuesto = cuenta_financiera_impuesto
            pago.metodo = metodo
            pago.referencia = referencia
            pago.save()
            _recalcular_y_recontabilizar_pagos_factura(factura)

        return {"saved": True, "message": presentar_mensaje_cobro_app(factura, f"Pago actualizado correctamente. Aplicado total: {simbolo_moneda} {pago.total_aplicado:.2f}.", modo_app),
            "modal_message": f"Cobro actualizado por {simbolo_moneda} {monto_decimal:.2f}. Aplicado total: {simbolo_moneda} {pago.total_aplicado:.2f}."}
    except (InvalidOperation, ValueError):
        error = "Ingrese un monto y una fecha validos."
    except ValidationError as exc:
        error = "; ".join(exc.messages)
    except Exception as exc:
        logger.exception("Error editando pago %s de factura %s", pago.id, factura.id)
        error = f"No se pudo actualizar el cobro: {exc}"

    return {"saved": False, "error": error}


@login_required
@xframe_options_sameorigin
def editar_pago_factura(request, empresa_slug, factura_id, pago_id):
    from .mobile_payments import (
        autorizar_cobros_app, cuentas_cobro_app, errores_numericos_cobro_app,
        es_cobros_app, presentar_mensaje_cobro_app, render_cobro_app, validar_factura_cobro_app,
        validar_selecciones_cobro_app, volver_cobro_app,
    )

    from contabilidad.moneda import validar_moneda_tipo_cambio

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    modo_app = es_cobros_app(request, empresa)
    if modo_app:
        autorizar_cobros_app(request, empresa, factura_id, pago_id)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    if modo_app:
        validar_factura_cobro_app(empresa, factura)
    pago = get_object_or_404(
        PagoFactura.objects.select_related("cuenta_financiera", "cuenta_financiera_impuesto", "proveedor_comision"),
        id=pago_id,
        factura=factura,
    )
    if pago.anulado:
        messages.error(request, 'El pago está anulado y no permite modificaciones. Registra un nuevo cobro para corregirlo.')
        return redirect('ver_factura', empresa_slug=empresa.slug, factura_id=factura.pk)
    saldo_disponible_pago = factura.saldo_pendiente + pago.total_aplicado
    subtotal_disponible_pago = factura.subtotal_pendiente_cobro + pago.subtotal_aplicado
    impuesto_disponible_pago = factura.impuesto_pendiente_cobro + pago.impuesto_aplicado
    es_modal = not modo_app and request.GET.get("modal") == "1"
    template_name = "facturacion/registrar_pago_modal.html" if es_modal else "facturacion/registrar_pago.html"

    if factura.estado == "anulada":
        messages.error(request, "No se pueden editar pagos de una factura anulada.")
        if not modo_app:
            return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    cuentas_financieras = cuentas_cobro_app(empresa) if modo_app else _cuentas_financieras_activas_para_pago(empresa)
    if modo_app:
        from contabilidad.catalogo_rumi_roles import usa_catalogo_rumi
        if usa_catalogo_rumi(empresa):
            cuentas_financieras = _cuentas_financieras_activas_para_pago(empresa)
        validar_selecciones_cobro_app(request, empresa, cuentas_financieras)
    modo_catalogo_rumi = _avisar_configuracion_cuentas_financieras_rumi(
        request, empresa, cuentas_financieras,
    )
    cajas = cuentas_financieras.filter(tipo='caja')
    bancos = cuentas_financieras.filter(tipo='banco')
    tarjetas = cuentas_financieras.filter(tipo='tarjeta_credito')
    cuentas_tarjeta = tarjetas if tarjetas.exists() else cuentas_financieras
    proveedores_comision = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True).order_by("nombre")

    def _form_data_base():
        data = {
            "fecha": pago.fecha.isoformat() if pago.fecha else timezone.now().date().isoformat(),
            "monto": f"{Decimal(pago.monto or 0):.2f}",
            "tipo_cambio": str(pago.tipo_cambio or factura.tipo_cambio),
            "metodo": pago.metodo,
            "cuenta_financiera": str(pago.cuenta_financiera_id or ""),
            "referencia": pago.referencia or "",
            "retencion_isr": f"{Decimal(pago.retencion_isr or 0):.2f}",
            "retencion_isv": f"{Decimal(pago.retencion_isv or 0):.2f}",
            "proveedor_comision": str(pago.proveedor_comision_id or ""),
            "porcentaje_comision": f"{Decimal(pago.porcentaje_comision or 0):.2f}",
            "monto_comision": f"{Decimal(pago.monto_comision or 0):.2f}",
            "comision_retenida_cliente": pago.comision_retenida_cliente,
            "separar_isv": pago.separar_isv,
            "cuenta_financiera_impuesto": str(pago.cuenta_financiera_impuesto_id or ""),
            "monto_efectivo": "",
            "cuenta_efectivo": "",
            "referencia_efectivo": "",
            "monto_tarjeta": "",
            "cuenta_tarjeta": "",
            "referencia_tarjeta": "",
            "monto_transferencia": "",
            "cuenta_transferencia": "",
            "referencia_transferencia": "",
        }
        metodo = pago.metodo if pago.metodo in {"efectivo", "tarjeta", "transferencia"} else "transferencia"
        data[f"monto_{metodo}"] = f"{Decimal(pago.monto or 0):.2f}"
        data[f"cuenta_{metodo}"] = str(pago.cuenta_financiera_id or "")
        data[f"referencia_{metodo}"] = pago.referencia or ""
        return data

    simbolo_moneda = "$" if factura.moneda == "USD" else "L."

    def _contexto_pago(form_data=None):
        return {
            "factura": factura,
            "tipo_cambio_cobro": (pago.tipo_cambio or factura.tipo_cambio),
            "empresa": empresa,
            "cuentas_financieras": cuentas_financieras,
            "cajas": cajas,
            "bancos": bancos,
            "cuentas_tarjeta": cuentas_tarjeta,
            "proveedores_comision": proveedores_comision,
            "usa_pagos_mixtos": _empresa_usa_pago_mixto_predeterminado(empresa),
            "subtotal_pendiente": subtotal_disponible_pago,
            "impuesto_pendiente": impuesto_disponible_pago,
            "today": timezone.now().date(),
            "form_data": form_data or _form_data_base(),
            "es_modal": es_modal,
            "modo_edicion": True,
            "pago_edicion": pago,
            "saldo_disponible_pago": saldo_disponible_pago,
            "modal_heading": "Editar pago",
            "modal_description": "Ajusta el monto, la cuenta o la referencia de este cobro. El sistema reconstruira recibo y contabilidad automaticamente.",
            "comision_sobre_total_factura": empresa.slug == "digital_planning",
            "base_comision": _base_comision_pago(factura, Decimal(pago.total_aplicado or 0)),
        }

    def _respuesta_modal_exito(mensaje):
        if not es_modal:
            return None
        mensaje_seguro = json.dumps(mensaje)
        html = f"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="utf-8">
    <title>Pago actualizado</title>
    <style>
        body {{
            margin: 0;
            font-family: "Segoe UI", Roboto, Arial, sans-serif;
            background: #f5f8fc;
            color: #102338;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
        }}
        .card {{
            max-width: 460px;
            margin: 24px;
            padding: 28px;
            border-radius: 18px;
            background: #ffffff;
            border: 1px solid #d9e3f0;
            box-shadow: 0 16px 50px rgba(12, 28, 48, 0.12);
            text-align: center;
        }}
        h2 {{ margin: 0 0 10px; font-size: 24px; }}
        p {{ margin: 0; line-height: 1.6; color: #51657d; }}
    </style>
</head>
<body>
    <div class="card">
        <h2>Pago actualizado</h2>
        <p>{mensaje}</p>
    </div>
    <script>
        if (window.parent && window.parent !== window) {{
            window.parent.postMessage({{
                type: "erp-pago-guardado",
                facturaId: "{factura.id}",
                mensaje: {mensaje_seguro}
            }}, "*");
        }}
    </script>
</body>
</html>
        """.strip()
        return HttpResponse(html)

    if modo_app:
        if factura.estado == "anulada":
            return render_cobro_app(request, empresa, _contexto_pago(), readonly_reason="La factura está anulada. No permite corregir sus cobros.")
        errores_app = errores_numericos_cobro_app(request)
        if errores_app:
            messages.error(request, "Revise los valores numéricos del cobro. Los datos ingresados se conservan.")
            return render_cobro_app(request, empresa, _contexto_pago(request.POST), errores=errores_app)

    if request.method == "POST":
        resultado = _procesar_edicion_pago(request, empresa, factura, pago, cuentas_financieras,
            data=request.POST, modo_app=modo_app, modo_catalogo_rumi=modo_catalogo_rumi)
        if resultado["saved"]:
            messages.success(request, resultado["message"])
            respuesta_modal = _respuesta_modal_exito(resultado["modal_message"])
            if respuesta_modal:
                return respuesta_modal
            if modo_app:
                return volver_cobro_app(request, empresa, factura)
            return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)
        messages.error(request, resultado["error"])
        if modo_app:
            return render_cobro_app(request, empresa, _contexto_pago(request.POST))
        return render(request, template_name, _contexto_pago(request.POST))

    if modo_app:
        return render_cobro_app(request, empresa, _contexto_pago())
    return render(request, template_name, _contexto_pago())


def _guardar_anulacion_factura(request, empresa, factura, motivo):
    """Original stock/accounting reversal and permanent audit, unchanged."""
    with transaction.atomic():
        factura = Factura.objects.select_for_update().get(id=factura.id, empresa=empresa)
        if factura.estado == 'anulada':
            return factura
        anterior = _estado_auditoria_factura(factura)
        if factura.estado == 'emitida':
            _revertir_salida_factura(factura, usuario=request.user)
            for pago in factura.pagos_facturacion.filter(anulado=False):
                registrar_reversion_documento(
                    empresa=factura.empresa,
                    documento_tipo="pago_factura",
                    documento_id=pago.id,
                    evento_origen="cobro",
                    evento_reversion="anulacion",
                    fecha=timezone.now().date(),
                    descripcion=(
                        f"Reversion cobro de factura {factura.numero_factura or factura.id}. "
                        f"Motivo: {motivo}"
                    ),
                    referencia=pago.referencia or factura.numero_factura or str(factura.id),
                    origen_modulo="facturacion",
                    creado_por=request.user,
                )
            registrar_reversion_documento(
                empresa=factura.empresa,
                documento_tipo='factura',
                documento_id=factura.id,
                evento_origen='emision',
                evento_reversion='anulacion',
                fecha=timezone.now().date(),
                descripcion=(
                    f"Reversion factura {factura.numero_factura or factura.id}. "
                    f"Motivo: {motivo}"
                ),
                referencia=factura.numero_factura or str(factura.id),
                origen_modulo='facturacion',
                creado_por=request.user,
            )
        factura.estado = 'anulada'
        factura.estado_pago = 'pagado'
        factura.subtotal = Decimal('0.00')
        factura.impuesto = Decimal('0.00')
        factura.total = Decimal('0.00')
        factura.total_lempiras = Decimal('0.00')
        factura.save(update_fields=['estado', 'estado_pago', 'subtotal', 'impuesto', 'total', 'total_lempiras'])
        _auditar_cambio_factura(request, factura, anterior, "anular", motivo)
    return factura


@login_required
@require_POST
def anular_factura(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_anular_facturas")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    motivo = (request.POST.get("motivo") or "").strip()

    if factura.estado == 'anulada':
        messages.info(request, "La factura ya estaba anulada.")
        return _redirect_factura(request, empresa, factura.id)

    if not 5 <= len(motivo) <= 500:
        messages.error(request, "Explica el motivo de la anulacion con al menos 5 caracteres.")
        return _redirect_factura(request, empresa, factura.id)

    factura = _guardar_anulacion_factura(request, empresa, factura, motivo)
    messages.success(request, "Factura anulada correctamente y registrada en la bitacora.")

    return _redirect_factura(request, empresa, factura.id)


def _guardar_eliminacion_borrador_factura(factura):
    """Original draft deletion; caller preserves its original guards."""
    with transaction.atomic():
        factura.delete()


@login_required
@require_POST
def eliminar_factura(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_eliminar_borradores")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    if not _validar_confirmacion_eliminacion_app(request):
        return _redirect_factura(request, empresa, factura.id)

    if factura.estado == 'borrador' and not factura.numero_factura:
        try:
            _guardar_eliminacion_borrador_factura(factura)
            messages.success(request, "Factura borrador eliminada correctamente.")
        except ProtectedError:
            messages.error(request, "No se puede eliminar esta factura porque tiene registros relacionados protegidos.")
            if _factura_modo_app(request):
                return _redirect_factura(request, empresa, factura_id)
    else:
        messages.error(request, "Solo se pueden eliminar facturas en borrador y sin número.")
        if _factura_modo_app(request):
            return _redirect_factura(request, empresa, factura.id)

    return _redirect_factura(request, empresa, destino="facturas_dashboard")


def _guardar_eliminacion_historica_factura(request, empresa, factura):
    """Original historical physical removal with inventory, accounting and CAI."""
    cai_id = factura.cai_id
    with transaction.atomic():
        if factura.estado == 'emitida':
            _revertir_salida_factura(factura, usuario=request.user)
            registrar_reversion_documento(
                empresa=factura.empresa,
                documento_tipo='factura',
                documento_id=factura.id,
                evento_origen='emision',
                evento_reversion='eliminacion',
                fecha=timezone.now().date(),
                descripcion=f"Eliminacion historica factura {factura.numero_factura or factura.id}",
                referencia=factura.numero_factura or str(factura.id),
                origen_modulo='facturacion',
                creado_por=factura.vendedor,
            )

        factura.delete()

        if cai_id:
            _recalcular_correlativo_cai_factura(cai_id)


@login_required
@require_POST
def eliminar_factura_historica(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_eliminar_facturas")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if not _validar_confirmacion_eliminacion_app(request):
        return _redirect_factura(request, empresa, factura.id)

    if factura.estado == 'borrador' and not factura.numero_factura:
        try:
            _guardar_eliminacion_borrador_factura(factura)
        except ProtectedError:
            messages.error(request, "No se puede eliminar esta factura porque tiene registros relacionados protegidos.")
            return _redirect_factura(request, empresa, factura_id, destino="facturas_dashboard")
        messages.success(request, "Factura borrador eliminada correctamente.")
        return _redirect_factura(request, empresa, destino="facturas_dashboard")

    if not config_avanzada.permite_gestion_fiscal_historica:
        messages.error(request, "Esta empresa no tiene habilitada la correccion fiscal historica.")
        return _redirect_factura(request, empresa, factura.id, destino="facturas_dashboard")

    if factura.tiene_pagos_registrados or factura.recibos_pago.exists():
        messages.error(request, "No se puede eliminar esta factura porque ya tiene pagos o recibos registrados.")
        return _redirect_factura(request, empresa, factura.id, destino="facturas_dashboard")

    if factura.tiene_notas_credito_activas:
        messages.error(request, "No se puede eliminar esta factura porque tiene notas de credito relacionadas.")
        return _redirect_factura(request, empresa, factura.id, destino="facturas_dashboard")

    cai_id = factura.cai_id

    try:
        _guardar_eliminacion_historica_factura(request, empresa, factura)
    except ProtectedError:
        messages.error(request, "No se puede eliminar esta factura porque tiene registros relacionados protegidos.")
        return _redirect_factura(request, empresa, factura_id, destino="facturas_dashboard")

    messages.success(request, "Factura eliminada correctamente para correccion historica.")
    return _redirect_factura(request, empresa, destino="facturas_dashboard")


@login_required
@require_POST
def duplicar_factura(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura_original = get_object_or_404(
        Factura.objects.prefetch_related("lineas"),
        id=factura_id,
        empresa=empresa,
    )

    try:
        _validar_inventario_local_gasto_adicional(factura_original, factura_original.lineas.all())
    except ValidationError as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))
        return _redirect_factura(request, empresa, factura_original.id)

    with transaction.atomic():
        estado_factura = "emitida" if _empresa_factura_solo_contado(empresa) else "borrador"
        factura_nueva = Factura.objects.create(
            empresa=empresa,
            cliente=factura_original.cliente,
            vendedor=factura_original.vendedor,
            moneda=factura_original.moneda,
            tipo_cambio=factura_original.tipo_cambio,
            fecha_emision=timezone.now().date(),
            fecha_vencimiento=None,
            estado=estado_factura,
            estado_pago='pendiente',
            orden_compra_exenta=factura_original.orden_compra_exenta,
            registro_exonerado=factura_original.registro_exonerado,
            registro_sag=factura_original.registro_sag,
        )

        lineas_guardadas = []
        for linea in factura_original.lineas.all():
            lineas_guardadas.append(LineaFactura.objects.create(
                factura=factura_nueva,
                producto=linea.producto,
                descripcion_manual=linea.descripcion_manual,
                cantidad=linea.cantidad,
                precio_unitario=linea.precio_unitario,
                precio_incluye_impuesto=linea.precio_incluye_impuesto,
                costo_unitario=linea.costo_unitario,
                descuento_porcentaje=linea.descuento_porcentaje,
                comentario=linea.comentario,
                impuesto=linea.impuesto,
            ))

        factura_nueva.calcular_totales()
        factura_nueva.save(update_fields=[
            'subtotal',
            'impuesto',
            'total',
            'total_lempiras'
        ])
        if factura_nueva.estado == "emitida":
            _validar_stock_disponible_para_lineas(lineas_guardadas)
            _registrar_salida_factura(factura_nueva, usuario=request.user)
            registrar_asiento_factura_emitida(factura_nueva)
            _asegurar_pago_contado_factura(
                factura_nueva,
                request.user,
                referencia=f"Contado automatico duplicado {factura_original.numero_factura or factura_original.id}",
            )

    if _empresa_factura_solo_contado(empresa):
        messages.success(request, "Factura duplicada como emitida y pagada automaticamente.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura_nueva.id)
    messages.success(request, "Factura duplicada como borrador. Revise los datos antes de guardarla o emitirla.")
    return redirect("editar_factura", empresa_slug=empresa.slug, factura_id=factura_nueva.id)


# =====================================================
# VER FACTURA
# =====================================================

@login_required
def ver_factura(request, empresa_slug, factura_id):
    from .anulacion_pagos import puede_anular_pago
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    _autorizar_cambio_factura(request, empresa, "puede_ver_facturas")
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)

    resumen = factura.resumen_fiscal()
    resumen_detallado = _resumen_detallado(factura.subtotal, resumen)
    ultimo_pago_factura_id = factura.pagos_facturacion.filter(anulado=False).order_by("fecha", "id").values_list("id", flat=True).last()
    auditoria_factura = RegistroAuditoria.objects.filter(
        empresa=empresa,
        app_label="facturacion",
        modelo="factura",
        objeto_id=str(factura.id),
    )
    solicitudes_factura = auditoria_factura.values_list("identificador_solicitud", flat=True)
    historial_auditoria = RegistroAuditoria.objects.filter(empresa=empresa).filter(
        Q(app_label="facturacion", modelo="factura", objeto_id=str(factura.id))
        | Q(app_label="facturacion", identificador_solicitud__in=solicitudes_factura)
    ).select_related("usuario").distinct()[:30]

    contexto = {
        "empresa": empresa,
        "factura": factura,
        "pagos_historial": factura.pagos_facturacion.select_related(
            'cuenta_financiera', 'cuenta_financiera_impuesto', 'proveedor_comision', 'recibo', 'anulado_por',
        ).order_by('fecha', 'id'),
        "puede_anular_pagos": puede_anular_pago(request.user, empresa) and factura.estado != 'anulada',
        "fecha_anulacion_hoy": timezone.localdate(),
        "resumen": resumen,
        "resumen_detallado": resumen_detallado,
        "ultimo_pago_factura_id": ultimo_pago_factura_id,
        "permite_gestion_fiscal_historica": config_avanzada.permite_gestion_fiscal_historica,
        "permite_plantilla_notas_extensas": _empresa_permite_plantilla_notas_extensas(empresa),
        "permite_plantilla_independiente": _empresa_permite_plantilla_independiente(empresa),
        "permite_plantilla_amkt": _empresa_permite_plantilla_amkt(empresa),
        "configuracion_facturacion": ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)[0],
        "historial_auditoria": historial_auditoria,
    }
    template_name = "facturacion/ver_factura_premium.html"
    if _factura_modo_app(request):
        contexto.update(_contexto_factura_app(request, empresa, factura, config_avanzada))
        contexto["correcciones_numero"] = factura.correcciones_numero.select_related("realizado_por")[:10]
        contexto["mobile_invoice_audit"] = preparar_historial_factura_mobile(historial_auditoria)
        template_name = "facturacion/mobile_invoice_detail.html"
    return _render_factura(request, template_name, contexto)


@login_required
@require_POST
def anular_pago_factura(request, empresa_slug, factura_id, pago_id):
    from .anulacion_pagos import anular_pago_factura as anular_cobro
    from .anulacion_pagos import puede_anular_pago

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not puede_anular_pago(request.user, empresa):
        raise PermissionDenied('Tu usuario no tiene permiso para anular pagos en esta empresa.')
    factura = get_object_or_404(Factura, pk=factura_id, empresa=empresa)
    pago = get_object_or_404(PagoFactura, pk=pago_id, factura=factura)
    try:
        fecha = date.fromisoformat(request.POST.get('fecha_anulacion', ''))
        ya_anulado = pago.anulado
        anular_cobro(pago, usuario=request.user, motivo=request.POST.get('motivo', ''), fecha=fecha)
        if ya_anulado:
            messages.info(request, 'El pago ya estaba anulado; se conserva su anulación original.')
        else:
            messages.success(request, 'Pago anulado. Se revirtió su contabilidad y comisión y se restauró el saldo pendiente de la factura.')
    except (ValueError, TypeError):
        messages.error(request, 'Indica una fecha válida para la anulación.')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    return redirect('ver_factura', empresa_slug=empresa.slug, factura_id=factura.pk)


@login_required
@require_POST
def validar_factura(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)

    try:
        with transaction.atomic():
            _emitir_factura_desde_borrador(factura, request.user)
        messages.success(request, "Factura validada correctamente.")
    except ValidationError as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))
    except ValueError as exc:
        messages.error(request, str(exc))

    return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)


@login_required
@require_POST
def enviar_factura_whatsapp(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    solicitud_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    factura = get_object_or_404(
        Factura.objects.select_related("cliente"),
        id=factura_id,
        empresa=empresa,
    )
    if factura.estado == "borrador":
        if solicitud_ajax:
            return JsonResponse({"ok": False, "error": "Valida o emite la factura antes de enviarla por WhatsApp."}, status=400)
        messages.error(request, "Valida o emite la factura antes de enviarla por WhatsApp.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    config = ConfiguracionCRM.objects.filter(empresa=empresa).first()
    if not config or not config.whatsapp_activo:
        if solicitud_ajax:
            return JsonResponse({"ok": False, "error": "Activa y configura WhatsApp Cloud API en CRM antes de enviar facturas."}, status=400)
        messages.error(request, "Activa y configura WhatsApp Cloud API en CRM antes de enviar facturas.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    telefono = (
        getattr(factura.cliente, "telefono_whatsapp", None)
        or getattr(factura.cliente, "telefono", None)
        or ""
    )
    if not telefono:
        if solicitud_ajax:
            return JsonResponse({"ok": False, "error": "El cliente no tiene telefono o WhatsApp registrado."}, status=400)
        messages.error(request, "El cliente no tiene telefono o WhatsApp registrado.")
        return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)

    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)
    plantilla = _resolver_plantilla_factura(configuracion, empresa)
    nombre_archivo = _nombre_factura_pdf(factura)
    pdf_bytes = _generar_factura_pdf_bytes(empresa, factura, plantilla)
    enviado = False
    try:
        _enviar_documento_factura_whatsapp(empresa, factura, config, telefono, nombre_archivo, pdf_bytes)
        enviado = True
    except WhatsAppAPIError as exc:
        if solicitud_ajax:
            return JsonResponse({"ok": False, "error": f"No se pudo enviar la factura por WhatsApp: {exc}"}, status=502)
        messages.error(request, f"No se pudo enviar la factura por WhatsApp: {exc}")
    if enviado:
        if solicitud_ajax:
            return JsonResponse({
                "ok": True,
                "mensaje": f"Factura enviada por WhatsApp a {factura.cliente.nombre}.",
                "telefono": telefono,
            })
        messages.success(request, f"Factura enviada por WhatsApp a {factura.cliente.nombre}.")
    return redirect("ver_factura", empresa_slug=empresa.slug, factura_id=factura.id)


def _enviar_documento_factura_whatsapp(empresa, factura, config, telefono, nombre_archivo, pdf_bytes):
    """Shared original Cloud API transport; callers authorize before invoking."""
    ruta_temporal = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as temporal:
            temporal.write(pdf_bytes)
            ruta_temporal = Path(temporal.name)
        media_id = subir_documento_whatsapp(config, ruta_temporal, "application/pdf")
        caption = f"{empresa.nombre} le comparte la factura {factura.numero_factura or factura.id}."
        return enviar_documento_whatsapp(config, telefono, media_id, nombre_archivo, caption=caption)
    finally:
        if ruta_temporal:
            ruta_temporal.unlink(missing_ok=True)


# =====================================================
# PDF
# =====================================================

@login_required
def descargar_factura_pdf(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not puede_imprimir_facturas(request.user, empresa):
        raise PermissionDenied("No tiene permiso para imprimir o descargar facturas de esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)
    plantilla = _resolver_plantilla_factura(configuracion, empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla=plantilla,
        inline=False,
        prefijo_archivo="Factura",
    )


@login_required
def descargar_factura_pdf_alternativo(request, empresa_slug, factura_id):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_alternativa.html",
        inline=False,
        prefijo_archivo="Factura_Alternativa",
    )


@login_required
def descargar_factura_pdf_ejecutiva_amkt(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_amkt(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_ejecutiva_amkt.html",
        inline=False,
        prefijo_archivo="Factura_Ejecutiva_AMKT",
    )


@login_required
def descargar_factura_pdf_notas_extensas(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_notas_extensas(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_notas_extensas.html",
        inline=False,
        prefijo_archivo="Factura_Notas",
    )


@login_required
def descargar_factura_pdf_independiente(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_independiente(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_independiente.html",
        inline=False,
        prefijo_archivo="Factura_Independiente",
    )


@login_required
@xframe_options_sameorigin
def vista_previa_factura_pdf(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not puede_imprimir_facturas(request.user, empresa):
        raise PermissionDenied("No tiene permiso para imprimir o descargar facturas de esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)
    plantilla = _resolver_plantilla_factura(configuracion, empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla=plantilla,
        inline=True,
        prefijo_archivo="Factura",
    )


@login_required
def imprimir_factura_pos(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not puede_imprimir_facturas(request.user, empresa):
        raise PermissionDenied("No tiene permiso para imprimir o descargar facturas de esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    if empresa.slug not in {"hospital_mia", "medical_spa", "demo_1"}:
        return redirect("vista_previa_factura_pdf", empresa_slug=empresa.slug, factura_id=factura.id)
    return render(request, "facturacion/factura_pos_auto_print.html", {
        "empresa": empresa,
        "factura": factura,
        "pdf_url": reverse("vista_previa_factura_pdf", args=[empresa.slug, factura.id]),
    })


@login_required
@xframe_options_sameorigin
def vista_previa_factura_pdf_alternativo(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_alternativa.html",
        inline=True,
        prefijo_archivo="Factura_Alternativa",
    )


@login_required
@xframe_options_sameorigin
def vista_previa_factura_pdf_ejecutiva_amkt(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_amkt(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_ejecutiva_amkt.html",
        inline=True,
        prefijo_archivo="Factura_Ejecutiva_AMKT",
    )


@login_required
@xframe_options_sameorigin
def vista_previa_factura_pdf_notas_extensas(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_notas_extensas(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_notas_extensas.html",
        inline=True,
        prefijo_archivo="Factura_Notas",
    )


@login_required
@xframe_options_sameorigin
def vista_previa_factura_pdf_independiente(request, empresa_slug, factura_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_permite_plantilla_independiente(empresa):
        raise Http404("Esta plantilla no esta disponible para esta empresa.")
    factura = get_object_or_404(Factura, id=factura_id, empresa=empresa)
    return _render_factura_pdf_response(
        empresa=empresa,
        factura=factura,
        plantilla="facturacion/factura_pdf_independiente.html",
        inline=True,
        prefijo_archivo="Factura_Independiente",
    )


# =====================================================
# REPORTES
# =====================================================

@login_required
def reportes_facturacion(request, empresa_slug):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    facturas = _preparar_facturas_para_reporte(
        _filtrar_facturas_reporte(empresa, request.GET)
    )
    configuracion_power_bi, _ = ConfiguracionPowerBIEmpresa.objects.get_or_create(empresa=empresa)

    totales = {
        "subtotal": sum((f.reporte_subtotal_hnl for f in facturas), Decimal('0.00')),
        "impuesto": sum((f.reporte_impuesto_hnl for f in facturas), Decimal('0.00')),
        "total": sum((f.reporte_total_hnl for f in facturas), Decimal('0.00')),
    }

    total_saldo = sum((f.reporte_saldo_hnl for f in facturas), Decimal('0.00'))

    total_base_15 = Decimal('0.00')
    total_isv_15 = Decimal('0.00')
    total_base_18 = Decimal('0.00')
    total_isv_18 = Decimal('0.00')
    total_exento = Decimal('0.00')
    total_exonerado = Decimal('0.00')
    total_descuento = Decimal('0.00')

    for f in facturas:
        total_base_15 += f.reporte_base_15_hnl
        total_isv_15 += f.reporte_isv_15_hnl
        total_base_18 += f.reporte_base_18_hnl
        total_isv_18 += f.reporte_isv_18_hnl
        total_exento += f.reporte_base_exento_hnl
        total_exonerado += f.reporte_base_exonerado_hnl

        # 🔥 CALCULO CORRECTO DEL DESCUENTO
        total_descuento += f.reporte_descuento_total_hnl

    clientes = Cliente.objects.filter(empresa=empresa)
    bi_interno = _construir_bi_interno_facturacion(facturas)

    contexto = {
        "empresa": empresa,
        "clientes": clientes,
        "facturas": facturas,
        "totales": totales,
        "total_saldo": total_saldo,
        "total_base_15": total_base_15,
        "total_isv_15": total_isv_15,
        "total_base_18": total_base_18,
        "total_isv_18": total_isv_18,
        "total_exento": total_exento,
        "total_exonerado": total_exonerado,
        "total_descuento": total_descuento,
        "bi_interno": bi_interno,
        "configuracion_power_bi": configuracion_power_bi,
        "puede_configurar_power_bi": _puede_configurar_power_bi(request.user),
    }
    if empresa.slug == "demo_1":
        from .reportes_demo import report_context
        contexto.update(report_context(request, empresa, facturas, totales, total_saldo, bi_interno))
        return render(request, "facturacion/reportes_demo.html", contexto)
    return render(request, "facturacion/reportes_premium.html", contexto)


@login_required
def descargar_facturas_filtradas_zip(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    cliente_id = (request.GET.get("cliente") or "").strip()

    if not cliente_id:
        messages.error(
            request,
            "Selecciona un cliente antes de descargar sus facturas en PDF.",
        )
        destino = reverse("reportes_facturacion", args=[empresa.slug])
        consulta = request.GET.urlencode()
        return redirect(f"{destino}?{consulta}" if consulta else destino)

    cliente = get_object_or_404(Cliente, id=cliente_id, empresa=empresa)
    facturas = list(
        _filtrar_facturas_reporte(empresa, request.GET)
        .select_related("cliente")
        .order_by("fecha_emision", "id")
    )
    if not facturas:
        messages.warning(
            request,
            "No se encontraron facturas para el cliente y las fechas seleccionadas.",
        )
        destino = reverse("reportes_facturacion", args=[empresa.slug])
        return redirect(f"{destino}?{request.GET.urlencode()}")

    configuracion, _ = ConfiguracionFacturacionEmpresa.objects.get_or_create(empresa=empresa)
    plantilla = _resolver_plantilla_factura(configuracion, empresa)
    archivo_zip = io.BytesIO()
    nombres_usados = set()

    with zipfile.ZipFile(archivo_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as paquete:
        for factura in facturas:
            nombre_pdf = _nombre_factura_pdf(factura)
            nombre_pdf = nombre_pdf.replace("/", "-").replace("\\", "-")
            if nombre_pdf in nombres_usados:
                base, extension = os.path.splitext(nombre_pdf)
                nombre_pdf = f"{base}_{factura.id}{extension}"
            nombres_usados.add(nombre_pdf)
            paquete.writestr(
                nombre_pdf,
                _generar_factura_pdf_bytes(empresa, factura, plantilla),
            )

    archivo_zip.seek(0)
    fecha_desde = (request.GET.get("fecha_desde") or "inicio").strip()
    fecha_hasta = (request.GET.get("fecha_hasta") or "actual").strip()
    cliente_archivo = slugify(cliente.nombre) or f"cliente-{cliente.id}"
    nombre_zip = f"Facturas_{cliente_archivo}_{fecha_desde}_{fecha_hasta}.zip"

    response = HttpResponse(archivo_zip.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{nombre_zip}"'
    response["X-Total-Facturas"] = str(len(facturas))
    return response


def _rango_reporte_retenciones(periodo, fecha_referencia, fecha_desde="", fecha_hasta=""):
    periodo = periodo if periodo in {"dia", "semana", "mes", "trimestre", "semestre", "anio", "personalizado"} else "mes"
    if periodo == "personalizado":
        try:
            inicio = date.fromisoformat(fecha_desde)
            fin = date.fromisoformat(fecha_hasta)
        except (TypeError, ValueError):
            inicio = date(fecha_referencia.year, fecha_referencia.month, 1)
            fin = fecha_referencia
            periodo = "mes"
        if inicio > fin:
            inicio, fin = fin, inicio
        return periodo, inicio, fin

    if periodo == "dia":
        return periodo, fecha_referencia, fecha_referencia
    if periodo == "semana":
        inicio = fecha_referencia - timedelta(days=fecha_referencia.weekday())
        return periodo, inicio, inicio + timedelta(days=6)
    if periodo == "mes":
        inicio = date(fecha_referencia.year, fecha_referencia.month, 1)
        fin = date(fecha_referencia.year, fecha_referencia.month, calendar.monthrange(fecha_referencia.year, fecha_referencia.month)[1])
        return periodo, inicio, fin
    if periodo == "trimestre":
        mes_inicio = ((fecha_referencia.month - 1) // 3) * 3 + 1
        inicio = date(fecha_referencia.year, mes_inicio, 1)
        mes_fin = mes_inicio + 2
        fin = date(fecha_referencia.year, mes_fin, calendar.monthrange(fecha_referencia.year, mes_fin)[1])
        return periodo, inicio, fin
    if periodo == "semestre":
        mes_inicio = 1 if fecha_referencia.month <= 6 else 7
        inicio = date(fecha_referencia.year, mes_inicio, 1)
        mes_fin = mes_inicio + 5
        fin = date(fecha_referencia.year, mes_fin, calendar.monthrange(fecha_referencia.year, mes_fin)[1])
        return periodo, inicio, fin
    return periodo, date(fecha_referencia.year, 1, 1), date(fecha_referencia.year, 12, 31)


@login_required
def reporte_retenciones_pagos(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if empresa.slug != "digital_planning":
        raise Http404("Este reporte solo esta habilitado para Digital Planning.")

    hoy = timezone.localdate()
    try:
        fecha_referencia = date.fromisoformat(request.GET.get("fecha", ""))
    except (TypeError, ValueError):
        fecha_referencia = hoy

    periodo, fecha_desde, fecha_hasta = _rango_reporte_retenciones(
        request.GET.get("periodo", "mes"),
        fecha_referencia,
        request.GET.get("fecha_desde", "").strip(),
        request.GET.get("fecha_hasta", "").strip(),
    )
    pagos = (
        PagoFactura.objects.filter(
            anulado=False,
            factura__empresa=empresa,
            fecha__range=(fecha_desde, fecha_hasta),
        )
        .exclude(factura__estado="anulada")
        .filter(Q(retencion_isr__gt=0) | Q(retencion_isv__gt=0))
        .select_related("factura", "factura__cliente", "cuenta_financiera", "cajero")
        .order_by("-fecha", "-id")
    )
    agregados = pagos.aggregate(
        cobrado=Sum("monto"),
        retencion_isr=Sum("retencion_isr"),
        retencion_isv=Sum("retencion_isv"),
    )
    resumen = {
        "cobrado": agregados["cobrado"] or Decimal("0.00"),
        "retencion_isr": agregados["retencion_isr"] or Decimal("0.00"),
        "retencion_isv": agregados["retencion_isv"] or Decimal("0.00"),
        "cantidad": pagos.count(),
    }
    resumen["total_retenciones"] = resumen["retencion_isr"] + resumen["retencion_isv"]
    resumen["total_aplicado"] = resumen["cobrado"] + resumen["total_retenciones"]

    resumen_diario = []
    for item in (
        pagos.values("fecha")
        .annotate(
            cobrado=Sum("monto"),
            retencion_isr=Sum("retencion_isr"),
            retencion_isv=Sum("retencion_isv"),
            operaciones=Count("id"),
        )
        .order_by("fecha")
    ):
        item["total_retenciones"] = (item["retencion_isr"] or Decimal("0.00")) + (item["retencion_isv"] or Decimal("0.00"))
        resumen_diario.append(item)

    return render(request, "facturacion/reporte_retenciones_pagos.html", {
        "empresa": empresa,
        "pagos": pagos[:500],
        "resumen": resumen,
        "resumen_diario": resumen_diario,
        "periodo": periodo,
        "fecha_referencia": fecha_referencia,
        "fecha_desde": fecha_desde,
        "fecha_hasta": fecha_hasta,
    })


@login_required
def dashboard_bi_facturacion(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    facturas = _filtrar_facturas_reporte(empresa, request.GET)
    bi_interno = _construir_bi_interno_facturacion(
        _preparar_facturas_para_reporte(facturas)
    )

    hoy = timezone.localdate()
    inicio_mes_actual = date(hoy.year, hoy.month, 1)
    if hoy.month == 1:
        inicio_mes_anterior = date(hoy.year - 1, 12, 1)
    else:
        inicio_mes_anterior = date(hoy.year, hoy.month - 1, 1)

    facturas_emitidas = facturas.exclude(estado="anulada")
    facturas_mes_actual = facturas_emitidas.filter(fecha_emision__gte=inicio_mes_actual)
    facturas_mes_anterior = facturas_emitidas.filter(
        fecha_emision__year=inicio_mes_anterior.year,
        fecha_emision__month=inicio_mes_anterior.month,
    )

    total_actual = facturas_mes_actual.aggregate(total=Sum("total"))["total"] or Decimal("0.00")
    total_anterior = facturas_mes_anterior.aggregate(total=Sum("total"))["total"] or Decimal("0.00")
    docs_actual = facturas_mes_actual.count()
    docs_anterior = facturas_mes_anterior.count()
    saldo_total = sum((factura.saldo_pendiente for factura in facturas_emitidas), Decimal("0.00"))
    cobrado_total = sum(
        ((factura.total or Decimal("0.00")) - factura.saldo_pendiente for factura in facturas_emitidas),
        Decimal("0.00"),
    )
    ticket_promedio = (total_actual / docs_actual) if docs_actual else Decimal("0.00")
    tasa_cobro = (cobrado_total / (cobrado_total + saldo_total) * Decimal("100.00")) if (cobrado_total + saldo_total) else Decimal("0.00")

    docs_pagados_actual = facturas_mes_actual.filter(estado_pago="pagado").count()
    docs_pagados_anterior = facturas_mes_anterior.filter(estado_pago="pagado").count()
    pagos_visibles = PagoFactura.objects.filter(factura__in=facturas_emitidas, anulado=False).select_related(
        "cuenta_financiera",
        "factura__cliente",
    )

    cobradores_qs = (
        pagos_visibles
        .values("cajero__username")
        .annotate(total=Sum("monto"), operaciones=Count("id"))
        .order_by("-total")[:6]
    )
    cobranza_por_cajero = []
    max_cajero = Decimal("0.00")
    for item in cobradores_qs:
        total_cajero = item["total"] or Decimal("0.00")
        max_cajero = max(max_cajero, total_cajero)
        cobranza_por_cajero.append(
            {
                "nombre": item["cajero__username"] or "Sin cajero",
                "total": total_cajero,
                "operaciones": item["operaciones"],
            }
        )
    for item in cobranza_por_cajero:
        item["ancho"] = float((item["total"] / max_cajero) * 100) if max_cajero else 0

    ventas_por_vendedor_qs = (
        facturas_emitidas.values("vendedor__username")
        .annotate(total=Sum("total"), documentos=Count("id"))
        .order_by("-total")[:6]
    )
    ventas_por_vendedor = []
    max_vendedor = Decimal("0.00")
    for item in ventas_por_vendedor_qs:
        total_vendedor = item["total"] or Decimal("0.00")
        max_vendedor = max(max_vendedor, total_vendedor)
        ventas_por_vendedor.append(
            {
                "nombre": item["vendedor__username"] or "Sin vendedor",
                "total": total_vendedor,
                "documentos": item["documentos"],
            }
        )
    for item in ventas_por_vendedor:
        item["ancho"] = float((item["total"] / max_vendedor) * 100) if max_vendedor else 0

    ingresos_por_banco_qs = (
        pagos_visibles.filter(cuenta_financiera__isnull=False)
        .values("cuenta_financiera__nombre", "cuenta_financiera__tipo")
        .annotate(total=Sum("monto"), operaciones=Count("id"))
        .order_by("-total")[:6]
    )
    ingresos_por_banco = []
    max_banco = Decimal("0.00")
    for item in ingresos_por_banco_qs:
        total_banco = item["total"] or Decimal("0.00")
        max_banco = max(max_banco, total_banco)
        ingresos_por_banco.append(
            {
                "nombre": item["cuenta_financiera__nombre"] or "Sin cuenta",
                "tipo": item["cuenta_financiera__tipo"] or "sin_tipo",
                "total": total_banco,
                "operaciones": item["operaciones"],
            }
        )
    for item in ingresos_por_banco:
        item["ancho"] = float((item["total"] / max_banco) * 100) if max_banco else 0

    clientes_con_saldo_map = {}
    hoy_control = timezone.localdate()
    for factura in facturas_emitidas:
        saldo = factura.saldo_pendiente
        fecha_control = factura.fecha_vencimiento or factura.fecha_emision
        if saldo <= 0 or not fecha_control or fecha_control >= hoy_control:
            continue
        nombre = factura.cliente.nombre if factura.cliente_id else "Cliente sin nombre"
        bucket = clientes_con_saldo_map.setdefault(
            nombre,
            {
                "nombre": nombre,
                "saldo": Decimal("0.00"),
                "documentos": 0,
                "fecha_mas_antigua": fecha_control,
            },
        )
        bucket["saldo"] += saldo
        bucket["documentos"] += 1
        if fecha_control < bucket["fecha_mas_antigua"]:
            bucket["fecha_mas_antigua"] = fecha_control
    clientes_con_saldo_vencido = sorted(
        clientes_con_saldo_map.values(),
        key=lambda item: item["saldo"],
        reverse=True,
    )[:6]
    max_vencido = max((item["saldo"] for item in clientes_con_saldo_vencido), default=Decimal("0.00"))
    for item in clientes_con_saldo_vencido:
        item["dias_vencido"] = (hoy_control - item["fecha_mas_antigua"]).days
        item["ancho"] = float((item["saldo"] / max_vencido) * 100) if max_vencido else 0

    inicio_serie = date(hoy.year, hoy.month, 1) - timedelta(days=150)
    facturado_por_mes = {
        item["periodo"].date() if hasattr(item["periodo"], "date") else item["periodo"]: item["total"]
        for item in (
            facturas_emitidas.filter(fecha_emision__gte=inicio_serie)
            .annotate(periodo=TruncMonth("fecha_emision"))
            .values("periodo")
            .annotate(total=Sum("total"))
            .order_by("periodo")
        )
    }
    cobrado_por_mes = {
        item["periodo"].date() if hasattr(item["periodo"], "date") else item["periodo"]: item["total"]
        for item in (
            pagos_visibles.filter(fecha__gte=inicio_serie)
            .annotate(periodo=TruncMonth("fecha"))
            .values("periodo")
            .annotate(total=Sum("monto"))
            .order_by("periodo")
        )
    }
    periodos_mensuales = sorted(set(facturado_por_mes.keys()) | set(cobrado_por_mes.keys()))
    comparativo_cobro = []
    max_comparativo = Decimal("0.00")
    for periodo in periodos_mensuales:
        facturado = facturado_por_mes.get(periodo) or Decimal("0.00")
        cobrado = cobrado_por_mes.get(periodo) or Decimal("0.00")
        max_comparativo = max(max_comparativo, facturado, cobrado)
        comparativo_cobro.append(
            {
                "periodo": periodo,
                "facturado": facturado,
                "cobrado": cobrado,
            }
        )
    for item in comparativo_cobro:
        item["ancho_facturado"] = float((item["facturado"] / max_comparativo) * 100) if max_comparativo else 0
        item["ancho_cobrado"] = float((item["cobrado"] / max_comparativo) * 100) if max_comparativo else 0

    total_base_15 = Decimal("0.00")
    total_base_18 = Decimal("0.00")
    total_exento = Decimal("0.00")
    total_exonerado = Decimal("0.00")
    total_isv_15 = Decimal("0.00")
    total_isv_18 = Decimal("0.00")
    for factura in facturas_emitidas:
        resumen = factura.resumen_fiscal()
        total_base_15 += Decimal(str(resumen.get("base_15", 0) or 0))
        total_base_18 += Decimal(str(resumen.get("base_18", 0) or 0))
        total_exento += Decimal(str(resumen.get("base_exento", 0) or 0))
        total_exonerado += Decimal(str(resumen.get("base_exonerado", 0) or 0))
        total_isv_15 += Decimal(str(resumen.get("isv_15", 0) or 0))
        total_isv_18 += Decimal(str(resumen.get("isv_18", 0) or 0))
    mezcla_impuestos = [
        {"etiqueta": "Base 15%", "total": total_base_15, "color": "#2968f2"},
        {"etiqueta": "Base 18%", "total": total_base_18, "color": "#14b8a6"},
        {"etiqueta": "Exento", "total": total_exento, "color": "#8b5cf6"},
        {"etiqueta": "Exonerado", "total": total_exonerado, "color": "#f59e0b"},
        {"etiqueta": "ISV 15%", "total": total_isv_15, "color": "#ef4444"},
        {"etiqueta": "ISV 18%", "total": total_isv_18, "color": "#0f766e"},
    ]
    total_impuestos_visual = sum((item["total"] for item in mezcla_impuestos), Decimal("0.00"))
    for item in mezcla_impuestos:
        item["porcentaje"] = float((item["total"] / total_impuestos_visual) * 100) if total_impuestos_visual else 0

    color_map = {
        "Pagado": "#22c55e",
        "Parcial": "#f59e0b",
        "Pendiente": "#ef4444",
    }
    total_estado = sum((item["total"] for item in bi_interno["estado_cobro"]), Decimal("0.00"))
    acumulado = 0
    segmentos = []
    for item in bi_interno["estado_cobro"]:
        porcentaje = float((item["total"] / total_estado) * 100) if total_estado else 0
        inicio = acumulado
        acumulado += porcentaje
        segmentos.append(
            {
                "etiqueta": item["etiqueta"],
                "color": color_map.get(item["etiqueta"], "#2968f2"),
                "inicio": inicio,
                "fin": acumulado,
                "porcentaje": porcentaje,
                "total": item["total"],
                "cantidad": item["cantidad"],
            }
        )
    donut_background = "conic-gradient(" + ", ".join(
        f"{segmento['color']} {segmento['inicio']:.2f}% {segmento['fin']:.2f}%"
        for segmento in segmentos
    ) + ")" if segmentos else "conic-gradient(#dbe7f8 0% 100%)"

    contexto = {
        "empresa": empresa,
        "facturas": facturas,
        "clientes": Cliente.objects.filter(empresa=empresa),
        "bi_interno": bi_interno,
        "kpis_bi": {
            "total_actual": total_actual,
            "total_anterior": total_anterior,
            "variacion_total": _calcular_variacion_porcentual(total_actual, total_anterior),
            "docs_actual": docs_actual,
            "docs_anterior": docs_anterior,
            "variacion_docs": _calcular_variacion_porcentual(Decimal(docs_actual), Decimal(docs_anterior)),
            "docs_pagados_actual": docs_pagados_actual,
            "docs_pagados_anterior": docs_pagados_anterior,
            "variacion_pagados": _calcular_variacion_porcentual(Decimal(docs_pagados_actual), Decimal(docs_pagados_anterior)),
            "ticket_promedio": ticket_promedio,
            "saldo_total": saldo_total,
            "cobrado_total": cobrado_total,
            "tasa_cobro": tasa_cobro,
        },
        "ventas_por_vendedor": ventas_por_vendedor,
        "cobranza_por_cajero": cobranza_por_cajero,
        "ingresos_por_banco": ingresos_por_banco,
        "clientes_con_saldo_vencido": clientes_con_saldo_vencido,
        "comparativo_cobro": comparativo_cobro,
        "mezcla_impuestos": mezcla_impuestos,
        "total_impuestos_visual": total_impuestos_visual,
        "estado_cobro_segmentos": segmentos,
        "estado_cobro_donut": donut_background,
        "inicio_mes_actual": inicio_mes_actual,
        "inicio_mes_anterior": inicio_mes_anterior,
    }
    return render(request, "facturacion/dashboard_bi_facturacion.html", contexto)


@login_required
def configuracion_power_bi_reportes(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)

    if not request.user.is_superuser and not request.user.puede_acceder_empresa(empresa):
        messages.error(request, "No puedes configurar Power BI para otra empresa.")
        return redirect("reportes_facturacion", empresa_slug=empresa.slug)

    if not _puede_configurar_power_bi(request.user):
        messages.error(request, "Solo un administrador puede configurar el dashboard BI de esta empresa.")
        return redirect("reportes_facturacion", empresa_slug=empresa.slug)

    configuracion, _ = ConfiguracionPowerBIEmpresa.objects.get_or_create(empresa=empresa)
    form = ConfiguracionPowerBIForm(request.POST or None, instance=configuracion)

    if request.method == "POST" and form.is_valid():
        configuracion = form.save(commit=False)
        configuracion.empresa = empresa
        configuracion.save()
        messages.success(request, "Configuracion Power BI actualizada correctamente.")
        return redirect("reportes_facturacion", empresa_slug=empresa.slug)

    return render(request, "facturacion/configuracion_power_bi.html", {
        "empresa": empresa,
        "form": form,
        "configuracion_power_bi": configuracion,
    })


@login_required
def reporte_ingresos_bancos(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(empresa)
    if not config_avanzada.usa_reporte_bancos:
        messages.error(request, "El reporte bancario no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)

    fecha_desde = request.GET.get("fecha_desde", "").strip()
    fecha_hasta = request.GET.get("fecha_hasta", "").strip()
    cuenta_id = request.GET.get("cuenta", "").strip()
    metodo = request.GET.get("metodo", "").strip()

    pagos = (
        PagoFactura.objects.filter(
            anulado=False,
            factura__empresa=empresa,
            cuenta_financiera__isnull=False,
        )
        .select_related("factura", "factura__cliente", "cuenta_financiera")
        .order_by("-fecha", "-id")
    )

    if fecha_desde:
        pagos = pagos.filter(fecha__gte=fecha_desde)
    if fecha_hasta:
        pagos = pagos.filter(fecha__lte=fecha_hasta)
    if cuenta_id:
        pagos = pagos.filter(cuenta_financiera_id=cuenta_id)
    if metodo:
        pagos = pagos.filter(metodo=metodo)

    cuentas_financieras = CuentaFinanciera.objects.filter(
        empresa=empresa,
        activa=True
    ).order_by("tipo", "nombre")
    resumen_cuentas = []
    for cuenta in cuentas_financieras:
        pagos_cuenta = pagos.filter(cuenta_financiera=cuenta)
        total_cuenta = pagos_cuenta.aggregate(total=Sum("monto"))["total"] or Decimal("0.00")
        if total_cuenta:
            resumen_cuentas.append({
                "cuenta": cuenta,
                "total": total_cuenta,
                "cantidad": pagos_cuenta.count(),
            })

    resumen = {
        "total_ingresado": pagos.aggregate(total=Sum("monto"))["total"] or Decimal("0.00"),
        "cantidad_pagos": pagos.count(),
        "transferencias": pagos.filter(metodo="transferencia").aggregate(total=Sum("monto"))["total"] or Decimal("0.00"),
        "tarjetas": pagos.filter(metodo="tarjeta").aggregate(total=Sum("monto"))["total"] or Decimal("0.00"),
    }

    return render(request, "facturacion/reporte_ingresos_bancos.html", {
        "empresa": empresa,
        "pagos": pagos[:250],
        "cuentas_financieras": cuentas_financieras,
        "resumen_cuentas": resumen_cuentas,
        "resumen": resumen,
        "fecha_desde": fecha_desde,
        "fecha_hasta": fecha_hasta,
        "cuenta_id": cuenta_id,
        "metodo": metodo,
        "metodos_pago": PagoFactura.METODOS,
    })


@login_required
def cierres_caja(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_usa_cierre_caja(empresa):
        messages.error(request, "El cierre de caja no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)

    fecha = _fecha_caja_desde_parametro(request.POST.get("fecha") or request.GET.get("fecha") or timezone.localdate())
    turno = request.POST.get("turno") or request.GET.get("turno") or "general"

    pagos_usuario = _preparar_pagos_caja(
        PagoFactura.objects.filter(
            anulado=False,
            factura__empresa=empresa,
            cajero=request.user,
            fecha=fecha,
        ).select_related("factura", "factura__cliente", "cuenta_financiera"),
        empresa=empresa,
    )

    desglose_caja = {
        metodo: _desglose_metodo_caja(pagos_usuario, metodo)
        for metodo, _etiqueta in PagoFactura.METODOS
    }

    efectivo_sistema = desglose_caja["efectivo"]["neto"]
    tarjeta_sistema = desglose_caja["tarjeta"]["neto"]
    transferencia_sistema = desglose_caja["transferencia"]["neto"]
    aperturas_caja = sum(1 for pago in pagos_usuario if pago.metodo == "efectivo" and not pago.anulacion_no_suma_caja)

    if request.method == "POST":
        def leer_decimal(nombre, valor_sistema):
            valor = request.POST.get(nombre, "").strip()
            if not valor:
                return valor_sistema
            return Decimal(valor)

        try:
            efectivo_reportado = leer_decimal("efectivo_reportado", efectivo_sistema)
            tarjeta_reportado = leer_decimal("tarjeta_reportado", tarjeta_sistema)
            transferencia_reportado = leer_decimal("transferencia_reportado", transferencia_sistema)
        except InvalidOperation:
            messages.error(request, "Revisa los montos reportados antes de cerrar caja.")
        else:
            CierreCaja.objects.update_or_create(
                empresa=empresa,
                cajero=request.user,
                fecha=fecha,
                turno=turno,
                defaults={
                    "efectivo_sistema": efectivo_sistema,
                    "tarjeta_sistema": tarjeta_sistema,
                    "transferencia_sistema": transferencia_sistema,
                    "efectivo_reportado": efectivo_reportado,
                    "tarjeta_reportado": tarjeta_reportado,
                    "transferencia_reportado": transferencia_reportado,
                    "observacion": request.POST.get("observacion", "").strip(),
                    "estado": "cerrado",
                },
            )
            messages.success(request, "Cierre de caja registrado correctamente.")
            return redirect(f"{request.path}?fecha={fecha.isoformat()}&turno={turno}")

    puede_ver_historial = _puede_ver_historial_cierres(request, empresa)
    cierres = (
        CierreCaja.objects.filter(empresa=empresa).select_related("cajero")[:60]
        if puede_ver_historial
        else CierreCaja.objects.none()
    )
    resumen = {
        "efectivo_sistema": efectivo_sistema,
        "tarjeta_sistema": tarjeta_sistema,
        "transferencia_sistema": transferencia_sistema,
        "total_sistema": efectivo_sistema + tarjeta_sistema + transferencia_sistema,
        "pagos": len(pagos_usuario),
        "anulaciones": sum(1 for pago in pagos_usuario if pago.anulacion_no_suma_caja),
        "aperturas_caja": aperturas_caja,
        "desglose_caja": desglose_caja,
    }

    return render(request, "facturacion/cierres_caja.html", {
        "empresa": empresa,
        "fecha": fecha.isoformat(),
        "turno": turno,
        "turnos": CierreCaja.TURNOS,
        "pagos_usuario": pagos_usuario[:120],
        "cierres": cierres,
        "resumen": resumen,
        "puede_ver_historial": puede_ver_historial,
    })


@login_required
def ver_cierre_caja(request, empresa_slug, cierre_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_usa_cierre_caja(empresa):
        messages.error(request, "El cierre de caja no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)
    if not _puede_ver_historial_cierres(request, empresa):
        messages.error(request, "Solo los administradores pueden consultar el historial de cierres.")
        return redirect("cierres_caja", empresa_slug=empresa.slug)

    cierre = get_object_or_404(
        CierreCaja.objects.select_related("cajero", "empresa"),
        id=cierre_id,
        empresa=empresa,
    )
    pagos = _preparar_pagos_caja(
        PagoFactura.objects.filter(
            anulado=False,
            factura__empresa=empresa,
            cajero=cierre.cajero,
            fecha=cierre.fecha,
        )
        .select_related("factura", "factura__cliente", "cuenta_financiera")
        .order_by("metodo", "factura__numero_factura", "id"),
        empresa=empresa,
    )

    resumen_metodos = []
    for metodo, etiqueta in PagoFactura.METODOS:
        pagos_metodo = [pago for pago in pagos if pago.metodo == metodo]
        resumen_metodos.append({
            "metodo": etiqueta,
            "cantidad": len(pagos_metodo),
            "total": _total_neto_caja(pagos_metodo),
        })
    aperturas_caja = sum(1 for pago in pagos if pago.metodo == "efectivo" and not pago.anulacion_no_suma_caja)

    return render(request, "facturacion/ver_cierre_caja.html", {
        "empresa": empresa,
        "cierre": cierre,
        "pagos": pagos,
        "resumen_metodos": resumen_metodos,
        "aperturas_caja": aperturas_caja,
    })


@login_required
def resumen_diario_caja(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if not _empresa_usa_cierre_caja(empresa):
        messages.error(request, "El resumen diario de caja no esta activo para esta empresa.")
        return redirect("facturacion_dashboard", empresa_slug=empresa.slug)
    if not _puede_ver_historial_cierres(request, empresa):
        messages.error(request, "Solo los administradores pueden consultar el resumen e historial de cierres.")
        return redirect("cierres_caja", empresa_slug=empresa.slug)

    fecha = _fecha_caja_desde_parametro(request.GET.get("fecha") or timezone.localdate())
    pagos = _preparar_pagos_caja(
        PagoFactura.objects.filter(factura__empresa=empresa, fecha=fecha, anulado=False)
        .select_related("factura", "factura__cliente", "cuenta_financiera", "cajero")
        .order_by("cajero__username", "metodo", "factura__numero_factura", "id"),
        empresa=empresa,
    )
    cierres = (
        CierreCaja.objects.filter(empresa=empresa, fecha=fecha)
        .select_related("cajero")
        .order_by("cajero__username", "turno")
    )

    resumen_metodos = []
    for metodo, etiqueta in PagoFactura.METODOS:
        pagos_metodo = [pago for pago in pagos if pago.metodo == metodo]
        resumen_metodos.append({
            "metodo": etiqueta,
            "cantidad": len(pagos_metodo),
            "total": _total_neto_caja(pagos_metodo),
        })

    resumen_cajeros = []
    for cajero_id in sorted({pago.cajero_id for pago in pagos}, key=lambda value: value or 0):
        pagos_cajero = [pago for pago in pagos if pago.cajero_id == cajero_id]
        cajero = pagos_cajero[0].cajero if pagos_cajero else None
        resumen_cajeros.append({
            "cajero": cajero,
            "cantidad": len(pagos_cajero),
            "aperturas_caja": sum(1 for pago in pagos_cajero if pago.metodo == "efectivo" and not pago.anulacion_no_suma_caja),
            "total": _total_neto_caja(pagos_cajero),
            "cierres": cierres.filter(cajero_id=cajero_id),
        })

    resumen_cuentas = []
    for cuenta_id in sorted({pago.cuenta_financiera_id for pago in pagos if pago.cuenta_financiera_id}):
        pagos_cuenta = [pago for pago in pagos if pago.cuenta_financiera_id == cuenta_id]
        cuenta = pagos_cuenta[0].cuenta_financiera if pagos_cuenta else None
        resumen_cuentas.append({
            "cuenta": cuenta,
            "cantidad": len(pagos_cuenta),
            "total": _total_neto_caja(pagos_cuenta),
        })

    resumen = {
        "total": _total_neto_caja(pagos),
        "pagos": len(pagos),
        "anulaciones": sum(1 for pago in pagos if pago.anulacion_no_suma_caja),
        "facturas": len({pago.factura_id for pago in pagos}),
        "aperturas_caja": sum(1 for pago in pagos if pago.metodo == "efectivo" and not pago.anulacion_no_suma_caja),
        "cierres": cierres.count(),
        "total_cerrado": sum((cierre.total_reportado for cierre in cierres), Decimal("0.00")),
        "diferencia_cierres": sum((cierre.diferencia for cierre in cierres), Decimal("0.00")),
    }

    return render(request, "facturacion/resumen_diario_caja.html", {
        "empresa": empresa,
        "fecha": fecha.isoformat(),
        "pagos": pagos[:300],
        "cierres": cierres,
        "resumen": resumen,
        "resumen_metodos": resumen_metodos,
        "resumen_cajeros": resumen_cajeros,
        "resumen_cuentas": resumen_cuentas,
    })


# =====================================================
# REPORTES CXC
# =====================================================

@login_required
def reporte_cxc(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    from .mobile_cxc import autorizar_cxc_app, es_cxc_app, render_cxc_app, validar_relaciones_cxc_app
    modo_app = es_cxc_app(request, empresa)
    if modo_app:
        autorizar_cxc_app(request, empresa)
        validar_relaciones_cxc_app(empresa)
    contexto = _construir_reporte_cxc(empresa, request.GET)
    contexto["empresa"] = empresa
    if modo_app:
        return render_cxc_app(request, empresa, contexto)
    return render(request, "facturacion/reporte_cxc_premium.html", contexto)


@login_required
def reporte_cxp(request, empresa_slug):
    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    compras = (
        CompraInventario.objects.filter(empresa=empresa, estado='aplicada')
        .select_related('proveedor')
        .prefetch_related('pagos_compra', 'lineas')
        .order_by('fecha_documento', 'id')
    )
    comisiones = (
        PagoFactura.objects.filter(
            anulado=False,
            factura__empresa=empresa,
            monto_comision__gt=0,
            proveedor_comision__isnull=False,
        )
        .exclude(factura__estado='anulada')
        .select_related('factura', 'factura__cliente', 'proveedor_comision')
        .prefetch_related('pagos_comision_proveedor')
        .order_by('fecha', 'id')
    )

    hoy = date.today()
    proveedor_id = request.GET.get("proveedor")
    proveedor_key = request.GET.get("proveedor_key", "").strip()
    q = request.GET.get("q", "").strip()

    data = {}
    compras_pendientes_proveedor = None
    comisiones_pendientes_proveedor = []
    proveedor_seleccionado = None
    proveedor_resumen = None
    proveedor_nombre_seleccionado = ""
    total_cxp = Decimal('0.00')

    for compra in compras:
        saldo = compra.saldo_pendiente
        if saldo <= 0:
            continue

        total_cxp += saldo
        proveedor = compra.proveedor
        nombre = (proveedor.nombre if proveedor else (compra.proveedor_nombre or "Proveedor sin nombre")).strip()
        llave = f"proveedor-{proveedor.id}" if proveedor else f"manual-{slugify(nombre)}"
        dias = (hoy - compra.fecha_control_cxp).days

        if llave not in data:
            data[llave] = {
                "llave": llave,
                "proveedor": proveedor,
                "nombre": nombre,
                "0_30": Decimal('0.00'),
                "31_60": Decimal('0.00'),
                "61_90": Decimal('0.00'),
                "90_mas": Decimal('0.00'),
                "total": Decimal('0.00'),
            }

        if dias <= 30:
            data[llave]["0_30"] += saldo
        elif dias <= 60:
            data[llave]["31_60"] += saldo
        elif dias <= 90:
            data[llave]["61_90"] += saldo
        else:
            data[llave]["90_mas"] += saldo

        data[llave]["total"] += saldo

    for comision in comisiones:
        saldo = comision.saldo_comision_pendiente
        if saldo <= 0:
            continue
        total_cxp += saldo
        proveedor = comision.proveedor_comision
        nombre = proveedor.nombre.strip()
        llave = f"proveedor-{proveedor.id}"
        dias = (hoy - comision.fecha).days
        if llave not in data:
            data[llave] = {
                "llave": llave,
                "proveedor": proveedor,
                "nombre": nombre,
                "0_30": Decimal('0.00'),
                "31_60": Decimal('0.00'),
                "61_90": Decimal('0.00'),
                "90_mas": Decimal('0.00'),
                "total": Decimal('0.00'),
            }
        if dias <= 30:
            data[llave]["0_30"] += saldo
        elif dias <= 60:
            data[llave]["31_60"] += saldo
        elif dias <= 90:
            data[llave]["61_90"] += saldo
        else:
            data[llave]["90_mas"] += saldo
        data[llave]["total"] += saldo

    if proveedor_id:
        try:
            proveedor_id_int = int(proveedor_id)
            proveedor_seleccionado = get_object_or_404(Proveedor, cliente_contable__isnull=True, id=proveedor_id_int, empresa=empresa)
            proveedor_nombre_seleccionado = proveedor_seleccionado.nombre
            compras_pendientes_proveedor = [
                compra for compra in compras.filter(proveedor_id=proveedor_id_int)
                if compra.saldo_pendiente > 0
            ]
            comisiones_pendientes_proveedor = [
                comision for comision in comisiones.filter(proveedor_comision_id=proveedor_id_int)
                if comision.saldo_comision_pendiente > 0
            ]
            if compras_pendientes_proveedor or comisiones_pendientes_proveedor:
                fechas = [compra.fecha_control_cxp for compra in compras_pendientes_proveedor]
                fechas.extend(comision.fecha for comision in comisiones_pendientes_proveedor)
                proveedor_resumen = {
                    "compras": len(compras_pendientes_proveedor),
                    "comisiones": len(comisiones_pendientes_proveedor),
                    "obligaciones": len(compras_pendientes_proveedor) + len(comisiones_pendientes_proveedor),
                    "saldo_total": (
                        sum((compra.saldo_pendiente for compra in compras_pendientes_proveedor), Decimal('0.00'))
                        + sum((comision.saldo_comision_pendiente for comision in comisiones_pendientes_proveedor), Decimal('0.00'))
                    ),
                    "vencidas": sum(1 for compra in compras_pendientes_proveedor if compra.fecha_control_cxp < hoy),
                    "proxima_fecha": min(fechas),
                }
        except (TypeError, ValueError):
            proveedor_seleccionado = None
            compras_pendientes_proveedor = None
            proveedor_resumen = None
            proveedor_nombre_seleccionado = ""
    elif proveedor_key.startswith("manual-"):
        proveedor_nombre_seleccionado = proveedor_key.replace("manual-", "").replace("-", " ").strip()
        compras_pendientes_proveedor = [
            compra for compra in compras
            if compra.saldo_pendiente > 0
            and not compra.proveedor_id
            and slugify(compra.proveedor_nombre or "Proveedor sin nombre") == proveedor_key.replace("manual-", "")
        ]
        if compras_pendientes_proveedor:
            proveedor_nombre_seleccionado = compras_pendientes_proveedor[0].proveedor_nombre or proveedor_nombre_seleccionado
            proveedor_resumen = {
                "compras": len(compras_pendientes_proveedor),
                "saldo_total": sum((compra.saldo_pendiente for compra in compras_pendientes_proveedor), Decimal('0.00')),
                "vencidas": sum(1 for compra in compras_pendientes_proveedor if compra.fecha_control_cxp < hoy),
                "proxima_fecha": min((compra.fecha_control_cxp for compra in compras_pendientes_proveedor)),
            }

    data_lista = list(data.values())
    if q:
        data_lista = [
            item for item in data_lista
            if q.lower() in item["nombre"].lower()
        ]

    resumen = {
        "proveedores_con_saldo": len(data_lista),
        "total_cxp": total_cxp,
        "compras_pendientes": sum(1 for compra in compras if compra.saldo_pendiente > 0),
        "comisiones_pendientes": sum(1 for comision in comisiones if comision.saldo_comision_pendiente > 0),
    }
    resumen["obligaciones_pendientes"] = resumen["compras_pendientes"] + resumen["comisiones_pendientes"]

    return render(request, "facturacion/reporte_cxp_premium.html", {
        "empresa": empresa,
        "data": data_lista,
        "resumen": resumen,
        "proveedor_seleccionado": proveedor_seleccionado,
        "proveedor_nombre_seleccionado": proveedor_nombre_seleccionado,
        "proveedor_resumen": proveedor_resumen,
        "compras_pendientes_proveedor": compras_pendientes_proveedor,
        "comisiones_pendientes_proveedor": comisiones_pendientes_proveedor,
        "q": q,
        "proveedores_sugeridos": Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa).values_list('nombre', flat=True).distinct(),
    })


# =====================================================
# EXPORTAR EXCEL
# =====================================================

@login_required
def exportar_excel_reportes(request, empresa_slug):

    empresa = get_object_or_404(Empresa, slug=empresa_slug)
    if request.GET.get("reporte") == "cxc":
        contexto_cxc = _construir_reporte_cxc(empresa, request.GET)
        wb = Workbook()

        ws_resumen = wb.active
        ws_resumen.title = "Resumen CxC"
        ws_resumen["A1"] = f"EMPRESA: {empresa.nombre}"
        ws_resumen["A3"] = "REPORTE DE CUENTAS POR COBRAR"
        ws_resumen["A5"] = "Clientes con saldo"
        ws_resumen["B5"] = contexto_cxc["resumen"]["clientes_con_saldo"]
        ws_resumen["A6"] = "Facturas pendientes"
        ws_resumen["B6"] = contexto_cxc["resumen"]["facturas_pendientes"]
        ws_resumen["A7"] = "Total cartera HNL"
        ws_resumen["B7"] = float(contexto_cxc["resumen"]["total_cartera"])

        ws_cxc = wb.create_sheet("Antiguedad Cartera")
        ws_cxc.append(["Cliente", "0-30 HNL", "31-60 HNL", "61-90 HNL", "90+ HNL", "Total HNL"])
        for item in contexto_cxc["data"]:
            ws_cxc.append([
                item["cliente"].nombre,
                float(item["0_30"]),
                float(item["31_60"]),
                float(item["61_90"]),
                float(item["90_mas"]),
                float(item["total"]),
            ])

        ws_detalle = wb.create_sheet("Detalle Facturas")
        ws_detalle.append([
            "Cliente", "Factura", "Fecha", "Vencimiento", "Estado",
            "Total original", "Saldo original", "Moneda", "Tasa de cambio",
            "Total HNL", "Saldo HNL",
        ])
        for factura in contexto_cxc["facturas_con_saldo"]:
            ws_detalle.append([
                factura.cliente.nombre,
                factura.numero_factura or str(factura.id),
                str(factura.fecha_emision),
                str(factura.fecha_vencimiento or ""),
                factura.estado_pago,
                float(factura.total_documento_ajustado),
                float(factura.saldo_pendiente),
                factura.moneda,
                float(factura.reporte_tasa_cambio),
                float(factura.reporte_total_hnl),
                float(factura.reporte_saldo_hnl),
            ])

        for sheet in wb.worksheets:
            for col in sheet.columns:
                max_length = 0
                col_letter = col[0].column_letter
                for cell in col:
                    try:
                        if cell.value not in (None, ""):
                            max_length = max(max_length, len(str(cell.value)))
                    except Exception:
                        pass
                sheet.column_dimensions[col_letter].width = max_length + 3

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="Reporte_CxC.xlsx"'
        wb.save(response)
        return response

    facturas = _preparar_facturas_para_reporte(
        _filtrar_facturas_reporte(empresa, request.GET)
    )

    wb = Workbook()

    ws_resumen = wb.active
    ws_resumen.title = "Resumen Ejecutivo"

    total_facturado = sum((f.reporte_total_hnl for f in facturas), Decimal('0.00'))
    total_saldo = sum((f.reporte_saldo_hnl for f in facturas), Decimal('0.00'))
    total_cobrado = total_facturado - total_saldo
    porcentaje = (total_cobrado / total_facturado * 100) if total_facturado > 0 else 0

    ws_resumen["A1"] = f"EMPRESA: {empresa.nombre}"
    ws_resumen["A2"] = "Valores consolidados en lempiras; las facturas USD se convierten con la tasa guardada en cada documento."
    ws_resumen["A3"] = "INDICADORES CLAVE"

    data = [
        ("Total Facturado", total_facturado),
        ("Total Cobrado", total_cobrado),
        ("Total Pendiente", total_saldo),
        ("% Recuperación", round(porcentaje, 2)),
    ]

    row = 5
    for label, value in data:
        ws_resumen.cell(row=row, column=1, value=label).font = Font(bold=True)
        ws_resumen.cell(row=row, column=2, value=float(value))
        row += 1

    resumen_fiscal_hnl = [
        (
            "Importe gravado al 15% (subtotal)",
            sum((f.reporte_base_15_hnl for f in facturas), Decimal("0.00")),
        ),
        (
            "Importe gravado al 18% (subtotal)",
            sum((f.reporte_base_18_hnl for f in facturas), Decimal("0.00")),
        ),
        (
            "Importe exonerado",
            sum((f.reporte_base_exonerado_hnl for f in facturas), Decimal("0.00")),
        ),
        (
            "Importe exento",
            sum((f.reporte_base_exento_hnl for f in facturas), Decimal("0.00")),
        ),
    ]

    ws_fiscal = wb.create_sheet("Resumen Fiscal")
    ws_fiscal["A1"] = "RESUMEN FISCAL PARA DECLARACIÓN"
    ws_fiscal["A1"].font = Font(bold=True, color="FFFFFF", size=14)
    ws_fiscal["A1"].fill = PatternFill(start_color="1e2a38", fill_type="solid")
    ws_fiscal["A2"] = "Empresa"
    ws_fiscal["B2"] = empresa.nombre
    ws_fiscal["A3"] = "Moneda del resumen"
    ws_fiscal["B3"] = "Lempiras (HNL)"
    ws_fiscal["A4"] = "Nota"
    ws_fiscal["B4"] = "Las facturas USD se convirtieron con la tasa registrada en cada documento."
    ws_fiscal["A6"] = "Concepto"
    ws_fiscal["B6"] = "Importe HNL"
    for cell in ws_fiscal[6]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(start_color="247FE5", fill_type="solid")
    for fila, (concepto, importe) in enumerate(resumen_fiscal_hnl, start=7):
        ws_fiscal.cell(row=fila, column=1, value=concepto)
        celda_importe = ws_fiscal.cell(row=fila, column=2, value=float(importe))
        celda_importe.number_format = 'L. #,##0.00'
    ws_fiscal.column_dimensions["A"].width = 42
    ws_fiscal.column_dimensions["B"].width = 24

    ws_detalle = wb.create_sheet("Detalle Facturas")

    headers = [
        "Cliente", "Fecha", "Número",
        "Base 15%", "ISV 15%",
        "Base 18%", "ISV 18%",
        "Exento", "Exonerado",
        'Descuento',
        "Total", "Saldo", "Estado",
        "Moneda original", "Tasa de cambio",
        "Subtotal HNL", "Impuesto HNL", "Total HNL", "Saldo HNL"
    ]

    for col, h in enumerate(headers, 1):
        cell = ws_detalle.cell(row=1, column=col, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(start_color="1e2a38", fill_type="solid")

    row = 2

    for f in facturas:
        r = f.resumen_fiscal()


        descuento_total = Decimal(str(r.get("descuento_total", 0) or 0))

        ws_detalle.cell(row=row, column=1, value=f.cliente.nombre)
        ws_detalle.cell(row=row, column=2, value=str(f.fecha_emision))
        ws_detalle.cell(row=row, column=3, value=f.numero_factura)

        ws_detalle.cell(row=row, column=4, value=float(r["base_15"]))
        ws_detalle.cell(row=row, column=5, value=float(r["isv_15"]))
        ws_detalle.cell(row=row, column=6, value=float(r["base_18"]))
        ws_detalle.cell(row=row, column=7, value=float(r["isv_18"]))
        ws_detalle.cell(row=row, column=8, value=float(r["base_exento"]))
        ws_detalle.cell(row=row, column=9, value=float(r["base_exonerado"]))
        ws_detalle.cell(row=row, column=10, value=float(descuento_total))
        ws_detalle.cell(row=row, column=11, value=float(f.total_documento_ajustado))
        ws_detalle.cell(row=row, column=12, value=float(f.saldo_pendiente))
        ws_detalle.cell(row=row, column=13, value=f.estado if f.estado == "anulada" else f.estado_pago)
        ws_detalle.cell(row=row, column=14, value=f.moneda)
        ws_detalle.cell(row=row, column=15, value=float(f.reporte_tasa_cambio))
        ws_detalle.cell(row=row, column=16, value=float(f.reporte_subtotal_hnl))
        ws_detalle.cell(row=row, column=17, value=float(f.reporte_impuesto_hnl))
        ws_detalle.cell(row=row, column=18, value=float(f.reporte_total_hnl))
        ws_detalle.cell(row=row, column=19, value=float(f.reporte_saldo_hnl))

        row += 1

    ws_cliente = wb.create_sheet("Clientes")
    ws_cliente.append(["Cliente", "Total", "Saldo"])

    data_clientes = {}

    for f in facturas:
        c = f.cliente.nombre
        if c not in data_clientes:
            data_clientes[c] = {"total": 0, "saldo": 0}

        data_clientes[c]["total"] += f.reporte_total_hnl
        data_clientes[c]["saldo"] += f.reporte_saldo_hnl

    for c, v in data_clientes.items():
        ws_cliente.append([c, float(v["total"]), float(v["saldo"])])

    ws_cxc = wb.create_sheet("Cuentas por Cobrar")
    ws_cxc.append(["Cliente", "0-30", "31-60", "61-90", "90+", "Total"])

    hoy = date.today()
    aging = {}

    for f in facturas:
        saldo = f.reporte_saldo_hnl
        if saldo <= 0:
            continue

        cliente = f.cliente.nombre
        dias = (hoy - f.fecha_emision).days

        if cliente not in aging:
            aging[cliente] = {"0": 0, "30": 0, "60": 0, "90": 0, "total": 0}

        if dias <= 30:
            aging[cliente]["0"] += saldo
        elif dias <= 60:
            aging[cliente]["30"] += saldo
        elif dias <= 90:
            aging[cliente]["60"] += saldo
        else:
            aging[cliente]["90"] += saldo

        aging[cliente]["total"] += saldo

    for c, v in aging.items():
        ws_cxc.append([
            c,
            float(v["0"]),
            float(v["30"]),
            float(v["60"]),
            float(v["90"]),
            float(v["total"])
        ])

    ws_chart = wb.create_sheet("Gráficos")
    ws_chart["A1"] = "Facturación por Cliente"

    chart = BarChart()
    data_ref = Reference(ws_cliente, min_col=2, min_row=1, max_row=len(data_clientes) + 1)
    cats = Reference(ws_cliente, min_col=1, min_row=2, max_row=len(data_clientes) + 1)

    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats)

    ws_chart.add_chart(chart, "A3")

    for sheet in wb.worksheets:
        for col in sheet.columns:
            max_length = 0
            col_letter = col[0].column_letter

            for cell in col:
                try:
                    if cell.value:
                        max_length = max(max_length, len(str(cell.value)))
                except:
                    pass

            sheet.column_dimensions[col_letter].width = max_length + 3

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = "attachment; filename=Reporte_Financiero.xlsx"

    wb.save(response)
    return response
