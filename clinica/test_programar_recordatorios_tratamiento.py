from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, Usuario
from crm.models import CitaCliente

from .models import CitaClinica, Paciente, ProfesionalSalud, RecordatorioTratamientoWhatsApp, ServicioClinico


class ProgramarRecordatoriosTratamientoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.empresa = Empresa.objects.create(
            nombre="Hospital QA", slug="hospital_mia", rtn="RECORDATORIOS-QA", tipo_solucion="clinica",
            estado_licencia="activa",
        )
        EmpresaModulo.objects.create(empresa=cls.empresa, modulo=modulo, activo=True)
        cls.usuario = Usuario.objects.create_user(
            username="recordatorios-qa", empresa=cls.empresa, es_administrador_empresa=True,
        )
        cls.paciente = Paciente.objects.create(
            empresa=cls.empresa, nombre="Paciente QA", expediente_codigo="REM-01", whatsapp="9999-0042",
            identidad="0801200000042",
        )
        cls.profesional = ProfesionalSalud.objects.create(empresa=cls.empresa, nombre="Doctora QA")
        cls.servicio = ServicioClinico.objects.create(empresa=cls.empresa, nombre="Control de seguimiento", categoria="control")

    def setUp(self):
        self.client.force_login(self.usuario)
        self.url = reverse("clinica_crear_recordatorios_tratamiento", args=[self.empresa.slug, self.paciente.pk])
        self.fecha = timezone.localdate() + timedelta(days=2)

    def datos(self):
        return {
            "tratamiento[]": "Control de seguimiento", "fecha[]": self.fecha.isoformat(),
            "fecha_recomendada[]": (self.fecha + timedelta(days=3)).isoformat(),
            "hora[]": "02:30", "periodo[]": "PM", "profesional[]": str(self.profesional.pk),
            "servicio[]": "", "nota[]": "Nota interna QA", "whatsapp_autorizado": "1", "next": "seguimientos",
        }

    @patch("crm.services._post_whatsapp")
    def test_programa_una_vez_sin_ocupar_agenda_ni_enviar_al_guardar(self, enviar):
        for _ in range(2):
            self.assertEqual(self.client.post(self.url, self.datos()).status_code, 302)
        recordatorio = RecordatorioTratamientoWhatsApp.objects.get()
        self.assertEqual(recordatorio.estado, "pendiente")
        self.assertEqual(recordatorio.servicio, self.servicio)
        self.assertEqual(recordatorio.fecha_recomendada, self.fecha + timedelta(days=3))
        local = timezone.localtime(recordatorio.programada_para)
        self.assertEqual((local.date(), local.hour, local.minute), (self.fecha, 14, 30))
        self.assertFalse(CitaClinica.objects.exists())
        self.assertFalse(CitaCliente.objects.exists())
        enviar.assert_not_called()

    def test_rechaza_programacion_sin_consentimiento_y_sin_servicio(self):
        datos = self.datos()
        del datos["whatsapp_autorizado"]
        self.assertEqual(self.client.post(self.url, datos).status_code, 302)
        datos = {**self.datos(), "tratamiento[]": "No existe en catálogo"}
        self.assertEqual(self.client.post(self.url, datos).status_code, 302)
        self.assertFalse(RecordatorioTratamientoWhatsApp.objects.exists())
        self.assertFalse(CitaClinica.objects.exists())

    def test_no_permite_recordatorio_si_el_contacto_es_compartido(self):
        Paciente.objects.create(
            empresa=self.empresa, nombre="Otro QA", expediente_codigo="REM-02", whatsapp="+504 9999 0042",
            identidad="0801200000043",
        )
        self.assertEqual(self.client.post(self.url, self.datos()).status_code, 302)
        self.assertFalse(RecordatorioTratamientoWhatsApp.objects.exists())
        self.assertFalse(CitaClinica.objects.exists())
