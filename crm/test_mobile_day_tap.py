"""Mechanism regression: the previous handler mutated a date-link tap's DOM.

This does not claim to reproduce the doctor's physical iPhone symptom. The
normal current-page VM test separately verifies the updated rendered handler.
"""

from pathlib import Path
from types import SimpleNamespace
import json
import os
import shutil
import subprocess

from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from .test_mobile_calendar_performance import _CalendarMarkup


class NativeDayTapBaselineTests(SimpleTestCase):
    BASE = "1683648e6fb7c34ad99bfad9fad8351b1f32cc7d"
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    def test_original_rendered_handler_fails_the_zero_mutation_tap_contract_in_each_clinic(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is needed for the closed gesture VM")
        repo = Path(__file__).resolve().parent.parent
        source = subprocess.run(["git", "-C", str(repo), "show",
                                 f"{self.BASE}:crm/templates/crm/mobile_calendar_gestures.html"],
                                capture_output=True, check=True, timeout=10).stdout.decode("utf-8")
        template = Template(source)
        env = {key: value for key, value in os.environ.items()
               if key.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        harness = str(Path(__file__).with_name("mobile_calendar_performance_vm.js"))
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                context = {"empresa": SimpleNamespace(slug=slug)}
                old = _CalendarMarkup(template.render(Context(context)))
                media = _CalendarMarkup(render_to_string("crm/mobile_calendar_media.html", context))
                payload = [{"company": slug, "gestures": old.scripts["mobileCalendarGestures"],
                            "media": media.scripts["mobileCalendarMediaController"],
                            "surface": {"data-prev-url": "?vista=dia&fecha=2026-12-01&app=agenda#agenda-app",
                                        "data-next-url": "?vista=dia&fecha=2026-12-03&app=agenda#agenda-app"},
                            "strip": {"data-prev-url": "?vista=dia&fecha=2026-12-01&app=agenda#agenda-app",
                                      "data-next-url": "?vista=dia&fecha=2026-12-03&app=agenda#agenda-app"}}]
                result = subprocess.run([node, harness], input=json.dumps(payload), text=True,
                                        capture_output=True, timeout=15, env=env, check=False)
                self.assertNotEqual(result.returncode, 0, "Baseline must expose the old tap-time DOM mutations")
                self.assertIn("Stationary date taps must not mutate DOM classes", result.stderr)
