"""Documentos extranjeros en los registros existentes, sin perder sus letras."""

from datetime import date, timedelta
from unittest.mock import patch

from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Empresa
from crm.forms import PacienteRapidoCitaForm

from . import test_mobile_patients as datos_pacientes
from . import test_preconsulta_paciente_existente as datos_historia
from .forms import PacienteForm, PreconsultaClinicaPublicaForm
from .models import InvitacionRegistroPaciente, Paciente, PreconsultaClinica
from .tokens import generar_token_preconsulta


class DocumentosFormularioTests(SimpleTestCase):
    def setUp(self):
        self.empresa = Empresa(id=1, nombre="Clínica documentos QA", slug="hospital_mia", tipo_solucion="clinica")

    def datos(self, **cambios):
        return datos_pacientes.MobilePatientsIntegrationTests.datos(self, **cambios)

    def formulario(self, datos, paciente=None):
        registro = PreconsultaClinica(empresa=self.empresa, paciente=paciente)
        return PreconsultaClinicaPublicaForm(
            datos, instance=registro, paciente=paciente, empresa=self.empresa,
            modo_basico_paciente_nuevo=True,
        )

    def validar(self, formulario):
        with patch("clinica.forms.Paciente.objects.filter") as pacientes:
            pacientes.return_value.exists.return_value = False
            pacientes.return_value.exclude.return_value.exists.return_value = False
            return formulario.is_valid()

    def test_pasaporte_residente_y_otro_conservan_letras_ceros_y_separadores(self):
        for tipo, numero in (("pasaporte", "Aa00123"), ("residente", "CE-001234"), ("otro", "ID.00_12/3")):
            with self.subTest(tipo=tipo):
                form = self.formulario(self.datos(tipo_id=tipo, identidad=numero))
                self.assertTrue(self.validar(form), form.errors.as_json())
                self.assertEqual(form.cleaned_data["tipo_id"], tipo)
                self.assertEqual(form.cleaned_data["identidad"], numero)
                self.assertEqual(form.datos_generales_limpios()["tipo_id"], tipo)
                self.assertEqual(form.datos_generales_limpios()["identidad"], numero)

    def test_tipos_numericos_mantienen_validacion_y_ceros_iniciales(self):
        for tipo in ("cc", "dni", "rtn"):
            with self.subTest(tipo=tipo):
                invalido = self.formulario(self.datos(tipo_id=tipo, identidad="AB001234"))
                self.assertFalse(self.validar(invalido))
                self.assertIn("identidad", invalido.errors)
                valido = self.formulario(self.datos(tipo_id=tipo, identidad="0000123456"))
                self.assertTrue(self.validar(valido), valido.errors.as_json())
                self.assertEqual(valido.cleaned_data["identidad"], "0000123456")

    def test_nuevo_documento_no_excede_el_limite_del_cliente_comercial(self):
        for tipo in ("cc", "pasaporte", "residente"):
            with self.subTest(tipo=tipo):
                form = self.formulario(self.datos(tipo_id=tipo, identidad="1" * 21))
                self.assertFalse(self.validar(form))
                self.assertIn("identidad", form.errors)

    def test_peticion_anterior_sin_tipo_conserva_el_tipo_del_paciente(self):
        paciente = Paciente(
            id=123, empresa=self.empresa, tipo_id="pasaporte", identidad="Pp000123",
            nombre="Paciente existente", sexo="femenino", fecha_nacimiento=date(1990, 1, 1),
        )
        form = self.formulario(self.datos(identidad=paciente.identidad), paciente)
        self.assertTrue(self.validar(form), form.errors.as_json())
        self.assertEqual(form.cleaned_data["tipo_id"], "pasaporte")
        self.assertEqual(form.datos_generales_limpios()["tipo_id"], "pasaporte")
        nuevo = self.formulario(self.datos())
        self.assertTrue(self.validar(nuevo), nuevo.errors.as_json())
        self.assertEqual(nuevo.cleaned_data["tipo_id"], "cc")

    def test_documento_legado_sin_modificar_no_impide_editar_otros_datos(self):
        for tipo, numero in (("dni", "PASAPORTE-IMPORTADO"), ("pasaporte", "P" + "0" * 24)):
            with self.subTest(tipo=tipo, longitud=len(numero)):
                paciente = Paciente(
                    id=123, empresa=self.empresa, tipo_id=tipo, identidad=numero,
                    nombre="Paciente existente", sexo="femenino",
                )
                form = self.formulario(self.datos(tipo_id=tipo, identidad=numero), paciente)
                self.assertTrue(self.validar(form), form.errors.as_json())
                self.assertEqual(form.cleaned_data["identidad"], numero)
                changed = self.formulario(self.datos(tipo_id=tipo, identidad=numero + "1"), paciente)
                self.assertFalse(self.validar(changed))
                self.assertIn("identidad", changed.errors)

    def test_enlace_existente_sin_precarga_no_compara_solo_los_digitos(self):
        caso = datos_historia.FormularioHistoriaPacienteExistenteTests()
        caso.setUp()
        caso.paciente.tipo_id = "pasaporte"
        caso.paciente.identidad = "AB000123"
        respuestas = {**caso.respuestas(), "identidad": "AB000123"}
        form = caso.formulario(respuestas, sin_datos_previos=True)
        self.assertTrue(form.is_valid(), form.errors.as_json())

        self.assertEqual(form.cleaned_data["identidad"], "AB000123")
        alterado = caso.formulario({**respuestas, "identidad": "CD000123"}, sin_datos_previos=True)
        self.assertFalse(alterado.is_valid())
        self.assertIn("identidad", alterado.errors)

    def test_campos_y_teclado_corresponden_al_tipo_sin_borrar_el_valor(self):
        form = self.formulario(self.datos(tipo_id="pasaporte", identidad="P000123"))
        self.assertLess(list(form.fields).index("tipo_id"), list(form.fields).index("identidad"))
        self.assertEqual(form.fields["identidad"].widget.attrs.get("inputmode"), "text")
        self.assertNotEqual(form.fields["identidad"].widget.attrs.get("pattern"), "[0-9]*")
        self.assertEqual(form["identidad"].value(), "P000123")
        opciones = dict(Paciente.TIPO_ID_CHOICES)
        self.assertIn("residente", opciones)
        self.assertIn("residente", dict(PacienteForm(empresa=self.empresa).fields["tipo_id"].choices))
        self.assertIn("residente", dict(PacienteRapidoCitaForm(empresa=self.empresa).fields["tipo_id"].choices))

    def test_formulario_modelo_y_rapido_respetan_el_tipo_del_documento(self):
        for clase in (PacienteForm, PacienteRapidoCitaForm):
            for tipo, numero, permitido in (("pasaporte", "MP000123", True), ("residente", "CE-000123", True), ("dni", "MP000123", False)):
                with self.subTest(formulario=clase.__name__, tipo=tipo):
                    form = clase({
                        "tipo_id": tipo, "identidad": numero, "primer_nombre": "Documento", "primer_apellido": "QA",
                        "sexo": "femenino", "expediente_codigo": "DOC-QA", "telefono": "99998888",
                    }, empresa=self.empresa)
                    with patch("clinica.forms.Paciente.objects.filter") as pacientes:
                        pacientes.return_value.exists.return_value = False
                        pacientes.return_value.exclude.return_value.exists.return_value = False
                        form.is_valid()
                    self.assertEqual("identidad" not in form.errors, permitido, form.errors.as_json())
                    if permitido:
                        self.assertEqual(form.cleaned_data["identidad"], numero)


class DocumentosRegistroPacienteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        datos_pacientes.MobilePatientsIntegrationTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.client.force_login(self.usuario)

    def datos(self, **cambios):
        return datos_pacientes.MobilePatientsIntegrationTests.datos(self, **cambios)

    def url(self, nombre, empresa, paciente=None, app=False):
        args = [empresa.slug] + ([paciente.pk] if paciente else [])
        return reverse(nombre, args=args) + ("?app=1" if app else "")

    def verificar_documento_guardado(self, paciente, tipo, numero):
        self.assertEqual((paciente.tipo_id, paciente.identidad), (tipo, numero))
        self.assertIsNotNone(paciente.cliente_id)
        self.assertEqual(paciente.cliente.rtn, numero)
        self.assertEqual(paciente.cliente.empresa_id, paciente.empresa_id)
        return paciente

    def test_crear_manualmente_en_web_y_app_guarda_documento_en_cuatro_empresas(self):
        for indice, empresa in enumerate(self.empresas.values(), 1):
            for app in (False, True):
                tipo = "residente" if app else "pasaporte"
                numero = f"R-{indice}000123" if app else f"Pp{indice}000123"
                with self.subTest(empresa=empresa.slug, app=app, tipo=tipo):
                    datos = self.datos(tipo_id=tipo, identidad=numero, nombres=f"Documento{indice}{int(app)}")
                    if not app:
                        datos.pop("app")
                    response = self.client.post(self.url("clinica_crear_paciente", empresa, app=app), datos)
                    self.assertEqual(response.status_code, 302, response.context["form"].errors.as_json() if response.context and "form" in response.context else response.content[:300])
                    paciente = Paciente.objects.get(empresa=empresa, identidad=numero)
                    self.verificar_documento_guardado(paciente, tipo, numero)
                    registro = paciente.preconsultas.filter(tipo="general").latest("fecha_creacion")
                    self.assertEqual(registro.datos_generales["tipo_id"], tipo)

    def test_registro_publico_corto_admite_documentos_extranjeros_y_tipo_visible(self):
        publico = Client()
        for indice, empresa in enumerate(self.empresas.values(), 1):
            for tipo in ("pasaporte", "residente"):
                with self.subTest(empresa=empresa.slug, tipo=tipo):
                    token, token_hash, preview = generar_token_preconsulta()
                    invitacion = InvitacionRegistroPaciente.objects.create(
                        empresa=empresa, token_hash=token_hash, token_preview=preview,
                        fecha_expiracion=timezone.now() + timedelta(days=7), creada_por=self.usuario,
                    )
                    url = reverse("clinica_registro_paciente_publico", args=[token])
                    pagina = publico.get(url)
                    self.assertContains(pagina, 'name="tipo_id"')
                    numero = f"PUB{indice}{'P' if tipo == 'pasaporte' else 'R'}0012"
                    response = publico.post(url, self.datos(tipo_id=tipo, identidad=numero, nombres=f"Publico{indice}{tipo}"))
                    self.assertContains(response, "Expediente creado")
                    invitacion.refresh_from_db()
                    self.assertIsNotNone(invitacion.fecha_completada)
                    paciente = self.verificar_documento_guardado(invitacion.paciente, tipo, numero)
                    self.assertEqual(paciente.preconsultas.latest("fecha_creacion").datos_generales["tipo_id"], tipo)

    def test_creacion_rapida_reutiliza_validacion_y_no_pierde_documento(self):
        for tipo, numero in (("pasaporte", "RAP0001AB"), ("residente", "CE-000987")):
            with self.subTest(tipo=tipo):
                data = {
                    "tipo_id": tipo, "identidad": numero, "primer_nombre": tipo,
                    "primer_apellido": "RapidoQA", "sexo": "femenino", "telefono": "99998888",
                }
                response = self.client.post(self.url("clinica_crear_paciente_rapido", self.empresa), data)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(response.json()["ok"])
                paciente = Paciente.objects.get(pk=response.json()["paciente"]["id"])
                self.verificar_documento_guardado(paciente, tipo, numero)

    def test_duplicados_no_se_crean_por_cambiar_mayusculas_o_tipo(self):
        numero = "DupA00123"
        datos = self.datos(tipo_id="pasaporte", identidad=numero, nombres="DuplicadoQA")
        datos.pop("app")
        url = self.url("clinica_crear_paciente", self.empresa)
        self.assertEqual(self.client.post(url, datos).status_code, 302)
        before = Paciente.objects.filter(empresa=self.empresa).count()
        response = self.client.post(url, {**datos, "tipo_id": "residente", "identidad": numero.lower()})
        self.assertEqual(response.status_code, 200)
        self.assertIn("identidad", response.context["form"].errors)
        self.assertEqual(Paciente.objects.filter(empresa=self.empresa).count(), before)
        original = Paciente.objects.get(empresa=self.empresa, identidad=numero)
        self.assertEqual(original.tipo_id, "pasaporte")

    def test_edicion_desde_formulario_anterior_no_reclasifica_el_pasaporte(self):
        create_data = self.datos(tipo_id="pasaporte", identidad="LEGACY000123", nombres="OriginalQA")
        self.assertEqual(self.client.post(self.url("clinica_crear_paciente", self.empresa, app=True), create_data).status_code, 302)
        paciente = Paciente.objects.get(empresa=self.empresa, identidad="LEGACY000123")
        data = self.datos(identidad=paciente.identidad, nombres="EditadoQA")
        response = self.client.post(self.url("clinica_editar_paciente", self.empresa, paciente, app=True), data)
        self.assertEqual(response.status_code, 302, response.context["form"].errors.as_json() if response.context and "form" in response.context else response.content[:300])
        paciente.refresh_from_db()
        self.verificar_documento_guardado(paciente, "pasaporte", "LEGACY000123")
        self.assertEqual(paciente.primer_nombre, "EditadoQA")

    def test_duplicado_se_valida_por_empresa_sin_consultar_otro_expediente(self):
        otra_empresa = self.empresas["medical_spa"]
        Paciente.objects.create(empresa=otra_empresa, nombre="Otro titular QA", tipo_id="pasaporte", identidad="EXTERNO0007", expediente_codigo="DOC-OTRA")
        form = PacienteRapidoCitaForm({
            "tipo_id": "pasaporte", "identidad": "EXTERNO0007", "primer_nombre": "Nuevo",
            "primer_apellido": "Titular", "sexo": "femenino", "telefono": "99998888",
        }, empresa=self.empresa)
        self.assertTrue(form.is_valid(), form.errors.as_json())

    def test_busqueda_por_nombre_con_digitos_sigue_disponible_al_agregar_pasaportes(self):
        paciente = self.paciente
        Paciente.objects.filter(pk=paciente.pk).update(nombre="Bebe2QA")
        with patch("clinica.views.datos_paciente_limitados", return_value=True), patch(
            "clinica.views.pacientes_solo_tarjetas", return_value=False,
        ):
            lista = self.client.get(self.url("clinica_pacientes", self.empresa), {"q": "Bebe2QA"})
            self.assertContains(lista, "Bebe2QA")
            sugerencias = self.client.get(self.url("clinica_pacientes_sugerencias", self.empresa), {"q": "Bebe2QA"})
            self.assertEqual([fila["id"] for fila in sugerencias.json()["results"]], [paciente.pk])
        with patch("crm.views.datos_paciente_limitados", return_value=True):
            agenda = self.client.get(self.url("agenda_buscar_pacientes", self.empresa), {"q": "Bebe2QA"})
            self.assertEqual(agenda.status_code, 200)
            self.assertEqual([fila["id"] for fila in agenda.json()["results"]], [paciente.pk])
