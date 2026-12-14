"""El diagnóstico separado se conserva sin ampliar la lectura de enfermería."""

from copy import deepcopy
import json
from urllib.parse import urlencode, urlsplit

from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from .forms import FUNCIONES_ORGANICAS_SISTEMAS, HistoriaClinicaEspecialidadForm
from .models import BorradorFormularioClinico, HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente


class SpecialtyDiagnosisPrivacyTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    CUSTOM = frozenset({"evaluacion_integral", "tricopigmentacion"})
    CONTROLS = frozenset({"camara_hiperbarica", "terapias_postquirurgicas"})

    @classmethod
    def setUpTestData(cls):
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica diagnóstico QA"})
        cls.doctora = Usuario.objects.create_user(username="diagnostico-doctora-qa", es_administrador_empresa=True)
        cls.pacientes = []
        for index, slug in enumerate(cls.SLUGS, 1):
            company = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"DIAG-PRIV-QA-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            cls.doctora.empresas_acceso.add(company)
            cls.pacientes.append(Paciente.objects.create(empresa=company, nombre=f"Paciente diagnóstico QA {index}", expediente_codigo=f"DIAG-QA-{index}", sexo="femenino"))
        cls.rol_enfermeria = RolSistema.objects.create(
            nombre="Enfermería diagnóstico QA", codigo="diagnostico-enfermeria-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_pacientes=True,
            puede_ver_enfermeria=True, puede_escribir_enfermeria=True,
            puede_ver_terapias=True, puede_escribir_terapias=True,
            puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True,
            puede_ver_postquirurgicas=True, puede_escribir_postquirurgicas=True,
            puede_ver_planes_tratamiento=True,
        )
        cls.enfermera = Usuario.objects.create_user(username="diagnostico-enfermera-qa", empresa=cls.pacientes[0].empresa, rol_sistema=cls.rol_enfermeria)
        cls.enfermera.empresas_acceso.add(*(patient.empresa for patient in cls.pacientes))

    def setUp(self):
        self.client.force_login(self.doctora)

    def create_url(self, patient, tipo, app=False):
        if tipo in self.CUSTOM:
            base = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk])
            query = {"app": "1", "formulario": tipo} if app else (
                {"seccion": "especialidad", "tipo": tipo} if tipo == "evaluacion_integral" else {"seccion": "tricopigmentacion"}
            )
        else:
            base = reverse("clinica_crear_historia_especialidad", args=[patient.empresa.slug, patient.pk, tipo])
            query = {**({"app": "1"} if app else {}), **({"seccion": "seguimiento"} if tipo in self.CONTROLS else {})}
        return base + ("?" + urlencode(query) if query else "")

    def edit_url(self, patient, historia, app=False):
        return reverse("clinica_editar_historia_especialidad", args=[patient.empresa.slug, patient.pk, historia.pk]) + ("?app=1" if app else "")

    def payload(self, tipo, *, app=False, marker="QA"):
        common = {
            "fecha_atencion": "2026-12-14T09:30", "estado": "borrador",
            "historia_enfermedad_actual": f"HEA-PRIVADA-{marker}",
            "diagnostico": f"DIAGNOSTICO-PRIVADO-{marker}",
            "plan_tratamiento": f"PLAN-COMPARTIDO-{marker}",
        }
        if tipo == "capilar":
            common.update(alopecia_escala="ludwig", alopecia_grado="I")
        if tipo in self.CUSTOM:
            prefix = "evaluacion" if tipo == "evaluacion_integral" else "tricopigmentacion"
            result = {prefix + "-" + name: value for name, value in common.items()}
            result["accion"] = "guardar_" + tipo
            if tipo == "evaluacion_integral":
                result.update({prefix + "-funcion_" + code: "normal" for code, _label in FUNCIONES_ORGANICAS_SISTEMAS})
            if app:
                result["formulario"] = tipo
        else:
            result = common
        if app:
            result["app"] = "1"
        return result

    @staticmethod
    def form_payload(form):
        data = {}
        for field in form:
            value = field.field.widget.format_value(field.value())
            data[field.html_name] = "" if value is None else value
        return data

    def test_crear_y_editar_diagnostico_en_ocho_especialidades_de_cuatro_empresas(self):
        for index, patient in enumerate(self.pacientes):
            for tipo, _label in HistoriaClinicaEspecialidad.TIPO_CHOICES:
                if tipo == "enfermeria":
                    continue
                app = bool(index % 2)
                marker = f"{patient.empresa.slug}-{tipo}"
                with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                    saved = self.client.post(self.create_url(patient, tipo, app), self.payload(tipo, app=app, marker=marker))
                    self.assertEqual(saved.status_code, 302)
                    historia = HistoriaClinicaEspecialidad.objects.filter(paciente=patient, tipo=tipo).latest("pk")
                    self.assertEqual(historia.diagnostico, f"DIAGNOSTICO-PRIVADO-{marker}")
                    self.assertEqual(historia.plan_tratamiento, f"PLAN-COMPARTIDO-{marker}")
                    self.assertNotIn("diagnostico", historia.datos_especialidad)
                    original_creator = historia.creado_por_id
                    edit = self.edit_url(patient, historia, not app)
                    page = self.client.get(edit)
                    self.assertEqual(page.status_code, 200)
                    form = page.context["form"]
                    self.assertEqual(form["diagnostico"].value(), historia.diagnostico)
                    data = self.form_payload(form)
                    data["diagnostico"] = f"DIAGNOSTICO-EDITADO-{marker}"
                    if not app:
                        data["app"] = "1"
                    updated = self.client.post(edit, data)
                    self.assertEqual(updated.status_code, 302)
                    historia.refresh_from_db()
                    self.assertEqual(historia.diagnostico, f"DIAGNOSTICO-EDITADO-{marker}")
                    self.assertEqual(historia.creado_por_id, original_creator)
                    self.assertEqual(historia.plan_tratamiento, f"PLAN-COMPARTIDO-{marker}")
        self.assertFalse(PlanTratamientoPaciente.objects.exists())

    def test_cliente_antiguo_sin_campo_conserva_diagnostico_y_vacio_expreso_lo_borra_web_app(self):
        for patient in self.pacientes:
            for app in (False, True):
                with self.subTest(company=patient.empresa.slug, app=app):
                    historia = HistoriaClinicaEspecialidad.objects.create(empresa=patient.empresa, paciente=patient, tipo="terapias", diagnostico="DIAGNOSTICO HISTORICO INTEGRO QA", creado_por=self.doctora)
                    data = {"fecha_atencion": "2026-12-14T10:30", "estado": "borrador", "historia_enfermedad_actual": "EVOLUCION NUEVA QA", "plan_tratamiento": ""}
                    if app:
                        data["app"] = "1"
                    url = self.edit_url(patient, historia, app)
                    self.assertEqual(self.client.post(url, data).status_code, 302)
                    historia.refresh_from_db()
                    self.assertEqual(historia.diagnostico, "DIAGNOSTICO HISTORICO INTEGRO QA")
                    self.assertEqual(historia.historia_enfermedad_actual, "EVOLUCION NUEVA QA")
                    self.assertNotIn("_plan_compartido", historia.datos_especialidad)
                    self.assertEqual(self.client.post(url, {**data, "diagnostico": ""}).status_code, 302)
                    historia.refresh_from_db()
                    self.assertEqual(historia.diagnostico, "")

    def test_diagnostico_editado_no_publica_plan_combinado_historico_ni_alterar_saltos(self):
        for patient in self.pacientes:
            original = "HISTORIA ANTIGUA PRIVADA QA\nPLAN ANTIGUO COMBINADO QA"
            historia = HistoriaClinicaEspecialidad.objects.create(empresa=patient.empresa, paciente=patient, tipo="terapias", diagnostico="Diagnóstico anterior QA", plan_tratamiento=original, creado_por=self.doctora)
            response = self.client.post(self.edit_url(patient, historia), {
                "fecha_atencion": "2026-12-14T11:30", "estado": "borrador",
                "historia_enfermedad_actual": "", "diagnostico": "DIAGNOSTICO NUEVO PRIVADO QA",
                "plan_tratamiento": original.replace("\n", "\r\n"),
            })
            self.assertEqual(response.status_code, 302)
            historia.refresh_from_db()
            self.assertEqual(historia.diagnostico, "DIAGNOSTICO NUEVO PRIVADO QA")
            self.assertNotIn("_plan_compartido", historia.datos_especialidad)
            self.client.force_login(self.enfermera)
            for app in (False, True):
                url = reverse("clinica_planes_tratamiento_paciente", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if app else "")
                page = self.client.get(url)
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "DIAGNOSTICO NUEVO PRIVADO QA")
                self.assertNotContains(page, "HISTORIA ANTIGUA PRIVADA QA")
            self.client.force_login(self.doctora)

    def test_planes_de_enfermeria_no_reciben_diagnostico_hea_json_ni_notas_privadas(self):
        for patient in self.pacientes:
            for tipo, _label in HistoriaClinicaEspecialidad.TIPO_CHOICES:
                if tipo == "enfermeria":
                    continue
                HistoriaClinicaEspecialidad.objects.create(
                    empresa=patient.empresa, paciente=patient, tipo=tipo, creado_por=self.doctora,
                    diagnostico=f"DIAG-PRIVADO-{tipo}", historia_enfermedad_actual=f"HEA-PRIVADA-{tipo}",
                    notas_privadas_doctor=f"NOTA-PRIVADA-{tipo}", plan_tratamiento=f"PLAN-PUBLICADO-{tipo}",
                    datos_especialidad={"_plan_compartido": True, "diagnostico_retirado": "JSON-PRIVADO-QA"},
                )
            self.client.force_login(self.enfermera)
            for app in (False, True):
                url = reverse("clinica_planes_tratamiento_paciente", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if app else "")
                page = self.client.get(url)
                self.assertEqual(page.status_code, 200)
                for marker in ("DIAG-PRIVADO-", "HEA-PRIVADA-", "NOTA-PRIVADA-", "JSON-PRIVADO-QA"):
                    self.assertNotContains(page, marker)
                for tipo, _label in HistoriaClinicaEspecialidad.TIPO_CHOICES:
                    if tipo != "enfermeria":
                        self.assertContains(page, f"PLAN-PUBLICADO-{tipo}")
                for plan in page.context["planes"]:
                    self.assertFalse(hasattr(plan, "diagnostico"))
                    self.assertFalse(hasattr(plan, "historia_enfermedad_actual"))
                    self.assertFalse(hasattr(plan, "datos_especialidad"))

    def test_lectura_limitada_de_terapias_omite_diagnostico_y_su_edicion_directa(self):
        patient = self.pacientes[0]
        diagnosis_only = HistoriaClinicaEspecialidad.objects.create(empresa=patient.empresa, paciente=patient, tipo="terapias", diagnostico="DIAGNOSTICO-TERAPIA-SOLO-PRIVADO-QA", observaciones="BITACORA OPERATIVA INTACTA QA", creado_por=self.doctora)
        self.client.force_login(self.enfermera)
        base = reverse("clinica_paciente_expediente_seccion", args=[patient.empresa.slug, patient.pk, "terapias"])
        for app in (False, True):
            page = self.client.get(base + ("?app=1" if app else ""))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "BITACORA OPERATIVA INTACTA QA")
            self.assertNotContains(page, diagnosis_only.diagnostico)
            self.assertFalse(any(campo["label"] == "Diagnóstico" for nota in page.context["notas"] for campo in nota["campos"]))
            denied = self.client.get(self.edit_url(patient, diagnosis_only, app))
            self.assertEqual(denied.status_code, 403)
            self.assertNotContains(denied, diagnosis_only.diagnostico, status_code=403)
        diagnosis_only.refresh_from_db()
        self.assertEqual(diagnosis_only.diagnostico, "DIAGNOSTICO-TERAPIA-SOLO-PRIVADO-QA")

    def test_borrador_solo_diagnostico_de_doctora_no_se_recupera_tras_bajar_permiso(self):
        from .clinical_workflow import build_workflow_config

        patient = self.pacientes[0]
        url = reverse("clinica_historial_clinico_consolidado", args=[patient.empresa.slug, patient.pk]) + "?seccion=diagnostico"
        form = HistoriaClinicaEspecialidadForm(empresa=patient.empresa, usuario=self.doctora, paciente=patient, tipo="terapias", seccion="diagnostico", prefix="historia_terapias")
        request = RequestFactory().get(url)
        request.user, request.resolver_match = self.doctora, resolve(urlsplit(url).path)
        config = build_workflow_config(request, form, patient.empresa, patient, "especialidad", tipo="terapias")
        self.assertIsNotNone(config)
        self.assertIn("historia_terapias-diagnostico", config["allowed_fields"])
        self.assertNotIn("historia_terapias-historia_enfermedad_actual", config["allowed_fields"])
        self.assertNotIn("historia_terapias-plan_tratamiento", config["allowed_fields"])
        endpoint = reverse("clinica_workflow_draft", args=[patient.empresa.slug, patient.pk])
        lease = self.client.get(endpoint, {"scope": config["scope"]}).json()
        fields = {"historia_terapias-diagnostico": ["DIAGNOSTICO DE BORRADOR EXCLUSIVO PRIVADO QA"]}
        payload = {"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}
        self.assertEqual(self.client.post(endpoint, json.dumps(payload), content_type="application/json").status_code, 200)
        draft = BorradorFormularioClinico.objects.get(usuario=self.doctora)
        snapshot = deepcopy(draft.contenido)
        Usuario.objects.filter(pk=self.doctora.pk).update(es_administrador_empresa=False, empresa=patient.empresa, rol_sistema=self.rol_enfermeria)
        self.doctora.refresh_from_db()
        self.client.force_login(self.doctora)
        for response in (
            self.client.get(endpoint, {"scope": config["scope"]}),
            self.client.post(endpoint, json.dumps(payload), content_type="application/json"),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertNotContains(response, "DIAGNOSTICO DE BORRADOR EXCLUSIVO PRIVADO QA", status_code=403)
        draft.refresh_from_db()
        self.assertEqual(draft.contenido, snapshot)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())

    def test_lector_de_especialidad_sin_permiso_diagnosticos_no_recibe_valores_historicos(self):
        patient = self.pacientes[0]
        historia = HistoriaClinicaEspecialidad.objects.create(empresa=patient.empresa, paciente=patient, tipo="capilar", diagnostico="DIAGNOSTICO-HISTORICO-RESTRINGIDO-QA", creado_por=self.doctora)
        role = RolSistema.objects.create(nombre="Capilar sin diagnósticos QA", codigo="capilar-sin-diagnosticos-qa", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, puede_clinica=True, puede_ver_pacientes=True, puede_ver_historia_clinica=True, puede_ver_capilar=True)
        lector = Usuario.objects.create_user(username="lector-capilar-sin-diagnostico-qa", empresa=patient.empresa, rol_sistema=role)
        self.client.force_login(lector)
        for app in (False, True):
            url = reverse("clinica_crear_historia_especialidad", args=[patient.empresa.slug, patient.pk, "capilar"]) + ("?app=1" if app else "")
            # The write form is forbidden to a read-only specialty account.
            self.assertIn(self.client.get(url).status_code, (302, 403))
            read = reverse("clinica_historias_especialidad", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if app else "")
            page = self.client.get(read)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, historia.diagnostico)
        historia.refresh_from_db()
        self.assertEqual(historia.diagnostico, "DIAGNOSTICO-HISTORICO-RESTRINGIDO-QA")
