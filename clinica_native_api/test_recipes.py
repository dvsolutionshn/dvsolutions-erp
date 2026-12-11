"""Synthetic recipes: original validation/save/PDF, no external transports."""

from copy import deepcopy
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.forms import RecetaMedicaForm
from clinica.models import ManualReceta, Paciente, PlantillaReceta, PlantillaRecetaDetalle, ProfesionalSalud, RecetaMedica, RecetaMedicaDetalle
from core.audit_context import reset_audit_request, set_audit_request
from core.models import ConfiguracionAvanzadaEmpresa, RegistroAuditoria, RolSistema, Usuario
from crm.test_citas_virtuales import _VirtualFixtures
from facturacion.models import Cliente, MovimientoInventario, Producto

from . import auth, mutations, recipes
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeRecipeTests(_VirtualFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for slug in cls.SLUGS:
            ConfiguracionAvanzadaEmpresa.objects.create(empresa=cls.companies[slug], manuales_pdf_habilitados=True)
            ProfesionalSalud.objects.filter(pk=cls.professionals[slug].pk).update(usuario=cls.admin)
        cls.product = Producto.objects.create(empresa=cls.companies["medical_spa"], nombre="Medicamento de catálogo sintético", codigo="NATIVE-RX", precio=10)
        cls.foreign_product = Producto.objects.create(empresa=cls.companies["luque_aestetic"], nombre="Producto fuera del catálogo efectivo", codigo="NATIVE-RX-FOREIGN", precio=10)

    def setUp(self):
        super().setUp()
        mocked = patch.object(auth, "authenticate_request", side_effect=lambda request: self.reauthenticate(request))
        mocked.start()
        self.addCleanup(mocked.stop)
        for target in ("clinica.views.EmailMultiAlternatives.send", "clinica.views.subir_documento_whatsapp", "clinica.views.enviar_documento_whatsapp"):
            guard = patch(target)
            transport = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(transport.assert_not_called)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/recipes/form/")
        request.user = actor or self.admin
        request.empresa_erp = self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, **flags):
        index = RolSistema.objects.count()
        role = RolSistema.objects.create(nombre="Rol recetas sintético", codigo=f"native-recipe-{index}", es_rol_clinico=True,
                                        usa_permisos_clinicos_granulares=True, **flags)
        user = Usuario.objects.create_user(username=f"native-recipe-{index}", empresa=self.hospital, rol_sistema=role)
        user.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return user

    def fields(self, **changes):
        fields = {"fecha": "2030-01-04", "diagnostico": "Diagnóstico sintético escrito por profesional",
                  "indicaciones": "Indicaciones generales sintéticas", "observaciones": "Observación sintética",
                  "medications": [{"producto_id": None, "medicamento_manual": "Medicamento manual sintético",
                                   "cantidad": "Cantidad escrita", "indicaciones": "Indicaciones escritas", "observaciones": "Observación escrita"}],
                  "manuales": []}
        fields.update(changes)
        return fields

    def payload(self, request, *, patient=None, fields=None):
        patient = patient or self.patients[request.empresa_erp.slug]
        schema = recipes.prepare(request, patient.pk)
        return {"fields": self.fields() if fields is None else fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def create(self, request, **changes):
        patient = self.patients[request.empresa_erp.slug]
        body = self.payload(request, fields=self.fields(**changes))
        result = recipes.submit(request, body, patient.pk)
        return RecetaMedica.objects.get(pk=result["id"])

    def manual(self, slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "titulo": "Manual sintético autorizado", "archivo": "synthetic-private.pdf", "activo": True}
        values.update(changes)
        return ManualReceta.objects.create(**values)

    def recipe(self, slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug], "profesional": self.professionals[slug],
                  "fecha": date(2030, 1, 4), "diagnostico": "Receta histórica sintética", "indicaciones": "Texto histórico conservado"}
        values.update(changes)
        recipe = RecetaMedica.objects.create(**values)
        RecetaMedicaDetalle.objects.create(receta=recipe, medicamento_manual="Manual histórico sintético", cantidad="Una caja")
        recipe.refresh_from_db()
        return recipe

    @staticmethod
    def snapshot():
        return {model._meta.label_lower: list(model.objects.order_by("pk").values()) for model in (
            RecetaMedica, RecetaMedicaDetalle, RecetaMedica.productos.through, RecetaMedica.manuales.through,
            Paciente, ProfesionalSalud, MovimientoInventario, RegistroAuditoria,
        )}

    def test_schema_and_reads_four_companies_have_no_clinical_writes(self):
        for slug in self.SLUGS:
            request, patient = self.request(slug), self.patients[slug]
            recipe = self.recipe(slug)
            before = self.snapshot()
            with CaptureQueriesContext(connection) as captured:
                schema = recipes.prepare(request, patient.pk)
                listing = recipes.list_recipes(request, patient.pk)
                detail = recipes.detail(request, patient.pk, recipe.pk)["data"]
                recipes.options(request, patient.pk, "producto")
            self.assertEqual(before, self.snapshot())
            self.assertFalse([row["sql"] for row in captured if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                              and any(table in row["sql"] for table in ("clinica_", "facturacion_", "core_registroauditoria"))])
            self.assertEqual(schema["scope"], {"patient_id": patient.pk, "namespace": "recipe"})
            self.assertEqual(schema["patient"], {"id": patient.pk, "name": patient.nombre})
            self.assertIsNone(schema["resource_id"])
            self.assertEqual([field["name"] for section in schema["sections"] for field in section["fields"]], ["fecha", "diagnostico", "indicaciones", "observaciones"])
            self.assertEqual(schema["recipe"]["catalogue_enabled"], slug != "hospital_mia")
            self.assertEqual(listing["meta"]["total"], 1)
            self.assertEqual(detail["patient_id"], patient.pk)
            self.assertTrue(detail["can_pdf"] and detail["can_share"])

    def test_manual_creation_four_companies_reuses_original_form_parser_save_and_actor(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            manual = self.manual(slug)
            with patch.object(recipes, "_extraer_lineas_receta", wraps=recipes._extraer_lineas_receta) as parse, \
                 patch.object(recipes, "_guardar_receta_formulario", wraps=recipes._guardar_receta_formulario) as save:
                recipe = self.create(request, manuales=[manual.pk])
            parse.assert_called_once()
            save.assert_called_once()
            self.assertIsInstance(save.call_args.args[0], RecetaMedicaForm)
            self.assertEqual((recipe.empresa_id, recipe.paciente_id, recipe.creada_por_id, recipe.profesional_id),
                             (self.companies[slug].pk, self.patients[slug].pk, self.admin.pk, self.professionals[slug].pk))
            line = recipe.detalles_medicamentos.get()
            self.assertEqual((line.medicamento_manual, line.cantidad, line.indicaciones, line.observaciones),
                             ("Medicamento manual sintético", "Cantidad escrita", "Indicaciones escritas", "Observación escrita"))
            self.assertEqual(list(recipe.manuales.values_list("pk", flat=True)), [manual.pk])
        self.assertFalse(MovimientoInventario.objects.exists())

    def test_three_shared_catalogues_save_product_and_manual_without_inventory_changes(self):
        for slug in self.SLUGS[1:]:
            request = self.request(slug)
            lines = self.fields()["medications"] + [{"producto_id": self.product.pk, "medicamento_manual": "", "cantidad": "Cantidad de catálogo", "indicaciones": "Indicación existente", "observaciones": ""}]
            recipe = self.create(request, medications=lines)
            self.assertEqual(list(recipe.productos.values_list("pk", flat=True)), [self.product.pk])
            self.assertEqual(recipe.detalles_medicamentos.count(), 2)
            self.assertEqual(recipes.detail(request, self.patients[slug].pk, recipe.pk)["data"]["medications"][1]["nombre"], self.product.nombre)
        self.assertFalse(MovimientoInventario.objects.exists())

    def test_create_only_cannot_read_existing_recipes_or_export(self):
        actor = self.actor(puede_crear_recetas=True)
        request = self.request(actor=actor)
        recipe = self.recipe()
        self.assertTrue(recipes.can_open(request))
        self.assertEqual(recipes.permissions(request), {"recipes_read": False, "recipe_create": True, "recipe_pdf": False})
        for call in (lambda: recipes.list_recipes(request, self.patients["hospital_mia"].pk),
                     lambda: recipes.detail(request, self.patients["hospital_mia"].pk, recipe.pk),
                     lambda: recipes.pdf(request, self.patients["hospital_mia"].pk, recipe.pk)):
            with self.assertRaises(PermissionDenied):
                call()
        self.create(request)

    def test_read_permission_does_not_grant_creation_or_pdf_and_send_alone_is_not_list(self):
        reader = self.request(actor=self.actor(puede_ver_recetas=True))
        patient, recipe = self.patients["hospital_mia"], self.recipe()
        self.assertEqual(recipes.list_recipes(reader, patient.pk)["meta"]["total"], 1)
        self.assertFalse(recipes.detail(reader, patient.pk, recipe.pk)["data"]["can_share"])
        with self.assertRaises(PermissionDenied):
            recipes.prepare(reader, patient.pk)
        with self.assertRaises(PermissionDenied):
            recipes.pdf(reader, patient.pk, recipe.pk)
        sender = self.request(actor=self.actor(puede_enviar_recetas=True))
        self.assertFalse(recipes.can_open(sender))
        with self.assertRaises(PermissionDenied):
            recipes.list_recipes(sender, patient.pk)
        with patch.object(recipes, "_generar_receta_pdf_bytes", return_value=b"%PDF-synthetic") as generator:
            response = recipes.pdf(sender, patient.pk, recipe.pk)
        generator.assert_called_once()
        self.assertEqual(response.content, b"%PDF-synthetic")

    def test_default_off_card_only_readonly_and_outside_company_fail_closed(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(recipes.permissions(request)["recipe_create"])
            with self.assertRaises(APIError) as caught:
                recipes.prepare(request, patient.pk)
            self.assertEqual(caught.exception.code, "native_writes_disabled")
        for flags in ({"solo_tarjetas_pacientes": True}, {"solo_lectura_clinica": True}):
            actor = self.actor(puede_ver_recetas=True, puede_crear_recetas=True, puede_enviar_recetas=True, **flags)
            scoped = self.request(actor=actor)
            self.assertFalse(recipes.permissions(scoped)["recipe_create"])
            with self.assertRaises(PermissionDenied):
                recipes.prepare(scoped, patient.pk)
        outside = self.request("virtual_outside")
        self.assertFalse(recipes.can_open(outside))
        self.assertEqual(recipes.permissions(SimpleNamespace(user=SimpleNamespace(), empresa_erp=self.hospital)),
                         {"recipes_read": False, "recipe_create": False, "recipe_pdf": False})

    def test_patient_foreign_and_imported_client_foreign_or_orphan_are_rejected(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        from django.http import Http404
        with self.assertRaises(Http404):
            recipes.prepare(request, self.patients["medical_spa"].pk)
        foreign = Cliente.objects.create(empresa=self.companies["medical_spa"], nombre="Cliente ajeno sintético", rtn="0801199983998")
        body = self.payload(request)
        original = patient.cliente_id
        for client_id in (foreign.pk, 987654321):
            Paciente.objects.filter(pk=patient.pk).update(cliente_id=client_id)
            with self.assertRaises(Http404):
                recipes.prepare(request, patient.pk)
            with self.assertRaises(Http404):
                recipes.submit(request, body, patient.pk)
            self.assertFalse(RecetaMedica.objects.exists())
        Paciente.objects.filter(pk=patient.pk).update(cliente_id=original)

    def test_imported_recipe_foreign_or_orphan_m2m_details_and_professional_are_not_read_or_pdf(self):
        from django.http import Http404
        request, patient = self.request("medical_spa"), self.patients["medical_spa"]
        for kind in ("professional", "product", "orphan_product", "detail", "manual", "orphan_manual"):
            recipe = self.recipe("medical_spa")
            if kind == "professional":
                RecetaMedica.objects.filter(pk=recipe.pk).update(profesional=self.professionals["hospital_mia"])
            elif kind in {"product", "orphan_product"}:
                RecetaMedica.productos.through.objects.create(recetamedica_id=recipe.pk, producto_id=self.foreign_product.pk if kind == "product" else 987654321)
            elif kind == "detail":
                RecetaMedicaDetalle.objects.filter(receta=recipe).update(producto=self.foreign_product)
            else:
                manual_id = self.manual("hospital_mia").pk if kind == "manual" else 987654321
                RecetaMedica.manuales.through.objects.create(recetamedica_id=recipe.pk, manualreceta_id=manual_id)
            with self.subTest(kind=kind), patch.object(recipes, "_generar_receta_pdf_bytes") as pdf:
                self.assertEqual(recipes.list_recipes(request, patient.pk)["meta"]["total"], 0)
                with self.assertRaises(Http404):
                    recipes.detail(request, patient.pk, recipe.pk)
                with self.assertRaises(Http404):
                    recipes.pdf(request, patient.pk, recipe.pk)
                pdf.assert_not_called()
            recipe.delete()  # Synthetic fixture cleanup, not an API operation.

    def test_original_form_rejects_inactive_or_foreign_manual_and_product_no_save(self):
        request = self.request("medical_spa")
        inactive = self.manual("medical_spa", activo=False)
        foreign = self.manual("hospital_mia")
        for change in ({"manuales": [inactive.pk]}, {"manuales": [foreign.pk]},
                       {"medications": [{"producto_id": self.foreign_product.pk}]}):
            with self.subTest(change=change), self.assertRaises(FormErrors):
                self.create(request, **change)
        Producto.objects.filter(pk=self.product.pk).update(activo=False)
        with self.assertRaises(FormErrors):
            self.create(request, medications=[{"producto_id": self.product.pk}])
        with self.assertRaises(FormErrors):
            self.create(self.request(), medications=[{"producto_id": self.product.pk}])
        self.assertFalse(RecetaMedica.objects.exists())

    def test_date_empty_content_and_injected_header_errors_do_not_save(self):
        request = self.request()
        for changes in ({"fecha": "invalid"}, {"medications": [], "indicaciones": ""}):
            with self.assertRaises(FormErrors):
                self.create(request, **changes)
        for field in ("empresa", "paciente", "profesional", "creada_por", "productos"):
            fields = self.fields(**{field: "999"})
            with self.assertRaises(APIError):
                recipes.submit(request, self.payload(request, fields=fields), self.patients["hospital_mia"].pk)
        self.assertFalse(RecetaMedica.objects.exists())

    def test_receipt_exact_replay_one_save_changed_intent_and_wrong_patient_conflict(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        body = self.payload(request)
        with patch.object(recipes, "_guardar_receta_formulario", wraps=recipes._guardar_receta_formulario) as save:
            first = recipes.submit(request, body, patient.pk)
            self.assertEqual(recipes.submit(request, body, patient.pk), first)
            save.assert_called_once()
        changed = deepcopy(body)
        changed["fields"]["medications"][0]["cantidad"] = "Otra cantidad escrita"
        with self.assertRaises(APIError) as caught:
            recipes.submit(request, changed, patient.pk)
        self.assertEqual(caught.exception.code, "submission_conflict")
        other = Paciente.objects.create(empresa=self.hospital, nombre="Otro paciente sintético", expediente_codigo="RX-OTHER")
        with self.assertRaises(APIError) as caught:
            recipes.submit(request, body, other.pk)
        self.assertEqual(caught.exception.code, "form_expired")
        self.assertEqual(RecetaMedica.objects.count(), 1)

    def test_rollback_detail_failure_does_not_consume_grant_or_persist_recipe_m2m_or_audit(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        body = self.payload(request)
        before = self.snapshot()
        with patch("clinica.views._guardar_detalles_receta", side_effect=RuntimeError("synthetic transaction failure")):
            with self.assertRaises(RuntimeError):
                recipes.submit(request, body, patient.pk)
        self.assertEqual(before, self.snapshot())
        grant = next(item for item in Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()[mutations.SESSION_KEY]
                     if item["key"] == body["submission_key"])
        self.assertNotIn("result_id", grant)
        recipes.submit(request, body, patient.pk)
        self.assertEqual(RecetaMedica.objects.count(), 1)

    def test_revoked_permission_blocks_even_success_receipt_replay(self):
        actor = self.actor(puede_crear_recetas=True)
        request, patient = self.request(actor=actor), self.patients["hospital_mia"]
        body = self.payload(request)
        recipes.submit(request, body, patient.pk)
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_crear_recetas=False)
        with self.assertRaises(PermissionDenied):
            recipes.submit(request, body, patient.pk)
        self.assertEqual(RecetaMedica.objects.count(), 1)

    def test_options_are_paged_scoped_and_templates_explicitly_read_only(self):
        request, patient = self.request("medical_spa"), self.patients["medical_spa"]
        Producto.objects.bulk_create([Producto(empresa=self.companies["medical_spa"], nombre=f"Paging RX {i:03}", codigo=f"RX-P-{i}", precio=10) for i in range(61)])
        first = recipes.options(request, patient.pk, "producto", "Paging RX", page_size=25)
        second = recipes.options(request, patient.pk, "producto", "Paging RX", page=2, page_size=25)
        self.assertEqual((len(first["data"]["items"]), first["meta"]["total"], first["meta"]["next_page"]), (25, 61, 2))
        self.assertFalse({item["id"] for item in first["data"]["items"]} & {item["id"] for item in second["data"]["items"]})
        template = PlantillaReceta.objects.create(empresa=request.empresa_erp, nombre="Plantilla explícita sintética", diagnostico="Diagnóstico de plantilla", indicaciones_generales="Instrucciones plantilla")
        PlantillaRecetaDetalle.objects.create(plantilla=template, producto=self.product, cantidad="Cantidad plantilla")
        before = self.snapshot()
        listing = recipes.options(request, patient.pk, "plantilla")
        copied = recipes.template_detail(request, patient.pk, template.pk)["data"]
        self.assertEqual([row["id"] for row in listing["data"]["items"]], [template.pk])
        self.assertEqual(copied["medications"][0]["producto_id"], self.product.pk)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(RecetaMedica.objects.exists())
        with self.assertRaises(ValueError):
            recipes.options(request, patient.pk, "producto", page_size=51)

    def test_foreign_or_poisoned_template_and_inactive_manual_are_not_options(self):
        from django.http import Http404
        request, patient = self.request("medical_spa"), self.patients["medical_spa"]
        foreign = PlantillaReceta.objects.create(empresa=self.hospital, nombre="Plantilla ajena sintética")
        poisoned = PlantillaReceta.objects.create(empresa=request.empresa_erp, nombre="Plantilla importada inválida")
        PlantillaRecetaDetalle.objects.create(plantilla=poisoned, producto=self.foreign_product)
        self.manual("hospital_mia")
        self.manual("medical_spa", activo=False)
        valid = self.manual("medical_spa")
        self.assertEqual(recipes.options(request, patient.pk, "plantilla")["meta"]["total"], 0)
        self.assertEqual([item["id"] for item in recipes.options(request, patient.pk, "manual")["data"]["items"]], [valid.pk])
        for template in (foreign, poisoned):
            with self.assertRaises(Http404):
                recipes.template_detail(request, patient.pk, template.pk)

    def test_manual_metadata_requires_existing_read_manual_permission_no_storage_urls(self):
        recipe = self.recipe()
        manual = self.manual()
        recipe.manuales.add(manual)
        reader = self.request(actor=self.actor(puede_ver_recetas=True))
        self.assertEqual(recipes.detail(reader, self.patients["hospital_mia"].pk, recipe.pk)["data"]["manuals"], [])
        allowed = self.request(actor=self.actor(puede_ver_recetas=True, puede_ver_manuales_pdf=True))
        detail = recipes.detail(allowed, self.patients["hospital_mia"].pk, recipe.pk)["data"]
        self.assertEqual(detail["manuals"], [{"id": manual.pk, "label": manual.titulo}])
        self.assertNotIn("synthetic-private.pdf", str(detail))

    def test_pdf_uses_original_generator_permission_limited_projection_and_generic_filename(self):
        recipe, patient = self.recipe(), self.patients["hospital_mia"]
        request = self.request(actor=self.actor(puede_enviar_recetas=True))
        with patch.object(recipes, "_generar_receta_pdf_bytes", return_value=b"%PDF-synthetic") as generator:
            response = recipes.pdf(request, patient.pk, recipe.pk)
        self.assertEqual(generator.call_args.args[:2], (self.hospital, patient))
        self.assertIn("ocultar_datos_paciente", generator.call_args.kwargs)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="recipe-{recipe.pk}.pdf"')
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.content, b"%PDF-synthetic")

    def test_save_audit_uses_selected_company_actor_and_original_manual_text(self):
        request = self.request("serviciosmedicos")
        request.method = "POST"
        token = set_audit_request(request)
        try:
            recipe = self.create(request)
        finally:
            reset_audit_request(token)
        record = RegistroAuditoria.objects.get(modelo="recetamedica", objeto_id=str(recipe.pk), accion="crear")
        self.assertEqual((record.usuario_id, record.empresa_id), (self.admin.pk, self.companies["serviciosmedicos"].pk))
        self.assertEqual(recipe.detalles_medicamentos.get().indicaciones, "Indicaciones escritas")
