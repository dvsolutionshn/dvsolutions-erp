"""Independent full-directory regression/policy tests; synthetic memory only.

Use config.settings_native_api_test / NoNetworkRunner. The original app URL is
retained: these tests do not certify the deployment's private device policy.
"""
import ast
from contextlib import ExitStack
from datetime import timedelta
import json
from pathlib import Path
import subprocess
from unittest.mock import patch
from urllib.parse import quote, urlencode

from django.core.handlers.exception import convert_exception_to_response
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from clinica.models import Paciente
from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm import mobile_pwa_panels as panels, views
from crm.models import CitaCliente


class MobilePatientDirectoryPolicyTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    BASE = "f68bc49e3a96cd3f1d01eebecb73f2fbc7b4bf02"
    META = {"patients", "total", "total_all", "page", "page_size", "has_more", "next_page", "recent_ids"}

    @classmethod
    def setUpTestData(cls):
        cls.companies = {slug: Empresa.objects.create(nombre=f"Directory synthetic {slug}", slug=slug,
            rtn=f"DIR-QA-{number}", tipo_solucion="clinica", estado_licencia="activa")
            for number, slug in enumerate(cls.SLUGS, 1)}
        cls.company = cls.companies[cls.SLUGS[0]]
        cls.external = Empresa.objects.create(nombre="Foreign directory synthetic", slug="directory-outside-qa",
            rtn="DIR-QA-OUTSIDE", tipo_solucion="clinica", estado_licencia="activa")
        for code in ("clinica_medica", "agenda_citas", "crm_marketing", "facturacion"):
            module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": f"Synthetic {code}"})
            for company in (*cls.companies.values(), cls.external):
                EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
        base = dict(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_citas=True, puede_ver_calendario=True, puede_crear_citas=True, puede_ver_pacientes=True)
        cls.actors = {}
        for name, extra in (("doctor", {"puede_ver_datos_generales_paciente": True}),
                            ("limited", {}), ("cards", {"puede_ver_datos_generales_paciente": True, "solo_tarjetas_pacientes": True})):
            role = RolSistema.objects.create(nombre=f"Directory {name} synthetic", codigo=f"directory-{name}-qa", **base, **extra)
            actor = Usuario.objects.create_user(username=f"directory-{name}-qa", password="synthetic-only",
                empresa=cls.company, rol_sistema=role)
            actor.empresas_acceso.add(*cls.companies.values())
            cls.actors[name] = actor
        cls.old, cls.own_ids = {}, {}
        for company in cls.companies.values():
            rows = Paciente.objects.bulk_create([Paciente(empresa=company, nombre=f"Synthetic patient {number:04d}",
                expediente_codigo=f"SYN-EXP-{number:04d}", identidad=f"08012026{number:05d}",
                telefono=f"555{number:05d}", correo=f"synthetic-{number:04d}@example.invalid",
                notas_privadas="PRIVATE_NOTE_NEVER_SEARCH_OR_EXPORT") for number in range(1, 551)])
            old = rows[0]
            Paciente.objects.filter(pk=old.pk).update(nombre="Ángela antigua 0001", expediente_codigo="OLD-EXP-0001",
                whatsapp="00010001", telefono="00020002", correo="old-one@example.invalid",
                fecha_actualizacion=timezone.now()-timedelta(days=100), no_agendar=True,
                motivo_no_agendar="PRIVATE_RESTRICTION_REASON_NEVER_SEARCH", es_alergico=True, alergias="Synthetic allergy")
            old.refresh_from_db()
            cls.old[company.slug] = old
            cls.own_ids[company.slug] = {row.pk for row in rows}
        cls.foreign = Paciente.objects.bulk_create([Paciente(empresa=cls.external,
            nombre="FOREIGN_UNIQUE_NOT_DISCLOSED", expediente_codigo="FOREIGN-PRIVATE-ID")])[0]
        # Original central Hospital metadata: corresponding own patients share
        # identity across the four authorized companies, not another row's DTO.
        hospital = cls.company
        CitaCliente.objects.bulk_create([CitaCliente(empresa=hospital, paciente=cls.old[hospital.slug],
            titulo="Synthetic original appointment", fecha_hora=timezone.now()+timedelta(days=days), estado="confirmada")
            for days in (-30, -20, 3)])

    def request(self, company=None, *, role="doctor", directory=True, query=None, search=None, favorites=None, raw_header=None):
        company = company or self.company
        params = {"pwa_panel": "patients"}
        if directory:
            params["directory"] = "1"
        params.update(query or {})
        path = reverse("agenda_mobile", args=[company.slug])
        request = RequestFactory().get(path+"?"+urlencode(params, doseq=True))
        request.user = Usuario.objects.get(pk=self.actors[role].pk)
        request.session = {}
        request.resolver_match = resolve(path)
        if search is not None:
            request.META["HTTP_X_CLINICA_PANEL_QUERY"] = quote(search, safe="~()*!.'-")
        if raw_header is not None:
            request.META["HTTP_X_CLINICA_PANEL_QUERY"] = raw_header
        if favorites is not None:
            request.META["HTTP_X_CLINICA_PATIENT_FAVORITES"] = favorites
        return request

    def response(self, company=None, **kwargs):
        request = self.request(company, **kwargs)
        return convert_exception_to_response(lambda item: views.agenda_mobile(item,
            item.resolver_match.kwargs["empresa_slug"]))(request)

    def passive(self, callback):
        with ExitStack() as guards:
            for name in ("_asegurar_pacientes_empresas_clinicas", "_formulario_agenda", "_contexto_calendario",
                         "_configuracion_crm", "asegurar_cuentas_financieras_base_honduras"):
                guards.enter_context(patch.object(views, name, side_effect=AssertionError(f"Directory GET invoked {name}")))
            with CaptureQueriesContext(connection) as queries:
                response = callback()
        writes = [row["sql"] for row in queries if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))]
        self.assertEqual(writes, [])
        response._qa_queries = list(queries)
        return response

    def data(self, response, company, *, directory=True):
        self.assertEqual(response.status_code, 200, response.content[:200])
        envelope = json.loads(response.content)
        self.assertEqual(set(envelope), {"ok", "company", "panel", "data"})
        self.assertEqual((envelope["ok"], envelope["company"], envelope["panel"]), (True, company.slug, "patients"))
        self.assertIn("no-store", response["Cache-Control"])
        data = envelope["data"]
        self.assertEqual(set(data), self.META if directory else {"patients"})
        self.assertTrue({row["id"] for row in data["patients"]} <= self.own_ids[company.slug])
        text = json.dumps(data)
        for secret in ("PRIVATE_NOTE_NEVER_SEARCH_OR_EXPORT", "PRIVATE_RESTRICTION_REASON_NEVER_SEARCH", "FOREIGN_UNIQUE_NOT_DISCLOSED"):
            self.assertNotIn(secret, text)
        return data

    def test_old_patient_after_original_320_is_found_in_all_four_companies(self):
        for company in self.companies.values():
            with self.subTest(company=company.slug):
                legacy = self.data(self.passive(lambda: self.response(company, directory=False)), company, directory=False)
                self.assertEqual(len(legacy["patients"]), 320)
                self.assertNotIn(self.old[company.slug].pk, {row["id"] for row in legacy["patients"]})
                found = self.data(self.passive(lambda: self.response(company, search="angela antigua 0001")), company)
                self.assertEqual([row["id"] for row in found["patients"]], [self.old[company.slug].pk])
                self.assertEqual((found["total"], found["total_all"], found["page_size"]), (1, 550, 40))

    def test_complete_pagination_has_all_550_own_records_once_for_every_company(self):
        for company in self.companies.values():
            seen, recent = set(), None
            for page in range(1, 12):
                data = self.data(self.passive(lambda: self.response(company, query={"page": page, "page_size": 50})), company)
                self.assertEqual((data["total"], data["total_all"], data["page"], data["page_size"]), (550, 550, page, 50))
                ids = {row["id"] for row in data["patients"]}
                self.assertFalse(seen & ids)
                seen.update(ids)
                self.assertEqual(data["has_more"], page < 11)
                self.assertEqual(data["next_page"], page+1 if page < 11 else None)
                recent = data["recent_ids"] if recent is None else recent
                self.assertEqual(data["recent_ids"], recent)
            self.assertEqual(seen, self.own_ids[company.slug])

    def test_search_matches_only_original_visible_fields_not_secondary_or_private_values(self):
        for company in self.companies.values():
            for term in ("OLD-EXP-0001", "0801202600001", "00010001", "old-one@example.invalid"):
                data = self.data(self.passive(lambda: self.response(company, search=term)), company)
                self.assertEqual([row["id"] for row in data["patients"]], [self.old[company.slug].pk], term)
            for term in ("00020002", "PRIVATE_NOTE_NEVER_SEARCH_OR_EXPORT", "PRIVATE_RESTRICTION_REASON_NEVER_SEARCH", "FOREIGN_UNIQUE_NOT_DISCLOSED"):
                data = self.data(self.passive(lambda: self.response(company, search=term)), company)
                self.assertEqual(data["patients"], [], term)

    def test_restricted_and_card_only_roles_do_not_gain_directory_or_count_exports(self):
        for company in self.companies.values():
            for role in ("limited", "cards"):
                for query in ({}, {"patient_filter": "restringidos"}, {"patient_filter": "favoritos"}):
                    data = self.data(self.passive(lambda: self.response(company, role=role, query=query, search="0001")), company)
                    self.assertEqual(data["patients"], [])
                    self.assertEqual((data["total"], data["total_all"], data["recent_ids"]), (0, 0, []))
                legacy = self.data(self.passive(lambda: self.response(company, role=role, directory=False)), company, directory=False)
                self.assertEqual(legacy["patients"], [])

    def test_filters_apply_before_pagination_and_never_return_foreign_favorite_ids(self):
        for company in self.companies.values():
            old = self.old[company.slug]
            for selection in ("cita", "alertas", "restringidos", "frecuentes"):
                data = self.data(self.passive(lambda: self.response(company, query={"patient_filter": selection})), company)
                self.assertIn(old.pk, {row["id"] for row in data["patients"]}, selection)
                self.assertEqual(data["total_all"], 550)
            favorite_ids = ",".join(map(str, sorted((old.pk, self.foreign.pk))))
            favorite = self.data(self.passive(lambda: self.response(company, query={"patient_filter": "favoritos"}, favorites=favorite_ids)), company)
            self.assertEqual([row["id"] for row in favorite["patients"]], [old.pk])
            recent = self.data(self.passive(lambda: self.response(company, query={"patient_filter": "recientes"})), company)
            self.assertEqual(recent["total"], 20)
            self.assertNotIn(old.pk, recent["recent_ids"])
            self.assertEqual({row["id"] for row in recent["patients"]}, set(recent["recent_ids"]))

    def test_recent_ids_are_global_and_do_not_become_the_search_results(self):
        for company in self.companies.values():
            initial = self.data(self.passive(lambda: self.response(company)), company)
            old = self.data(self.passive(lambda: self.response(company, search="0001")), company)
            self.assertEqual(old["recent_ids"], initial["recent_ids"])
            self.assertEqual(len(old["recent_ids"]), 20)
            self.assertNotIn(self.old[company.slug].pk, old["recent_ids"])

    def test_malformed_or_url_headers_and_favorites_are_closed_before_any_read_or_write(self):
        vectors = [{"query": {"q": "private query"}}, {"query": {"page_size": 51}}, {"query": {"page": 0}},
            {"query": {"directory": "true"}}, {"query": {"page": [1, 2]}}, {"query": {"patient_filter": "unknown"}},
            {"raw_header": "%ZZ"}, {"raw_header": "%FF"}, {"raw_header": "%00"}, {"raw_header": "x"*201},
            {"favorites": "1,2"}, {"query": {"patient_filter": "favoritos"}, "favorites": "2,1"},
            {"query": {"patient_filter": "favoritos"}, "favorites": "1,1"},
            {"query": {"patient_filter": "favoritos"}, "favorites": "0"},
            {"query": {"patient_filter": "favoritos"}, "favorites": "01"},
            {"query": {"patient_filter": "favoritos"}, "favorites": ",".join(map(str, range(1, 1026)))}]
        for kwargs in vectors:
            with self.subTest(kwargs=kwargs):
                with patch.object(panels, "patients_payload", side_effect=AssertionError("Invalid input reached patient reader")):
                    response = self.passive(lambda: self.response(**kwargs))
                self.assertEqual(response.status_code, 400)
                self.assertFalse(any('FROM "clinica_paciente"' in row["sql"] for row in response._qa_queries))

    def test_legacy_directory_parameters_stay_closed_and_other_readers_keep_original_ast(self):
        for kwargs in ({"query": {"page": 1}}, {"search": "0001"}):
            response = self.passive(lambda: self.response(directory=False, **kwargs))
            self.assertEqual(response.status_code, 400)
        # The opt-in favorites header must not change the legacy parser or DTO.
        # Like any previously unknown header, it is ignored outside directory=1.
        plain = self.data(self.passive(lambda: self.response(directory=False)), self.company, directory=False)
        ignored = self.data(self.passive(lambda: self.response(directory=False, favorites="1")), self.company, directory=False)
        self.assertEqual(ignored, plain)
        repo = Path(__file__).resolve().parents[1]
        baseline = subprocess.check_output(["git", "-C", str(repo), "show", f"{self.BASE}:crm/mobile_pwa_panels.py"])
        original = {node.name: node for node in ast.parse(baseline).body if isinstance(node, ast.FunctionDef)}
        current = {node.name: node for node in ast.parse((repo/"crm/mobile_pwa_panels.py").read_text(encoding="utf-8-sig")).body if isinstance(node, ast.FunctionDef)}
        for name in ("contacts_payload", "quick_products_payload", "inventory_payload", "invoice_rows", "invoices_payload"):
            self.assertEqual(ast.dump(original[name], include_attributes=False), ast.dump(current[name], include_attributes=False), name)
