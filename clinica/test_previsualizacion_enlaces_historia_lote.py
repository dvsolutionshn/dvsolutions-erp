from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.models import ConfiguracionCRM

from .models import Paciente, PreconsultaClinica
from .tokens import generar_token_preconsulta


class PrevisualizacionEnlacesHistoriaLoteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        modulo, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica"})
        cls.hospital = Empresa.objects.create(
            nombre="Hospital Mía QA", slug="hospital_mia", rtn="LOTE-HOSPITAL", tipo_solucion="clinica",
        )
        cls.otra = Empresa.objects.create(
            nombre="Clínica ajena QA", slug="medical_spa", rtn="LOTE-OTRA", tipo_solucion="clinica",
        )
        for empresa in (cls.hospital, cls.otra):
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
        cls.admin = Usuario.objects.create_user(
            username="admin-lote-qa", empresa=cls.hospital, es_administrador_empresa=True,
        )
        cls.admin.empresas_acceso.add(cls.otra)
        cls.rol = RolSistema.objects.create(
            nombre="Acceso limitado QA", codigo="PREV-LOTE-LIMITADO", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True,
        )
        cls.restringido = Usuario.objects.create_user(
            username="limitado-lote-qa", empresa=cls.hospital, rol_sistema=cls.rol,
        )
        ConfiguracionCRM.objects.create(
            empresa=cls.hospital, whatsapp_activo=True, whatsapp_phone_number_id="12345",
            whatsapp_token="qa-no-utilizar", whatsapp_plantilla_preconsulta="preconsulta_paciente",
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def url(self, empresa=None):
        return reverse("clinica_previsualizar_enlaces_historia_lote", args=[(empresa or self.hospital).slug])

    def paciente(self, codigo, empresa=None, **campos):
        return Paciente.objects.create(
            empresa=empresa or self.hospital, nombre=f"Paciente confidencial {codigo}",
            expediente_codigo=codigo, **campos,
        )

    def registro(self, paciente, **campos):
        _, token_hash, token_preview = generar_token_preconsulta()
        datos = {
            "empresa": paciente.empresa, "paciente": paciente, "tipo": "general", "estado": "completada",
            "fecha_completada": timezone.now(), "fecha_expiracion": timezone.now() + timedelta(days=7),
            "token_hash": token_hash, "token_preview": token_preview, "motivo_consulta": "Motivo confidencial QA",
            **campos,
        }
        return PreconsultaClinica.objects.create(**datos)

    def test_cuenta_pendientes_y_omite_numeros_no_validos_y_compartidos_sin_enviar(self):
        elegible = self.paciente("ELEG-1", whatsapp="9999-0101", telefono="+504 9999-0101")
        interno = self.paciente("ELEG-2", telefono="+504 9999-0102")
        self.registro(interno, datos_generales={"registro_interno": True})
        completado = self.paciente("HECHO", whatsapp="+504 9999 0103")
        self.registro(completado)
        self.paciente("COMP", whatsapp="9999-0103")
        self.paciente("INVALIDO", whatsapp="teléfono 9999-0999")
        self.paciente("VACIO")
        vigente = self.paciente("VIGENTE", whatsapp="+504 9999 0105")
        self.registro(vigente, estado="pendiente", fecha_completada=None)
        vencido = self.paciente("VENCIDO", whatsapp="+1 305 555 0145")
        self.registro(
            vencido, estado="pendiente", fecha_completada=None, fecha_expiracion=timezone.now() - timedelta(days=1),
        )
        self.paciente("INACTIVO", whatsapp="+504 9999 0104", activo=False)
        self.paciente("INACTIVO-COMPARTE", whatsapp=elegible.whatsapp, activo=False)
        self.paciente("OTRA", empresa=self.otra, whatsapp=elegible.whatsapp)
        registros_antes = list(PreconsultaClinica.objects.order_by("pk").values())
        pacientes_antes = list(Paciente.objects.order_by("pk").values_list("pk", "activo", "whatsapp", "telefono"))

        with patch("crm.services._post_whatsapp") as enviar:
            respuesta = self.client.get(self.url(), {"q": "ELEG-1", "page": "2"})
            enviar.assert_not_called()

        self.assertEqual(respuesta.status_code, 200)
        resumen = respuesta.context["resumen"]
        self.assertEqual(resumen["pendientes"], 7)
        self.assertEqual(resumen["elegibles"], 3)
        self.assertEqual(resumen["sin_numero_valido"], 2)
        self.assertEqual(resumen["numero_compartido"], 1)
        self.assertEqual(resumen["enlace_vigente"], 1)
        self.assertTrue(respuesta.context["whatsapp_configurado"])
        self.assertIn("no-store", respuesta["Cache-Control"])
        self.assertNotContains(respuesta, elegible.nombre)
        self.assertNotContains(respuesta, elegible.whatsapp)
        self.assertEqual(list(PreconsultaClinica.objects.order_by("pk").values()), registros_antes)
        self.assertEqual(
            list(Paciente.objects.order_by("pk").values_list("pk", "activo", "whatsapp", "telefono")),
            pacientes_antes,
        )

    def test_acceso_por_empresa_y_permiso_incluso_con_url_directa(self):
        listado = reverse("clinica_pacientes", args=[self.hospital.slug])
        self.assertContains(self.client.get(listado), self.url())
        self.assertIn(self.client.get(self.url(self.otra)).status_code, (403, 404))
        self.client.force_login(self.restringido)
        self.assertNotContains(self.client.get(listado), self.url())
        self.assertIn(self.client.get(self.url()).status_code, (302, 403, 404))
        RolSistema.objects.filter(pk=self.rol.pk).update(puede_enviar_enlace_historia_clinica=True)
        self.assertContains(self.client.get(listado), self.url())
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_conteo_disponible_con_whatsapp_desactivado(self):
        self.paciente("ESPERA-CONFIG", whatsapp="9999-0199")
        ConfiguracionCRM.objects.filter(empresa=self.hospital).update(whatsapp_activo=False)
        respuesta = self.client.get(self.url())
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.context["resumen"]["elegibles"], 1)
        self.assertFalse(respuesta.context["whatsapp_configurado"])

    def test_post_no_envia_ni_crea_enlaces(self):
        self.paciente("NO-POST", whatsapp="9999-0199")
        with patch("crm.services._post_whatsapp") as enviar:
            respuesta = self.client.post(self.url())
            enviar.assert_not_called()
        self.assertEqual(respuesta.status_code, 405)
        self.assertFalse(PreconsultaClinica.objects.exists())
