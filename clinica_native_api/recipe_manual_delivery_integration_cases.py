"""Approved-policy HTTP recipe/manual QA; synthetic SQLite and mocked network.

Explicit module only: public baseline intentionally lacks the private policy.
"""
import base64
import gzip
import json
import os
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.sessions.models import Session
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica import views as original
from clinica.models import EnvioManualPDF, ManualReceta, Paciente, ProfesionalSalud, RecetaMedica
from core.models import ConfiguracionAvanzadaEmpresa, RolSistema, Usuario
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError

from . import clinical_delivery, device_integration_cases as fixture


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True,
    ACCESS_PUBLIC_BASE_URL="https://clinical.example.com", PUBLIC_BASE_URL="https://clinical.example.com",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ApprovedRecipeManualDeliveryCases(TransactionTestCase):
    activate = fixture.ApprovedDevicePolicyIntegrationTests.activate
    approve = fixture.ApprovedDevicePolicyIntegrationTests.approve
    login = fixture.ApprovedDevicePolicyIntegrationTests.login
    get_data = fixture.ApprovedDevicePolicyIntegrationTests.get_data

    def setUp(self):
        fixture.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(type(self))
        media = TemporaryDirectory(prefix="dv-native-delivery-http-")
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.patients, self.recipes, self.manuals = {}, {}, {}
        for index, (slug, company) in enumerate(self.companies.items()):
            ConfiguracionAvanzadaEmpresa.objects.create(empresa=company, manuales_pdf_habilitados=True)
            ConfiguracionCRM.objects.create(empresa=company, whatsapp_activo=True,
                whatsapp_token="PRIVATE-SYNTHETIC-TOKEN", whatsapp_phone_number_id="PRIVATE-SYNTHETIC-PHONE-ID")
            patient = Paciente.objects.get(empresa=company)
            patient.correo, patient.whatsapp = f"synthetic-{index}@example.com", "50499887766"
            patient.save()
            professional = ProfesionalSalud.objects.create(empresa=company, nombre="Profesional sintético")
            recipe = RecetaMedica.objects.create(empresa=company, paciente=patient, profesional=professional,
                diagnostico="Diagnóstico sintético", creada_por=self.user)
            manuals = [ManualReceta.objects.create(empresa=company, titulo=f"Manual sintético {order}", creado_por=self.user,
                archivo=SimpleUploadedFile(f"manual-{index}-{order}.pdf", b"%PDF-SYNTHETIC", content_type="application/pdf")) for order in range(2)]
            recipe.manuales.add(*manuals)
            self.patients[slug], self.recipes[slug], self.manuals[slug] = patient, recipe, manuals
        self.active_token = None
        self.pdf_guard = patch.object(original, "_generar_receta_pdf_bytes", return_value=b"%PDF-SYNTHETIC")
        self.pdf = self.pdf_guard.start()
        self.addCleanup(self.pdf_guard.stop)
        self.upload_guard = patch.object(original, "subir_documento_whatsapp", side_effect=self.upload)
        self.upload_mock = self.upload_guard.start()
        self.addCleanup(self.upload_guard.stop)
        self.send_guard = patch.object(original, "enviar_documento_whatsapp", side_effect=self.send)
        self.send_mock = self.send_guard.start()
        self.addCleanup(self.send_guard.stop)

    def token(self, slug="hospital_mia", **extra):
        response = self.login(self.companies[slug], **extra)
        self.assertEqual(response.status_code, 200, response.content)
        self.active_token = response.json()["token"]
        return self.active_token

    def read(self, token, path):
        response = self.get_data(token, path)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def path(self, kind, channel="correo", suffix="", slug="hospital_mia", **changes):
        params = {"patient_id": self.patients[slug].pk}
        if kind == "recipe":
            params["record_id"] = self.recipes[slug].pk
        else:
            params["manual_ids"] = ",".join(str(item.pk) for item in sorted(self.manuals[slug], key=lambda item: item.pk))
        params.update(changes)
        return f"delivery/{kind}/{channel}/" + suffix + "?" + urlencode(params)

    def post(self, token, path, schema, fields=None):
        payload = {"fields": {"confirm": True} if fields is None else fields,
            "revision": schema["revision"], "submission_key": schema["submission_key"]}
        return self.client.post("/api/clinica/mobile/v1/" + path, json.dumps(payload), content_type="application/json",
            secure=True, HTTP_AUTHORIZATION=f"Bearer {token}")

    def pure(self, callback):
        with CaptureQueriesContext(connection) as capture:
            result = callback()
        writes = [item["sql"] for item in capture if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER|REPLACE|DROP)\b", item["sql"], re.I)
            and "django_session" not in item["sql"]]
        self.assertEqual(writes, [])
        return result

    def claims(self):
        return Session.objects.get(pk=self.active_token[4:]).get_decoded()[clinical_delivery.SESSION_KEY]

    def unknown_committed(self):
        self.assertFalse(connection.in_atomic_block)
        self.assertEqual(self.claims()[-1]["status"], "unknown")

    def upload(self, *args, **kwargs):
        self.unknown_committed()
        return "PRIVATE-SYNTHETIC-MEDIA"

    def send(self, *args, **kwargs):
        self.unknown_committed()

    @staticmethod
    def sanitized(value):
        if isinstance(value, dict):
            return {key: ("0" * 64 if key == "revision" else "0" * 32 if key == "submission_key" else
                "Mensaje sintético preparado sin enlaces utilizables" if key == "prepared_text" else
                ApprovedRecipeManualDeliveryCases.sanitized(item)) for key, item in value.items()}
        if isinstance(value, list):
            return [ApprovedRecipeManualDeliveryCases.sanitized(item) for item in value]
        return value

    def export_outcome_wire(self, marker, value):
        if os.environ.get("CLINICA_NATIVE_EXPORT_RECIPE_MANUAL_DELIVERY_WIRE") != "1":
            return
        raw = json.dumps(self.sanitized(value), ensure_ascii=False, separators=(",", ":"))
        for forbidden in ('"token"', '"password"', '"device_credential"', 'PRIVATE-', "https://clinical.example.com/", "testserver"):
            self.assertNotIn(forbidden, raw)
        print(marker + "=" + base64.b64encode(gzip.compress(raw.encode(), mtime=0)).decode())

    def test_four_company_original_delivery_http_and_actual_wire(self):
        corpus = {}
        for slug in self.companies:
            token = self.token(slug)
            vector = {"bootstrap": self.read(token, "bootstrap/")}
            for kind in ("recipe", "manuals"):
                schema = self.pure(lambda: self.read(token, self.path(kind, "whatsapp", "form/", slug)))
                before = EnvioManualPDF.objects.count()
                first = self.post(token, self.path(kind, "whatsapp", slug=slug), schema["data"])
                self.assertEqual(first.status_code, 200, first.content)
                self.assertEqual(first.json()["data"]["status"], "sent")
                calls = self.send_mock.call_count
                replay = self.post(token, self.path(kind, "whatsapp", slug=slug), schema["data"])
                self.assertEqual(replay.json(), first.json())
                self.assertEqual(self.send_mock.call_count, calls)
                self.assertEqual(EnvioManualPDF.objects.count(), before + int(kind == "manuals"))
                vector[kind] = {"form": schema, "result": first.json(), "replay": replay.json(),
                    "status": self.read(token, self.path(kind, "whatsapp", "status/", slug))}
            vector["history"] = self.pure(lambda: self.read(token, "delivery/manuals/history/"))
            vector["manual_options"] = self.pure(lambda: self.read(token, "delivery/manuals/options/?field=document"))
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_RECIPE_MANUAL_DELIVERY_WIRE") == "1":
            raw = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', 'PRIVATE-', 'prepared_text'):
                self.assertNotIn(forbidden, raw)
            print("NATIVE_SYNTHETIC_RECIPE_MANUAL_DELIVERY_WIRE=" + base64.b64encode(gzip.compress(raw.encode(), mtime=0)).decode())

    def test_manual_partial_and_prepared_never_resend_or_reconstruct_links(self):
        token = self.token()
        with override_settings(ACCESS_PUBLIC_BASE_URL="", PUBLIC_BASE_URL=""):
            path = self.path("manuals").replace("delivery/manuals/correo/", "delivery/manuals/channels/")
            available = self.pure(lambda: self.read(token, path))["data"]["channels"]
            self.assertEqual({item["value"] for item in available}, {"correo", "whatsapp"})
        self.send_mock.side_effect = [None, WhatsAppAPIError("PRIVATE-PROVIDER-ERROR")]
        partial_form = self.read(token, self.path("manuals", "whatsapp", "form/"))
        schema = partial_form["data"]
        first = self.post(token, self.path("manuals", "whatsapp"), schema)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual((first.json()["data"]["status"], first.json()["data"]["accepted_count"]), ("partial", 1))
        partial_replay = self.post(token, self.path("manuals", "whatsapp"), schema)
        self.assertEqual(partial_replay.json(), first.json())
        self.assertEqual(self.send_mock.call_count, 2)
        self.assertNotIn("PRIVATE", EnvioManualPDF.objects.get().detalle_error)
        prepared_form = self.pure(lambda: self.read(token, self.path("manuals", "whatsapp_manual", "form/")))
        schema = prepared_form["data"]
        prepared = self.post(token, self.path("manuals", "whatsapp_manual"), schema)
        self.assertEqual(prepared.status_code, 200, prepared.content)
        self.assertEqual(prepared.json()["data"]["status"], "prepared")
        text = prepared.json()["data"]["prepared_text"]
        self.assertIn("https://clinical.example.com/", text)
        replay = self.post(token, self.path("manuals", "whatsapp_manual"), schema)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertNotIn("prepared_text", replay.json()["data"])
        self.assertNotIn(text, json.dumps(self.claims()))
        self.assertNotIn("clinical.example.com", json.dumps(self.claims()))
        self.assertEqual(self.send_mock.call_count, 2)
        self.export_outcome_wire("NATIVE_SYNTHETIC_RECIPE_MANUAL_DELIVERY_OUTCOMES_WIRE", {
            "partial": {"form": partial_form, "result": first.json(), "replay": partial_replay.json()},
            "prepared": {"form": prepared_form, "result": prepared.json(), "replay": replay.json()}})

    def test_original_send_only_roles_keep_limited_contacts_without_new_directories(self):
        role = RolSistema.objects.create(nombre="Envío sintético", codigo="native-delivery-send-only", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_enviar_recetas=True, puede_enviar_manuales_pdf=True)
        Usuario.objects.filter(pk=self.user.pk).update(es_administrador_empresa=False, rol_sistema=role)
        token = self.token()
        bootstrap = self.read(token, "bootstrap/")
        self.assertTrue(bootstrap["capabilities"]["clinical_delivery_recipe"])
        self.assertTrue(bootstrap["capabilities"]["clinical_delivery_manuals"])
        self.assertFalse(bootstrap["capabilities"]["clinical_delivery_manuals_history"])
        schema = self.read(token, self.path("recipe", "correo", "form/"))["data"]
        self.assertTrue(schema["recipient"]["masked"])
        for path in ("delivery/recipe/options/?field=document&patient_id=" + str(self.patients["hospital_mia"].pk),
                "delivery/manuals/options/?field=patient", "delivery/manuals/history/"):
            self.assertEqual(self.get_data(token, path).status_code, 403)
        self.assertTrue(self.read(token, "delivery/manuals/options/?field=document")["data"]["items"])
        saved = self.post(token, self.path("recipe"), schema)
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["data"]["status"], "sent")

    def test_smtp_zero_acknowledgement_is_unknown_and_never_retried(self):
        token = self.token()
        corpus = {}
        with patch.object(original.EmailMultiAlternatives, "send", return_value=0) as smtp:
            for kind in ("recipe", "manuals"):
                form_response = self.read(token, self.path(kind, "correo", "form/"))
                schema = form_response["data"]
                first = self.post(token, self.path(kind), schema)
                self.assertEqual(first.status_code, 200, first.content)
                self.assertEqual((first.json()["data"]["status"], first.json()["data"]["accepted_count"]), ("unknown", 0))
                calls = smtp.call_count
                replay = self.post(token, self.path(kind), schema)
                self.assertEqual(replay.json(), first.json())
                self.assertEqual(smtp.call_count, calls)
                self.assertEqual(self.get_data(token, self.path(kind, "correo", "form/")).status_code, 409)
                corpus[kind] = {"form": form_response, "result": first.json(), "replay": replay.json()}
        self.assertEqual(EnvioManualPDF.objects.get().estado, "fallido")
        self.export_outcome_wire("NATIVE_SYNTHETIC_RECIPE_MANUAL_DELIVERY_ZEROACK_WIRE", corpus)

    def test_foreign_scope_and_revoked_original_action_fail_before_provider(self):
        token = self.token()
        foreign = self.manuals["medical_spa"][0]
        rejected = self.get_data(token, self.path("manuals", "correo", "form/", manual_ids=str(foreign.pk)))
        self.assertEqual(rejected.status_code, 404)
        schema = self.read(token, self.path("recipe", "whatsapp", "form/"))["data"]
        role = RolSistema.objects.create(nombre="Lectura sintética", codigo="native-delivery-read-only", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_ver_recetas=True, solo_lectura_clinica=True)
        Usuario.objects.filter(pk=self.user.pk).update(es_administrador_empresa=False, rol_sistema=role)
        denied = self.post(token, self.path("recipe", "whatsapp"), schema)
        self.assertEqual(denied.status_code, 403, denied.content)
        self.assertEqual(EnvioManualPDF.objects.count(), 0)
        self.pdf.assert_not_called()
        self.send_mock.assert_not_called()
        self.upload_mock.assert_not_called()
