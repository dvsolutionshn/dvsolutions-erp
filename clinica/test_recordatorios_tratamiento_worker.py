from datetime import timedelta
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo
from crm.models import CitaCliente, ConfiguracionCRM
from crm.services import WhatsAppAPIError

from .models import CitaClinica, Paciente, RecordatorioTratamientoWhatsApp
from .recordatorios_tratamiento import (
    contacto_recordatorio_paciente, huella_contacto_recordatorio, procesar_recordatorios_tratamiento,
    recordatorio_desde_token, token_recordatorio,
)


@override_settings(
    HOSPITAL_MIA_RECORDATORIOS_TRATAMIENTO_ACTIVOS=True,
    WHATSAPP_PLANTILLA_RECORDATORIO_TRATAMIENTO="seguimiento_aprobado",
    WHATSAPP_IDIOMA_RECORDATORIO_TRATAMIENTO="es",
    PUBLIC_BASE_URL="https://clinica.example",
)
class RecordatoriosTratamientoWorkerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.empresa = cls.empresa_clinica("hospital_mia", modulo)
        cls.otra_empresa = cls.empresa_clinica("clinica_otra_qa", modulo)
        cls.paciente = cls.paciente_clinico(cls.empresa, "QA-001", "9999 5581")
        cls.paciente_otra_empresa = cls.paciente_clinico(cls.otra_empresa, "QA-002", "+504 9999 5581")

    @staticmethod
    def empresa_clinica(slug, modulo):
        empresa = Empresa.objects.create(
            slug=slug, nombre=slug, rtn=slug[:15], tipo_solucion="clinica", estado_licencia="activa",
        )
        EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
        ConfiguracionCRM.objects.create(
            empresa=empresa, whatsapp_activo=True, whatsapp_phone_number_id="prueba",
            whatsapp_business_account_id="prueba", whatsapp_token="prueba-no-utilizar",
        )
        return empresa

    @staticmethod
    def paciente_clinico(empresa, codigo, numero):
        return Paciente.objects.create(
            empresa=empresa, expediente_codigo=codigo, nombre="Nombre clínico de prueba",
            whatsapp=numero, tipo_id="rtn", identidad=f"050120060001{codigo[-1]}",
            primer_nombre="Elena", primer_apellido="Apellido QA",
        )

    def setUp(self):
        self.ahora = timezone.now()
        self.enterContext(patch("clinica.reserva_recordatorio.disponibilidad_reserva_configurada", return_value=True))

    def crear_recordatorio(self, fecha=None, *, paciente=None, **campos):
        paciente = paciente or self.paciente
        telefono = contacto_recordatorio_paciente(paciente)
        return RecordatorioTratamientoWhatsApp.objects.create(
            empresa=paciente.empresa, paciente=paciente, tratamiento="Tratamiento privado QA", nota="Nota privada QA",
            programada_para=fecha or self.ahora - timedelta(minutes=1),
            fecha_recomendada=timezone.localdate(self.ahora) + timedelta(days=20),
            whatsapp_autorizado_en=self.ahora - timedelta(days=1),
            destino_huella=huella_contacto_recordatorio(telefono), **campos,
        )

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_envia_una_vez_sin_citas_con_cuatro_variables_y_guarda_recibo(self, enviar):
        recordatorio = self.crear_recordatorio()
        enviar.return_value = {
            "contacts": [{"input": "no-guardar"}],
            "messages": [{"id": "wamid.Prueba123", "message_status": "held_for_quality_assessment", "interno": "no-guardar"}],
        }
        with patch("clinica.recordatorios_tratamiento.reverse", return_value="/formularios/clinica/reservar/token/") as ruta:
            resultado = procesar_recordatorios_tratamiento(self.ahora)
            otra = procesar_recordatorios_tratamiento(self.ahora)
        self.assertEqual(resultado["enviado"], 1)
        self.assertEqual(otra["enviado"], 0)
        enviar.assert_called_once()
        self.assertTrue(ruta.call_args.args[0].endswith("recordatorio_tratamiento"))
        payload = enviar.call_args.args[1]
        self.assertEqual(payload["to"], "50499995581")
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["template"]["name"], "seguimiento_aprobado")
        self.assertEqual(
            payload["template"]["components"],
            [{"type": "body", "parameters": [
                {"type": "text", "text": "Elena"},
                {"type": "text", "text": recordatorio.tratamiento},
                {"type": "text", "text": recordatorio.fecha_recomendada.strftime("%d/%m/%Y")},
                {"type": "text", "text": "https://clinica.example/formularios/clinica/reservar/token/"},
            ]}],
        )
        self.assertNotIn(self.paciente.nombre, str(payload))
        self.assertNotIn(recordatorio.nota, str(payload))
        self.assertNotIn(self.paciente.identidad, str(payload))
        recordatorio.refresh_from_db()
        self.assertEqual(recordatorio.intentos, 1)
        self.assertEqual(recordatorio.estado, recordatorio.Estado.ENVIADO)
        self.assertEqual(recordatorio.respuesta, {"messages": [{
            "id": "wamid.Prueba123", "message_status": "held_for_quality_assessment",
        }]})
        self.assertIsNotNone(recordatorio.vencimiento_enlace)
        self.assertFalse(CitaClinica.objects.exists())
        self.assertFalse(CitaCliente.objects.exists())

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_cuando_contacto_cambia_o_esta_compartido_omite_y_restringe_por_empresa(self, enviar):
        cambiado = self.crear_recordatorio()
        futuro = self.crear_recordatorio(self.ahora + timedelta(days=1))
        ajeno = self.crear_recordatorio(paciente=self.paciente_otra_empresa)
        Paciente.objects.filter(pk=self.paciente.pk).update(whatsapp="9999-5599")
        self.assertEqual(procesar_recordatorios_tratamiento(self.ahora)["omitido"], 1)
        cambiado.refresh_from_db()
        self.assertEqual(cambiado.estado, cambiado.Estado.OMITIDO)
        compartido = self.paciente_clinico(self.empresa, "QA-003", "50499995599")
        self.paciente.refresh_from_db()
        self.assertFalse(contacto_recordatorio_paciente(self.paciente))
        self.assertFalse(contacto_recordatorio_paciente(compartido))
        for queda_pendiente in (futuro, ajeno):
            queda_pendiente.refresh_from_db()
            self.assertEqual(queda_pendiente.estado, queda_pendiente.Estado.PENDIENTE)
        enviar.assert_not_called()

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_fallo_ambiguo_no_se_reenvia_y_el_enlace_sigue_usable(self, enviar):
        recordatorio = self.crear_recordatorio()

        def perder_respuesta(*args, **kwargs):
            raise WhatsAppAPIError("entrada incierta") from URLError("no respondió")

        enviar.side_effect = perder_respuesta
        with patch("clinica.recordatorios_tratamiento.reverse", return_value="/prueba/"):
            self.assertEqual(procesar_recordatorios_tratamiento(self.ahora)["incierto"], 1)
            self.assertEqual(procesar_recordatorios_tratamiento(self.ahora + timedelta(hours=1))["incierto"], 0)
        enviar.assert_called_once()
        recordatorio.refresh_from_db()
        self.assertEqual(recordatorio.estado, recordatorio.Estado.INCIERTO)
        token = token_recordatorio(recordatorio)
        self.assertEqual(recordatorio_desde_token(token), recordatorio)
        self.assertIsNone(recordatorio_desde_token(token + "modificado"))
        Paciente.objects.filter(pk=self.paciente.pk).update(whatsapp="9999-5571")
        self.assertIsNone(recordatorio_desde_token(token))

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_rechazo_definitivo_invalida_enlace_y_desactiva_siguiente_envio(self, enviar):
        recordatorio = self.crear_recordatorio()
        otro = self.crear_recordatorio(self.ahora)

        def rechazar(*args, **kwargs):
            raise WhatsAppAPIError("respuesta con datos no registrables") from HTTPError("", 400, "", {}, None)

        enviar.side_effect = rechazar
        with patch("clinica.recordatorios_tratamiento.reverse", return_value="/prueba/"):
            self.assertEqual(procesar_recordatorios_tratamiento(self.ahora)["error"], 1)
        recordatorio.refresh_from_db()
        otro.refresh_from_db()
        self.assertEqual(recordatorio.estado, recordatorio.Estado.ERROR)
        self.assertIsNone(recordatorio.vencimiento_enlace)
        self.assertNotIn("datos no registrables", recordatorio.ultimo_error)
        self.assertEqual(otro.estado, otro.Estado.PENDIENTE)
        enviar.assert_called_once()

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    def test_limite_temporal_permite_reintento_despues_de_la_espera(self, enviar):
        recordatorio = self.crear_recordatorio()
        intentos = iter((429, None))

        def limitar(*args, **kwargs):
            if next(intentos):
                raise WhatsAppAPIError("cuota") from HTTPError("", 429, "", {}, None)
            return {"messages": [{"id": "wamid.PruebaRecuperada"}]}

        enviar.side_effect = limitar
        with patch("clinica.recordatorios_tratamiento.reverse", return_value="/prueba/"):
            procesar_recordatorios_tratamiento(self.ahora)
            self.assertEqual(procesar_recordatorios_tratamiento(self.ahora + timedelta(minutes=1))["enviado"], 0)
            self.assertEqual(procesar_recordatorios_tratamiento(self.ahora + timedelta(minutes=6))["enviado"], 1)
        self.assertEqual(enviar.call_count, 2)
        recordatorio.refresh_from_db()
        self.assertEqual(recordatorio.intentos, 2)

    @patch("clinica.recordatorios_tratamiento._post_whatsapp")
    @override_settings(HOSPITAL_MIA_RECORDATORIOS_TRATAMIENTO_ACTIVOS=False)
    def test_configuracion_desactivada_mantiene_pendiente(self, enviar):
        recordatorio = self.crear_recordatorio()
        self.assertEqual(procesar_recordatorios_tratamiento(self.ahora)["enviado"], 0)
        recordatorio.refresh_from_db()
        self.assertEqual(recordatorio.estado, recordatorio.Estado.PENDIENTE)
        enviar.assert_not_called()
