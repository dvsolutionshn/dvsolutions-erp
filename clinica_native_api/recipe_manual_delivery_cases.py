"""Synthetic original-domain parity; all provider transports are mocked."""
import json
from pathlib import Path
from unittest.mock import patch

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica import test_mobile_recipes as fixture, views as original
from clinica.models import EnvioManualPDF, ManualReceta, Paciente, RecetaMedica
from core.models import RolSistema, Usuario, UsuarioEmpresaPermiso
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError

from . import recipe_manual_delivery as api
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, PUBLIC_BASE_URL="https://clinical.example.com",
    ACCESS_PUBLIC_BASE_URL="", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class NativeRecipeManualDeliveryTests(TransactionTestCase):
    manual = fixture.MobileRecipesIntegrationTests.manual
    asignar_rol = fixture.MobileRecipesIntegrationTests.asignar_rol

    def setUp(self):
        fixture.MobileRecipesIntegrationTests.setUpTestData.__func__(type(self))
        fixture.MobileRecipesIntegrationTests.setUp(self)
        self.rol.puede_enviar_manuales_pdf = True
        self.rol.puede_ver_manuales_pdf = True
        self.rol.save()
        self.crm = ConfiguracionCRM.objects.create(empresa=self.empresa, whatsapp_activo=True,
            whatsapp_token="SYNTHETIC-PRIVATE-TOKEN", whatsapp_phone_number_id="SYNTHETIC-PRIVATE-PHONE")
        self.one = self.manual(titulo="A manual")
        self.two = self.manual(titulo="B manual")
        self.receta.manuales.add(self.one, self.two)
        self.pdf = patch.object(original, "_generar_receta_pdf_bytes", return_value=b"%PDF-SYNTHETIC")
        self.pdf_mock = self.pdf.start()
        self.addCleanup(self.pdf.stop)
        self.upload = patch.object(original, "subir_documento_whatsapp", return_value="SYNTHETIC-MEDIA")
        self.upload_mock = self.upload.start()
        self.addCleanup(self.upload.stop)
        self.send = patch.object(original, "enviar_documento_whatsapp")
        self.send_mock = self.send.start()
        self.addCleanup(self.send.stop)

    def request(self, company=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/delivery/", secure=True, HTTP_HOST="testserver")
        request.user = Usuario.objects.get(pk=self.usuario.pk)
        request.empresa_erp = company or self.empresa
        return request

    def scope(self, kind="recipe", channel="correo", **changes):
        result = {"kind": kind, "patient_id": self.paciente.pk,
            "record_id": self.receta.pk if kind == "recipe" else None,
            "manual_ids": [] if kind == "recipe" else sorted([self.one.pk, self.two.pk]), "channel": channel}
        result.update(changes)
        return result

    def execute(self, scope):
        current = api.context(self.request(), scope)
        return api.perform(current, api.validate_fields(current, {"confirm": True}))

    def test_four_company_recipe_readiness_is_pure_and_uses_original_guards(self):
        for company in self.empresas.values():
            with self.subTest(company=company.slug):
                scope = self.scope(patient_id=self.pacientes[company.slug].pk, record_id=self.recetas[company.slug].pk)
                with CaptureQueriesContext(connection) as queries:
                    current = api.context(self.request(company), scope)
                    api.describe(current)
                    api.revision(current.request, current)
                    api.choices(current.request, "recipe", "document", current.patient.pk)
                self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in queries))
        self.assertEqual(EnvioManualPDF.objects.count(), 0)
        self.pdf_mock.assert_not_called()
        self.send_mock.assert_not_called()

    def test_recipe_email_uses_full_original_pdf_and_all_manuals(self):
        result = self.execute(self.scope())
        self.assertEqual((result["status"], result["accepted_count"]), ("sent", 3))
        self.assertTrue(all(item["status"] == "sent" for item in result["items"]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.paciente.correo])
        self.assertEqual(len(mail.outbox[0].attachments), 3)
        self.pdf_mock.assert_called_once()
        self.assertEqual(self.pdf_mock.call_args.kwargs, {})
        self.assertEqual(EnvioManualPDF.objects.count(), 0)

    def test_recipe_whatsapp_partial_is_ordered_without_false_success(self):
        self.send_mock.side_effect = [None, WhatsAppAPIError("PRIVATE-PROVIDER-DETAIL")]
        result = self.execute(self.scope(channel="whatsapp"))
        self.assertEqual((result["status"], result["accepted_count"]), ("partial", 1))
        self.assertEqual(result["items"][0], {"key": f"recipe:{self.receta.pk}", "status": "sent"})
        self.assertTrue(all(item["status"] == "unknown" for item in result["items"][1:]))
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(self.send_mock.call_args_list[0].args[1], self.paciente.whatsapp)

    def test_manual_email_preserves_original_history_and_fixed_recipient(self):
        result = self.execute(self.scope("manuals"))
        saved = EnvioManualPDF.objects.get()
        self.assertEqual((result["status"], result["accepted_count"]), ("sent", 2))
        self.assertEqual((saved.empresa_id, saved.paciente_id, saved.enviado_por_id),
            (self.empresa.pk, self.paciente.pk, self.usuario.pk))
        self.assertEqual((saved.canal, saved.estado, saved.destinatario), ("correo", "enviado", self.paciente.correo))
        self.assertEqual(set(saved.manuales.values_list("pk", flat=True)), {self.one.pk, self.two.pk})

    def test_smtp_zero_acknowledgement_is_unknown_never_false_sent(self):
        with patch.object(original.EmailMultiAlternatives, "send", return_value=0):
            for kind in ("recipe", "manuals"):
                result = self.execute(self.scope(kind))
                self.assertEqual((result["status"], result["accepted_count"]), ("unknown", 0))
                self.assertTrue(all(item["status"] == "unknown" for item in result["items"]))
        self.assertEqual(EnvioManualPDF.objects.get().estado, "fallido")

    def test_manual_whatsapp_partial_preserves_original_error_history_only(self):
        self.send_mock.side_effect = [None, WhatsAppAPIError("PRIVATE-PROVIDER-DETAIL")]
        result = self.execute(self.scope("manuals", "whatsapp"))
        saved = EnvioManualPDF.objects.get()
        self.assertEqual((result["status"], result["accepted_count"]), ("partial", 1))
        self.assertEqual(saved.estado, "parcial")
        self.assertNotIn("PRIVATE", saved.detalle_error)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(self.send_mock.call_count, 2)

    def test_prepared_manual_links_use_canonical_origin_and_create_no_send(self):
        current = api.context(self.request(), self.scope("manuals", "whatsapp_manual"))
        self.assertEqual(EnvioManualPDF.objects.count(), 0)
        result = api.perform(current, api.validate_fields(current, {}))
        self.assertEqual((result["status"], result["accepted_count"]), ("prepared", 0))
        self.assertIn("https://clinical.example.com/", result["prepared_text"])
        self.assertNotIn("testserver", result["prepared_text"])
        self.assertEqual(EnvioManualPDF.objects.get().estado, "preparado")
        self.send_mock.assert_not_called()
        self.upload_mock.assert_not_called()
        self.assertTrue(all(item["status"] == "prepared" for item in result["items"]))

    def test_missing_public_origin_is_only_an_unavailable_prepared_channel(self):
        with override_settings(ACCESS_PUBLIC_BASE_URL="", PUBLIC_BASE_URL=""):
            with self.assertRaises(APIError) as error:
                api.context(self.request(), self.scope("manuals", "whatsapp_manual"))
            self.assertEqual((error.exception.code, error.exception.status), ("delivery_unavailable", 409))
            api.context(self.request(), self.scope("manuals", "correo"))
            api.context(self.request(), self.scope("manuals", "whatsapp"))
        self.assertEqual(EnvioManualPDF.objects.count(), 0)
        self.send_mock.assert_not_called()

    def test_send_only_role_does_not_gain_patient_recipe_history_directories(self):
        self.asignar_rol(puede_enviar_recetas=True, puede_enviar_manuales_pdf=True)
        request = self.request()
        recipe = api.context(request, self.scope())
        self.assertTrue(api.describe(recipe)["recipient"]["masked"])
        for kind, field in (("recipe", "patient"), ("manuals", "patient"), ("recipe", "document")):
            with self.assertRaises(PermissionDenied):
                api.choices(request, kind, field, self.paciente.pk)
        with self.assertRaises(PermissionDenied):
            api.history(request)
        choices = api.choices(request, "manuals", "document")
        self.assertTrue(choices["data"]["items"])
        self.assertEqual(set(choices["data"]["items"][0]), {"id", "label"})
        manual = api.context(request, self.scope("manuals"))
        self.assertEqual(api.describe(manual)["patient"]["name"], "Paciente seleccionado")
        self.assertTrue(api.describe(manual)["recipient"]["masked"])

    def test_current_revision_and_authorization_are_rechecked_before_transport(self):
        current = api.context(self.request(), self.scope())
        old_revision = api.revision(current.request, current)
        Paciente.objects.filter(pk=self.paciente.pk).update(correo="changed@example.com")
        fresh = api.context(self.request(), self.scope())
        self.assertNotEqual(old_revision, api.revision(fresh.request, fresh))
        with self.assertRaises(APIError):
            api.perform(current, {"recipient": current.recipient})
        self.pdf_mock.assert_not_called()
        self.assertEqual(EnvioManualPDF.objects.count(), 0)

    def test_legacy_send_only_preserves_original_manual_recipient_without_exposing_it(self):
        role = RolSistema.objects.create(nombre="Legado sintético", codigo="native-manual-legacy-send",
            puede_expediente_clinico=True)
        UsuarioEmpresaPermiso.objects.update_or_create(usuario=self.usuario, empresa=self.empresa,
            defaults={"rol_sistema": role})
        current = api.context(self.request(), self.scope("manuals", "whatsapp_manual"))
        self.assertEqual(current.recipient, original.apply_phone_prefix(self.paciente.whatsapp, self.paciente.prefijo_telefono))
        self.assertTrue(api.describe(current)["recipient"]["masked"])
        self.assertNotIn(current.recipient, api.describe(current)["recipient"]["display"])

    def test_foreign_relations_are_rejected_before_projection_or_renderer(self):
        foreign = self.manual(empresa=self.empresas["luque_aestetic"], titulo="PRIVATE-FOREIGN")
        with self.assertRaises(Http404):
            api.context(self.request(), self.scope("manuals", manual_ids=[foreign.pk]))
        self.receta.manuales.add(foreign)
        with self.assertRaises(Http404):
            api.context(self.request(), self.scope())
        self.pdf_mock.assert_not_called()
        self.send_mock.assert_not_called()

    def test_closed_scope_fields_confirmation_and_bounds(self):
        for bad in (self.scope(extra=True), self.scope(patient_id=True), self.scope(manual_ids=[self.one.pk]),
                self.scope("manuals", manual_ids=[self.one.pk, self.one.pk]),
                self.scope("manuals", manual_ids=list(range(1, 82))), self.scope(channel="email")):
            with self.assertRaises(APIError):
                api.context(self.request(), bad)
        current = api.context(self.request(), self.scope())
        for fields in ({"email": "override@example.com"}, {"confirm": 1}, {"confirm": True, "telefono": "99999999"}):
            with self.assertRaises(APIError):
                api.validate_fields(current, fields)
        with transaction.atomic(), self.assertRaises(RuntimeError):
            api.perform(current, {"recipient": current.recipient})

    def test_unavailable_transport_and_files_do_not_create_original_history(self):
        self.crm.whatsapp_activo = False
        self.crm.save()
        with self.assertRaises(APIError):
            api.context(self.request(), self.scope("manuals", "whatsapp"))
        Path(self.one.archivo.path).unlink()
        with self.assertRaises((APIError, PermissionDenied)):
            api.context(self.request(), self.scope("manuals"))
        self.assertEqual(EnvioManualPDF.objects.count(), 0)
        self.pdf_mock.assert_not_called()
        self.send_mock.assert_not_called()

    def test_history_is_read_only_original_guard_and_strips_sensitive_fields(self):
        self.execute(self.scope("manuals"))
        saved = EnvioManualPDF.objects.get()
        saved.detalle_error = "PRIVATE-ERROR-CONTACT-URL"
        saved.save()
        self.asignar_rol(puede_ver_manuales_pdf=True, solo_lectura_clinica=True)
        request = self.request()
        self.assertFalse(api.permissions(request)["clinical_delivery_manuals"])
        self.assertTrue(api.permissions(request)["clinical_delivery_manuals_history"])
        with CaptureQueriesContext(connection) as queries:
            result = api.history(request, self.paciente.pk)
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in queries))
        item = result["data"]["items"][0]
        self.assertEqual(set(item), {"id", "date", "channel", "state", "documents"})
        self.assertEqual(set(item["documents"][0]), {"key", "label"})
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn(self.paciente.correo, json.dumps(result))
