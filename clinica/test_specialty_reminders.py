"""Quick reminders reuse the calendar without submitting clinical drafts.

All records are synthetic. Calendar synchronization is observed through its
existing hook; network calls, messages and mail are forbidden in this suite.
"""
from datetime import datetime, timedelta, timezone as datetime_timezone
from html.parser import HTMLParser
import re
from types import SimpleNamespace
from urllib.parse import urlencode
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.template import RequestContext, Template
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from .models import BorradorFormularioClinico, CitaClinica, HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud, ServicioClinico
from .restricciones_citas import MENSAJE_NO_AGENDAR, validar_paciente_para_cita


class _ReminderMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.events, self.forms = [], []
        self.stack, self.max_depth = [], 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.forms.append({"attrs": attrs, "fields": []})
            self.stack.append(len(self.forms) - 1)
            self.max_depth = max(self.max_depth, len(self.stack))
        current = self.stack[-1] if self.stack else None
        self.events.append((tag, attrs, current))
        if current is not None and tag in {"input", "textarea", "select"} and attrs.get("name"):
            self.forms[current]["fields"].append(attrs["name"])

    def handle_endtag(self, tag):
        if tag == "form" and self.stack:
            self.stack.pop()


class SpecialtyReminderAdapterTests(SimpleTestCase):
    def test_only_hospital_mia_checks_optional_existing_module_and_absence_is_explicit(self):
        from .specialty_reminders import _adaptador_recordatorios_empresa

        with patch("clinica.specialty_reminders.find_spec", return_value=None) as finder, patch("clinica.specialty_reminders.import_module") as importer:
            self.assertIsNone(_adaptador_recordatorios_empresa(SimpleNamespace(slug="hospital_mia")))
            finder.assert_called_once_with("clinica.programar_recordatorios_tratamiento")
            finder.reset_mock()
            for slug in ("medical_spa", "luque_aestetic", "serviciosmedicos"):
                self.assertIsNone(_adaptador_recordatorios_empresa(SimpleNamespace(slug=slug)))
            finder.assert_not_called(); importer.assert_not_called()

    def test_present_but_broken_module_never_becomes_an_absent_adapter(self):
        from .specialty_reminders import _AdaptadorNoDisponible, _adaptador_recordatorios_empresa

        with patch("clinica.specialty_reminders.find_spec", return_value=object()), patch(
            "clinica.specialty_reminders.import_module", side_effect=ImportError("PRIVATE-IMPORT-DETAIL-QA"),
        ):
            with self.assertRaises(_AdaptadorNoDisponible) as caught:
                _adaptador_recordatorios_empresa(SimpleNamespace(slug="hospital_mia"))
        self.assertNotIn("PRIVATE-IMPORT-DETAIL-QA", str(caught.exception))

    def test_adapter_contract_and_company_are_verified_without_running_its_functions(self):
        from .specialty_reminders import _AdaptadorNoDisponible, _adaptador_recordatorios_empresa

        module = SimpleNamespace(EMPRESA_RECORDATORIOS_TRATAMIENTO="hospital_mia",
            puede_programar_recordatorios_tratamiento=Mock(), contexto_recordatorios_tratamiento=Mock(),
            programar_recordatorios_whatsapp=Mock())
        with patch("clinica.specialty_reminders.find_spec", return_value=object()), patch(
            "clinica.specialty_reminders.import_module", return_value=module,
        ):
            self.assertIs(_adaptador_recordatorios_empresa(SimpleNamespace(slug="hospital_mia")), module)
            module.EMPRESA_RECORDATORIOS_TRATAMIENTO = "medical_spa"
            with self.assertRaises(_AdaptadorNoDisponible):
                _adaptador_recordatorios_empresa(SimpleNamespace(slug="hospital_mia"))
            module.EMPRESA_RECORDATORIOS_TRATAMIENTO = "hospital_mia"
            module.contexto_recordatorios_tratamiento = None
            with self.assertRaises(_AdaptadorNoDisponible):
                _adaptador_recordatorios_empresa(SimpleNamespace(slug="hospital_mia"))
        module.programar_recordatorios_whatsapp.assert_not_called()
        module.puede_programar_recordatorios_tratamiento.assert_not_called()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", TIME_ZONE="America/Tegucigalpa")
class SpecialtyReminderTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    TYPES = ("capilar", "cirugia_plastica", "medicina_estetica", "terapias",
             "evaluacion_integral", "tricopigmentacion", "camara_hiperbarica", "terapias_postquirurgicas")
    NOW = datetime(2026, 12, 15, 18, 0, tzinfo=datetime_timezone.utc)
    ROUTE = "clinica_recordatorios_especialidad"

    @classmethod
    def setUpTestData(cls):
        cls.modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica recordatorios QA"})
        cls.owner = Usuario.objects.create_user(username="specialty-reminders-owner-qa", es_administrador_empresa=True)
        cls.empresas, cls.pacientes, cls.profesionales = [], [], []
        for index, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(nombre=f"Recordatorios QA {slug}", slug=slug,
                rtn=f"SPECIALTY-REMINDER-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=empresa, modulo=cls.modulo, activo=True)
            cls.owner.empresas_acceso.add(empresa)
            cls.empresas.append(empresa)
            cls.pacientes.append(Paciente.objects.create(empresa=empresa, nombre=f"Paciente recordatorio QA {index}",
                expediente_codigo=f"REM-ESP-{index}", sexo="femenino"))
            cls.profesionales.append(ProfesionalSalud.objects.create(empresa=empresa, usuario=cls.owner,
                nombre=f"Profesional propio QA {index}", activo=True))
        cls.empresa, cls.paciente, cls.profesional = cls.empresas[0], cls.pacientes[0], cls.profesionales[0]
        cls.inactivo = ProfesionalSalud.objects.create(empresa=cls.empresa, nombre="PROFESIONAL INACTIVO QA", activo=False)
        cls.otro = Paciente.objects.create(empresa=cls.empresa, nombre="Paciente local ajeno QA", expediente_codigo="REM-ESP-OTRO", sexo="femenino")
        cls.rol = RolSistema.objects.create(nombre="Recordatorios capilar QA", codigo="specialty-reminder-allowed-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_clinica=True, puede_ver_pacientes=True,
            puede_ver_historia_clinica=True, puede_crear_capilar=True, puede_editar_capilar=True,
            puede_crear_recordatorios_paciente=True)
        cls.staff = Usuario.objects.create_user(username="specialty-reminders-staff-qa", empresa=cls.empresa, rol_sistema=cls.rol)
        cls.staff.empresas_acceso.add(cls.empresa)
        cls.no_role = RolSistema.objects.create(nombre="Sin recordatorios QA", codigo="specialty-reminder-denied-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_clinica=True, puede_ver_pacientes=True,
            puede_ver_historia_clinica=True, puede_crear_capilar=True, puede_editar_capilar=True)
        cls.denied = Usuario.objects.create_user(username="specialty-reminders-denied-qa", empresa=cls.empresa, rol_sistema=cls.no_role)
        cls.denied.empresas_acceso.add(cls.empresa)
        cls.legacy_role = RolSistema.objects.create(nombre="Recordatorios legado QA", codigo="specialty-reminder-legacy-qa",
            puede_clinica=True, puede_pacientes=True, puede_expediente_clinico=True)
        cls.legacy = Usuario.objects.create_user(username="specialty-reminders-legacy-qa", empresa=cls.empresa, rol_sistema=cls.legacy_role)
        cls.legacy.empresas_acceso.add(cls.empresa)
        cls.old = CitaClinica.objects.create(empresa=cls.empresa, paciente=cls.paciente, profesional=cls.profesional,
            fecha_hora=cls.NOW + timedelta(days=5), estado="confirmada", motivo="Recordatorio anterior QA",
            es_recordatorio_tratamiento=True, tratamiento_recordatorio="RECORDATORIO ANTERIOR QA", observaciones="Nota anterior íntegra QA")
        cls.foreign = CitaClinica.objects.create(empresa=cls.empresas[1], paciente=cls.pacientes[1],
            fecha_hora=cls.NOW + timedelta(days=5), motivo="Recordatorio ajeno QA", es_recordatorio_tratamiento=True,
            tratamiento_recordatorio="NO MOSTRAR OTRA EMPRESA QA")
        cls.other_patient = CitaClinica.objects.create(empresa=cls.empresa, paciente=cls.otro,
            fecha_hora=cls.NOW + timedelta(days=5), motivo="Recordatorio otro paciente QA", es_recordatorio_tratamiento=True,
            tratamiento_recordatorio="NO MOSTRAR OTRO PACIENTE QA")
        cls.normal = CitaClinica.objects.create(empresa=cls.empresa, paciente=cls.paciente,
            fecha_hora=cls.NOW + timedelta(days=5), motivo="NO MOSTRAR CITA NORMAL QA")
        cls.historia = HistoriaClinicaEspecialidad.objects.create(empresa=cls.empresa, paciente=cls.paciente,
            tipo="capilar", creado_por=cls.owner, diagnostico="DIAGNOSTICO PRIVADO QA",
            historia_enfermedad_actual="HISTORIA PRIVADA QA", plan_tratamiento="PLAN ANTERIOR QA",
            datos_especialidad={"dato_historico_qa": ["conservar"]})
        cls.draft = BorradorFormularioClinico.objects.create(empresa=cls.empresa, paciente=cls.paciente,
            usuario=cls.owner, clave="reminder-ui-isolation-qa", revision=3,
            contenido={"diagnostico": "DIAGNOSTICO SIN GUARDAR QA", "plan_tratamiento": "PLAN SIN GUARDAR QA"})

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start(); self.addCleanup(clock.stop)
        self.client.force_login(self.owner)
        adapter = patch("clinica.specialty_reminders._adaptador_recordatorios_empresa", return_value=None)
        self.adapter = adapter.start(); self.addCleanup(adapter.stop)
        sync = patch("clinica.views._sincronizar_agenda_desde_cita_clinica")
        self.sync = sync.start(); self.addCleanup(sync.stop)
        seed = patch("clinica.views.asegurar_profesionales_agenda_base")
        self.seed = seed.start(); self.addCleanup(seed.stop)
        for target in ("crm.services.urlopen", "django.core.mail.EmailMessage.send", "socket.create_connection"):
            blocker = patch(target, side_effect=AssertionError(f"No real reminder transport: {target}"))
            blocker.start(); self.addCleanup(blocker.stop)

    def url(self, *, empresa=None, paciente=None, tipo="capilar", app=False):
        empresa, paciente = empresa or self.empresa, paciente or self.paciente
        return reverse(self.ROUTE, args=[empresa.slug, paciente.pk, tipo]) + ("?app=1" if app else "")

    def payload(self, **changes):
        return {"tratamiento": "Control rápido QA", "fecha": "2027-01-20", "hora": "10:15",
                "periodo": "AM", "profesional": str(self.profesional.pk), "nota": "Nota del recordatorio QA", **changes}

    def direct(self, *, actor=None, empresa=None, paciente=None, tipo="capilar", method="get", data=None):
        from .specialty_reminders import recordatorios_especialidad

        actor, empresa, paciente = actor or self.owner, empresa or self.empresa, paciente or self.paciente
        request = getattr(RequestFactory(), method)(self.url(empresa=empresa, paciente=paciente, tipo=tipo), data or {})
        request.user = Usuario.objects.get(pk=actor.pk)
        request.session = {}
        return recordatorios_especialidad(request, empresa.slug, paciente.pk, tipo)

    def assert_no_writes(self, queries):
        self.assertEqual([row["sql"] for row in queries if re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP)\b", row["sql"], re.I)], [])

    def clinical_snapshot(self):
        return (list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()),
                list(BorradorFormularioClinico.objects.order_by("pk").values()))

    def html(self, response):
        self.assertIn("application/json", response["Content-Type"])
        self.assertIn("no-store", response.get("Cache-Control", ""))
        return response.json()["html"]

    def test_open_web_and_app_are_read_only_and_scope_records_to_patient(self):
        before = self.clinical_snapshot()
        for app in (False, True):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url(app=app))
            self.assertEqual(response.status_code, 200)
            self.assert_no_writes(queries)
            html = self.html(response)
            self.assertIn("RECORDATORIO ANTERIOR QA", html)
            for private in ("NO MOSTRAR OTRA EMPRESA QA", "NO MOSTRAR OTRO PACIENTE QA", "NO MOSTRAR CITA NORMAL QA",
                            "DIAGNOSTICO PRIVADO QA", "HISTORIA PRIVADA QA", "DIAGNOSTICO SIN GUARDAR QA", "PROFESIONAL INACTIVO QA"):
                self.assertNotIn(private, html)
            self.assertNotIn(self.profesionales[1].nombre, html)
        self.seed.assert_not_called(); self.sync.assert_not_called()
        self.assertEqual(self.clinical_snapshot(), before)

    def test_head_checks_permission_without_patient_catalog_or_calendar_queries(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.head(self.url(app=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assert_no_writes(queries)
        for table in ("clinica_paciente", "clinica_citaclinica", "clinica_profesionalsalud"):
            self.assertFalse(any(table in row["sql"].lower() for row in queries))
        self.seed.assert_not_called(); self.sync.assert_not_called()

    def test_all_four_companies_can_open_their_own_reminders_without_initialization(self):
        before = ProfesionalSalud.objects.count()
        for empresa, paciente in zip(self.empresas, self.pacientes):
            for app in (False, True):
                response = self.client.get(self.url(empresa=empresa, paciente=paciente, app=app))
                self.assertEqual(response.status_code, 200)
                self.assertIn(paciente.nombre, self.html(response))
        self.assertEqual(ProfesionalSalud.objects.count(), before)
        self.seed.assert_not_called(); self.sync.assert_not_called()

    def test_programming_one_reminder_reuses_calendar_hook_and_preserves_clinical_content(self):
        before, old = self.clinical_snapshot(), CitaClinica.objects.get(pk=self.old.pk).__dict__.copy()
        count = CitaClinica.objects.count()
        response = self.client.post(self.url(app=True), self.payload())
        self.assertEqual(response.status_code, 201)
        self.assertIs(response.json()["ok"], True)
        self.assertEqual(CitaClinica.objects.count(), count + 1)
        cita = CitaClinica.objects.latest("pk")
        self.assertEqual((cita.empresa_id, cita.paciente_id, cita.profesional_id), (self.empresa.pk, self.paciente.pk, self.profesional.pk))
        self.assertTrue(cita.es_recordatorio_tratamiento)
        self.assertEqual(cita.tratamiento_recordatorio, "Control rápido QA")
        self.assertEqual(cita.motivo, "Recordatorio: Control rápido QA")
        self.assertEqual(cita.observaciones, "Nota del recordatorio QA")
        self.assertEqual((cita.estado, cita.canal), ("confirmada", "recepcion"))
        self.assertEqual(timezone.localtime(cita.fecha_hora).strftime("%Y-%m-%d %H:%M"), "2027-01-20 10:15")
        self.sync.assert_called_once()
        synced = self.sync.call_args.args[0]
        self.assertEqual(synced.pk, cita.pk)
        self.assertEqual(synced._restriccion_usuario.pk, self.owner.pk)
        self.assertEqual(self.clinical_snapshot(), before)
        self.old.refresh_from_db()
        self.assertEqual(self.old.tratamiento_recordatorio, old["tratamiento_recordatorio"])
        self.assertEqual(self.old.observaciones, old["observaciones"])
        self.assertIn("Control rápido QA", self.html(response))

    def test_current_staff_permission_is_independent_from_calendar_and_other_specialties(self):
        self.client.force_login(self.staff)
        self.assertFalse(self.staff.tiene_permiso_erp("puede_crear_citas", self.empresa))
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        response = self.client.post(self.url(), self.payload(profesional=""))
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(CitaClinica.objects.latest("pk").profesional_id)
        self.assertEqual(self.client.get(self.url(tipo="medicina_estetica")).status_code, 403)

    def test_legacy_reminder_and_clinical_permissions_remain_supported(self):
        self.client.force_login(self.legacy)
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.post(self.url(), self.payload()).status_code, 201)

    def test_specialty_edit_permission_alone_does_not_authorize_reminders(self):
        self.client.force_login(self.denied)
        before = CitaClinica.objects.count()
        for method in ("get", "post", "head"):
            with CaptureQueriesContext(connection) as queries:
                response = getattr(self.client, method)(self.url(), self.payload() if method == "post" else {})
            self.assertIn(response.status_code, (302, 403))
            self.assertFalse(any('"clinica_paciente"' in row["sql"].lower() for row in queries))
            with CaptureQueriesContext(connection) as direct_queries:
                direct = self.direct(actor=self.denied, method=method, data=self.payload() if method == "post" else {})
            self.assertEqual(direct.status_code, 403)
            self.assertFalse(any('"clinica_paciente"' in row["sql"].lower() for row in direct_queries))
        self.assertEqual(CitaClinica.objects.count(), before)
        self.sync.assert_not_called()

    def test_reminder_permission_alone_does_not_open_private_specialties(self):
        RolSistema.objects.filter(pk=self.rol.pk).update(puede_crear_capilar=False, puede_editar_capilar=False)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.post(self.url(), self.payload()).status_code, 403)
        self.sync.assert_not_called()

    def test_patient_company_and_per_company_roles_are_checked_on_each_request(self):
        self.assertEqual(self.client.get(self.url(paciente=self.pacientes[1])).status_code, 404)
        self.assertEqual(self.client.post(self.url(paciente=self.pacientes[1]), self.payload()).status_code, 404)
        self.client.force_login(self.staff)
        self.assertIn(self.client.get(self.url(empresa=self.empresas[1], paciente=self.pacientes[1])).status_code, (302, 403))
        self.assertEqual(self.direct(actor=self.staff, empresa=self.empresas[1], paciente=self.pacientes[1]).status_code, 403)
        self.staff.empresas_acceso.add(self.empresas[1])
        UsuarioEmpresaPermiso.objects.create(usuario=self.staff, empresa=self.empresas[1], rol_sistema=self.no_role, activo=True)
        self.assertIn(self.client.get(self.url(empresa=self.empresas[1], paciente=self.pacientes[1])).status_code, (302, 403))
        self.assertEqual(self.direct(actor=self.staff, empresa=self.empresas[1], paciente=self.pacientes[1]).status_code, 403)
        self.sync.assert_not_called()

    def test_inactive_license_or_clinical_module_denies_before_patient_access(self):
        for updates in ({"activa": False}, {"estado_licencia": "suspendida"}):
            Empresa.objects.filter(pk=self.empresa.pk).update(**updates)
            self.assertIn(self.client.get(self.url()).status_code, (302, 403, 404))
            self.assertEqual(self.direct().status_code, 403)
            Empresa.objects.filter(pk=self.empresa.pk).update(activa=True, estado_licencia="activa")
        EmpresaModulo.objects.filter(empresa=self.empresa, modulo=self.modulo).update(activo=False)
        self.assertIn(self.client.get(self.url()).status_code, (302, 403))
        self.assertEqual(self.direct().status_code, 403)
        self.sync.assert_not_called()

    def test_anonymous_and_nursing_cannot_open_or_program(self):
        self.assertEqual(self.client.get(self.url(tipo="enfermeria")).status_code, 403)
        self.assertEqual(self.client.post(self.url(tipo="enfermeria"), self.payload()).status_code, 403)
        self.client.logout()
        for app in (False, True):
            response = self.client.get(self.url(app=app))
            self.assertEqual(response.status_code, 403)
            self.assertIs(response.json()["ok"], False)
        self.sync.assert_not_called()

    def test_foreign_or_inactive_professional_is_not_accepted_or_scheduled(self):
        before = CitaClinica.objects.count()
        for profesional in (self.profesionales[1], self.inactivo):
            response = self.client.post(self.url(), self.payload(profesional=str(profesional.pk)))
            self.assertEqual(response.status_code, 400)
            self.assertIs(response.json()["ok"], False)
        self.assertEqual(CitaClinica.objects.count(), before)
        self.sync.assert_not_called()

    def test_incomplete_or_invalid_request_keeps_fields_and_does_not_save_clinical_text(self):
        before = self.clinical_snapshot()
        count = CitaClinica.objects.count()
        for changes in ({"tratamiento": ""}, {"fecha": ""}, {"hora": "10:17"}, {"periodo": "XX"},
                        {"fecha": "not-a-date"}, {"fecha": "2026-12-14"}):
            response = self.client.post(self.url(), self.payload(**changes))
            self.assertEqual(response.status_code, 400)
            self.assertIs(response.json()["ok"], False)
            self.assertIn("Nota del recordatorio QA", self.html(response))
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertEqual(self.clinical_snapshot(), before)
        self.sync.assert_not_called()

    def test_unknown_or_duplicate_fields_cannot_override_patient_company_or_clinical_content(self):
        count, before = CitaClinica.objects.count(), self.clinical_snapshot()
        for extra in ({"empresa": str(self.empresas[1].pk)}, {"paciente": str(self.otro.pk)},
                      {"creado_por": str(self.staff.pk)}, {"diagnostico": "NEVER SAVE QA"}, {"app": "1"},
                      {"accion": "guardar_capilar"}):
            response = self.client.post(self.url(), self.payload(**extra))
            self.assertEqual(response.status_code, 400)
        raw = urlencode(self.payload()) + "&tratamiento=SECOND-QA"
        response = self.client.post(self.url(), raw, content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 400)
        for query in ("app=0", "app=1&app=1", "empresa=other", "tipo=enfermeria"):
            self.assertEqual(self.client.get(self.url() + "?" + query).status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertEqual(self.clinical_snapshot(), before)
        self.sync.assert_not_called()

    def test_no_agendar_blocks_programming_without_disclosing_hidden_reason(self):
        Paciente.objects.filter(pk=self.paciente.pk).update(no_agendar=True, motivo_no_agendar="REASON PRIVATE QA")
        self.client.force_login(self.staff)
        count = CitaClinica.objects.count()
        response = self.client.post(self.url(), self.payload())
        self.assertEqual(response.status_code, 403)
        html = self.html(response)
        self.assertIn("NO AGENDAR", html)
        self.assertNotIn("REASON PRIVATE QA", html)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertTrue(CitaClinica.objects.filter(pk=self.old.pk).exists())
        self.sync.assert_not_called()

    def test_model_recheck_prevents_race_after_permission_and_form_validation(self):
        def persisted_restriction(paciente_id, empresa_id, *, bloquear=False, **kwargs):
            if bloquear:
                raise ValidationError(MENSAJE_NO_AGENDAR, code="paciente_no_agendar")
            return validar_paciente_para_cita(paciente_id, empresa_id, bloquear=False, **kwargs)
        count = CitaClinica.objects.count()
        with patch("clinica.restricciones_citas.validar_paciente_para_cita", side_effect=persisted_restriction):
            response = self.client.post(self.url(), self.payload())
        self.assertIn(response.status_code, (400, 403))
        self.assertIn("NO AGENDAR", self.html(response))
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_sync_failure_reports_saved_reminder_without_creating_a_second_record(self):
        self.sync.side_effect = RuntimeError("SYNTHETIC-PRIVATE-SYNC-DETAIL")
        count = CitaClinica.objects.count()
        response = self.client.post(self.url(), self.payload())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CitaClinica.objects.count(), count + 1)
        html = self.html(response)
        self.assertIn("Control rápido QA", html)
        self.assertNotIn("SYNTHETIC-PRIVATE-SYNC-DETAIL", html)
        self.assertIn("sincron", html.lower())

    def test_saved_calendar_record_survives_fragment_failure_with_frontend_success_contract(self):
        count = CitaClinica.objects.count()
        with patch("clinica.specialty_reminders._fragment", side_effect=RuntimeError("PRIVATE-RENDER-ERROR-QA")):
            response = self.client.post(self.url(), self.payload())
        self.assertEqual(response.status_code, 201)
        self.assertIs(response.json()["ok"], True)
        html = self.html(response)
        self.assertIn("data-specialty-reminder-content", html)
        self.assertIn("data-reminder-saved", html)
        self.assertNotIn("PRIVATE-RENDER-ERROR-QA", html)
        self.assertNotIn("data-specialty-reminder-form", html)
        self.assertEqual(CitaClinica.objects.count(), count + 1)
        self.sync.assert_called_once()
        self.assertIn("Control rápido QA", self.html(self.client.get(self.url())))

    def test_fragment_failure_before_saving_is_unavailable_and_has_no_calendar_effect(self):
        count = CitaClinica.objects.count()
        with patch("clinica.specialty_reminders._fragment", side_effect=RuntimeError("PRIVATE-RENDER-ERROR-QA")):
            response = self.client.get(self.url())
            self.assertEqual(response.status_code, 503)
            response = self.client.post(self.url(), self.payload(tratamiento=""))
            self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE-RENDER-ERROR-QA", response.content.decode())
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_standard_csrf_is_required_for_actual_http_post(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        count = CitaClinica.objects.count()
        denied = protected.post(self.url(), self.payload())
        self.assertIn(denied.status_code, (302, 403))
        self.assertEqual(CitaClinica.objects.count(), count)
        response = protected.get(self.url())
        self.assertEqual(response.status_code, 200)
        token = protected.cookies[settings.CSRF_COOKIE_NAME].value
        response = protected.post(self.url(), self.payload(csrfmiddlewaretoken=token))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CitaClinica.objects.count(), count + 1)

    def test_legacy_multiline_creation_keeps_partial_success_and_existing_redirect(self):
        url = reverse("clinica_crear_recordatorios_tratamiento", args=[self.empresa.slug, self.paciente.pk])
        before, count = self.clinical_snapshot(), CitaClinica.objects.count()
        response = self.client.post(url, {
            "tratamiento[]": ["LEGACY-VALID-QA", ""], "fecha[]": ["2027-01-20", "2027-01-21"],
            "hora[]": ["02:30", "03:00"], "periodo[]": ["PM", "PM"],
            "profesional[]": [str(self.profesional.pk), ""], "nota[]": ["LEGACY NOTE QA", "INVALID ROW QA"],
            "next": "seguimientos",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("clinica_seguimientos_paciente", args=[self.empresa.slug, self.paciente.pk]))
        self.assertEqual(CitaClinica.objects.count(), count + 1)
        self.assertTrue(CitaClinica.objects.filter(tratamiento_recordatorio="LEGACY-VALID-QA", observaciones="LEGACY NOTE QA").exists())
        self.assertFalse(CitaClinica.objects.filter(observaciones="INVALID ROW QA").exists())
        self.sync.assert_called_once()
        self.assertEqual(self.clinical_snapshot(), before)

    def queue_adapter(self, *, result=1):
        service = ServicioClinico.objects.create(empresa=self.empresa, nombre="Control de cola QA",
            categoria="control", activo=True, duracion_minutos=30)
        adapter = SimpleNamespace(
            puede_programar_recordatorios_tratamiento=Mock(return_value=True),
            contexto_recordatorios_tratamiento=Mock(return_value={
                "recordatorios_whatsapp": [],
                "servicios_recordatorios": ServicioClinico.objects.filter(empresa=self.empresa, activo=True),
            }),
            programar_recordatorios_whatsapp=Mock(return_value=result),
        )
        self.adapter.return_value = adapter
        return adapter, service

    def queue_payload(self, service, **changes):
        return {"tratamiento": "Control de cola QA", "fecha": "2027-01-20", "fecha_recomendada": "2027-01-27",
                "profesional": str(self.profesional.pk), "servicio": str(service.pk), "nota": "Nota de cola QA", **changes}

    def test_existing_whatsapp_queue_opens_its_fields_and_does_not_mix_calendar_records(self):
        adapter, _service = self.queue_adapter()
        before = CitaClinica.objects.count()
        response = self.client.get(self.url(app=True))
        self.assertEqual(response.status_code, 200)
        html = self.html(response)
        markup = _ReminderMarkup(html)
        names = {name for form in markup.forms for name in form["fields"]}
        self.assertTrue({"fecha_recomendada", "servicio", "profesional"}.issubset(names))
        self.assertFalse({"hora", "periodo"}.intersection(names))
        self.assertNotIn("RECORDATORIO ANTERIOR QA", html)
        self.assertEqual(CitaClinica.objects.count(), before)
        adapter.contexto_recordatorios_tratamiento.assert_called()
        adapter.programar_recordatorios_whatsapp.assert_not_called()
        self.seed.assert_not_called(); self.sync.assert_not_called()

    def test_existing_whatsapp_queue_is_called_with_current_user_and_same_company_patient(self):
        adapter, service = self.queue_adapter()
        before, count = self.clinical_snapshot(), CitaClinica.objects.count()
        response = self.client.post(self.url(app=True), self.queue_payload(service))
        self.assertEqual(response.status_code, 201)
        self.assertIs(response.json()["ok"], True)
        adapter.programar_recordatorios_whatsapp.assert_called_once()
        call = adapter.programar_recordatorios_whatsapp.call_args.kwargs
        self.assertEqual(call["usuario"].pk, self.owner.pk)
        self.assertEqual(call["empresa"].pk, self.empresa.pk)
        self.assertEqual(call["paciente_id"], self.paciente.pk)
        datos = call["datos"]
        values = datos.getlist if hasattr(datos, "getlist") else datos.__getitem__
        for name, expected in (("tratamiento[]", "Control de cola QA"), ("fecha[]", "2027-01-20"),
                               ("fecha_recomendada[]", "2027-01-27"), ("servicio[]", str(service.pk)),
                               ("profesional[]", str(self.profesional.pk)), ("nota[]", "Nota de cola QA")):
            self.assertEqual(values(name), [expected])
        self.assertNotIn("hora[]", datos); self.assertNotIn("periodo[]", datos)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertEqual(self.clinical_snapshot(), before)
        self.sync.assert_not_called()

    def test_queue_list_does_not_expose_foreign_rows_and_escapes_treatment_text(self):
        adapter, service = self.queue_adapter()
        own = SimpleNamespace(empresa_id=self.empresa.pk, paciente_id=self.paciente.pk, tipo="tratamiento",
            programada_para=self.NOW + timedelta(days=5), fecha_recomendada=(self.NOW + timedelta(days=8)).date(),
            tratamiento="<script>QUEUE-XSS-QA</script>", profesional_id=self.profesional.pk, profesional=self.profesional,
            servicio_id=service.pk, servicio=service, estado="pendiente", get_estado_display=lambda: "Pendiente")
        adapter.contexto_recordatorios_tratamiento.return_value["recordatorios_whatsapp"] = [
            SimpleNamespace(empresa_id=self.empresas[1].pk, tratamiento="FOREIGN-QUEUE-QA"),
            SimpleNamespace(empresa_id=self.empresa.pk, paciente_id=self.otro.pk, tratamiento="OTHER-PATIENT-QUEUE-QA"),
            own,
        ]
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        html = self.html(response)
        self.assertIn("&lt;script&gt;QUEUE-XSS-QA&lt;/script&gt;", html)
        self.assertNotIn("<script>QUEUE-XSS-QA</script>", html)
        self.assertNotIn("FOREIGN-QUEUE-QA", html)
        self.assertNotIn("OTHER-PATIENT-QUEUE-QA", html)
        adapter.programar_recordatorios_whatsapp.assert_not_called()

    def test_existing_queue_deduplication_is_honored_without_calendar_fallback(self):
        adapter, service = self.queue_adapter(result=0)
        count = CitaClinica.objects.count()
        response = self.client.post(self.url(), self.queue_payload(service))
        self.assertIn(response.status_code, (200, 201))
        self.assertIs(response.json()["ok"], True)
        self.assertEqual(CitaClinica.objects.count(), count)
        adapter.programar_recordatorios_whatsapp.assert_called_once()
        self.sync.assert_not_called()

    def test_saved_queue_record_keeps_success_contract_when_refreshing_fragment_fails(self):
        adapter, service = self.queue_adapter()
        count = CitaClinica.objects.count()
        with patch("clinica.specialty_reminders._fragment", side_effect=RuntimeError("PRIVATE-QUEUE-RENDER-QA")):
            response = self.client.post(self.url(), self.queue_payload(service))
        self.assertEqual(response.status_code, 201)
        self.assertIs(response.json()["ok"], True)
        html = self.html(response)
        self.assertIn("data-specialty-reminder-content", html)
        self.assertIn("data-reminder-saved", html)
        self.assertNotIn("PRIVATE-QUEUE-RENDER-QA", html)
        adapter.programar_recordatorios_whatsapp.assert_called_once()
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_saved_queue_record_is_confirmed_even_when_reading_back_the_queue_fails(self):
        adapter, service = self.queue_adapter()
        context = adapter.contexto_recordatorios_tratamiento.return_value
        adapter.contexto_recordatorios_tratamiento.side_effect = [context, RuntimeError("PRIVATE-QUEUE-REFRESH-QA")]
        response = self.client.post(self.url(), self.queue_payload(service))
        self.assertEqual(response.status_code, 201)
        self.assertIs(response.json()["ok"], True)
        html = self.html(response)
        self.assertIn("data-specialty-reminder-content", html)
        self.assertIn("data-reminder-saved", html)
        self.assertNotIn("PRIVATE-QUEUE-REFRESH-QA", html)
        adapter.programar_recordatorios_whatsapp.assert_called_once()
        self.sync.assert_not_called()

    def test_unavailable_existing_queue_context_does_not_fall_back_to_calendar(self):
        adapter, service = self.queue_adapter()
        adapter.contexto_recordatorios_tratamiento.side_effect = RuntimeError("PRIVATE-QUEUE-CONTEXT-QA")
        count = CitaClinica.objects.count()
        for method in ("get", "post"):
            response = getattr(self.client, method)(self.url(), self.queue_payload(service) if method == "post" else {})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("PRIVATE-QUEUE-CONTEXT-QA", response.content.decode())
        self.assertEqual(CitaClinica.objects.count(), count)
        adapter.programar_recordatorios_whatsapp.assert_not_called()
        self.sync.assert_not_called()

    def test_existing_queue_errors_never_fall_back_to_calendar_or_expose_internal_details(self):
        adapter, service = self.queue_adapter()
        count = CitaClinica.objects.count()
        for error, expected in ((ValidationError("Revise el recordatorio QA"), 400),
                                (PermissionDenied("No autorizado QA"), 403),
                                (RuntimeError("PRIVATE-QUEUE-ERROR-QA"), 503)):
            adapter.programar_recordatorios_whatsapp.side_effect = error
            response = self.client.post(self.url(), self.queue_payload(service))
            self.assertEqual(response.status_code, expected)
            self.assertIs(response.json()["ok"], False)
            self.assertNotIn("PRIVATE-QUEUE-ERROR-QA", response.content.decode())
            self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_present_but_unavailable_queue_adapter_fails_closed(self):
        from .specialty_reminders import _AdaptadorNoDisponible

        self.adapter.side_effect = _AdaptadorNoDisponible()
        count = CitaClinica.objects.count()
        for method in ("get", "post"):
            response = getattr(self.client, method)(self.url(), self.payload() if method == "post" else {})
            self.assertEqual(response.status_code, 503)
            self.assertIs(response.json()["ok"], False)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_queue_requires_own_active_professional_service_and_recommendation_after_send_date(self):
        adapter, service = self.queue_adapter()
        foreign_service = ServicioClinico.objects.create(empresa=self.empresas[1], nombre="Servicio ajeno cola QA",
            categoria="control", activo=True, duracion_minutos=30)
        count = CitaClinica.objects.count()
        for changes in ({"profesional": ""}, {"servicio": ""}, {"profesional": str(self.inactivo.pk)},
                        {"profesional": str(self.profesionales[1].pk)}, {"servicio": str(foreign_service.pk)},
                        {"fecha_recomendada": "2027-01-19"}, {"fecha": "2026-12-15"}):
            response = self.client.post(self.url(), self.queue_payload(service, **changes))
            self.assertEqual(response.status_code, 400)
            self.assertIs(response.json()["ok"], False)
        adapter.programar_recordatorios_whatsapp.assert_not_called()
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_button_tag_covers_eight_specialties_and_never_includes_a_reminder_form(self):
        template = Template("{% load specialty_reminders %}{% specialty_reminder_button empresa paciente tipo %}")
        for empresa, paciente in zip(self.empresas, self.pacientes):
            for tipo in self.TYPES:
                request = RequestFactory().get(self.url(empresa=empresa, paciente=paciente, tipo=tipo, app=True))
                request.user = self.owner
                rendered = template.render(RequestContext(request, {"empresa": empresa, "paciente": paciente, "tipo": tipo}))
                self.assertIn("Abrir recordatorios", rendered)
                nodes = _ReminderMarkup(rendered)
                openers = [attrs for tag, attrs, _ in nodes.events if "data-specialty-reminders-open" in attrs]
                self.assertEqual(len(openers), 1)
                self.assertEqual(openers[0].get("type"), "button")
                self.assertEqual(openers[0].get("data-reminders-url"), self.url(empresa=empresa, paciente=paciente, tipo=tipo, app=True))
                self.assertFalse(nodes.forms)
                self.assertFalse(any(tag in {"input", "textarea", "select"} for tag, _attrs, _form in nodes.events))
        for actor, tipo in ((self.denied, "capilar"), (self.owner, "enfermeria")):
            request.user = actor
            rendered = template.render(RequestContext(request, {"empresa": self.empresa, "paciente": self.paciente, "tipo": tipo}))
            self.assertNotIn("data-specialty-reminders-open", rendered)

    def test_button_is_below_diagnosis_before_plan_across_web_inline_and_app(self):
        cases = []
        for tipo in self.TYPES:
            for app in (False, True):
                if tipo in {"evaluacion_integral", "tricopigmentacion"}:
                    url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, self.paciente.pk])
                    params = {"app": "1", "formulario": tipo} if app else (
                        {"seccion": "especialidad", "tipo": tipo} if tipo == "evaluacion_integral" else {"seccion": "tricopigmentacion"})
                else:
                    url = reverse("clinica_crear_historia_especialidad", args=[self.empresa.slug, self.paciente.pk, tipo])
                    params = {"app": "1"} if app else {}
                    if tipo in {"camara_hiperbarica", "terapias_postquirurgicas"}:
                        params["seccion"] = "seguimiento"
                cases.append((tipo, app, url + ("?" + urlencode(params) if params else "")))
        cases.append(("inline-capilar", False, reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, self.paciente.pk]) + "?seccion=especialidad&tipo=capilar"))
        for tipo, app, url in cases:
            with self.subTest(tipo=tipo, app=app):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                markup = _ReminderMarkup(response.content.decode())
                self.assertLessEqual(markup.max_depth, 1)
                diagnoses = [(index, form) for index, (tag, attrs, form) in enumerate(markup.events)
                             if tag == "textarea" and attrs.get("name", "").split("-")[-1] == "diagnostico"]
                self.assertTrue(diagnoses)
                for index, form in diagnoses:
                    openers = [j for j, (_tag, attrs, parent) in enumerate(markup.events)
                               if parent == form and "data-specialty-reminders-open" in attrs]
                    plans = [j for j, (tag, attrs, parent) in enumerate(markup.events)
                             if parent == form and tag == "textarea" and attrs.get("name", "").split("-")[-1] == "plan_tratamiento"]
                    self.assertEqual(len(openers), 1)
                    self.assertTrue(plans)
                    self.assertLess(index, openers[0]); self.assertLess(openers[0], plans[0])
                    self.assertFalse({"tratamiento", "fecha", "hora", "periodo", "nota"}.intersection(markup.forms[form]["fields"]))
        nursing = self.client.get(reverse("clinica_crear_historia_especialidad", args=[self.empresa.slug, self.paciente.pk, "enfermeria"]))
        self.assertEqual(nursing.status_code, 200)
        self.assertNotContains(nursing, "data-specialty-reminders-open")
