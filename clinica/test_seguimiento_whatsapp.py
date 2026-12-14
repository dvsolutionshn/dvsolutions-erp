from datetime import timedelta
from unittest.mock import Mock, patch

from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.models import CampaniaMarketing, CitaCliente, EnvioCampania, NotificacionCitaWhatsApp, NotificacionCumpleanosWhatsApp
from facturacion.models import Cliente


class SeguimientoWhatsAppCategoriasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.hospital = cls.crear_empresa("hospital_mia", "CATEGORIAS-HM", modulo)
        cls.otra = cls.crear_empresa("medical_spa", "CATEGORIAS-OTRA", modulo)
        cls.admin = Usuario.objects.create_user(
            username="categorias-admin-qa", empresa=cls.hospital, es_administrador_empresa=True,
        )
        cls.admin.empresas_acceso.add(cls.otra)
        rol_limitado = RolSistema.objects.create(
            nombre="Consulta básica QA", codigo="qa-categorias-wa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True,
        )
        cls.limitado = Usuario.objects.create_user(
            username="categorias-limitado-qa", empresa=cls.hospital, rol_sistema=rol_limitado,
        )
        cls.ahora = timezone.now()
        cls.recibe = Cliente.objects.create(
            empresa=cls.hospital, nombre="María Recordatorio QA", rtn="9001000000001",
            telefono_whatsapp="+504 9999-6111",
        )
        cls.espera = Cliente.objects.create(empresa=cls.hospital, nombre="Pedro Pendiente QA", rtn="9001000000002")
        cls.promocion = Cliente.objects.create(empresa=cls.hospital, nombre="Sara Promoción QA", rtn="9001000000003")
        cls.festejo = Cliente.objects.create(empresa=cls.hospital, nombre="Aracely Festejo QA", rtn="9001000000004")
        cls.ajeno = Cliente.objects.create(empresa=cls.otra, nombre="Externo Reservado QA", rtn="9001000000005")
        cls.antiguo = Cliente.objects.create(empresa=cls.hospital, nombre="Lote Antiguo QA", rtn="9001000000006")
        cls.recibido = cls.crear_aviso(cls.recibe, NotificacionCitaWhatsApp.TIPO_SEMANA, "enviado", "wamid.QA.Recordatorio")
        cls.pendiente = cls.crear_aviso(cls.espera, NotificacionCitaWhatsApp.TIPO_DIA, "pendiente")
        cls.confirmacion = cls.crear_aviso(cls.recibe, NotificacionCitaWhatsApp.TIPO_CONFIRMACION, "enviado", "wamid.QA.Confirmacion")
        cls.crear_aviso(cls.ajeno, NotificacionCitaWhatsApp.TIPO_SEMANA, "enviado", "wamid.QA.Ajeno")
        cls.crear_aviso(
            cls.antiguo, NotificacionCitaWhatsApp.TIPO_SEMANA, "enviado",
            fecha=cls.ahora - timedelta(days=70),
        )
        campania = CampaniaMarketing.objects.create(empresa=cls.hospital, nombre="Promoción Atención QA")
        cls.envio = EnvioCampania.objects.create(
            campania=campania, cliente=cls.promocion, estado="enviado", fecha_envio=cls.ahora,
            respuesta="{'messages': [{'id': 'wamid.QA.Promocion'}]}",
            mensaje="MENSAJE-PROMOCION-CON-TOKEN-QA",
        )
        EnvioCampania.objects.create(
            campania=campania, cliente=cls.ajeno, estado="enviado", fecha_envio=cls.ahora,
            mensaje="MENSAJE-AJENO-QA",
        )
        EnvioCampania.objects.create(
            campania=campania, cliente=cls.festejo, canal="correo", estado="enviado",
            fecha_envio=cls.ahora, mensaje="CORREO-NO-WHATSAPP-QA",
        )
        cls.cumpleanos = NotificacionCumpleanosWhatsApp.objects.create(
            empresa=cls.hospital, cliente=cls.festejo, programada_para=cls.ahora,
            cumpleanos_fecha=timezone.localdate(cls.ahora), estado="enviado",
            enviada_en=cls.ahora, respuesta={"messages": [{"id": "wamid.QA.Cumpleanos"}]},
            mensaje="MENSAJE-CUMPLE-CON-TOKEN-QA",
        )
        NotificacionCumpleanosWhatsApp.objects.create(
            empresa=cls.hospital, cliente=cls.ajeno, programada_para=cls.ahora,
            cumpleanos_fecha=timezone.localdate(cls.ahora), estado="enviado",
            enviada_en=cls.ahora, mensaje="MENSAJE-AJENO-QA",
        )

    @staticmethod
    def crear_empresa(slug, rtn, modulo):
        empresa = Empresa.objects.create(
            nombre=slug, slug=slug, rtn=rtn, tipo_solucion="clinica", estado_licencia="activa",
        )
        EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
        return empresa

    @classmethod
    def crear_aviso(cls, cliente, tipo, estado, message_id=None, *, fecha=None):
        momento = fecha or cls.ahora
        cita = CitaCliente.objects.create(
            empresa=cliente.empresa, cliente=cliente, titulo="DETALLE-CITA-PRIVADO-QA",
            fecha_hora=momento + timedelta(days=5),
        )
        return NotificacionCitaWhatsApp.objects.create(
            cita=cita, tipo=tipo, estado=estado, programada_para=momento,
            enviada_en=momento if estado == "enviado" else None,
            respuesta={"messages": [{"id": message_id}]} if message_id else {},
            ultimo_error="ERROR-INTERNO-CON-TOKEN-QA",
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def url(self, empresa=None):
        return reverse("clinica_panel_envios_expedientes", args=[(empresa or self.hospital).slug])

    def test_vista_default_conserva_expedientes_y_enlaza_a_categorias(self):
        with patch("clinica.panel_envios_expedientes._leer_lotes", return_value=[]):
            respuesta = self.client.get(self.url())
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("lotes", respuesta.context)
        for categoria in ("recordatorios", "citas", "promociones", "cumpleanos"):
            self.assertContains(respuesta, f"categoria={categoria}")
        self.assertEqual(self.client.get(self.url(), {"categoria": "inventada"}).status_code, 404)

    def test_recordatorios_y_avisos_de_cita_son_secciones_separadas(self):
        recordatorios = self.client.get(self.url(), {"categoria": "recordatorios"})
        self.assertContains(recordatorios, self.recibe.nombre)
        self.assertContains(recordatorios, self.espera.nombre)
        for reservado in (self.ajeno.nombre, self.antiguo.nombre, self.promocion.nombre, "ERROR-INTERNO-CON-TOKEN-QA",
                          "DETALLE-CITA-PRIVADO-QA", self.recibe.telefono_whatsapp, "wamid.QA.Recordatorio"):
            self.assertNotContains(recordatorios, reservado)
        confirmaciones = self.client.get(self.url(), {"categoria": "citas"})
        self.assertContains(confirmaciones, self.recibe.nombre)
        self.assertNotContains(confirmaciones, self.espera.nombre)
        self.assertNotContains(confirmaciones, self.promocion.nombre)

    def test_promociones_y_cumpleanos_no_publican_contenido_ni_registros_ajenos(self):
        promociones = self.client.get(self.url(), {"categoria": "promociones"})
        self.assertContains(promociones, self.promocion.nombre)
        self.assertNotContains(promociones, self.festejo.nombre)
        self.assertNotContains(promociones, self.ajeno.nombre)
        self.assertNotContains(promociones, "MENSAJE-PROMOCION-CON-TOKEN-QA")
        self.assertNotContains(promociones, "wamid.QA.Promocion")

        cumpleanos = self.client.get(self.url(), {"categoria": "cumpleanos"})
        self.assertContains(cumpleanos, self.festejo.nombre)
        self.assertNotContains(cumpleanos, self.promocion.nombre)
        self.assertNotContains(cumpleanos, self.ajeno.nombre)
        self.assertNotContains(cumpleanos, "MENSAJE-CUMPLE-CON-TOKEN-QA")

    def test_lectura_sin_envios_ni_modificaciones_y_con_permisos(self):
        avisos = list(NotificacionCitaWhatsApp.objects.order_by("pk").values())
        campanias = list(EnvioCampania.objects.order_by("pk").values())
        cumpleanos = list(NotificacionCumpleanosWhatsApp.objects.order_by("pk").values())
        with patch("crm.services._post_whatsapp") as enviar:
            respuesta = self.client.get(self.url(), {"categoria": "recordatorios", "app": "1"})
            self.assertIn(self.client.post(self.url() + "?categoria=promociones").status_code, (403, 405))
            enviar.assert_not_called()
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("no-store", respuesta["Cache-Control"])
        self.assertEqual(list(NotificacionCitaWhatsApp.objects.order_by("pk").values()), avisos)
        self.assertEqual(list(EnvioCampania.objects.order_by("pk").values()), campanias)
        self.assertEqual(list(NotificacionCumpleanosWhatsApp.objects.order_by("pk").values()), cumpleanos)
        self.assertIn(self.client.get(self.url(self.otra), {"categoria": "recordatorios"}).status_code, (403, 404))
        self.client.force_login(self.limitado)
        self.assertIn(self.client.get(self.url(), {"categoria": "promociones"}).status_code, (302, 403, 404))

    def test_busqueda_por_nombre_en_una_categoria(self):
        respuesta = self.client.get(self.url(), {"categoria": "recordatorios", "q": "Pedro"})
        self.assertContains(respuesta, self.espera.nombre)
        self.assertNotContains(respuesta, self.recibe.nombre)

    def test_cruza_estado_de_whatsapp_y_reconoce_respuesta_historica_de_promocion(self):
        estados = {
            "wamid.QA.Recordatorio": "read",
            "wamid.QA.Confirmacion": "sent",
            "wamid.QA.Promocion": "failed",
            "wamid.QA.Cumpleanos": "delivered",
        }
        esperados = {
            "recordatorios": ("entregado", 2, 1, 0),
            "citas": ("enviado", 1, 0, 0),
            "promociones": ("fallido", 1, 0, 1),
            "cumpleanos": ("entregado", 1, 1, 0),
        }
        with patch("clinica.seguimiento_whatsapp._estados_whatsapp", return_value=estados):
            for categoria, (estado, total, entregados, fallidos) in esperados.items():
                with self.subTest(categoria=categoria):
                    respuesta = self.client.get(self.url(), {"categoria": categoria})
                    self.assertEqual(respuesta.status_code, 200)
                    self.assertEqual(respuesta.context["resumen"]["total"], total)
                    self.assertEqual(respuesta.context["resumen"]["entregados"], entregados)
                    self.assertEqual(respuesta.context["resumen"]["fallidos"], fallidos)
                    self.assertIn(estado, {fila["envio_estado"] for fila in respuesta.context["filas"]})

    def test_rango_historico_acota_lista_y_conserva_filtros(self):
        fecha_vieja = timezone.localdate(self.ahora - timedelta(days=70)).isoformat()
        respuesta = self.client.get(self.url(), {
            "categoria": "recordatorios", "desde": fecha_vieja, "hasta": fecha_vieja, "app": "1",
        })
        self.assertContains(respuesta, self.antiguo.nombre)
        self.assertNotContains(respuesta, self.recibe.nombre)
        self.assertNotContains(respuesta, self.espera.nombre)

    def test_otros_excluye_lotes_y_mensajes_ya_clasificados(self):
        evento_propio = ("wamid.QA.SinCategoria", "delivered", self.ahora)
        eventos_conocidos = [
            ("wamid.QA.Recordatorio", "read", self.ahora),
            ("wamid.QA.Promocion", "sent", self.ahora),
            ("wamid.QA.Cumpleanos", "delivered", self.ahora),
            ("wamid.QA.Expediente", "delivered", self.ahora),
        ]
        webhooks = Mock()
        salientes = webhooks.objects.filter.return_value.annotate.return_value.filter.return_value
        salientes.values_list.return_value = [evento_propio, *eventos_conocidos]
        lotes = [{"registros": [{"id_whatsapp": "wamid.QA.Expediente"}]}]
        obtener_modelo = apps.get_model

        def resolver_modelo(app_label, model_name=None, **kwargs):
            if app_label == "crm" and model_name == "MensajeWhatsAppWebhook":
                return webhooks
            return obtener_modelo(app_label, model_name, **kwargs)

        with patch("clinica.seguimiento_whatsapp.apps.get_model", side_effect=resolver_modelo), patch(
            "clinica.seguimiento_whatsapp._leer_lotes", return_value=lotes,
        ):
            respuesta = self.client.get(self.url(), {"categoria": "otros"})
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.context["resumen"]["total"], 1)
        self.assertEqual(respuesta.context["resumen"]["entregados"], 1)
        self.assertEqual(webhooks.objects.filter.call_args.kwargs["empresa"], self.hospital)
        self.assertEqual(webhooks.objects.filter.call_args.kwargs["direccion"], "saliente")
        self.assertNotContains(respuesta, evento_propio[0])
        self.assertNotContains(respuesta, self.recibe.nombre)
