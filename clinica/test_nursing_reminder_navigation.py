"""Recordatorios accesibles desde Enfermería sin abrir la ficha general."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from .models import HistoriaClinicaEspecialidad, Paciente


class NursingReminderNavigationTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.empresas, cls.pacientes = {}, {}
        for number, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(
                nombre=f"Recordatorios Enfermería QA {number}", slug=slug, tipo_solucion="clinica",
                estado_licencia="activa", rtn=f"NR-NAV-{number}",
            )
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            cls.empresas[slug] = empresa
            cls.pacientes[slug] = Paciente.objects.create(
                empresa=empresa, nombre=f"Paciente sintético enfermería {number}",
                expediente_codigo=f"NURSE-PRIVATE-{number}", identidad=f"080119909922{number}",
                telefono=f"5049911992{number}", whatsapp=f"5047711992{number}",
                correo=f"privado-reminder-{number}@example.invalid", direccion=f"Dirección reservada NR {number}",
                foto_perfil=f"clinica/pacientes/perfil/nurse-reminder-{number}.jpg",
            )
        cls.empresa = cls.empresas[cls.SLUGS[0]]
        cls.role = RolSistema.objects.create(
            nombre="Perfil recordatorios configurable QA", codigo="nursing-reminder-navigation-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_ver_enfermeria=True, puede_escribir_enfermeria=True,
            puede_crear_recordatorios_paciente=True,
        )
        cls.user = Usuario.objects.create_user(username="nursing-reminder-navigation", empresa=cls.empresa, rol_sistema=cls.role)
        cls.user.empresas_acceso.add(*cls.empresas.values())

    def setUp(self):
        self.client.force_login(self.user)

    def url(self, name, empresa, paciente, app=False, *extra):
        url = reverse(name, args=[empresa.slug, paciente.pk, *extra])
        return url + ("?app=1" if app else "")

    def assert_private_fields_absent(self, response, paciente):
        for value in (paciente.identidad, paciente.telefono, paciente.whatsapp, paciente.correo,
                      paciente.direccion, paciente.expediente_codigo):
            self.assertNotContains(response, value)

    def test_portal_muestra_recordatorios_debajo_de_enfermeria_y_pagina_privada_en_cuatro_clinicas(self):
        for slug, empresa in self.empresas.items():
            paciente = self.pacientes[slug]
            for app in (False, True):
                with self.subTest(clinica=slug, app=app):
                    portal = self.client.get(self.url("clinica_paciente_expediente", empresa, paciente, app))
                    self.assertEqual(portal.status_code, 200)
                    actions = portal.context["acciones_expediente"]
                    titles = [action["titulo"] for action in actions]
                    position = titles.index("Registrar · Enfermería / Tratamientos")
                    self.assertEqual(titles[position + 1], "Recordatorios de tratamiento")
                    page_url = self.url("clinica_recordatorios_paciente", empresa, paciente, app)
                    self.assertEqual(actions[position + 1]["url"], page_url)
                    self.assert_private_fields_absent(portal, paciente)

                    page = self.client.get(page_url)
                    self.assertEqual(page.status_code, 200)
                    self.assertContains(page, paciente.nombre)
                    self.assertContains(page, paciente.foto_perfil.url)
                    self.assertContains(page, 'name="fecha_atencion"')
                    self.assertContains(page, 'type="datetime-local"')
                    self.assertContains(page, "data-specialty-reminders-open")
                    modal_url = self.url("clinica_recordatorios_especialidad", empresa, paciente, app, "enfermeria")
                    self.assertContains(page, modal_url)
                    self.assertFalse(hasattr(page.context["paciente"], "identidad"))
                    self.assert_private_fields_absent(page, paciente)
                    self.assertNotContains(page, f'href="{reverse("clinica_paciente_detalle", args=[slug, paciente.pk])}"')
                    self.assertNotContains(page, f'href="{reverse("clinica_crear_cita", args=[slug])}"')
                    self.assertEqual(page["Cache-Control"], "private, no-store")
                    self.assertEqual(page.context["recordatorios_back_url"], self.url("clinica_paciente_expediente", empresa, paciente, app))

    def test_quitar_casilla_oculta_acceso_y_deniega_url_web_y_app(self):
        RolSistema.objects.filter(pk=self.role.pk).update(puede_crear_recordatorios_paciente=False)
        for slug, empresa in self.empresas.items():
            paciente = self.pacientes[slug]
            for app in (False, True):
                with self.subTest(clinica=slug, app=app):
                    portal = self.client.get(self.url("clinica_paciente_expediente", empresa, paciente, app))
                    self.assertEqual(portal.status_code, 200)
                    self.assertNotIn("Recordatorios de tratamiento", [item["titulo"] for item in portal.context["acciones_expediente"]])
                    page = self.client.get(self.url("clinica_recordatorios_paciente", empresa, paciente, app))
                    self.assertIn(page.status_code, (302, 403))

    def test_perfil_solo_recordatorios_puede_abrir_portal_sin_historia_ni_datos_generales(self):
        RolSistema.objects.filter(pk=self.role.pk).update(puede_ver_enfermeria=False, puede_escribir_enfermeria=False)
        paciente = self.pacientes[self.empresa.slug]
        for app in (False, True):
            with self.subTest(app=app):
                portal = self.client.get(self.url("clinica_paciente_expediente", self.empresa, paciente, app))
                self.assertEqual(portal.status_code, 200)
                self.assertEqual([item["titulo"] for item in portal.context["acciones_expediente"]], ["Recordatorios de tratamiento"])
                page = self.client.get(self.url("clinica_recordatorios_paciente", self.empresa, paciente, app))
                self.assertContains(page, "data-specialty-reminders-open")
                self.assert_private_fields_absent(page, paciente)
                for field in ("puede_ver_historia_clinica", "puede_ver_datos_generales_paciente", "puede_crear_citas", "puede_editar_citas", "puede_eliminar_citas"):
                    self.assertFalse(self.user.tiene_permiso_erp(field, self.empresa))

    def test_empresa_y_asignacion_actual_no_heredan_acceso_de_otro_perfil(self):
        otra_empresa = self.empresas[self.SLUGS[1]]
        paciente = self.pacientes[self.empresa.slug]
        ajeno = self.pacientes[otra_empresa.slug]
        self.assertEqual(self.client.get(self.url("clinica_recordatorios_paciente", self.empresa, ajeno)).status_code, 404)
        denied = RolSistema.objects.create(nombre="Otro perfil sin recordatorios QA", codigo="nursing-reminder-denied-qa", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, puede_ver_pacientes=True)
        UsuarioEmpresaPermiso.objects.create(usuario=self.user, empresa=otra_empresa, rol_sistema=denied)
        self.assertIn(self.client.get(self.url("clinica_recordatorios_paciente", otra_empresa, ajeno)).status_code, (302, 403))
        self.assertEqual(self.client.get(self.url("clinica_recordatorios_paciente", self.empresa, paciente)).status_code, 200)

    def test_pagina_solo_consulta_y_deniega_rol_de_lectura(self):
        paciente = self.pacientes[self.empresa.slug]
        url = self.url("clinica_recordatorios_paciente", self.empresa, paciente)
        self.assertIn(self.client.post(url, {"accion": "eliminar_recordatorio"}).status_code, (302, 403, 405))
        RolSistema.objects.filter(pk=self.role.pk).update(solo_lectura_clinica=True)
        self.assertIn(self.client.get(url).status_code, (302, 403))

    def test_formulario_de_enfermeria_ofrece_boton_y_la_nota_finalizada_no(self):
        paciente = self.pacientes[self.empresa.slug]
        for app in (False, True):
            with self.subTest(app=app):
                create = self.url("clinica_crear_historia_especialidad", self.empresa, paciente, app, "enfermeria")
                page = self.client.get(create)
                self.assertContains(page, "data-specialty-reminders-open")
                self.assertContains(page, "Recordatorios de tratamiento")
                self.assert_private_fields_absent(page, paciente)
        nota = HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=paciente, tipo="enfermeria", estado="finalizada", creado_por=self.user, observaciones="Nota finalizada sintética", fecha_atencion=timezone.now())
        for app in (False, True):
            with self.subTest(app=app, finalizada=True):
                page = self.client.get(self.url("clinica_editar_historia_especialidad", self.empresa, paciente, app, nota.pk), follow=True)
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "data-specialty-reminders-open")

