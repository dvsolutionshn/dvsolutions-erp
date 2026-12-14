import json
from datetime import date, time, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario

from .models import BloqueoDisponibilidadMedica, CitaCliente


@patch("crm.views._programar_whatsapp_cita")
@patch("crm.views.programar_notificaciones_cita")
class AgendaHorasSesionesTests(TestCase):
    fecha = date(2026, 12, 18)

    @classmethod
    def setUpTestData(cls):
        cls.empresa = Empresa.objects.create(
            nombre="Hospital Mía QA", slug="hospital_mia", rtn="08011999111113",
            estado_licencia="activa", tipo_solucion="clinica",
        )
        modulo, _ = Modulo.objects.get_or_create(
            codigo="agenda_citas", defaults={"nombre": "Citas", "es_comercial": True},
        )
        EmpresaModulo.objects.create(empresa=cls.empresa, modulo=modulo, activo=True)
        rol = RolSistema.objects.create(nombre="Agenda QA", codigo="agenda-horas-qa", puede_citas=True)
        cls.usuario = Usuario.objects.create_user(username="agenda-horas-qa", empresa=cls.empresa, rol_sistema=rol)
        cls.paciente = Paciente.objects.create(
            empresa=cls.empresa, expediente_codigo="MIA-HORAS-01", nombre="Paciente sesiones QA",
        )
        cls.servicio = ServicioClinico.objects.create(
            empresa=cls.empresa, nombre="Terapias", categoria="tratamiento", duracion_minutos=60,
        )
        cls.profesional = ProfesionalSalud.objects.create(empresa=cls.empresa, nombre="Dra. Candy Luque")

    def setUp(self):
        self.client.force_login(self.usuario)
        self.web = reverse("agenda_citas", args=[self.empresa.slug])
        self.app = reverse("agenda_mobile", args=[self.empresa.slug])

    def fila(self, sesion, inicio, fin):
        return {
            "tipo": "terapias", "clave": f"terapia-1-{sesion}", "fase": 1, "sesion": sesion,
            "hora": inicio, "periodo": "AM", "hora_fin": fin, "periodo_fin": "AM",
        }

    def datos(self, sesiones, **cambios):
        return {
            "paciente": self.paciente.pk, "servicio_clinico": self.servicio.pk,
            "profesional_salud": self.profesional.pk, "fecha_cita": self.fecha.isoformat(),
            "hora_cita": "10:00", "periodo_cita": "AM", "estado": "pendiente",
            "detalles_agenda": json.dumps(sesiones), **cambios,
        }

    def test_guarda_sesiones_consecutivas_con_sus_horas_en_web_y_app(self, _recordar, _notificar):
        BloqueoDisponibilidadMedica.objects.create(
            empresa=self.empresa, profesional=self.profesional, fecha=self.fecha, fecha_fin=self.fecha,
            hora_inicio=time(11, 30), hora_fin=time(12, 0),
        )
        sesiones = [self.fila(1, "10:00", "10:45"), self.fila(2, "10:45", "11:30")]
        for url in (self.web, self.app):
            with self.subTest(url=url):
                response = self.client.post(url, self.datos(
                    sesiones, cirugia_hora_fin="01:00", cirugia_periodo_fin="AM",
                ))
                self.assertEqual(response.status_code, 302, response.context["form"].errors if response.context else None)
                citas = list(CitaCliente.objects.filter(paciente=self.paciente).order_by("fecha_hora"))
                self.assertEqual(
                    [(timezone.localtime(cita.fecha_hora).time(), timezone.localtime(cita.cirugia_fin_estimada).time(),
                      cita.duracion_minutos, cita.sesion_servicio) for cita in citas],
                    [(time(10, 0), time(10, 45), 45, 1), (time(10, 45), time(11, 30), 45, 2)],
                )
                self.assertEqual(len({cita.grupo_atencion for cita in citas}), 1)
                self.assertTrue(all(cita.cita_clinica_id for cita in citas))
                CitaCliente.objects.filter(paciente=self.paciente).delete()
                self.paciente.citas.all().delete()

    def test_rechaza_cruce_real_y_no_guarda_parcialmente(self, _recordar, _notificar):
        sesiones = [self.fila(1, "10:00", "10:45"), self.fila(2, "10:30", "11:15")]
        response = self.client.post(self.web, self.datos(sesiones))
        self.assertEqual(response.status_code, 200)
        self.assertIn("cruzarse", str(response.context["form"].errors.get("detalles_agenda", "")))
        self.assertFalse(CitaCliente.objects.filter(paciente=self.paciente).exists())

    def test_serie_conserva_la_duracion_de_la_sesion(self, _recordar, _notificar):
        sesiones = [self.fila(1, "10:00", "10:45")]
        response = self.client.post(self.app, self.datos(sesiones, crear_serie="on", cantidad_serie="3"))
        self.assertEqual(response.status_code, 302, response.context["form"].errors if response.context else None)
        citas = list(CitaCliente.objects.filter(paciente=self.paciente).order_by("fecha_hora"))
        self.assertEqual(len(citas), 3)
        self.assertEqual([timezone.localtime(cita.fecha_hora).date() for cita in citas], [
            self.fecha, self.fecha + timedelta(days=1), self.fecha + timedelta(days=3),
        ])
        self.assertEqual([cita.sesion_servicio for cita in citas], [1, 2, 3])
        for cita in citas:
            with self.subTest(cita=cita.pk):
                self.assertEqual(cita.duracion_minutos, 45)
                self.assertEqual(cita.cirugia_fin_estimada - cita.fecha_hora, timedelta(minutes=45))

    def test_editar_recupera_y_actualiza_la_hora_final_de_una_sesion(self, _recordar, _notificar):
        sesiones = [self.fila(1, "10:00", "10:45")]
        response = self.client.post(self.web, self.datos(sesiones))
        self.assertEqual(response.status_code, 302)
        cita = CitaCliente.objects.get(paciente=self.paciente)
        response = self.client.get(self.web, {"editar": cita.pk, "fecha": self.fecha.isoformat()})
        form = response.context["form"]
        detalle = json.loads(form.initial["detalles_agenda"])[0]
        self.assertEqual((detalle["hora_fin"], detalle["periodo_fin"]), ("10:45", "AM"))

        sesiones[0]["hora_fin"] = "11:00"
        response = self.client.post(self.web, self.datos(sesiones, cita_id=cita.pk))
        self.assertEqual(response.status_code, 302, response.context["form"].errors if response.context else None)
        cita.refresh_from_db()
        self.assertEqual(timezone.localtime(cita.cirugia_fin_estimada).time(), time(11, 0))
        self.assertEqual(cita.duracion_minutos, 60)

    @patch("crm.views._enviar_aviso_cita_whatsapp")
    def test_reagendar_en_web_mueve_el_inicio_y_el_fin_de_la_sesion(self, _enviar, _recordar, _notificar):
        sesiones = [self.fila(1, "10:00", "10:45")]
        response = self.client.post(self.web, self.datos(sesiones))
        self.assertEqual(response.status_code, 302)
        cita = CitaCliente.objects.get(paciente=self.paciente)
        url = reverse("agenda_cita_reagendar_whatsapp", args=[self.empresa.slug, cita.pk])
        response = self.client.post(url, {"nueva_fecha_hora": f"{self.fecha.isoformat()}T14:30"})

        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(timezone.localtime(cita.fecha_hora).time(), time(14, 30))
        self.assertEqual(timezone.localtime(cita.cirugia_fin_estimada).time(), time(15, 15))
        self.assertEqual(cita.duracion_minutos, 45)
