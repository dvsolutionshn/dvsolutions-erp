"""Respuestas reutilizables y atenciones independientes por especialidad."""

from copy import deepcopy
from datetime import timedelta
import json

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario

from .forms import HistoriaClinicaEspecialidadForm
from .models import BorradorFormularioClinico, HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud


class OrdenSeguimientoMovilTests(SimpleTestCase):
    def test_capilar_muestra_clasificacion_y_los_tres_textos_juntos(self):
        from .mobile_histories import _secciones_historia_app

        form = HistoriaClinicaEspecialidadForm(tipo="capilar", paciente=Paciente(sexo="femenino"))
        fields = [field.name for section in _secciones_historia_app(form) for field in section["campos"]]
        self.assertLess(fields.index("alopecia_grado"), fields.index("historia_enfermedad_actual"))
        self.assertEqual(fields.index("diagnostico"), fields.index("historia_enfermedad_actual") + 1)
        self.assertEqual(fields.index("plan_tratamiento"), fields.index("diagnostico") + 1)

    def test_enfermeria_conserva_sus_secciones_originales(self):
        from .mobile_histories import _secciones_historia_app

        form = HistoriaClinicaEspecialidadForm(tipo="enfermeria", paciente=Paciente(sexo="femenino"))
        sections = [(section["key"], [field.name for field in section["campos"]]) for section in _secciones_historia_app(form)]
        self.assertEqual(sections, [("registro", ["fecha_atencion"]), ("contenido", ["observaciones"]), ("estado", ["estado"])])


class SeguimientoEspecialidadTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        cls.autora = Usuario.objects.create_user(username="seguimiento-autora-qa", es_administrador_empresa=True)
        cls.editora = Usuario.objects.create_user(username="seguimiento-editora-qa", es_administrador_empresa=True)
        cls.pacientes = []
        for index, slug in enumerate(cls.SLUGS, 1):
            empresa = Empresa.objects.create(nombre=slug, slug=slug, rtn=f"SEGUIMIENTO-{index}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            for user in (cls.autora, cls.editora):
                user.empresas_acceso.add(empresa)
                ProfesionalSalud.objects.create(empresa=empresa, usuario=user, nombre=user.username)
            cls.pacientes.append(Paciente.objects.create(empresa=empresa, nombre=f"Paciente seguimiento QA {index}", expediente_codigo=f"SEG-{index}", sexo="femenino"))
        cls.paciente = cls.pacientes[0]
        cls.empresa = cls.paciente.empresa

    def setUp(self):
        self.client.force_login(self.autora)

    def url(self, paciente=None, tipo="medicina_estetica", *, app=False, historia=None):
        paciente = paciente or self.paciente
        route = "clinica_editar_historia_especialidad" if historia else "clinica_crear_historia_especialidad"
        return reverse(route, args=[paciente.empresa.slug, paciente.pk, historia.pk if historia else tipo]) + ("?app=1" if app else "")

    def payload(self, **extra):
        return {"fecha_atencion": "2026-12-10T10:30", "estado": "borrador", "historia_enfermedad_actual": "Historia actual de esta atención QA", "plan_tratamiento": "Diagnóstico y plan de esta atención QA", **extra}

    def legacy(self, paciente=None, **extra):
        paciente = paciente or self.paciente
        return HistoriaClinicaEspecialidad.objects.create(
            empresa=paciente.empresa, paciente=paciente, tipo=extra.pop("tipo", "medicina_estetica"),
            creado_por=self.autora, actualizado_por=self.autora,
            fecha_atencion=timezone.now() - timedelta(days=10),
            plan_tratamiento=extra.pop("plan_tratamiento", "Texto combinado histórico QA"),
            datos_especialidad=extra.pop("datos_especialidad", {"estetica_motivo": ["arrugas"], "estetica_tratamientos_previos": ["botox"], "estetica_motivo_otros": "Detalle original QA", "opcion_retirada_qa": ["conservar"]}),
            **extra,
        )

    def current_form(self, paciente=None, **kwargs):
        paciente = paciente or self.paciente
        return HistoriaClinicaEspecialidadForm(empresa=paciente.empresa, usuario=self.autora, paciente=paciente, tipo="medicina_estetica", **kwargs)

    def create_only_role(self):
        return RolSistema.objects.create(
            nombre="Solo crear seguimiento QA", codigo="seguimiento-create-only-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_clinica=True, puede_ver_pacientes=True, puede_crear_medicina_estetica=True,
        )

    def workflow_config(self):
        from .clinical_workflow import build_workflow_config

        form = self.current_form()
        request = RequestFactory().get(self.url())
        request.user, request.resolver_match = self.autora, resolve(self.url())
        config = build_workflow_config(request, form, self.empresa, self.paciente, "especialidad", tipo="medicina_estetica")
        self.assertIsNotNone(config)
        return config, form

    def save_draft(self, config, fields):
        endpoint = reverse("clinica_workflow_draft", args=[self.empresa.slug, self.paciente.pk])
        lease = self.client.get(endpoint, {"scope": config["scope"]}).json()
        response = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        return endpoint

    def test_campos_nuevos_separan_historia_diagnostico_y_plan_sin_cambiar_enfermeria(self):
        for paciente in self.pacientes:
            for tipo in ("capilar", "medicina_estetica", "cirugia_plastica"):
                with self.subTest(empresa=paciente.empresa.slug, tipo=tipo):
                    form = HistoriaClinicaEspecialidadForm(empresa=paciente.empresa, usuario=self.autora, paciente=paciente, tipo=tipo)
                    self.assertIn("historia_enfermedad_actual", form.fields)
                    self.assertIn("plan_tratamiento", form.fields)
                    self.assertEqual(form.fields["plan_tratamiento"].label, "Plan y tratamiento")
                    self.assertIn("diagnostico", form.fields)
                    self.assertEqual(form.fields["diagnostico"].label, "Diagnóstico")
                    self.assertFalse(form.fields["diagnostico"].required)
            nursing = HistoriaClinicaEspecialidadForm(empresa=paciente.empresa, usuario=self.autora, paciente=paciente, tipo="enfermeria")
            self.assertEqual(set(nursing.fields), {"fecha_atencion", "observaciones", "estado"})
            self.assertFalse(nursing.campos_estructurados)

    def test_primera_respuesta_queda_guardada_y_siguiente_atencion_no_copia_la_narracion(self):
        for paciente in self.pacientes:
            with self.subTest(empresa=paciente.empresa.slug):
                response = self.client.post(self.url(paciente), self.payload(estetica_motivo=["arrugas"], estetica_tratamientos_previos=["botox"]))
                self.assertEqual(response.status_code, 302)
                original = HistoriaClinicaEspecialidad.objects.get(paciente=paciente)
                self.assertEqual(original.historia_enfermedad_actual, "Historia actual de esta atención QA")
                self.assertEqual(original.plan_tratamiento, "Diagnóstico y plan de esta atención QA")
                self.assertIn("_respuestas_base", original.datos_especialidad)
                self.assertEqual(original.datos_especialidad["_respuestas_base"]["usuario_id"], self.autora.pk)
                self.assertTrue(original.datos_especialidad["_respuestas_base"]["fecha"])
                for app in (False, True):
                    page = self.client.get(self.url(paciente, app=app))
                    self.assertEqual(page.status_code, 200)
                    form = page.context["form"]
                    self.assertTrue(form.respuestas_base_guardadas)
                    self.assertEqual(form["estetica_motivo"].value(), ["arrugas"])
                    self.assertFalse(form["historia_enfermedad_actual"].value())
                    self.assertFalse(form["plan_tratamiento"].value())

    def test_seguimiento_web_y_app_hereda_respuestas_aunque_no_vengan_en_la_peticion(self):
        for paciente in self.pacientes:
            original = self.legacy(paciente)
            snapshot = deepcopy(original.datos_especialidad)
            for app in (False, True):
                with self.subTest(empresa=paciente.empresa.slug, app=app):
                    response = self.client.post(self.url(paciente, app=app), self.payload())
                    self.assertEqual(response.status_code, 302)
                    nueva = HistoriaClinicaEspecialidad.objects.filter(paciente=paciente).latest("pk")
                    for key, value in snapshot.items():
                        self.assertEqual(nueva.datos_especialidad[key], value)
                    original.refresh_from_db()
                    self.assertEqual(original.datos_especialidad, snapshot)

    def test_manipular_checkboxes_sin_activar_edicion_no_cambia_las_respuestas_guardadas(self):
        original = self.legacy()
        response = self.client.post(self.url(), self.payload(estetica_motivo=["valor_inventado"], estetica_tratamientos_previos=["acido_hialuronico"], estetica_motivo_otros="Borrado malicioso QA"))
        self.assertEqual(response.status_code, 302)
        nueva = HistoriaClinicaEspecialidad.objects.latest("pk")
        self.assertEqual(nueva.datos_especialidad["estetica_motivo"], original.datos_especialidad["estetica_motivo"])
        self.assertEqual(nueva.datos_especialidad["estetica_motivo_otros"], "Detalle original QA")

    def test_edicion_explicita_actualiza_la_base_sin_reescribir_atenciones_anteriores(self):
        original = self.legacy()
        snapshot = deepcopy(original.datos_especialidad)
        self.client.force_login(self.editora)
        page = self.client.get(self.url())
        form = page.context["form"]
        version = form["version_respuestas_base"].value()
        response = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=version, estetica_motivo=["manchas_faciales"], estetica_tratamientos_previos=["hydrafacial"]))
        self.assertEqual(response.status_code, 302)
        nueva = HistoriaClinicaEspecialidad.objects.latest("pk")
        self.assertEqual(nueva.datos_especialidad["estetica_motivo"], ["manchas_faciales"])
        self.assertEqual(nueva.datos_especialidad["estetica_tratamientos_previos"], ["hydrafacial"])
        self.assertEqual(nueva.datos_especialidad["opcion_retirada_qa"], ["conservar"])
        self.assertNotEqual(nueva.datos_especialidad.get("_respuestas_base"), original.datos_especialidad.get("_respuestas_base"))
        self.assertEqual(nueva.datos_especialidad["_respuestas_base"]["usuario_id"], self.editora.pk)
        self.assertEqual(nueva.creado_por, self.editora)
        original.refresh_from_db()
        self.assertEqual(original.datos_especialidad, snapshot)
        self.assertEqual(original.creado_por, self.autora)
        self.assertEqual(self.client.get(self.url()).context["form"]["estetica_motivo"].value(), ["manchas_faciales"])

    def test_edicion_de_respuestas_exige_permiso_aunque_se_manipule_el_post(self):
        original = self.legacy()
        unbound = self.current_form(puede_editar_respuestas_base=False)
        data = self.payload(editar_respuestas_base="on", version_respuestas_base=unbound["version_respuestas_base"].value(), estetica_motivo=["manchas_faciales"])
        form = self.current_form(data=data, puede_editar_respuestas_base=False)
        if form.is_valid():
            pending = form.save(commit=False)
            self.assertEqual(pending.datos_especialidad["estetica_motivo"], ["arrugas"])
        original.refresh_from_db()
        self.assertEqual(original.datos_especialidad["estetica_motivo"], ["arrugas"])

    def test_permiso_solo_crear_no_revela_antecedentes_ni_permite_cambiarlos(self):
        original = self.legacy(historia_enfermedad_actual="HISTORIA-PRIVADA-QA", plan_tratamiento="PLAN-PRIVADO-QA")
        rol = self.create_only_role()
        creator = Usuario.objects.create_user(username="seguimiento-create-only-qa", empresa=self.empresa, rol_sistema=rol)
        self.client.force_login(creator)
        for app in (False, True):
            page = self.client.get(self.url(app=app))
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "Detalle original QA")
            self.assertNotContains(page, "HISTORIA-PRIVADA-QA")
            self.assertNotContains(page, "PLAN-PRIVADO-QA")
            form = page.context["form"]
            self.assertTrue(form.respuestas_base_guardadas)
            self.assertFalse(form.puede_editar_respuestas_base)
            self.assertFalse(form["estetica_motivo"].value())
        response = self.client.post(self.url(), self.payload())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.latest("pk").datos_especialidad["estetica_motivo"], original.datos_especialidad["estetica_motivo"])
        count = HistoriaClinicaEspecialidad.objects.count()
        form = self.client.get(self.url()).context["form"]
        denied = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=form["version_respuestas_base"].value(), estetica_motivo=["acne"]))
        self.assertNotEqual(denied.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)

    def test_dos_ventanas_no_sobrescriben_una_base_actualizada_despues(self):
        self.legacy()
        version = self.client.get(self.url()).context["form"]["version_respuestas_base"].value()
        first = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=version, estetica_motivo=["manchas_faciales"]))
        self.assertEqual(first.status_code, 302)
        count = HistoriaClinicaEspecialidad.objects.count()
        stale = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=version, estetica_motivo=["acne"]))
        self.assertNotEqual(stale.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)
        self.assertContains(stale, "Historia actual de esta atención QA", status_code=stale.status_code)
        self.assertEqual(self.client.get(self.url()).context["form"]["estetica_motivo"].value(), ["manchas_faciales"])

    def test_version_firmada_de_otra_empresa_no_autoriza_editar(self):
        self.legacy()
        self.legacy(self.pacientes[1])
        foreign = self.client.get(self.url(self.pacientes[1])).context["form"]["version_respuestas_base"].value()
        count = HistoriaClinicaEspecialidad.objects.count()
        response = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=foreign, estetica_motivo=["acne"]))
        self.assertNotEqual(response.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)
        self.assertEqual(self.client.get(self.url()).context["form"]["estetica_motivo"].value(), ["arrugas"])

    def test_quitar_todas_las_casillas_expresamente_no_resucita_respuestas_antiguas(self):
        original = self.legacy(datos_especialidad={"estetica_motivo": ["arrugas"]})
        version = self.client.get(self.url()).context["form"]["version_respuestas_base"].value()
        response = self.client.post(self.url(), self.payload(editar_respuestas_base="on", version_respuestas_base=version))
        self.assertEqual(response.status_code, 302)
        siguiente = self.client.get(self.url()).context["form"]
        self.assertTrue(siguiente.respuestas_base_guardadas)
        self.assertFalse(siguiente["estetica_motivo"].value())
        original.refresh_from_db()
        self.assertEqual(original.datos_especialidad["estetica_motivo"], ["arrugas"])

    def test_base_historica_no_se_pierde_por_nota_breve_o_por_historia_vacia_mas_reciente(self):
        original = self.legacy()
        self.legacy(datos_especialidad={}, diagnostico="Diagnóstico breve QA", plan_tratamiento="")
        self.legacy(datos_especialidad={}, plan_tratamiento="Plan breve QA")
        form = self.current_form()
        self.assertTrue(form.respuestas_base_guardadas)
        self.assertEqual(form["estetica_motivo"].value(), original.datos_especialidad["estetica_motivo"])

    def test_respuestas_base_se_aislan_por_paciente_empresa_y_especialidad(self):
        self.legacy()
        otro = Paciente.objects.create(empresa=self.empresa, nombre="Otro paciente QA", expediente_codigo="SEG-OTRO", sexo="femenino")
        for paciente in [otro, *self.pacientes[1:]]:
            self.assertFalse(self.current_form(paciente).respuestas_base_guardadas)
        cirugia = HistoriaClinicaEspecialidadForm(empresa=self.empresa, usuario=self.autora, paciente=self.paciente, tipo="cirugia_plastica")
        self.assertFalse(cirugia.respuestas_base_guardadas)
        foreign_url = reverse("clinica_crear_historia_especialidad", args=[self.empresa.slug, self.pacientes[1].pk, "medicina_estetica"])
        self.assertEqual(self.client.post(foreign_url, self.payload()).status_code, 404)

    def test_inline_reutiliza_respuestas_y_guarda_dos_textos_independientes(self):
        for paciente in self.pacientes:
            original = self.legacy(paciente)
            url = reverse("clinica_historial_clinico_consolidado", args=[paciente.empresa.slug, paciente.pk])
            data = {"tipo_historia": "medicina_estetica", **{f"historia_medicina_estetica-{key}": value for key, value in self.payload().items()}}
            response = self.client.post(url, data)
            with self.subTest(empresa=paciente.empresa.slug):
                self.assertEqual(response.status_code, 302)
                nueva = HistoriaClinicaEspecialidad.objects.filter(paciente=paciente).latest("pk")
                self.assertEqual(nueva.datos_especialidad["estetica_motivo"], original.datos_especialidad["estetica_motivo"])
                self.assertEqual(nueva.historia_enfermedad_actual, data["historia_medicina_estetica-historia_enfermedad_actual"])
                self.assertEqual(nueva.plan_tratamiento, data["historia_medicina_estetica-plan_tratamiento"])

    def test_lectura_continua_no_omite_historia_sin_plan_ni_limita_a_doce_atenciones(self):
        for index in range(14):
            self.legacy(historia_enfermedad_actual=f"EVOLUCION-CONTINUA-{index:02d}-QA", plan_tratamiento="", datos_especialidad={})
        old = self.legacy(diagnostico="Diagnóstico antiguo íntegro QA", plan_tratamiento="Narración combinada antigua íntegra QA")
        snapshot = HistoriaClinicaEspecialidad.objects.values().get(pk=old.pk)
        consolidated = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, self.paciente.pk])
        for url in (self.url(), self.url(app=True), consolidated + "?seccion=especialidad&tipo=medicina_estetica"):
            page = self.client.get(url)
            with self.subTest(url=url):
                self.assertEqual(page.status_code, 200)
                for index in range(14):
                    self.assertContains(page, f"EVOLUCION-CONTINUA-{index:02d}-QA")
                self.assertContains(page, "Diagnóstico antiguo íntegro QA")
                self.assertContains(page, "Narración combinada antigua íntegra QA")
                self.assertContains(page, self.autora.username)
                self.assertContains(page, timezone.localtime(old.fecha_atencion).strftime("%d/%m/%Y"))
                self.assertContains(page, timezone.localtime(old.fecha_atencion).strftime("%H:%M"))
        self.assertEqual(HistoriaClinicaEspecialidad.objects.values().get(pk=old.pk), snapshot)

    def test_enfermeria_finalizada_conserva_su_bloqueo_y_no_recibe_base_de_otra_area(self):
        self.legacy()
        response = self.client.post(self.url(tipo="enfermeria"), {"fecha_atencion": "2026-12-10T11:15", "estado": "finalizada", "observaciones": "Bitácora enfermería intacta QA"})
        self.assertEqual(response.status_code, 302)
        nursing = HistoriaClinicaEspecialidad.objects.get(tipo="enfermeria")
        self.assertEqual(nursing.datos_especialidad, {})
        self.assertEqual(nursing.observaciones, "Bitácora enfermería intacta QA")
        edit = self.url(historia=nursing)
        self.assertNotContains(self.client.get(edit), "Guardar historia")
        self.client.post(edit, {"fecha_atencion": "2026-12-10T11:15", "estado": "finalizada", "observaciones": "Intento de cambio QA"})
        nursing.refresh_from_db()
        self.assertEqual(nursing.observaciones, "Bitácora enfermería intacta QA")

    def test_autoguardado_recupera_version_de_base_y_textos_sin_crear_atenciones(self):
        from .clinical_workflow import build_workflow_config

        self.legacy()
        form = self.current_form()
        url = self.url()
        request = RequestFactory().get(url)
        request.user, request.resolver_match = self.autora, resolve(url)
        config = build_workflow_config(request, form, self.empresa, self.paciente, "especialidad", tipo="medicina_estetica")
        self.assertIsNotNone(config)
        self.assertIn("version_respuestas_base", config["allowed_fields"])
        version = form["version_respuestas_base"].value()
        self.assertEqual(config["initial_fields"]["version_respuestas_base"], [version])
        endpoint = reverse("clinica_workflow_draft", args=[self.empresa.slug, self.paciente.pk])
        lease = self.client.get(endpoint, {"scope": config["scope"]}).json()
        fields = {
            "version_respuestas_base": [version], "editar_respuestas_base": ["on"],
            "estetica_motivo": ["acne"],
            "historia_enfermedad_actual": ["BORRADOR DE HISTORIA SIN GUARDAR QA"],
            "plan_tratamiento": ["BORRADOR DE PLAN SIN GUARDAR QA"],
        }
        clinical_before = list(HistoriaClinicaEspecialidad.objects.values())
        response = self.client.post(endpoint, data=json.dumps({"scope": config["scope"], "lease": lease["lease"], "revision": lease["revision"], "fields": fields}), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        restored = self.client.get(endpoint, {"scope": config["scope"]}).json()
        self.assertEqual(restored["fields"], fields)
        self.assertEqual(list(HistoriaClinicaEspecialidad.objects.values()), clinical_before)
        self.assertTrue(BorradorFormularioClinico.objects.exists())

        # Otra profesional actualiza las respuestas mientras el borrador queda
        # abierto: recuperarlo no debe hacer válida su versión anterior.
        self.client.force_login(self.editora)
        update = self.client.post(url, self.payload(editar_respuestas_base="on", version_respuestas_base=version, estetica_motivo=["manchas_faciales"]))
        self.assertEqual(update.status_code, 302)
        self.client.force_login(self.autora)
        self.assertEqual(self.client.get(endpoint, {"scope": config["scope"]}).json()["fields"], fields)
        count = HistoriaClinicaEspecialidad.objects.count()
        stale = self.client.post(url, self.payload(**{name: values if name == "estetica_motivo" else values[0] for name, values in fields.items()}))
        self.assertNotEqual(stale.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)
        self.assertContains(stale, "BORRADOR DE HISTORIA SIN GUARDAR QA", status_code=stale.status_code)

    def test_revocar_lectura_oculta_respuestas_en_borrador_y_rechaza_scope_anterior(self):
        self.legacy()
        config, _form = self.workflow_config()
        endpoint = self.save_draft(config, {"estetica_motivo_otros": ["BORRADOR-PRIVADO-RESPUESTAS-QA"], "estetica_motivo": ["arrugas"], "historia_enfermedad_actual": ["Texto propio recuperable QA"]})
        Usuario.objects.filter(pk=self.autora.pk).update(es_administrador_empresa=False, empresa=self.empresa, rol_sistema=self.create_only_role())
        self.autora.refresh_from_db()
        self.client.force_login(self.autora)
        fresh, _form = self.workflow_config()
        self.assertNotIn("estetica_motivo", fresh["allowed_fields"])
        self.assertNotIn("estetica_motivo_otros", fresh["allowed_fields"])
        self.assertNotIn("editar_respuestas_base", fresh["allowed_fields"])
        self.assertNotIn("estetica_motivo", fresh["bootstrap"]["fields"])
        self.assertNotIn("estetica_motivo_otros", fresh["bootstrap"]["fields"])
        denied = self.client.get(endpoint, {"scope": config["scope"]})
        self.assertEqual(denied.status_code, 403)
        self.assertNotContains(denied, "BORRADOR-PRIVADO-RESPUESTAS-QA", status_code=403)

    def test_solo_crear_puede_recuperar_su_primera_captura_sin_existir_base(self):
        Usuario.objects.filter(pk=self.autora.pk).update(es_administrador_empresa=False, empresa=self.empresa, rol_sistema=self.create_only_role())
        self.autora.refresh_from_db()
        self.client.force_login(self.autora)
        config, form = self.workflow_config()
        self.assertFalse(form.respuestas_base_guardadas)
        self.assertIn("estetica_motivo", config["allowed_fields"])
        fields = {"estetica_motivo": ["arrugas"], "estetica_motivo_otros": ["PRIMERA-CAPTURA-QA"]}
        endpoint = self.save_draft(config, fields)
        self.assertEqual(self.client.get(endpoint, {"scope": config["scope"]}).json()["fields"], fields)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())

    def test_editar_texto_historico_sin_respuestas_no_lo_convierte_en_base_vacia(self):
        old = self.legacy(datos_especialidad={})
        response = self.client.post(self.url(historia=old), self.payload())
        self.assertEqual(response.status_code, 302)
        old.refresh_from_db()
        self.assertNotIn("_respuestas_base", old.datos_especialidad)
        self.assertEqual(old.datos_especialidad, {"_plan_compartido": True})
        self.assertFalse(self.current_form().respuestas_base_guardadas)

    def test_primera_nota_sin_marcar_casillas_no_da_por_completadas_las_respuestas(self):
        response = self.client.post(self.url(), self.payload())
        self.assertEqual(response.status_code, 302)
        datos = HistoriaClinicaEspecialidad.objects.get().datos_especialidad
        self.assertNotIn("_respuestas_base", datos)
        self.assertEqual(datos, {"_plan_compartido": True})
        self.assertFalse(self.current_form().respuestas_base_guardadas)

    def test_primera_captura_abierta_antes_de_otra_atencion_no_sobrescribe_la_base(self):
        version = self.current_form()["version_respuestas_base"].value()
        self.client.force_login(self.editora)
        first = self.client.post(self.url(), self.payload(estetica_motivo=["manchas_faciales"]))
        self.assertEqual(first.status_code, 302)
        self.client.force_login(self.autora)
        response = self.client.post(self.url(), self.payload(version_respuestas_base=version, estetica_motivo=["arrugas"], estetica_motivo_otros="DETALLE PRIMERA CAPTURA QA"))
        self.assertNotEqual(response.status_code, 302)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 1)
        self.assertContains(response, "Historia actual de esta atención QA", status_code=response.status_code)
        self.assertEqual(response.context["form"]["estetica_motivo"].value(), ["arrugas"])
        self.assertEqual(response.context["form"]["estetica_motivo_otros"].value(), "DETALLE PRIMERA CAPTURA QA")
        self.assertEqual(self.current_form()["estetica_motivo"].value(), ["manchas_faciales"])
