"""Explicit real-PDF renderer check, synthetic data only, never auto-discovered."""
from datetime import date
from io import BytesIO
import os
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import RequestFactory
from pypdf import PdfReader

from clinica.models import RecetaMedica, RecetaMedicaDetalle
from clinica.views import _generar_receta_pdf_bytes
from crm.test_citas_virtuales import _VirtualFixtures
from . import recipes


class NativeRecipePDFRenderTests(_VirtualFixtures):
    def test_original_pdf_generator_preserves_synthetic_content_in_four_companies(self):
        for slug in self.SLUGS:
            company, patient = self.companies[slug], self.patients[slug]
            patient.nombre = "PACIENTE SINTETICO - NO VALIDO"
            patient.save(update_fields=["nombre"])
            recipe = RecetaMedica.objects.create(empresa=company, paciente=patient, fecha=date(2030, 1, 4),
                diagnostico="DOCUMENTO SINTETICO PARA VALIDACION",
                indicaciones="Texto ficticio para comprobar formato. No es una indicacion medica real.",
                observaciones="SOLO PRUEBAS - NO USAR CON PACIENTES", creada_por=self.admin)
            RecetaMedicaDetalle.objects.create(receta=recipe, medicamento_manual="Elemento ficticio de QA",
                cantidad="Texto de prueba", indicaciones="Contenido ficticio sin instrucciones terapeuticas.")
            request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/recipes/1/pdf/", secure=True)
            request.user, request.empresa_erp = self.admin, company
            with patch.object(recipes, "_generar_receta_pdf_bytes", wraps=_generar_receta_pdf_bytes) as original:
                response = recipes.pdf(request, patient.pk, recipe.pk)
            self.assertEqual(response.status_code, 200)
            original.assert_called_once_with(company, patient, recipe, ocultar_datos_paciente=False)
            document = PdfReader(BytesIO(response.content))
            self.assertGreaterEqual(len(document.pages), 1)
            text = " ".join(page.extract_text() or "" for page in document.pages)
            for marker in ("PACIENTE SINTETICO", "DOCUMENTO SINTETICO", "Elemento ficticio de QA", "SOLO PRUEBAS"):
                self.assertIn(marker, text)
            if os.environ.get("CLINICA_NATIVE_RENDER_RECIPE_PDFS") == "1":
                directory = Path(settings.BASE_DIR) / "tmp" / "pdfs" / "native-recipes-20261211"
                directory.mkdir(parents=True, exist_ok=True)
                (directory / f"{slug}-synthetic.pdf").write_bytes(response.content)
