"""Optional first-lot orchestration for new products in the four clinic APPs.

Product saving remains in its original view/transaction. Lot fields and stock
movements reuse the original inventory form and original atomic lot service.
There is no second catalog, inventory model or direct stock write here.
"""
from copy import deepcopy
from functools import wraps

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.shortcuts import get_object_or_404

from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES, permiso_facturacion_clinico_granular,
    rol_acciones_v3, rol_clinico_v2,
)
from core.read_only_permissions import rol_solo_lectura
from . import forms as original_forms
from .forms import RegistrarLoteInventarioForm
from .mobile_stock_operations import stock_disponible_app


INITIAL_LOT_MARKER = "app_initial_lot"
INITIAL_LOT_PREFIX = "initial_lot"
_LOT_ACTION = "inventario/farmaceutico/lotes/crear/"


def _campo_etapa_original():
    captura = getattr(original_forms, "CapturaLoteInventarioForm", None)
    if captura is not None and "etapa_solicitud" in captura.base_fields:
        return deepcopy(captura.base_fields["etapa_solicitud"])
    # Older original inventory forms have no stages. Their unchanged stage is 0.
    return forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class PrimerLoteProductoAppForm(RegistrarLoteInventarioForm):
    """Original lot validation, with a server-supplied newly created product."""
    etapa_solicitud = _campo_etapa_original()

    def __init__(self, *args, empresa, **kwargs):
        kwargs.setdefault("prefix", INITIAL_LOT_PREFIX)
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields.pop("producto")
        self.use_required_attribute = False
        self.fields["etapa_solicitud"].initial = getattr(
            getattr(self, "etapa_inventario", None), "pk", 0,
        ) or 0
        self.fields["cantidad"].label = "Cantidad inicial"
        for name, field in self.fields.items():
            field.widget.attrs["id"] = self[name].auto_id
            field.widget.attrs.pop("required", None)
            if getattr(field.widget, "input_type", None) == "date":
                field.widget.format = "%Y-%m-%d"

    def clean(self):
        cleaned = super().clean()
        expected = getattr(getattr(self, "etapa_inventario", None), "pk", 0) or 0
        submitted = cleaned.get("etapa_solicitud")
        if submitted is not None and submitted != expected:
            self.add_error("etapa_solicitud", "La etapa del inventario cambió. Vuelva a abrir el formulario antes de registrar la existencia inicial.")
        return cleaned


def solicita_lote_inicial_app(request):
    if request.method != "POST":
        return False
    values = request.POST.getlist(INITIAL_LOT_MARKER)
    if not values:
        return False
    if len(values) != 1 or values[0] not in {"0", "1"}:
        raise PermissionDenied("La opción de existencia inicial no es válida.")
    return values[0] == "1"


def campos_lote_inicial_app():
    return {INITIAL_LOT_MARKER, INITIAL_LOT_PREFIX + "-etapa_solicitud"} | {
        INITIAL_LOT_PREFIX + "-" + name
        for name in RegistrarLoteInventarioForm.base_fields if name != "producto"
    }


def puede_registrar_lote_inicial_app(request, empresa):
    from .mobile_product_management import gestion_productos_disponible_app
    from . import views

    if not gestion_productos_disponible_app(request, empresa)["crear"] or not stock_disponible_app(request, empresa):
        return False
    if not all(callable(getattr(views, name, None)) for name in (
        "_crear_lote_con_movimiento_inicial", "_agregar_error_validacion_lote",
        "_empresa_usa_inventario_por_lotes",
    )):
        return False
    usuario = request.user
    if rol_solo_lectura(usuario, empresa, "inventario"):
        return False
    if not (usuario.is_superuser or usuario.es_administrador_empresa):
        v3 = bool(rol_acciones_v3(usuario, empresa))
        if v3 or rol_clinico_v2(usuario, empresa):
            permiso = permiso_facturacion_clinico_granular(_LOT_ACTION, "POST", v3=v3)
            if permiso == "__denegar__" or (permiso and not usuario.tiene_permiso_erp(permiso, empresa)):
                return False
    return bool(views._empresa_usa_inventario_por_lotes(empresa))


def transaccion_primer_lote_app(view):
    """Hold the original Medical Spa stage lock before constructing its forms."""
    @wraps(view)
    def wrapped(request, empresa_slug, *args, **kwargs):
        if (empresa_slug not in EMPRESAS_CLINICAS_CON_ROLES
                or request.method != "POST"
                or request.GET.getlist("app") != ["1"]
                or not solicita_lote_inicial_app(request)):
            return view(request, empresa_slug, *args, **kwargs)
        from core.models import Empresa
        from .mobile_product_management import autorizar_gestion_producto_app
        from . import views

        empresa = get_object_or_404(Empresa, slug=empresa_slug)
        autorizar_gestion_producto_app(request, empresa, "crear")
        if not puede_registrar_lote_inicial_app(request, empresa):
            raise PermissionDenied("No tiene permiso para registrar la existencia inicial de este producto.")
        with transaction.atomic():
            if empresa.slug == getattr(views, "EMPRESA_CORTE_INVENTARIO", "medical_spa"):
                views.bloquear_empresas_contables([empresa.pk])
            return view(request, empresa_slug, *args, **kwargs)
    return wrapped


def preparar_lote_inicial_app(request, empresa, form):
    selected = solicita_lote_inicial_app(request)
    entered = bool(request.method == "POST" and any(
        str(request.POST.get(INITIAL_LOT_PREFIX + "-" + name, "")).strip()
        for name, field in RegistrarLoteInventarioForm.base_fields.items()
        if name != "producto" and not field.widget.is_hidden
    ))
    new_product = not bool(getattr(form.instance, "pk", None))
    available = bool(new_product and puede_registrar_lote_inicial_app(request, empresa))
    if (selected or entered) and not available:
        raise PermissionDenied("No tiene permiso para registrar la existencia inicial de este producto.")
    lot_form = PrimerLoteProductoAppForm(
        request.POST if selected or entered else None, empresa=empresa,
    ) if available else None
    if selected:
        expected = {lot_form.add_prefix(name) for name in lot_form.fields}
        sent = {name for name in request.POST if name.startswith(INITIAL_LOT_PREFIX + "-")}
        if sent - expected:
            raise PermissionDenied("El primer lote no admite esos campos.")
    form.mobile_initial_lot_available = available
    form.mobile_initial_lot_selected = selected
    form.mobile_initial_lot_form = lot_form
    form._mobile_initial_lot_unselected_draft = bool(entered and not selected)
    form._mobile_initial_lot_new_product = new_product
    return lot_form


def validar_lote_inicial_app(form):
    """Run after original product validation, and before saving any product."""
    if not getattr(form, "mobile_initial_lot_selected", False):
        if getattr(form, "_mobile_initial_lot_unselected_draft", False):
            form.add_error(None, "Completó datos del primer lote. Marque «Registrar producto con su primer lote» o borre esos datos antes de guardar sólo la ficha del producto.")
            return False
        return True
    lot_form = form.mobile_initial_lot_form
    valid = lot_form.is_valid()
    if not hasattr(form, "cleaned_data"):
        form.full_clean()
    data = form.cleaned_data
    for field, expected, message in (
        ("tipo_item", "producto", "La existencia inicial sólo corresponde a productos, no a servicios."),
        ("controla_inventario", True, "Active el control de inventario para registrar el primer lote."),
        ("activo", True, "El producto debe estar activo para registrar su existencia inicial."),
    ):
        if data.get(field) != expected and not form.has_error(field):
            form.add_error(field, message)
    legacy_stock = any(data.get(name) for _, name in getattr(form, "bodega_stock_fields", ()))
    if legacy_stock or data.get("lote_inicial") or data.get("vencimiento_lote_inicial"):
        form.add_error(None, "Use únicamente los campos de «Primer lote» para esta entrada; no combine cantidades o lotes del formulario anterior.")
    return bool(valid and not form.errors)


def guardar_lote_inicial_app(request, empresa, producto, form):
    """Save only the original lot movement, inside the original product atomic."""
    if not getattr(form, "mobile_initial_lot_selected", False):
        return None
    if (not solicita_lote_inicial_app(request)
            or not getattr(form, "_mobile_initial_lot_new_product", False)
            or not connection.in_atomic_block
            or not producto.pk or form.instance.pk != producto.pk
            or producto.empresa_id != empresa.pk):
        raise PermissionDenied("La existencia inicial debe guardarse junto al producto nuevo autorizado.")
    if not puede_registrar_lote_inicial_app(request, empresa):
        raise PermissionDenied("No tiene permiso para registrar la existencia inicial de este producto.")
    lot_form = form.mobile_initial_lot_form
    if not lot_form.is_valid() or form.errors:
        raise ValidationError("Revise los datos del producto y de su primer lote antes de guardar.")
    from . import views

    stage_reader = getattr(views, "etapa_actual_inventario", None)
    stage = stage_reader(empresa) if stage_reader is not None else None
    if (getattr(stage, "pk", 0) or 0) != lot_form.cleaned_data["etapa_solicitud"]:
        lot_form.add_error("etapa_solicitud", "La etapa del inventario cambió. Vuelva a abrir el formulario antes de guardar.")
        raise ValidationError("No se guardaron el producto ni el lote porque cambió la etapa del inventario.")
    datos = {name: value for name, value in lot_form.cleaned_data.items() if name != "etapa_solicitud"}
    datos["producto"] = producto
    try:
        return views._crear_lote_con_movimiento_inicial(empresa=empresa, datos=datos, usuario=request.user)
    except ValidationError as error:
        views._agregar_error_validacion_lote(lot_form, error)
        raise ValidationError("No se guardaron el producto ni el lote. Revise los datos de la existencia inicial.") from error
