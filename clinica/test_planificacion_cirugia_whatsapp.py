from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, Usuario
from crm.models import CitaCliente, ConfiguracionCRM

from .models import CitaClinica, Paciente, RecordatorioTratamientoWhatsApp, ServicioClinico
from .recordatorios_tratamiento import procesar_recordatorios_tratamiento, recordatorio_desde_token, token_recordatorio


@override_settings(
    HOSPITAL_MIA_PLANIFICACION_CIRUGIA_ACTIVA=True,
    WHATSAPP_PLANTILLA_PLANIFICACION_CIRUGIA="planificacion_cirugia_hm",
    WHATSAPP_IDIOMA_PLANIFICACION_CIRUGIA="es",
    HOSPITAL_MIA_RECORDATORIOS_TRATAMIENTO_ACTIVOS=False,
)
class PlanificacionCirugiaWhatsAppTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.empresa = Empresa.objects.create(
            nombre="Hospital Mía QA", slug="hospital_mia", rtn="PLAN-CIR-QA", tipo_solucion="clinica",
            estado_licencia="activa",
        )
        EmpresaModulo.objects.create(empresa=cls.empresa, modulo=modulo, activo=True)
        cls.usuario = Usuario.objects.create_user(
            username="plan-cir-qa", empresa=cls.empresa, es_administrador_empresa=True,
        )
        cls.paciente = Paciente.objects.create(
            empresa=cls.empresa, nombre="Ana QA", expediente_codigo="PLAN-CIR-01", whatsapp="9999-0042",
            identidad="0801200000042",
        )
        cls.servicio = ServicioClinico.objects.create(empresa=cls.empresa, nombre="Cirugía QA", categoria="cirugia")
        ConfiguracionCRM.objects.create(
            empresa=cls.empresa, whatsapp_activo=True, whatsapp_phone_number_id="12345", whatsapp_token="QA-SIN-ENVIO",
        )

    def setUp(self):
        self.client.force_login(self.usuario)
        self.url = reverse("clinica_crear_recordatorios_tratamiento", args=[self.empresa.slug, self.paciente.pk])
        self.ahora = timezone.now()

    def programar(self, **cambios):
        datos = {"accion": "planificacion_cirugia", "whatsapp_planificacion_autorizado": "1", **cambios}
        return self.client.post(self.url, datos)

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_programa_dos_recordatorios_sin_crear_citas_y_sin_duplicarlos(self, enviar):
        for _ in range(2):
            self.assertEqual(self.programar().status_code, 302)
        filas = list(RecordatorioTratamientoWhatsApp.objects.order_by("programada_para"))
        self.assertEqual(len(filas), 2)
        self.assertTrue(all(fila.tipo == "planificacion_cirugia" for fila in filas))
        base = timezone.localtime(self.ahora)
        self.assertEqual([timezone.localtime(fila.programada_para).date() for fila in filas], [
            base.date() + timedelta(days=5), base.date() + timedelta(days=10),
        ])
        self.assertFalse(CitaCliente.objects.exists())
        self.assertFalse(CitaClinica.objects.exists())
        enviar.assert_not_called()

    def test_porcentaje_de_permiso_no_sustituye_el_opt_in_del_paciente(self):
        self.assertEqual(self.programar(whatsapp_planificacion_autorizado="").status_code, 302)
        self.assertFalse(RecordatorioTratamientoWhatsApp.objects.exists())

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_envia_solo_el_nombre_y_la_plantilla_aprobada_sin_crear_enlace(self, enviar):
        enviar.return_value = {"messages": [{"id": "wamid.planificacion_qa"}]}
        self.programar()
        fila = RecordatorioTratamientoWhatsApp.objects.order_by("programada_para").first()
        procesar_recordatorios_tratamiento(ahora=fila.programada_para + timedelta(minutes=1))
        self.assertEqual(enviar.call_count, 1)
        mensaje = enviar.call_args.args[1]["template"]
        self.assertEqual(mensaje["name"], "planificacion_cirugia_hm")
        self.assertEqual(mensaje["components"], [{"type": "body", "parameters": [{"type": "text", "text": "Ana"}]}])
        fila.refresh_from_db()
        self.assertIsNone(fila.vencimiento_enlace)
        self.assertIsNone(recordatorio_desde_token(token_recordatorio(fila)))

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_omite_pendientes_cuando_recepcion_reserva_la_cirugia(self, enviar):
        self.programar()
        primera = RecordatorioTratamientoWhatsApp.objects.order_by("programada_para").first()
        CitaCliente.objects.create(
            empresa=self.empresa, paciente=self.paciente, servicio_clinico=self.servicio,
            titulo="Cirugía QA", estado="confirmada", fecha_hora=primera.programada_para + timedelta(days=20),
        )
        procesar_recordatorios_tratamiento(ahora=primera.programada_para + timedelta(minutes=1))
        primera.refresh_from_db()
        self.assertEqual(primera.estado, "omitido")
        enviar.assert_not_called()

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_cancelar_detiene_ambos_envios_pendientes(self, enviar):
        self.programar()
        self.client.post(self.url, {"accion": "cancelar_planificacion_cirugia"})
        self.assertEqual(RecordatorioTratamientoWhatsApp.objects.filter(estado="cancelado").count(), 2)
        procesar_recordatorios_tratamiento(ahora=self.ahora + timedelta(days=20))
        enviar.assert_not_called()
