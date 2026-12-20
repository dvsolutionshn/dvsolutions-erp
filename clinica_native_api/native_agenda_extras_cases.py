"""Explicit synthetic original-series and exact durable-receipt tests."""
import json
from unittest.mock import Mock, patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from crm import test_citas_virtuales as original
from crm.models import CitaCliente
from clinica.models import CitaClinica, ServicioClinico
from core.models import Usuario

from . import auth, mutations, native_agenda_extras as extra
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeAgendaExtrasCases(original._VirtualFixtures):
    def setUp(self):
        super().setUp()
        refresh = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        refresh.start()
        self.addCleanup(refresh.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", user=None):
        request = RequestFactory().get("/not-a-live-route/?date=2030-01-04")
        request.user, request.empresa_erp = user or self.admin, self.companies[slug]
        request.clinica_native_check_source = Mock(return_value=True)
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_company": request.empresa_erp.pk,
                        "clinica_user": str(request.user.pk)})
        session.save()
        request.clinica_native_session = session
        return request

    def fields(self, **changes):
        data = {key: str(value) for key, value in self.data().items()}
        data.update(crear_serie=True, cantidad_serie="3")
        data.update(changes)
        return data

    def test_original_fields_bounds_and_get_constructor_have_no_business_writes(self):
        before = (CitaCliente.objects.count(), CitaClinica.objects.count())
        request = self.request()
        with patch("crm.forms.asegurar_profesionales_agenda_base") as seeding:
            context = extra.series_context(request)
            schema = extra.series_fields(context, request)
        seeding.assert_not_called()
        self.assertEqual(before, (CitaCliente.objects.count(), CitaClinica.objects.count()))
        self.assertNotIn("pending", schema)
        self.assertNotIn("live", schema)
        self.assertEqual(context.form.fields["cantidad_serie"].min_value, 2)
        self.assertEqual(context.form.fields["cantidad_serie"].max_value, 30)

    def test_original_series_saves_all_days_skips_sunday_and_preserves_flags(self):
        request = self.request()
        with transaction.atomic():
            result = extra.save_series_atomic(request, extra.series_context(request, lock=True),
                self.fields(virtual=True, pagada=True, cortesia=False))
        rows = list(CitaCliente.objects.filter(pk__in=result["created_ids"]).order_by("fecha_hora"))
        self.assertEqual(len(rows), 3)
        self.assertEqual([row.fecha_hora.date().isoformat() for row in rows], ["2030-01-04", "2030-01-05", "2030-01-07"])
        self.assertEqual({str(row.grupo_atencion) for row in rows}, {result["group"]})
        self.assertTrue(all(row.virtual and row.pagada and not row.cortesia for row in rows))
        self.assertEqual(CitaClinica.objects.filter(pk__in=[row.cita_clinica_id for row in rows]).count(), 3)

    def test_advanced_series_keeps_original_single_detail_and_session_increment_rules(self):
        service = ServicioClinico.objects.create(empresa=self.hospital, nombre="Cámara hiperbárica", categoria="tratamiento", duracion_minutos=60)
        choice = {"tipo": "camara", "clave": "camara-2", "sesion": 2, "hora": "10:00", "periodo": "AM"}
        for details in ([choice, {**choice, "clave": "camara-3", "sesion": 3, "hora": "11:00"}], [{**choice, "sesion": 21}]):
            request = self.request()
            with self.assertRaises(FormErrors):
                extra.validate_series(request, extra.series_context(request),
                    self.fields(servicio_clinico=str(service.pk), appointment_details=details))
        self.assertFalse(CitaCliente.objects.exists())
        request = self.request()
        schema = extra.prepare(request)
        self.assertTrue(schema["appointment"]["details_enabled"])
        body = {"fields": self.fields(servicio_clinico=str(service.pk), appointment_details=[choice]),
            "revision": schema["revision"], "submission_key": schema["submission_key"]}
        result = extra.submit(request, "series", "create", body)
        rows = list(CitaCliente.objects.filter(pk__in=result["created_ids"]).order_by("fecha_hora"))
        self.assertEqual([row.sesion_servicio for row in rows], [2, 3, 4])
        self.assertEqual(result["count"], 3)

    def test_series_never_silently_degrades_to_one_appointment(self):
        for changes in ({"crear_serie": False}, {"cantidad_serie": "1"}, {"cantidad_serie": "31"}):
            request = self.request()
            with self.assertRaises(FormErrors):
                extra.validate_series(request, extra.series_context(request), self.fields(**changes))
        self.assertEqual(CitaCliente.objects.count(), 0)

    def test_readonly_and_source_denial_happen_before_any_series_save(self):
        with self.assertRaises(PermissionDenied):
            extra.series_context(self.request(user=self.reader))
        request = self.request("serviciosmedicos")
        request.clinica_native_check_source.return_value = False
        with self.assertRaises(PermissionDenied):
            extra.series_context(request)
        self.assertEqual(CitaCliente.objects.count(), 0)

    def test_outer_receipt_failure_rolls_back_entire_original_series(self):
        request = self.request()
        with self.assertRaisesRegex(RuntimeError, "synthetic receipt failure"):
            with transaction.atomic():
                extra.save_series_atomic(request, extra.series_context(request, lock=True), self.fields())
                raise RuntimeError("synthetic receipt failure")
        self.assertEqual(CitaCliente.objects.count(), 0)
        self.assertEqual(CitaClinica.objects.count(), 0)

    def test_photo_write_protocol_is_explicitly_pending_not_a_fake_live_capability(self):
        self.assertEqual(set(extra.PHOTO_INTEGRATION_PENDING), {"appointment", "product", "patient"})
        self.assertFalse(hasattr(extra, "submit_photo"))
        request = self.request()
        schema = extra.series_fields(extra.series_context(request), request)
        self.assertEqual(schema["title"], "Agendar serie de citas")

    def test_changing_between_own_cards_and_hospital_source_before_save_is_stale_not_a_new_series(self):
        for actor, become_admin in ((self.admin, False), (self.receptionist, True)):
            request = self.request("serviciosmedicos", actor)
            schema = extra.prepare(request)
            Usuario.objects.filter(pk=actor.pk).update(es_administrador_empresa=become_admin,
                rol_sistema=None if become_admin else self.reception)
            payload = {"fields": self.fields(), "revision": schema["revision"], "submission_key": schema["submission_key"]}
            with self.assertRaises(APIError) as caught:
                extra.submit(request, "series", "create", payload)
            self.assertEqual(caught.exception.status, 409)
        self.assertEqual(CitaCliente.objects.count(), 0)

    def receipt(self):
        request = self.request()
        context = extra.series_context(request)
        with transaction.atomic():
            saved = extra.save_series_atomic(request, extra.series_context(request, lock=True), self.fields())
        return context, {"id": saved["first_id"], "saved": True, "outcome": "series_created",
                         "created_ids": saved["created_ids"], "count": len(saved["created_ids"])}

    def test_receipt_metadata_never_trusts_malformed_or_changed_id_lists(self):
        context, receipt = self.receipt()
        for changes in ({"id": True}, {"saved": False}, {"outcome": "other"}, {"count": True}, {"count": 2},
            {"created_ids": [receipt["id"], receipt["id"]]}, {"created_ids": [True, 2]},
            {"created_ids": [receipt["id"], 2**63]}, {"created_ids": [receipt["id"]]}, {"patient_name": "not a receipt field"}):
            with self.subTest(changes=changes), self.assertRaises(APIError):
                extra.verify_series_receipt(context, {**receipt, **changes})
        self.assertEqual(extra.verify_series_receipt(context, receipt), receipt)

    def test_post_save_source_change_rejects_receipt_without_selecting_names_or_creating_more_rows(self):
        context, receipt = self.receipt()
        request = self.request("serviciosmedicos", self.receptionist)
        changed = extra.series_context(request)
        before = CitaCliente.objects.count()
        with CaptureQueriesContext(connection) as captured, self.assertRaises(PermissionDenied):
            extra.verify_series_receipt(changed, receipt)
        self.assertEqual(CitaCliente.objects.count(), before)
        for query in captured:
            projection = query["sql"].split(" FROM ", 1)[0]
            self.assertNotIn("nombre", projection.lower())
        self.assertEqual(extra.verify_series_receipt(context, receipt), receipt)

    def test_receipt_has_no_authority_when_an_existing_row_becomes_ineligible(self):
        context, receipt = self.receipt()
        pk = receipt["created_ids"][-1]
        CitaCliente.objects.filter(pk=pk).update(paciente=self.patients["medical_spa"])
        with self.assertRaises(PermissionDenied):
            extra.verify_series_receipt(context, receipt)
        self.assertEqual(CitaCliente.objects.count(), 3)

    def test_submit_receipt_and_exact_replay_create_only_one_complete_series(self):
        request = self.request()
        schema = extra.prepare(request)
        body = {"fields": self.fields(virtual=True, pagada=True), "revision": schema["revision"], "submission_key": schema["submission_key"]}
        result = extra.submit(request, "series", "create", body)
        self.assertEqual(result["outcome"], "series_created")
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["id"], result["created_ids"][0])
        self.assertEqual(extra.submit(request, "series", "create", body), result)
        self.assertEqual(CitaCliente.objects.count(), 3)
        receipt = json.dumps(request.clinica_native_session[mutations.SESSION_KEY])
        for value in ("Paciente Virtual", "observacion", "fecha_cita", "grupo_atencion"):
            self.assertNotIn(value, receipt)

    def test_actual_replay_after_source_change_is_denied_without_another_save(self):
        request = self.request("serviciosmedicos")
        schema = extra.prepare(request)
        body = {"fields": self.fields(), "revision": schema["revision"], "submission_key": schema["submission_key"]}
        saved = extra.submit(request, "series", "create", body)
        Usuario.objects.filter(pk=request.user.pk).update(es_administrador_empresa=False, rol_sistema=self.reception)
        with self.assertRaises(PermissionDenied):
            extra.submit(request, "series", "create", body)
        self.assertEqual(CitaCliente.objects.count(), saved["count"])

    def test_receipt_failure_and_malformed_series_result_roll_back_all_rows(self):
        request = self.request()
        schema = extra.prepare(request)
        body = {"fields": self.fields(), "revision": schema["revision"], "submission_key": schema["submission_key"]}
        with patch.object(mutations, "_store", side_effect=RuntimeError("synthetic receipt failure")):
            with self.assertRaises(RuntimeError):
                extra.submit(request, "series", "create", body)
        self.assertEqual(CitaCliente.objects.count(), 0)
        self.assertEqual(CitaClinica.objects.count(), 0)
        invalid = {"id": 1, "outcome": "series_created", "created_ids": [1, 1]}
        with self.assertRaises(APIError):
            mutations._workspace_result(invalid, schema["scope"])

    def test_mirror_receipt_is_denied_if_professional_no_longer_belongs_to_servicios(self):
        request = self.request("serviciosmedicos")
        schema = extra.prepare(request)
        body = {"fields": self.fields(), "revision": schema["revision"], "submission_key": schema["submission_key"]}
        saved = extra.submit(request, "series", "create", body)
        professional = self.professionals["hospital_mia"]
        professional.nombre = "Profesional fuera del espejo"
        professional.save(update_fields=["nombre"])
        with self.assertRaises(PermissionDenied):
            extra.submit(request, "series", "create", body)
        self.assertEqual(CitaCliente.objects.count(), saved["count"])
