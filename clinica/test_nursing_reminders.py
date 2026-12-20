"""Programar recordatorios no amplía el acceso clínico del perfil limitado."""

from datetime import date
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from . import test_specialty_reminders as legacy
from . import views
from .models import CitaClinica, Paciente, TipoRecordatorioTratamiento
from .specialty_reminders import puede_programar_recordatorios_enfermeria


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", TIME_ZONE="America/Tegucigalpa")
class NursingReminderTests(TestCase):
    NOW = legacy.SpecialtyReminderTests.NOW
    SLUGS = legacy.SpecialtyReminderTests.SLUGS
    TYPES = legacy.SpecialtyReminderTests.TYPES
    ROUTE = legacy.SpecialtyReminderTests.ROUTE
    BASE = "2027-01-31T08:00"
    setUpTestData = classmethod(legacy.SpecialtyReminderTests.setUpTestData.__func__)
    url = legacy.SpecialtyReminderTests.url
    payload = legacy.SpecialtyReminderTests.payload
    direct = legacy.SpecialtyReminderTests.direct
    html = legacy.SpecialtyReminderTests.html
    clinical_snapshot = legacy.SpecialtyReminderTests.clinical_snapshot

    def setUp(self):
        legacy.SpecialtyReminderTests.setUp(self)
        self.nursing_role = RolSistema.objects.create(
            nombre="Permiso de recomendaciones QA", codigo="nursing-reminders-explicit-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_ver_enfermeria=True,
            puede_escribir_enfermeria=True, puede_crear_recordatorios_paciente=True,
        )
        self.nurse = Usuario.objects.create_user(username="recordatorio-enfermeria-qa",
            empresa=self.empresa, rol_sistema=self.nursing_role)
        self.nurse.empresas_acceso.add(*self.empresas)
        self.client.force_login(self.nurse)
        for paciente in self.pacientes:
            Paciente.objects.filter(pk=paciente.pk).update(
                identidad=f"NURSE-PRIVATE-ID-{paciente.pk}", telefono="NURSE-PRIVATE-PHONE",
                whatsapp="NURSE-PRIVATE-WHATSAPP", correo="nurse-private@example.test",
                direccion="NURSE-PRIVATE-ADDRESS", alergias="NURSE-PRIVATE-ALLERGY",
            )
            paciente.refresh_from_db()

    def nursing_url(self, empresa=None, paciente=None, app=False):
        return self.url(empresa=empresa, paciente=paciente, tipo="enfermeria", app=app)

    def typed_payload(self, key):
        return {"tipo_recordatorio[]": [key], "fecha_atencion": self.BASE,
                "hora[]": ["09:00"], "periodo[]": ["AM"], "profesional[]": [""],
                "nota[]": ["Recomendación registrada por Enfermería QA"]}

    def assert_private_absent(self, html, paciente):
        for value in (paciente.identidad, paciente.telefono, paciente.whatsapp, paciente.correo,
                      paciente.direccion, paciente.alergias, paciente.expediente_codigo,
                      "DIAGNOSTICO PRIVADO QA", "HISTORIA PRIVADA QA"):
            self.assertNotIn(value, html)

    def test_explicit_capability_does_not_require_nursing_note_or_patient_read_access(self):
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(
            puede_ver_pacientes=False, puede_ver_enfermeria=False, puede_escribir_enfermeria=False)
        actor = Usuario.objects.get(pk=self.nurse.pk)
        self.assertTrue(puede_programar_recordatorios_enfermeria(actor, self.empresa))
        response = self.client.get(self.nursing_url())
        self.assertEqual(response.status_code, 200)
        self.assert_private_absent(self.html(response), self.paciente)
        self.assertNotIn("data-reminder-type-builder", self.html(response))
        for tipo in self.TYPES:
            self.assertEqual(self.direct(actor=actor, tipo=tipo).status_code, 403)

    def test_all_four_clinics_web_and_app_can_open_without_private_fields_or_catalog_management(self):
        before = self.clinical_snapshot()
        for empresa, paciente in zip(self.empresas, self.pacientes):
            for app in (False, True):
                with self.subTest(empresa=empresa.slug, app=app):
                    response = self.client.get(self.nursing_url(empresa, paciente, app))
                    self.assertEqual(response.status_code, 200)
                    html = self.html(response)
                    self.assertIn(paciente.nombre, html)
                    self.assert_private_absent(html, paciente)
                    self.assertNotIn("data-reminder-type-builder", html)
                    self.assertNotIn('value="crear_tipo"', html)
                    self.assertEqual(self.client.head(self.nursing_url(empresa, paciente, app)).status_code, 200)
        self.assertEqual(self.clinical_snapshot(), before)
        self.sync.assert_not_called()
        self.seed.assert_not_called()

    def test_nurse_programs_one_and_half_months_using_existing_company_type_in_web_and_app(self):
        before = self.clinical_snapshot()
        normal_before = list(CitaClinica.objects.filter(es_recordatorio_tratamiento=False).values())
        count = CitaClinica.objects.count()
        for empresa, paciente in zip(self.empresas, self.pacientes):
            tipo = TipoRecordatorioTratamiento.objects.create(empresa=empresa, nombre="Limpieza facial QA",
                meses=1, dias=15, creado_por=self.owner)
            for app in (False, True):
                with self.subTest(empresa=empresa.slug, app=app):
                    response = self.client.post(self.nursing_url(empresa, paciente, app), self.typed_payload(f"custom:{tipo.pk}"))
                    self.assertEqual(response.status_code, 201)
                    self.assertTrue(response.json()["ok"])
                    cita = CitaClinica.objects.latest("pk")
                    self.assertEqual((cita.empresa_id, cita.paciente_id), (empresa.pk, paciente.pk))
                    self.assertTrue(cita.es_recordatorio_tratamiento)
                    self.assertEqual(cita.tratamiento_recordatorio, "Limpieza facial QA")
                    self.assertEqual(timezone.localtime(cita.fecha_hora).date(), date(2027, 3, 15))
                    self.assertIsNone(cita.profesional_id)
                    self.assert_private_absent(self.html(response), paciente)
        self.assertEqual(CitaClinica.objects.count(), count + 8)
        self.assertEqual(self.sync.call_count, 8)
        self.assertEqual(self.clinical_snapshot(), before)
        self.assertEqual(list(CitaClinica.objects.filter(es_recordatorio_tratamiento=False).values()), normal_before)

    def test_removing_role_permission_denies_all_dialog_actions(self):
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(puede_crear_recordatorios_paciente=False)
        before = list(CitaClinica.objects.order_by("pk").values())
        for app in (False, True):
            for method in ("get", "head", "post"):
                response = getattr(self.client, method)(self.nursing_url(app=app), self.typed_payload("builtin:0") if method == "post" else {})
                self.assertIn(response.status_code, (302, 403))
                direct = self.direct(actor=self.nurse, tipo="enfermeria", method=method,
                    data=self.typed_payload("builtin:0") if method == "post" else {})
                self.assertEqual(direct.status_code, 403)
        self.assertEqual(list(CitaClinica.objects.order_by("pk").values()), before)
        self.sync.assert_not_called()

    def test_restricted_users_cannot_create_company_types_even_without_patient_listing_permission(self):
        before = TipoRecordatorioTratamiento.objects.count()
        for can_view_patients in (True, False):
            RolSistema.objects.filter(pk=self.nursing_role.pk).update(puede_ver_pacientes=can_view_patients)
            for app in (False, True):
                response = self.client.post(self.nursing_url(app=app),
                    {"accion": "crear_tipo", "nombre": "NURSE MUST NOT CREATE TYPE", "plazo": "m1d15", "fecha_atencion": self.BASE})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), before)
        self.sync.assert_not_called()

    def test_cross_company_patient_type_and_professional_cannot_be_used(self):
        before = CitaClinica.objects.count()
        self.assertEqual(self.client.get(self.nursing_url(paciente=self.pacientes[1])).status_code, 404)
        foreign = TipoRecordatorioTratamiento.objects.create(empresa=self.empresas[1], nombre="TIPO AJENO QA", meses=1, dias=15)
        self.assertEqual(self.client.post(self.nursing_url(), self.typed_payload(f"custom:{foreign.pk}")).status_code, 400)
        payload = self.typed_payload("builtin:0")
        payload["profesional[]"] = [str(self.profesionales[1].pk)]
        self.assertEqual(self.client.post(self.nursing_url(), payload).status_code, 400)
        UsuarioEmpresaPermiso.objects.create(usuario=self.nurse, empresa=self.empresas[1], rol_sistema=self.no_role)
        self.assertEqual(self.direct(actor=self.nurse, empresa=self.empresas[1], paciente=self.pacientes[1], tipo="enfermeria").status_code, 403)
        self.assertEqual(CitaClinica.objects.count(), before)
        self.sync.assert_not_called()

    def test_readonly_company_module_and_membership_are_still_required(self):
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(solo_lectura_clinica=True)
        self.assertEqual(self.direct(actor=self.nurse, tipo="enfermeria").status_code, 403)
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(solo_lectura_clinica=False)
        for changes in ({"activa": False}, {"estado_licencia": "suspendida"}):
            Empresa.objects.filter(pk=self.empresa.pk).update(**changes)
            self.assertEqual(self.direct(actor=self.nurse, tipo="enfermeria").status_code, 403)
            Empresa.objects.filter(pk=self.empresa.pk).update(activa=True, estado_licencia="activa")
        EmpresaModulo.objects.filter(empresa=self.empresa, modulo=self.modulo).update(activo=False)
        self.assertEqual(self.direct(actor=self.nurse, tipo="enfermeria").status_code, 403)

    def test_restricted_legacy_get_redirects_to_safe_bridge_and_post_cannot_modify_or_delete(self):
        before = list(CitaClinica.objects.order_by("pk").values())
        for app in (False, True):
            old_url = reverse("clinica_seguimientos_paciente", args=[self.empresa.slug, self.paciente.pk]) + ("?app=1" if app else "")
            new_url = reverse("clinica_recordatorios_paciente", args=[self.empresa.slug, self.paciente.pk]) + ("?app=1" if app else "")
            for method in ("get", "head"):
                response = getattr(self.client, method)(old_url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], new_url)
            for action in ("editar_recordatorio", "eliminar_recordatorio"):
                for target in (self.old, self.normal):
                    response = self.client.post(old_url, {"accion": action, "recordatorio_id": str(target.pk), "tratamiento": "MUST NOT SAVE"})
                    self.assertEqual(response.status_code, 403)
            create_url = reverse("clinica_crear_recordatorios_tratamiento", args=[self.empresa.slug, self.paciente.pk])
            self.assertEqual(self.client.post(create_url + ("?app=1" if app else ""), self.payload()).status_code, 403)
        self.assertEqual(list(CitaClinica.objects.order_by("pk").values()), before)
        self.sync.assert_not_called()
        self.seed.assert_not_called()

    def test_legacy_mutations_deny_before_patient_lookup_and_initializer(self):
        for name, view in (("clinica_seguimientos_paciente", views.seguimientos_paciente),
                           ("clinica_crear_recordatorios_tratamiento", views.crear_recordatorios_tratamiento)):
            request = RequestFactory().post(reverse(name, args=[self.empresa.slug, self.paciente.pk]),
                {"accion": "eliminar_recordatorio", "recordatorio_id": str(self.old.pk)})
            request.user = self.nurse
            with CaptureQueriesContext(connection) as queries:
                with self.assertRaises(PermissionDenied):
                    view(request, self.empresa.slug, self.paciente.pk)
            self.assertFalse(any('"clinica_paciente"' in row["sql"].lower() for row in queries))
        self.seed.assert_not_called()
        self.sync.assert_not_called()

    def test_full_history_does_not_open_legacy_contacts_but_retains_existing_type_management(self):
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(puede_ver_historia_clinica=True, puede_crear_capilar=True)
        old_url = reverse("clinica_seguimientos_paciente", args=[self.empresa.slug, self.paciente.pk])
        response = self.client.get(old_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("clinica_recordatorios_paciente", args=[self.empresa.slug, self.paciente.pk]))
        response = self.client.post(self.nursing_url(),
            {"accion": "crear_tipo", "nombre": "Tipo clínico permitido QA", "plazo": "m1d15", "fecha_atencion": self.BASE})
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["ok"])
        self.sync.assert_not_called()

    def test_general_data_and_reminder_permission_do_not_grant_company_catalog_management(self):
        RolSistema.objects.filter(pk=self.nursing_role.pk).update(
            puede_ver_datos_generales_paciente=True, puede_ver_enfermeria=False, puede_escribir_enfermeria=False)
        before = TipoRecordatorioTratamiento.objects.count()
        response = self.client.get(self.nursing_url())
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("data-reminder-type-builder", self.html(response))
        response = self.client.post(self.nursing_url(),
            {"accion": "crear_tipo", "nombre": "CATALOGO NO AUTORIZADO QA", "plazo": "m1d15", "fecha_atencion": self.BASE})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), before)
        response = self.client.post(self.nursing_url(), self.typed_payload("builtin:0"))
        self.assertEqual(response.status_code, 201)
        self.assertTrue(CitaClinica.objects.latest("pk").es_recordatorio_tratamiento)
