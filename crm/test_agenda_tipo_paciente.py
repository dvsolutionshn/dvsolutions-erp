from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario

from .models import CitaCliente


class AgendaTipoPacienteTests(TestCase):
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
        rol = RolSistema.objects.create(nombre="Agenda QA", codigo="agenda-qa", puede_citas=True)
        cls.usuario = Usuario.objects.create_user(username="agenda-qa", empresa=cls.empresa, rol_sistema=rol)
        cls.paciente = Paciente.objects.create(
            empresa=cls.empresa, expediente_codigo="MIA-TIPO-01", nombre="Paciente agenda QA",
        )
        cls.servicio = ServicioClinico.objects.create(empresa=cls.empresa, nombre="Consulta QA", duracion_minutos=30)
        cls.profesional = ProfesionalSalud.objects.create(empresa=cls.empresa, nombre="Dra. Candy Luque")

    def setUp(self):
        self.client.force_login(self.usuario)
        fecha = timezone.localdate() + timedelta(days=7)
        self.fecha = fecha + timedelta(days=(4 - fecha.weekday()) % 7)
        self.web = reverse("agenda_citas", args=[self.empresa.slug])
        self.app = reverse("agenda_mobile", args=[self.empresa.slug])
        self.datos = {
            "paciente": self.paciente.pk, "servicio_clinico": self.servicio.pk,
            "profesional_salud": self.profesional.pk, "fecha_cita": self.fecha.isoformat(),
            "hora_cita": "02:30", "periodo_cita": "PM", "cirugia_hora_fin": "03:00",
            "cirugia_periodo_fin": "PM", "estado": "pendiente",
        }

    @patch("crm.views._programar_whatsapp_cita")
    def test_selectores_de_hospital_mia_usan_tres_profesionales_y_preservan_citas_previas(self, _notificar):
        luis = ProfesionalSalud.objects.create(empresa=self.empresa, nombre="Dr Luis Gonzales")
        ProfesionalSalud.objects.create(empresa=self.empresa, nombre="Luis Gonzales")
        enfermera = ProfesionalSalud.objects.create(empresa=self.empresa, nombre="Enfermera")
        adicional = ProfesionalSalud.objects.create(empresa=self.empresa, nombre="Profesional anterior")
        opciones = {
            luis.pk: "Dr. Luis Gonzales",
            self.profesional.pk: "Dra. Candy Luque",
            enfermera.pk: "Equipo de enfermería",
        }
        for url in (self.web, self.app):
            with self.subTest(url=url):
                response = self.client.get(url)
                campo = response.context["form"].fields["profesional_salud"]
                self.assertEqual({item.pk: campo.label_from_instance(item) for item in campo.queryset}, opciones)
                response = self.client.post(url, {**self.datos, "profesional_salud": adicional.pk})
                self.assertIn("profesional_salud", response.context["form"].errors)

        cita = CitaCliente.objects.create(
            empresa=self.empresa, paciente=self.paciente, servicio_clinico=self.servicio,
            profesional_salud=adicional, titulo=self.servicio.nombre,
            fecha_hora=timezone.now() + timedelta(days=2),
        )
        adicional.activo = False
        adicional.save(update_fields=["activo"])
        response = self.client.post(self.web, {
            **self.datos, "cita_id": cita.pk, "profesional_salud": adicional.pk,
        })
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.profesional_salud_id, adicional.pk)
        self.assertEqual(CitaCliente.objects.filter(empresa=self.empresa).count(), 1)

    @patch("crm.views._programar_whatsapp_cita")
    def test_clasifica_en_web_y_actualiza_en_app(self, _notificar):
        response = self.client.post(self.web, {**self.datos, "tipo_paciente": "nuevo"})
        self.assertEqual(response.status_code, 302)
        cita = CitaCliente.objects.get(paciente=self.paciente)
        self.assertEqual(cita.tipo_paciente, "nuevo")
        self.assertEqual(cita.get_tipo_paciente_display(), "Paciente nuevo")
        filtros = {"vista": "dia", "fecha": self.fecha.isoformat()}
        edit = self.client.get(self.web, {**filtros, "editar": cita.pk})
        self.assertContains(edit, '<dialog id="editor"')
        self.assertContains(edit, "data-auto-open")
        self.assertContains(edit, 'name="cita_id"')
        for url in (self.web, self.app):
            calendario = self.client.get(url, filtros)
            self.assertContains(calendario, 'data-appointment-patient-type="nuevo">Paciente nuevo</span>')

        response = self.client.post(self.app, {**self.datos, "cita_id": cita.pk, "tipo_paciente": "recurrente"})
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.tipo_paciente, "recurrente")
        self.assertEqual(cita.get_tipo_paciente_display(), "Paciente recurrente")
        for url in (self.web, self.app):
            calendario = self.client.get(url, filtros)
            self.assertContains(calendario, 'data-appointment-patient-type="recurrente">Paciente recurrente</span>')
            self.assertNotContains(calendario, 'data-appointment-patient-type="nuevo">Paciente nuevo</span>')

        response = self.client.post(self.web, {**self.datos, "cita_id": cita.pk})
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.tipo_paciente, "recurrente")

        response = self.client.post(self.web, {**self.datos, "cita_id": cita.pk, "tipo_paciente": ""})
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.tipo_paciente, "")

    @patch("crm.views._programar_whatsapp_cita")
    @patch("crm.views.programar_notificaciones_cita")
    def test_propaga_la_clasificacion_en_una_serie(self, _recordar, _notificar):
        response = self.client.post(self.web, {
            **self.datos, "tipo_paciente": "recurrente", "crear_serie": "on", "cantidad_serie": "3",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(CitaCliente.objects.filter(paciente=self.paciente).values_list("tipo_paciente", flat=True)),
            ["recurrente", "recurrente", "recurrente"],
        )

    @patch("crm.views._programar_whatsapp_cita")
    def test_cita_sin_clasificar_es_valida(self, _notificar):
        response = self.client.post(self.web, self.datos)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(CitaCliente.objects.get(paciente=self.paciente).tipo_paciente, "")

    def test_rechaza_una_clasificacion_desconocida(self):
        response = self.client.post(self.web, {**self.datos, "tipo_paciente": "no-valido"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("tipo_paciente", response.context["form"].errors)
        self.assertContains(response, "data-auto-open")
        self.assertContains(response, "No se pudo guardar la cita.")
        self.assertFalse(CitaCliente.objects.filter(paciente=self.paciente).exists())
