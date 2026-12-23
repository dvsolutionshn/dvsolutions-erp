"""Four-clinic presentation parity over existing APP and authorization routes.

Home keeps its original initializers. Only the prepared dashboard, metadata,
and destination-capability reads are measured as immutable. No business POST
or native PDF is used here; the installed/browser split is presentation only.
"""
from datetime import datetime, timezone as datetime_timezone
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, reset_queries
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica.models import Paciente
from core.models import Empresa, RolSistema, Usuario, UsuarioEmpresaPermiso
from facturacion.forms import ProductoForm
from facturacion.models import Producto
from . import test_mobile_inventory_product_edit as _inventory_tests
from .mobile_inventory import productos_inventario_app
from .models import CitaCliente


class _ClinicInterfaceMarkup(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.nodes, self.scripts, self.script_id = [], {}, None
        self.product_depth, self.product_nodes, self.product_text = 0, [], []
        self.feed(content.decode() if isinstance(content, bytes) else content)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs); self.nodes.append((tag, values))
        if tag == "section":
            if self.product_depth:
                self.product_depth += 1
            elif values.get("id") == "productos-app":
                self.product_depth = 1
        if self.product_depth:
            self.product_nodes.append((tag, values))
        if tag == "script" and values.get("id"):
            self.script_id = values["id"]; self.scripts[self.script_id] = ""

    def handle_data(self, data):
        if self.script_id: self.scripts[self.script_id] += data
        if self.product_depth: self.product_text.append(data)

    def handle_endtag(self, tag):
        if tag == "script": self.script_id = None
        if tag == "section" and self.product_depth: self.product_depth -= 1


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class MobileClinicInterfaceTests(TestCase):
    SLUGS = _inventory_tests.MobileInventoryProductEditTests.SLUGS
    NOW = datetime(2026, 10, 30, 18, tzinfo=datetime_timezone.utc)
    ROUTES = _inventory_tests.MobileInventoryProductEditTests.ROUTES

    @classmethod
    def setUpTestData(cls):
        _inventory_tests.MobileInventoryProductEditTests.setUpTestData.__func__(cls)

    snapshot = _inventory_tests.MobileInventoryProductEditTests.snapshot
    no_writes = _inventory_tests.MobileInventoryProductEditTests.no_writes
    financial_snapshot = _inventory_tests.MobileInventoryProductEditTests.financial_snapshot
    stock_snapshot = _inventory_tests.MobileInventoryProductEditTests.stock_snapshot
    set_role = _inventory_tests.MobileInventoryProductEditTests.set_role
    url = _inventory_tests.MobileInventoryProductEditTests.url
    panel = _inventory_tests.MobileInventoryProductEditTests.panel

    def setUp(self):
        _inventory_tests.MobileInventoryProductEditTests.setUp(self)

    def home(self, company=None, **query):
        company = company or self.empresa
        response = self.client.get(reverse("agenda_mobile", args=[company.slug]), query)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "crm/agenda_mobile.html")
        # This trained GET has original clinical/config/account initializers.
        # Do not claim globally zero writes for this original workflow.
        return response

    def immutable(self, url, method="get"):
        before = self.snapshot(); reset_queries()
        with CaptureQueriesContext(connection) as queries:
            response = getattr(self.client, method)(url)
        self.no_writes(queries); self.assertEqual(self.snapshot(), before)
        return response

    def destination(self, company=None, user=None):
        from .mobile_modules import destino_inicio_instalado_app
        company = company or self.empresa
        request = RequestFactory().get(reverse("dashboard", args=[company.slug]))
        request.user = user if user is not None else Usuario.objects.get(pk=self.usuario.pk)
        before = self.snapshot(); reset_queries()
        with CaptureQueriesContext(connection) as queries:
            result = destino_inicio_instalado_app(request, company)
        self.no_writes(queries); self.assertEqual(self.snapshot(), before)
        return result

    def test_four_companies_both_roles_share_premium_shell_and_original_read_inventory_panel(self):
        for granular in (True, False):
            self.set_role(
                granular,
                puede_inventario=True,
                puede_editar_productos=True,
                puede_ver_datos_generales_paciente=True,
            )
            for company in self.empresas.values():
                page = self.home(company)
                self.assertTrue(page.context["hospital_mia_app_premium"])
                self.assertTrue(page.context["pacientes_app_premium"])
                self.assertContains(page, 'class="hospital-mia-premium-app"')
                self.assertContains(page, 'class="patients-premium-shell"')
                self.assertContains(page, 'premium-calendar-shell')
                self.assertTrue(page.context["puede_ver_productos_app"])
                self.assertContains(page, 'id="productos-app"')
                self.assertContains(page, 'href="#productos-app" data-app-open="productos-app"')
                self.assertTemplateUsed(page, "crm/mobile_agenda_navigation.html")
                html = page.content.decode()
                self.assertEqual(html.count('id="mobileAgendaNavigation"'), 1)
                self.assertLess(html.index('id="mobileAgendaNavigation"'), html.index("const agendaCentralizada"))

    def test_each_company_read_dto_and_edit_map_contain_only_its_existing_products(self):
        self.set_role(puede_inventario=True, puede_editar_productos=True)
        for company in self.empresas.values():
            page = self.home(company)
            expected = json.loads(json.dumps(productos_inventario_app(company), cls=DjangoJSONEncoder))
            self.assertEqual(page.context["inventario_productos_app_payload"], [])
            panel = self.panel("inventory", company)
            self.assertEqual(panel["inventory_products"], expected)
            mapped = panel["inventory_edit_urls"]
            self.assertEqual(set(mapped), {str(item["id"]) for item in expected})
            for item in expected:
                expected_url = reverse("editar_producto_facturacion", args=[company.slug, item["id"]])+"?app=1"
                self.assertEqual(mapped[str(item["id"])], expected_url)
                self.assertEqual(self.immutable(expected_url).status_code, 200)
            foreign_ids = {product.pk for slug, product in self.productos.items() if slug != company.slug}
            self.assertFalse(foreign_ids & {item["id"] for item in expected})

    def test_actual_company_switch_links_complete_four_company_cycle_and_return_to_hospital(self):
        self.set_role(puede_inventario=True, puede_editar_productos=True)
        sequence = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos", "hospital_mia")
        first_hospital = None; next_url = reverse("agenda_mobile", args=[sequence[0]])
        for index, slug in enumerate(sequence):
            page = self.client.get(next_url)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context["empresa"].slug, slug)
            self.assertTrue(page.context["hospital_mia_app_premium"])
            switch = page.context["empresas_app_switch"]
            self.assertEqual([item["slug"] for item in switch if item["actual"]], [slug])
            self.assertTrue(set(sequence) <= {item["slug"] for item in switch})
            if slug == "hospital_mia":
                payload = self.panel("inventory", self.empresas[slug])["inventory_products"]
                if first_hospital is None: first_hospital = payload
                else: self.assertEqual(payload, first_hospital)
            if index+1 < len(sequence):
                next_url = next(item["url"] for item in switch if item["slug"] == sequence[index+1])
                self.assertEqual(next_url, reverse("agenda_mobile", args=[sequence[index+1]]))

    def test_mobile_agenda_date_and_filters_share_one_native_get_form_in_four_companies(self):
        self.set_role(puede_ver_datos_generales_paciente=True)
        profesional = self.profesionales[self.empresa.slug]
        profesional.nombre = "Luis Gonzalez QA"
        profesional.save(update_fields=["nombre"])
        cita_pasada = CitaCliente.objects.create(
            empresa=self.empresa,
            profesional_salud=profesional,
            titulo="Consulta QA fecha anterior",
            fecha_hora=self.NOW.replace(day=29),
            estado="confirmada",
        )
        cita_futura = CitaCliente.objects.create(
            empresa=self.empresa,
            profesional_salud=profesional,
            titulo="Consulta QA fecha posterior",
            fecha_hora=self.NOW.replace(day=31),
            estado="pendiente",
        )
        for company in self.empresas.values():
            for cita in (cita_pasada, cita_futura):
                fecha = timezone.localdate(cita.fecha_hora).isoformat()
                with self.subTest(company=company.slug, fecha=fecha):
                    page = self.home(company, vista="dia", app="agenda", fecha=fecha, estado=cita.estado)
                    self.assertEqual(page.context["fecha_seleccionada"].isoformat(), fecha)
                    self.assertEqual([c.pk for c in page.context["citas"]], [cita.pk])
                    self.assertContains(page, f'data-agenda-date="{fecha}" data-agenda-view="dia"')
                    html = page.content.decode()
                    comienzo = html.index('<form class="mobile-agenda-query"')
                    form_html = html[comienzo:html.index("</form>", comienzo)]
                    form, *fields = _ClinicInterfaceMarkup(form_html).nodes
                    self.assertEqual(form[1]["method"], "get")
                    self.assertEqual(form[1]["action"], reverse("agenda_mobile", args=[company.slug]) + "#agenda-app")
                    self.assertEqual(
                        [(tag, attrs.get("type"), attrs.get("value")) for tag, attrs in fields if attrs.get("name") == "fecha"],
                        [("input", "date", fecha)],
                    )
                    self.assertEqual(
                        {attrs["name"] for tag, attrs in fields if tag == "select"},
                        {"servicio", "profesional", "estado"},
                    )
                    self.assertEqual(sum(tag == "button" and attrs.get("type") == "submit" for tag, attrs in fields), 2)

    def test_central_agenda_origin_and_own_company_payloads_remain_distinct(self):
        self.set_role(puede_inventario=True, puede_editar_productos=True)
        for company in self.empresas.values():
            page = self.home(company)
            self.assertEqual(page.context["agenda_empresa"].pk, self.empresa.pk)
            self.assertEqual(page.context["empresa"].pk, company.pk)
            self.assertEqual(page.context["productos_app_payload"], [])
            self.assertEqual({item["id"] for item in self.panel("products", company)["products"]}, {item.pk for item in self.productos.values() if item.empresa_id == company.pk} | ({self.producto_b.pk} if company.pk == self.empresa.pk else set()))
            own_warehouses = {item.pk for item in self.bodegas[company.slug]}
            self.assertTrue({item["id"] for item in page.context["bodegas_app_payload"]} <= own_warehouses)

    def test_quick_stock_entry_stays_hospital_only_despite_read_panel_in_all_four(self):
        self.set_role(puede_inventario=True, puede_editar_productos=True, puede_ajustar_inventario=True)
        for company in self.empresas.values():
            finance, stocks = self.financial_snapshot(), self.stock_snapshot()
            page = self.home(company)
            hospital = company.slug == "hospital_mia"
            self.assertEqual(page.context["puede_alimentar_productos_app"], hospital)
            markup = _ClinicInterfaceMarkup(page.content)
            self.assertEqual(any(attrs.get("id") == "inventoryQuickEntryOpen" for _, attrs in markup.nodes), hospital)
            self.assertEqual(self.financial_snapshot(), finance)
            self.assertEqual(self.stock_snapshot(), stocks)

    def test_product_read_permission_does_not_appear_from_edit_or_calendar_alone(self):
        for granular in (True, False):
            self.set_role(granular, puede_editar_productos=True)
            for company in self.empresas.values():
                page = self.home(company)
                self.assertFalse(page.context["puede_ver_productos_app"])
                self.assertFalse(page.context["puede_alimentar_productos_app"])
                self.assertEqual(page.context["inventario_productos_app_payload"], [])
                self.assertEqual(page.context["inventario_productos_app_editar_urls"], {})
                self.assertNotContains(page, 'id="productos-app"')

    def test_inventory_only_does_not_gain_product_edit_permission_in_any_company(self):
        self.set_role(puede_inventario=True)
        for company in self.empresas.values():
            page = self.home(company)
            self.assertTrue(page.context["puede_ver_productos_app"])
            self.assertFalse(page.context["puede_editar_productos_app"])
            self.assertEqual(page.context["inventario_productos_app_editar_urls"], {})
            self.assertNotContains(page, 'id="inventoryProductEdit"')

    def test_create_product_top_link_four_companies_both_roles_uses_original_app_form_and_fields(self):
        for granular in (True, False):
            self.set_role(granular, puede_inventario=True, puede_crear_productos=True)
            for company in self.empresas.values():
                finance, stocks = self.financial_snapshot(), self.stock_snapshot()
                page = self.home(company)
                parsed = _ClinicInterfaceMarkup(page.content)
                links = [(index, attrs) for index, (tag, attrs) in enumerate(parsed.product_nodes) if tag == "a" and "data-inventory-create-product" in attrs]
                self.assertEqual(len(links), 1)
                index, link = links[0]
                expected_url = reverse("crear_producto_facturacion", args=[company.slug])+"?app=1"
                self.assertEqual(link.get("href"), expected_url)
                self.assertEqual(page.context["app_product_create_url"], expected_url)
                search_index = next(index for index, (_, attrs) in enumerate(parsed.product_nodes) if attrs.get("id") == "inventoryProductSearch")
                self.assertLess(index, search_index)
                self.assertIn("+ Nuevo producto", " ".join(" ".join(parsed.product_text).split()))
                # GET uses the existing initializer and constructor; their
                # configuration effects are not misreported as globally zero.
                with patch.object(ProductoForm, "save", side_effect=AssertionError("No save on product form GET")) as save:
                    form_page = self.client.get(link["href"])
                    save.assert_not_called()
                self.assertEqual(form_page.status_code, 200)
                self.assertTemplateUsed(form_page, "facturacion/mobile_product_form.html")
                self.assertIsInstance(form_page.context["form"], ProductoForm)
                self.assertEqual(form_page.context["empresa"]["slug"], company.slug)
                self.assertEqual(form_page.context["app_product_form_url"], expected_url)
                original = ProductoForm(empresa=company)
                self.assertEqual(set(form_page.context["form"].fields), set(original.fields))
                self.assertEqual([name for _, name in form_page.context["form"].bodega_stock_fields], [name for _, name in original.bodega_stock_fields])
                self.assertTrue(all(warehouse.empresa_id == company.pk for warehouse, _ in form_page.context["form"].bodega_stock_fields))
                self.assertEqual(self.financial_snapshot(), finance)
                self.assertEqual(self.stock_snapshot(), stocks)

    def test_create_product_link_requires_both_inventory_and_create_not_read_or_edit_alone(self):
        for granular in (True, False):
            for flags in ({"puede_inventario": True}, {"puede_inventario": True, "puede_editar_productos": True}, {"puede_crear_productos": True}):
                self.set_role(granular, **flags)
                for company in self.empresas.values():
                    page = self.home(company)
                    self.assertEqual(page.context["app_product_create_url"], "")
                    self.assertFalse(any("data-inventory-create-product" in attrs for _, attrs in _ClinicInterfaceMarkup(page.content).nodes))

    def test_create_product_top_link_remains_available_when_company_inventory_has_no_products(self):
        self.set_role(puede_inventario=True, puede_crear_productos=True)
        for company in self.empresas.values():
            # Synthetic setup only: retain historical inventory rows, exclude
            # their deleted catalogue products by the existing read queryset.
            Producto.objects.filter(empresa=company).update(eliminado=True)
            finance, stocks = self.financial_snapshot(), self.stock_snapshot()
            page = self.home(company)
            self.assertEqual(page.context["inventario_productos_app_payload"], [])
            parsed = _ClinicInterfaceMarkup(page.content)
            links = [attrs for tag, attrs in parsed.product_nodes if tag == "a" and "data-inventory-create-product" in attrs]
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]["href"], reverse("crear_producto_facturacion", args=[company.slug])+"?app=1")
            self.assertEqual(self.financial_snapshot(), finance)
            self.assertEqual(self.stock_snapshot(), stocks)

    def test_installed_destination_helper_returns_authorized_home_for_four_companies_without_writes(self):
        for granular in (True, False):
            self.set_role(granular, puede_inventario=True)
            for company in self.empresas.values():
                self.assertEqual(self.destination(company), reverse("agenda_mobile", args=[company.slug]))

    def test_granular_role_without_calendar_gets_authorized_hub_not_calendar_grant(self):
        role = RolSistema.objects.create(nombre="Inventario sin calendario QA", codigo="clinic-interface-no-calendar", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, puede_inventario=True)
        Usuario.objects.filter(pk=self.usuario.pk).update(rol_sistema=role)
        for company in self.empresas.values():
            url = reverse("agenda_mobile_modules_screen", args=[company.slug])
            self.assertEqual(self.destination(company), url)
            self.assertEqual(self.immutable(url).status_code, 200)
        self.usuario.refresh_from_db()
        self.assertFalse(self.usuario.tiene_permiso_erp("puede_ver_calendario", self.empresa))

    def test_installed_destination_denies_anonymous_nonmember_inactive_license_and_wrong_scope(self):
        self.assertEqual(self.destination(user=AnonymousUser()), "")
        outsider = Usuario.objects.create_user(username="clinic-interface-outsider", password="test-only", empresa=self.externa, rol_sistema=self.granular)
        self.assertEqual(self.destination(user=outsider), "")
        self.assertEqual(self.destination(self.externa), "")
        for updates in ({"tipo_solucion": "erp"}, {"activa": False}, {"estado_licencia": "suspendida"}, {"estado_licencia": "vencida"}):
            Empresa.objects.filter(pk=self.empresa.pk).update(tipo_solucion="clinica", activa=True, estado_licencia="activa")
            Empresa.objects.filter(pk=self.empresa.pk).update(**updates)
            self.empresa.refresh_from_db()
            self.assertEqual(self.destination(), "")

    def test_no_role_or_explicit_local_none_provides_no_installed_operational_destination(self):
        Usuario.objects.filter(pk=self.usuario.pk).update(rol_sistema=None)
        self.assertEqual(self.destination(), "")
        Usuario.objects.filter(pk=self.usuario.pk).update(rol_sistema=self.granular)
        UsuarioEmpresaPermiso.objects.create(usuario=self.usuario, empresa=self.empresa, rol_sistema=None)
        self.assertEqual(self.destination(), "")
        self.assertEqual(self.destination(self.empresas["medical_spa"]), reverse("agenda_mobile", args=["medical_spa"]))

    def test_desktop_dashboard_stays_http200_and_embeds_only_authorized_installed_destination(self):
        self.set_role(puede_inventario=True)
        for company in self.empresas.values():
            self.home(company)  # Prepare original Home initializers outside measurement.
            page = self.immutable(reverse("dashboard", args=[company.slug]))
            self.assertEqual(page.status_code, 200)
            self.assertFalse(page.has_header("Location"))
            self.assertTemplateUsed(page, "core/dashboard_premium.html")
            self.assertNotContains(page, 'class="mobile-home mobile-app-screen active"')
            expected = reverse("agenda_mobile", args=[company.slug])
            self.assertEqual(page.context["clinical_installed_app_url"], expected)
            markup = _ClinicInterfaceMarkup(page.content)
            self.assertEqual(json.loads(markup.scripts["clinicalInstalledAppUrl"]), expected)
            scripts = [attrs for tag, attrs in markup.nodes if tag == "script" and attrs.get("src", "").endswith("crm/installed_app_entry.js")]
            self.assertEqual(len(scripts), 1)

    def test_dashboard_without_calendar_embeds_hub_destination_and_does_not_redirect_on_server(self):
        role = RolSistema.objects.create(nombre="Ficha clínica sin agenda QA", codigo="clinic-interface-patient-reader", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, puede_ver_pacientes=True)
        Usuario.objects.filter(pk=self.usuario.pk).update(rol_sistema=role)
        page = self.immutable(reverse("dashboard", args=[self.empresa.slug]))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["clinical_installed_app_url"], reverse("agenda_mobile_modules_screen", args=[self.empresa.slug]))
        self.assertFalse(page.has_header("Location"))

    def test_patient_cards_profile_opens_the_directory_without_clinical_payload(self):
        self.set_role(
            solo_tarjetas_pacientes=True, puede_ver_pacientes=True,
            puede_ver_datos_generales_paciente=True, puede_crear_citas=True,
            puede_punto_venta=True, puede_crear_facturas=True,
        )
        pacientes = {
            empresa.slug: Paciente.objects.create(
                empresa=empresa, nombre=f"Paciente de Recepción {empresa.slug}",
                expediente_codigo="PAC-QA-001", identidad=f"08011999000{indice:02d}",
                telefono=f"998877{indice:02d}", alergias="Dato clínico reservado QA",
            )
            for indice, empresa in enumerate(self.empresas.values(), start=1)
        }
        for slug, empresa in self.empresas.items():
            with self.subTest(empresa=slug):
                paciente = pacientes[slug]
                page = self.home(empresa)
                self.assertTrue(page.context["solo_tarjetas_pacientes"])
                self.assertFalse(page.context["agenda_espejo"])
                self.assertEqual(page.context["agenda_empresa"], empresa)
                self.assertFalse(page.context["pacientes_app_premium"])
                self.assertEqual(page.context["pacientes_app_payload"], [])
                self.assertNotContains(page, 'id="mobileAppPatientsData"')
                self.assertNotContains(page, 'id="patient-profile-app"')
                self.assertNotContains(page, 'id="pacientes-app"')
                self.assertNotContains(page, paciente.alergias)
                markup = _ClinicInterfaceMarkup(page.content)
                directory = f'{reverse("clinica_pacientes", args=[empresa.slug])}?app=1'
                self.assertTrue(any(
                    attrs.get("href") == directory and "data-patients-directory" in attrs
                    for tag, attrs in markup.nodes if tag == "a"
                ))
                self.assertContains(page, 'data-open-editor aria-label="Crear cita"')
                self.assertContains(page, 'id="mobilePatientSearch"')
                self.assertContains(page, 'id="quickInvoiceForm"')
                self.assertEqual(json.loads(markup.scripts["mobilePatientsData"]), [])
                contacts = self.panel("contacts", empresa)["contacts"]
                appointment_contact = next(contact for contact in contacts if contact["id"] == paciente.id)
                self.assertEqual(appointment_contact["telefono"], paciente.telefono)
                self.assertNotIn("alergias", appointment_contact)
                self.assertFalse({contact["id"] for contact in contacts} & {
                    other.pk for other_slug, other in pacientes.items() if other_slug != slug
                })

    def test_external_erp_dashboard_does_not_get_clinical_installed_redirect_or_data(self):
        page = self.immutable(reverse("dashboard", args=[self.externa.slug]))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["clinical_installed_app_url"], "")
        self.assertNotContains(page, 'id="clinicalInstalledAppUrl"')
        self.assertNotContains(page, 'crm/installed_app_entry.js')

    def test_nonclinical_profile_does_not_gain_embedded_stock_or_installed_clinical_destination(self):
        self.set_role(puede_inventario=True, puede_editar_productos=True)
        for company in self.empresas.values():
            Empresa.objects.filter(pk=company.pk).update(tipo_solucion="erp")
            company.refresh_from_db()
            self.assertEqual(self.destination(company), "")
            page = self.home(company)
            self.assertFalse(page.context["hospital_mia_app_premium"])
            self.assertFalse(page.context["puede_ver_productos_app"])
            self.assertNotContains(page, 'id="productos-app"')
            Empresa.objects.filter(pk=company.pk).update(tipo_solucion="clinica")
            company.refresh_from_db()

    def test_manifest_and_service_worker_keep_own_company_scope_after_every_switch(self):
        self.set_role(puede_inventario=True)
        for company in self.empresas.values():
            manifest = self.immutable(reverse("agenda_mobile_manifest", args=[company.slug]))
            worker = self.immutable(reverse("agenda_mobile_service_worker", args=[company.slug]))
            self.assertEqual((manifest.status_code, worker.status_code), (200, 200))
            self.assertEqual(manifest.json()["start_url"], reverse("agenda_mobile", args=[company.slug]))
            self.assertEqual(manifest.json()["scope"], reverse("dashboard", args=[company.slug]))
            self.assertEqual(worker["Service-Worker-Allowed"], reverse("dashboard", args=[company.slug]))


class InstalledClinicEntrySourceTests(SimpleTestCase):
    def test_shared_entry_script_is_installed_only_same_origin_and_no_backend_transport(self):
        source = (Path(__file__).parent / "static" / "crm" / "installed_app_entry.js").read_text(encoding="utf-8")
        self.assertIn("navigator.standalone === true", source)
        self.assertIn("(display-mode: standalone)", source)
        self.assertIn("clinicalInstalledAppUrl", source)
        self.assertIn("target.origin !== window.location.origin", source)
        self.assertIn("window.location.replace(target.href)", source)
        for forbidden in ("fetch(", "XMLHttpRequest", "localStorage", "sessionStorage", "document.cookie"):
            self.assertNotIn(forbidden, source)

    def test_unknown_panel_falls_back_before_hiding_all_screens_and_switch_keeps_original_panel_rules(self):
        source = (Path(__file__).parent / "templates" / "crm" / "mobile_agenda_navigation.html").read_text(encoding="utf-8")
        start = source.index("function open(id)")
        end = source.index("window.mobileAgendaNavigation", start)
        function = source[start:end]
        self.assertLess(function.index("if (!screens.includes(panel)) return false;"), function.index("showPanel(panel)"))
        self.assertIn('target.searchParams.set("app", "agenda");', source)
        self.assertIn('target.searchParams.set("vista", current.dataset.agendaView);', source)
        self.assertIn('target.searchParams.set("fecha", current.dataset.agendaDate);', source)
        self.assertIn('current.id === "patient-profile-app" ? "pacientes-app"', source)
        self.assertIn('current.id === "producto-detalle-app" ? "productos-app"', source)
