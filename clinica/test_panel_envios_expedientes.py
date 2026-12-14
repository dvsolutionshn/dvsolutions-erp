import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario

from .models import Paciente, PreconsultaClinica
from .tokens import hash_token_preconsulta


class PanelEnviosExpedientesTests(TestCase):
    codigo_lote = "historia-qa"

    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.hospital = Empresa.objects.create(
            nombre="Hospital Mía QA", slug="hospital_mia", rtn="PANEL-HOSPITAL", tipo_solucion="clinica",
            estado_licencia="activa",
        )
        cls.otra = Empresa.objects.create(
            nombre="Clínica ajena QA", slug="medical_spa", rtn="PANEL-OTRA", tipo_solucion="clinica",
            estado_licencia="activa",
        )
        for empresa in (cls.hospital, cls.otra):
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
        cls.administrador = Usuario.objects.create_user(
            username="envios-expediente-admin-qa", empresa=cls.hospital, es_administrador_empresa=True,
        )
        cls.administrador.empresas_acceso.add(cls.otra)
        cls.usuario_ajeno = Usuario.objects.create_user(
            username="envios-expediente-ajeno-qa", empresa=cls.otra, es_administrador_empresa=True,
        )
        rol = RolSistema.objects.create(
            nombre="Consulta básica QA", codigo="exp-panel-restringido", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True,
        )
        cls.restringido = Usuario.objects.create_user(
            username="envios-expediente-denegado-qa", empresa=cls.hospital, rol_sistema=rol,
        )
        cls.ahora = timezone.now()
        cls.confirmada = cls.crear_enlace(
            "Confirmada QA", "A", estado="completada", fecha_primera_apertura=cls.ahora,
            fecha_completada=cls.ahora, fecha_ultima_actividad=cls.ahora,
        )
        cls.en_proceso = cls.crear_enlace(
            "Avanzó QA", "B", fecha_primera_apertura=cls.ahora, fecha_ultima_actividad=cls.ahora,
            paso_maximo=2,
        )
        cls.fallida = cls.crear_enlace("Fallo QA", "C")
        cls.pendiente = cls.crear_enlace("Pendiente QA", "D")
        cls.ajena = cls.crear_enlace("No mostrar empresa ajena QA", "E", empresa=cls.otra)
        cls.distinto_lote = cls.crear_enlace("Lote histórico QA", "F")

    @classmethod
    def crear_enlace(cls, nombre, codigo, *, empresa=None, **campos):
        empresa = empresa or cls.hospital
        paciente = Paciente.objects.create(
            empresa=empresa, nombre=nombre, expediente_codigo=f"PANEL-{codigo}",
            whatsapp="+504 9999-7765",
        )
        return PreconsultaClinica.objects.create(
            empresa=empresa, paciente=paciente, tipo="general",
            fecha_expiracion=cls.ahora + timedelta(days=7),
            token_hash=hash_token_preconsulta(f"TOKEN-PRIVADO-PANEL-{codigo}"),
            token_preview=f"TKN-QA-{codigo}",
            motivo_consulta=f"RESPUESTA-CLINICA-PRIVADA-{codigo}",
            **campos,
        )

    def setUp(self):
        self.client.force_login(self.administrador)

    def url(self, empresa=None):
        return reverse("clinica_panel_envios_expedientes", args=[(empresa or self.hospital).slug])

    def registro(self, enlace, estado="retenido", id_whatsapp=None):
        return {
            "paciente_id": enlace.paciente_id, "enlace_id": enlace.pk,
            "estado": estado, "id_whatsapp": id_whatsapp,
        }

    def lotes(self):
        return [
            {
                "codigo": self.codigo_lote, "nombre": "Expedientes QA", "fecha": self.ahora.isoformat(),
                "registros": [
                    self.registro(self.confirmada, id_whatsapp="wamid.QA.CONFIRMADA"),
                    self.registro(self.en_proceso, id_whatsapp="wamid.QA.AVANZO"),
                    self.registro(self.fallida, id_whatsapp="wamid.QA.FALLO"),
                    self.registro(self.pendiente, estado="incierto"),
                ],
            },
            {
                "codigo": "historia-anterior-qa", "nombre": "Envío anterior QA",
                "fecha": (self.ahora - timedelta(days=1)).isoformat(),
                "registros": [self.registro(self.distinto_lote, estado="aceptado", id_whatsapp="wamid.QA.ANTERIOR")],
            },
        ]

    def resultado_whatsapp(self):
        return {
            "wamid.QA.CONFIRMADA": "read", "wamid.QA.AVANZO": "sent", "wamid.QA.FALLO": "failed",
        }

    def obtener(self, **parametros):
        with patch("clinica.panel_envios_expedientes._leer_lotes", return_value=self.lotes()), patch(
            "clinica.panel_envios_expedientes._estados_whatsapp", return_value=self.resultado_whatsapp(),
        ):
            return self.client.get(self.url(), parametros)

    def test_resumen_distingue_entregas_aperturas_y_expedientes_completados(self):
        enlaces_antes = list(PreconsultaClinica.objects.order_by("pk").values())
        with patch("crm.services._post_whatsapp") as enviar:
            respuesta = self.obtener()
            enviar.assert_not_called()

        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("no-store", respuesta["Cache-Control"])
        resumen = respuesta.context["resumen"]
        self.assertEqual(
            {clave: resumen[clave] for clave in (
                "total", "enviados", "entregados", "fallidos", "sin_confirmacion", "abiertos", "completados",
            )},
            {"total": 4, "enviados": 2, "entregados": 1, "fallidos": 1, "sin_confirmacion": 1,
             "abiertos": 2, "completados": 1},
        )
        self.assertContains(respuesta, self.confirmada.paciente.nombre)
        self.assertContains(respuesta, self.en_proceso.paciente.nombre)
        self.assertNotContains(respuesta, self.distinto_lote.paciente.nombre)
        for dato in (
            self.confirmada.token_hash, self.confirmada.token_preview, self.confirmada.motivo_consulta,
            self.confirmada.paciente.whatsapp, "wamid.QA.CONFIRMADA", "TOKEN-PRIVADO-PANEL-A",
        ):
            self.assertNotContains(respuesta, dato)
        self.assertEqual(list(PreconsultaClinica.objects.order_by("pk").values()), enlaces_antes)

    def test_busqueda_filtra_el_detalle_y_permite_consultar_otro_lote(self):
        respuesta = self.obtener(q="Confirmada")
        self.assertContains(respuesta, self.confirmada.paciente.nombre)
        self.assertNotContains(respuesta, self.en_proceso.paciente.nombre)
        self.assertNotContains(respuesta, self.fallida.paciente.nombre)

        respuesta = self.obtener(estado="fallido")
        self.assertContains(respuesta, self.fallida.paciente.nombre)
        self.assertNotContains(respuesta, self.confirmada.paciente.nombre)

        respuesta = self.obtener(estado="en_progreso")
        self.assertContains(respuesta, self.en_proceso.paciente.nombre)
        self.assertNotContains(respuesta, self.confirmada.paciente.nombre)

        respuesta = self.obtener(lote="historia-anterior-qa")
        self.assertContains(respuesta, self.distinto_lote.paciente.nombre)
        self.assertNotContains(respuesta, self.confirmada.paciente.nombre)

    def test_el_lote_no_expone_enlaces_de_otra_empresa_o_de_otro_paciente(self):
        lotes = self.lotes()
        lotes[0]["registros"] += [
            self.registro(self.ajena, id_whatsapp="wamid.QA.AJENO"),
            {**self.registro(self.distinto_lote), "paciente_id": self.pendiente.paciente_id},
        ]
        with patch("clinica.panel_envios_expedientes._leer_lotes", return_value=lotes), patch(
            "clinica.panel_envios_expedientes._estados_whatsapp", return_value=self.resultado_whatsapp(),
        ):
            respuesta = self.client.get(self.url())
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, self.ajena.paciente.nombre)
        self.assertNotContains(respuesta, self.distinto_lote.paciente.nombre)
        self.assertEqual(respuesta.context["resumen"]["total"], 4)

    def test_no_hay_lotes_sin_datos_importados(self):
        with patch("clinica.panel_envios_expedientes._leer_lotes", return_value=[]):
            respuesta = self.client.get(self.url())
        self.assertEqual(respuesta.status_code, 200)
        self.assertIsNone(respuesta.context["lote"])
        self.assertEqual(respuesta.context["resumen"]["total"], 0)
        self.assertNotContains(respuesta, self.confirmada.paciente.nombre)

    def test_el_archivo_del_lote_debe_corresponder_a_la_empresa_y_al_codigo(self):
        lotes = self.lotes()
        propio = {"version": 1, "empresa_id": self.hospital.pk, **lotes[0]}
        ajeno = {"version": 1, "empresa_id": self.otra.pk, **lotes[1]}
        with TemporaryDirectory() as temporal, self.settings(HOSPITAL_MIA_ENVIOS_EXPEDIENTES_DIR=temporal):
            base = Path(temporal)
            (base / f'{propio["codigo"]}.json').write_text(json.dumps(propio), encoding="utf-8")
            (base / f'{ajeno["codigo"]}.json').write_text(json.dumps(ajeno), encoding="utf-8")
            (base / "codigo-distinto-qa.json").write_text(json.dumps(propio), encoding="utf-8")
            with patch("clinica.panel_envios_expedientes._estados_whatsapp", return_value=self.resultado_whatsapp()):
                respuesta = self.client.get(self.url())
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual([lote["codigo"] for lote in respuesta.context["lotes"]], [self.codigo_lote])
        self.assertNotContains(respuesta, ajeno["nombre"])

    def test_el_panel_restringe_acceso_y_no_admite_envios(self):
        configuracion = reverse("clinica_configuracion", args=[self.hospital.slug])
        self.assertContains(self.client.get(configuracion), self.url())
        self.assertIn(self.client.get(self.url(self.otra)).status_code, (403, 404))
        with patch("crm.services._post_whatsapp") as enviar:
            self.assertIn(self.client.post(self.url()).status_code, (403, 405))
            enviar.assert_not_called()

        self.client.force_login(self.restringido)
        config_limitada = self.client.get(configuracion)
        if config_limitada.status_code == 200:
            self.assertNotContains(config_limitada, self.url())
        self.assertIn(self.client.get(self.url()).status_code, (302, 403, 404))

        self.client.force_login(self.usuario_ajeno)
        self.assertIn(self.client.get(self.url()).status_code, (302, 403, 404))

        self.client.logout()
        self.assertIn(self.client.get(self.url()).status_code, (302, 403))

    def test_configuracion_movil_enlaza_al_panel_y_conserva_el_regreso(self):
        configuracion = reverse("clinica_configuracion", args=[self.hospital.slug])
        destino_movil = f"{self.url()}?app=1"
        self.assertContains(self.client.get(configuracion, {"app": "1"}), destino_movil)

        respuesta = self.obtener(app="1")
        self.assertContains(respuesta, f"{configuracion}?app=1")
        self.assertContains(respuesta, self.confirmada.paciente.nombre)
