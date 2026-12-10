"""Synthetic writes through the real clinical forms/helpers; no transport."""

from datetime import timedelta
import json
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica.forms import PreconsultaClinicaPublicaForm
from clinica.models import Paciente, PreconsultaClinica
from core.models import Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from facturacion.models import Cliente

from . import auth, mutations, patient_writes, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativePatientWriteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica sintética"})
        cls.companies = {}
        for index, slug in enumerate((*sorted(auth.ALLOWED_COMPANIES), "outside_native"), 1):
            company = Empresa.objects.create(
                slug=slug, nombre=f"Clínica sintética {index}", rtn=f"NATIVE-PATIENT-{index}",
                tipo_solucion="clinica", estado_licencia="activa",
                fecha_vencimiento_plan=timezone.localdate() + timedelta(days=60),
            )
            EmpresaModulo.objects.create(empresa=company, modulo=module)
            cls.companies[slug] = company
        cls.hospital = cls.companies["hospital_mia"]
        cls.admin = Usuario.objects.create_user(username="native-patient-admin", empresa=cls.hospital, es_administrador_empresa=True)
        cls.admin.empresas_acceso.add(*cls.companies.values())
        cls.reader_role = RolSistema.objects.create(codigo="native-patient-reader", nombre="Lectura sintética", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_ver_datos_generales_paciente=True)
        cls.reader = Usuario.objects.create_user(username="native-patient-reader", empresa=cls.hospital, rol_sistema=cls.reader_role)
        cls.editor_role = RolSistema.objects.create(codigo="native-patient-editor", nombre="Editor sintético", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_crear_pacientes=True, puede_editar_pacientes=True)
        cls.editor = Usuario.objects.create_user(username="native-patient-editor", empresa=cls.hospital, rol_sistema=cls.editor_role)

    def setUp(self):
        self.factory = RequestFactory()
        # Explicit authentication double only: real session row grants, locks,
        # forms, models, helpers, audit hooks and shared signals still execute.
        authentication = patch.object(auth, "authenticate_request", side_effect=self._reauthenticate)
        self.reauth = authentication.start()
        self.addCleanup(authentication.stop)

    @staticmethod
    def _reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, company="hospital_mia", actor=None):
        company = self.companies[company]
        actor = actor or self.admin
        native = SessionStore()
        native.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(actor.pk), "clinica_company": company.pk})
        native.set_expiry(3600)
        native.save()
        request = self.factory.post("/api/clinica/mobile/v1/patients/", secure=True, REMOTE_ADDR="192.0.2.77")
        request.user, request.empresa_erp, request.clinica_native_session = actor, company, native
        return request

    @staticmethod
    def fields(number=1, **changes):
        values = {"nombres": f"Paciente{number}", "apellidos": "Sintético Prueba", "tipo_id": "dni",
                  "identidad": f"0801{number:09d}", "fecha_nacimiento": "1990-05-20", "sexo": "femenino",
                  "estado_civil": "soltero", "telefono_codigo_area": "504", "telefono": "99998888",
                  "informante": "yo_mismo", "referido_por": "no_aplica", "motivo_categoria": ["no_aplica"]}
        values.update(changes)
        return values

    def create(self, request=None, number=1):
        request = request or self.request()
        schema = patient_writes.prepare(request)
        payload = self.payload(schema, self.fields(number))
        result = patient_writes.submit(request, payload)
        return Paciente.objects.get(pk=result["id"]), request

    @staticmethod
    def payload(schema, fields):
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (Paciente, PreconsultaClinica, Cliente, RegistroAuditoria))

    def test_schema_has_existing_four_sections_23_visible_fields_without_business_writes(self):
        before = self.snapshot()
        request = self.request()
        with CaptureQueriesContext(connection) as recorded:
            schema = patient_writes.prepare(request)
        fields = [field for section in schema["sections"] for field in section["fields"]]
        self.assertEqual(len(fields), 23)
        self.assertEqual([section["title"] for section in schema["sections"]], ["Datos generales", "Contacto", "Referencia", "Motivo de consulta"])
        self.assertEqual(schema["schema_version"], 1)
        self.assertIsNone(schema["resource_id"])
        self.assertEqual(len(schema["revision"]), 64)
        self.assertNotIn("foto_perfil", {field["name"] for field in fields})
        self.assertNotIn("primer_nombre", {field["name"] for field in fields})
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any('INSERT INTO "clinica_' in row["sql"] or 'UPDATE "clinica_' in row["sql"] for row in recorded))

    def test_create_each_company_reuses_helper_and_shared_base_only_for_the_four(self):
        for number, slug in enumerate(sorted(auth.ALLOWED_COMPANIES), 1):
            with self.subTest(company=slug):
                request = self.request(slug)
                schema = patient_writes.prepare(request)
                original = patient_writes._crear_paciente_desde_formulario_general
                with patch.object(patient_writes, "_crear_paciente_desde_formulario_general", wraps=original) as helper:
                    result = patient_writes.submit(request, self.payload(schema, self.fields(number)))
                helper.assert_called_once()
                patient = Paciente.objects.get(pk=result["id"])
                self.assertEqual(patient.empresa.slug, slug)
                self.assertEqual(patient.creado_por_id, self.admin.pk)
                self.assertTrue(result["saved"])
                copies = Paciente.objects.filter(identidad=self.fields(number)["identidad"])
                self.assertEqual(set(copies.values_list("empresa__slug", flat=True)), auth.ALLOWED_COMPANIES)
                self.assertFalse(Paciente.objects.filter(empresa=self.companies["outside_native"]).exists())
                self.assertEqual(patient.preconsultas.get().estado, "completada")
                self.assertTrue(RegistroAuditoria.objects.filter(usuario=self.admin, empresa=patient.empresa).exists())

    def test_existing_form_errors_are_preserved_and_invalid_create_does_not_write(self):
        request = self.request()
        schema = patient_writes.prepare(request)
        values = self.fields(identidad="INVALID-NUMERIC", correo="invalid-address", nombres="")
        original = PreconsultaClinicaPublicaForm(values, instance=PreconsultaClinica(empresa=self.hospital), empresa=self.hospital, modo_basico_paciente_nuevo=True)
        self.assertFalse(original.is_valid())
        before = self.snapshot()
        with self.assertRaises(write_forms.FormErrors) as caught:
            patient_writes.submit(request, self.payload(schema, values))
        self.assertEqual(caught.exception.status, 422)
        for name in ("identidad", "correo", "nombres"):
            self.assertEqual(caught.exception.field_errors[name], list(original.errors[name]))
        self.assertEqual(self.snapshot(), before)

    def test_edit_preserves_omitted_basics_photo_and_clinical_history(self):
        patient, request = self.create()
        Paciente.objects.filter(pk=patient.pk).update(foto_perfil="clinica/synthetic/profile.png", notas_privadas="PRIVATE-NATIVE-NOTE", alergias="PRIVATE-ALLERGY")
        consultation = patient.preconsultas.get()
        consultation.datos_generales["formulario_general"]["historia_privada_legacy"] = "PRIVATE-HISTORICAL-ANSWER"
        consultation.motivo_consulta = "PRIVATE-CLINICAL-MOTIVE"
        consultation.save()
        schema = patient_writes.prepare(request, patient.pk)
        encoded = json.dumps(schema)
        self.assertNotIn("PRIVATE-", encoded)
        result = patient_writes.submit(request, self.payload(schema, {"correo": "synthetic@example.test", "ocupacion": "Profesión sintética"}), patient.pk)
        patient.refresh_from_db(); consultation.refresh_from_db()
        self.assertEqual(result["id"], patient.pk)
        self.assertEqual(patient.nombre, "Paciente1 Sintético Prueba")
        self.assertEqual(patient.correo, "synthetic@example.test")
        self.assertEqual(patient.ocupacion, "Profesión sintética")
        self.assertEqual(patient.foto_perfil.name, "clinica/synthetic/profile.png")
        self.assertEqual(patient.notas_privadas, "PRIVATE-NATIVE-NOTE")
        self.assertEqual(patient.alergias, "PRIVATE-ALLERGY")
        self.assertEqual(consultation.motivo_consulta, "PRIVATE-CLINICAL-MOTIVE")
        self.assertEqual(consultation.datos_generales["formulario_general"]["historia_privada_legacy"], "PRIVATE-HISTORICAL-ANSWER")

    def test_edit_can_create_missing_preconsulta_without_a_public_token_in_response(self):
        patient = Paciente.objects.create(empresa=self.hospital, expediente_codigo="NATIVE-HISTORICAL", primer_nombre="Paciente", primer_apellido="Histórico", identidad="0801999000111", sexo="femenino", fecha_nacimiento="1990-05-20", telefono="99998888", estado_civil="soltero")
        request = self.request()
        schema = patient_writes.prepare(request, patient.pk)
        self.assertFalse(patient.preconsultas.exists())
        result = patient_writes.submit(request, self.payload(schema, self.fields(2, identidad=patient.identidad)), patient.pk)
        self.assertEqual(patient.preconsultas.count(), 1)
        self.assertTrue(patient.preconsultas.get().token_hash)
        self.assertEqual(set(result), {"id", "saved"})

    def test_reader_disabled_feature_foreign_scope_and_permission_revocation_are_denied(self):
        request = self.request(actor=self.reader)
        self.assertFalse(any(patient_writes.permissions(request).values()))
        with self.assertRaises(APIError):
            patient_writes.prepare(request)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(any(patient_writes.permissions(self.request()).values()))
            with self.assertRaises(APIError) as caught:
                patient_writes.prepare(self.request())
            self.assertEqual(caught.exception.code, "writes_disabled")
        with self.assertRaises(APIError):
            patient_writes.prepare(self.request("outside_native"))
        patient, request = self.create()
        with self.assertRaises(Http404):
            patient_writes.prepare(self.request("medical_spa"), patient.pk)
        request = self.request(actor=self.editor)
        schema = patient_writes.prepare(request, patient.pk)
        RolSistema.objects.filter(pk=self.editor_role.pk).update(puede_editar_pacientes=False)
        with self.assertRaises(APIError) as caught:
            patient_writes.submit(request, self.payload(schema, {"correo": "synthetic@example.test"}), patient.pk)
        self.assertEqual(caught.exception.code, "permission_denied")

    def test_hidden_history_files_and_company_fields_cannot_be_written(self):
        request = self.request()
        schema = patient_writes.prepare(request)
        before = self.snapshot()
        for forbidden in ("empresa", "cliente", "notas_privadas", "foto_perfil", "token_hash", "primer_nombre", "diagnostico_medico"):
            with self.subTest(field=forbidden), self.assertRaises(APIError):
                patient_writes.submit(request, self.payload(schema, {**self.fields(), forbidden: "MUST-NOT-WRITE"}))
            self.assertEqual(self.snapshot(), before)

    def test_replay_saves_once_and_different_payload_conflicts_without_new_rows(self):
        request = self.request()
        schema = patient_writes.prepare(request)
        payload = self.payload(schema, self.fields())
        first = patient_writes.submit(request, payload)
        before = self.snapshot()
        self.assertEqual(patient_writes.submit(request, payload), first)
        self.assertEqual(self.snapshot(), before)
        with self.assertRaises(APIError) as caught:
            patient_writes.submit(request, {**payload, "fields": self.fields(2)})
        self.assertEqual(caught.exception.code, "submission_conflict")
        self.assertEqual(self.snapshot(), before)
        stored = SessionStore(request.clinica_native_session.session_key).load()
        self.assertNotIn("Sintético", repr(stored))
        self.assertNotIn(self.fields()["identidad"], repr(stored))

    def test_stale_patient_or_preconsulta_revision_never_overwrites_newer_changes(self):
        patient, request = self.create()
        for model, values in ((Paciente, {"ocupacion": "Cambio externo sintético"}), (PreconsultaClinica, {"motivo_consulta": "PRIVATE-NEW-CLINICAL"})):
            schema = patient_writes.prepare(request, patient.pk)
            pk = patient.pk if model is Paciente else patient.preconsultas.get().pk
            model.objects.filter(pk=pk).update(**values)
            before = self.snapshot()
            with self.assertRaises(APIError) as caught:
                patient_writes.submit(request, self.payload(schema, {"correo": "synthetic@example.test"}), patient.pk)
            self.assertEqual(caught.exception.code, "revision_conflict")
            self.assertEqual(self.snapshot(), before)

    def test_late_existing_sync_failure_rolls_back_all_patient_and_audit_changes(self):
        patient, request = self.create()
        schema = patient_writes.prepare(request, patient.pk)
        before = self.snapshot()
        with patch("clinica.views._sincronizar_cliente_facturacion_paciente", side_effect=ValidationError("Conflicto sintético")):
            with self.assertRaises(write_forms.FormErrors):
                patient_writes.submit(request, self.payload(schema, {"correo": "synthetic@example.test"}), patient.pk)
        self.assertEqual(self.snapshot(), before)

    def test_parity_with_existing_mobile_web_edit_preserves_history_and_basics(self):
        first, request = self.create(number=1)
        second, _ = self.create(number=2)
        for patient in (first, second):
            record = patient.preconsultas.get()
            record.datos_generales["formulario_general"]["legacy_clinical"] = "PRIVATE-LEGACY"
            record.alergias = "PRIVATE-ALLERGY"
            record.save()
        edited = {"correo": "parity@example.test", "telefono": "22223333", "direccion": "Dirección sintética", "ocupacion": "Ocupación sintética"}
        schema = patient_writes.prepare(request, first.pk)
        patient_writes.submit(request, self.payload(schema, edited), first.pk)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("clinica_editar_paciente", args=[self.hospital.slug, second.pk]) + "?app=1", self.fields(2, **edited))
        self.assertEqual(response.status_code, 302)
        first.refresh_from_db(); second.refresh_from_db()
        for field in ("correo", "telefono", "whatsapp", "prefijo_telefono", "direccion", "ocupacion", "sexo", "fecha_nacimiento", "estado_civil"):
            self.assertEqual(getattr(first, field), getattr(second, field))
        for patient in (first, second):
            record = patient.preconsultas.get()
            self.assertEqual(record.alergias, "PRIVATE-ALLERGY")
            self.assertEqual(record.datos_generales["formulario_general"]["legacy_clinical"], "PRIVATE-LEGACY")

    def test_edit_from_each_company_keeps_original_shared_contact_synchronization(self):
        for number, slug in enumerate(sorted(auth.ALLOWED_COMPANIES), 1):
            with self.subTest(company=slug):
                patient, request = self.create(self.request(slug), number)
                schema = patient_writes.prepare(request, patient.pk)
                email = f"edited-{number}@example.test"
                patient_writes.submit(request, self.payload(schema, {"correo": email}), patient.pk)
                copies = Paciente.objects.filter(identidad=self.fields(number)["identidad"])
                self.assertEqual(copies.count(), 4)
                self.assertEqual(set(copies.values_list("correo", flat=True)), {email})
                self.assertFalse(Paciente.objects.filter(empresa=self.companies["outside_native"]).exists())

    def test_foreign_client_or_questionnaire_is_blocked_without_reading_or_repairing(self):
        first, request = self.create(number=1)
        foreign_client = Cliente.objects.create(empresa=self.companies["outside_native"], nombre="Cliente sintético externo")
        Paciente.objects.filter(pk=first.pk).update(cliente=foreign_client)
        before = self.snapshot()
        with self.assertRaises(Http404):
            patient_writes.prepare(request, first.pk)
        self.assertEqual(self.snapshot(), before)
        second, request = self.create(number=2)
        PreconsultaClinica.objects.create(empresa=self.companies["medical_spa"], paciente=second, tipo="general", motivo_consulta="PRIVATE-FOREIGN-QUESTIONNAIRE", fecha_expiracion=timezone.now() + timedelta(days=7))
        before = self.snapshot()
        with self.assertRaises(Http404):
            patient_writes.prepare(request, second.pk)
        self.assertEqual(self.snapshot(), before)

    def test_editor_without_history_read_receives_only_the_existing_administrative_form(self):
        patient, _ = self.create()
        Paciente.objects.filter(pk=patient.pk).update(notas_privadas="PRIVATE-NOTE", antecedentes_medicos="PRIVATE-HISTORY")
        request = self.request(actor=self.editor)
        schema = patient_writes.prepare(request, patient.pk)
        serialized = json.dumps(schema)
        self.assertNotIn("PRIVATE-", serialized)
        self.assertNotIn("antecedentes_medicos", serialized)
        self.assertNotIn("notas_privadas", serialized)
        names = {field["name"] for section in schema["sections"] for field in section["fields"]}
        self.assertIn("correo", names)
        self.assertEqual(len(names), 23)

    def test_invalid_resource_ids_fail_as_transport_errors_not_database_overflows(self):
        request = self.request()
        for resource in (True, False, 0, -1, "1", 2**63):
            with self.subTest(resource=resource), self.assertRaises(APIError) as caught:
                patient_writes.prepare(request, resource)
            self.assertEqual(caught.exception.code, "invalid_request")

    def _assert_readonly_clinical_role_blocks_patient_writes(self, *, granular):
        patient, _ = self.create()
        role = RolSistema.objects.create(
            codigo=f"native-readonly-patient-{granular}", nombre="Sólo lectura clínica sintética",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=granular,
            usa_permisos_clinicos_v2=granular, usa_permisos_acciones_v3=granular,
            puede_pacientes=True, puede_crear_pacientes=True, puede_editar_pacientes=True,
        )
        actor = Usuario.objects.create_user(username=f"native-readonly-patient-{granular}", empresa=self.hospital, rol_sistema=role)
        request = self.request(actor=actor)
        create_schema = patient_writes.prepare(request)
        edit_schema = patient_writes.prepare(request, patient.pk)
        RolSistema.objects.filter(pk=role.pk).update(solo_lectura_clinica=True)
        request.user.refresh_from_db()
        self.assertEqual(patient_writes.permissions(request), {"patient_create": False, "patient_edit": False})
        before = self.snapshot()
        for resource in (None, patient.pk):
            with self.subTest(resource=resource), self.assertRaises(APIError) as caught:
                patient_writes.prepare(request, resource)
            self.assertEqual(caught.exception.code, "permission_denied")
        for schema, fields, resource in ((create_schema, self.fields(2), None), (edit_schema, {"correo": "must-not-write@example.test"}, patient.pk)):
            with self.subTest(resource=resource), self.assertRaises(APIError) as caught:
                patient_writes.submit(request, self.payload(schema, fields), resource)
            self.assertEqual(caught.exception.code, "permission_denied")
        self.assertEqual(self.snapshot(), before)

    def test_legacy_clinical_readonly_role_cannot_create_or_edit_despite_patient_view_permission(self):
        self._assert_readonly_clinical_role_blocks_patient_writes(granular=False)

    def test_granular_clinical_readonly_role_cannot_create_or_edit_despite_action_flags(self):
        self._assert_readonly_clinical_role_blocks_patient_writes(granular=True)
