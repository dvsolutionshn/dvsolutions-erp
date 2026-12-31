"""Pure local checks for the additional APP-document Nginx envelope."""
import re
import unittest
from unittest.mock import MagicMock, patch

from deploy import mobile_annex_200mb_nginx as nginx
from deploy import mobile_surgery_uploads_nginx as original
from deploy import mobile_upload_completion_nginx as previous
from deploy.test_mobile_surgery_uploads_release import NGINX


def old_500(source=NGINX):
    return previous.patch_nginx(original.patch_nginx(source))


class AnnexNginxTests(unittest.TestCase):
    def test_addition_keeps_every_old_byte_and_surgery_block_unchanged(self):
        before = old_500()
        result = nginx.patch_nginx(before)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], before)
        old_surgery = before[before.index(previous.BEGIN):before.index(previous.END) + len(previous.END)]
        self.assertIn(old_surgery, result)
        self.assertEqual(result.count("client_max_body_size 501M;"), 1)
        self.assertEqual(result.count("client_max_body_size 201M;"), 1)
        self.assertEqual(result.count("client_max_body_size 25M;"), 1)
        self.assertEqual(nginx.MAX_FILES_BYTES, 209715200)
        self.assertEqual(nginx.BODY_LIMIT, "201M")

    def test_regex_matches_only_the_four_portal_document_app_aliases(self):
        regex = re.compile(nginx.LOCATION.removeprefix("location ~ "))
        for slug in nginx.SLUGS:
            for path in nginx._aliases(slug):
                self.assertIsNotNone(regex.fullmatch(path))
                self.assertIsNotNone(regex.fullmatch(path.replace("/1/", "/987654/")))
                self.assertIsNone(regex.fullmatch(path.removesuffix("app/")))
                self.assertIsNone(regex.fullmatch(path + "extra"))
                self.assertIsNone(regex.fullmatch(path.removesuffix("/")))
            for path in (f"/{slug}/dashboard/clinica/pacientes/1/documentos/incapacidad/subir/app/",
                         f"/{slug}/dashboard/clinica/pacientes/1/documentos/unknown/subir/app/",
                         f"/{slug}/dashboard/clinica/pacientes/1/evolucion/registrar/",
                         f"/{slug}/dashboard/clinica/recetas/manuales/crear/",
                         f"/{slug}/dashboard/facturacion/", f"/{slug}/dashboard/citas/app/"):
                self.assertIsNone(regex.fullmatch(path))
        self.assertIsNone(regex.fullmatch("/outside_upload_scope/dashboard/clinica/pacientes/1/examenes/subir/app/"))
        self.assertIsNone(regex.fullmatch("/hospital_mia/clinica/pacientes/1/examenes/subir/app/"))

    def test_patch_is_idempotent_and_new_block_tampering_is_rejected(self):
        result = nginx.patch_nginx(old_500())
        self.assertEqual(nginx.patch_nginx(result), result)
        for source in (result.replace(nginx.BEGIN, ""), result.replace(nginx.END, ""), result + result,
                       result.replace("client_max_body_size 201M;", "client_max_body_size 202M;"),
                       result.replace("examenes/subir/app/", "examenes/subir/", 1),
                       result.replace("detalle_remision", "incapacidad", 1),
                       result.replace(nginx.BEGIN, "TMP").replace(nginx.END, nginx.BEGIN).replace("TMP", nginx.END)):
            with self.subTest(source=source[:60]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_old_500_and_default_policy_tampering_fail_closed(self):
        before = old_500()
        for source in (NGINX, original.patch_nginx(NGINX),
                       before.replace("501M;", "502M;"), before.replace("25M;", "30M;"),
                       before.replace(previous.BEGIN, ""), before.replace(previous.END, ""),
                       before.replace("proxy_pass http://127.0.0.1:8001;", "proxy_pass http://127.0.0.1:8002;"),
                       before.replace("hospital_mia|medical_spa", "hospital_mia|outside_scope", 1)):
            with self.subTest(source=source[:50]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_existing_clinical_location_or_unreviewed_default_proxy_is_rejected(self):
        before = old_500()
        for source in (before.replace("    location / {", "    location ~ /examenes/subir/app/ {}\n    location / {"),
                       before.replace("        proxy_read_timeout 180;", "        include /synthetic/unreviewed;"),
                       before.replace("        proxy_read_timeout 180;", "        rewrite ^ /changed break;"),
                       before.replace("proxy_request_buffering on;", "proxy_request_buffering off;")):
            with self.subTest(source=source[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_exact_private_media_guard_is_disjoint_and_preserved_byte_for_byte(self):
        private = ("    " + nginx.PRIVATE_MEDIA_LOCATION + " {\n"
                   "        proxy_pass http://127.0.0.1:8001;\n"
                   "        proxy_set_header X-Private-Media protected;\n"
                   "    }\n")
        # The private reader predates the surgery overlay, exactly as on the
        # active server. Build that reviewed historical order, not a mutation
        # inserted between an already marked surgery block and its anchor.
        before = old_500(NGINX.replace("    location / {", private + "    location / {"))
        result = nginx.patch_nginx(before)
        self.assertIn(private, result)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], before)
        self.assertEqual(nginx.patch_nginx(result), result)
        regex = re.compile(nginx.PRIVATE_MEDIA_LOCATION.removeprefix("location ~ "))
        self.assertIsNotNone(regex.match("/media/clinica/pacientes/evolucion/synthetic.jpg"))
        for slug in nginx.SLUGS:
            for alias in nginx._aliases(slug):
                self.assertIsNone(regex.match(alias))
        changed = before.replace(nginx.PRIVATE_MEDIA_LOCATION, nginx.PRIVATE_MEDIA_LOCATION + "|^/hospital_mia/dashboard/clinica/")
        with self.assertRaises(nginx.OverlayError):
            nginx.patch_nginx(changed)

    def test_buffering_is_explicit_when_default_inherits_it(self):
        before = old_500(NGINX.replace("        proxy_request_buffering on;\n", ""))
        result = nginx.patch_nginx(before)
        block = result[result.index(nginx.BEGIN):result.index(nginx.END)]
        self.assertIn("proxy_request_buffering on;", block)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], before)

    def test_only_fixed_zero_body_probes_cover_both_envelopes_and_pc_exclusions(self):
        def probe(path, length, status):
            return {"path": path, "declared_bytes": length, "status": status, "body_bytes_sent": 0}
        with patch.object(original, "header_probe", side_effect=probe) as old_probe, patch.object(
            nginx, "header_probe", side_effect=probe,
        ) as new_probe:
            results = nginx.verify_live_limits()
        self.assertEqual(old_probe.call_count, 13)
        self.assertEqual(new_probe.call_count, 101)
        self.assertEqual(len(results), 114)
        self.assertTrue(all(item["body_bytes_sent"] == 0 for item in results))
        self.assertEqual(sum(item["status"] == 100 for item in results), 32)
        for slug in nginx.SLUGS:
            for path in nginx._aliases(slug):
                self.assertIn(probe(path + "?app=1", 209715200 + 65536, 100), results)
                self.assertIn(probe(path + "?app=1", 201 * 1024 * 1024 + 1, 413), results)
                self.assertIn(probe(path.removesuffix("app/"), 26 * 1024 * 1024, 413), results)

    def test_live_probe_retries_are_bounded_and_never_retry_a_form(self):
        clock = [0.0]
        with (patch.object(nginx, "_probe_limits_once", side_effect=nginx.OverlayError("synthetic mismatch")) as probe,
              patch.object(nginx.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(nginx.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay))):
            with self.assertRaises(nginx.OverlayError):
                nginx.verify_live_limits()
        self.assertLessEqual(probe.call_count, 21)
        self.assertEqual(clock[0], 5)

    def test_header_probe_rejects_other_ids_arbitrary_paths_and_query_before_io(self):
        for path in ("/hospital_mia/dashboard/clinica/pacientes/2/examenes/subir/app/",
                     "/hospital_mia/dashboard/clinica/pacientes/1/examenes/subir/app/?app=1&outside=1", "/outside/"):
            with patch.object(original.socket, "create_connection") as connect:
                with self.assertRaises(nginx.OverlayError):
                    nginx.header_probe(path, 1, 100)
                connect.assert_not_called()

    def test_header_probe_sends_headers_only_without_cookies_or_payload(self):
        connection, stream = MagicMock(), MagicMock()
        stream.recv.return_value = b"HTTP/1.1 100 Continue\r\n"
        connection.__enter__.return_value = connection
        connection.wrap_socket = None
        context = MagicMock()
        context.wrap_socket.return_value.__enter__.return_value = stream
        path = nginx._aliases("hospital_mia")[0] + "?app=1"
        with patch.object(original.socket, "create_connection", return_value=connection), patch.object(
            original.ssl, "create_default_context", return_value=context,
        ):
            result = nginx.header_probe(path, 209715200 + 65536, 100)
        body = stream.sendall.call_args.args[0]
        self.assertTrue(body.endswith(b"\r\n\r\n"))
        self.assertEqual(body.count(b"\r\n\r\n"), 1)
        self.assertNotIn(b"Cookie:", body)
        self.assertIn(b"Expect: 100-continue", body)
        self.assertEqual(result["body_bytes_sent"], 0)


if __name__ == "__main__":
    unittest.main()
