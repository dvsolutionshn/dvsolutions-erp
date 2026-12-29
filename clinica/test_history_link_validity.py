"""Vigencia y aviso personal de los enlaces existentes de historia clínica."""

from datetime import datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch
from urllib.parse import urlsplit

from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.dateformat import format as date_format

from . import test_historia_completa_flujo as flujo
from .forms import PreconsultaClinicaPublicaForm
from .models import InvitacionRegistroPaciente, PreconsultaClinica
from .tokens import generar_token_preconsulta


@override_settings(TIME_ZONE="America/Tegucigalpa")
class HistoryLinkValidityTests(TestCase):
    NOW = datetime(2026, 12, 1, 16, 20, tzinfo=datetime_timezone.utc)

    @classmethod
    def setUpTestData(cls):
        flujo.HistoriaCompletaFlujoTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.usuario)
        self.publico = Client()
        self.transportes = []
        for destino in (
            "clinica.views.enviar_plantilla_preconsulta_whatsapp",
            "clinica.views.enviar_documento_whatsapp",
            "crm.services.urlopen",
            "urllib.request.urlopen",
            "socket.create_connection",
            "smtplib.SMTP.sendmail",
        ):
            transport_patch = patch(destino, side_effect=AssertionError("Transporte externo no permitido en esta prueba"))
            transporte = transport_patch.start()
            self.addCleanup(transport_patch.stop)
            self.addCleanup(transporte.assert_not_called)
            self.transportes.append(transporte)

    def registro(self, empresa=None, paciente=None, **cambios):
        empresa = empresa or self.casos[0][0]
        paciente = paciente or self.casos[0][1]
        token, token_hash, preview = generar_token_preconsulta()
        valores = {
            "empresa": empresa,
            "paciente": paciente,
            "tipo": "general",
            "token_hash": token_hash,
            "token_preview": preview,
            "fecha_expiracion": self.NOW + timedelta(days=7),
            "sin_datos_previos": True,
            "creada_por": self.usuario,
        }
        valores.update(cambios)
        registro = PreconsultaClinica.objects.create(**valores)
        return registro, reverse("clinica_preconsulta_publica", args=[token])

    def assert_aviso_personal(self, respuesta, fecha_expiracion):
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.context["enlace_publico_personal"])
        self.assertEqual(respuesta.context["enlace_vigencia_dias"], 7)
        self.assertEqual(respuesta.context["enlace_zona_horaria"], "America/Tegucigalpa")
        fecha_local = timezone.localtime(fecha_expiracion, timezone.get_default_timezone())
        self.assertEqual(respuesta.context["enlace_fecha_expiracion"], fecha_local)
        for texto in (
            "data-personal-link-notice",
            "Enlace personal para su expediente",
            "vinculado únicamente a su expediente",
            "No lo comparta ni lo reenvíe.",
            "No use este formulario para registrar información de otra persona.",
            "una semana (7 días)",
            "Fecha límite vigente de este enlace:",
            f'{fecha_local:%d/%m/%Y} a las {fecha_local:%H:%M}',
            f'datetime="{date_format(fecha_local, "c")}"',
            "(America/Tegucigalpa)",
            "Complete y envíe antes de esa fecha.",
        ):
            self.assertContains(respuesta, texto)
        contenido = respuesta.content.decode()
        aviso = contenido.index("data-personal-link-notice")
        self.assertLess(aviso, contenido.index('<div class="patient-guide">'))
        self.assertLess(aviso, contenido.index("<h2>Motivo de Consulta</h2>"))

    def test_generacion_conserva_siete_dias_exactos_y_muestra_fecha_guardada(self):
        for empresa, paciente, cita in self.casos:
            with self.subTest(empresa=empresa.slug), patch("clinica.views.timezone.now", return_value=self.NOW):
                respuesta = self.client.post(
                    reverse("clinica_generar_enlace_preconsulta", args=[empresa.slug, paciente.pk]),
                    {"cita_id": cita.pk},
                )
                self.assertEqual(respuesta.status_code, 200)
                registro = respuesta.context["preconsulta"]
                registro.refresh_from_db()
                self.assertEqual(registro.fecha_expiracion, self.NOW + timedelta(days=7))
                fecha_local = timezone.localtime(registro.fecha_expiracion, timezone.get_default_timezone())
                self.assertEqual(respuesta.context["enlace_fecha_expiracion"], fecha_local)
                self.assertEqual(respuesta.context["enlace_zona_horaria"], "America/Tegucigalpa")
                self.assertContains(respuesta, "data-generated-personal-link-notice")
                self.assertContains(respuesta, "una semana (7 días)")
                self.assertContains(respuesta, f"{fecha_local:%d/%m/%Y} a las {fecha_local:%H:%M}")
                self.assertContains(respuesta, "No debe reenviarse ni usarse para registrar información de otra persona.")
                self.assertEqual(PreconsultaClinica.objects.filter(paciente=paciente, tipo="general").count(), 1)

    def test_registro_nuevo_conserva_vigencia_de_siete_dias_sin_aviso_de_expediente_existente(self):
        empresa = self.casos[0][0]
        with patch("clinica.views.timezone.now", return_value=self.NOW):
            respuesta = self.client.post(reverse("clinica_generar_enlace_registro_paciente", args=[empresa.slug]))
            self.assertEqual(respuesta.status_code, 200)
            invitacion = InvitacionRegistroPaciente.objects.get(pk=respuesta.context["invitacion"].pk)
            self.assertEqual(invitacion.fecha_expiracion, self.NOW + timedelta(days=7))
            publica = self.publico.get(urlsplit(respuesta.context["enlace_publico"]).path)
        self.assertEqual(publica.status_code, 200)
        self.assertNotContains(publica, "data-personal-link-notice")
        self.assertFalse(publica.context.get("enlace_publico_personal", False))

    def test_aviso_publico_usa_fecha_guardada_en_get_y_post_con_errores_en_cuatro_clinicas(self):
        for empresa, paciente, _cita in self.casos:
            with self.subTest(empresa=empresa.slug):
                # Una prórroga previa puede diferir de los siete días iniciales.
                registro, enlace = self.registro(empresa, paciente, fecha_expiracion=self.NOW + timedelta(days=11, hours=3))
                with patch("clinica.views.timezone.now", return_value=self.NOW):
                    self.assert_aviso_personal(self.publico.get(enlace), registro.fecha_expiracion)
                    rechazada = self.publico.post(enlace, {"motivo_consulta": "Respuesta sintética incompleta"})
                self.assertTrue(rechazada.context["form"].errors)
                self.assert_aviso_personal(rechazada, registro.fecha_expiracion)
                registro.refresh_from_db()
                self.assertEqual(registro.estado, "pendiente")
                self.assertIsNone(registro.fecha_completada)

    def test_fecha_visible_y_zona_coinciden_aunque_la_zona_activa_sea_otra(self):
        registro, enlace = self.registro()
        with patch("clinica.views.timezone.now", return_value=self.NOW), timezone.override("Asia/Tokyo"):
            respuesta = self.publico.get(enlace)
        self.assert_aviso_personal(respuesta, registro.fecha_expiracion)

    def test_aviso_publico_no_agrega_nombre_completo_documento_ni_datos_previos(self):
        empresa, paciente, _ = self.casos[0]
        registro, enlace = self.registro(empresa, paciente)
        with patch("clinica.views.timezone.now", return_value=self.NOW):
            for metodo in ("get", "post"):
                with self.subTest(metodo=metodo):
                    respuesta = getattr(self.publico, metodo)(enlace)
                    self.assert_aviso_personal(respuesta, registro.fecha_expiracion)
                    for dato in (paciente.nombre, paciente.identidad, paciente.expediente_codigo, paciente.alergias):
                        self.assertNotContains(respuesta, dato)

    def test_formularios_internos_sin_flag_no_muestran_aviso_personal(self):
        empresa, paciente, _ = self.casos[0]
        registro, _enlace = self.registro(empresa, paciente)
        variantes = (
            {"registro_interno": True, "flujo_paciente_nuevo_corto": True, "registro_nuevo": True},
            {"registro_interno": True, "modo_edicion_paciente": True},
            {"registro_interno": True, "modo_doctor_completar_historia": True},
        )
        for modo in variantes:
            with self.subTest(modo=modo):
                form = PreconsultaClinicaPublicaForm(instance=registro, paciente=paciente, empresa=empresa)
                html = render_to_string("clinica/preconsulta_publica.html", {
                    "form": form, "preconsulta": registro, "paciente": paciente, **modo,
                })
                self.assertNotIn("data-personal-link-notice", html)
                self.assertNotIn("Enlace personal para su expediente", html)

    def test_enlace_vencido_rechaza_get_y_post_sin_cambiar_respuestas_token_o_actividad(self):
        for vencimiento in (self.NOW, self.NOW - timedelta(seconds=1)):
            with self.subTest(vencimiento=vencimiento):
                registro, enlace = self.registro(
                    fecha_expiracion=vencimiento,
                    motivo_consulta="Respuesta sintética conservada",
                    datos_generales={"formulario_general": {"detalle": "Antecedente sintético conservado"}},
                )
                antes = PreconsultaClinica.objects.values().get(pk=registro.pk)
                with patch("clinica.views.timezone.now", return_value=self.NOW):
                    for metodo in ("get", "post"):
                        respuesta = getattr(self.publico, metodo)(enlace, {"motivo_consulta": "Intento rechazado"})
                        self.assertEqual(respuesta.status_code, 410)
                        self.assertNotContains(respuesta, 'id="preconsultaForm"', status_code=410)
                        self.assertEqual(PreconsultaClinica.objects.values().get(pk=registro.pk), antes)

    def test_mismo_enlace_vuelve_a_funcionar_al_cambiar_solo_fecha_expiracion(self):
        registro, enlace_original = self.registro(fecha_expiracion=self.NOW - timedelta(days=1))
        antes = PreconsultaClinica.objects.values().get(pk=registro.pk)
        nueva_fecha = self.NOW + timedelta(days=7)
        with patch("clinica.views.timezone.now", return_value=self.NOW):
            self.assertEqual(self.publico.get(enlace_original).status_code, 410)
            PreconsultaClinica.objects.filter(pk=registro.pk).update(fecha_expiracion=nueva_fecha)
            prorrogado = PreconsultaClinica.objects.values().get(pk=registro.pk)
            self.assertEqual(prorrogado, {**antes, "fecha_expiracion": nueva_fecha})
            self.assert_aviso_personal(self.publico.get(enlace_original), nueva_fecha)
            datos = flujo.HistoriaCompletaFlujoTests.respuestas(self)
            self.assertContains(self.publico.post(enlace_original, datos), "Información recibida")
        registro.refresh_from_db()
        self.assertEqual(registro.estado, "completada")
        self.assertEqual(registro.motivo_consulta, datos["motivo_consulta"])
        self.assertEqual(registro.token_hash, antes["token_hash"])
        self.assertEqual(registro.token_preview, antes["token_preview"])
        self.assertEqual(PreconsultaClinica.objects.filter(paciente=registro.paciente).count(), 1)

    def test_prorrogar_fecha_no_reabre_enlace_completado_o_revocado(self):
        for estado, codigo in (("completada", 200), ("revocada", 410)):
            with self.subTest(estado=estado):
                registro, enlace = self.registro(
                    estado=estado,
                    tipo="capilar",
                    fecha_expiracion=self.NOW - timedelta(days=1),
                    fecha_completada=self.NOW - timedelta(days=2) if estado == "completada" else None,
                    motivo_consulta="Respuesta sintética protegida",
                )
                PreconsultaClinica.objects.filter(pk=registro.pk).update(fecha_expiracion=self.NOW + timedelta(days=7))
                antes = PreconsultaClinica.objects.values().get(pk=registro.pk)
                with patch("clinica.views.timezone.now", return_value=self.NOW):
                    for metodo in ("get", "post"):
                        respuesta = getattr(self.publico, metodo)(enlace, {"motivo_consulta": "Intento rechazado"})
                        self.assertEqual(respuesta.status_code, codigo)
                        self.assertNotContains(respuesta, 'id="preconsultaForm"', status_code=codigo)
                        self.assertEqual(PreconsultaClinica.objects.values().get(pk=registro.pk), antes)

    def test_prorroga_no_reabre_pendiente_si_historia_general_se_completo_en_otro_enlace(self):
        registro, enlace = self.registro(fecha_expiracion=self.NOW - timedelta(days=1))
        self.registro(
            estado="completada", fecha_completada=self.NOW - timedelta(hours=1),
            motivo_consulta="Respuesta pública sintética completada",
        )
        PreconsultaClinica.objects.filter(pk=registro.pk).update(fecha_expiracion=self.NOW + timedelta(days=7))
        antes = list(PreconsultaClinica.objects.filter(paciente=registro.paciente).values())
        with patch("clinica.views.timezone.now", return_value=self.NOW):
            for metodo in ("get", "post"):
                respuesta = getattr(self.publico, metodo)(enlace, {"motivo_consulta": "Intento rechazado"})
                self.assertContains(respuesta, "Información recibida")
                self.assertNotContains(respuesta, 'id="preconsultaForm"')
                self.assertEqual(list(PreconsultaClinica.objects.filter(paciente=registro.paciente).values()), antes)
