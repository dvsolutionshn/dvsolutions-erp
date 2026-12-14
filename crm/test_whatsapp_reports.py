"""Consulta de mensajes: permisos por empresa y presentación sin escrituras."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso

from .models import ConfiguracionCRM
from .whatsapp_reports import crm_whatsapp_report, puede_ver_resumen_whatsapp


REPORT = {
    "status": "ok", "message": "", "updated_at": "2026-12-14T03:00:00+00:00",
    "data_through": "2026-12-14T02:30:00+00:00",
    "periods": [
        {"key": "today", "label": "Hoy", "start": "2026-12-13", "sent": 27, "delivered": 21},
        {"key": "week", "label": "Esta semana", "start": "2026-12-07", "sent": 46, "delivered": 40},
        {"key": "month", "label": "Este mes", "start": "2026-12-01", "sent": 98, "delivered": 90},
    ],
    "days": [{"date": "2026-12-13", "sent": 27, "delivered": 21}],
}


class WhatsAppReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresas = [
            Empresa.objects.create(nombre=f"Mensajes QA {slug}", slug=slug,
                rtn=f"WA-REPORT-{i}", tipo_solucion="clinica", estado_licencia="activa")
            for i, slug in enumerate(("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"), 1)
        ]
        cls.empresa = cls.empresas[0]
        cls.external = Empresa.objects.create(nombre="Empresa externa mensajes QA", slug="external-wa-report-qa",
            rtn="WA-REPORT-EXT", estado_licencia="activa")
        cls.modulo, _ = Modulo.objects.get_or_create(codigo="crm_marketing", defaults={"nombre": "CRM QA"})
        for empresa in (*cls.empresas, cls.external):
            EmpresaModulo.objects.create(empresa=empresa, modulo=cls.modulo, activo=True)
        cls.config = ConfiguracionCRM.objects.create(empresa=cls.empresa, whatsapp_activo=True,
            whatsapp_token="SYNTHETIC-PRIVATE-REPORT-TOKEN", whatsapp_phone_number_id="SYNTHETIC-REPORT-PHONE",
            whatsapp_business_account_id="SYNTHETIC-REPORT-WABA")
        cls.external_config = ConfiguracionCRM.objects.create(empresa=cls.external, whatsapp_activo=True,
            whatsapp_token="SYNTHETIC-FOREIGN-REPORT-TOKEN")
        cls.crm_role = RolSistema.objects.create(nombre="Resumen CRM QA", codigo="wa-report-crm-qa", puede_crm=True,
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True)
        cls.config_role = RolSistema.objects.create(nombre="Config CRM QA", codigo="wa-report-config-qa",
            puede_configuracion_crm=True, es_rol_clinico=True, usa_permisos_clinicos_granulares=True)
        cls.no_role = RolSistema.objects.create(nombre="Sin resumen CRM QA", codigo="wa-report-none-qa",
            puede_citas=True, es_rol_clinico=True, usa_permisos_clinicos_granulares=True)
        cls.reader = Usuario.objects.create_user(username="wa-report-reader-qa", password="test-only",
            empresa=cls.empresa, rol_sistema=cls.crm_role)
        cls.config_reader = Usuario.objects.create_user(username="wa-report-config-reader-qa", password="test-only",
            empresa=cls.empresa, rol_sistema=cls.config_role)
        cls.no_permission = Usuario.objects.create_user(username="wa-report-denied-qa", password="test-only",
            empresa=cls.empresa, rol_sistema=cls.no_role)
        cls.foreign = Usuario.objects.create_user(username="wa-report-foreign-qa", password="test-only",
            empresa=cls.external, rol_sistema=cls.crm_role)
        cls.admin = Usuario.objects.create_user(username="wa-report-admin-qa", password="test-only",
            empresa=cls.empresa, es_administrador_empresa=True)
        cls.supervisor = Usuario.objects.create_superuser(username="wa-report-super-qa", password="test-only",
            email="qa@example.invalid", empresa=cls.external)

    def setUp(self):
        self.factory = RequestFactory()
        self.analytics = patch("crm.whatsapp_reports.obtener_resumen_whatsapp", return_value=deepcopy(REPORT)).start()
        self.addCleanup(patch.stopall)
        for target in ("crm.services._post_whatsapp", "crm.services._post_multipart", "crm.services.urlopen",
                       "crm.models.ConfiguracionCRM.objects.get_or_create"):
            mocked = patch(target, side_effect=AssertionError("La consulta no envía ni inicializa datos")).start()
            self.addCleanup(mocked.assert_not_called)

    def url(self, empresa=None, *, mobile=False):
        return reverse("crm_whatsapp_report", args=[(empresa or self.empresa).slug]) + ("?app=1" if mobile else "")

    def request(self, *, actor=None, empresa=None, method="GET", mobile=False, query=""):
        url = self.url(empresa, mobile=mobile)
        if query:
            url += ("&" if "?" in url else "?") + query
        request = self.factory.generic(method, url)
        request.user = actor if actor is not None else self.reader
        request.resolver_match = SimpleNamespace(kwargs={"empresa_slug": (empresa or self.empresa).slug})
        return request

    def direct(self, **kwargs):
        request = self.request(**kwargs)
        return crm_whatsapp_report(request, empresa_slug=(kwargs.get("empresa") or self.empresa).slug)

    def denied_without_configuration(self, **kwargs):
        with patch("crm.whatsapp_reports.ConfiguracionCRM.objects.filter", side_effect=AssertionError("No leer conexión antes del permiso")):
            with self.assertRaises((PermissionDenied, Http404)):
                self.direct(**kwargs)
        self.analytics.assert_not_called()

    def assert_no_writes(self, queries):
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ")) for query in queries))

    def test_report_permission_is_explicit_and_keeps_tenant_isolation(self):
        self.assertTrue(puede_ver_resumen_whatsapp(self.reader, self.empresa))
        self.assertTrue(puede_ver_resumen_whatsapp(self.config_reader, self.empresa))
        self.assertTrue(puede_ver_resumen_whatsapp(self.admin, self.empresa))
        self.assertTrue(puede_ver_resumen_whatsapp(self.supervisor, self.empresa))
        self.assertFalse(puede_ver_resumen_whatsapp(self.no_permission, self.empresa))
        self.assertFalse(puede_ver_resumen_whatsapp(self.foreign, self.empresa))
        self.assertFalse(puede_ver_resumen_whatsapp(AnonymousUser(), self.empresa))

    def test_anonymous_redirect_never_loads_configuration(self):
        with patch("crm.whatsapp_reports.ConfiguracionCRM.objects.filter", side_effect=AssertionError("Sin consulta anónima")):
            response = self.direct(actor=AnonymousUser())
        self.assertEqual(response.status_code, 302)
        self.analytics.assert_not_called()

    def test_no_permission_and_foreign_users_cannot_query_meta(self):
        for actor in (self.no_permission, self.foreign):
            for mobile in (False, True):
                self.denied_without_configuration(actor=actor, mobile=mobile)

    def test_inactive_or_unlicensed_company_is_denied_before_connection(self):
        for field, value in (("activa", False), ("estado_licencia", "suspendida")):
            original = getattr(self.empresa, field)
            Empresa.objects.filter(pk=self.empresa.pk).update(**{field: value})
            self.denied_without_configuration(actor=self.reader)
            self.denied_without_configuration(actor=self.admin)
            Empresa.objects.filter(pk=self.empresa.pk).update(**{field: original})

    def test_superuser_bypasses_license_but_not_disabled_crm_module(self):
        Empresa.objects.filter(pk=self.empresa.pk).update(estado_licencia="suspendida")
        self.assertEqual(self.direct(actor=self.supervisor).status_code, 200)
        self.analytics.reset_mock()
        EmpresaModulo.objects.filter(empresa=self.empresa, modulo=self.modulo).update(activo=False)
        self.denied_without_configuration(actor=self.supervisor)

    def test_per_company_role_revocation_is_honored(self):
        self.reader.empresas_acceso.add(self.external)
        UsuarioEmpresaPermiso.objects.create(usuario=self.reader, empresa=self.external, rol_sistema=self.no_role, activo=True)
        self.denied_without_configuration(actor=self.reader, empresa=self.external)

    def test_web_and_mobile_show_three_periods_without_sensitive_fields(self):
        for mobile in (False, True):
            with CaptureQueriesContext(connection) as queries:
                response = self.direct(actor=self.config_reader, mobile=mobile)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Cache-Control"], "private, no-store")
            self.assert_no_writes(queries)
            content = response.content.decode()
            for expected in ("Resumen de WhatsApp", "Hoy", "Esta semana", "Este mes", "Enviados", "Entregados", "Detalle diario de este mes", "Fuente: Meta"):
                self.assertIn(expected, content)
            for secret in (self.config.whatsapp_token, self.external_config.whatsapp_token,
                           self.config.whatsapp_phone_number_id, self.config.whatsapp_business_account_id):
                self.assertNotIn(secret, content)
            self.assertIn('scope="col"', content)
            self.assertIn('scope="row"', content)
            self.assertIn("overflow-x:auto", content)
            self.assertNotIn('method="post"', content.lower())
            self.assertIn(self.url(mobile=mobile), content)

    def test_each_company_uses_its_own_configuration_and_does_not_create_missing(self):
        self.config_reader.empresas_acceso.add(*self.empresas)
        for empresa in self.empresas:
            self.analytics.reset_mock()
            before = ConfiguracionCRM.objects.count()
            self.assertEqual(self.direct(actor=self.config_reader, empresa=empresa, mobile=True).status_code, 200)
            actual_config = self.analytics.call_args.args[0]
            if empresa == self.empresa:
                self.assertEqual(actual_config.pk, self.config.pk)
            else:
                self.assertIsNone(actual_config)
            self.assertEqual(ConfiguracionCRM.objects.count(), before)

    def test_crm_only_reader_does_not_gain_configuration_link_or_general_mobile_capabilities(self):
        response = self.direct(mobile=True)
        content = response.content.decode()
        self.assertNotIn(reverse("crm_configuracion", args=[self.empresa.slug]), content)
        self.assertNotIn('rel="manifest"', content)
        self.assertNotIn("#pacientes-app", content)
        self.assertNotIn("#agenda-app", content)

    def test_unavailable_or_unconfigured_does_not_render_zero_counters(self):
        for status in ("unavailable", "unconfigured"):
            self.analytics.return_value = {"status": status, "message": "No hay datos disponibles.", "periods": [], "days": []}
            response = self.direct(actor=self.config_reader)
            content = response.content.decode()
            self.assertIn("No hay datos disponibles.", content)
            self.assertNotIn('<dd>0</dd>', content)
            self.assertNotIn('aria-label="Mensajes por período"', content)

    def test_genuine_zero_is_shown_and_unknown_day_is_not_fabricated_as_zero(self):
        self.analytics.return_value["periods"][0].update(sent=0, delivered=0)
        self.analytics.return_value["days"][0].update(sent=None, delivered=None)
        content = self.direct().content.decode()
        self.assertIn("<dd>0</dd>", content)
        self.assertIn("Sin datos</td>", content)

    @override_settings(TIME_ZONE="UTC")
    def test_refresh_time_is_explicit_honduras_even_if_host_timezone_differs(self):
        content = self.direct().content.decode()
        self.assertIn("13/12/2026 09:00 PM", content)
        self.assertIn("13/12/2026 08:30 PM", content)
        self.assertIn("07/12/2026", content)

    def test_head_checks_access_without_loading_connection_or_calling_meta(self):
        with patch("crm.whatsapp_reports.ConfiguracionCRM.objects.filter", side_effect=AssertionError("HEAD no lee conexión")):
            response = self.direct(method="HEAD")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.analytics.assert_not_called()

    def test_post_and_unsupported_parameters_cannot_override_company_or_send_messages(self):
        self.assertEqual(self.direct(method="POST").status_code, 405)
        for query in ("empresa=other", "account_id=other", "app=0", "app=1&app=1", "period=all"):
            self.assertEqual(self.direct(query=query).status_code, 400)
        self.analytics.assert_not_called()

    def test_non_clinical_company_does_not_gain_mobile_access(self):
        self.denied_without_configuration(actor=self.supervisor, empresa=self.external, mobile=True)

    def test_shared_connection_does_not_expose_mixed_company_totals_or_call_meta(self):
        ConfiguracionCRM.objects.filter(pk=self.external_config.pk).update(
            whatsapp_business_account_id=self.config.whatsapp_business_account_id,
            whatsapp_phone_number_id=self.config.whatsapp_phone_number_id,
        )
        for mobile in (False, True):
            response = self.direct(actor=self.config_reader, mobile=mobile)
            self.assertEqual(response.status_code, 200)
            content = response.content.decode()
            self.assertIn("La conexión de WhatsApp necesita revisión", content)
            self.assertNotIn('aria-label="Mensajes por período"', content)
            self.assertNotIn(self.external.nombre, content)
        self.analytics.assert_not_called()

    def test_whitespace_equivalent_connection_is_also_ambiguous(self):
        ConfiguracionCRM.objects.filter(pk=self.external_config.pk).update(
            whatsapp_business_account_id="  " + self.config.whatsapp_business_account_id + " ",
            whatsapp_phone_number_id=" " + self.config.whatsapp_phone_number_id + "  ",
        )
        response = self.direct()
        self.assertContains(response, "La conexión de WhatsApp necesita revisión")
        self.analytics.assert_not_called()

    def test_shared_account_with_different_phone_can_query_company_number(self):
        ConfiguracionCRM.objects.filter(pk=self.external_config.pk).update(
            whatsapp_business_account_id=self.config.whatsapp_business_account_id,
            whatsapp_phone_number_id="OTHER-SYNTHETIC-PHONE",
        )
        response = self.direct()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.analytics.call_args.args[0].pk, self.config.pk)

    def test_http_owner_and_configuration_reader_render_web_and_app_through_middleware(self):
        for actor in (self.admin, self.config_reader):
            self.client.force_login(actor)
            for mobile in (False, True):
                self.analytics.reset_mock()
                response = self.client.get(self.url(mobile=mobile))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "crm/mobile_whatsapp_report.html" if mobile else "crm/whatsapp_report.html")
                self.assertEqual(self.analytics.call_count, 1)
                config = self.analytics.call_args.args[0]
                self.assertEqual(config.pk, self.config.pk)
                self.assertEqual(config.empresa_id, self.empresa.pk)
                self.assertNotContains(response, self.external_config.whatsapp_token)
                self.assertNotContains(response, self.config.whatsapp_token)
                self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_http_login_and_permission_boundaries_never_consult_meta(self):
        self.client.logout()
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.url).path, settings.LOGIN_URL)
        self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], [self.url()])
        self.analytics.assert_not_called()
        for actor in (self.foreign, self.no_permission):
            self.client.force_login(actor)
            for mobile in (False, True):
                response = self.client.get(self.url(mobile=mobile))
                self.assertIn(response.status_code, (302, 403))
                self.assertNotIn(self.config.whatsapp_token, response.content.decode())
                self.analytics.assert_not_called()

    def test_http_head_and_invalid_parameters_are_read_only_without_provider(self):
        self.client.force_login(self.admin)
        response = self.client.head(self.url(mobile=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        response = self.client.get(self.url() + "?account_id=foreign")
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self.url(), {"account_id": "foreign"})
        self.assertEqual(response.status_code, 405)
        self.analytics.assert_not_called()
