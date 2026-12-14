"""Clinical texts for the integral and tricopigmentation specialty paths."""

from copy import deepcopy
import json

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, Usuario
from .forms import EvaluacionClinicaIntegralForm, FUNCIONES_ORGANICAS_SISTEMAS, TricopigmentacionForm
from .models import HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente, ProfesionalSalud


class CustomFollowupFieldTests(SimpleTestCase):
    def test_full_forms_have_two_separate_texts_and_partial_measurement_forms_do_not(self):
        for form in (EvaluacionClinicaIntegralForm(), TricopigmentacionForm()):
            self.assertIn("historia_enfermedad_actual", form.fields)
            self.assertEqual(form.fields["plan_tratamiento"].label, "Plan y tratamiento")
            self.assertIn("enfermeras", form.fields["plan_tratamiento"].help_text)
        for section in ("funciones_organicas", "examen_fisico"):
            form = EvaluacionClinicaIntegralForm(seccion=section)
            self.assertNotIn("historia_enfermedad_actual", form.fields)
            self.assertNotIn("plan_tratamiento", form.fields)

    def test_mobile_groups_keep_clinical_texts_adjacent(self):
        from .mobile_special_histories import _secciones_formulario
        for form in (EvaluacionClinicaIntegralForm(), TricopigmentacionForm()):
            sections = _secciones_formulario(form)
            followup = next(section for section in sections if section["key"] == "seguimiento")
            self.assertEqual([field.name for field in followup["campos"]], ["historia_enfermedad_actual", "diagnostico", "plan_tratamiento"])


class CustomSpecialtyFollowupTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        cls.doctora = Usuario.objects.create_user(username="custom-followup-doctora", es_administrador_empresa=True)
        cls.pacientes = []
        for index, slug in enumerate(cls.SLUGS, 1):
            company = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"CUSTOM-FOLLOWUP-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=company, modulo=modulo, activo=True)
            cls.doctora.empresas_acceso.add(company)
            ProfesionalSalud.objects.create(empresa=company, usuario=cls.doctora, nombre="Doctora de prueba")
            cls.pacientes.append(Paciente.objects.create(empresa=company, nombre=f"Paciente custom QA {index}", expediente_codigo=f"CF-{index}", sexo="femenino"))

    def setUp(self):
        self.client.force_login(self.doctora)

    def url(self, patient, tipo, *, app=False):
        base = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk])
        if app:
            return base + f"?app=1&formulario={tipo}"
        if tipo == "evaluacion_integral":
            return base + "?seccion=especialidad&tipo=evaluacion_integral"
        return base + "?seccion=tricopigmentacion"

    def payload(self, tipo, *, app=False, marker="NEW"):
        prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
        result = {
            "accion": "guardar_" + tipo,
            prefix + "-fecha_atencion": "2026-12-10T11:30",
            prefix + "-estado": "finalizada",
            prefix + "-historia_enfermedad_actual": f"PRIVATE-HEA-{marker}",
            prefix + "-plan_tratamiento": f"SHARED-PLAN-{marker}",
        }
        if tipo == "evaluacion_integral":
            result.update({prefix + "-funcion_" + code: "normal" for code, _label in FUNCIONES_ORGANICAS_SISTEMAS})
            result[prefix + "-examen_peso"] = "65"
            result[prefix + "-examen_fisico"] = "Examen clínico actual QA"
        else:
            result[prefix + "-zona_tratada"] = "Zona técnica QA"
            result[prefix + "-numero_sesion"] = "2"
            result[prefix + "-evaluacion"] = "Evaluación técnica QA"
            result[prefix + "-observaciones"] = "Observación técnica QA"
        if app:
            result.update(app="1", formulario=tipo)
        return result

    def test_both_paths_save_separate_columns_in_four_companies_without_copying_prior_data(self):
        for patient in self.pacientes:
            for tipo in ("evaluacion_integral", "tricopigmentacion"):
                old = HistoriaClinicaEspecialidad.objects.create(
                    empresa=patient.empresa, paciente=patient, tipo=tipo,
                    plan_tratamiento="LEGACY-COMBINED-PRIVATE-QA",
                    evaluacion_clinica="LEGACY-EVALUATION-QA",
                    datos_especialidad={"retired_qa": "preserve", "zona_tratada": "Zona anterior"},
                    creado_por=self.doctora, actualizado_por=self.doctora,
                )
                snapshot = deepcopy(old.datos_especialidad)
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        marker = f"{patient.pk}-{tipo}-{app}"
                        page = self.client.get(self.url(patient, tipo, app=app))
                        self.assertEqual(page.status_code, 200)
                        prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
                        self.assertContains(page, f'name="{prefix}-historia_enfermedad_actual"')
                        self.assertContains(page, f'name="{prefix}-plan_tratamiento"')
                        response = self.client.post(self.url(patient, tipo, app=app), self.payload(tipo, app=app, marker=marker))
                        self.assertEqual(response.status_code, 302)
                        row = HistoriaClinicaEspecialidad.objects.filter(paciente=patient, tipo=tipo).latest("pk")
                        self.assertEqual(row.historia_enfermedad_actual, "PRIVATE-HEA-" + marker)
                        self.assertEqual(row.plan_tratamiento, "SHARED-PLAN-" + marker)
                        self.assertIs(row.datos_especialidad["_plan_compartido"], True)
                        self.assertNotIn("historia_enfermedad_actual", row.datos_especialidad)
                        self.assertNotIn("plan_tratamiento", row.datos_especialidad)
                        if tipo == "tricopigmentacion":
                            self.assertEqual(row.datos_especialidad["zona_tratada"], "Zona técnica QA")
                        old.refresh_from_db()
                        self.assertEqual(old.datos_especialidad, snapshot)
                        self.assertEqual(old.plan_tratamiento, "LEGACY-COMBINED-PRIVATE-QA")
                        self.assertEqual(old.evaluacion_clinica, "LEGACY-EVALUATION-QA")
                self.assertFalse(PlanTratamientoPaciente.objects.filter(paciente=patient).exists())

    def test_readers_show_history_and_plan_continuously_with_existing_text(self):
        patient = self.pacientes[0]
        for tipo in ("evaluacion_integral", "tricopigmentacion"):
            row = HistoriaClinicaEspecialidad.objects.create(
                empresa=patient.empresa, paciente=patient, tipo=tipo,
                historia_enfermedad_actual="READER-HEA-" + tipo,
                plan_tratamiento="READER-PLAN-" + tipo,
                evaluacion_clinica="OLD-EVALUATION-" + tipo,
                creado_por=self.doctora, actualizado_por=self.doctora,
            )
            for app in (False, True):
                response = self.client.get(self.url(patient, tipo, app=app))
                self.assertEqual(response.status_code, 200)
                for text in (row.historia_enfermedad_actual, row.plan_tratamiento, row.evaluacion_clinica):
                    self.assertContains(response, text)
                self.assertContains(response, f'data-clinical-record-id="{row.pk}"')
                self.assertContains(response, timezone.localtime(row.fecha_atencion).strftime("%d/%m/%Y %H:%M"))
                if app:
                    self.assertTrue(response.context["mobile_special_previous_notes"])

    def test_partial_measurement_post_cannot_publish_extra_narrative_fields(self):
        patient = self.pacientes[0]
        for section, prefix in (("funciones_organicas", "funciones"), ("examen_fisico", "examen")):
            payload = {"accion": "guardar_" + section, prefix + "-fecha_atencion": "2026-12-10T12:00", prefix + "-estado": "borrador",
                       prefix + "-historia_enfermedad_actual": "MUST-NOT-SAVE-HEA", prefix + "-plan_tratamiento": "MUST-NOT-SHARE-PLAN"}
            if section == "funciones_organicas":
                payload.update({prefix + "-funcion_" + code: "normal" for code, _label in FUNCIONES_ORGANICAS_SISTEMAS})
            url = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk]) + "?seccion=" + section
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 302)
            row = HistoriaClinicaEspecialidad.objects.filter(paciente=patient).latest("pk")
            self.assertEqual(row.historia_enfermedad_actual, "")
            self.assertEqual(row.plan_tratamiento, "")
            self.assertNotIn("_plan_compartido", row.datos_especialidad)

    def test_custom_mobile_form_cannot_mix_company_and_patient(self):
        foreign = self.pacientes[1]
        url = reverse("clinica_historial_clinico_consolidado", args=[self.pacientes[0].empresa.slug, foreign.pk]) + "?app=1&formulario=tricopigmentacion"
        response = self.client.post(url, self.payload("tricopigmentacion", app=True))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())

    def test_clinical_draft_preserves_two_fields_without_publishing_plan_or_history(self):
        from .clinical_workflow import build_workflow_config
        patient = self.pacientes[0]
        for tipo, kind, prefix in (("evaluacion_integral", "evaluacion", "evaluacion"), ("tricopigmentacion", "tricopigmentacion", "tricopigmentacion")):
            url = self.url(patient, tipo)
            request = RequestFactory().get(url)
            request.user, request.resolver_match = self.doctora, resolve(request.path)
            form_class = EvaluacionClinicaIntegralForm if tipo == "evaluacion_integral" else TricopigmentacionForm
            form = form_class(empresa=patient.empresa, usuario=self.doctora, prefix=prefix)
            config = build_workflow_config(request, form, patient.empresa, patient, kind, action="guardar_" + tipo)
            fields = {prefix + "-historia_enfermedad_actual": ["PRIVATE-DRAFT-HEA"], prefix + "-plan_tratamiento": ["PENDING-DRAFT-PLAN"]}
            self.assertTrue(set(fields).issubset(config["allowed_fields"]))
            endpoint = reverse("clinica_workflow_draft", args=[patient.empresa.slug, patient.pk])
            lease = self.client.get(endpoint, {"scope": config["scope"]}).json()
            saved = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(self.client.get(endpoint, {"scope": config["scope"]}).json()["fields"], fields)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())
        self.assertFalse(PlanTratamientoPaciente.objects.exists())
