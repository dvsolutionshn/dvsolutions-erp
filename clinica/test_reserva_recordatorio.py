from contextlib import contextmanager
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from zoneinfo import ZoneInfo

from crm.models import CitaCliente, ConfiguracionCRM, NotificacionCitaWhatsApp
from core.models import Empresa

from .models import CitaClinica, Paciente, ProfesionalSalud, RecordatorioTratamientoWhatsApp, ServicioClinico
from .recordatorios_tratamiento import huella_contacto_recordatorio, token_recordatorio


class AgendaPublicaPrueba:
    class PublicBookingUnavailable(Exception):
        pass

    def __init__(self, dias):
        self.dias = dias
        self.validaciones = 0
        self.cerrar_horario = False

    def get_public_available_days(self, cita, now=None):
        if cita.pk or cita.fecha_hora <= now + timedelta(days=90):
            raise AssertionError("La disponibilidad nueva debe recibir una candidata que no se guarda.")
        return self.dias

    @contextmanager
    def booking_lock(self, empresa_id):
        with transaction.atomic():
            Empresa.objects.select_for_update().get(pk=empresa_id)
            yield

    def validate_public_slot(self, cita, inicio, now=None):
        self.validaciones += 1
        disponibles = [hora for dia in self.get_public_available_days(cita, now=now) for hora in dia["slots"]]
        if self.cerrar_horario or inicio not in disponibles:
            raise ValidationError("Mensaje interno con información que no puede ver el paciente.")


@override_settings(HOSPITAL_MIA_RECORDATORIOS_TRATAMIENTO_ACTIVOS=True)
class ReservaRecordatorioWhatsAppTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = Empresa.objects.create(
            nombre="Hospital Mía", slug="hospital_mia", rtn="08012026099901",
            tipo_solucion="clinica", estado_licencia="activa",
        )
        cls.paciente = Paciente.objects.create(
            empresa=cls.empresa, nombre="Nombre privado QA", identidad="0801202609999",
            expediente_codigo="MIA-RESERVA-QA", whatsapp="9999-1062",
        )
        cls.servicio = ServicioClinico.objects.create(
            empresa=cls.empresa, nombre="Servicio clínico privado QA", categoria="consulta", duracion_minutos=45,
        )
        cls.profesional = ProfesionalSalud.objects.create(
            empresa=cls.empresa, nombre="Profesional privado QA",
        )
        ConfiguracionCRM.objects.create(empresa=cls.empresa, whatsapp_numero_conectado="+50499991063")
        ahora = timezone.now()
        cls.recordatorio = RecordatorioTratamientoWhatsApp.objects.create(
            empresa=cls.empresa, paciente=cls.paciente, servicio=cls.servicio, profesional=cls.profesional,
            tratamiento="Tratamiento confidencial QA", nota="Nota confidencial QA",
            programada_para=ahora, fecha_recomendada=timezone.localdate(ahora), whatsapp_autorizado_en=ahora,
            destino_huella=huella_contacto_recordatorio("50499991062"), estado="enviado",
            enviada_en=ahora, vencimiento_enlace=ahora + timedelta(days=14),
        )

    def setUp(self):
        zona = ZoneInfo("America/Tegucigalpa")
        hoy = timezone.localtime(timezone.now(), zona).date()
        dias = [hoy + timedelta(days=offset) for offset in (4, 5, 6)]
        self.agenda = AgendaPublicaPrueba([
            {"date": dia, "slots": [datetime.combine(dia, time(14, 30), zona)]} for dia in dias
        ])
        self.token = token_recordatorio(self.recordatorio)
        self.url = reverse("clinica_agendar_recordatorio_tratamiento", args=[self.token])
        self.enterContext(patch("clinica.reserva_recordatorio._agenda_publica", return_value=self.agenda))

    def _horario(self):
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.context["dias"][0]["horarios"][0]["valor"]

    def test_get_ofrece_tres_dias_sin_reserva_ni_datos_privados(self):
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(len(respuesta.context["dias"]), 3)
        self.assertContains(respuesta, "02:30 PM")
        self.assertContains(respuesta, "https://wa.me/50499991063?")
        for dato in (self.paciente.nombre, self.servicio.nombre, self.recordatorio.tratamiento, self.recordatorio.nota):
            self.assertNotContains(respuesta, dato)
        self.assertEqual(respuesta["Cache-Control"], "private, no-store")
        self.assertFalse(CitaClinica.objects.filter(paciente=self.paciente).exists())
        self.assertFalse(CitaCliente.objects.filter(paciente=self.paciente).exists())
        self.assertFalse(NotificacionCitaWhatsApp.objects.exists())

    def test_confirmar_crea_una_sola_reserva_real_y_su_espejo(self):
        horario = self._horario()
        confirmacion = self.client.post(self.url, {"horario": horario})
        self.assertEqual(confirmacion.status_code, 303)
        self.assertEqual(confirmacion["Location"], self.url)
        repetida = self.client.post(self.url, {"horario": horario})
        self.assertEqual(repetida.status_code, 200)
        self.assertContains(repetida, "Su cita está agendada")
        cita = CitaCliente.objects.get(paciente=self.paciente)
        clinica = CitaClinica.objects.get(paciente=self.paciente)
        self.recordatorio.refresh_from_db()
        self.assertEqual(cita.cita_clinica_id, clinica.pk)
        self.assertEqual(clinica.canal, "whatsapp")
        self.assertEqual(self.recordatorio.cita_clinica_agendada_id, clinica.pk)
        self.assertEqual(cita.fecha_hora, self.agenda.dias[0]["slots"][0])
        self.assertEqual(cita.duracion_minutos, 45)
        self.assertFalse(clinica.es_recordatorio_tratamiento)
        self.assertEqual(self.agenda.validaciones, 1)

    def test_horario_cambio_o_firma_alterada_no_reservan(self):
        horario = self._horario()
        self.agenda.cerrar_horario = True
        respuesta = self.client.post(self.url, {"horario": horario})
        self.assertContains(respuesta, "Ese horario ya no está disponible", status_code=409)
        self.assertNotContains(respuesta, "Mensaje interno", status_code=409)
        respuesta = self.client.post(self.url, {"horario": horario + "alterado"})
        self.assertEqual(respuesta.status_code, 409)
        self.assertEqual(self.agenda.validaciones, 1)
        self.assertFalse(CitaCliente.objects.exists())

    def test_no_ofrece_horario_sin_profesional_o_si_hay_restriccion(self):
        RecordatorioTratamientoWhatsApp.objects.filter(pk=self.recordatorio.pk).update(profesional=None)
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.context["estado"], "no_disponible")
        self.assertContains(respuesta, "https://wa.me/50499991063?")
        RecordatorioTratamientoWhatsApp.objects.filter(pk=self.recordatorio.pk).update(profesional=self.profesional)
        Paciente.objects.filter(pk=self.paciente.pk).update(no_agendar=True)
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.context["estado"], "enlace_invalido")
        self.assertFalse(CitaCliente.objects.exists())

    def test_enlace_vencido_o_post_sin_csrf_no_reservan(self):
        respuesta = Client(enforce_csrf_checks=True).post(self.url, {"horario": self._horario()})
        self.assertEqual(respuesta.status_code, 403)
        self.assertNotContains(respuesta, self.paciente.nombre, status_code=403)
        RecordatorioTratamientoWhatsApp.objects.filter(pk=self.recordatorio.pk).update(
            vencimiento_enlace=timezone.now() - timedelta(seconds=1),
        )
        respuesta = self.client.get(self.url)
        self.assertEqual(respuesta.status_code, 410)
        self.assertFalse(CitaCliente.objects.exists())
