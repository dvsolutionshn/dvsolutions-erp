"""Native clinical-file boundaries, no real storage, accounts or transports."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils.functional import SimpleLazyObject

from . import views


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class ClinicalDocumentBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.company = SimpleNamespace(slug="hospital_mia", nombre="Clínica sintética")
        self.auth = patch.object(views.auth, "authenticate_request", side_effect=self.authorize).start()
        self.addCleanup(patch.stopall)

    def authorize(self, request):
        request.empresa_erp = self.company
        request.user = SimpleNamespace(pk=1)

    def get(self, path="/api/clinica/mobile/v1/patients/1/documents/", **kwargs):
        return self.factory.get(path, HTTP_AUTHORIZATION="Bearer cln_synthetic", **kwargs)

    def post(self, **changes):
        data = {"fields": json.dumps({"titulo": "Documento ficticio"}), "revision": "a" * 64,
                "submission_key": "b" * 32, "archivo": SimpleUploadedFile("example.pdf", b"%PDF-synthetic", "application/pdf")}
        data.update(changes)
        return self.factory.post("/api/clinica/mobile/v1/patients/1/documents/examen/", data,
            HTTP_AUTHORIZATION="Bearer cln_synthetic")

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("Set-Cookie", response)

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_all_new_routes_default_off_before_domain_import_or_authentication(self):
        def unavailable():
            raise AssertionError("Default-disabled transport loaded a domain dependency")
        with patch.object(views, "recipes", SimpleLazyObject(unavailable)), patch.object(views, "documents", SimpleLazyObject(unavailable)):
            cases = [(views.patient_recipes, (1,)), (views.recipe_form, (1,)),
                (views.recipe_options, (1,)), (views.recipe_template, (1, 2)), (views.recipe_detail, (1, 2)),
                (views.recipe_pdf, (1, 2)), (views.patient_documents, (1,)), (views.document_creation_catalog, (1,)), (views.document_form, (1, "examen")),
                (views.document_detail, (1, "examen", 2)), (views.document_file, (1, "examen", 2)),
                (views.clinical_manuals, ()), (views.clinical_manual, (2,)), (views.clinical_manual_file, (2,))]
            for view, args in cases:
                with self.subTest(view=view.__name__):
                    self.assert_error(view(self.get(), *args), 503, "native_api_disabled")
            self.assert_error(views.document_create(self.post(), 1, "examen"), 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_write_flag_precedes_multipart_parsing_and_form_dependencies(self):
        def unavailable():
            raise AssertionError("Disabled write loaded a domain dependency")
        with patch.object(views, "recipes", SimpleLazyObject(unavailable)), patch.object(views, "documents", SimpleLazyObject(unavailable)):
            cases = [(views.recipe_form, self.get(), (1,)), (views.recipe_options, self.get(), (1,)),
                (views.recipe_template, self.get(), (1, 2)), (views.patient_recipes, self.factory.post("/", "{}", content_type="application/json"), (1,)),
                (views.document_creation_catalog, self.get(), (1,)), (views.document_form, self.get(), (1, "examen")), (views.document_create, self.post(), (1, "examen"))]
            for view, request, args in cases:
                self.assert_error(view(request, *args), 503, "native_writes_disabled")
        self.auth.assert_not_called()

    def test_binary_pdf_keeps_auth_company_privacy_and_original_bytes(self):
        original = HttpResponse(b"%PDF-1.4 synthetic", content_type="application/pdf")
        original.set_cookie("sessionid", "must-not-escape")
        original["Set-Cookie"] = "must-not-escape-direct-header"
        with patch.object(views.recipes, "pdf", return_value=original) as render:
            response = views.recipe_pdf(self.get(), 1, 2)
        render.assert_called_once()
        self.assertEqual(response.content, b"%PDF-1.4 synthetic")
        self.assertEqual(response["X-Clinica-Company"], "hospital_mia")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", response["Content-Security-Policy"])
        self.assertFalse(response.cookies)
        self.assertNotIn("Set-Cookie", response)
        self.assertNotIn("Access-Control-Allow-Origin", response)

    def test_binary_endpoint_rejects_non_response_without_leaking_private_details(self):
        with patch.object(views.recipes, "pdf", return_value={"private": "must-not-escape"}):
            response = views.recipe_pdf(self.get(), 1, 2)
        self.assert_error(response, 400, "invalid_request")
        self.assertNotIn(b"private", response.content)

    def test_file_head_and_range_delegate_only_after_auth_with_scoped_ids(self):
        field = SimpleNamespace(name="clinica/examenes/synthetic.png")
        with patch.object(views.documents, "file", return_value=field) as read, \
             patch("clinica.mobile_annexes.respuesta_archivo_anexo_app", return_value=HttpResponse(b"part", status=206)) as respond:
            request = self.get("/file/?part=imagen", HTTP_RANGE="bytes=0-3")
            response = views.document_file(request, 17, "evolucion", 19)
        read.assert_called_once_with(request, 17, "evolucion", 19, part="imagen")
        respond.assert_called_once_with(request, self.company, field)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Type"], "image/png")
        with patch.object(views.documents, "manual_file", return_value=field) as manual, \
             patch("clinica.mobile_annexes.respuesta_archivo_anexo_app", return_value=HttpResponse()) as respond:
            request = self.factory.head("/file/")
            response = views.clinical_manual_file(request, 21)
        manual.assert_called_once_with(request, 21)
        self.assertEqual(response["X-Clinica-Company"], "hospital_mia")

    def test_no_alternate_write_or_delete_on_existing_prescriptions_or_documents(self):
        for method in ("post", "put", "patch", "delete"):
            for view, args in [(views.recipe_detail, (1, 2)), (views.document_detail, (1, "documento", 2)),
                               (views.document_file, (1, "examen", 2)), (views.clinical_manual_file, (2,))]:
                response = view(getattr(self.factory, method)("/"), *args)
                self.assert_error(response, 405, "method_not_allowed")
        self.auth.assert_not_called()

    def test_multipart_uses_exact_fields_and_files_not_url_or_company_from_post(self):
        with patch.object(views.documents, "submit", return_value={"id": 27, "saved": True}) as submit:
            request = self.post()
            response = views.document_create(request, 17, "examen")
        self.assertEqual(response.status_code, 200)
        args = submit.call_args.args
        self.assertEqual(args[1]["fields"], {"titulo": "Documento ficticio"})
        self.assertEqual(set(args[2]), {"archivo"})
        self.assertEqual(args[3:], (17, "examen"))
        for changes in ({"empresa": "foreign"}, {"fields": '{"titulo":"x","titulo":"y"}'},
                        {"fields": '["must-not-accept"]'}, {"fields": ["{}", "{}"]},
                        {"archivo": [SimpleUploadedFile("a.pdf", b"a"), SimpleUploadedFile("b.pdf", b"b")]},
                        {"fields": json.dumps({"titulo": "x" * 65537})}):
            with self.subTest(changes=list(changes)), patch.object(views.documents, "submit") as submit:
                response = views.document_create(self.post(**changes), 17, "examen")
                self.assertIn(response.status_code, (400, 413))
                submit.assert_not_called()

    def test_multipart_length_is_bounded_before_any_file_parser(self):
        for length in ("", "not-size", "-1", str(32 * 1024 * 1024 + 1)):
            request = self.post()
            request.META["CONTENT_LENGTH"] = length
            with patch.object(views.documents, "submit") as submit:
                response = views.document_create(request, 1, "examen")
            self.assertIn(response.status_code, (400, 413))
            submit.assert_not_called()
        response = views.document_create(self.factory.post("/", "{}", content_type="application/json"), 1, "examen")
        self.assert_error(response, 415, "multipart_required")

    def test_cookie_and_browser_transports_never_read_or_export_files(self):
        for headers in ({"HTTP_COOKIE": "sessionid=browser"}, {"HTTP_ORIGIN": "https://example.invalid"},
                        {"HTTP_SEC_FETCH_SITE": "same-origin"}):
            for view, args in ((views.recipe_pdf, (1, 2)), (views.document_file, (1, "examen", 2)), (views.clinical_manual_file, (2,))):
                self.assert_error(view(self.get(**headers), *args), 403, "browser_transport_not_allowed")
        self.auth.assert_not_called()
