"""Read-only deferred presentation for the four existing clinical PWAs.

The original agenda URL is deliberately retained so its middleware, source
company/device checks and existing app authorization run before these readers.
This module does not initialize catalogues, synchronize patients or save data.
"""
import logging
import re
import unicodedata
from urllib.parse import quote, unquote_to_bytes

from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers

from core.access import interfaz_clinica_activa
from core.clinical_permissions import datos_paciente_limitados, pacientes_solo_tarjetas
from clinica.models import Paciente
from facturacion.models import Factura, Producto, TipoImpuesto
from .models import CitaCliente


COMPANIES = frozenset({"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"})
PANELS = frozenset({"contacts", "patients", "products", "inventory", "invoices"})
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 50
_UNSET = object()
logger = logging.getLogger(__name__)


def enabled(company):
    return bool(company and company.slug in COMPANIES and interfaz_clinica_activa(company))


def lazy_request(request, company):
    # Invalid POST forms retain their complete original context and controls.
    return bool(request.method == "GET" and enabled(company))


def _json(payload, status=200):
    response = JsonResponse(payload, status=status)
    add_never_cache_headers(response)
    patch_vary_headers(response, ("Cookie", "X-Clinica-Panel-Query"))
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _error(code, status):
    return _json({"ok": False, "code": code}, status)


def _parameters(request):
    if request.method != "GET":
        raise ValueError("Only a read is allowed")
    if any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        raise ValueError("Repeated parameters")
    panel = request.GET.get("pwa_panel", "")
    if panel not in PANELS:
        raise ValueError("Invalid panel")
    allowed = {"pwa_panel", "page", "page_size"} if panel == "invoices" else {"pwa_panel"}
    if set(request.GET) - allowed:
        raise ValueError("Unknown parameter")
    encoded = request.META.get("HTTP_X_CLINICA_PANEL_QUERY", "")
    if (not isinstance(encoded, str) or len(encoded) > 3072 or not encoded.isascii()
            or panel != "invoices" and encoded
            or re.search(r"%(?![A-Fa-f0-9]{2})", encoded)):
        raise ValueError("Invalid search header")
    try:
        decoded = unquote_to_bytes(encoded).decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Invalid search header") from None
    if quote(decoded, safe="~!*'()-._") != encoded:
        raise ValueError("Noncanonical search header")
    q = decoded.strip()
    if len(decoded) > 200 or any(ord(character) < 32 or ord(character) == 127 for character in decoded):
        raise ValueError("Invalid query")
    page, page_size = 1, DEFAULT_PAGE_SIZE
    for name, default, maximum in (("page", 1, 1000000), ("page_size", DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)):
        raw = request.GET.get(name, str(default))
        if not raw.isascii() or not raw.isdecimal() or str(int(raw)) != raw or not 1 <= int(raw) <= maximum:
            raise ValueError("Invalid page")
        if name == "page":
            page = int(raw)
        else:
            page_size = int(raw)
    return panel, q, page, page_size


def panel_response(request, company, source_company):
    """Called only after the existing agenda view's original access guard."""
    if not enabled(company):
        return _error("not_found", 404)
    if request.method != "GET":
        response = _error("method_not_allowed", 405)
        response["Allow"] = "GET"
        return response
    try:
        if request.GET.get("pwa_panel") == "patients" and "directory" in request.GET:
            options = _patient_directory_parameters(request)
            data = patient_directory_payload(request, company, source_company, **options)
            response = _json({"ok": True, "company": company.slug, "panel": "patients", "data": data})
            patch_vary_headers(response, ("X-Clinica-Patient-Favorites",))
            return response
        panel, q, page, page_size = _parameters(request)
        if panel == "contacts":
            data = {"contacts": contacts_payload(request, company, source_company)}
        elif panel == "patients":
            data = {"patients": patients_payload(request, company, source_company)}
        elif panel == "products":
            # This is the same quick-product projection originally returned by
            # the app entry. It does not create a permission to save an invoice.
            data = {"products": quick_products_payload(company)}
        elif panel == "inventory":
            data = inventory_payload(request, company)
        else:
            data = invoices_payload(request, company, q=q, page=page, page_size=page_size)
        return _json({"ok": True, "company": company.slug, "panel": panel, "data": data})
    except ValueError:
        return _error("invalid_request", 400)
    except PermissionDenied:
        return _error("permission_denied", 403)
    except Http404:
        return _error("not_found", 404)
    except Exception as error:
        # Never log the query, contact data, rendered HTML or traceback locals.
        logger.error("clinical_pwa_panel_failed kind=%s", type(error).__name__)
        return _error("service_unavailable", 503)


def contacts_payload(request, company, source_company):
    from . import views as original

    if original._agenda_solo_consulta(request.user, company):
        raise PermissionDenied("The editor is not available")
    limited = datos_paciente_limitados(request.user, company)
    if limited and not request.user.tiene_permiso_erp("puede_ver_pacientes", company):
        # A selected existing contact remains in the entry's original context.
        # Sending/creating alone does not turn this reader into a directory.
        return []
    return [original._contacto_paciente_cita(patient, request.user, datos_limitados=limited)
            for patient in Paciente.objects.filter(empresa=source_company, activo=True).order_by("nombre")]


def patients_payload(request, company, source_company):
    from . import views as original

    limited = datos_paciente_limitados(request.user, company)
    cards_only = pacientes_solo_tarjetas(request.user, company)
    context = {"hospital_mia_app_premium": interfaz_clinica_activa(company),
               "pacientes_app_premium": bool(interfaz_clinica_activa(company) and not limited and not cards_only),
               "datos_paciente_limitados": limited, "solo_tarjetas_pacientes": cards_only}
    if limited or cards_only:
        # The original entry links these roles to their existing guarded mobile
        # directory instead of embedding full contact/clinical cards.
        return []
    return original._mobile_pwa_patients_payload(request, company, source_company, context, timezone.now())


PATIENT_FILTERS = frozenset({"todos", "recientes", "cita", "alertas", "restringidos", "favoritos", "frecuentes"})
_NO_ALLERGY_ALERT = frozenset({"no", "no aplica", "ninguna", "ninguno", "n/a", "na", "sin alergias", "no refiere"})


def patient_alert(es_alergico, alergias):
    """The original app-card alert rule, shared by filtering and projection."""
    text = (alergias or "").strip()
    return bool(es_alergico and (not text or text.casefold() not in _NO_ALLERGY_ALERT))


def _patient_directory_parameters(request):
    """Opt-in only; the original closed five-panel protocol stays unchanged."""
    allowed = {"pwa_panel", "directory", "page", "page_size", "patient_filter"}
    if request.method != "GET" or set(request.GET) - allowed or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        raise ValueError("Invalid directory request")
    if request.GET.get("directory") != "1":
        raise ValueError("Invalid directory mode")
    selected_filter = request.GET.get("patient_filter", "todos")
    if selected_filter not in PATIENT_FILTERS:
        raise ValueError("Invalid patient filter")
    encoded = request.META.get("HTTP_X_CLINICA_PANEL_QUERY", "")
    if not isinstance(encoded, str) or not encoded.isascii() or len(encoded) > 3072 or re.search(r"%(?![A-Fa-f0-9]{2})", encoded):
        raise ValueError("Invalid search header")
    try:
        decoded = unquote_to_bytes(encoded).decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Invalid search header") from None
    if (quote(decoded, safe="~!*'()-._") != encoded or len(decoded) > 200
            or any(ord(character) < 32 or ord(character) == 127 for character in decoded)):
        raise ValueError("Invalid search header")
    paging = {}
    for name, default, maximum in (("page", 1, 1000000), ("page_size", 40, MAX_PAGE_SIZE)):
        raw = request.GET.get(name, str(default))
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 7 or str(int(raw)) != raw or not 1 <= int(raw) <= maximum:
            raise ValueError("Invalid directory page")
        paging[name] = int(raw)
    favorites = request.META.get("HTTP_X_CLINICA_PATIENT_FAVORITES", "")
    if not isinstance(favorites, str) or not favorites.isascii() or len(favorites) > 6000 or (selected_filter != "favoritos" and favorites):
        raise ValueError("Invalid favorites header")
    values = favorites.split(",") if favorites else []
    if len(values) > 1024 or any(not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 9223372036854775807 for value in values):
        raise ValueError("Invalid favorites header")
    favorite_ids = [int(value) for value in values]
    if favorite_ids != sorted(set(favorite_ids)):
        raise ValueError("Noncanonical favorites header")
    return {"q": decoded.strip(), "selected_filter": selected_filter,
            "favorite_ids": favorite_ids, **paging}


def patient_agenda_metadata(company, source_company, identities, now, *, include_appointments=True):
    """Original mirror precedence and calendar counts over technical scalars.

    The canonical mapping still prefers shared client profile, then stripped
    casefolded identity, then an unambiguous stripped casefolded name. Source
    patients are indexed as scalar rows, not whole clinical records. Rich source
    records and the first upcoming appointment are loaded only for the DTO page.
    """
    if not identities:
        return {"agenda_ids": {}, "frequency": {}, "upcoming": {}}
    if company.pk == source_company.pk:
        agenda_ids = {row["id"]: row["id"] for row in identities}
    else:
        profiles, documents, names = {}, {}, {}
        for row in Paciente.objects.filter(empresa=source_company, activo=True).values(
                "id", "cliente__perfil_compartido_id", "identidad", "nombre").iterator(chunk_size=500):
            profile = row["cliente__perfil_compartido_id"]
            if profile:
                profiles[str(profile)] = row["id"]
            if row["identidad"]:
                documents[row["identidad"].strip().casefold()] = row["id"]
            if row["nombre"]:
                name = row["nombre"].strip().casefold()
                names[name] = None if name in names else row["id"]
        agenda_ids = {}
        for row in identities:
            profile = row.get("cliente__perfil_compartido_id")
            document = (row.get("identidad") or "").strip().casefold()
            if profile and str(profile) in profiles:
                agenda_ids[row["id"]] = profiles[str(profile)]
            elif document and document in documents:
                agenda_ids[row["id"]] = documents[document]
            else:
                agenda_ids[row["id"]] = names.get((row.get("nombre") or "").strip().casefold())
    local_by_agenda = {agenda_id: local_id for local_id, agenda_id in agenda_ids.items() if agenda_id}
    frequency, upcoming = {}, {}
    if include_appointments and local_by_agenda:
        for row in CitaCliente.objects.filter(empresa=source_company, paciente_id__in=local_by_agenda).values("paciente_id").annotate(total=Count("id")):
            frequency[local_by_agenda[row["paciente_id"]]] = row["total"]
        for appointment_id, agenda_id in CitaCliente.objects.filter(
                empresa=source_company, paciente_id__in=local_by_agenda, fecha_hora__gte=now,
                estado__in=["pendiente", "confirmada"]).order_by("fecha_hora").values_list("pk", "paciente_id").iterator(chunk_size=500):
            upcoming.setdefault(local_by_agenda[agenda_id], appointment_id)
    return {"agenda_ids": agenda_ids, "frequency": frequency, "upcoming": upcoming}


def patient_directory_payload(request, company, source_company, *, q="", page=1, page_size=40,
                              selected_filter="todos", favorite_ids=()):
    from . import views as original

    limited = datos_paciente_limitados(request.user, company)
    cards_only = pacientes_solo_tarjetas(request.user, company)
    empty = {"patients": [], "total": 0, "total_all": 0, "page": page, "page_size": page_size,
             "has_more": False, "next_page": None, "recent_ids": []}
    if limited or cards_only:
        return empty  # Same protected-directory branch as the original panel.
    now = timezone.now()
    context = {"hospital_mia_app_premium": True, "pacientes_app_premium": True,
               "datos_paciente_limitados": limited, "solo_tarjetas_pacientes": cards_only}
    base = Paciente.objects.filter(empresa=company, activo=True).order_by("-fecha_actualizacion", "nombre", "pk")
    # Apply the original mirror's last-wins ownership over one complete scalar
    # index, independent of query/filter/page. Otherwise duplicate local profiles
    # could show an upcoming badge on one page but disappear from the cita chip.
    identities = list(base.values("id", "nombre", "identidad", "cliente__perfil_compartido_id"))
    snapshot_ids = [row["id"] for row in identities]
    total_all = len(snapshot_ids)
    recent_ids = snapshot_ids[:20]
    metadata = patient_agenda_metadata(company, source_company, identities, now)
    # A concurrent create/reactivation belongs to the next request, not a larger
    # filtered total than this authorized identity snapshot's total_all.
    candidates = base.filter(pk__in=snapshot_ids)
    if selected_filter == "recientes":
        candidates = candidates.filter(pk__in=recent_ids)
    elif selected_filter == "restringidos":
        candidates = candidates.filter(no_agendar=True)
    elif selected_filter == "favoritos":
        candidates = candidates.filter(pk__in=favorite_ids)
    elif selected_filter == "alertas":
        candidates = candidates.filter(es_alergico=True)
    # App search deliberately differs from the clinic's all-name-words helper:
    # retain the trained NFD concatenated-substring match across its exact five
    # displayed fields. Only scalar search columns are scanned, never all DTOs.
    term = _normalize_customer(q)
    if term or selected_filter == "alertas":
        selected_ids = []
        search_fields = ["id", "nombre", "identidad", "expediente_codigo", "telefono", "whatsapp", "correo"]
        if selected_filter == "alertas":
            search_fields += ["es_alergico", "alergias"]
        for row in candidates.values(*search_fields).iterator(chunk_size=500):
            haystack = " ".join((row["nombre"] or "", row["identidad"] or "", row["expediente_codigo"] or "",
                                 row["whatsapp"] or row["telefono"] or "", row["correo"] or ""))
            if term and term not in _normalize_customer(haystack):
                continue
            if selected_filter == "alertas" and not patient_alert(row["es_alergico"], row["alergias"]):
                continue
            selected_ids.append(row["id"])
    else:
        selected_ids = list(candidates.values_list("pk", flat=True))
    if selected_filter in {"cita", "frecuentes"} and selected_ids:
        if selected_filter == "cita":
            selected_ids = [patient_id for patient_id in selected_ids if patient_id in metadata["upcoming"]]
        else:
            selected_ids = [patient_id for patient_id in selected_ids if metadata["frequency"].get(patient_id, 0) >= 2]
            selected_ids.sort(key=lambda patient_id: metadata["frequency"][patient_id], reverse=True)
    total = len(selected_ids)
    start = (page - 1) * page_size
    page_ids = selected_ids[start:start + page_size]
    patients_by_id = {patient.pk: patient for patient in base.filter(pk__in=page_ids).select_related("cliente", "empresa")}
    # Deletion/deactivation between scalar selection and rich projection must
    # not turn this read into a KeyError/503. Never repair or resurrect a row.
    patients = [patients_by_id[patient_id] for patient_id in page_ids if patient_id in patients_by_id]
    payload = original._mobile_pwa_patients_payload(request, company, source_company, context, now,
        pacientes_seleccionados=patients, metadatos_agenda=metadata)
    more = start + page_size < total
    return {"patients": payload, "total": total, "total_all": total_all, "page": page, "page_size": page_size,
            "has_more": more, "next_page": page + 1 if more else None, "recent_ids": recent_ids}


def quick_products_payload(company, default_tax=_UNSET):
    if default_tax is _UNSET:
        default_tax = TipoImpuesto.objects.filter(activo=True).order_by("nombre").first()
    clinical_reader = enabled(company)
    relations = ("impuesto_predeterminado", "inventario") if clinical_reader else ("impuesto_predeterminado",)
    products = list(Producto.objects.filter(empresa=company, activo=True, eliminado=False)
                    .select_related(*relations).order_by("nombre")[:180])
    if clinical_reader:
        # Check only the already joined relation. An inconsistent inventory
        # owner must not be disclosed or silently repaired by this reader.
        for product in products:
            inventory = getattr(product, "inventario", None)
            if inventory is not None and inventory.empresa_id != company.pk:
                raise PermissionDenied("Inventory does not belong to the active company")
    return [{"id": product.id, "nombre": product.nombre, "codigo": product.codigo or "",
             "precio": float(product.precio or 0),
             "impuesto": float((product.impuesto_predeterminado or default_tax).porcentaje
                 if (product.impuesto_predeterminado or default_tax) else 0),
             "tipo_item": product.tipo_item, "stock": float(product.stock_actual)}
            for product in products]


def inventory_payload(request, company):
    from .mobile_inventory import productos_inventario_app
    from facturacion.mobile_product_management import gestion_productos_disponible_app, url_gestion_producto_app

    if not (company.tiene_modulo_activo("facturacion") and request.user.tiene_permiso_erp("puede_inventario", company)):
        raise PermissionDenied("Inventory is not available")
    products = productos_inventario_app(company)
    permissions = gestion_productos_disponible_app(request, company)
    edit_urls = ({str(product["id"]): url_gestion_producto_app("editar_producto_facturacion", company, {"id": product["id"]})
                  for product in products} if permissions["editar"] else {})
    return {"inventory_products": products, "inventory_edit_urls": edit_urls}


def invoice_rows(company, invoices):
    """Exact existing app row projection; totals and PDF rules stay original."""
    return [{"id": invoice.id,
             "numero_resumido": "".join(character for character in (invoice.numero_factura or "") if character.isdigit())[-4:] or "S/N",
             "cliente": invoice.cliente.nombre, "total": invoice.total, "moneda": invoice.moneda,
             "fecha": invoice.fecha_emision, "estado": invoice.estado, "estado_label": invoice.get_estado_display(),
             "detalle_url": f"{reverse('ver_factura', args=[company.slug, invoice.id])}?app=1",
             "pdf_url": reverse("descargar_factura_pdf", args=[company.slug, invoice.id])}
            for invoice in invoices]


def _normalize_customer(value):
    # Match the existing mobile_invoice_search.js exactly: NFD, only the
    # U+0300..U+036F combining range removed, lowercase, trim, all terms.
    return re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFD", str(value or ""))).lower().strip()


def invoices_payload(request, company, *, q="", page=1, page_size=DEFAULT_PAGE_SIZE):
    if not (company.tiene_modulo_activo("facturacion") and request.user.tiene_permiso_erp("puede_ver_facturas", company)):
        raise PermissionDenied("Invoices are not available")
    rows = Factura.objects.filter(empresa=company).select_related("cliente").order_by("-fecha_emision", "-id")
    total_all = rows.count()
    start = (page - 1) * page_size
    terms = _normalize_customer(q).split()
    if terms:
        # Original accent-insensitive/all-terms customer matching without a new
        # DB extension or financial rule. Stream just technical id/name pairs,
        # retain at most one page, then fetch only those full invoice objects.
        selected_ids, total = [], 0
        for invoice_id, customer in rows.values_list("pk", "cliente__nombre").iterator(chunk_size=500):
            normalized_customer = _normalize_customer(customer)
            if all(term in normalized_customer for term in terms):
                if start <= total < start + page_size:
                    selected_ids.append(invoice_id)
                total += 1
        selected = rows.filter(pk__in=selected_ids) if selected_ids else []
    else:
        total = total_all
        selected = rows[start:start + page_size]
    more = start + page_size < total
    html = render_to_string("crm/mobile_pwa_invoice_rows.html", {
        "facturas_app": invoice_rows(company, selected), "pwa_invoice_query": q,
    })
    return {"html": html, "total": total, "total_all": total_all, "page": page,
            "page_size": page_size, "has_more": more, "next_page": page + 1 if more else None}
