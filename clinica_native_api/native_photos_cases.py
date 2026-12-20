"""Isolated record-photo parity, rollback and protected-alias tests; no network."""
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.core.files.storage import FileSystemStorage, InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.datastructures import MultiValueDict

from clinica.forms import PreconsultaClinicaPublicaForm
from clinica.models import ExamenPaciente, ManualReceta, Paciente, PacienteFotoEvolucion, PreconsultaClinica
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.forms import CitaClienteForm
from crm.models import CitaCirugiaFoto, CitaCliente, NotificacionCitaWhatsApp
from crm.test_citas_virtuales import _VirtualFixtures
from facturacion.models import (BodegaInventario, ExistenciaLoteBodega, HistorialCostoRealProducto,
    InventarioProducto, LoteInventario, MovimientoLoteBodega, PerfilFarmaceuticoProducto, Producto)

from . import auth, documents, mutations, native_photos as photos, workspace_contract, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativePhotoTests(_VirtualFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        billing, _ = Modulo.objects.get_or_create(codigo="facturacion", defaults={"nombre": "Facturación sintética"})
        cls.products = {}
        for slug in cls.SLUGS:
            company = cls.companies[slug]
            EmpresaModulo.objects.create(empresa=company, modulo=billing, activo=True)
            cls.products[slug] = Producto.objects.create(empresa=company, nombre=f"Producto sintético {slug}",
                codigo=f"PHOTO-{slug}", precio="20.00", costo_real_inventario="5.00")

    def setUp(self):
        super().setUp()
        self.serial = 0
        temporary = TemporaryDirectory(prefix="native-photos-synthetic-")
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        self.storage = FileSystemStorage(location=temporary.name)
        for model, part in ((Paciente, "foto_perfil"), (Producto, "foto"), (CitaCirugiaFoto, "imagen"),
                            (PacienteFotoEvolucion, "imagen"), (PacienteFotoEvolucion, "video")):
            storage_patch = patch.object(model._meta.get_field(part), "storage", self.storage)
            storage_patch.start()
            self.addCleanup(storage_patch.stop)
        authenticated = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        authenticated.start()
        self.addCleanup(authenticated.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/clinical/patient_photos/form/", secure=True)
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        request.clinica_native_check_source = Mock(return_value=True)
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(codigo=f"native-photo-{self.serial}", nombre="Fotografías sintéticas",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **flags)
        actor = Usuario.objects.create_user(username=f"native-photo-{self.serial}", empresa=self.hospital, rol_sistema=role)
        actor.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return actor

    @staticmethod
    def image(color="white", name="synthetic.png", content_type="image/png", format="PNG"):
        stream = BytesIO()
        Image.new("RGB", (3, 3), color=color).save(stream, format=format)
        return SimpleUploadedFile(name, stream.getvalue(), content_type=content_type)

    def surgery(self):
        service = self.services["hospital_mia"]
        service.categoria, service.nombre = "cirugia", "Cirugía sintética"
        service.save(update_fields=["categoria", "nombre"])
        return self.appointment(virtual=False, cirugia_detalle="Cirugía sintética")

    def target(self, feature, slug="hospital_mia", appointment=None):
        return {"record_id": (self.products[slug].pk if feature == "product_photos" else
                              appointment.pk if feature == "appointment_photos" and appointment else None),
                "patient_id": self.patients[slug].pk if feature == "patient_photos" else None}

    @staticmethod
    def payload(schema, **fields):
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def upload(self, request, feature, target, color="white", schema=None):
        schema = schema or photos.prepare(request, feature, **target)
        part = photos.FEATURES[feature][2]
        result = photos.submit(request, feature, photos._action(feature), self.payload(schema), **target,
            files=MultiValueDict({part: [self.image(color)]}))
        return result, schema

    def saved_files(self):
        return sorted(str(path.relative_to(self.media)).replace("\\", "/") for path in self.media.rglob("*") if path.is_file())

    def test_closed_scopes_reject_wrong_action_record_patient_and_bool_ids(self):
        for feature, action, record, patient in (
            ("photos", "configure", 1, None), ("product_photos", "configure", 1, None),
            ("product_photos", "configure", None, None), ("product_photos", "configure", 1, 1),
            ("appointment_photos", "configure", True, None), ("patient_photos", "configure", 1, 1),
            ("patient_photos", "configure", None, False), ("patient_photos", "create", None, 1),
        ):
            with self.subTest(feature=feature, action=action, record=record, patient=patient), self.assertRaises(APIError):
                photos._scope(feature, action, record, patient)

    def test_four_company_profile_replacement_uses_original_helper_and_same_path_evolution(self):
        for slug in self.SLUGS:
            request, patient = self.request(slug), self.patients[slug]
            old = self.storage.save("clinica/pacientes/perfil/synthetic-old-" + slug + ".png", self.image("black"))
            Paciente.objects.filter(pk=patient.pk).update(foto_perfil=old)
            result, schema = self.upload(request, "patient_photos", self.target("patient_photos", slug))
            patient.refresh_from_db()
            self.assertEqual(result, {"id": patient.pk, "saved": True})
            self.assertEqual(schema["uploads"][0]["max_bytes"], 8 * documents.MIB)
            self.assertNotEqual(patient.foto_perfil.name, old)
            self.assertTrue(self.storage.exists(old))
            evolution = PacienteFotoEvolucion.objects.get(paciente=patient, empresa=self.companies[slug])
            self.assertEqual(evolution.imagen.name, patient.foto_perfil.name)
            self.assertEqual(evolution.titulo, "Actualizacion de foto de perfil")
            self.assertEqual(evolution.creado_por_id, self.admin.pk)
            self.assertEqual(PreconsultaClinica.objects.filter(paciente=patient).count(), 0)
            protected = photos.file(request, "patient_photos", patient_id=patient.pk)
            try:
                self.assertEqual(protected.read(), self.image().read())
            finally:
                protected.close()
            # The existing annex reader is deliberately not relaxed globally.
            with self.assertRaises(PermissionDenied):
                documents._safe_path(evolution.imagen, documents.PREFIXES["evolucion", "imagen"])

    def test_four_company_product_photo_changes_no_headers_stock_profile_or_configuration(self):
        for slug in self.SLUGS:
            product, company, request = self.products[slug], self.companies[slug], self.request(slug)
            config, _ = ConfiguracionAvanzadaEmpresa.objects.get_or_create(empresa=company)
            config.usa_bodegas_internas, config.usa_inventario_farmaceutico = True, True
            config.save(update_fields=["usa_bodegas_internas", "usa_inventario_farmaceutico"])
            PerfilFarmaceuticoProducto.objects.create(empresa=company, producto=product, principio_activo="SYNTHETIC-KEEP")
            InventarioProducto.objects.create(empresa=company, producto=product, existencias="4.00")
            warehouse = BodegaInventario.objects.create(empresa=company, nombre="Bodega sintética")
            lot = LoteInventario.objects.create(empresa=company, producto=product, numero_lote="SYNTHETIC")
            ExistenciaLoteBodega.objects.create(empresa=company, lote=lot, bodega=warehouse, cantidad="4.00")
            models = (ConfiguracionAvanzadaEmpresa, PerfilFarmaceuticoProducto, InventarioProducto,
                BodegaInventario, LoteInventario, ExistenciaLoteBodega, HistorialCostoRealProducto, MovimientoLoteBodega)
            before = [list(model.objects.order_by("pk").values()) for model in models]
            header = Producto.objects.values().get(pk=product.pk)
            old = self.storage.save("productos/fotos/synthetic-old-" + slug + ".png", self.image("black"))
            Producto.objects.filter(pk=product.pk).update(foto=old)
            with patch.object(ConfiguracionAvanzadaEmpresa, "para_empresa", side_effect=AssertionError("No initializer")):
                result, _schema = self.upload(request, "product_photos", self.target("product_photos", slug))
            product.refresh_from_db()
            self.assertEqual(result["id"], product.pk)
            self.assertTrue(product.foto.name.startswith("productos/fotos/"))
            self.assertEqual(len(PurePosixPath(product.foto.name).stem), 32)
            self.assertTrue(self.storage.exists(old))
            after_header = Producto.objects.values().get(pk=product.pk)
            self.assertEqual({key: value for key, value in after_header.items() if key != "foto"},
                             {key: value for key, value in header.items() if key != "foto"})
            self.assertEqual(before, [list(model.objects.order_by("pk").values()) for model in models])

    def test_surgery_append_original_helper_aliases_without_mutating_appointment(self):
        appointment = self.surgery()
        before = CitaCliente.objects.values().get(pk=appointment.pk)
        for slug in ("hospital_mia", "serviciosmedicos"):
            request = self.request(slug)
            self.upload(request, "appointment_photos", self.target("appointment_photos", appointment=appointment))
            attachment = CitaCirugiaFoto.objects.filter(cita=appointment).latest("pk")
            self.assertTrue(attachment.imagen.name.startswith("crm/citas/cirugias/"))
            self.assertEqual(attachment.empresa_id, self.hospital.pk)
            self.assertTrue(PacienteFotoEvolucion.objects.filter(empresa=self.hospital, paciente=appointment.paciente,
                imagen=attachment.imagen.name, tipo="preoperatorio").exists())
            protected = photos.file(request, "appointment_photos", record_id=appointment.pk, photo_id=attachment.pk)
            try:
                self.assertEqual(protected.read(), self.image().read())
            finally:
                protected.close()
        self.assertEqual(CitaCirugiaFoto.objects.filter(cita=appointment).count(), 2)
        self.assertEqual(CitaCliente.objects.values().get(pk=appointment.pk), before)
        self.assertEqual(NotificacionCitaWhatsApp.objects.count(), 0)

    def test_selected_clinic_surgery_guard_source_gate_and_original_field_presence(self):
        appointment = self.surgery()
        for slug in ("medical_spa", "luque_aestetic"):
            with self.assertRaises(PermissionDenied):
                photos.prepare(self.request(slug), "appointment_photos", record_id=appointment.pk)
        request = self.request()
        request.clinica_native_check_source.return_value = False
        with self.assertRaises(PermissionDenied):
            photos.prepare(request, "appointment_photos", record_id=appointment.pk)
        request.clinica_native_check_source = None
        with self.assertRaises(PermissionDenied):
            photos.prepare(request, "appointment_photos", record_id=appointment.pk)

        class WithoutPhotoForm(CitaClienteForm):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.fields.pop("fotos_cirugia", None)

        with patch.object(photos, "CitaClienteForm", WithoutPhotoForm), self.assertRaises(PermissionDenied):
            photos.prepare(self.request(), "appointment_photos", record_id=appointment.pk)
        appointment.servicio_clinico.categoria = "consulta"
        appointment.servicio_clinico.nombre = "Consulta sintética"
        appointment.servicio_clinico.save(update_fields=["categoria", "nombre"])
        with self.assertRaises(PermissionDenied):
            photos.prepare(self.request(), "appointment_photos", record_id=appointment.pk)

    def test_role_denials_and_write_default_off_do_not_create_files(self):
        appointment = self.surgery()
        cases = [("patient_photos", {"puede_editar_pacientes": True, "solo_lectura_clinica": True}),
            ("product_photos", {"puede_editar_productos": True, "solo_lectura_inventario": True}),
            ("appointment_photos", {"puede_ver_calendario": True, "puede_editar_citas": True, "solo_tarjetas_pacientes": True}),
            ("appointment_photos", {"puede_ver_calendario": True, "puede_editar_citas": True, "solo_lectura_agenda": True})]
        for feature, flags in cases:
            target = self.target(feature, appointment=appointment)
            actor = self.actor(**flags)
            value = photos.descriptor(self.request(actor=actor), feature, **target)
            self.assertFalse(value and value["can_upload"])
        for feature in photos.FEATURES:
            with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False), self.assertRaises((APIError, PermissionDenied)):
                photos.prepare(self.request(), feature, **self.target(feature, appointment=appointment))
        self.assertEqual(self.saved_files(), [])

    def test_profile_bad_mime_size_and_original_silent_none_are_hard_rejections(self):
        request, target = self.request(), self.target("patient_photos")
        schema = photos.prepare(request, "patient_photos", **target)
        huge = self.image()
        huge.size = 8 * documents.MIB + 1
        for upload in (huge, self.image(content_type="text/plain")):
            with self.assertRaises(APIError):
                photos.submit(request, "patient_photos", "configure", self.payload(schema), **target,
                    files=MultiValueDict({"foto_perfil": [upload]}))
        with patch.object(PreconsultaClinicaPublicaForm, "clean_foto_perfil", return_value=None), self.assertRaises(write_forms.FormErrors):
            self.upload(request, "patient_photos", target, schema=schema)
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 0)

    def test_product_uses_original_image_field_not_just_extension_or_mime(self):
        request, target = self.request(), self.target("product_photos")
        schema = photos.prepare(request, "product_photos", **target)
        with self.assertRaises(write_forms.FormErrors):
            photos.submit(request, "product_photos", "edit", self.payload(schema), **target,
                files=MultiValueDict({"foto": [SimpleUploadedFile("synthetic.png", b"NOT-AN-IMAGE", "image/png")]}))
        self.assertEqual(self.saved_files(), [])

    def test_profile_and_surgery_reject_random_and_pdf_bytes_with_image_mime_before_writes(self):
        appointment = self.surgery()
        for feature in ("patient_photos", "appointment_photos"):
            request, target = self.request(), self.target(feature, appointment=appointment)
            schema = photos.prepare(request, feature, **target)
            for body in (b"", b"NOT-AN-IMAGE", b"%PDF-1.4\nSYNTHETIC-NOT-AN-IMAGE\n%%EOF"):
                with self.assertRaises(write_forms.FormErrors):
                    photos.submit(request, feature, photos._action(feature), self.payload(schema), **target,
                        files=MultiValueDict({photos.FEATURES[feature][2]: [SimpleUploadedFile("synthetic.png", body, "image/png")]}))
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 0)
        self.assertEqual(CitaCirugiaFoto.objects.count(), 0)

    def test_native_formats_are_verified_and_original_upload_bytes_are_not_reencoded(self):
        request, target = self.request(), self.target("patient_photos")
        for format, name, content_type in (("JPEG", "synthetic.jpg", "image/jpeg"),
                                          ("PNG", "synthetic.png", "image/png"),
                                          ("WEBP", "synthetic.webp", "image/webp")):
            upload = self.image(name=name, content_type=content_type, format=format)
            original = upload.read()
            upload.seek(0)
            schema = photos.prepare(request, "patient_photos", **target)
            photos.submit(request, "patient_photos", "configure", self.payload(schema), **target,
                files=MultiValueDict({"foto_perfil": [upload]}))
            patient = Paciente.objects.get(pk=target["patient_id"])
            self.assertEqual((self.media / patient.foto_perfil.name).read_bytes(), original)
        unsupported = self.image(name="synthetic.png", content_type="image/png", format="BMP")
        schema = photos.prepare(request, "patient_photos", **target)
        with self.assertRaises(write_forms.FormErrors):
            photos.submit(request, "patient_photos", "configure", self.payload(schema), **target,
                files=MultiValueDict({"foto_perfil": [unsupported]}))
        self.assertEqual(len(self.saved_files()), 3)

    def test_photo_intents_reject_omission_clear_headers_other_parts_and_duplicates(self):
        request = self.request()
        for feature in ("patient_photos", "product_photos"):
            target, part = self.target(feature), photos.FEATURES[feature][2]
            schema = photos.prepare(request, feature, **target)
            for fields, files in (({}, MultiValueDict()), ({part + "-clear": True}, MultiValueDict({part: [self.image()]})),
                ({"nombre": "INJECTED"}, MultiValueDict({part: [self.image()]})),
                ({}, MultiValueDict({"unknown": [self.image()]})),
                ({}, MultiValueDict({part: [self.image(), self.image()]}))):
                with self.assertRaises(APIError):
                    photos.submit(request, feature, photos._action(feature), self.payload(schema, **fields), **target, files=files)
        self.assertEqual(self.saved_files(), [])

    def test_identical_replay_once_different_bytes_conflict_and_no_hash_receipt(self):
        request, target = self.request(), self.target("patient_photos")
        result, schema = self.upload(request, "patient_photos", target)
        replay, _ = self.upload(request, "patient_photos", target, schema=schema)
        self.assertEqual(replay, result)
        self.assertEqual(len(self.saved_files()), 1)
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 1)
        with self.assertRaises(APIError) as caught:
            self.upload(request, "patient_photos", target, color="black", schema=schema)
        self.assertEqual(caught.exception.code, "submission_conflict")
        stored = json.dumps(SessionStore(request.clinica_native_session.session_key)[mutations.SESSION_KEY])
        self.assertNotIn("synthetic.png", stored)
        self.assertNotIn("sha256", stored)
        self.assertNotIn("foto_perfil", stored)

    def test_stale_scope_and_permission_revocation_do_not_write(self):
        request, target = self.request(), self.target("product_photos")
        schema = photos.prepare(request, "product_photos", **target)
        Producto.objects.filter(pk=target["record_id"]).update(descripcion="Cambio sintético")
        with self.assertRaises(APIError) as caught:
            self.upload(request, "product_photos", target, schema=schema)
        self.assertEqual(caught.exception.code, "revision_conflict")
        actor = self.actor(puede_editar_pacientes=True)
        request, target = self.request(actor=actor), self.target("patient_photos")
        schema = photos.prepare(request, "patient_photos", **target)
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_editar_pacientes=False)
        with self.assertRaises((PermissionDenied, APIError)):
            self.upload(request, "patient_photos", target, schema=schema)
        self.assertEqual(self.saved_files(), [])

    def test_receipts_cannot_cross_feature_or_selected_company_and_stale_append_conflicts(self):
        request = self.request()
        product_schema = photos.prepare(request, "product_photos", **self.target("product_photos"))
        with self.assertRaises(APIError) as caught:
            self.upload(request, "patient_photos", self.target("patient_photos"), schema=product_schema)
        self.assertEqual(caught.exception.code, "form_expired")
        with self.assertRaises(APIError):
            self.upload(self.request("medical_spa"), "product_photos", self.target("product_photos", "medical_spa"), schema=product_schema)
        appointment = self.surgery()
        target = self.target("appointment_photos", appointment=appointment)
        first = photos.prepare(request, "appointment_photos", **target)
        stale = photos.prepare(request, "appointment_photos", **target)
        self.upload(request, "appointment_photos", target, schema=first)
        with self.assertRaises(APIError) as caught:
            self.upload(request, "appointment_photos", target, schema=stale)
        self.assertEqual(caught.exception.code, "revision_conflict")
        self.assertEqual(CitaCirugiaFoto.objects.count(), 1)

    def test_foreign_patient_product_appointment_relations_are_rejected(self):
        for feature in ("patient_photos", "product_photos"):
            with self.assertRaises(Http404):
                photos.prepare(self.request(), feature, **self.target(feature, "medical_spa"))
        appointment = self.surgery()
        CitaCliente.objects.filter(pk=appointment.pk).update(paciente=self.patients["medical_spa"])
        with self.assertRaises(Http404):
            photos.prepare(self.request(), "appointment_photos", record_id=appointment.pk)
        self.assertEqual(self.saved_files(), [])

    def test_receipt_failure_rolls_back_all_three_saves_and_removes_only_new_files(self):
        appointment = self.surgery()
        for feature in photos.FEATURES:
            request, target = self.request(), self.target(feature, appointment=appointment)
            schema = photos.prepare(request, feature, **target)
            before = self.saved_files()
            with patch.object(mutations, "_store", side_effect=RuntimeError("Synthetic receipt failure")), self.assertRaises(RuntimeError):
                self.upload(request, feature, target, schema=schema)
            self.assertEqual(self.saved_files(), before)
            self.assertEqual(PacienteFotoEvolucion.objects.count(), 0)
            self.assertEqual(CitaCirugiaFoto.objects.count(), 0)
        self.products["hospital_mia"].refresh_from_db()
        self.patients["hospital_mia"].refresh_from_db()
        self.assertFalse(self.products["hospital_mia"].foto)
        self.assertFalse(self.patients["hospital_mia"].foto_perfil)

    def test_unknown_reference_check_keeps_new_bytes_after_failed_transaction(self):
        request, target = self.request(), self.target("patient_photos")
        schema = photos.prepare(request, "patient_photos", **target)
        with patch.object(mutations, "_store", side_effect=RuntimeError("Synthetic receipt failure")), patch.object(
            photos, "_extra_references", side_effect=DatabaseError("Synthetic unknown outcome")), self.assertRaises(RuntimeError):
            self.upload(request, "patient_photos", target, schema=schema)
        self.assertEqual(len(self.saved_files()), 1)
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 0)

    def test_original_helper_silently_skipping_save_is_not_reported_as_success(self):
        appointment = self.surgery()
        request, target = self.request(), self.target("appointment_photos", appointment=appointment)
        schema = photos.prepare(request, "appointment_photos", **target)
        with patch.object(photos, "_guardar_fotos_cirugia_cita", return_value=None), self.assertRaises(APIError) as caught:
            self.upload(request, "appointment_photos", target, schema=schema)
        self.assertEqual(caught.exception.code, "photo_save_unavailable")
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(CitaCirugiaFoto.objects.count(), 0)

    def test_cleanup_checks_all_extra_owners_without_deleting_aliases(self):
        name = "synthetic-extra-reference.png"
        self.assertFalse(photos._extra_references(name))
        for model, field, row in ((Producto, "foto", self.products["hospital_mia"]),
                                 (Paciente, "foto_perfil", self.patients["hospital_mia"])):
            model.objects.filter(pk=row.pk).update(**{field: name})
            self.assertTrue(photos._extra_references(name))
            model.objects.filter(pk=row.pk).update(**{field: ""})
        appointment = self.surgery()
        attachment = CitaCirugiaFoto.objects.create(empresa=self.hospital, cita=appointment, imagen=name)
        self.assertTrue(photos._extra_references(name))
        CitaCirugiaFoto.objects.filter(pk=attachment.pk).update(imagen="")
        ManualReceta.objects.create(empresa=self.hospital, titulo="Referencia sintética", archivo=name)
        self.assertTrue(photos._extra_references(name))

    def test_protected_reads_require_original_read_guard_and_evolution_alias_proof(self):
        request, target = self.request(), self.target("patient_photos")
        self.upload(request, "patient_photos", target)
        editor = self.actor(puede_editar_pacientes=True)
        with self.assertRaises(PermissionDenied):
            photos.file(self.request(actor=editor), "patient_photos", **target)
        patient = Paciente.objects.get(pk=target["patient_id"])
        PacienteFotoEvolucion.objects.filter(paciente=patient).delete()
        with self.assertRaises(PermissionDenied):
            photos.file(request, "patient_photos", **target)

    def test_product_editor_and_card_agenda_role_do_not_gain_binary_read_permission(self):
        request, target = self.request(), self.target("product_photos")
        self.upload(request, "product_photos", target)
        actor = self.actor(puede_editar_productos=True)
        with self.assertRaises(PermissionDenied):
            photos.file(self.request(actor=actor), "product_photos", **target)
        appointment = self.surgery()
        self.upload(request, "appointment_photos", self.target("appointment_photos", appointment=appointment))
        attachment = CitaCirugiaFoto.objects.get(cita=appointment)
        cards = self.actor(puede_ver_calendario=True, solo_tarjetas_pacientes=True)
        with self.assertRaises((PermissionDenied, Http404)):
            photos.file(self.request(actor=cards), "appointment_photos", record_id=appointment.pk, photo_id=attachment.pk)

    def test_foreign_photo_aliases_and_wrong_prefix_never_open_bytes(self):
        request, target = self.request(), self.target("patient_photos")
        self.upload(request, "patient_photos", target)
        patient = Paciente.objects.get(pk=target["patient_id"])
        original = patient.foto_perfil.name
        for model, field, row in ((Paciente, "foto_perfil", self.patients["medical_spa"]),
                                 (Producto, "foto", self.products["medical_spa"])):
            model.objects.filter(pk=row.pk).update(**{field: original})
            with self.assertRaises(PermissionDenied):
                photos.file(request, "patient_photos", **target)
            model.objects.filter(pk=row.pk).update(**{field: ""})
        foreign = ExamenPaciente.objects.create(empresa=self.companies["medical_spa"], paciente=self.patients["medical_spa"],
            titulo="Alias sintético ajeno", archivo=original)
        with self.assertRaises(PermissionDenied):
            photos.file(request, "patient_photos", **target)
        foreign.delete()
        for name in ("../outside.png", "productos/fotos/foreign.png", "C:/outside.png"):
            Paciente.objects.filter(pk=patient.pk).update(foto_perfil=name)
            with self.assertRaises(PermissionDenied):
                photos.file(request, "patient_photos", **target)
        Paciente.objects.filter(pk=patient.pk).update(foto_perfil=original)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(PermissionDenied):
            photos.file(request, "patient_photos", **target)

    def test_unsupported_storage_fails_without_database_or_original_bytes_changes(self):
        request, target = self.request(), self.target("product_photos")
        for storage in (InMemoryStorage(), FileSystemStorage(location=str(self.media), allow_overwrite=True)):
            schema = photos.prepare(request, "product_photos", **target)
            with patch.object(Producto._meta.get_field("foto"), "storage", storage), self.assertRaises(APIError) as caught:
                self.upload(request, "product_photos", target, schema=schema)
            self.assertEqual(caught.exception.code, "storage_unavailable")
        self.assertEqual(self.saved_files(), [])

    def test_metadata_descriptor_keeps_read_and_upload_authority_independent(self):
        appointment = self.surgery()
        for feature in photos.FEATURES:
            request, target = self.request(), self.target(feature, appointment=appointment)
            value = photos.descriptor(request, feature, **target)
            self.assertEqual(set(value), {"scope", "label", "can_upload", "can_read"})
            self.assertEqual(value["scope"], photos._scope(feature, photos._action(feature), **target))
            self.assertTrue(value["can_upload"])
            self.assertTrue(value["can_read"])
            with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
                readonly = photos.descriptor(request, feature, **target)
            self.assertFalse(readonly["can_upload"])
            self.assertTrue(readonly["can_read"])
            self.assertNotIn("clinica/", json.dumps(value))
        for feature, permission in (("patient_photos", "puede_editar_pacientes"), ("product_photos", "puede_editar_productos")):
            actor = self.actor(**{permission: True})
            value = photos.descriptor(self.request(actor=actor), feature, **self.target(feature))
            self.assertTrue(value["can_upload"])
            self.assertFalse(value["can_read"])
            with self.assertRaises(PermissionDenied):
                photos.listing(self.request(actor=actor), feature, photos._action(feature), **self.target(feature))

    def test_entry_permissions_never_query_records_or_initialize_catalogs(self):
        request = self.request()
        with CaptureQueriesContext(connection) as captured:
            allowed = photos.permissions(request)
        self.assertEqual(set(allowed), {"workspace_operations_product_photos", "workspace_clinical_patient_photos",
                                       "workspace_clinical_appointment_photos"})
        self.assertTrue(all(allowed.values()))
        for query in captured.captured_queries:
            for model in (Paciente, Producto, CitaCliente, CitaCirugiaFoto, PacienteFotoEvolucion):
                self.assertNotIn('"' + model._meta.db_table + '"', query["sql"])
            self.assertFalse(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")))
        request.user = SimpleNamespace(is_authenticated=False)
        with self.assertNumQueries(0):
            self.assertFalse(any(photos.permissions(request).values()))
        for slug in ("medical_spa", "luque_aestetic"):
            self.assertFalse(photos.permissions(self.request(slug))["workspace_clinical_appointment_photos"])

    def test_empty_single_photos_and_paginated_surgery_gallery_have_closed_metadata(self):
        request, appointment = self.request(), self.surgery()
        for feature in ("patient_photos", "product_photos"):
            target = self.target(feature)
            empty = photos.listing(request, feature, photos._action(feature), **target)
            self.assertEqual(set(empty["data"]), {"scope", "label", "can_upload", "items", "unsupported_count"})
            self.assertEqual(empty["data"]["items"], [])
            self.assertEqual(empty["meta"]["total"], 0)
            self.assertEqual(empty["data"]["unsupported_count"], 0)
            self.upload(request, feature, target)
            gallery = photos.listing(request, feature, photos._action(feature), **target)
            self.assertEqual(gallery["data"]["unsupported_count"], 0)
            item = gallery["data"]["items"][0]
            self.assertIsNone(item["photo_id"])
            self.assertEqual(item["extension"], ".png")
            self.assertEqual(item["mime_type"], "image/png")
            self.assertEqual(item["size"], len(self.image().read()))
            self.assertTrue(item["available"] and item["can_view"])
            self.assertFalse(item["can_share"] or item["too_large"])
            self.assertEqual(set(item), {"photo_id", "extension", "mime_type", "size", "can_view", "can_share", "available", "too_large"})
            self.assertEqual(photos.listing(request, feature, photos._action(feature), **target, page=2)["data"]["items"], [])
        target = self.target("appointment_photos", appointment=appointment)
        for color in ("white", "black", "blue"):
            self.upload(request, "appointment_photos", target, color=color)
        first = photos.listing(request, "appointment_photos", "configure", **target, page_size=2)
        second = photos.listing(request, "appointment_photos", "configure", **target, page=2, page_size=2)
        ids = list(CitaCirugiaFoto.objects.filter(cita=appointment).order_by("-fecha_creacion", "-pk").values_list("pk", flat=True))
        self.assertEqual([item["photo_id"] for item in first["data"]["items"] + second["data"]["items"]], ids)
        self.assertEqual(first["meta"], {"page": 1, "page_size": 2, "total": 3, "has_more": True, "next_page": 2})
        self.assertFalse(second["meta"]["has_more"])
        self.assertNotIn("crm/citas/", json.dumps(first))
        self.assertNotIn("%PDF", json.dumps(first))
        with self.assertRaises(ValueError):
            photos.listing(request, "appointment_photos", "configure", **target, page_size=51)

    def test_legacy_fake_image_bytes_are_never_previewed_and_are_preserved(self):
        appointment, request = self.surgery(), self.request()
        body = b"%PDF-1.4\nSYNTHETIC-OLD-NOT-IMAGE\n%%EOF"
        old_profile = self.storage.save("clinica/pacientes/perfil/synthetic-old-invalid.png", SimpleUploadedFile("synthetic.png", body, "image/png"))
        Paciente.objects.filter(pk=self.patients["hospital_mia"].pk).update(foto_perfil=old_profile)
        PacienteFotoEvolucion.objects.create(empresa=self.hospital, paciente=self.patients["hospital_mia"], imagen=old_profile)
        old_product = self.storage.save("productos/fotos/synthetic-old-invalid.png", SimpleUploadedFile("synthetic.png", body, "image/png"))
        Producto.objects.filter(pk=self.products["hospital_mia"].pk).update(foto=old_product)
        photos._guardar_fotos_cirugia_cita(appointment, [SimpleUploadedFile("synthetic.png", body, "image/png")], self.admin)
        attachment = CitaCirugiaFoto.objects.get(cita=appointment)
        for feature in photos.FEATURES:
            target = self.target(feature, appointment=appointment)
            query = {"photo_id": attachment.pk} if feature == "appointment_photos" else {}
            with self.assertRaises(Http404):
                photos.file(request, feature, **target, **query)
            item = photos.listing(request, feature, photos._action(feature), **target)["data"]["items"][0]
            # Metadata can offer an attempt, but never certifies image bytes;
            # only the protected preview above opens and rejects this file.
            self.assertTrue(item["available"] and item["can_view"])
            self.assertFalse(item["can_share"])
            self.assertFalse(item["too_large"])
        for name in (old_profile, old_product, attachment.imagen.name):
            self.assertEqual((self.media / name).read_bytes(), body)

    def test_oversized_legacy_image_metadata_does_not_open_or_truncate_bytes(self):
        request, target = self.request(), self.target("product_photos")
        self.upload(request, "product_photos", target)
        product = Producto.objects.get(pk=target["record_id"])
        original = (self.media / product.foto.name).read_bytes()
        with patch.object(FileSystemStorage, "size", return_value=40 * documents.MIB), patch.object(
            FileSystemStorage, "open", side_effect=AssertionError("Oversized bytes must not open")):
            with self.assertRaises(APIError) as caught:
                photos.file(request, "product_photos", **target)
            self.assertEqual(caught.exception.code, "document_too_large")
            item = photos.listing(request, "product_photos", "edit", **target)["data"]["items"][0]
            self.assertTrue(item["too_large"])
            self.assertTrue(item["available"])
            self.assertFalse(item["can_view"] or item["can_share"])
        self.assertEqual((self.media / product.foto.name).read_bytes(), original)

    def test_gallery_rejects_cross_company_attachment_relation_before_projection(self):
        appointment, request = self.surgery(), self.request()
        target = self.target("appointment_photos", appointment=appointment)
        self.upload(request, "appointment_photos", target)
        attachment = CitaCirugiaFoto.objects.get(cita=appointment)
        CitaCirugiaFoto.objects.filter(pk=attachment.pk).update(empresa=self.companies["medical_spa"])
        with self.assertRaises(PermissionDenied):
            photos.listing(request, "appointment_photos", "configure", **target)

    def test_common_registry_preserves_closed_scope_and_no_product_configure_permission(self):
        for feature in photos.FEATURES:
            target = self.target(feature, appointment=self.surgery())
            scope = photos._scope(feature, photos._action(feature), **target)
            self.assertEqual(workspace_contract.validate_scope(scope, target["record_id"]), scope)
        product = self.products["hospital_mia"].pk
        with self.assertRaises(APIError):
            workspace_contract.scope("operations", "product_photos", "configure", product)

    def test_form_target_identity_uses_authorized_names_and_exact_scope_ids_only(self):
        appointment = self.surgery()
        for slug in self.SLUGS:
            patient, product = self.patients[slug], self.products[slug]
            Paciente.objects.filter(pk=patient.pk).update(nombre="<b>Paciente autorizado</b>", telefono="PRIVATE-PHONE")
            Producto.objects.filter(pk=product.pk).update(nombre="<i>Producto autorizado</i>")
            for feature in ("patient_photos", "product_photos"):
                schema = photos.prepare(self.request(slug), feature, **self.target(feature, slug))
                if feature == "patient_photos":
                    self.assertEqual(schema["patient"], {"id": patient.pk, "name": "Paciente autorizado"})
                    self.assertNotIn("subject", schema)
                else:
                    self.assertEqual(schema["subject"], {"id": product.pk, "title": "Producto autorizado"})
                    self.assertNotIn("patient", schema)
                self.assertNotIn("PRIVATE-PHONE", json.dumps(schema))
                self.assertNotIn("<b>", json.dumps(schema))
        CitaCliente.objects.filter(pk=appointment.pk).update(titulo="PRIVATE-APPOINTMENT-TITLE", cirugia_detalle="PRIVATE-SURGERY-NOTES")
        for slug in ("hospital_mia", "serviciosmedicos"):
            schema = photos.prepare(self.request(slug), "appointment_photos", record_id=appointment.pk)
            self.assertEqual(schema["subject"], {"id": appointment.pk, "title": "Paciente autorizado"})
            self.assertNotIn("PRIVATE-", json.dumps(schema))

    def test_legacy_video_and_heic_are_counted_without_opening_and_photos_remain_paginated(self):
        appointment, request = self.surgery(), self.request()
        target = self.target("appointment_photos", appointment=appointment)
        for color in ("white", "black"):
            self.upload(request, "appointment_photos", target, color=color)
        supported = list(CitaCirugiaFoto.objects.order_by("-fecha_creacion", "-pk").values_list("pk", flat=True))
        photos._guardar_fotos_cirugia_cita(appointment, [
            SimpleUploadedFile("synthetic-old.mp4", b"SYNTHETIC-OLD-VIDEO", "video/mp4"),
            SimpleUploadedFile("synthetic-old.heic", b"SYNTHETIC-OLD-HEIC", "image/heic")], self.admin)
        legacy = list(CitaCirugiaFoto.objects.exclude(pk__in=supported))
        before = {name: (self.media / name).read_bytes() for name in self.saved_files()}
        with patch.object(FileSystemStorage, "open", side_effect=AssertionError("Metadata must not open bytes")):
            first = photos.listing(request, "appointment_photos", "configure", **target, page_size=1)
            second = photos.listing(request, "appointment_photos", "configure", **target, page=2, page_size=1)
            for row in legacy:
                with self.assertRaises(PermissionDenied):
                    photos.file(request, "appointment_photos", **target, photo_id=row.pk)
        self.assertEqual(first["data"]["unsupported_count"], 2)
        self.assertEqual(second["data"]["unsupported_count"], 2)
        self.assertEqual(first["meta"], {"page": 1, "page_size": 1, "total": 2, "has_more": True, "next_page": 2})
        self.assertEqual(second["meta"]["total"], 2)
        self.assertFalse(second["meta"]["has_more"])
        self.assertEqual([item["photo_id"] for item in first["data"]["items"] + second["data"]["items"]], supported)
        self.assertEqual(before, {name: (self.media / name).read_bytes() for name in self.saved_files()})

    def test_single_legacy_unsupported_photo_is_counted_and_not_exposed_or_opened(self):
        request = self.request()
        for feature, model, row, part in (("product_photos", Producto, self.products["hospital_mia"], "foto"),
                                          ("patient_photos", Paciente, self.patients["hospital_mia"], "foto_perfil")):
            name = self.storage.save(photos.FEATURES[feature][3] + "synthetic-old.heic",
                SimpleUploadedFile("synthetic.heic", b"SYNTHETIC-OLD-HEIC", "image/heic"))
            model.objects.filter(pk=row.pk).update(**{part: name})
            if feature == "patient_photos":
                PacienteFotoEvolucion.objects.create(empresa=self.hospital, paciente=row, imagen=name)
            with patch.object(FileSystemStorage, "open", side_effect=AssertionError("Unsupported bytes must not open")):
                for page in (1, 2):
                    gallery = photos.listing(request, feature, photos._action(feature), **self.target(feature), page=page)
                    self.assertEqual(gallery["data"]["items"], [])
                    self.assertEqual(gallery["data"]["unsupported_count"], 1)
                    self.assertEqual(gallery["meta"]["total"], 0)
                with self.assertRaises(PermissionDenied):
                    photos.file(request, feature, **self.target(feature))
            self.assertEqual((self.media / name).read_bytes(), b"SYNTHETIC-OLD-HEIC")

    def test_unsupported_unsafe_paths_are_quarantined_before_filtering_even_off_page(self):
        appointment, request = self.surgery(), self.request()
        target = self.target("appointment_photos", appointment=appointment)
        self.upload(request, "appointment_photos", target)
        row = CitaCirugiaFoto.objects.create(cita=appointment, empresa=self.hospital, imagen="../outside.heic")
        for name in ("../outside.heic", "productos/fotos/wrong-prefix.mp4", "C:/outside.heic"):
            CitaCirugiaFoto.objects.filter(pk=row.pk).update(imagen=name)
            with self.assertRaises(PermissionDenied):
                photos.listing(request, "appointment_photos", "configure", **target, page=99)
        for feature, model, part, record in (("product_photos", Producto, "foto", self.products["hospital_mia"]),
                                             ("patient_photos", Paciente, "foto_perfil", self.patients["hospital_mia"])):
            model.objects.filter(pk=record.pk).update(**{part: "../outside.heic"})
            with self.assertRaises(PermissionDenied):
                photos.listing(request, feature, photos._action(feature), **self.target(feature))

    def test_unsupported_foreign_aliases_or_attachment_company_still_deny_gallery(self):
        appointment, request = self.surgery(), self.request()
        target = self.target("appointment_photos", appointment=appointment)
        photos._guardar_fotos_cirugia_cita(appointment, [SimpleUploadedFile("synthetic-old.mp4", b"SYNTHETIC-OLD", "video/mp4")], self.admin)
        row = CitaCirugiaFoto.objects.get(cita=appointment)
        foreign = PacienteFotoEvolucion.objects.create(empresa=self.companies["medical_spa"],
            paciente=self.patients["medical_spa"], video=row.imagen.name)
        with self.assertRaises(PermissionDenied):
            photos.listing(request, "appointment_photos", "configure", **target)
        foreign.delete()
        CitaCirugiaFoto.objects.filter(pk=row.pk).update(empresa=self.companies["medical_spa"])
        with self.assertRaises(PermissionDenied):
            photos.listing(request, "appointment_photos", "configure", **target)
        self.assertTrue(self.storage.exists(row.imagen.name))

    def test_supported_gallery_metadata_never_opens_or_decodes_file_bytes(self):
        appointment, request = self.surgery(), self.request()
        for feature in photos.FEATURES:
            target = self.target(feature, appointment=appointment)
            self.upload(request, feature, target)
            with patch.object(FileSystemStorage, "open", side_effect=AssertionError("Metadata must not read bytes")), patch.object(
                photos.forms.ImageField, "clean", side_effect=AssertionError("Metadata must not decode bytes")):
                gallery = photos.listing(request, feature, photos._action(feature), **target)
            self.assertTrue(gallery["data"]["items"][0]["available"])
            self.assertEqual(gallery["data"]["unsupported_count"], 0)

    def test_extension_mismatch_rejects_new_photos_and_old_preview_without_reencoding(self):
        appointment, request = self.surgery(), self.request()
        for feature in photos.FEATURES:
            target = self.target(feature, appointment=appointment)
            schema = photos.prepare(request, feature, **target)
            with self.assertRaises(write_forms.FormErrors):
                photos.submit(request, feature, photos._action(feature), self.payload(schema), **target,
                    files=MultiValueDict({photos.FEATURES[feature][2]: [self.image(name="synthetic.jpg", content_type="image/jpeg")]}))
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 0)
        self.assertEqual(CitaCirugiaFoto.objects.count(), 0)
        body = self.image().read()
        name = self.storage.save("productos/fotos/synthetic-old-mismatch.jpg", SimpleUploadedFile("synthetic.jpg", body, "image/jpeg"))
        Producto.objects.filter(pk=self.products["hospital_mia"].pk).update(foto=name)
        target = self.target("product_photos")
        metadata = photos.listing(request, "product_photos", "edit", **target)["data"]["items"][0]
        self.assertTrue(metadata["available"] and metadata["can_view"])
        with self.assertRaises(Http404):
            photos.file(request, "product_photos", **target)
        self.assertEqual((self.media / name).read_bytes(), body)
