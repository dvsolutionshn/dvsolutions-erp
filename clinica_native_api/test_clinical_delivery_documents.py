"""Synthetic original-document delivery; providers are always mocked."""

import re
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica import test_mobile_gastos_adicionales as fixture
from clinica import views as pre_original, views_gastos_adicionales as expense_original
from clinica.models import CitaClinica, GastoAdicional, LineaGastoAdicional, PreconsultaClinica
from core.models import EmpresaModulo, RolSistema, Usuario
from crm.models import ConfiguracionCRM
from facturacion.models import ConfiguracionFacturacionEmpresa

from . import clinical_delivery_documents as api, clinical_expenses
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, ACCESS_PUBLIC_BASE_URL="", PUBLIC_BASE_URL="https://clinic.example")
class NativeClinicalDeliveryDocumentTests(TransactionTestCase):
    def setUp(self):
        fixture.MobileGastosAdicionalesIntegrationTests.setUpTestData.__func__(type(self))
        self.admin = Usuario.objects.create_superuser(username="delivery-doc-admin", password=None, empresa=self.empresa)
        self.admin.empresas_acceso.add(*self.empresas.values())
        self.records, self.configs = {}, {}
        for slug, company in self.empresas.items():
            ConfiguracionFacturacionEmpresa.objects.update_or_create(empresa=company,
                defaults={"precios_incluyen_impuesto": slug != "hospital_mia"})
            self.configs[slug] = ConfiguracionCRM.objects.create(empresa=company, whatsapp_activo=True,
                whatsapp_token="PRIVATE-QA-PROVIDER-TOKEN", whatsapp_phone_number_id="PRIVATE-QA-PHONE-ID",
                whatsapp_plantilla_preconsulta="preconsulta_original_qa")
            row = GastoAdicional.objects.create(empresa=company, paciente=self.pacientes[slug],
                profesional=self.profesionales[slug], creado_por=self.admin, tipo_cirugia="rinoplastia")
            LineaGastoAdicional.objects.create(gasto=row, producto=self.producto, descripcion="Documento sintético QA",
                cantidad="1.00", precio_unitario="115.00")
            row.calcular_totales()
            row.save(update_fields=["subtotal", "total"])
            self.records[slug] = row
        self.serial = 0
        self.paths = []
        for name in ("subir_documento_whatsapp", "enviar_documento_whatsapp"):
            guard = patch.object(expense_original, name)
            setattr(self, name, guard.start())
            self.addCleanup(guard.stop)
        for name, target in (("pdf", "clinica.views_gastos_adicionales.generar_pdf_bytes"),
                ("mail", "django.core.mail.EmailMultiAlternatives.send"),
                ("template", "clinica.views.enviar_plantilla_preconsulta_whatsapp")):
            guard = patch(target, autospec=True) if name == "mail" else patch(target)
            setattr(self, name, guard.start())
            self.addCleanup(guard.stop)
        self.pdf.return_value = b"%PDF-PRIVATE-QA-DOCUMENT"
        self.mail.return_value = 1
        self.subir_documento_whatsapp.side_effect = self.upload

    def upload(self, config, path, content_type):
        self.assertFalse(connection.in_atomic_block)
        self.assertEqual(Path(path).read_bytes(), b"%PDF-PRIVATE-QA-DOCUMENT")
        self.assertEqual(content_type, "application/pdf")
        self.paths.append(Path(path))
        return "PRIVATE-QA-MEDIA-ID"

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().post("/api/clinica/mobile/v1/delivery/", secure=True)
        request.user, request.empresa_erp = actor or self.admin, self.empresas[slug]
        request.clinica_native_check_source = lambda company: True
        return request

    def actor(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(nombre="Delivery QA", codigo=f"delivery-doc-{self.serial}",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f"delivery-doc-{self.serial}", empresa=self.empresa, rol_sistema=role)
        user.empresas_acceso.add(*self.empresas.values())
        return user

    def scope(self, slug="hospital_mia", *, kind="expense", channel="whatsapp", record=None):
        return {"kind": kind, "patient_id": self.pacientes[slug].pk,
            "record_id": (record or self.records[slug]).pk, "manual_ids": [], "channel": channel}

    def invitation(self, slug="hospital_mia", delegated=False, tipo="evaluacion_integral"):
        row, token = pre_original._crear_preconsulta_enlace(self.empresas[slug], self.pacientes[slug],
            self.admin, tipo, None, delegated)
        return row, "https://clinic.example" + reverse("clinica_preconsulta_publica", args=[token])

    def assert_no_provider(self):
        for provider in (self.pdf, self.mail, self.template, self.subir_documento_whatsapp, self.enviar_documento_whatsapp):
            provider.assert_not_called()

    def test_four_company_forms_and_descriptors_are_read_only_without_pdf_or_configuration_repair(self):
        for slug in self.empresas:
            invitation, _link = self.invitation(slug)
            before = {model._meta.label_lower: model._base_manager.count() for model in apps.get_models()}
            with CaptureQueriesContext(connection) as captured:
                for kind, record, channel in (("preconsultation", invitation, "whatsapp"),
                        ("expense", self.records[slug], "whatsapp"), ("expense", self.records[slug], "correo")):
                    current = api.context(self.request(slug), self.scope(slug, kind=kind, channel=channel, record=record))
                    schema, descriptor = api.form(current), api.describe(current)
                    self.assertIn("confirm", schema.fields)
                    self.assertFalse(schema.initial["confirm"])
                    self.assertNotIn("enlace_publico", descriptor)
                    self.assertEqual(descriptor["patient"]["id"], self.pacientes[slug].pk)
                    self.assertEqual(len(api.revision(current.request, current)), 64)
            self.assertEqual(before, {model._meta.label_lower: model._base_manager.count() for model in apps.get_models()})
            self.assertFalse([query["sql"] for query in captured if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER)", query["sql"], re.I)])
        self.assert_no_provider()

    def test_existing_preconsultation_uses_original_template_and_does_not_generate_revoke_or_increment_attempts(self):
        row, link = self.invitation()
        current = api.context(self.request(), self.scope(kind="preconsultation", record=row))
        before = list(PreconsultaClinica.objects.values())
        prepared = api.validate_fields(current, {"enlace_publico": link, "confirm": True})
        with patch.object(pre_original, "_crear_preconsulta_enlace", side_effect=AssertionError("No regeneration")):
            result = api.perform(current, prepared)
        self.assertEqual(result, {"status": "sent", "accepted_count": 1,
            "items": [{"key": f"preconsultation:{row.pk}", "status": "sent"}]})
        self.template.assert_called_once_with(self.configs["hospital_mia"], self.paciente.whatsapp,
            paciente=self.paciente.nombre, tipo_preconsulta=row.get_tipo_display(), enlace=link)
        self.assertEqual(before, list(PreconsultaClinica.objects.values()))
        self.pdf.assert_not_called()

    def test_expense_whatsapp_original_pdf_upload_caption_override_and_temporary_cleanup(self):
        current = api.context(self.request(), self.scope())
        prepared = api.validate_fields(current, {"telefono": "8888-7777", "confirm": True})
        self.assertEqual(prepared["recipient"], "50488887777")
        self.assertEqual(api.describe(current, prepared)["recipient"], {"display": "50488887777", "masked": False})
        result = api.perform(current, prepared)
        self.assertEqual(result["accepted_count"], 1)
        row = self.records["hospital_mia"]
        self.pdf.assert_called_once_with(self.empresa, row)
        self.enviar_documento_whatsapp.assert_called_once_with(self.configs["hospital_mia"], "50488887777",
            "PRIVATE-QA-MEDIA-ID", f"{row.numero}.pdf", caption=f"{self.empresa.nombre} le comparte sus Gastos Adicionales {row.numero}.")
        self.assertTrue(self.paths)
        self.assertTrue(all(not path.exists() for path in self.paths))
        self.mail.assert_not_called()

    def test_expense_mail_original_subject_body_attachment_override_and_no_confirmation_is_error(self):
        current = api.context(self.request(), self.scope(channel="correo"))
        prepared = api.validate_fields(current, {"email": "override@example.test"})
        result = api.perform(current, prepared)
        self.assertEqual(result["status"], "sent")
        message = self.mail.call_args.args[0]
        row = self.records["hospital_mia"]
        self.assertEqual(message.to, ["override@example.test"])
        self.assertEqual(message.subject, f"Gastos Adicionales {row.numero} - {self.empresa.nombre}")
        self.assertEqual(message.body, f"Hola {self.paciente.nombre},\n\nAdjuntamos su documento de Gastos Adicionales {row.numero}.\n\n{self.empresa.nombre}")
        self.assertEqual(message.attachments[0][0], f"{row.numero}.pdf")
        self.assertEqual(message.attachments[0][1], b"%PDF-PRIVATE-QA-DOCUMENT")
        self.mail.return_value = 0
        with self.assertRaises(RuntimeError):
            api.perform(current, prepared)

    def test_send_only_expense_role_can_send_without_list_patient_contact_or_general_clinical_module(self):
        actor = self.actor(puede_enviar_gastos_adicionales=True)
        request = self.request(actor=actor)
        with self.assertRaises(PermissionDenied):
            clinical_expenses.listing(request)
        EmpresaModulo.objects.filter(empresa=self.empresa, modulo__codigo="clinica_medica").update(activo=False)
        current = api.context(request, self.scope())
        self.assertTrue(api.describe(current)["recipient"]["masked"])
        self.assertEqual(api.describe(current)["patient"]["name"], "Paciente")
        self.assertNotEqual(api.describe(current)["patient"]["name"], self.paciente.nombre)
        self.assertEqual(api.form(current).fields["telefono"].initial, "")
        prepared = api.validate_fields(current, {"telefono": ""})
        self.assertFalse(prepared["recipient_overridden"])
        self.assertEqual(prepared["recipient"], self.paciente.whatsapp)
        api.perform(current, prepared)
        self.enviar_documento_whatsapp.assert_called_once()

    def test_original_delegated_card_only_preconsultation_send_without_history_read(self):
        actor = self.actor(puede_ver_pacientes=True, puede_enviar_enlace_historia_clinica=True, solo_tarjetas_pacientes=True)
        request = self.request(actor=actor)
        row, link = self.invitation(delegated=True, tipo="general")
        self.assertFalse(actor.tiene_permiso_erp("puede_ver_historia_clinica", self.empresa))
        current = api.context(request, self.scope(kind="preconsultation", record=row))
        self.assertTrue(api.describe(current)["recipient"]["masked"])
        api.perform(current, api.validate_fields(current, {"enlace_publico": link}))
        self.template.assert_called_once()

    def test_foreign_patient_record_and_appointment_rejected_before_pdf_provider(self):
        scope = self.scope()
        for invalid in ({**scope, "patient_id": self.pacientes["medical_spa"].pk},
                {**scope, "record_id": self.records["medical_spa"].pk}):
            with self.assertRaises(Http404):
                api.context(self.request(), invalid)
        row, _link = self.invitation()
        appointment = CitaClinica.objects.create(empresa=self.empresas["medical_spa"], paciente=self.pacientes["medical_spa"],
            fecha_hora=timezone.now())
        PreconsultaClinica.objects.filter(pk=row.pk).update(cita=appointment)
        with self.assertRaises(PermissionDenied):
            api.context(self.request(), self.scope(kind="preconsultation", record=row))
        self.assert_no_provider()

    def test_preconsultation_invalid_wrong_record_replaced_expired_or_external_url_never_sent(self):
        row, link = self.invitation()
        current = api.context(self.request(), self.scope(kind="preconsultation", record=row))
        for invalid in (link.replace("clinic.example", "other.example"), link + "?extra=1", link + "#token", "", "https://clinic.example/not-an-invitation/"):
            with self.subTest(url=invalid), self.assertRaises(APIError):
                api.validate_fields(current, {"enlace_publico": invalid})
        other, other_link = self.invitation("medical_spa")
        with self.assertRaises(APIError):
            api.validate_fields(current, {"enlace_publico": other_link})
        prepared = api.validate_fields(current, {"enlace_publico": link})
        self.invitation()
        with self.assertRaises(APIError):
            api.perform(current, prepared)
        row.refresh_from_db()
        self.assertEqual(row.estado, "revocada")
        PreconsultaClinica.objects.filter(pk=other.pk).update(fecha_expiracion=timezone.now())
        with self.assertRaises(APIError):
            api.context(self.request("medical_spa"), self.scope("medical_spa", kind="preconsultation", record=other))
        self.assert_no_provider()

    def test_changed_recipient_configuration_or_document_snapshot_fails_closed_before_provider(self):
        for model, key, changes in ((type(self.paciente), self.paciente.pk, {"whatsapp": "50488881111"}),
                (ConfiguracionCRM, self.configs["hospital_mia"].pk, {"whatsapp_plantilla_preconsulta": "changed_template"}),
                (type(self.impuesto), self.impuesto.pk, {"porcentaje": "12.00"}),
                (type(self.paciente), self.paciente.pk, {"identidad": "0801199999999"}),
                (GastoAdicional, self.records["hospital_mia"].pk, {"observacion": "Changed after preview"})):
            current = api.context(self.request(), self.scope())
            prepared = api.validate_fields(current, {"telefono": ""})
            original_values = {name: getattr(model.objects.get(pk=key), name) for name in changes}
            model.objects.filter(pk=key).update(**changes)
            with self.assertRaises(APIError):
                api.perform(current, prepared)
            model.objects.filter(pk=key).update(**original_values)
        self.assert_no_provider()

    def test_missing_config_readonly_write_disabled_and_card_only_expense_do_not_repair_or_send(self):
        for actor in (self.actor(puede_enviar_gastos_adicionales=True, solo_lectura_clinica=True),
                self.actor(puede_enviar_gastos_adicionales=True, solo_tarjetas_pacientes=True)):
            with self.assertRaises(PermissionDenied):
                api.context(self.request(actor=actor), self.scope())
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False), self.assertRaises(PermissionDenied):
            api.context(self.request(), self.scope())
        ConfiguracionCRM.objects.filter(empresa=self.empresa).delete()
        before = ConfiguracionCRM.objects.count()
        with self.assertRaises(APIError):
            api.context(self.request(), self.scope())
        self.assertEqual(ConfiguracionCRM.objects.count(), before)
        self.assert_no_provider()

    def test_missing_registered_expense_contact_still_offers_original_recipient_override(self):
        type(self.paciente).objects.filter(pk=self.paciente.pk).update(whatsapp="", telefono="", correo="")
        for channel, name, value in (("whatsapp", "telefono", "88887777"), ("correo", "email", "new@example.test")):
            current = api.context(self.request(), self.scope(channel=channel))
            self.assertEqual(api.form(current).fields[name].initial, "")
            self.assertEqual(api.describe(current)["recipient"]["display"], "No registrado")
            with self.assertRaises(APIError):
                api.validate_fields(current, {name: ""})
            prepared = api.validate_fields(current, {name: value})
            self.assertTrue(prepared["recipient_overridden"])
            self.assertFalse(api.describe(current, prepared)["recipient"]["masked"])
        self.assert_no_provider()

    def test_known_expense_target_is_technical_only_send_authorized_and_company_bound(self):
        sender = self.actor(puede_enviar_gastos_adicionales=True)
        for slug in self.empresas:
            target = api.target(self.request(slug, sender), "expense", self.records[slug].pk)
            self.assertEqual(target, {"kind": "expense", "patient_id": self.pacientes[slug].pk,
                "record_id": self.records[slug].pk})
        with self.assertRaises(PermissionDenied):
            api.target(self.request(actor=self.actor(puede_crear_gastos_adicionales=True)), "expense", self.records["hospital_mia"].pk)
        with self.assertRaises(Http404):
            api.target(self.request(actor=sender), "expense", self.records["medical_spa"].pk)
        for kind, record_id in (("preconsultation", self.records["hospital_mia"].pk), ("expense", True), ("expense", "1")):
            with self.assertRaises(APIError):
                api.target(self.request(actor=sender), kind, record_id)
        self.assert_no_provider()

    def test_closed_scope_fields_recipient_validation_and_transport_transaction_boundary(self):
        current = api.context(self.request(), self.scope())
        for fields in ({"telefono": "88887777", "model": "Usuario"}, {"telefono": 123},
                {"telefono": "88887777", "confirm": "true"}, {"telefono": "no phone"}, {"telefono": "1"}):
            with self.subTest(fields=fields), self.assertRaises(APIError):
                api.validate_fields(current, fields)
        for scope in ({**self.scope(), "manual_ids": [1]}, {**self.scope(), "patient_id": True},
                {**self.scope(), "kind": []}, {**self.scope(), "channel": []},
                {**self.scope(), "channel": "whatsapp_manual"}, {**self.scope(), "extra": None}):
            with self.assertRaises(APIError):
                api.context(self.request(), scope)
        with self.assertRaises(RuntimeError):
            api.context(self.request(), self.scope(), lock=True)
        with transaction.atomic():
            locked = api.context(self.request(), self.scope(), lock=True)
            with self.assertRaises(RuntimeError):
                api.perform(locked, api.validate_fields(locked, {"telefono": ""}))
        self.assert_no_provider()
