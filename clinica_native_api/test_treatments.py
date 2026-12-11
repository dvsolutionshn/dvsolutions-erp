"""Synthetic native treatment/append-only plan parity; no external transports."""

from copy import deepcopy
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.forms import PlanTratamientoPacienteForm, TratamientoPacienteForm
from clinica.models import HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente, ProfesionalSalud, TratamientoPaciente
from core.audit_context import reset_audit_request, set_audit_request
from core.models import RegistroAuditoria, RolSistema, Usuario
from crm.models import CitaCliente
from crm.test_citas_virtuales import _VirtualFixtures
from facturacion.models import Cliente, MovimientoInventario

from . import auth, mutations, treatments
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeTreatmentPlanTests(_VirtualFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for slug in cls.SLUGS:
            ProfesionalSalud.objects.filter(pk=cls.professionals[slug].pk).update(usuario=cls.admin)

    def setUp(self):
        super().setUp()
        guard = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        guard.start()
        self.addCleanup(guard.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/treatments/form/")
        request.user = actor or self.admin
        request.empresa_erp = self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, *, granular=True, **flags):
        index = RolSistema.objects.count()
        role = RolSistema.objects.create(nombre="Rol tratamientos sintético", codigo=f"native-treatment-{index}",
                                        es_rol_clinico=granular, usa_permisos_clinicos_granulares=granular, **flags)
        user = Usuario.objects.create_user(username=f"native-treatment-{index}", empresa=self.hospital, rol_sistema=role)
        user.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return user

    def fields(self, namespace="treatment", slug="hospital_mia", **changes):
        fields = {"texto": "Plan sintético escrito por el profesional"} if namespace == "plan" else {
            "servicio": str(self.services[slug].pk), "nombre": "Tratamiento sintético asignado",
            "fecha_inicio": "2030-01-04", "fecha_fin_estimada": "2030-01-09", "estado": "planificado",
            "objetivo": "Objetivo clínico escrito", "plan_clinico": "Indicaciones clínicas escritas", "monto_estimado": "125.50",
        }
        fields.update(changes)
        return fields

    def payload(self, request, namespace="treatment", *, patient=None, fields=None):
        patient = patient or self.patients[request.empresa_erp.slug]
        schema = treatments.prepare(request, patient.pk, namespace)
        return {"fields": self.fields(namespace, request.empresa_erp.slug) if fields is None else fields,
                "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def create(self, request, namespace="treatment", **changes):
        patient = self.patients[request.empresa_erp.slug]
        body = self.payload(request, namespace, fields=self.fields(namespace, request.empresa_erp.slug, **changes))
        result = treatments.submit(request, body, patient.pk, namespace)
        model = TratamientoPaciente if namespace == "treatment" else PlanTratamientoPaciente
        return model.objects.get(pk=result["id"])

    def treatment(self, slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug], "servicio": self.services[slug],
                  "profesional": self.professionals[slug], "nombre": "Tratamiento previo sintético", "estado": "en_proceso",
                  "fecha_inicio": date(2030, 1, 4), "objetivo": "Objetivo previo", "plan_clinico": "Plan clínico previo", "monto_estimado": "10.00"}
        values.update(changes)
        return TratamientoPaciente.objects.create(**values)

    def plan(self, slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug], "profesional": self.professionals[slug],
                  "creado_por": self.admin, "texto": "Plan manual previo sintético"}
        values.update(changes)
        return PlanTratamientoPaciente.objects.create(**values)

    def shared_plan(self, slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug], "tipo": "medicina_estetica",
                  "historia_enfermedad_actual": "HEA-PRIVADA-NO-PUBLICAR", "plan_tratamiento": "Plan compartido sintético",
                  "datos_especialidad": {"_plan_compartido": True, "private_answer": "RESPUESTA-PRIVADA-NO-PUBLICAR"}, "creado_por": self.admin}
        values.update(changes)
        return HistoriaClinicaEspecialidad.objects.create(**values)

    @staticmethod
    def snapshot():
        return {model._meta.label_lower: list(model.objects.order_by("pk").values()) for model in (
            TratamientoPaciente, PlanTratamientoPaciente, HistoriaClinicaEspecialidad,
            Paciente, ProfesionalSalud, RegistroAuditoria, MovimientoInventario, CitaCliente,
        )}

    def test_four_company_schemas_original_fields_pin_patient_and_no_get_clinical_writes(self):
        for slug in self.SLUGS:
            request, patient = self.request(slug), self.patients[slug]
            before = self.snapshot()
            for namespace in ("treatment", "plan"):
                with CaptureQueriesContext(connection) as captured:
                    schema = treatments.prepare(request, patient.pk, namespace)
                self.assertEqual(schema["scope"], {"patient_id": patient.pk, "namespace": namespace})
                self.assertEqual(schema["patient"], {"id": patient.pk, "name": patient.nombre})
                self.assertIsNone(schema["resource_id"])
                names = {field["name"] for section in schema["sections"] for field in section["fields"]}
                self.assertEqual(names, treatments._TREATMENT_FIELDS if namespace == "treatment" else {"texto"})
                self.assertFalse(names & {"paciente", "empresa", "profesional", "creado_por"})
                self.assertFalse([row["sql"] for row in captured if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                                  and any(table in row["sql"] for table in ("clinica_", "facturacion_", "core_registroauditoria"))])
                if namespace == "plan":
                    self.assertFalse(any('"clinica_profesionalsalud"' in row["sql"] for row in captured))
            self.assertEqual(before, self.snapshot())

    def test_four_company_creates_reuse_forms_helpers_and_selected_authorship_without_fiscal_effects(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            with patch.object(treatments, "_guardar_tratamiento_formulario", wraps=treatments._guardar_tratamiento_formulario) as save:
                treatment = self.create(request)
            save.assert_called_once()
            self.assertIsInstance(save.call_args.args[0], TratamientoPacienteForm)
            self.assertEqual((treatment.empresa_id, treatment.paciente_id, treatment.profesional_id),
                             (self.companies[slug].pk, self.patients[slug].pk, self.professionals[slug].pk))
            self.assertEqual((treatment.objetivo, treatment.plan_clinico, str(treatment.monto_estimado)),
                             ("Objetivo clínico escrito", "Indicaciones clínicas escritas", "125.50"))
            with patch.object(treatments, "_guardar_plan_tratamiento_formulario", wraps=treatments._guardar_plan_tratamiento_formulario) as save:
                plan = self.create(request, "plan")
            save.assert_called_once()
            self.assertIsInstance(save.call_args.args[0], PlanTratamientoPacienteForm)
            self.assertEqual((plan.empresa_id, plan.paciente_id, plan.profesional_id, plan.creado_por_id),
                             (self.companies[slug].pk, self.patients[slug].pk, self.professionals[slug].pk, self.admin.pk))
        self.assertEqual((TratamientoPaciente.objects.count(), PlanTratamientoPaciente.objects.count()), (4, 4))
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())
        self.assertFalse(CitaCliente.objects.exists())
        self.assertFalse(MovimientoInventario.objects.exists())

    def test_create_only_cannot_read_histories_and_composer_does_not_query_them(self):
        actor = self.actor(puede_editar_planes_tratamiento=True)
        request, patient = self.request(actor=actor), self.patients["hospital_mia"]
        self.treatment()
        self.plan()
        self.shared_plan()
        self.assertEqual(treatments.permissions(request), {"treatments_read": False, "treatment_create": True, "plans_read": False, "plan_create": True})
        with CaptureQueriesContext(connection) as captured:
            treatments.prepare(request, patient.pk)
            treatments.prepare(request, patient.pk, "plan")
        for model in (TratamientoPaciente, PlanTratamientoPaciente, HistoriaClinicaEspecialidad):
            self.assertFalse(any(f'"{model._meta.db_table}"' in row["sql"] for row in captured))
        for call in (lambda: treatments.list_treatments(request), lambda: treatments.list_plans(request, patient.pk)):
            with self.assertRaises(PermissionDenied):
                call()
        self.create(request)
        self.create(request, "plan")

    def test_readonly_card_only_default_off_and_fake_user_fail_closed(self):
        actor = self.actor(puede_ver_planes_tratamiento=True, puede_editar_planes_tratamiento=True, solo_lectura_clinica=True)
        scoped = self.request(actor=actor)
        self.assertEqual(treatments.permissions(scoped), {"treatments_read": True, "treatment_create": False, "plans_read": True, "plan_create": False})
        cards = self.request(actor=self.actor(puede_ver_planes_tratamiento=True, puede_editar_planes_tratamiento=True, solo_tarjetas_pacientes=True))
        self.assertFalse(treatments.can_open(cards))
        for request in (cards, scoped):
            with self.assertRaises(PermissionDenied):
                treatments.prepare(request, self.patients["hospital_mia"].pk)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(treatments.permissions(self.request())["plan_create"])
            with self.assertRaises(APIError) as caught:
                treatments.prepare(self.request(), self.patients["hospital_mia"].pk, "plan")
            self.assertEqual(caught.exception.code, "native_writes_disabled")
        self.assertFalse(treatments.can_open(SimpleNamespace(user=SimpleNamespace(), empresa_erp=self.hospital)))
        self.assertFalse(treatments.can_open(self.request("virtual_outside")))

    def test_v3_effective_permissions_need_original_mobile_gate_and_explicit_create_action(self):
        for flags, expected in (({"puede_editar_planes_tratamiento": True}, False),
                                ({"puede_crear_planes_tratamiento": True}, False),
                                ({"puede_editar_planes_tratamiento": True, "puede_crear_planes_tratamiento": True}, True)):
            actor = self.actor(usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **flags)
            caps = treatments.permissions(self.request(actor=actor))
            self.assertEqual((caps["treatment_create"], caps["plan_create"]), (expected, expected))

    def test_legacy_treatment_and_plan_permissions_keep_different_original_mappings(self):
        actor = self.actor(granular=False, puede_tratamientos_clinicos=True)
        caps = treatments.permissions(self.request(actor=actor))
        self.assertTrue(caps["treatments_read"] and caps["treatment_create"])
        self.assertFalse(caps["plans_read"] or caps["plan_create"])
        actor = self.actor(granular=False, puede_pacientes=True)
        caps = treatments.permissions(self.request(actor=actor))
        self.assertTrue(caps["plans_read"])
        self.assertFalse(caps["plan_create"])
        actor = self.actor(granular=False, puede_pacientes=True, puede_expediente_clinico=True)
        self.assertTrue(treatments.permissions(self.request(actor=actor))["plan_create"])

    def test_treatment_search_state_pagination_and_patient_scope(self):
        for index in range(31):
            self.treatment(nombre=f"Tratamiento paginado {index:03}", estado="planificado")
        self.treatment("medical_spa", nombre="Tratamiento paginado ajeno")
        request = self.request()
        first = treatments.list_treatments(request, q="paginado", state="planificado", page_size=20)
        second = treatments.list_treatments(request, q="paginado", state="planificado", page=2, page_size=20)
        self.assertEqual(first["data"]["states"], [{"value": value, "label": label} for value, label in TratamientoPaciente.ESTADO_CHOICES])
        self.assertEqual((first["meta"]["total"], len(first["data"]["items"]), len(second["data"]["items"])), (31, 20, 11))
        self.assertFalse({item["id"] for item in first["data"]["items"]} & {item["id"] for item in second["data"]["items"]})
        self.assertTrue(all(item["patient_id"] == self.patients["hospital_mia"].pk for item in first["data"]["items"]))
        with self.assertRaises(ValueError):
            treatments.list_treatments(request, state="invented")
        with self.assertRaises(Http404):
            treatments.list_treatments(request, patient_id=self.patients["medical_spa"].pk)

    def test_treatment_detail_original_fields_and_foreign_identity_denial(self):
        request, item = self.request(), self.treatment()
        detail = treatments.treatment_detail(request, item.pk)["data"]
        self.assertEqual((detail["objective"], detail["clinical_plan"], detail["patient"]["id"]),
                         (item.objetivo, item.plan_clinico, item.paciente_id))
        foreign = self.treatment("medical_spa")
        with self.assertRaises(Http404):
            treatments.treatment_detail(request, foreign.pk)

    def test_integrity_check_precedes_treatment_filters_pages_and_detail(self):
        request = self.request()
        valid = self.treatment(nombre="Visible correcto")
        for field, value in (("paciente_id", self.patients["medical_spa"].pk),
                             ("servicio_id", self.services["medical_spa"].pk),
                             ("profesional_id", self.professionals["medical_spa"].pk), ("servicio_id", 987654321)):
            poisoned = self.treatment(nombre="No coincide con búsqueda")
            TratamientoPaciente.objects.filter(pk=poisoned.pk).update(**{field: value})
            with self.subTest(field=field, value=value):
                with self.assertRaises(PermissionDenied):
                    treatments.list_treatments(request, q="Visible correcto", page=2)
                with self.assertRaises(PermissionDenied):
                    treatments.treatment_detail(request, valid.pk)
            TratamientoPaciente.objects.filter(pk=poisoned.pk).delete()

    def test_options_only_authorized_active_patient_labels_and_own_services(self):
        actor = self.actor(puede_editar_planes_tratamiento=True)
        request, patient = self.request(actor=actor), self.patients["hospital_mia"]
        options = treatments.options(request, "paciente")
        self.assertEqual(options["data"]["items"], [{"id": patient.pk, "label": patient.nombre}])
        service = treatments.options(request, "servicio", patient_id=patient.pk)
        self.assertEqual(service["data"]["items"], [{"id": self.services["hospital_mia"].pk, "label": self.services["hospital_mia"].nombre}])
        with self.assertRaises(ValueError):
            treatments.options(request, "servicio")
        with self.assertRaises(Http404):
            treatments.options(request, "servicio", patient_id=self.patients["medical_spa"].pk)

    def test_foreign_service_inactive_patient_and_extra_fields_never_save(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        with self.assertRaises(FormErrors):
            self.create(request, servicio=str(self.services["medical_spa"].pk))
        for namespace, fields in (("treatment", self.fields(paciente=str(self.patients["medical_spa"].pk))),
                                  ("treatment", self.fields(profesional="999")), ("plan", {"texto": "Plan", "creado_por": "999"})):
            with self.assertRaises(APIError):
                treatments.submit(request, self.payload(request, namespace, fields=fields), patient.pk, namespace)
        Paciente.objects.filter(pk=patient.pk).update(activo=False)
        with self.assertRaises(Http404):
            treatments.prepare(request, patient.pk)
        self.create(request, "plan")  # Original plan accepts inactive patients.
        self.assertFalse(TratamientoPaciente.objects.exists())

    def test_plan_list_combines_only_explicit_shared_text_with_collision_safe_ids_and_complete_detail(self):
        manual = self.plan(pk=500, texto="M" * 20001)
        shared = self.shared_plan(pk=500)
        self.shared_plan(plan_tratamiento="PLAN-ANTIGUO-PRIVADO", datos_especialidad={})
        self.shared_plan(tipo="enfermeria", plan_tratamiento="ENFERMERIA-NO-COMPARTIR")
        actor = self.actor(puede_ver_planes_tratamiento=True)
        request, patient = self.request(actor=actor), self.patients["hospital_mia"]
        listing = treatments.list_plans(request, patient.pk)
        self.assertEqual(listing["meta"]["total"], 2)
        self.assertEqual({(item["namespace"], item["id"]) for item in listing["data"]["items"]}, {("manual", 500), ("specialty", 500)})
        manual_detail = treatments.plan_detail(request, patient.pk, "manual", manual.pk)["data"]
        shared_detail = treatments.plan_detail(request, patient.pk, "specialty", shared.pk)["data"]
        self.assertEqual(manual_detail["text"], "M" * 20001)
        self.assertEqual(len(manual_detail["preview"]), 600)
        self.assertEqual(shared_detail["text"], "Plan compartido sintético")
        for private in ("HEA-PRIVADA", "RESPUESTA-PRIVADA", "PLAN-ANTIGUO-PRIVADO", "ENFERMERIA-NO-COMPARTIR"):
            self.assertNotIn(private, str(listing) + str(shared_detail))

    def test_plan_history_scope_integrity_foreign_professional_and_orphan_author_are_rejected(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for changes in ({"empresa_id": self.companies["medical_spa"].pk}, {"profesional_id": self.professionals["medical_spa"].pk}, {"creado_por_id": 987654321}):
            plan = self.plan()
            PlanTratamientoPaciente.objects.filter(pk=plan.pk).update(**changes)
            with self.assertRaises(PermissionDenied):
                treatments.list_plans(request, patient.pk, q="no coincide")
            with self.assertRaises(PermissionDenied):
                treatments.plan_detail(request, patient.pk, "manual", plan.pk)
            PlanTratamientoPaciente.objects.filter(pk=plan.pk).delete()
        with self.assertRaises(Http404):
            treatments.plan_detail(request, self.patients["medical_spa"].pk, "manual", 1)

    def test_plan_search_and_pagination_cover_all_sources_without_writing_history(self):
        for index in range(26):
            self.plan(texto=f"Buscar plan sintético {index:03}")
        self.shared_plan(plan_tratamiento="Buscar plan compartido")
        before = self.snapshot()
        request, patient = self.request(), self.patients["hospital_mia"]
        first = treatments.list_plans(request, patient.pk, q="Buscar plan", page_size=20)
        second = treatments.list_plans(request, patient.pk, q="Buscar plan", page=2, page_size=20)
        self.assertEqual((first["meta"]["total"], len(first["data"]["items"]), len(second["data"]["items"])), (27, 20, 7))
        self.assertEqual(before, self.snapshot())

    def test_namespace_patient_receipt_replay_changed_payload_and_revocation(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for namespace in ("treatment", "plan"):
            body = self.payload(request, namespace)
            first = treatments.submit(request, body, patient.pk, namespace)
            self.assertEqual(treatments.submit(request, body, patient.pk, namespace), first)
            altered = deepcopy(body)
            altered["fields"]["nombre" if namespace == "treatment" else "texto"] = "Otro contenido"
            with self.assertRaises(APIError) as caught:
                treatments.submit(request, altered, patient.pk, namespace)
            self.assertEqual(caught.exception.code, "submission_conflict")
            with self.assertRaises(APIError) as caught:
                treatments.submit(request, body, patient.pk, "plan" if namespace == "treatment" else "treatment")
            self.assertEqual(caught.exception.code, "form_expired")
        self.assertEqual((TratamientoPaciente.objects.count(), PlanTratamientoPaciente.objects.count()), (1, 1))
        actor = self.actor(puede_editar_planes_tratamiento=True)
        scoped = self.request(actor=actor)
        body = self.payload(scoped, "plan")
        treatments.submit(scoped, body, patient.pk, "plan")
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_editar_planes_tratamiento=False)
        with self.assertRaises(PermissionDenied):
            treatments.submit(scoped, body, patient.pk, "plan")

    def test_failed_save_rolls_back_record_and_receipt_both_types(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for namespace, helper in (("treatment", "_guardar_tratamiento_formulario"), ("plan", "_guardar_plan_tratamiento_formulario")):
            body = self.payload(request, namespace)
            original = getattr(treatments, helper)
            before = self.snapshot()

            def fail(*args):
                original(*args)
                raise RuntimeError("synthetic save rollback")

            with patch.object(treatments, helper, side_effect=fail), self.assertRaises(RuntimeError):
                treatments.submit(request, body, patient.pk, namespace)
            self.assertEqual(before, self.snapshot())
            grant = next(item for item in Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()[mutations.SESSION_KEY]
                         if item["key"] == body["submission_key"])
            self.assertNotIn("result_id", grant)

    def test_invalid_original_form_values_do_not_save_partial_records(self):
        request = self.request()
        for namespace, changes in (("treatment", {"nombre": ""}), ("treatment", {"fecha_inicio": "bad"}),
                                   ("treatment", {"estado": "invented"}), ("treatment", {"monto_estimado": "bad"}), ("plan", {"texto": "  "})):
            with self.subTest(namespace=namespace, changes=changes), self.assertRaises(FormErrors):
                self.create(request, namespace, **changes)
        self.assertFalse(TratamientoPaciente.objects.exists())
        self.assertFalse(PlanTratamientoPaciente.objects.exists())

    def test_stale_patient_and_foreign_or_orphan_client_prevent_save_without_repair(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        body = self.payload(request)
        foreign = Cliente.objects.create(empresa=self.companies["medical_spa"], nombre="Cliente ajeno sintético", rtn="0801199983997")
        original = patient.cliente_id
        for client_id in (foreign.pk, 987654321):
            Paciente.objects.filter(pk=patient.pk).update(cliente_id=client_id)
            with self.assertRaises(Http404):
                treatments.prepare(request, patient.pk)
            with self.assertRaises(Http404):
                treatments.submit(request, body, patient.pk)
            self.assertFalse(TratamientoPaciente.objects.exists())
        Paciente.objects.filter(pk=patient.pk).update(cliente_id=original)

    def test_audit_original_plan_snapshot_and_no_rewrite_of_previous_notes(self):
        request = self.request("serviciosmedicos")
        old = self.shared_plan("serviciosmedicos")
        snapshot = HistoriaClinicaEspecialidad.objects.filter(pk=old.pk).values().get()
        request.method = "POST"
        token = set_audit_request(request)
        try:
            treatment = self.create(request)
            plan = self.create(request, "plan")
        finally:
            reset_audit_request(token)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.filter(pk=old.pk).values().get(), snapshot)
        for model, item in (("tratamientopaciente", treatment), ("plantratamientopaciente", plan)):
            audit = RegistroAuditoria.objects.get(modelo=model, objeto_id=str(item.pk), accion="crear")
            self.assertEqual((audit.usuario_id, audit.empresa_id), (self.admin.pk, self.companies["serviciosmedicos"].pk))
        self.assertEqual(plan.profesional_nombre, self.professionals["serviciosmedicos"].nombre)

    def test_audit_actor_is_explicit_without_browser_request_context(self):
        request = self.request("medical_spa")
        for namespace, model in (("treatment", "tratamientopaciente"), ("plan", "plantratamientopaciente")):
            item = self.create(request, namespace)
            audit = RegistroAuditoria.objects.get(modelo=model, objeto_id=str(item.pk), accion="crear")
            self.assertEqual((audit.usuario_id, audit.empresa_id), (self.admin.pk, self.companies["medical_spa"].pk))
