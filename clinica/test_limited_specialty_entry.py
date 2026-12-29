"""Captura individual de tres textos sin abrir expedientes médicos anteriores."""

from copy import deepcopy
from datetime import timedelta
from html.parser import HTMLParser
import json
from urllib.parse import urlsplit

from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import resolve, reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from core.user_permissions import catalogo_permisos_empresa
from .models import (
    BorradorFormularioClinico, ConfirmacionGuardadoClinico,
    HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente,
    PreconsultaClinica, ProfesionalSalud,
)


class _CaptureMarkup(HTMLParser):
    """Inspect the actual payload available to the browser, including JS config."""

    def __init__(self, content):
        super().__init__()
        self.configs, self.textareas = [], []
        self.in_config = self.in_script = False
        self.buffer = ""
        self.continue_url = None
        self.feed(content.decode() if isinstance(content, bytes) else content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "textarea":
            self.textareas.append(attrs.get("name"))
        if tag == "span" and "data-clinical-workflow-config" in attrs:
            self.in_config = True
        if tag == "script" and self.in_config:
            self.in_script, self.buffer = True, ""
        if "data-clinical-save-ok" in attrs:
            self.continue_url = attrs.get("href")

    def handle_data(self, data):
        if self.in_script:
            self.buffer += data

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.configs.append(json.loads(self.buffer))
            self.in_script = False
        if tag == "span":
            self.in_config = False


class LimitedSpecialtyEntryTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    TYPES = ("medicina_estetica", "capilar")
    PERMISSIONS = {
        "medicina_estetica": "puede_registrar_medicina_estetica_limitada",
        "capilar": "puede_registrar_capilar_limitado",
    }
    FIELDS = ("historia_enfermedad_actual", "diagnostico", "plan_tratamiento")
    URL_NAME = "clinica_captura_especialidad"

    @classmethod
    def setUpTestData(cls):
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica captura QA"})
        cls.role = RolSistema.objects.create(
            nombre="Enfermería compartida captura QA", codigo="captura-enfermeria-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_pacientes=True, puede_ver_enfermeria=True,
            puede_escribir_enfermeria=True, puede_ver_planes_tratamiento=True,
        )
        cls.doctor = Usuario.objects.create_user(username="captura-medico-qa", first_name="Doctora", last_name="QA", es_administrador_empresa=True)
        cls.nurse = Usuario.objects.create_user(username="captura-joselyn-qa", first_name="Joselyn", last_name="Cruz QA", rol_sistema=cls.role)
        cls.other = Usuario.objects.create_user(username="captura-otra-enfermera-qa", rol_sistema=cls.role)
        cls.companies, cls.patients, cls.professionals = {}, {}, {}
        for number, slug in enumerate(cls.SLUGS, 1):
            company = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"CAPTURA-QA-{number}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            cls.companies[slug] = company
            patient = Paciente.objects.create(
                empresa=company, nombre=f"Paciente sintético captura {number}", sexo="femenino",
                foto_perfil=f"clinica/pacientes/perfil/captura-qa-{number}.jpg",
                identidad=f"080119995520{number}", telefono=f"5049999520{number}", whatsapp=f"5047777520{number}",
                correo=f"privado-captura-{number}@example.test", direccion=f"DIRECCION PRIVADA CAPTURA {number}",
                expediente_codigo=f"EXPEDIENTE-PRIVADO-CAPTURA-{number}",
                alergias=f"ALERGIA-PRIVADA-CAPTURA-{number}",
            )
            cls.patients[slug] = patient
            cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, usuario=cls.nurse, nombre=f"Licenciada genérica {number}", activo=True)
            for actor in (cls.nurse, cls.other, cls.doctor):
                actor.empresas_acceso.add(company)
            values = {field: bool(getattr(cls.role, field)) for _, group in catalogo_permisos_empresa(company) for field, _ in group}
            values.update({field: True for field in cls.PERMISSIONS.values()})
            UsuarioEmpresaPermiso.objects.create(usuario=cls.nurse, empresa=company, rol_sistema=cls.role, permisos_personalizados=values)
            UsuarioEmpresaPermiso.objects.create(usuario=cls.other, empresa=company, rol_sistema=cls.role)
            for tipo in cls.TYPES:
                HistoriaClinicaEspecialidad.objects.create(
                    empresa=company, paciente=patient, tipo=tipo, estado="finalizada", creado_por=cls.doctor,
                    historia_enfermedad_actual=f"HEA ANTERIOR PRIVADA {slug} {tipo}",
                    diagnostico=f"DIAGNOSTICO ANTERIOR PRIVADO {slug} {tipo}",
                    plan_tratamiento=f"PLAN ANTERIOR PRIVADO {slug} {tipo}",
                    notas_privadas_doctor=f"NOTA DOCTORA RESERVADA {slug} {tipo}",
                    datos_especialidad={"respuesta_paciente": f"RESPUESTA PRIVADA {slug} {tipo}"},
                )
            PreconsultaClinica.objects.create(
                empresa=company, paciente=patient, token_hash=f"captura-publica-qa-{number}",
                fecha_expiracion=timezone.now() + timedelta(days=1), estado="completada",
                motivo_consulta=f"MOTIVO PUBLICO PRIVADO {slug}", datos_generales={"privado": f"DATOS PACIENTE PRIVADOS {slug}"},
            )
        cls.company = cls.companies[cls.SLUGS[0]]
        cls.patient = cls.patients[cls.SLUGS[0]]
        for actor in (cls.nurse, cls.other):
            actor.empresa = cls.company
            actor.save(update_fields=["empresa"])

    def setUp(self):
        self.client.force_login(self.nurse)

    def url(self, patient=None, tipo="capilar", *, app=False, company=None):
        patient = patient or self.patient
        company = company or patient.empresa
        return reverse(self.URL_NAME, args=[company.slug, patient.pk, tipo]) + ("?app=1" if app else "")

    def config(self, patient=None, tipo="capilar", *, app=False, client=None):
        response = (client or self.client).get(self.url(patient, tipo, app=app))
        self.assertEqual(response.status_code, 200, response.content[:300])
        parsed = _CaptureMarkup(response.content)
        self.assertEqual(len(parsed.configs), 1)
        return response, parsed.configs[0]

    def data(self, config, *, app=False, marker="NUEVO QA", estado="borrador"):
        result = {field: f"{field}: {marker}" for field in self.FIELDS}
        result.update(estado=estado, _clinical_workflow=json.dumps(config["initial_metadata"]))
        if app:
            result["app"] = "1"
        return result

    def set_flag(self, enabled, *, tipo=None, actor=None, company=None, **extra):
        assignment = UsuarioEmpresaPermiso.objects.get(usuario=actor or self.nurse, empresa=company or self.company)
        values = assignment.permisos_personalizados
        if values is None:
            values = {field: bool(getattr(assignment.rol_sistema, field)) for _, group in catalogo_permisos_empresa(assignment.empresa) for field, _ in group}
        updated = {self.PERMISSIONS[tipo]: enabled} if tipo else {field: enabled for field in self.PERMISSIONS.values()}
        values = {**values, **updated, **extra}
        assignment.permisos_personalizados = values
        assignment.save(update_fields=["permisos_personalizados"])

    def assert_private_absent(self, response, patient=None, *, status=200):
        patient = patient or self.patient
        for value in (
            patient.identidad, patient.telefono, patient.whatsapp, patient.correo, patient.direccion,
            patient.expediente_codigo, patient.alergias,
            "HEA ANTERIOR PRIVADA", "DIAGNOSTICO ANTERIOR PRIVADO", "PLAN ANTERIOR PRIVADO",
            "NOTA DOCTORA RESERVADA", "RESPUESTA PRIVADA", "MOTIVO PUBLICO PRIVADO", "DATOS PACIENTE PRIVADOS",
        ):
            self.assertNotContains(response, value, status_code=status)

    def assert_denied(self, response, *, not_found=False, method=False):
        statuses = {302, 403} | ({404} if not_found else set()) | ({405} if method else set())
        self.assertIn(response.status_code, statuses)
        if response.status_code == 302:
            target = urlsplit(response["Location"])
            allowed = {
                reverse(route, args=[slug]) for slug in self.SLUGS
                for route in ("dashboard", "empresa_login")
            }
            self.assertEqual((target.scheme, target.netloc, target.query, target.fragment), ("", "", "", ""))
            self.assertIn(target.path, allowed)
        self.assert_private_absent(response, status=response.status_code)

    def draft(self, config, fields, *, client=None, metadata=None):
        metadata = metadata or config["initial_metadata"]
        return (client or self.client).post(config["endpoint"], json.dumps({
            "scope": config["scope"], "lease": metadata["lease"], "revision": metadata["revision"], "fields": fields,
        }), content_type="application/json")

    def test_default_false_and_catalogue_exposes_explicit_clinic_only_permission(self):
        from core.clinical_permissions import PERMISOS_ERP
        self.role.refresh_from_db()
        for permission in self.PERMISSIONS.values():
            self.assertFalse(getattr(self.role, permission))
        for company in self.companies.values():
            for permission in self.PERMISSIONS.values():
                self.assertIn(permission, {field for _, group in catalogo_permisos_empresa(company) for field, _ in group})
        for permission in self.PERMISSIONS.values():
            self.assertNotIn(permission, {field for _, group in PERMISOS_ERP for field, _ in group})

    def test_individual_navigation_does_not_change_the_shared_nursing_role(self):
        stored = list(RolSistema.objects.filter(pk=self.role.pk).values())
        nursing_navigation = {}
        for actor, expected in ((self.nurse, True), (self.other, False)):
            self.client.force_login(actor)
            for patient in self.patients.values():
                for app in (False, True):
                    with self.subTest(actor=actor.username, company=patient.empresa.slug, app=app):
                        portal = reverse("clinica_paciente_expediente", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if app else "")
                        page = self.client.get(portal)
                        self.assertEqual(page.status_code, 200)
                        actions = page.context["acciones_especialidades"]
                        self.assertEqual({action["tipo"] for action in actions}, set(self.TYPES) if expected else set())
                        self.assertEqual({action["titulo"] for action in actions}, {"Medicina Estética", "Capilar"} if expected else set())
                        if expected:
                            self.assertContains(page, 'id="especialidades-captura-titulo"')
                            nursing_navigation[patient.empresa.slug, app] = page.context["acciones_expediente"]
                        else:
                            self.assertNotContains(page, 'id="especialidades-captura-titulo"')
                            self.assertEqual(page.context["acciones_expediente"], nursing_navigation[patient.empresa.slug, app])
                        for tipo in self.TYPES:
                            link = f'href="{self.url(patient, tipo, app=app)}"'
                            (self.assertContains if expected else self.assertNotContains)(page, link)
                        self.assert_private_absent(page, patient)
        self.assertEqual(list(RolSistema.objects.filter(pk=self.role.pk).values()), stored)

    def test_each_specialty_permission_controls_only_its_own_link_route_and_draft(self):
        for patient in self.patients.values():
            configs = {tipo: self.config(patient, tipo)[1] for tipo in self.TYPES}
            for allowed in self.TYPES:
                self.set_flag(False, company=patient.empresa)
                self.set_flag(True, company=patient.empresa, tipo=allowed)
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, allowed=allowed, app=app):
                        portal = reverse("clinica_paciente_expediente", args=[patient.empresa.slug, patient.pk]) + ("?app=1" if app else "")
                        page = self.client.get(portal)
                        self.assertEqual(page.status_code, 200)
                        self.assertEqual([action["tipo"] for action in page.context["acciones_especialidades"]], [allowed])
                        for tipo in self.TYPES:
                            link = f'href="{self.url(patient, tipo, app=app)}"'
                            if tipo == allowed:
                                self.assertContains(page, link)
                                self.assertEqual(self.client.get(self.url(patient, tipo, app=app)).status_code, 200)
                                self.assertEqual(self.client.get(configs[tipo]["endpoint"], {"scope": configs[tipo]["scope"]}).status_code, 200)
                            else:
                                self.assertNotContains(page, link)
                                self.assert_denied(self.client.get(self.url(patient, tipo, app=app)))
                                self.assertEqual(self.client.get(configs[tipo]["endpoint"], {"scope": configs[tipo]["scope"]}).status_code, 403)
                        self.assert_private_absent(page, patient)
            self.set_flag(True, company=patient.empresa)

    def test_web_app_capture_is_empty_three_fields_with_no_old_data_in_html_or_js(self):
        from .clinical_workflow import SCOPE_SALT
        for patient in self.patients.values():
            for tipo in self.TYPES:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        page, config = self.config(patient, tipo, app=app)
                        self.assertEqual(set(_CaptureMarkup(page.content).textareas), set(self.FIELDS))
                        self.assertEqual(len(_CaptureMarkup(page.content).textareas), 3)
                        self.assertEqual(set(config["allowed_fields"]), set(self.FIELDS))
                        self.assertEqual(config["initial_fields"], {field: [""] for field in self.FIELDS})
                        self.assertFalse(config["bootstrap"]["restored"])
                        scope = signing.loads(config["scope"], salt=SCOPE_SALT)
                        self.assertEqual(scope["kind"], "especialidad_captura")
                        self.assertEqual(scope["tipo"], tipo)
                        self.assertEqual(scope["user"], str(self.nurse.pk))
                        self.assertEqual(scope["company"], patient.empresa_id)
                        self.assertIsNone(scope["object"])
                        self.assertEqual({spec["canonical"] for spec in scope["fields"].values()}, set(self.FIELDS))
                        self.assertContains(page, patient.nombre)
                        self.assertContains(page, self.nurse.get_full_name())
                        self.assertNotContains(page, 'name="profesional"')
                        self.assertNotContains(page, 'name="fecha_atencion"')
                        self.assert_private_absent(page, patient)
                        self.assertIn("no-store", page["Cache-Control"])

    def test_capture_does_not_query_prior_clinical_notes_preconsultas_or_plans(self):
        with CaptureQueriesContext(connection) as queries:
            self.config()
        for query in queries.captured_queries:
            sql = query["sql"].lower()
            for table in ("clinica_historiaclinicaespecialidad", "clinica_preconsultaclinica", "clinica_plantratamientopaciente"):
                self.assertNotIn(table, sql)

    def test_other_nurse_and_read_only_profile_cannot_get_post_or_probe_patient(self):
        _page, config = self.config()
        originals = list(HistoriaClinicaEspecialidad.objects.order_by("pk").values())
        self.client.force_login(self.other)
        for app in (False, True):
            for patient_id in (self.patient.pk, 999999999):
                path = reverse(self.URL_NAME, args=[self.company.slug, patient_id, "capilar"]) + ("?app=1" if app else "")
                for method in ("get", "head", "post"):
                    with self.subTest(app=app, patient_id=patient_id, method=method):
                        response = getattr(self.client, method)(path, self.data(config, app=app) if method == "post" else {})
                        self.assert_denied(response)
        direct = RequestFactory().get(self.url())
        direct.user, direct.resolver_match = self.other, resolve(self.url())
        with self.assertRaises(PermissionDenied):
            direct.resolver_match.func(direct, **direct.resolver_match.kwargs)
        self.client.force_login(self.nurse)
        self.set_flag(True, solo_lectura_clinica=True)
        self.assert_denied(self.client.get(self.url()))
        self.assert_denied(self.client.post(self.url(), self.data(config)))
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()), originals)
        self.assertFalse(ConfirmacionGuardadoClinico.objects.exists())
        self.assertFalse(BorradorFormularioClinico.objects.exists())

    def test_company_grants_and_patient_boundaries_are_independent(self):
        other_company = self.companies[self.SLUGS[1]]
        self.set_flag(False, company=other_company)
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assert_denied(self.client.get(self.url(self.patients[other_company.slug])))
        foreign = self.patients[self.SLUGS[2]]
        cross = self.url(foreign, company=self.company)
        self.assertEqual(self.client.get(cross).status_code, 404)

    def test_unknown_types_queries_and_unsupported_methods_never_open_full_forms(self):
        for tipo in ("evaluacion_integral", "tricopigmentacion", "cirugia_plastica", "enfermeria", "terapias", "camara_hiperbarica", "terapias_postquirurgicas", "desconocido"):
            self.assert_denied(self.client.get(self.url(tipo=tipo)), not_found=True)
        for suffix in ("?app=0", "?app=1&app=1", "?historia_id=1", "?seccion=especialidad", "?tipo=capilar"):
            self.assert_denied(self.client.get(self.url() + suffix))
        for method in ("put", "patch", "delete", "options"):
            self.assert_denied(getattr(self.client, method)(self.url()), method=True)

    def test_original_clinical_read_create_and_edit_routes_remain_forbidden(self):
        for patient in self.patients.values():
            for app in (False, True):
                suffix = "?app=1" if app else ""
                for route in ("clinica_paciente_detalle", "clinica_historias_especialidad", "clinica_historial_clinico_consolidado"):
                    with self.subTest(company=patient.empresa.slug, app=app, route=route):
                        page = self.client.get(reverse(route, args=[patient.empresa.slug, patient.pk]) + suffix)
                        self.assert_denied(page)
                        self.assert_private_absent(page, patient, status=page.status_code)
                for tipo in self.TYPES:
                    old = HistoriaClinicaEspecialidad.objects.get(paciente=patient, tipo=tipo)
                    create = reverse("clinica_crear_historia_especialidad", args=[patient.empresa.slug, patient.pk, tipo]) + suffix
                    edit = reverse("clinica_editar_historia_especialidad", args=[patient.empresa.slug, patient.pk, old.pk]) + suffix
                    self.assert_denied(self.client.get(create))
                    self.assert_denied(self.client.get(edit))

    def test_append_only_three_fields_for_each_type_in_four_clinics_preserves_old_notes(self):
        originals = list(HistoriaClinicaEspecialidad.objects.order_by("pk").values())
        original_ids = [row["id"] for row in originals]
        patient_snapshot = list(Paciente.objects.order_by("pk").values())
        for number, patient in enumerate(self.patients.values()):
            for index, tipo in enumerate(self.TYPES):
                app = bool((number + index) % 2)
                state = "finalizada" if app else "borrador"
                with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                    _page, config = self.config(patient, tipo, app=app)
                    marker = f"{patient.empresa.slug} {tipo}"
                    payload = self.data(config, app=app, marker=marker, estado=state)
                    before = timezone.now()
                    saved = self.client.post(self.url(patient, tipo, app=app), payload)
                    self.assertEqual(saved.status_code, 302, saved.content[:300])
                    self.assertEqual(resolve(urlsplit(saved["Location"]).path).url_name, "clinica_workflow_success")
                    created = HistoriaClinicaEspecialidad.objects.filter(paciente=patient, tipo=tipo).latest("pk")
                    self.assertNotIn(created.pk, original_ids)
                    self.assertEqual(created.empresa_id, patient.empresa_id)
                    self.assertEqual(created.creado_por_id, self.nurse.pk)
                    self.assertEqual(created.actualizado_por_id, self.nurse.pk)
                    self.assertEqual(created.profesional_id, self.professionals[patient.empresa.slug].pk)
                    self.assertTrue(before <= created.fecha_atencion <= timezone.now())
                    self.assertEqual(created.estado, state)
                    for field in self.FIELDS:
                        self.assertEqual(getattr(created, field), payload[field])
                    for field in ("motivo_consulta", "antecedentes", "signos_vitales", "examen_fisico", "evaluacion_clinica", "analisis_clinico", "procedimiento", "conducta", "indicaciones", "observaciones", "notas_privadas_doctor"):
                        self.assertEqual(getattr(created, field), "")
                    self.assertEqual(created.datos_especialidad, {"_plan_compartido": True})
                    success = self.client.get(saved["Location"])
                    self.assertContains(success, "Guardado exitoso")
                    self.assert_private_absent(success, patient)
                    for field in self.FIELDS:
                        self.assertNotContains(success, payload[field])
                    continued = _CaptureMarkup(success.content).continue_url
                    self.assertTrue(continued)
                    self.assertEqual(resolve(urlsplit(continued).path).url_name, "clinica_paciente_expediente")
                    self.assertEqual(urlsplit(continued).query, "app=1" if app else "")
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.filter(pk__in=original_ids).order_by("pk").values()), originals)
        self.assertEqual(list(Paciente.objects.order_by("pk").values()), patient_snapshot)
        self.assertFalse(PlanTratamientoPaciente.objects.exists())

    def test_forged_entities_private_fields_and_files_fail_without_any_record(self):
        _page, config = self.config()
        payload = self.data(config)
        original = list(HistoriaClinicaEspecialidad.objects.order_by("pk").values())
        for name in ("id", "pk", "historia_id", "registro_id", "empresa", "empresa_id", "paciente", "paciente_id", "usuario", "usuario_id", "creado_por", "actualizado_por", "profesional", "profesional_id", "fecha_atencion", "notas_privadas_doctor", "antecedentes", "datos_especialidad", "accion", "tipo"):
            with self.subTest(field=name):
                denied = self.client.post(self.url(), {**payload, name: str(self.doctor.pk)})
                self.assertEqual(denied.status_code, 403)
        denied = self.client.post(self.url(), {**payload, "archivo": SimpleUploadedFile("capture.txt", b"Not a clinical upload")})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()), original)
        self.assertFalse(ConfirmacionGuardadoClinico.objects.exists())

    def test_duplicate_controls_missing_metadata_invalid_state_and_json_are_denied(self):
        _page, config = self.config()
        payload = self.data(config)
        for field in (*self.FIELDS, "estado", "_clinical_workflow"):
            with self.subTest(duplicate=field):
                duplicate = {**payload, field: [payload[field], payload[field]]}
                self.assertEqual(self.client.post(self.url(), duplicate).status_code, 403)
        for malformed in ({field: value for field, value in payload.items() if field != "_clinical_workflow"}, {**payload, "_clinical_workflow": "{}"}, {**payload, "estado": "completada"}, {**payload, "app": "0"}):
            self.assertEqual(self.client.post(self.url(), malformed).status_code, 403)
        self.assertEqual(self.client.post(self.url(), json.dumps(payload), content_type="application/json").status_code, 403)
        self.assertFalse(ConfirmacionGuardadoClinico.objects.exists())

    def test_empty_form_keeps_validation_errors_and_never_confirms_a_save(self):
        for app in (False, True):
            _page, config = self.config(app=app)
            payload = self.data(config, app=app)
            payload.update({field: " \n " for field in self.FIELDS})
            response = self.client.post(self.url(app=app), payload)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
            self.assertFalse(ConfirmacionGuardadoClinico.objects.exists())

    def test_own_three_field_autosave_recovers_in_web_and_app_without_clinical_save(self):
        original = list(HistoriaClinicaEspecialidad.objects.order_by("pk").values())
        _page, config = self.config()
        fields = {field: [f"BORRADOR PROPIO {field}"] for field in self.FIELDS}
        response = self.draft(config, fields)
        self.assertEqual(response.status_code, 200, response.content[:300])
        for app in (False, True):
            page, reopened = self.config(app=app)
            self.assertTrue(reopened["bootstrap"]["restored"])
            self.assertEqual(reopened["bootstrap"]["fields"], fields)
            self.assert_private_absent(page)
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()), original)
        self.assertFalse(ConfirmacionGuardadoClinico.objects.exists())
        self.set_flag(True, actor=self.other)
        other_client = Client()
        other_client.force_login(self.other)
        for response in (
            other_client.get(config["endpoint"], {"scope": config["scope"]}),
            self.draft(config, fields, client=other_client),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertNotContains(response, "BORRADOR PROPIO", status_code=403)
        _other_page, other_config = self.config(client=other_client)
        self.assertFalse(other_config["bootstrap"]["restored"])

    def test_autosave_does_not_accept_private_fields_or_contracts_with_existing_object(self):
        from .clinical_workflow import SCOPE_SALT
        _page, config = self.config()
        before = list(BorradorFormularioClinico.objects.values())
        denied = self.draft(config, {"notas_privadas_doctor": ["FORGED PRIVATE FIELD"]})
        self.assertEqual(denied.status_code, 403)
        base = signing.loads(config["scope"], salt=SCOPE_SALT)
        old = HistoriaClinicaEspecialidad.objects.filter(paciente=self.patient, tipo="capilar").get()
        altered = (
            {**base, "object": old.pk},
            {**base, "route": "clinica_crear_historia_especialidad"},
            {**base, "path": reverse("clinica_crear_historia_especialidad", args=[self.company.slug, self.patient.pk, "capilar"])},
            {**base, "fields": {**base["fields"], "notas_privadas_doctor": {"canonical": "notas_privadas_doctor", "multiple": False}}},
            {**base, "tipo": "enfermeria"},
            {**base, "bindings": {"historia_id": str(old.pk)}},
        )
        for scope in altered:
            token = signing.dumps(scope, salt=SCOPE_SALT, compress=True)
            self.assertEqual(self.client.get(config["endpoint"], {"scope": token}).status_code, 403)
        self.assertEqual(list(BorradorFormularioClinico.objects.values()), before)

    def test_old_full_specialty_draft_is_separate_and_becomes_inaccessible(self):
        from .clinical_workflow import SCOPE_SALT, build_workflow_config
        from .forms import HistoriaClinicaEspecialidadForm

        Usuario.objects.filter(pk=self.nurse.pk).update(es_administrador_empresa=True)
        self.nurse.refresh_from_db()
        self.client.force_login(self.nurse)
        url = reverse("clinica_crear_historia_especialidad", args=[self.company.slug, self.patient.pk, "capilar"])
        request = RequestFactory().get(url)
        request.user, request.resolver_match = self.nurse, resolve(url)
        form = HistoriaClinicaEspecialidadForm(empresa=self.company, usuario=self.nurse, paciente=self.patient, tipo="capilar")
        config = build_workflow_config(request, form, self.company, self.patient, "especialidad", tipo="capilar")
        self.assertIsNotNone(config)
        response = self.draft(config, {"historia_enfermedad_actual": ["BORRADOR MEDICO ANTERIOR NO AUTORIZADO"]})
        self.assertEqual(response.status_code, 200, response.content[:300])
        prior = BorradorFormularioClinico.objects.get(usuario=self.nurse)
        snapshot = deepcopy(prior.contenido)

        Usuario.objects.filter(pk=self.nurse.pk).update(es_administrador_empresa=False)
        self.nurse.refresh_from_db()
        self.client.force_login(self.nurse)
        page, limited = self.config()
        self.assertFalse(limited["bootstrap"]["restored"])
        self.assertNotEqual(signing.loads(config["scope"], salt=SCOPE_SALT)["key"], signing.loads(limited["scope"], salt=SCOPE_SALT)["key"])
        self.assertNotContains(page, "BORRADOR MEDICO ANTERIOR NO AUTORIZADO")
        self.assertEqual(self.client.get(config["endpoint"], {"scope": config["scope"]}).status_code, 403)
        self.assertEqual(self.draft(config, {"historia_enfermedad_actual": ["Intento"]}).status_code, 403)
        prior.refresh_from_db()
        self.assertEqual(prior.contenido, snapshot)

    def test_double_submit_has_one_record_and_late_autosave_cannot_resurrect_it(self):
        _page, config = self.config()
        payload = self.data(config)
        before = HistoriaClinicaEspecialidad.objects.count()
        first = self.client.post(self.url(), payload)
        second = self.client.post(self.url(), payload)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first["Location"], second["Location"])
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), before + 1)
        self.assertEqual(ConfirmacionGuardadoClinico.objects.count(), 1)
        pending = BorradorFormularioClinico.objects.get(usuario=self.nurse)
        self.assertTrue(pending.consumido)
        self.assertEqual(pending.contenido, {})
        self.assertEqual(self.draft(config, {self.FIELDS[0]: ["Late text"]}).status_code, 410)
        page, reopened = self.config()
        self.assertFalse(reopened["bootstrap"]["restored"])
        for field in self.FIELDS:
            self.assertNotContains(page, payload[field])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(first["Location"]).status_code, 404)

    def test_revocation_closes_capture_draft_and_existing_receipt(self):
        _page, config = self.config()
        saved = self.client.post(self.url(), self.data(config))
        self.assertEqual(saved.status_code, 302)
        note_snapshot = list(HistoriaClinicaEspecialidad.objects.order_by("pk").values())
        _pending_page, pending_config = self.config(tipo="medicina_estetica")
        self.assertEqual(self.draft(pending_config, {self.FIELDS[0]: ["BORRADOR PROPIO REVOCADO"]}).status_code, 200)
        pending_snapshot = list(BorradorFormularioClinico.objects.order_by("pk").values())
        self.set_flag(False)
        for response in (
            self.client.get(self.url()),
            self.client.post(self.url(), self.data(config)),
            self.client.get(saved["Location"]),
            self.client.get(pending_config["endpoint"], {"scope": pending_config["scope"]}),
            self.draft(pending_config, {self.FIELDS[0]: ["Unauthorized update"]}),
        ):
            self.assert_denied(response)
            self.assertNotContains(response, "BORRADOR PROPIO REVOCADO", status_code=response.status_code)
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()), note_snapshot)
        self.assertEqual(list(BorradorFormularioClinico.objects.order_by("pk").values()), pending_snapshot)
