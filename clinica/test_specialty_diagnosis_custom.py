"""Independent diagnoses in integral and tricopigmentation specialty forms."""

from copy import deepcopy
import json

from django.forms import Textarea
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse

from core.models import RolSistema, Usuario
from .forms import EvaluacionClinicaIntegralForm, FUNCIONES_ORGANICAS_SISTEMAS, TricopigmentacionForm
from .models import HistoriaClinicaEspecialidad, PlanTratamientoPaciente
from . import test_specialty_custom_followup as custom_followup


class CustomDiagnosisFieldsTests(SimpleTestCase):
    def test_independent_optional_diagnosis_sits_between_history_and_plan(self):
        for form in (EvaluacionClinicaIntegralForm(), TricopigmentacionForm()):
            names = list(form.fields)
            self.assertLess(names.index("historia_enfermedad_actual"), names.index("diagnostico"))
            self.assertLess(names.index("diagnostico"), names.index("plan_tratamiento"))
            self.assertFalse(form.fields["diagnostico"].required)
            self.assertIsInstance(form.fields["diagnostico"].widget, Textarea)
            self.assertEqual(form.fields["diagnostico"].label, "Diagnóstico")
        for section in ("funciones_organicas", "examen_fisico"):
            self.assertNotIn("diagnostico", EvaluacionClinicaIntegralForm(seccion=section).fields)

    def test_initial_diagnosis_stays_independent_of_existing_text_and_json(self):
        data = {"funciones_generales": "Original", "retired_qa": ["preserve"]}
        old = HistoriaClinicaEspecialidad(
            tipo="evaluacion_integral", historia_enfermedad_actual="OLD-HEA",
            diagnostico="OLD-DIAGNOSIS", plan_tratamiento="OLD-PLAN", datos_especialidad=deepcopy(data),
        )
        form = EvaluacionClinicaIntegralForm(instance=old)
        self.assertEqual(form["diagnostico"].value(), "OLD-DIAGNOSIS")
        self.assertEqual(form["historia_enfermedad_actual"].value(), "OLD-HEA")
        self.assertEqual(form["plan_tratamiento"].value(), "OLD-PLAN")
        self.assertEqual(old.datos_especialidad, data)
        trico = TricopigmentacionForm(initial={"diagnostico": "TRICO-OLD-DIAGNOSIS", "plan_tratamiento": "TRICO-OLD-PLAN"})
        self.assertEqual(trico["diagnostico"].value(), "TRICO-OLD-DIAGNOSIS")
        self.assertEqual(trico["plan_tratamiento"].value(), "TRICO-OLD-PLAN")


class CustomSpecialtyDiagnosisTests(TestCase):
    SLUGS = custom_followup.CustomSpecialtyFollowupTests.SLUGS
    url = custom_followup.CustomSpecialtyFollowupTests.url

    @classmethod
    def setUpTestData(cls):
        custom_followup.CustomSpecialtyFollowupTests.setUpTestData.__func__(cls)
        role = RolSistema.objects.create(
            nombre="Lectura planes diagnosis custom QA", codigo="custom-diagnosis-plan-reader-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_planes_tratamiento=True,
        )
        cls.enfermera = Usuario.objects.create_user(username="custom-diagnosis-enfermera-qa", empresa=cls.pacientes[0].empresa, rol_sistema=role)
        cls.enfermera.empresas_acceso.add(*(patient.empresa for patient in cls.pacientes))

    def setUp(self):
        self.client.force_login(self.doctora)

    def payload(self, tipo, *, app=False, marker="NEW"):
        result = custom_followup.CustomSpecialtyFollowupTests.payload(self, tipo, app=app, marker=marker)
        prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
        result[prefix + "-diagnostico"] = "PRIVATE-DIAGNOSIS-" + marker
        return result

    def test_four_companies_web_and_app_save_diagnosis_without_sharing_it_with_nurses(self):
        for patient in self.pacientes:
            for tipo in ("evaluacion_integral", "tricopigmentacion"):
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        self.client.force_login(self.doctora)
                        marker = f"{patient.pk}-{tipo}-{app}"
                        page = self.client.get(self.url(patient, tipo, app=app))
                        prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
                        self.assertContains(page, f'name="{prefix}-diagnostico"')
                        self.assertLess(page.content.index(f'name="{prefix}-historia_enfermedad_actual"'.encode()), page.content.index(f'name="{prefix}-diagnostico"'.encode()))
                        self.assertLess(page.content.index(f'name="{prefix}-diagnostico"'.encode()), page.content.index(f'name="{prefix}-plan_tratamiento"'.encode()))
                        saved = self.client.post(self.url(patient, tipo, app=app), self.payload(tipo, app=app, marker=marker))
                        self.assertEqual(saved.status_code, 302)
                        row = HistoriaClinicaEspecialidad.objects.filter(paciente=patient, tipo=tipo).latest("pk")
                        self.assertEqual(row.historia_enfermedad_actual, "PRIVATE-HEA-" + marker)
                        self.assertEqual(row.diagnostico, "PRIVATE-DIAGNOSIS-" + marker)
                        self.assertEqual(row.plan_tratamiento, "SHARED-PLAN-" + marker)
                        self.assertNotIn("diagnostico", row.datos_especialidad)
                        self.assertIs(row.datos_especialidad["_plan_compartido"], True)
                        self.client.force_login(self.enfermera)
                        for nurse_app in (False, True):
                            path = reverse("clinica_planes_tratamiento_paciente", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if nurse_app else "")
                            nurse_page = self.client.get(path)
                            self.assertContains(nurse_page, "SHARED-PLAN-" + marker)
                            self.assertNotContains(nurse_page, "PRIVATE-DIAGNOSIS-")
                            self.assertNotContains(nurse_page, "PRIVATE-HEA-")
        self.assertFalse(PlanTratamientoPaciente.objects.exists())

    def test_diagnosis_without_plan_does_not_publish_any_shared_text(self):
        from .specialty_plans import planes_especialidad_lectura
        patient = self.pacientes[0]
        for tipo in ("evaluacion_integral", "tricopigmentacion"):
            payload = self.payload(tipo)
            prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
            payload[prefix + "-plan_tratamiento"] = ""
            response = self.client.post(self.url(patient, tipo), payload)
            self.assertEqual(response.status_code, 302)
            row = HistoriaClinicaEspecialidad.objects.filter(paciente=patient, tipo=tipo).latest("pk")
            self.assertEqual(row.diagnostico, "PRIVATE-DIAGNOSIS-NEW")
            self.assertEqual(row.plan_tratamiento, "")
            self.assertNotIn("_plan_compartido", row.datos_especialidad)
        self.assertEqual(planes_especialidad_lectura(patient.empresa, patient, self.enfermera), [])

    def test_historical_diagnoses_are_visible_to_doctor_and_existing_records_stay_intact(self):
        patient = self.pacientes[0]
        for tipo in ("evaluacion_integral", "tricopigmentacion"):
            old = HistoriaClinicaEspecialidad.objects.create(
                empresa=patient.empresa, paciente=patient, tipo=tipo,
                historia_enfermedad_actual="LEGACY-HEA-" + tipo, diagnostico="LEGACY-DIAGNOSIS-" + tipo,
                plan_tratamiento="LEGACY-COMBINED-TEXT-" + tipo,
                datos_especialidad={"retired_qa": ["preserve"]}, creado_por=self.doctora,
            )
            before = deepcopy(old.datos_especialidad)
            for app in (False, True):
                page = self.client.get(self.url(patient, tipo, app=app))
                self.assertContains(page, old.diagnostico)
                self.assertContains(page, old.historia_enfermedad_actual)
                self.assertContains(page, old.plan_tratamiento)
            self.client.post(self.url(patient, tipo), self.payload(tipo))
            old.refresh_from_db()
            self.assertEqual(old.datos_especialidad, before)
            self.assertEqual(old.diagnostico, "LEGACY-DIAGNOSIS-" + tipo)
            self.assertEqual(old.plan_tratamiento, "LEGACY-COMBINED-TEXT-" + tipo)

    def test_partial_measurement_forms_do_not_accept_new_diagnosis_field(self):
        patient = self.pacientes[0]
        for section, prefix in (("funciones_organicas", "funciones"), ("examen_fisico", "examen")):
            payload = {"accion": "guardar_" + section, prefix + "-fecha_atencion": "2026-12-14T10:30", prefix + "-estado": "borrador", prefix + "-diagnostico": "INJECTED-DIAGNOSIS"}
            if section == "funciones_organicas":
                payload.update({prefix + "-funcion_" + code: "normal" for code, _label in FUNCIONES_ORGANICAS_SISTEMAS})
            path = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk])
            response = self.client.post(path + "?seccion=" + section, payload)
            self.assertEqual(response.status_code, 302)
            row = HistoriaClinicaEspecialidad.objects.filter(paciente=patient).latest("pk")
            self.assertEqual(row.diagnostico, "")
            before = HistoriaClinicaEspecialidad.objects.count()
            response = self.client.post(path + f"?app=1&formulario={section}", payload | {"app": "1", "formulario": section})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), before)

    def test_drafts_preserve_independent_diagnosis_without_publishing_any_note(self):
        from .clinical_workflow import build_workflow_config
        patient = self.pacientes[0]
        for tipo, kind, prefix in (("evaluacion_integral", "evaluacion", "evaluacion"), ("tricopigmentacion", "tricopigmentacion", "tricopigmentacion")):
            path = self.url(patient, tipo)
            request = RequestFactory().get(path)
            request.user, request.resolver_match = self.doctora, resolve(request.path)
            form_class = EvaluacionClinicaIntegralForm if tipo == "evaluacion_integral" else TricopigmentacionForm
            form = form_class(empresa=patient.empresa, usuario=self.doctora, prefix=prefix)
            config = build_workflow_config(request, form, patient.empresa, patient, kind, action="guardar_" + tipo)
            names = {prefix + "-historia_enfermedad_actual": ["PENDING-HEA"], prefix + "-diagnostico": ["PENDING-PRIVATE-DIAGNOSIS"], prefix + "-plan_tratamiento": ["PENDING-PLAN"]}
            self.assertTrue(set(names).issubset(config["allowed_fields"]))
            endpoint = reverse("clinica_workflow_draft", args=[patient.empresa.slug, patient.pk])
            lease = self.client.get(endpoint, {"scope": config["scope"]}).json()
            response = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": names}), content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.client.get(endpoint, {"scope": config["scope"]}).json()["fields"], names)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())
        self.assertFalse(PlanTratamientoPaciente.objects.exists())
