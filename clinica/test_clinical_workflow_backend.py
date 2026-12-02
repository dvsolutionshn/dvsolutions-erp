"""Regresiones de integridad del guardado opt-in y su comprobante."""

import json
from urllib.parse import urlsplit

from django import forms
from django.core.exceptions import PermissionDenied
from django.core import signing
from django.http import HttpResponse, HttpResponseRedirect
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from core.models import Empresa, EmpresaModulo, Modulo, Usuario
from .clinical_workflow import SCOPE_SALT, build_workflow_config, clinical_workflow_view, draft_endpoint
from .forms import HistoriaClinicaEspecialidadForm
from .models import BorradorFormularioClinico, ConfirmacionGuardadoClinico, HistoriaClinicaEspecialidad, Paciente


class ClinicalWorkflowBackendTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = Empresa.objects.create(nombre="Clínica local QA", slug="hospital_mia", rtn="WF-BACKEND-QA", tipo_solucion="clinica", estado_licencia="activa")
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica QA"})
        EmpresaModulo.objects.create(empresa=cls.empresa, modulo=modulo, activo=True)
        cls.usuario = Usuario.objects.create_user(username="workflow-backend-qa", es_administrador_empresa=True)
        cls.usuario.empresas_acceso.add(cls.empresa)
        cls.paciente = Paciente.objects.create(empresa=cls.empresa, nombre="Paciente sintético QA", expediente_codigo="WF-BACKEND", sexo="femenino")

    def setUp(self):
        self.factory = RequestFactory()

    def request(self, method, url, data=None, **kwargs):
        request = getattr(self.factory, method)(url, data=data, **kwargs)
        request.user = self.usuario
        request.resolver_match = resolve(urlsplit(url).path)
        return request

    def config(self, instance=None, *, action="", form=None):
        route = "clinica_editar_historia_especialidad" if instance else "clinica_crear_historia_especialidad"
        source = reverse(route, args=[self.empresa.slug, self.paciente.pk, instance.pk if instance else "medicina_estetica"])
        form = form or HistoriaClinicaEspecialidadForm(empresa=self.empresa, usuario=self.usuario, paciente=self.paciente, tipo="medicina_estetica", instance=instance)
        config = build_workflow_config(self.request("get", source), form, self.empresa, self.paciente, "especialidad", tipo="medicina_estetica", instance=instance, action=action)
        self.assertIsNotNone(config)
        return config, source

    def post(self, source, config, **extra):
        return self.request("post", source, {"plan_tratamiento": "Texto escrito QA", "_clinical_workflow": json.dumps(config["initial_metadata"]), **extra})

    def create_note(self, **extra):
        return HistoriaClinicaEspecialidad.objects.create(empresa=self.empresa, paciente=self.paciente, tipo="medicina_estetica", creado_por=self.usuario, estado="borrador", **extra)

    def test_falla_despues_del_save_revierte_nota_y_no_muestra_exito(self):
        config, source = self.config()

        @clinical_workflow_view
        def failing(request):
            self.create_note(plan_tratamiento="No debe persistir QA")
            raise RuntimeError("Error simulado después de guardar")

        with self.assertRaises(RuntimeError):
            failing(self.post(source, config))
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 0)
        self.assertEqual(ConfirmacionGuardadoClinico.objects.count(), 0)
        self.assertEqual(BorradorFormularioClinico.objects.count(), 0)

    def test_recibo_idempotente_y_autoguardado_tardio_no_recrea_borrador(self):
        config, source = self.config()
        calls = []

        @clinical_workflow_view
        def save(request):
            calls.append(True)
            self.create_note(plan_tratamiento=request.POST["plan_tratamiento"])
            self.assertNotIn("_clinical_workflow", request.POST)
            return HttpResponseRedirect(reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, self.paciente.pk]))

        first = save(self.post(source, config))
        second = save(self.post(source, config))
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first["Location"], second["Location"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 1)
        receipt = ConfirmacionGuardadoClinico.objects.get()
        self.assertEqual(receipt.estado_label, "Borrador")
        self.assertTrue(receipt.creado)
        draft = BorradorFormularioClinico.objects.get()
        self.assertTrue(draft.consumido)
        self.assertEqual(draft.contenido, {})
        metadata = config["initial_metadata"]
        endpoint = reverse("clinica_workflow_draft", args=[self.empresa.slug, self.paciente.pk])
        response = draft_endpoint(self.request("post", endpoint, json.dumps({
            "scope": metadata["scope"], "lease": metadata["lease"], "revision": metadata["revision"],
            "fields": {"plan_tratamiento": ["Petición tardía QA"]},
        }), content_type="application/json"), self.empresa.slug, self.paciente.pk)
        self.assertEqual(response.status_code, 410)
        draft.refresh_from_db()
        self.assertTrue(draft.consumido)
        self.assertEqual(draft.contenido, {})

    def test_formulario_invalido_no_crea_comprobante(self):
        config, source = self.config()

        @clinical_workflow_view
        def invalid(request):
            return HttpResponse("Error claro de validación", status=200)

        response = invalid(self.post(source, config))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ConfirmacionGuardadoClinico.objects.count(), 0)
        self.assertEqual(BorradorFormularioClinico.objects.count(), 0)

    def test_cambio_por_otra_autora_rechaza_el_guardado_sin_perder_texto_enviado(self):
        note = self.create_note(plan_tratamiento="Original QA")
        config, source = self.config(instance=note)
        note.plan_tratamiento = "Modificación más reciente QA"
        note.save()
        called = []

        @clinical_workflow_view
        def untouched(request):
            called.append(True)
            return HttpResponseRedirect(source)

        response = untouched(self.post(source, config, plan_tratamiento="Texto pendiente <QA>"))
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Texto pendiente &lt;QA&gt;", status_code=409)
        self.assertEqual(called, [])
        note.refresh_from_db()
        self.assertEqual(note.plan_tratamiento, "Modificación más reciente QA")
        self.assertEqual(ConfirmacionGuardadoClinico.objects.count(), 0)

    def test_metadata_no_permite_editar_otra_nota_del_mismo_paciente(self):
        class TextForm(forms.Form):
            texto_historia = forms.CharField(required=False)

        first, other = self.create_note(), self.create_note()
        config, source = self.config(instance=first, action="editar_texto_historia", form=TextForm())
        called = []

        @clinical_workflow_view
        def untouched(request):
            called.append(True)
            return HttpResponseRedirect(source)

        with self.assertRaises(PermissionDenied):
            untouched(self.post(source, config, accion="editar_texto_historia", historia_id=str(other.pk)))
        self.assertEqual(called, [])

    def test_metadatos_malformados_se_rechazan_sin_error_interno(self):
        _config, source = self.config()

        @clinical_workflow_view
        def untouched(request):
            self.fail("No debe ejecutarse el guardado con metadatos inválidos")

        for metadata in (None, [], 7, {"scope": {}, "lease": {}, "revision": 0, "submission": "2a64c288-45f3-4877-a154-ed9c9099f63a"}):
            with self.subTest(metadata=metadata), self.assertRaises(PermissionDenied):
                untouched(self.request("post", source, {"_clinical_workflow": json.dumps(metadata)}))

    def test_paciente_dto_movil_no_amplia_el_scope(self):
        config, source = self.config()
        form = HistoriaClinicaEspecialidadForm(empresa=self.empresa, usuario=self.usuario, paciente=self.paciente, tipo="medicina_estetica")
        dto = {"id": self.paciente.pk, "nombre": "Nombre del DTO"}
        mobile = build_workflow_config(self.request("get", source + "?app=1"), form, self.empresa, dto, "especialidad", tipo="medicina_estetica")
        self.assertIsNotNone(mobile)
        self.assertEqual(config["allowed_fields"], mobile["allowed_fields"])

    def test_nota_breve_no_consume_el_borrador_completo_de_la_especialidad(self):
        full, _source = self.config()
        full_scope = signing.loads(full['scope'], salt=SCOPE_SALT)
        payload = {"scope": full['scope'], "lease": full['bootstrap']['lease'], "revision": 0,
                   "fields": {"plan_tratamiento": ["Texto completo pendiente"], "estetica_motivo": ["rejuvenecimiento_facial"]}}
        response = draft_endpoint(self.request('post', full['endpoint'], json.dumps(payload), content_type='application/json'), self.empresa.slug, self.paciente.pk)
        self.assertEqual(response.status_code, 200)
        short_url = reverse('clinica_historial_clinico_consolidado', args=[self.empresa.slug, self.paciente.pk]) + '?seccion=plan_tratamiento'
        short_form = HistoriaClinicaEspecialidadForm(empresa=self.empresa, usuario=self.usuario, paciente=self.paciente,
                                                    tipo='medicina_estetica', seccion='plan_tratamiento', prefix='historia_medicina_estetica')
        short = build_workflow_config(self.request('get', short_url), short_form, self.empresa, self.paciente, 'especialidad', tipo='medicina_estetica')
        self.assertIsNotNone(short)
        short_scope = signing.loads(short['scope'], salt=SCOPE_SALT)
        self.assertNotEqual(full_scope['key'], short_scope['key'])
        self.assertFalse(short['bootstrap']['restored'])
        self.client.force_login(self.usuario)
        saved = self.client.post(short_url, {
            'tipo_historia': 'medicina_estetica', 'historia_medicina_estetica-fecha_atencion': '2026-12-02T12:00',
            'historia_medicina_estetica-plan_tratamiento': 'Nota breve independiente', 'historia_medicina_estetica-estado': 'borrador',
            '_clinical_workflow': json.dumps(short['initial_metadata']),
        })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(resolve(urlsplit(saved['Location']).path).url_name, 'clinica_workflow_success')
        pending = BorradorFormularioClinico.objects.get(clave=full_scope['key'])
        self.assertFalse(pending.consumido)
        self.assertEqual(pending.contenido['plan_tratamiento'], ['Texto completo pendiente'])
