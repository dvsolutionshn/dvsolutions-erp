"""Planes de especialidad visibles sin abrir la historia médica a enfermería."""

from dataclasses import fields
from copy import deepcopy

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from .forms import HistoriaClinicaEspecialidadForm
from .models import HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente
from .specialty_plans import (
    PLAN_SHARED_KEY, PlanEspecialidadLectura, actualizar_plan_compartido,
    planes_especialidad_lectura,
)
from .views import planes_tratamiento_paciente


class PrivacidadPlanCompartidoTextoTests(SimpleTestCase):
    def test_cambios_de_fin_de_linea_y_bordes_no_publican_texto_antiguo(self):
        anterior = "  Historia clínica antigua\nDiagnóstico antiguo\nPlan antiguo  "
        contenido = {"pregunta_retirada": ["conservar"]}
        for texto in (anterior.replace("\n", "\r\n").strip(), anterior.replace("\n", "\r"), "\r\n" + anterior + "\r\n"):
            with self.subTest(texto=repr(texto)):
                nota = HistoriaClinicaEspecialidad(tipo="capilar", plan_tratamiento=texto, datos_especialidad=deepcopy(contenido))
                actualizar_plan_compartido(nota, plan_anterior=anterior)
                self.assertEqual(nota.plan_tratamiento, texto)
                self.assertEqual(nota.datos_especialidad, contenido)
                self.assertNotIn(PLAN_SHARED_KEY, nota.datos_especialidad)

    def test_cambiar_realmente_el_plan_publica_solo_su_marca_sin_reescribir_textos(self):
        texto = "  Instrucción revisada\r\nSeguimiento revisado  "
        nota = HistoriaClinicaEspecialidad(tipo="capilar", plan_tratamiento=texto, historia_enfermedad_actual="Historia privada íntegra", datos_especialidad={"retirado": ["conservar"]})
        actualizar_plan_compartido(nota, plan_anterior="Historia antigua\nPlan antiguo")
        self.assertTrue(nota.datos_especialidad[PLAN_SHARED_KEY])
        self.assertEqual(nota.datos_especialidad["retirado"], ["conservar"])
        self.assertEqual(nota.plan_tratamiento, texto)
        self.assertEqual(nota.historia_enfermedad_actual, "Historia privada íntegra")

    def test_bitacora_de_enfermeria_no_se_publica_ni_modifica(self):
        texto = "Observación de enfermería\r\nSegunda línea"
        contenido = {"dato_previo": "intacto"}
        for nuevo in (False, True):
            nota = HistoriaClinicaEspecialidad(tipo="enfermeria", plan_tratamiento=texto, datos_especialidad=deepcopy(contenido))
            actualizar_plan_compartido(nota, plan_anterior="Otro texto", nuevo=nuevo)
            self.assertEqual(nota.plan_tratamiento, texto)
            self.assertEqual(nota.datos_especialidad, contenido)


class PlanesCompartidosEspecialidadTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        cls.doctora = Usuario.objects.create_user(username="planes-especialidad-doctora", first_name="Doctora", last_name="Planes QA", es_administrador_empresa=True)
        cls.rol = RolSistema.objects.create(
            nombre="Lectura de planes QA", codigo="especialidad-plan-reader-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_ver_planes_tratamiento=True,
        )
        cls.pacientes, cls.notas, cls.manuales = [], {}, []
        for index, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"PLAN-ESP-QA-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            cls.doctora.empresas_acceso.add(empresa)
            paciente = Paciente.objects.create(empresa=empresa, nombre=f"Paciente planes QA {index}", expediente_codigo=f"PLANESP-{index}", sexo="femenino")
            cls.pacientes.append(paciente)
            cls.manuales.append(PlanTratamientoPaciente.objects.create(empresa=empresa, paciente=paciente, creado_por=cls.doctora, texto=f"PLAN MANUAL QA {slug}"))
            for tipo, _label in HistoriaClinicaEspecialidad.TIPO_CHOICES:
                nota = HistoriaClinicaEspecialidad(
                    empresa=empresa, paciente=paciente, tipo=tipo, creado_por=cls.doctora,
                    historia_enfermedad_actual=f"HEA-PRIVADA-{slug}-{tipo}",
                    diagnostico=f"DIAGNOSTICO-PRIVADO-{slug}-{tipo}",
                    notas_privadas_doctor=f"NOTA-PRIVADA-{slug}-{tipo}",
                    datos_especialidad={"antecedente_privado_qa": f"JSON-PRIVADO-{slug}-{tipo}"},
                    plan_tratamiento=f"PLAN SEPARADO QA {slug} {tipo}",
                    estado="finalizada" if tipo == "capilar" else "borrador",
                )
                actualizar_plan_compartido(nota, nuevo=True)
                nota.save()
                cls.notas[(slug, tipo)] = nota
            HistoriaClinicaEspecialidad.objects.create(
                empresa=empresa, paciente=paciente, tipo="capilar", creado_por=cls.doctora,
                plan_tratamiento=f"TEXTO-COMBINADO-ANTIGUO-PRIVADO-{slug}",
            )
        cls.enfermera = Usuario.objects.create_user(username="planes-especialidad-enfermera", empresa=cls.pacientes[0].empresa, rol_sistema=cls.rol)
        cls.enfermera.empresas_acceso.add(*(paciente.empresa for paciente in cls.pacientes))

    def setUp(self):
        self.client.force_login(self.enfermera)

    def url(self, paciente=None, app=False, **query):
        from urllib.parse import urlencode

        paciente = paciente or self.pacientes[0]
        path = reverse("clinica_planes_tratamiento_paciente", args=[paciente.empresa.slug, paciente.pk])
        params = {**({"app": "1"} if app else {}), **query}
        return path + ("?" + urlencode(params) if params else "")

    def test_lectora_de_planes_ve_las_especialidades_y_manuales_en_cuatro_empresas_web_y_app(self):
        antes = list(PlanTratamientoPaciente.objects.order_by("pk").values())
        for paciente in self.pacientes:
            slug = paciente.empresa.slug
            for app in (False, True):
                with self.subTest(empresa=slug, app=app):
                    page = self.client.get(self.url(paciente, app))
                    self.assertEqual(page.status_code, 200)
                    self.assertContains(page, f"PLAN MANUAL QA {slug}")
                    for tipo, _label in HistoriaClinicaEspecialidad.TIPO_CHOICES:
                        if tipo != "enfermeria":
                            self.assertContains(page, f"PLAN SEPARADO QA {slug} {tipo}")
                        else:
                            self.assertNotContains(page, f"PLAN SEPARADO QA {slug} {tipo}")
                    for sentinel in ("HEA-PRIVADA-", "DIAGNOSTICO-PRIVADO-", "NOTA-PRIVADA-", "JSON-PRIVADO-", "TEXTO-COMBINADO-ANTIGUO-"):
                        self.assertNotContains(page, sentinel)
                    self.assertContains(page, "Doctora Planes QA")
                    self.assertContains(page, "Borrador")
                    self.assertContains(page, "Finalizada")
                    rows = list(page.context["planes"])
                    self.assertEqual(len(rows), len(HistoriaClinicaEspecialidad.TIPO_CHOICES))
                    self.assertTrue(all(row.empresa_id == paciente.empresa_id and row.paciente_id == paciente.pk for row in rows))
        self.assertEqual(list(PlanTratamientoPaciente.objects.order_by("pk").values()), antes)

    def test_proyeccion_no_carga_campos_privados_ni_expone_instancias_de_historia(self):
        paciente = self.pacientes[0]
        with CaptureQueriesContext(connection) as queries:
            rows = planes_especialidad_lectura(paciente.empresa, paciente, self.enfermera)
        self.assertTrue(rows)
        self.assertTrue(all(isinstance(row, PlanEspecialidadLectura) for row in rows))
        allowed = {"id", "empresa_id", "paciente_id", "texto", "fecha_creacion", "autor_nombre", "especialidad", "estado", "modelo_registro", "es_plan_especialidad"}
        self.assertEqual({field.name for field in fields(rows[0])}, allowed)
        for row in rows:
            self.assertFalse(hasattr(row, "historia_enfermedad_actual"))
            self.assertFalse(hasattr(row, "diagnostico"))
            self.assertFalse(hasattr(row, "datos_especialidad"))
            self.assertFalse(hasattr(row, "notas_privadas_doctor"))
        history_queries = [query["sql"] for query in queries if 'FROM "clinica_historiaclinicaespecialidad"' in query["sql"]]
        self.assertEqual(len(history_queries), 1)
        select = history_queries[0].split(" FROM ")[0]
        for name in ("historia_enfermedad_actual", "diagnostico", "datos_especialidad", "notas_privadas_doctor"):
            self.assertNotIn(name, select)

    def test_guardar_capilar_publica_el_mismo_plan_para_lectura_de_enfermeria(self):
        manuales = list(PlanTratamientoPaciente.objects.order_by("pk").values())
        for paciente in self.pacientes:
            self.client.force_login(self.doctora)
            plan = f"PLAN CAPILAR COMPARTIDO TRAS GUARDAR QA {paciente.empresa.slug}"
            private = f"HISTORIA CAPILAR PRIVADA TRAS GUARDAR QA {paciente.empresa.slug}"
            create = reverse("clinica_crear_historia_especialidad", args=[paciente.empresa.slug, paciente.pk, "capilar"])
            saved = self.client.post(create, {
                "fecha_atencion": "2026-12-10T15:35", "estado": "borrador",
                "historia_enfermedad_actual": private, "plan_tratamiento": plan,
                "alopecia_escala": "ludwig", "alopecia_grado": "I",
            })
            self.assertEqual(saved.status_code, 302)
            historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, plan_tratamiento=plan)
            self.assertTrue(historia.datos_especialidad[PLAN_SHARED_KEY])
            self.assertEqual(historia.historia_enfermedad_actual, private)
            self.client.force_login(self.enfermera)
            for app in (False, True):
                page = self.client.get(self.url(paciente, app))
                self.assertContains(page, plan, count=1)
                self.assertNotContains(page, private)
        self.assertEqual(list(PlanTratamientoPaciente.objects.order_by("pk").values()), manuales)

    def test_actualizar_o_quitar_plan_se_refleja_sin_duplicar_planes_manuales(self):
        paciente = self.pacientes[0]
        nota = self.notas[(paciente.empresa.slug, "capilar")]
        anterior = nota.plan_tratamiento
        manuales = list(PlanTratamientoPaciente.objects.order_by("pk").values())
        nota.plan_tratamiento = "PLAN ACTUALIZADO UNICO QA"
        actualizar_plan_compartido(nota, plan_anterior=anterior)
        nota.save()
        for app in (False, True):
            page = self.client.get(self.url(paciente, app))
            self.assertContains(page, "PLAN ACTUALIZADO UNICO QA", count=1)
            self.assertNotContains(page, anterior)
        nota.plan_tratamiento = ""
        nota.save()
        for app in (False, True):
            self.assertNotContains(self.client.get(self.url(paciente, app)), "PLAN ACTUALIZADO UNICO QA")
        self.assertEqual(list(PlanTratamientoPaciente.objects.order_by("pk").values()), manuales)

    def test_editar_otra_cosa_no_publica_texto_combinado_antiguo(self):
        paciente = self.pacientes[0]
        vieja = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, plan_tratamiento__startswith="TEXTO-COMBINADO-")
        anterior = vieja.plan_tratamiento
        vieja.historia_enfermedad_actual = "EVOLUCION NUEVA PRIVADA QA"
        actualizar_plan_compartido(vieja, plan_anterior=anterior)
        vieja.save()
        self.assertNotIn(PLAN_SHARED_KEY, vieja.datos_especialidad)
        self.assertNotContains(self.client.get(self.url()), anterior)
        vieja.plan_tratamiento = "PLAN REVISADO PARA ENFERMERIA QA"
        actualizar_plan_compartido(vieja, plan_anterior=anterior)
        vieja.save()
        self.assertTrue(vieja.datos_especialidad[PLAN_SHARED_KEY])
        self.assertContains(self.client.get(self.url()), vieja.plan_tratamiento)
        self.assertNotContains(self.client.get(self.url()), vieja.historia_enfermedad_actual)

    def test_busqueda_solo_consulta_plan_y_metadatos_y_pagina_sin_duplicaciones(self):
        paciente = self.pacientes[0]
        self.assertEqual(self.client.get(self.url(app=True, q="HEA-PRIVADA")).context["mobile_plan_total"], 0)
        for index in range(23):
            nota = HistoriaClinicaEspecialidad(empresa=paciente.empresa, paciente=paciente, tipo="terapias", creado_por=self.doctora, plan_tratamiento=f"PLAN PAGINADO QA {index:02d}")
            actualizar_plan_compartido(nota, nuevo=True)
            nota.save()
        first = self.client.get(self.url(app=True, q="PLAN PAGINADO QA", page=1))
        second = self.client.get(self.url(app=True, q="PLAN PAGINADO QA", page=2))
        self.assertEqual((len(first.context["planes"]), len(second.context["planes"])), (20, 3))
        ids = [row.pk for page in (first, second) for row in page.context["planes"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_aislamiento_de_empresa_paciente_y_permiso_especifico(self):
        current, foreign = self.pacientes[:2]
        broken = self.notas[(foreign.empresa.slug, "capilar")]
        HistoriaClinicaEspecialidad.objects.filter(pk=broken.pk).update(paciente=current)
        for app in (False, True):
            self.assertNotContains(self.client.get(self.url(current, app)), broken.plan_tratamiento)
            wrong = reverse("clinica_planes_tratamiento_paciente", args=[current.empresa.slug, foreign.pk]) + ("?app=1" if app else "")
            self.assertEqual(self.client.get(wrong).status_code, 404)
        sin_permiso = RolSistema.objects.create(nombre="Historias sin planes QA", codigo="historia-sin-plan-qa", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, puede_ver_historia_clinica=True, puede_editar_historia_clinica=True)
        self.enfermera.rol_sistema = sin_permiso
        self.enfermera.save()
        for app in (False, True):
            request = RequestFactory().get(self.url(current, app))
            request.user = Usuario.objects.get(pk=self.enfermera.pk)
            with self.assertRaises(PermissionDenied):
                planes_tratamiento_paciente(request, current.empresa.slug, current.pk)

    def test_enfermeria_no_cambia_ni_publica_sus_bitacoras_como_plan(self):
        paciente = self.pacientes[0]
        nursing = self.notas[(paciente.empresa.slug, "enfermeria")]
        snapshot = deepcopy(nursing.datos_especialidad)
        actualizar_plan_compartido(nursing, nuevo=True)
        self.assertEqual(nursing.datos_especialidad, snapshot)
        self.assertNotIn(PLAN_SHARED_KEY, snapshot)
        form = HistoriaClinicaEspecialidadForm(empresa=paciente.empresa, paciente=paciente, tipo="enfermeria", usuario=self.enfermera)
        self.assertEqual(list(form.fields), ["fecha_atencion", "observaciones", "estado"])
