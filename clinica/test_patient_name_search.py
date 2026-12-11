"""Búsqueda por palabras sin ampliar los datos visibles para Enfermería."""

from django.test import TestCase
from django.urls import reverse

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario

from .busqueda_pacientes import filtro_nombre_paciente
from .models import Paciente
from .views import _filtro_nombre_directorio


class PatientNameSearchTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    QUERIES = ("Martina Salcedo", "salcedo MARTINA", "  Martina   Salcedo  ")

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.empresas = {}
        cls.pacientes = {}
        for numero, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(nombre=f"Búsqueda QA {numero}", slug=slug, tipo_solucion="clinica", rtn=f"NAME-QA-{numero}")
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            cls.empresas[slug] = empresa
            cls.pacientes[slug] = Paciente.objects.create(
                empresa=empresa, nombre="Martina Elena Salcedo Rosales",
                expediente_codigo=f"NAME-PRIVADO-{numero}", identidad=f"080119998841{numero}",
                telefono=f"5049933884{numero}", whatsapp=f"5047733884{numero}",
                correo=f"privado-name-{numero}@example.test", direccion=f"Dirección reservada NAME {numero}",
                alergias=f"Alergia reservada NAME {numero}", notas_privadas=f"Nota reservada NAME {numero}",
                foto_perfil=f"clinica/pacientes/perfil/name-qa-{numero}.jpg",
            )
            Paciente.objects.create(
                empresa=empresa, nombre="Martina Elena Lozano Rosales", expediente_codigo=f"NAME-PARCIAL-{numero}",
                identidad=f"080119998842{numero}",
            )
            Paciente.objects.create(
                empresa=empresa, nombre="Martina Elena Salcedo Rosales", expediente_codigo=f"NAME-INACTIVO-{numero}",
                identidad=f"080119998843{numero}", activo=False,
            )
        cls.role = RolSistema.objects.create(
            nombre="Enfermería búsqueda QA", codigo="nurse-name-search-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_buscar_pacientes_por_identidad=True, puede_ver_planes_tratamiento=True,
        )
        cls.reception_role = RolSistema.objects.create(
            nombre="Recepción búsqueda QA", codigo="reception-name-search-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, solo_tarjetas_pacientes=True, puede_ver_datos_generales_paciente=True,
        )
        first = cls.empresas[cls.SLUGS[0]]
        cls.nurse = Usuario.objects.create_user(username="nurse-name-search", empresa=first, rol_sistema=cls.role)
        cls.reception = Usuario.objects.create_user(username="reception-name-search", empresa=first, rol_sistema=cls.reception_role)
        cls.doctor = Usuario.objects.create_user(username="doctor-name-search", empresa=first, es_administrador_empresa=True)
        for user in (cls.nurse, cls.reception, cls.doctor):
            user.empresas_acceso.add(*cls.empresas.values())

    def setUp(self):
        self.client.force_login(self.nurse)

    def url(self, name, empresa):
        return reverse(name, args=[empresa.slug])

    def params(self, query, app=False):
        return {"q": query, **({"app": "1"} if app else {})}

    def assert_private_fields_absent(self, response, paciente):
        for value in (
            paciente.identidad, paciente.telefono, paciente.whatsapp, paciente.expediente_codigo,
            paciente.correo, paciente.direccion, paciente.alergias, paciente.notas_privadas,
        ):
            self.assertNotContains(response, value)

    def test_helper_exige_todas_las_palabras_y_conserva_aislamiento(self):
        empresa = self.empresas[self.SLUGS[0]]
        for query in self.QUERIES:
            with self.subTest(query=query):
                ids = list(Paciente.objects.filter(
                    filtro_nombre_paciente(query), empresa=empresa, activo=True,
                ).values_list("pk", flat=True))
                self.assertEqual(ids, [self.pacientes[empresa.slug].pk])
        self.assertFalse(Paciente.objects.filter(filtro_nombre_paciente("Martina Ausente"), empresa=empresa).exists())

    def test_enfermeria_encuentra_nombre_sin_segundo_nombre_en_web_app_y_sugerencias(self):
        for slug, empresa in self.empresas.items():
            paciente = self.pacientes[slug]
            for app in (False, True):
                for query in self.QUERIES:
                    with self.subTest(clinica=slug, app=app, query=query):
                        params = self.params(query, app)
                        response = self.client.get(self.url("clinica_pacientes", empresa), params)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual([p.pk for p in response.context["pacientes"]], [paciente.pk])
                        self.assertContains(response, paciente.nombre)
                        self.assertContains(response, paciente.foto_perfil.url)
                        self.assert_private_fields_absent(response, paciente)
                        self.assertEqual(response["Cache-Control"], "private, no-store")
                        suggestions = self.client.get(self.url("clinica_pacientes_sugerencias", empresa), params)
                        self.assertEqual(suggestions.status_code, 200)
                        result, = suggestions.json()["results"]
                        self.assertEqual(result["id"], paciente.pk)
                        self.assertEqual(result["nombre"], paciente.nombre)
                        self.assertEqual(set(result), {"id", "nombre", "url"})
                        self.assert_private_fields_absent(suggestions, paciente)

    def test_no_encuentra_coincidencias_parciales_ni_consulta_contactos(self):
        empresa = self.empresas[self.SLUGS[0]]
        paciente = self.pacientes[empresa.slug]
        for app in (False, True):
            for query in ("Martina Ausente", paciente.telefono, paciente.whatsapp, paciente.correo, paciente.expediente_codigo):
                with self.subTest(app=app, query=query):
                    params = self.params(query, app)
                    response = self.client.get(self.url("clinica_pacientes", empresa), params)
                    self.assertEqual(list(response.context["pacientes"]), [])
                    suggestions = self.client.get(self.url("clinica_pacientes_sugerencias", empresa), params)
                    self.assertEqual(suggestions.json()["results"], [])

    def test_identidad_completa_sigue_exacta_y_oculta_en_enfermeria(self):
        for slug, empresa in self.empresas.items():
            paciente = self.pacientes[slug]
            identity = paciente.identidad
            formatted = f"{identity[:4]}-{identity[4:8]} {identity[8:]}"
            for app in (False, True):
                with self.subTest(clinica=slug, app=app):
                    response = self.client.get(self.url("clinica_pacientes", empresa), self.params(formatted, app))
                    self.assertEqual([p.pk for p in response.context["pacientes"]], [paciente.pk])
                    self.assert_private_fields_absent(response, paciente)
                    self.assertNotContains(response, formatted)
                    suggestions = self.client.get(self.url("clinica_pacientes_sugerencias", empresa), self.params(formatted, app))
                    result, = suggestions.json()["results"]
                    self.assertEqual(result["id"], paciente.pk)
                    self.assertEqual(set(result), {"id", "nombre", "url"})
                    self.assert_private_fields_absent(suggestions, paciente)
                    self.assertEqual(self.client.get(
                        self.url("clinica_pacientes_sugerencias", empresa), self.params(identity[:-1], app),
                    ).json()["results"], [])

    def test_recepcion_y_doctora_reutilizan_busqueda_por_palabras(self):
        for user in (self.reception, self.doctor):
            self.client.force_login(user)
            for slug, empresa in self.empresas.items():
                paciente = self.pacientes[slug]
                for app in (False, True):
                    with self.subTest(user=user.username, clinica=slug, app=app):
                        params = self.params("Salcedo Martina", app)
                        response = self.client.get(self.url("clinica_pacientes", empresa), params)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual([p.pk for p in response.context["pacientes"]], [paciente.pk])
                        suggestions = self.client.get(self.url("clinica_pacientes_sugerencias", empresa), params)
                        result, = suggestions.json()["results"]
                        self.assertEqual(result["id"], paciente.pk)

    def test_sin_permiso_de_ver_pacientes_no_accede_a_listado_ni_ajax(self):
        RolSistema.objects.filter(pk=self.role.pk).update(puede_ver_pacientes=False)
        for empresa in self.empresas.values():
            for name in ("clinica_pacientes", "clinica_pacientes_sugerencias"):
                for app in (False, True):
                    with self.subTest(clinica=empresa.slug, view=name, app=app):
                        response = self.client.get(self.url(name, empresa), self.params("Martina Salcedo", app))
                        self.assertIn(response.status_code, (302, 403))

    def test_fuera_de_las_cuatro_clinicas_conserva_coincidencia_literal(self):
        empresa = Empresa.objects.create(nombre="Otra clínica QA", slug="otra-clinica-name-search", tipo_solucion="clinica")
        paciente = Paciente.objects.create(empresa=empresa, nombre="Martina Elena Salcedo Rosales", expediente_codigo="NAME-LEGADO")
        self.assertFalse(Paciente.objects.filter(_filtro_nombre_directorio(empresa, "Martina Salcedo"), empresa=empresa).exists())
        self.assertEqual(list(Paciente.objects.filter(
            _filtro_nombre_directorio(empresa, "Martina Elena"), empresa=empresa,
        ).values_list("pk", flat=True)), [paciente.pk])
