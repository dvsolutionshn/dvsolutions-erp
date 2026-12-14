"""Los tres textos de atención funcionan en cada recorrido sin cambiar Enfermería."""

from html.parser import HTMLParser
import json
from urllib.parse import urlencode, urlsplit

from django.test import RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.models import (
    ProgramaCamaraHiperbarica, ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica, SesionTerapiaPostQuirurgica,
)

from .forms import HistoriaClinicaEspecialidadForm
from .models import BorradorFormularioClinico, HistoriaClinicaEspecialidad, Paciente


class FormControls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.textareas = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "textarea":
            self.textareas.append(attrs.get("name"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SpecialtyUniformityTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    CONTROLS = ("camara_hiperbarica", "terapias_postquirurgicas")
    CRM_MODELS = (ProgramaCamaraHiperbarica, SesionCamaraHiperbarica,
                  ProgramaTerapiaPostQuirurgica, SesionTerapiaPostQuirurgica)

    @classmethod
    def setUpTestData(cls):
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        cls.doctora = Usuario.objects.create_user(username="uniformidad-doctora-qa", es_administrador_empresa=True)
        cls.pacientes = []
        for index, slug in enumerate(cls.SLUGS, 1):
            company = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"UNIFORM-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            cls.doctora.empresas_acceso.add(company)
            patient = Paciente.objects.create(empresa=company, nombre=f"Paciente uniformidad QA {index}", expediente_codigo=f"UNI-{index}", sexo="femenino")
            cls.pacientes.append(patient)
            for program_model, session_model in ((ProgramaCamaraHiperbarica, SesionCamaraHiperbarica), (ProgramaTerapiaPostQuirurgica, SesionTerapiaPostQuirurgica)):
                program = program_model.objects.create(empresa=company, paciente=patient, cirugia="Cirugía sintética conservada", fecha_cirugia="2026-11-01")
                fields = {"fase": 1} if session_model is SesionTerapiaPostQuirurgica else {}
                session_model.objects.create(empresa=company, paciente=patient, programa=program, numero_sesion=1, nota_enfermeria="Nota operativa de sesión intacta QA", **fields)
        cls.paciente = cls.pacientes[0]
        cls.empresa = cls.paciente.empresa
        nurse_role = RolSistema.objects.create(
            nombre="Enfermería operativa uniformidad QA", codigo="uniformidad-enfermeria-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_pacientes=True,
            puede_ver_enfermeria=True, puede_escribir_enfermeria=True,
            puede_ver_terapias=True, puede_escribir_terapias=True,
            puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True,
            puede_ver_postquirurgicas=True, puede_escribir_postquirurgicas=True,
            puede_ver_planes_tratamiento=True,
        )
        cls.enfermera = Usuario.objects.create_user(username="uniformidad-enfermera-qa", empresa=cls.empresa, rol_sistema=nurse_role)

    def setUp(self):
        self.client.force_login(self.doctora)

    def url(self, patient=None, tipo="capilar", *, app=False, followup=False, history=None):
        patient = patient or self.paciente
        route = "clinica_editar_historia_especialidad" if history else "clinica_crear_historia_especialidad"
        args = [patient.empresa.slug, patient.pk, history.pk if history else tipo]
        query = {}
        if app:
            query["app"] = "1"
        if followup:
            query["seccion"] = "seguimiento"
        return reverse(route, args=args) + ("?" + urlencode(query) if query else "")

    def crm_snapshot(self):
        return tuple(list(model.objects.order_by("pk").values()) for model in self.CRM_MODELS)

    def assert_three_texts(self, response, form, *, classification_marker=None):
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        names = FormControls(html).textareas
        history_name = form.add_prefix("historia_enfermedad_actual")
        diagnosis_name = form.add_prefix("diagnostico")
        plan_name = form.add_prefix("plan_tratamiento")
        self.assertIn(history_name, names)
        self.assertIn(diagnosis_name, names)
        self.assertIn(plan_name, names)
        self.assertEqual(names.index(diagnosis_name), names.index(history_name) + 1)
        self.assertEqual(names.index(plan_name), names.index(diagnosis_name) + 1)
        self.assertEqual(names.count(history_name), 1)
        self.assertEqual(names.count(diagnosis_name), 1)
        self.assertEqual(names.count(plan_name), 1)
        self.assertEqual(form.fields["diagnostico"].label, "Diagnóstico")
        self.assertEqual(form.fields["plan_tratamiento"].label, "Plan y tratamiento")
        if classification_marker:
            self.assertLess(html.index(classification_marker), html.index(f'name="{history_name}"'))

    def test_terapias_has_three_texts_and_nursing_keeps_exact_three_original_fields_in_four_companies(self):
        for patient in self.pacientes:
            with self.subTest(company=patient.empresa.slug):
                therapy = HistoriaClinicaEspecialidadForm(empresa=patient.empresa, usuario=self.doctora, paciente=patient, tipo="terapias")
                self.assertEqual(set(therapy.fields), {"fecha_atencion", "historia_enfermedad_actual", "diagnostico", "plan_tratamiento", "estado"})
                self.assertEqual(therapy.fields["plan_tratamiento"].label, "Plan y tratamiento")
                nurse = HistoriaClinicaEspecialidadForm(empresa=patient.empresa, usuario=self.doctora, paciente=patient, tipo="enfermeria")
                self.assertEqual(list(nurse.fields), ["fecha_atencion", "observaciones", "estado"])

    def test_capilar_keeps_both_texts_together_after_photographs_web_inline_and_app(self):
        for patient in self.pacientes:
            for app in (False, True):
                with self.subTest(company=patient.empresa.slug, app=app):
                    page = self.client.get(self.url(patient, app=app))
                    marker = 'name="alopecia_grado"' if app else '<section class="alopecia-classification"'
                    self.assert_three_texts(page, page.context["form"], classification_marker=marker)
            with self.subTest(company=patient.empresa.slug, inline=True):
                url = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk]) + "?seccion=especialidad&tipo=capilar"
                page = self.client.get(url)
                form = next(area["form"] for area in page.context["tipos"] if area["codigo"] == "capilar")
                self.assert_three_texts(page, form, classification_marker='<section class="inline-alopecia-selector"')

    def test_native_control_boards_show_clinical_panel_without_writing_crm_records(self):
        before = self.crm_snapshot()
        for patient in self.pacientes:
            for tipo in self.CONTROLS:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        page = self.client.get(self.url(patient, tipo, app=app))
                        self.assertEqual(page.status_code, 200)
                        self.assertTrue(page.context["followup_can_create"])
                        self.assertTrue(page.context["followup_can_read"])
                        self.assert_three_texts(page, page.context["followup_form"])
        self.assertEqual(before, self.crm_snapshot())

    def test_followup_post_writes_only_hce_and_returns_to_native_board_web_and_app(self):
        before = self.crm_snapshot()
        for patient in self.pacientes:
            for tipo in self.CONTROLS:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        board = self.client.get(self.url(patient, tipo, app=app))
                        self.assertEqual(board.status_code, 200)
                        form = board.context["followup_form"]
                        text = f"Plan uniforme QA {patient.empresa.slug} {tipo} {app}"
                        data = {form.add_prefix("fecha_atencion"): "2026-12-10T11:15", form.add_prefix("historia_enfermedad_actual"): "Historia médica privada QA", form.add_prefix("diagnostico"): "Diagnóstico médico independiente QA", form.add_prefix("plan_tratamiento"): text, form.add_prefix("estado"): "borrador"}
                        if app:
                            data["app"] = "1"
                        count = HistoriaClinicaEspecialidad.objects.count()
                        response = self.client.post(self.url(patient, tipo, app=app, followup=True), data)
                        self.assertEqual(response.status_code, 302)
                        self.assertEqual(urlsplit(response.url).path, urlsplit(self.url(patient, tipo)).path)
                        self.assertNotIn("seccion=seguimiento", response.url)
                        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count + 1)
                        saved = HistoriaClinicaEspecialidad.objects.latest("pk")
                        self.assertEqual((saved.empresa_id, saved.paciente_id, saved.tipo), (patient.empresa_id, patient.pk, tipo))
                        self.assertEqual(saved.historia_enfermedad_actual, "Historia médica privada QA")
                        self.assertEqual(saved.diagnostico, "Diagnóstico médico independiente QA")
                        self.assertEqual(saved.plan_tratamiento, text)
                        self.assertEqual(saved.creado_por_id, self.doctora.pk)
        self.assertEqual(before, self.crm_snapshot())

    def test_limited_nurse_keeps_operational_boards_but_cannot_read_or_post_private_followup(self):
        self.client.force_login(self.enfermera)
        before = HistoriaClinicaEspecialidad.objects.count()
        for tipo in self.CONTROLS:
            for app in (False, True):
                with self.subTest(tipo=tipo, app=app):
                    board = self.client.get(self.url(tipo=tipo, app=app))
                    self.assertEqual(board.status_code, 200)
                    self.assertNotContains(board, f'id="seguimiento-clinico-{tipo}"')
                    self.assertNotContains(board, 'name="historia_enfermedad_actual"')
                    self.assertNotContains(board, 'name="diagnostico"')
                    self.assertEqual(self.client.get(self.url(tipo=tipo, app=app, followup=True)).status_code, 403)
                    data = {"fecha_atencion": "2026-12-10T11:15", "estado": "borrador", "historia_enfermedad_actual": "Intento privado QA", "diagnostico": "Intento de diagnóstico privado QA", "plan_tratamiento": "Intento privado QA"}
                    if app:
                        data["app"] = "1"
                    self.assertEqual(self.client.post(self.url(tipo=tipo, app=app, followup=True), data).status_code, 403)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), before)
        for app in (False, True):
            with self.subTest(nursing=True, app=app):
                page = self.client.get(self.url(tipo="enfermeria", app=app))
                self.assertEqual(page.status_code, 200)
                self.assertEqual(set(page.context["form"].fields), {"fecha_atencion", "observaciones", "estado"})
                data = {"fecha_atencion": "2026-12-10T12:15", "estado": "borrador", "observaciones": f"Bitácora intacta QA {app}"}
                if app:
                    data["app"] = "1"
                self.assertEqual(self.client.post(self.url(tipo="enfermeria", app=app), data).status_code, 302)
                self.assertEqual(HistoriaClinicaEspecialidad.objects.latest("pk").observaciones, f"Bitácora intacta QA {app}")

    def test_legacy_therapy_observations_are_readable_and_preserved_after_three_text_edit(self):
        original = "Bitácora histórica de Terapias QA\nTexto exacto que debe permanecer."
        for patient in self.pacientes:
            history = HistoriaClinicaEspecialidad.objects.create(empresa=patient.empresa, paciente=patient, tipo="terapias", observaciones=original, creado_por=self.doctora)
            for app in (False, True):
                with self.subTest(company=patient.empresa.slug, app=app):
                    page = self.client.get(self.url(patient, history=history, app=app))
                    self.assertEqual(page.status_code, 200)
                    self.assertContains(page, "Bitácora histórica de Terapias QA")
                    self.assertNotContains(page, 'name="observaciones"')
                    data = {"fecha_atencion": "2026-12-10T13:15", "historia_enfermedad_actual": "Historia nueva QA", "diagnostico": "Diagnóstico nuevo QA", "plan_tratamiento": "Plan nuevo QA", "estado": "borrador"}
                    if app:
                        data["app"] = "1"
                    response = self.client.post(self.url(patient, history=history, app=app), data)
                    self.assertEqual(response.status_code, 302)
                    history.refresh_from_db()
                    self.assertEqual(history.observaciones, original)
                    self.assertEqual(history.historia_enfermedad_actual, "Historia nueva QA")
                    self.assertEqual(history.diagnostico, "Diagnóstico nuevo QA")
                    self.assertEqual(history.plan_tratamiento, "Plan nuevo QA")

    def test_invalid_native_control_finalization_still_requires_operational_data(self):
        before = self.crm_snapshot()
        count = HistoriaClinicaEspecialidad.objects.count()
        for tipo in self.CONTROLS:
            for app in (False, True):
                with self.subTest(tipo=tipo, app=app):
                    url = reverse("clinica_registrar_control_especial", args=[self.empresa.slug, self.paciente.pk, tipo]) + ("?app=1" if app else "")
                    data = {"accion": "finalizar", "programa_id": "", "sesion_id": "", "numero_sesion": "2", "firma_enfermeria": "", "nota_enfermeria": "Intento incompleto de control nativo QA"}
                    if app:
                        data["app"] = "1"
                    response = self.client.post(url, data)
                    self.assertEqual(response.status_code, 200)
                    key = "sesion_camara_form" if tipo == "camara_hiperbarica" else "sesion_terapia_form"
                    self.assertTrue(response.context[key].errors)
        self.assertEqual(before, self.crm_snapshot())
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)

    def test_old_doctor_draft_scope_cannot_restore_private_history_after_role_downgrade(self):
        from .clinical_workflow import build_workflow_config

        form = HistoriaClinicaEspecialidadForm(empresa=self.empresa, usuario=self.doctora, paciente=self.paciente, tipo="terapias")
        url = self.url(tipo="terapias")
        request = RequestFactory().get(url)
        request.user = self.doctora
        request.resolver_match = resolve(urlsplit(url).path)
        config = build_workflow_config(request, form, self.empresa, self.paciente, "especialidad", tipo="terapias", post_url=url)
        self.assertIsNotNone(config)
        endpoint = reverse("clinica_workflow_draft", args=[self.empresa.slug, self.paciente.pk])
        lease_page = self.client.get(endpoint, {"scope": config["scope"]})
        self.assertEqual(lease_page.status_code, 200)
        lease = lease_page.json()
        fields = {"historia_enfermedad_actual": ["BORRADOR-HEA-PRIVADA-UNIFORMIDAD-QA"], "diagnostico": ["BORRADOR-DIAGNOSTICO-PRIVADO-UNIFORMIDAD-QA"], "plan_tratamiento": ["Plan de borrador QA"]}
        saved = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")
        self.assertEqual(saved.status_code, 200)
        draft = BorradorFormularioClinico.objects.get(usuario=self.doctora)
        snapshot = draft.contenido
        Usuario.objects.filter(pk=self.doctora.pk).update(es_administrador_empresa=False, empresa=self.empresa, rol_sistema=self.enfermera.rol_sistema)
        self.doctora.refresh_from_db()
        self.client.force_login(self.doctora)
        denied = self.client.get(endpoint, {"scope": config["scope"]})
        self.assertEqual(denied.status_code, 403)
        self.assertNotContains(denied, "BORRADOR-HEA-PRIVADA-UNIFORMIDAD-QA", status_code=403)
        self.assertNotContains(denied, "BORRADOR-DIAGNOSTICO-PRIVADO-UNIFORMIDAD-QA", status_code=403)
        denied_post = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")
        self.assertEqual(denied_post.status_code, 403)
        draft.refresh_from_db()
        self.assertEqual(draft.contenido, snapshot)

    def test_limited_nurse_cannot_edit_private_control_or_therapy_history_by_direct_url(self):
        histories = []
        for tipo in (*self.CONTROLS, "terapias"):
            histories.append(HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo=tipo, historia_enfermedad_actual="HEA PRIVADA DE DOCTORA QA", diagnostico="DIAGNÓSTICO PRIVADO DE DOCTORA QA", plan_tratamiento="Plan publicado QA", datos_especialidad={"_plan_compartido": True}, creado_por=self.doctora))
        self.client.force_login(self.enfermera)
        for history in histories:
            for app in (False, True):
                with self.subTest(tipo=history.tipo, app=app):
                    url = self.url(history=history, app=app)
                    page = self.client.get(url)
                    self.assertEqual(page.status_code, 403)
                    self.assertNotContains(page, "HEA PRIVADA DE DOCTORA QA", status_code=403)
                    self.assertNotContains(page, "DIAGNÓSTICO PRIVADO DE DOCTORA QA", status_code=403)
                    data = {"fecha_atencion": "2026-12-10T14:15", "estado": "borrador", "historia_enfermedad_actual": "Intento de edición privada QA", "diagnostico": "Intento de diagnóstico privado QA", "plan_tratamiento": "Intento de plan QA"}
                    if app:
                        data["app"] = "1"
                    self.assertEqual(self.client.post(url, data).status_code, 403)
                    history.refresh_from_db()
                    self.assertEqual(history.historia_enfermedad_actual, "HEA PRIVADA DE DOCTORA QA")
                    self.assertEqual(history.diagnostico, "DIAGNÓSTICO PRIVADO DE DOCTORA QA")
                    self.assertEqual(history.plan_tratamiento, "Plan publicado QA")

    def test_limited_therapy_reader_hides_private_history_and_requires_permission_for_published_plan(self):
        HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="terapias", historia_enfermedad_actual="HEA TERAPIA PRIVADA QA", diagnostico="DIAGNÓSTICO TERAPIA PRIVADO QA", plan_tratamiento="PLAN TERAPIA COMPARTIDO QA", datos_especialidad={"_plan_compartido": True}, creado_por=self.doctora)
        HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="terapias", plan_tratamiento="TEXTO COMBINADO LEGADO PRIVADO QA", observaciones="Bitácora operativa histórica QA", creado_por=self.doctora)
        self.client.force_login(self.enfermera)
        base = reverse("clinica_paciente_expediente_seccion", args=[self.empresa.slug, self.paciente.pk, "terapias"])
        for app in (False, True):
            with self.subTest(app=app, can_read_plan=True):
                page = self.client.get(base + ("?app=1" if app else ""))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "HEA TERAPIA PRIVADA QA")
                self.assertNotContains(page, "DIAGNÓSTICO TERAPIA PRIVADO QA")
                self.assertNotContains(page, "TEXTO COMBINADO LEGADO PRIVADO QA")
                self.assertContains(page, "PLAN TERAPIA COMPARTIDO QA")
                self.assertContains(page, "Bitácora operativa histórica QA")
        RolSistema.objects.filter(pk=self.enfermera.rol_sistema_id).update(puede_ver_planes_tratamiento=False)
        for app in (False, True):
            with self.subTest(app=app, can_read_plan=False):
                page = self.client.get(base + ("?app=1" if app else ""))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "PLAN TERAPIA COMPARTIDO QA")
                self.assertNotContains(page, "HEA TERAPIA PRIVADA QA")
                self.assertNotContains(page, "DIAGNÓSTICO TERAPIA PRIVADO QA")
                self.assertNotContains(page, "TEXTO COMBINADO LEGADO PRIVADO QA")
                self.assertContains(page, "Bitácora operativa histórica QA")
