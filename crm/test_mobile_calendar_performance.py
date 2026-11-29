"""Focused synthetic regression tests for four-clinic calendar startup.

Run with the repository's isolated SQLite-memory runner. No uploaded files,
patient data, browser requests, or external transports are needed here.
"""

from datetime import datetime, timedelta, timezone as datetime_timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse

from .models import CitaCirugiaFoto, CitaCliente
from .test_citas_virtuales import _VirtualFixtures


class _CalendarMarkup(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.nodes = []
        self.scripts = {}
        self._script = None
        self.feed(content.decode() if isinstance(content, bytes) else content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.nodes.append((tag, attrs))
        if tag == "script":
            self._script = attrs.get("id")
            if self._script:
                self.scripts[self._script] = ""

    def handle_endtag(self, tag):
        if tag == "script":
            self._script = None

    def handle_data(self, data):
        if self._script:
            self.scripts[self._script] += data


class MobileCalendarStartupPerformanceTests(_VirtualFixtures):
    NOW = datetime(2026, 11, 29, 18, tzinfo=datetime_timezone.utc)
    VIEWS = ("dia", "semana", "mes", "anio", "agenda", "proximas")
    SUMMARY_VIEWS = ("semana", "mes", "anio")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin.empresas_acceso.add(cls.companies["virtual_outside"])
        cls.appointments = {}
        for slug, company in cls.companies.items():
            patient = cls.patients[slug]
            patient.foto_perfil = f"qa-calendar/avatar-{slug}.jpg"
            patient.save(update_fields=["foto_perfil"])
            appointment = CitaCliente.objects.create(
                empresa=company, paciente=patient,
                profesional_salud=cls.professionals[slug], servicio_clinico=cls.services[slug],
                titulo="Consulta virtual de prueba", fecha_hora=cls.NOW + timedelta(hours=1),
                virtual=True, pagada=True, estado="pendiente",
                observacion="PRIVATE-CALENDAR-OBSERVATION-QA",
                cirugia_detalle="PRIVATE-CALENDAR-SURGERY-QA",
            )
            cls.appointments[slug] = appointment
            for extension in ("jpg", "mp4"):
                CitaCirugiaFoto.objects.create(
                    empresa=company, cita=appointment,
                    imagen=f"qa-calendar/surgery-{slug}.{extension}",
                    descripcion="Synthetic media; no file is uploaded",
                )

    def calendar(self, slug="hospital_mia", view="dia", **params):
        response = self.client.get(reverse("agenda_mobile", args=[slug]), {
            "vista": view, "fecha": self.NOW.date().isoformat(), "app": "agenda", **params,
        })
        self.assertEqual(response.status_code, 200)
        return response, _CalendarMarkup(response.content)

    @staticmethod
    def action_ids(markup):
        return {attrs["id"] for _, attrs in markup.nodes if attrs.get("id", "").startswith("actions-")}

    def test_four_clinic_six_view_two_role_matrix_defers_media_and_preserves_actions(self):
        """48 real Django renders; summary views do not build hidden detail trees."""
        # Prime both synthetic sessions before comparing records: force_login
        # intentionally updates last_login, whereas calendar GET must not.
        for user in (self.admin, self.reader):
            self.client.force_login(user)
        before = (list(CitaCliente.objects.order_by("pk").values()), self.access_snapshot())
        for user in (self.admin, self.reader):
            self.client.force_login(user)
            for slug in self.SLUGS:
                for view in self.VIEWS:
                    with self.subTest(user=user.username, company=slug, view=view):
                        response, markup = self.calendar(slug, view)
                        self.assertIn("mobileCalendarGestures", markup.scripts)
                        self.assertIn("mobileCalendarMediaController", markup.scripts)
                        self.assertEqual(response.context["fecha_seleccionada"], self.NOW.date())
                        self.assertTrue(response.context["citas"])
                        active_media = [attrs for tag, attrs in markup.nodes if tag in ("img", "video", "source")
                                        and any("qa-calendar/surgery-" in (attrs.get(key) or "")
                                                for key in ("src", "srcset", "poster"))]
                        self.assertEqual(active_media, [], "Hidden surgery files must never load at startup")
                        deferred = [(tag, attrs) for tag, attrs in markup.nodes if "data-mobile-media-src" in attrs]
                        if view in self.SUMMARY_VIEWS:
                            self.assertFalse(self.action_ids(markup))
                            self.assertFalse(deferred)
                            self.assertFalse([attrs for _, attrs in markup.nodes if "data-cita-actions" in attrs])
                            self.assertTrue([attrs for tag, attrs in markup.nodes
                                             if tag == "a" and "mobile-period-card" in attrs.get("class", "").split()])
                        else:
                            self.assertTrue(self.action_ids(markup))
                            for _, attrs in markup.nodes:
                                if "data-cita-actions" in attrs:
                                    self.assertIn("actions-" + attrs["data-cita-actions"], self.action_ids(markup))
                            if response.context["agenda_ver_detalles_clinicos"]:
                                self.assertTrue(deferred)
                                for tag, attrs in deferred:
                                    self.assertNotIn("src", attrs)
                                    if tag == "video":
                                        self.assertEqual(attrs.get("preload"), "none")
                                    self.assertTrue(any(tag2 == "a" and attrs2.get("href") == attrs["data-mobile-media-src"]
                                                        for tag2, attrs2 in markup.nodes), "Original authorized file link remains")
                        self.assertContains(response, "Virtual")
                        self.assertNotContains(response, "let stripStartX=0")
                        if user == self.reader:
                            self.assertNotContains(response, "PRIVATE-CALENDAR-OBSERVATION-QA")
                            self.assertNotContains(response, "PRIVATE-CALENDAR-SURGERY-QA")
                            self.assertNotContains(response, "qa-calendar/surgery-")
                            self.assertNotContains(response, 'name="virtual"')
        self.assertEqual(before, (list(CitaCliente.objects.order_by("pk").values()), self.access_snapshot()))

    def test_date_filters_paid_virtual_colors_and_native_day_links_stay_intact(self):
        for slug in self.SLUGS:
            service = self.services["hospital_mia"]
            professional = self.professionals["hospital_mia"]
            with self.subTest(company=slug):
                response, markup = self.calendar(slug, "dia", servicio=str(service.pk),
                                                 profesional=str(professional.pk), estado="pendiente")
                self.assertContains(response, "color-servicio-")
                self.assertContains(response, "professional-doctor-luis")
                self.assertContains(response, "Pagada")
                self.assertContains(response, "Virtual")
                date_field = next(attrs for _, attrs in markup.nodes if attrs.get("id") == "mobileDateJump")
                self.assertEqual(date_field["value"], self.NOW.date().isoformat())
                for _, attrs in markup.nodes:
                    if "data-mobile-calendar-swipe" in attrs or "data-day-strip-swipe" in attrs:
                        for name in ("data-prev-url", "data-next-url"):
                            query = parse_qs(urlsplit(attrs[name]).query)
                            self.assertEqual(query["servicio"], [str(service.pk)])
                            self.assertEqual(query["profesional"], [str(professional.pk)])
                            self.assertEqual(query["estado"], ["pendiente"])
                            self.assertEqual(query["app"], ["agenda"])
                historical, historical_markup = self.calendar(slug, "dia", fecha="2025-01-09")
                self.assertEqual(historical.context["fecha_seleccionada"].isoformat(), "2025-01-09")
                self.assertTrue(any(attrs.get("id") == "mobileDateJump" and attrs.get("value") == "2025-01-09"
                                    for _, attrs in historical_markup.nodes))

    def test_hidden_patient_avatars_use_deferred_markup_without_modifying_patient_data(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                response, markup = self.calendar(slug)
                html = response.content.decode()
                self.assertIn("data-mobile-avatar-src", html)
                self.assertIn("constmobileMediaOnDemand=true", html.replace(" ", ""))
                self.assertFalse([attrs for tag, attrs in markup.nodes if tag == "img"
                                  and "qa-calendar/avatar-" in (attrs.get("src") or "")])
                self.patients[slug].refresh_from_db()
                self.assertEqual(self.patients[slug].foto_perfil.name, f"qa-calendar/avatar-{slug}.jpg")

    def test_other_company_keeps_legacy_mobile_media_and_gestures(self):
        for view in ("dia", "mes"):
            with self.subTest(view=view):
                response, markup = self.calendar("virtual_outside", view)
                self.assertNotIn("mobileCalendarGestures", markup.scripts)
                self.assertNotIn("mobileCalendarMediaController", markup.scripts)
                self.assertTrue(self.action_ids(markup))
                legacy = [(tag, attrs) for tag, attrs in markup.nodes if tag in ("img", "video")
                          and "qa-calendar/surgery-virtual_outside" in (attrs.get("src") or "")]
                self.assertEqual(len(legacy), 2)
                self.assertFalse([attrs for _, attrs in markup.nodes if "data-mobile-media-src" in attrs])
                self.assertContains(response, "stripStartX")

    def test_desktop_calendar_does_not_gain_mobile_controller_or_deferred_policy(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                response = self.client.get(reverse("agenda_citas", args=[slug]), {
                    "vista": "dia", "fecha": self.NOW.date().isoformat(),
                })
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "mobileCalendarMediaController")
                self.assertNotContains(response, "mobileCalendarGestures")
                self.assertNotContains(response, "data-mobile-media-src")
                self.assertContains(response, "Virtual")
                self.assertContains(response, "Pagada")

    def test_actual_rendered_gesture_and_media_scripts_in_network_free_vm(self):
        executable = shutil.which("node")
        if not executable:
            self.skipTest("Node is needed for the isolated JavaScript VM regression")
        rendered = []
        for slug in self.SLUGS:
            _, markup = self.calendar(slug)
            surface = next(attrs for _, attrs in markup.nodes if "data-mobile-calendar-swipe" in attrs)
            strip = next(attrs for _, attrs in markup.nodes if "data-day-strip-swipe" in attrs)
            rendered.append({"company": slug, "gestures": markup.scripts["mobileCalendarGestures"],
                             "media": markup.scripts["mobileCalendarMediaController"],
                             "surface": surface, "strip": strip})
        env = {key: value for key, value in os.environ.items()
               if key.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        result = subprocess.run([executable, str(Path(__file__).with_name("mobile_calendar_performance_vm.js"))],
                                input=json.dumps(rendered), text=True, capture_output=True,
                                timeout=30, env=env, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["companies"], list(self.SLUGS))
        self.assertEqual(report["transports"], 0)
        self.assertGreaterEqual(report["checks"], 100)
