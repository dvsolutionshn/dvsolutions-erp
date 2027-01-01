"""Pure checks for the additional Evolution-only APP upload envelope."""
import re
import unittest
from unittest.mock import MagicMock, patch

from deploy import mobile_annex_media_nginx as nginx
from deploy import mobile_annex_200mb_nginx as previous
from deploy import mobile_surgery_uploads_nginx as original
from deploy import mobile_upload_completion_nginx as surgery500
from deploy.test_mobile_surgery_uploads_release import NGINX


def old_proxy(source=NGINX):
    return previous.patch_nginx(surgery500.patch_nginx(original.patch_nginx(source)))


class EvolutionNginxTests(unittest.TestCase):
    def test_only_new_block_is_added_and_every_original_byte_is_retained(self):
        source = old_proxy()
        result = nginx.patch_nginx(source)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], source)
        self.assertEqual(result.count("client_max_body_size 25M;"), 1)
        self.assertEqual(result.count("client_max_body_size 501M;"), 1)
        self.assertEqual(result.count("client_max_body_size 201M;"), 2)
        self.assertEqual(nginx.MAX_FILES_BYTES, 209715200)
        self.assertEqual(nginx.BODY_LIMIT, "201M")

    def test_private_media_guard_and_sameorigin_header_are_preserved_exactly(self):
        private = ("    " + previous.PRIVATE_MEDIA_LOCATION + " {\n"
                   "        proxy_pass http://127.0.0.1:8001;\n"
                   '        add_header X-Frame-Options "SAMEORIGIN" always;\n'
                   "    }\n")
        source = old_proxy(NGINX.replace("    location / {", private + "    location / {"))
        result = nginx.patch_nginx(source)
        self.assertIn(private, result)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], source)
        self.assertEqual(nginx.patch_nginx(result), result)

    def test_location_matches_only_four_exact_evolution_app_aliases(self):
        regex = re.compile(nginx.LOCATION.removeprefix("location ~ "))
        for slug in nginx.SLUGS:
            path = nginx._path(slug).split("?", 1)[0]
            self.assertIsNotNone(regex.fullmatch(path))
            self.assertIsNotNone(regex.fullmatch(path.replace("/1/", "/123456/")))
            for bad in (path.removesuffix("app/"), path + "extra", path.removesuffix("/"),
                        path.replace("evolucion/registrar", "examenes/subir"),
                        path.replace("evolucion/registrar", "documentos/incapacidad/subir"),
                        f"/{slug}/dashboard/citas/app/", f"/{slug}/dashboard/facturacion/",
                        "/media/clinica/pacientes/evolucion/synthetic.jpg"):
                self.assertIsNone(regex.fullmatch(bad))
        self.assertIsNone(regex.fullmatch("/outside_upload_scope/dashboard/clinica/pacientes/1/evolucion/registrar/app/"))

    def test_new_block_is_idempotent_and_partial_or_tampered_blocks_fail_closed(self):
        result = nginx.patch_nginx(old_proxy())
        self.assertEqual(nginx.patch_nginx(result), result)
        for bad in (result.replace(nginx.BEGIN, ""), result.replace(nginx.END, ""), result + result,
                    result.replace("evolucion/registrar/app/", "evolucion/registrar/", 1),
                    result.replace("client_max_body_size 201M;", "client_max_body_size 202M;", 1),
                    result.replace("hospital_mia|medical_spa", "hospital_mia|other_company", 1)):
            with self.subTest(source=bad[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(bad)

    def test_missing_prior_block_or_changed_default_and_unreviewed_proxy_are_rejected(self):
        source = old_proxy()
        for bad in (NGINX, surgery500.patch_nginx(original.patch_nginx(NGINX)),
                    source.replace(previous.BEGIN, ""), source.replace(previous.END, ""),
                    source.replace("25M;", "30M;"), source.replace("501M;", "502M;"),
                    source.replace("    location / {", "    location ~ /evolucion/registrar/app/ {}\n    location / {"),
                    source.replace("proxy_request_buffering on;", "proxy_request_buffering off;")):
            with self.subTest(source=bad[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(bad)

    def test_inherited_buffering_gets_explicit_on_only_in_new_block(self):
        source = old_proxy(NGINX.replace("        proxy_request_buffering on;\n", ""))
        result = nginx.patch_nginx(source)
        addition = result[result.index(nginx.BEGIN):result.index(nginx.END)]
        self.assertIn("proxy_request_buffering on;", addition)
        start, end = result.index(nginx.BEGIN), result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], source)

    def test_existing_114_safeguards_and_thirteen_evolution_checks_use_no_body(self):
        prior = [{"path": "existing-" + str(index), "status": 413, "body_bytes_sent": 0} for index in range(114)]
        def probe(path, length, expected):
            return {"path": path, "declared_bytes": length, "status": expected, "body_bytes_sent": 0}
        with patch.object(previous, "verify_live_limits", return_value=prior) as old, patch.object(nginx, "header_probe", side_effect=probe) as current:
            results = nginx.verify_live_limits()
        old.assert_called_once_with()
        self.assertEqual(current.call_count, 13)
        self.assertEqual(len(results), 127)
        self.assertEqual(results[:114], prior)
        self.assertTrue(all(row["body_bytes_sent"] == 0 for row in results))
        for slug in nginx.SLUGS:
            self.assertIn(probe(nginx._path(slug), 209715200 + 65536, 100), results)
            self.assertIn(probe(nginx._path(slug), 201 * 1024 * 1024 + 1, 413), results)
            self.assertIn(probe(nginx._path(slug, app=False), 26 * 1024 * 1024, 413), results)

    def test_header_probe_is_fixed_and_sends_only_headers_not_credentials_or_files(self):
        stream = MagicMock()
        stream.recv.return_value = b"HTTP/1.1 100 Continue\r\n\r\n"
        stream.__enter__.return_value = stream
        connection = MagicMock()
        connection.__enter__.return_value = connection
        context = MagicMock()
        context.wrap_socket.return_value = stream
        with patch.object(original.ssl, "create_default_context", return_value=context), patch.object(original.socket, "create_connection", return_value=connection):
            result = nginx.header_probe(nginx._path("hospital_mia"), 209780736, 100)
        wire = stream.sendall.call_args.args[0]
        self.assertEqual(wire.count(b"\r\n\r\n"), 1)
        self.assertTrue(wire.endswith(b"\r\n\r\n"))
        self.assertIn(b"Expect: 100-continue\r\n", wire)
        self.assertNotIn(b"Cookie:", wire)
        self.assertNotIn(b"Authorization:", wire)
        self.assertEqual(result["body_bytes_sent"], 0)

    def test_arbitrary_routes_ids_queries_or_invalid_lengths_fail_before_io(self):
        for path in (nginx._path("hospital_mia").replace("/1/", "/2/"), nginx._path("hospital_mia") + "&secret=1", "/", "/hospital_mia/dashboard/facturacion/"):
            with patch.object(original.ssl, "create_default_context") as network:
                with self.assertRaises(nginx.OverlayError):
                    nginx.header_probe(path, 1, 100)
                network.assert_not_called()
        for size in (True, 0, -1, "209715200"):
            with self.assertRaises(nginx.OverlayError):
                nginx.header_probe(nginx._path("hospital_mia"), size, 100)

    def test_retry_is_bounded_and_does_not_retry_a_clinical_form(self):
        clock = [0.0]
        with (patch.object(nginx, "_probe_limits_once", side_effect=nginx.OverlayError("synthetic")) as attempts,
              patch.object(nginx.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(nginx.time, "sleep", side_effect=lambda duration: clock.__setitem__(0, clock[0] + duration))):
            with self.assertRaises(nginx.OverlayError):
                nginx.verify_live_limits()
        self.assertLessEqual(attempts.call_count, 22)


if __name__ == "__main__":
    unittest.main()
