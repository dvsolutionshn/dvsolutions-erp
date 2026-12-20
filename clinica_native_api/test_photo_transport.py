"""Closed record-photo HTTP routes, with no database or file transport."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve

from . import views


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class NativePhotoTransportTests(SimpleTestCase):
    def setUp(self):
        self.company = SimpleNamespace(pk=1, slug="hospital_mia", nombre="Clínica sintética")
        self.module = SimpleNamespace(_context=Mock(), _scope=Mock(),
            listing=Mock(return_value={"data": {"scope": {}, "items": []}, "meta": {}}),
            submit=Mock(return_value={"id": 7, "saved": True}),
            file=Mock(return_value=SimpleNamespace(name="productos/fotos/PRIVATE-NAME.png")))
        for target, value in (("auth", SimpleNamespace(authenticate_request=lambda request: request)), ("native_photos", self.module)):
            mocked = patch.object(views, target, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def request(self, query="action=edit&record_id=7", *, method="get", data=None, **headers):
        path = "/api/clinica/mobile/v1/workspace/operations/product_photos/?" + query
        factory = RequestFactory()
        request = getattr(factory, method)(path, data or {}, secure=True, **headers)
        request.empresa_erp = self.company
        return request

    def test_photo_file_is_one_additive_route_and_cannot_open_an_arbitrary_feature(self):
        match = resolve("/api/clinica/mobile/v1/workspace/operations/product_photos/file/")
        self.assertEqual(match.url_name, "workspace_photo_file")
        self.assertEqual(views.workspace_photo_file(self.request(), "operations", "suppliers").status_code, 400)
        self.assertEqual(views.workspace_detail(self.request(), "operations", "product_photos", 7).status_code, 404)
        self.module.file.assert_not_called()

    def test_photo_list_keeps_exact_record_scope_and_paging(self):
        response = views.workspace_collection(self.request("action=edit&record_id=7&page=2&page_size=10"), "operations", "product_photos")
        self.assertEqual(response.status_code, 200)
        self.module.listing.assert_called_once_with(self.module.listing.call_args.args[0], "product_photos", "edit",
            record_id=7, patient_id=None, page=2, page_size=10)

    def test_unknown_duplicate_or_foreign_context_is_rejected_before_adapter(self):
        for query in ("action=edit&record_id=7&record_id=8", "action=edit&record_id=7&path=/private.png",
                "action=edit&record_id=7&patient_id=8", "action=configure&record_id=7", "action=edit&record_id=7&q=patient"):
            with self.subTest(query=query):
                self.assertEqual(views.workspace_collection(self.request(query), "operations", "product_photos").status_code, 400)
        self.module.listing.assert_not_called()

    def test_original_permission_precedes_parsing_and_photo_post_requires_multipart(self):
        self.module._context.side_effect = PermissionDenied
        with patch.object(views, "_multipart_payload") as parse:
            result = views.workspace_collection(self.request(method="post"), "operations", "product_photos")
            self.assertEqual(result.status_code, 403)
            parse.assert_not_called()
        self.module._context.side_effect = None
        request = RequestFactory().post("/?action=edit&record_id=7", "{}", content_type="application/json", secure=True)
        request.empresa_erp = self.company
        self.assertEqual(views.workspace_collection(request, "operations", "product_photos").status_code, 415)
        self.module.submit.assert_not_called()

    def test_photo_multipart_transports_only_one_native_intent_no_extra_controls(self):
        data = {"fields": "{}", "revision": "r" * 64, "submission_key": "a" * 32,
                "foto": SimpleUploadedFile("synthetic.png", b"synthetic", content_type="image/png")}
        request = self.request(method="post", data=data)
        self.assertEqual(views.workspace_collection(request, "operations", "product_photos").status_code, 200)
        kwargs = self.module.submit.call_args.kwargs
        self.assertEqual((kwargs["record_id"], kwargs["patient_id"], set(kwargs["files"])), (7, None, {"foto"}))
        self.module.submit.reset_mock()
        data = {**data, "empresa": "1", "foto": SimpleUploadedFile("synthetic.png", b"synthetic", content_type="image/png")}
        self.assertEqual(views.workspace_collection(self.request(method="post", data=data), "operations", "product_photos").status_code, 400)
        self.module.submit.assert_not_called()

    def test_binary_headers_are_private_and_never_export_original_file_names(self):
        for method in ("get", "head"):
            with patch("clinica.mobile_annexes.respuesta_archivo_anexo_app", return_value=HttpResponse(b"synthetic", content_type="image/png")):
                response = views.workspace_photo_file(self.request(method=method), "operations", "product_photos")
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertIn("foto.png", response["Content-Disposition"])
            self.assertNotIn("PRIVATE-NAME", str(response.headers))
            self.assertEqual(response["X-Clinica-Company"], "hospital_mia")

    def test_browser_cookies_and_disabled_write_flag_stop_before_photo_context(self):
        self.assertEqual(views.workspace_collection(self.request(HTTP_COOKIE="sessionid=browser"), "operations", "product_photos").status_code, 403)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertEqual(views.workspace_collection(self.request(method="post"), "operations", "product_photos").status_code, 503)
        self.module._context.assert_not_called()
