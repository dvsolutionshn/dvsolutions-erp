"""Recuperación y confirmación clínicas, sin datos ni servicios de producción."""

import json
from copy import deepcopy
from html.parser import HTMLParser
from urllib.parse import urlsplit
from uuid import uuid4

from django.test import Client, RequestFactory, TestCase, tag
from django.urls import resolve, reverse
from django.core import signing
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.forms import (
    ProgramaCamaraHiperbaricaForm, ProgramaTerapiaPostQuirurgicaForm,
    SesionCamaraHiperbaricaForm, SesionTerapiaPostQuirurgicaForm,
)
from crm.models import (
    CitaCliente,
    ProgramaCamaraHiperbarica, ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica, SesionTerapiaPostQuirurgica,
)
from .forms import (
    AntecedenteAdicionalPacienteForm, EvaluacionClinicaIntegralForm,
    HistoriaClinicaEspecialidadForm, PlanTratamientoPacienteForm,
    PreconsultaClinicaPublicaForm, TricopigmentacionForm,
)
from .models import (
    AntecedenteAdicionalPaciente, HistoriaClinicaEspecialidad, Paciente,
    PlanTratamientoPaciente, PreconsultaClinica, ProfesionalSalud, ServicioClinico,
)


class _WorkflowMarkup(HTMLParser):
    """Leer la misma configuración que consume JavaScript en el HTML real."""

    def __init__(self, content):
        super().__init__()
        self.in_container = self.in_script = False
        self.buffer, self.configs = "", []
        self.continue_url, self.records = None, set()
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "data-clinical-save-ok" in attributes:
            self.continue_url = attributes.get("href")
        if "data-clinical-record-model" in attributes and "data-clinical-record-id" in attributes:
            self.records.add((attributes["data-clinical-record-model"], attributes["data-clinical-record-id"]))
        if tag == "span" and "data-clinical-workflow-config" in attributes:
            self.in_container = True
        if tag == "script" and self.in_container:
            self.in_script, self.buffer = True, ""

    def handle_data(self, data):
        if self.in_script:
            self.buffer += data

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.configs.append(json.loads(self.buffer))
            self.in_script = False
        if tag == "span":
            self.in_container = False


class ClinicalWorkflowIntegrationTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    CASES = (
        ("especialidad", "capilar", "plan_tratamiento", ""),
        ("especialidad", "medicina_estetica", "plan_tratamiento", ""),
        ("especialidad", "cirugia_plastica", "plan_tratamiento", ""),
        ("especialidad", "enfermeria", "observaciones", ""),
        ("especialidad", "terapias", "historia_enfermedad_actual", ""),
        ("evaluacion", "evaluacion_integral", "funciones_generales", ""),
        ("tricopigmentacion", "tricopigmentacion", "observaciones", ""),
        ("camara", "camara_hiperbarica", "nota_enfermeria", ""),
        ("postquirurgicas", "terapias_postquirurgicas", "nota_enfermeria", ""),
        ("general", "", "diagnostico_medico_detalle", ""),
        ("plan", "", "texto", ""),
        ("antecedente", "", "contenido", ""),
        ("evaluacion", "evaluacion_integral", "funciones_generales", "funciones_organicas"),
        ("evaluacion", "evaluacion_integral", "examen_fisico", "examen_fisico"),
    )
    CLINICAL_MODELS = (
        Paciente, HistoriaClinicaEspecialidad, PreconsultaClinica,
        AntecedenteAdicionalPaciente, PlanTratamientoPaciente,
        ProgramaCamaraHiperbarica, ProgramaTerapiaPostQuirurgica,
        SesionCamaraHiperbarica, SesionTerapiaPostQuirurgica,
    )

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        cls.doctora = Usuario.objects.create_user(username="workflow-integration-doctora", es_administrador_empresa=True)
        cls.otro_usuario = Usuario.objects.create_user(username="workflow-integration-otro", es_administrador_empresa=True)
        cls.empresas, cls.pacientes = [], []
        for indice, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"WF-INTEGRATION-{indice}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            cls.doctora.empresas_acceso.add(empresa)
            cls.otro_usuario.empresas_acceso.add(empresa)
            paciente = Paciente.objects.create(
                empresa=empresa, nombre=f"Paciente de prueba workflow {indice}", expediente_codigo=f"WF-{indice}", sexo="femenino",
            )
            ProfesionalSalud.objects.create(empresa=empresa, usuario=cls.doctora, nombre=f"Doctora QA {indice}")
            cls.empresas.append(empresa)
            cls.pacientes.append(paciente)
        cls.empresa, cls.paciente = cls.empresas[0], cls.pacientes[0]

    def setUp(self):
        self.client.force_login(self.doctora)
        self.otro_navegador = Client()
        self.otro_navegador.force_login(self.doctora)
        self.factory = RequestFactory()

    def _form_and_source(self, kind, tipo, paciente, *, app=False, context="", prefix="", instance=None, user=None):
        empresa, usuario = paciente.empresa, user or self.doctora
        params = "?app=1" if app else ""
        if kind == "especialidad":
            form = HistoriaClinicaEspecialidadForm(empresa=empresa, usuario=usuario, paciente=paciente, tipo=tipo, prefix=prefix, instance=instance)
            route = "clinica_editar_historia_especialidad" if instance else "clinica_crear_historia_especialidad"
            source = reverse(route, args=[empresa.slug, paciente.pk, instance.pk if instance else tipo]) + params
            return form, source, ""
        if kind in {"evaluacion", "tricopigmentacion", "antecedente"}:
            source = reverse("clinica_historial_clinico_consolidado", args=[empresa.slug, paciente.pk])
            if kind == "antecedente":
                return AntecedenteAdicionalPacienteForm(prefix="antecedente_adicional"), source + ("?app=1&formulario=antecedentes" if app else "?seccion=antecedentes"), "guardar_antecedente_adicional"
            if kind == "tricopigmentacion":
                return TricopigmentacionForm(empresa=empresa, usuario=usuario, prefix="tricopigmentacion"), source + ("?app=1&formulario=tricopigmentacion" if app else "?seccion=tricopigmentacion"), "guardar_tricopigmentacion"
            name, pre, section = {
                "": ("evaluacion_integral", "evaluacion", None),
                "funciones_organicas": ("funciones_organicas", "funciones", "funciones_organicas"),
                "examen_fisico": ("examen_fisico", "examen", "examen_fisico"),
            }[context]
            form = EvaluacionClinicaIntegralForm(empresa=empresa, usuario=usuario, prefix=pre, seccion=section)
            return form, source + (f"?app=1&formulario={name}" if app else (f"?seccion={section}" if section else "")), "guardar_" + name
        if kind in {"camara", "postquirurgicas"}:
            programa, sesion = (ProgramaCamaraHiperbaricaForm, SesionCamaraHiperbaricaForm) if kind == "camara" else (ProgramaTerapiaPostQuirurgicaForm, SesionTerapiaPostQuirurgicaForm)
            source = reverse("clinica_registrar_control_especial", args=[empresa.slug, paciente.pk, tipo]) + params
            return (programa(), sesion()), source, ""
        if kind == "general":
            source = reverse("clinica_completar_historia_clinica_paciente", args=[empresa.slug, paciente.pk]) + params
            return PreconsultaClinicaPublicaForm(empresa=empresa, paciente=paciente), source, ""
        if kind == "plan":
            source = reverse("clinica_planes_tratamiento_paciente", args=[empresa.slug, paciente.pk]) + params
            return PlanTratamientoPacienteForm(), source, ""
        raise AssertionError(kind)

    def config(self, kind="especialidad", tipo="medicina_estetica", paciente=None, *, app=False, context="", prefix="", instance=None, user=None):
        from .clinical_workflow import build_workflow_config

        paciente = paciente or self.paciente
        form, source, action = self._form_and_source(kind, tipo, paciente, app=app, context=context, prefix=prefix, instance=instance, user=user)
        request = self.factory.get(source)
        request.user = user or self.doctora
        request.resolver_match = resolve(urlsplit(source).path)
        config = build_workflow_config(request, form, paciente.empresa, paciente, kind, tipo=tipo, instance=instance, action=action, context_key=context)
        self.assertTrue(config, (kind, tipo, context))
        return config, form, source

    def draft_url(self, paciente=None):
        paciente = paciente or self.paciente
        return reverse("clinica_workflow_draft", args=[paciente.empresa.slug, paciente.pk])

    def lease(self, config, paciente=None, client=None):
        response = (client or self.client).get(self.draft_url(paciente), {"scope": config["scope"]})
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.json()

    def autosave(self, config, lease, fields, paciente=None, client=None):
        return (client or self.client).post(self.draft_url(paciente), data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")

    def clinical_snapshot(self):
        return {model._meta.label_lower: list(model.objects.order_by("pk").values()) for model in self.CLINICAL_MODELS}

    def test_formularios_de_cuatro_empresas_recuperan_texto_incompleto_web_y_app_sin_crear_notas(self):
        for paciente in self.pacientes:
            for kind, tipo, campo, context in self.CASES:
                for app in (False, True):
                    with self.subTest(empresa=paciente.empresa.slug, kind=kind, tipo=tipo, context=context, app=app):
                        config, form, _source = self.config(kind, tipo, paciente, app=app, context=context)
                        formularios = form if isinstance(form, tuple) else (form,)
                        owner = next(f for f in formularios if campo in f.fields)
                        nombre = owner.add_prefix(campo)
                        texto = f"BORRADOR INCOMPLETO QA {paciente.empresa.slug} {kind} {tipo} {context} {app}\nSegunda línea pendiente"
                        before = self.clinical_snapshot()
                        lease = self.lease(config, paciente)
                        response = self.autosave(config, lease, {nombre: [texto]}, paciente)
                        self.assertEqual(response.status_code, 200, response.content[:300])
                        reopened = self.lease(config, paciente, self.otro_navegador)
                        self.assertEqual(reopened["fields"][nombre], [texto])
                        self.assertEqual(self.clinical_snapshot(), before)

    def test_formularios_reales_web_y_app_publican_configuracion_valida_en_las_cuatro_clinicas(self):
        from .clinical_workflow import SCOPE_SALT

        for paciente in self.pacientes:
            for kind, tipo, campo, context in self.CASES:
                contrato_web = None
                for app in (False, True):
                    # En web la evaluación integral se presenta en sus dos
                    # formularios existentes de funciones y examen físico.
                    if kind == "evaluacion" and not context and not app:
                        continue
                    with self.subTest(empresa=paciente.empresa.slug, kind=kind, tipo=tipo, context=context, app=app):
                        _form, source, action = self._form_and_source(kind, tipo, paciente, app=app, context=context)
                        if kind == "plan" and app:
                            source = reverse("clinica_plan_tratamiento_crear_app", args=[paciente.empresa.slug, paciente.pk]) + "?app=1"
                        response = self.client.get(source)
                        self.assertEqual(response.status_code, 200, response.headers)
                        configs = _WorkflowMarkup(response.content.decode()).configs
                        matching = []
                        for config in configs:
                            scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                            if scope["kind"] == kind and (kind != "especialidad" or scope["tipo"] == tipo) and (not action or scope["action"] == action):
                                matching.append(config)
                        self.assertTrue(matching, f"Falta integración de autoguardado: {source} ({kind}/{tipo}/{action})")
                        config = matching[0]
                        scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                        if app and contrato_web is not None:
                            self.assertEqual(scope["key"], contrato_web, "Web y app deben recuperar el mismo borrador")
                        else:
                            contrato_web = scope["key"]
                        self.assertTrue(any(name == campo or name.endswith("-" + campo) for name in config["allowed_fields"]))
                        self.assertEqual(self.client.get(config["endpoint"], {"scope": config["scope"]}).status_code, 200)

    def test_prefijo_web_inline_y_app_recuperan_el_mismo_borrador(self):
        inline, _form, _source = self.config(prefix="historia_medicina_estetica")
        lease = self.lease(inline)
        text = "BORRADOR COMPARTIDO ENTRE WEB Y APP QA"
        response = self.autosave(inline, lease, {"historia_medicina_estetica-plan_tratamiento": [text]})
        self.assertEqual(response.status_code, 200)
        app, _form, _source = self.config(app=True)
        restored = self.lease(app, client=self.otro_navegador)
        self.assertEqual(restored["fields"]["plan_tratamiento"], [text])

    def test_otro_usuario_y_otra_empresa_no_pueden_leer_el_scope(self):
        config, _form, _source = self.config()
        lease = self.lease(config)
        response = self.autosave(config, lease, {"plan_tratamiento": ["PRIVADO DEL AUTOR QA"]})
        self.assertEqual(response.status_code, 200)
        other = Client()
        other.force_login(self.otro_usuario)
        for response in (other.get(self.draft_url(), {"scope": config["scope"]}), self.client.get(self.draft_url(self.pacientes[1]), {"scope": config["scope"]})):
            self.assertIn(response.status_code, (400, 403, 404))
            self.assertNotContains(response, "PRIVADO DEL AUTOR QA", status_code=response.status_code)

    def test_dos_pestanas_no_sobrescriben_una_revision_mas_reciente(self):
        config, _form, _source = self.config()
        first = self.lease(config)
        stale = deepcopy(first)
        response = self.autosave(config, first, {"plan_tratamiento": ["PRIMERA REVISION QA"]})
        self.assertEqual(response.status_code, 200)
        response = self.autosave(config, stale, {"plan_tratamiento": ["RESPUESTA TARDIA QA"]}, client=self.otro_navegador)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.lease(config)["fields"]["plan_tratamiento"], ["PRIMERA REVISION QA"])

    def test_revocacion_de_permiso_y_logout_cierran_el_acceso_al_borrador(self):
        config, _form, _source = self.config()
        lease = self.lease(config)
        self.assertEqual(self.autosave(config, lease, {"plan_tratamiento": ["PRIVADO SIN PERMISO QA"]}).status_code, 200)
        rol = RolSistema.objects.create(nombre="Lector workflow QA", codigo="workflow-reader-qa", es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, puede_ver_historia_clinica=True, puede_ver_medicina_estetica=True)
        Usuario.objects.filter(pk=self.doctora.pk).update(es_administrador_empresa=False, rol_sistema=rol)
        denied = self.client.get(self.draft_url(), {"scope": config["scope"]})
        self.assertIn(denied.status_code, (400, 403, 404))
        self.assertNotContains(denied, "PRIVADO SIN PERMISO QA", status_code=denied.status_code)
        anonymous = Client().get(self.draft_url(), {"scope": config["scope"]})
        self.assertIn(anonymous.status_code, (302, 401, 403))

    def test_campos_de_autoria_ajenos_y_csrf_no_se_aceptan(self):
        config, _form, _source = self.config()
        lease = self.lease(config)
        for fields in ({"profesional": ["999"]}, {"empresa": [str(self.empresas[1].pk)]}, {"paciente": [str(self.pacientes[1].pk)]}, {"plan_tratamiento": [{"privado": "estructura no permitida"}]}):
            with self.subTest(fields=tuple(fields)):
                self.assertIn(self.autosave(config, lease, fields).status_code, (400, 403))
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.doctora)
        from .models import BorradorFormularioClinico

        before = BorradorFormularioClinico.objects.count()
        response = self.autosave(config, lease, {"plan_tratamiento": ["SIN CSRF QA"]}, client=protected)
        # El proyecto usa csrf_failure para pedir ingreso de nuevo (302).
        self.assertIn(response.status_code, (302, 403))
        if response.status_code == 302:
            self.assertEqual(resolve(urlsplit(response["Location"]).path).url_name, "empresa_login")
        self.assertEqual(BorradorFormularioClinico.objects.count(), before)

    def test_nota_enfermeria_finalizada_rechaza_el_scope_que_antes_era_editable(self):
        historia = HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="enfermeria", observaciones="ORIGINAL ENFERMERIA QA", estado="borrador", creado_por=self.doctora)
        config, _form, _source = self.config(tipo="enfermeria", instance=historia)
        lease = self.lease(config)
        HistoriaClinicaEspecialidad.objects.filter(pk=historia.pk).update(estado="finalizada")
        response = self.autosave(config, lease, {"observaciones": ["NO REABRIR FINALIZADA QA"]})
        self.assertIn(response.status_code, (403, 409, 410))
        historia.refresh_from_db()
        self.assertEqual(historia.estado, "finalizada")
        self.assertEqual(historia.observaciones, "ORIGINAL ENFERMERIA QA")

    def test_version_clinica_modificada_despues_de_abrir_no_se_sobrescribe(self):
        historia = HistoriaClinicaEspecialidad.objects.create(
            empresa=self.empresa, paciente=self.paciente, tipo="medicina_estetica",
            plan_tratamiento="VERSION ORIGINAL QA", creado_por=self.doctora,
        )
        config, _form, source = self.config(instance=historia)
        lease = self.lease(config)
        historia.plan_tratamiento = "VERSION MAS RECIENTE QA"
        historia.save()
        response = self.autosave(config, lease, {"plan_tratamiento": ["AUTOGUARDADO VIEJO QA"]})
        self.assertEqual(response.status_code, 409)
        response = self.client.post(source, {**self._valid_note_data(), "_clinical_workflow": self._submission(config, lease)})
        self.assertEqual(response.status_code, 409)
        historia.refresh_from_db()
        self.assertEqual(historia.plan_tratamiento, "VERSION MAS RECIENTE QA")

    def test_editor_breve_no_acepta_el_id_de_otra_nota_con_scope_valido(self):
        from .clinical_workflow import build_workflow_config
        from .workflow_forms import TextoHistoriaClinicaForm

        first = HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="medicina_estetica", plan_tratamiento="PRIMERA NOTA QA", creado_por=self.doctora)
        second = HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="medicina_estetica", plan_tratamiento="SEGUNDA NOTA QA", creado_por=self.doctora)
        source = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, self.paciente.pk])
        request = self.factory.get(source)
        request.user, request.resolver_match = self.doctora, resolve(source)
        config = build_workflow_config(request, TextoHistoriaClinicaForm(), self.empresa, self.paciente, "especialidad", tipo=first.tipo, instance=first, action="editar_texto_historia", context_key="texto")
        self.assertTrue(config)
        lease = self.lease(config)
        response = self.client.post(source, {"accion": "editar_texto_historia", "historia_id": str(second.pk), "texto_historia": "NO DEBE GUARDARSE QA", "_clinical_workflow": self._submission(config, lease)})
        self.assertEqual(response.status_code, 403)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.plan_tratamiento, "PRIMERA NOTA QA")
        self.assertEqual(second.plan_tratamiento, "SEGUNDA NOTA QA")

    def test_control_no_acepta_el_id_de_otra_sesion_con_scope_valido(self):
        from .clinical_workflow import build_workflow_config

        programa = ProgramaCamaraHiperbarica.objects.create(empresa=self.empresa, paciente=self.paciente, creado_por=self.doctora)
        first = SesionCamaraHiperbarica.objects.create(programa=programa, empresa=self.empresa, paciente=self.paciente, numero_sesion=1, nota_enfermeria="PRIMERA SESION QA")
        second = SesionCamaraHiperbarica.objects.create(programa=programa, empresa=self.empresa, paciente=self.paciente, numero_sesion=2, nota_enfermeria="SEGUNDA SESION QA")
        source = reverse("clinica_registrar_control_especial", args=[self.empresa.slug, self.paciente.pk, "camara_hiperbarica"]) + f"?programa={programa.pk}&sesion={first.pk}"
        request = self.factory.get(source)
        request.user, request.resolver_match = self.doctora, resolve(urlsplit(source).path)
        config = build_workflow_config(request, SesionCamaraHiperbaricaForm(instance=first), self.empresa, self.paciente, "camara", extra_form=ProgramaCamaraHiperbaricaForm(instance=programa), instance=first)
        self.assertTrue(config)
        response = self.client.post(source, {"programa_id": str(programa.pk), "sesion_id": str(second.pk), "numero_sesion": "2", "nota_enfermeria": "NO DEBE GUARDARSE QA", "accion": "borrador", "_clinical_workflow": self._submission(config, self.lease(config))})
        self.assertEqual(response.status_code, 403)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.nota_enfermeria, "PRIMERA SESION QA")
        self.assertEqual(second.nota_enfermeria, "SEGUNDA SESION QA")

    def test_enfermeria_sin_permiso_medico_solo_autoguarda_sus_campos_permitidos(self):
        from .clinical_workflow import build_workflow_config

        rol = RolSistema.objects.create(
            nombre="Enfermería workflow QA", codigo="workflow-nursing-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_pacientes=True,
            puede_ver_enfermeria=True, puede_escribir_enfermeria=True,
        )
        enfermera = Usuario.objects.create_user(username="workflow-nurse-qa", empresa=self.empresa, rol_sistema=rol)
        client = Client()
        client.force_login(enfermera)
        config, form, _source = self.config(tipo="enfermeria", user=enfermera)
        self.assertFalse(enfermera.es_administrador_empresa)
        self.assertNotIn("notas_privadas_doctor", config["allowed_fields"])
        lease = self.lease(config, client=client)
        response = self.autosave(config, lease, {"observaciones": ["BORRADOR DE ENFERMERIA QA"]}, client=client)
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(self.lease(config, client=client)["fields"]["observaciones"], ["BORRADOR DE ENFERMERIA QA"])
        self.assertEqual(self.autosave(config, self.lease(config, client=client), {"notas_privadas_doctor": ["NO PERMITIDO"]}, client=client).status_code, 403)

        form, source, action = self._form_and_source("especialidad", "medicina_estetica", self.paciente, user=enfermera)
        request = self.factory.get(source)
        request.user, request.resolver_match = enfermera, resolve(urlsplit(source).path)
        self.assertIsNone(build_workflow_config(request, form, self.empresa, self.paciente, "especialidad", tipo="medicina_estetica", action=action))

    def test_solo_lectura_bloquea_borrador_aunque_el_rol_conserve_permiso_de_escribir(self):
        config, _form, _source = self.config()
        lease = self.lease(config)
        self.assertEqual(self.autosave(config, lease, {"plan_tratamiento": ["BORRADOR ANTES DE SOLO LECTURA QA"]}).status_code, 200)
        rol = RolSistema.objects.create(
            nombre="Clínica lectura workflow QA", codigo="workflow-readonly-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_medicina_estetica=True,
            puede_crear_medicina_estetica=True, solo_lectura_clinica=True,
        )
        Usuario.objects.filter(pk=self.doctora.pk).update(es_administrador_empresa=False, rol_sistema=rol)
        for response in (self.client.get(self.draft_url(), {"scope": config["scope"]}), self.autosave(config, lease, {"plan_tratamiento": ["CAMBIO BLOQUEADO QA"]})):
            self.assertEqual(response.status_code, 403)
            self.assertNotContains(response, "BORRADOR ANTES DE SOLO LECTURA QA", status_code=403)

    def test_examen_y_antecedentes_respetan_los_permisos_especificos_del_formulario_original(self):
        examen = RolSistema.objects.create(
            nombre="Examen físico workflow QA", codigo="workflow-exam-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_examen_fisico=True, puede_editar_examen_fisico=True,
        )
        usuario = Usuario.objects.create_user(username="workflow-exam-qa", empresa=self.empresa, rol_sistema=examen)
        client = Client()
        client.force_login(usuario)
        config, form, _source = self.config("evaluacion", "evaluacion_integral", context="examen_fisico", user=usuario)
        response = self.autosave(config, self.lease(config, client=client), {form.add_prefix("examen_fisico"): ["EXAMEN PERMITIDO QA"]}, client=client)
        self.assertEqual(response.status_code, 200, response.content[:300])

        legacy = RolSistema.objects.create(
            nombre="Historia granular V1 workflow QA", codigo="workflow-history-v1-qa",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            puede_clinica=True, puede_ver_historia_clinica=True, puede_editar_historia_clinica=True,
        )
        usuario.rol_sistema = legacy
        usuario.save(update_fields=["rol_sistema"])
        config, form, _source = self.config("antecedente", "", user=usuario)
        response = self.autosave(config, self.lease(config, client=client), {form.add_prefix("contenido"): ["ANTECEDENTE V1 PERMITIDO QA"]}, client=client)
        self.assertEqual(response.status_code, 200, response.content[:300])

    def _submission(self, config, lease):
        return json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "submission": str(uuid4())})

    def _valid_note_data(self, app=False):
        data = {"fecha_atencion": "2026-12-02T10:00", "plan_tratamiento": "NOTA DEFINITIVA QA", "estado": "borrador"}
        if app:
            data["app"] = "1"
        return data

    @tag("clinical_render_save")
    def test_confirmacion_corresponde_al_guardado_real_y_doble_click_no_crea_otra_nota(self):
        from .models import ConfirmacionGuardadoClinico

        for app, estado in ((False, "borrador"), (False, "finalizada"), (True, "borrador"), (True, "finalizada")):
            with self.subTest(app=app, estado=estado):
                config, _form, source = self.config(app=app)
                lease = self.lease(config)
                saved = self.autosave(config, lease, {"plan_tratamiento": ["BORRADOR PREVIO QA"]})
                self.assertEqual(saved.status_code, 200)
                lease = self.lease(config)
                data = self._valid_note_data(app)
                data["estado"] = estado
                data["_clinical_workflow"] = self._submission(config, lease)
                before = HistoriaClinicaEspecialidad.objects.count()
                response = self.client.post(source, data)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(resolve(urlsplit(response["Location"]).path).url_name, "clinica_workflow_success")
                self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), before + 1)
                receipt = self.client.get(response["Location"])
                self.assertContains(receipt, "Guardado exitoso")
                self.assertContains(receipt, "Borrador" if estado == "borrador" else "Finalizada")
                self.assertContains(receipt, "data-clinical-save-ok")
                markup = _WorkflowMarkup(receipt.content.decode())
                self.assertTrue(markup.continue_url)
                listing = self.client.get(markup.continue_url)
                self.assertEqual(listing.status_code, 200, listing.headers)
                saved_note = HistoriaClinicaEspecialidad.objects.order_by("-pk").first()
                self.assertIn((saved_note._meta.label_lower, str(saved_note.pk)), _WorkflowMarkup(listing.content.decode()).records)
                repeated = self.client.post(source, data)
                self.assertEqual(repeated.status_code, 302)
                self.assertEqual(repeated["Location"], response["Location"])
                self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), before + 1)
                late = self.autosave(config, lease, {"plan_tratamiento": ["PETICION TARDIA QA"]})
                self.assertIn(late.status_code, (409, 410))
                self.assertGreater(ConfirmacionGuardadoClinico.objects.count(), 0)
                other = Client()
                other.force_login(self.otro_usuario)
                stolen = other.get(response["Location"])
                self.assertIn(stolen.status_code, (403, 404))

    @tag("clinical_render_save")
    def test_guardar_plan_desde_app_confirma_y_abre_listado_que_permite_resaltar_el_registro(self):
        config, _form, source = self.config("plan", "", app=True)
        lease = self.lease(config)
        response = self.client.post(source, {"app": "1", "texto": "PLAN QA CON CONFIRMACION", "_clinical_workflow": self._submission(config, lease)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(resolve(urlsplit(response["Location"]).path).url_name, "clinica_workflow_success")
        receipt = self.client.get(response["Location"])
        self.assertEqual(receipt.status_code, 200)
        markup = _WorkflowMarkup(receipt.content.decode())
        self.assertTrue(markup.continue_url)
        listing = self.client.get(markup.continue_url)
        self.assertEqual(listing.status_code, 200, listing.headers)
        plan = PlanTratamientoPaciente.objects.get(texto="PLAN QA CON CONFIRMACION")
        self.assertIn((plan._meta.label_lower, str(plan.pk)), _WorkflowMarkup(listing.content.decode()).records)

    @tag("clinical_render_save")
    def test_controles_de_agenda_reutilizan_paciente_y_cita_en_web_y_app(self):
        from .clinical_workflow import SCOPE_SALT

        modulo, _ = Modulo.objects.get_or_create(codigo="agenda_citas", defaults={"nombre": "Agenda QA"})
        EmpresaModulo.objects.create(empresa=self.empresa, modulo=modulo, activo=True)
        casos = (
            ("camara", "Cámara hiperbárica", "agenda_camara_hiperbarica", "agenda_camara_hiperbarica_guardar", "control_camara", SesionCamaraHiperbarica),
            ("postquirurgicas", "Terapias postquirúrgicas", "agenda_terapias_postquirurgicas", "agenda_terapias_postquirurgicas_guardar", "control_terapia", SesionTerapiaPostQuirurgica),
        )
        for kind, title, route, save_route, selector, model in casos:
            servicio = ServicioClinico.objects.create(empresa=self.empresa, nombre=title, categoria="tratamiento")
            for app in (False, True):
                with self.subTest(kind=kind, app=app):
                    cita = CitaCliente.objects.create(empresa=self.empresa, paciente=self.paciente, servicio_clinico=servicio, titulo=title, fecha_hora=timezone.now(), sesion_servicio=7 if app else 6, fase_servicio=1 if kind == "postquirurgicas" else None)
                    query = {"fecha": timezone.localdate().isoformat(), selector: str(cita.pk)}
                    if app:
                        query["app"] = "1"
                    response = self.client.get(reverse(route, args=[self.empresa.slug]), query)
                    self.assertEqual(response.status_code, 200)
                    configs = _WorkflowMarkup(response.content.decode()).configs
                    config = next(config for config in configs if signing.loads(config["scope"], salt=SCOPE_SALT)["kind"] == kind)
                    scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                    self.assertEqual(scope["cita"], cita.pk)
                    count = Paciente.objects.count()
                    self.assertEqual(self.autosave(config, self.lease(config), {"nota_enfermeria": ["NOTA AGENDA AUTOGUARDADA QA"]}).status_code, 200)
                    self.assertEqual(Paciente.objects.count(), count)
                    self.assertFalse(model.objects.filter(cita=cita).exists())
                    data = {"programa_id": scope["control_context"]["programa_id"], "accion": "borrador", "cirugia": "Cirugía de prueba", "fecha_cirugia": "2026-10-01", "numero_sesion": str(cita.sesion_servicio), "nota_enfermeria": "NOTA AGENDA GUARDADA QA", "_clinical_workflow": self._submission(config, self.lease(config))}
                    if kind == "postquirurgicas":
                        data["fase"] = "1"
                    else:
                        data["programa"] = "20x45"
                    if app:
                        data["app"] = "1"
                    source = reverse(save_route, args=[self.empresa.slug, cita.pk]) + ("?app=1" if app else "")
                    response = self.client.post(source, data)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(resolve(urlsplit(response["Location"]).path).url_name, "clinica_workflow_success")
                    saved = model.objects.get(cita=cita)
                    self.assertEqual(saved.paciente_id, self.paciente.pk)
                    self.assertEqual(saved.nota_enfermeria, "NOTA AGENDA GUARDADA QA")
                    receipt = self.client.get(response["Location"])
                    self.assertEqual(receipt.status_code, 200)
                    markup = _WorkflowMarkup(receipt.content.decode())
                    self.assertTrue(markup.continue_url)
                    listing = self.client.get(markup.continue_url)
                    self.assertEqual(listing.status_code, 200, listing.headers)
                    self.assertIn((saved._meta.label_lower, str(saved.pk)), _WorkflowMarkup(listing.content.decode()).records)

    @tag("clinical_render_save")
    def test_finalizar_control_incompleto_conserva_borrador_y_permite_corregirlo_sin_duplicar(self):
        from .clinical_workflow import SCOPE_SALT
        from .test_mobile_controls import MobileControlsIntegrationTests as FixturesControles

        modulo, _ = Modulo.objects.get_or_create(codigo="agenda_citas", defaults={"nombre": "Agenda QA"})
        EmpresaModulo.objects.create(empresa=self.empresa, modulo=modulo, activo=True)
        casos = (
            ("camara", "camara_hiperbarica", "Cámara hiperbárica", "agenda_camara_hiperbarica", "agenda_camara_hiperbarica_guardar", "control_camara", ProgramaCamaraHiperbarica, SesionCamaraHiperbarica),
            ("postquirurgicas", "terapias_postquirurgicas", "Terapias postquirúrgicas", "agenda_terapias_postquirurgicas", "agenda_terapias_postquirurgicas_guardar", "control_terapia", ProgramaTerapiaPostQuirurgica, SesionTerapiaPostQuirurgica),
        )
        for kind, tipo, title, route, save_route, selector, program_model, session_model in casos:
            servicio = ServicioClinico.objects.create(empresa=self.empresa, nombre=title, categoria="tratamiento")
            for app, existente in ((False, False), (False, True), (True, False), (True, True)):
                with self.subTest(kind=kind, app=app, existente=existente):
                    paciente = Paciente.objects.create(empresa=self.empresa, nombre="Paciente prueba reintento QA", expediente_codigo=f"RETRY-{kind}-{int(app)}-{int(existente)}")
                    cita = CitaCliente.objects.create(empresa=self.empresa, paciente=paciente, servicio_clinico=servicio, titulo=title, fecha_hora=timezone.now(), sesion_servicio=6, fase_servicio=1 if kind == "postquirurgicas" else None)
                    if existente:
                        programa = program_model.objects.create(empresa=self.empresa, paciente=paciente)
                        session_model.objects.create(empresa=self.empresa, paciente=paciente, programa=programa, cita=cita, numero_sesion=6, **({"fase": 1} if kind == "postquirurgicas" else {}))
                    query = {"fecha": timezone.localdate().isoformat(), selector: str(cita.pk)}
                    if app:
                        query["app"] = "1"
                    response = self.client.get(reverse(route, args=[self.empresa.slug]), query)
                    self.assertEqual(response.status_code, 200)
                    config = next(config for config in _WorkflowMarkup(response.content.decode()).configs if signing.loads(config["scope"], salt=SCOPE_SALT)["kind"] == kind)
                    scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                    self.assertEqual(self.autosave(config, self.lease(config, paciente), {"nota_enfermeria": ["BORRADOR PREVIO A FINALIZAR QA"]}, paciente).status_code, 200)
                    data = FixturesControles.datos(self, tipo, numero_sesion="6", numero_sesion_adicional="", fase="1", accion="finalizar", programa_id=scope["control_context"]["programa_id"])
                    data.pop("sesion_id", None)
                    if kind == "camara":
                        data.pop("fase", None)
                    if not app:
                        data.pop("app", None)
                    data["firma_enfermeria"] = ""
                    data["_clinical_workflow"] = self._submission(config, self.lease(config, paciente))
                    source = reverse(save_route, args=[self.empresa.slug, cita.pk]) + ("?app=1" if app else "")
                    response = self.client.post(source, data)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotContains(response, "data-clinical-save-confirmation")
                    saved = session_model.objects.get(cita=cita)
                    self.assertEqual(saved.estado, "borrador")
                    self.assertEqual(saved.nota_enfermeria, data["nota_enfermeria"])
                    config = next(config for config in _WorkflowMarkup(response.content.decode()).configs if signing.loads(config["scope"], salt=SCOPE_SALT)["kind"] == kind)
                    scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                    self.assertEqual(scope["object"], saved.pk)
                    # Se conserva la captura enviada; elegir esa versión vuelve
                    # a guardar su borrador sobre la versión clínica actual.
                    lease = self.lease(config, paciente)
                    self.assertEqual(self.autosave(config, lease, {"nota_enfermeria": [data["nota_enfermeria"]]}, paciente).status_code, 200)
                    data["firma_enfermeria"] = "Firma QA corregida"
                    data["programa_id"] = scope["control_context"]["programa_id"]
                    data["_clinical_workflow"] = self._submission(config, self.lease(config, paciente))
                    response = self.client.post(source, data)
                    self.assertEqual(response.status_code, 302, response.content[:300])
                    self.assertEqual(resolve(urlsplit(response["Location"]).path).url_name, "clinica_workflow_success")
                    saved.refresh_from_db()
                    self.assertEqual(saved.estado, "finalizada")
                    self.assertEqual(saved.firma_enfermeria, "Firma QA corregida")
                    self.assertEqual(session_model.objects.filter(cita=cita).count(), 1)

    @tag("clinical_render_save")
    def test_formulario_invalido_conserva_borrador_y_no_crea_comprobante_de_exito(self):
        from .models import ConfirmacionGuardadoClinico

        config, _form, source = self.config()
        lease = self.lease(config)
        text = "BORRADOR QUE DEBE PERMANECER TRAS VALIDACION QA"
        self.assertEqual(self.autosave(config, lease, {"plan_tratamiento": [text]}).status_code, 200)
        lease = self.lease(config)
        before = (HistoriaClinicaEspecialidad.objects.count(), ConfirmacionGuardadoClinico.objects.count())
        response = self.client.post(source, {**self._valid_note_data(), "fecha_atencion": "fecha-no-valida", "plan_tratamiento": text, "_clinical_workflow": self._submission(config, lease)})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Guardado exitoso")
        self.assertContains(response, text)
        self.assertEqual((HistoriaClinicaEspecialidad.objects.count(), ConfirmacionGuardadoClinico.objects.count()), before)
        self.assertEqual(self.lease(config)["fields"]["plan_tratamiento"], [text])
