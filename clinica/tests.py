from io import BytesIO
from tempfile import TemporaryDirectory
from datetime import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.models import ConfiguracionAvanzadaEmpresa, Empresa, EmpresaModulo, Modulo, RolSistema
from crm.models import (
    CitaCliente,
    ConfiguracionCRM,
    OpcionServicioAgenda,
    ProgramaCamaraHiperbarica,
    ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica,
    SesionTerapiaPostQuirurgica,
)
from facturacion.models import Cliente, Producto
from .forms import CitaClinicaForm, FUNCIONES_ORGANICAS_SISTEMAS, PreconsultaClinicaPublicaForm
from .models import CitaClinica, ClasificacionAlopecia, ConsentimientoClinico, DocumentoClinicoPaciente, ExamenPaciente, HistoriaClinicaEspecialidad, InvitacionRegistroPaciente, ManualReceta, Paciente, PacienteFotoEvolucion, PlanTratamientoPaciente, PlantillaReceta, PreconsultaClinica, ProfesionalSalud, RecetaMedica, RecetaMedicaDetalle, ServicioClinico
from .tokens import hash_token_preconsulta
from .test_preconsulta_pdf_datos import respuestas_pdf


class ClinicaPacienteTests(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            nombre="Hospital MIA", slug="hospital_mia", tipo_solucion="clinica"
        )
        modulo, _ = Modulo.objects.get_or_create(nombre="Clinica Medica", codigo="clinica_medica")
        EmpresaModulo.objects.create(empresa=self.empresa, modulo=modulo, activo=True)
        ConfiguracionAvanzadaEmpresa.objects.create(
            empresa=self.empresa,
            manuales_pdf_habilitados=True,
        )
        rol = RolSistema.objects.create(
            nombre="Clinica Admin",
            codigo="clinica-admin-test",
            activo=True,
            puede_clinica=True,
            puede_pacientes=True,
            puede_expediente_clinico=True,
            puede_tratamientos_clinicos=True,
            puede_configuracion_clinica=True,
        )
        self.user = get_user_model().objects.create_user(
            username="clinica",
            password="pass",
            empresa=self.empresa,
            rol_sistema=rol,
        )
        self.client.force_login(self.user)

    def _foto_prueba(self, nombre="paciente.jpg"):
        image_buffer = BytesIO()
        Image.new("RGB", (32, 32), color=(24, 130, 160)).save(image_buffer, format="JPEG")
        return SimpleUploadedFile(nombre, image_buffer.getvalue(), content_type="image/jpeg")

    def _datos_formulario_general(self, **overrides):
        identidad = overrides.pop("identidad", "0801199912345")
        data = {
            "nombres": "Ana",
            "apellidos": "Mejia",
            "identidad": identidad,
            "fecha_nacimiento": "1999-08-12",
            "sexo": "masculino",
            "estado_civil": "soltero",
            "correo": "ana@example.com",
            "telefono_codigo_area": "504",
            "telefono": "99998888",
            "direccion": "",
            "lugar_nacimiento": "Tegucigalpa",
            "ocupacion": "Administradora",
            "lugar_trabajo": "No aplica",
            "informante": "yo_mismo",
            "contacto_emergencia_completo": "Maria Perez - 9999-9999",
            "referido_por": "facebook",
            "motivo_categoria": ["no_aplica"],
            "procedimientos_interes": [],
            "procedimientos_interes_otros": "No aplica",
            "funcion_apetito": "normal",
            "funcion_sueno": "normal",
            "funcion_sed": "normal",
            "funcion_miccion": "normal",
            "funcion_evacuaciones": "normal",
            "diagnostico_medico": "no",
            "diagnostico_medico_detalle": "",
            "alergias_respuesta": "no",
            "alergias_detalle": "",
            "medicamentos_respuesta": "no",
            "medicamentos_detalle": "",
            "antecedentes_infecciosos": "No aplica",
            "antecedentes_hospitalarios": ["no"],
            "antecedentes_hospitalarios_detalle": "No aplica",
            "quirurgicos_operado": ["no"],
            "quirurgicos_detalle": "No aplica",
            "consumo_riesgo": ["no"],
            "consumo_riesgo_detalle": "",
            "dieta": ["no"],
            "ejercicio": ["si"],
            "antecedentes_familiares": ["no_aplica"],
            "antecedentes_familiares_detalle": "No aplica",
            "riesgo_tromboembolico": ["ninguno"],
            "riesgo_tromboembolico_otros": "No aplica",
            "evaluacion_psicologica": ["ninguna"],
            "evaluacion_psicologica_detalle": "",
            "motivo_consulta": "Registro general",
            "consentimiento_datos": "on",
            "foto_perfil": self._foto_prueba(),
        }
        data.update(overrides)
        return data

    def test_vista_clinica_completa_renderiza_textos_sin_mojibake(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-TEST",
            nombre="Paciente Consolidado",
            identidad="1101200800619",
            fecha_nacimiento="2000-01-01",
            rh="O+",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="summary-clinical-hero"')
        self.assertContains(response, 'id="resumen-paciente"')
        self.assertContains(response, 'id="informacion-paciente"')
        self.assertContains(response, 'id="trabajo-clinico"')
        self.assertContains(response, "Historia clínica completa")
        self.assertContains(response, "Cuadros clínicos para escribir sin salir de esta pantalla")
        self.assertContains(response, "Guardar historia clínica de Capilar")
        self.assertContains(response, "años")
        self.assertContains(response, "· RH")
        self.assertNotContains(response, "area-nav")
        self.assertNotContains(response, 'id="area-')
        self.assertNotContains(response, "Ã")
        self.assertNotContains(response, "Â")

    def test_historia_clinica_paciente_es_hoja_continua_sin_mojibake(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-HOJA",
            nombre="Paciente Hoja Clinica",
            identidad="1101200800620",
            fecha_nacimiento="1995-05-10",
            rh="A+",
        )
        url = reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historia clínica del paciente")
        self.assertContains(response, "Hoja clínica continua")
        self.assertContains(response, "Cuadro de trabajo")
        self.assertContains(response, "Escribir en esta área")
        self.assertContains(response, "años")
        self.assertNotContains(response, "Ã")
        self.assertNotContains(response, "Â")

    def test_plan_tratamiento_crea_bitacora_independiente_sin_sobrescribir(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-PLAN-001",
            nombre="Paciente Plan Clinico",
            identidad="1101200800901",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            usuario=self.user,
            nombre="Dra. Candy Luque",
            especialidad="Cirugía plástica",
        )
        url = reverse(
            "clinica_planes_tratamiento_paciente",
            args=[self.empresa.slug, paciente.id],
        )

        primer_response = self.client.post(
            url,
            {"texto": "Paciente inicia curaciones cada ocho horas."},
        )
        segundo_response = self.client.post(
            url,
            {"texto": "Continuar curaciones y control en siete días."},
        )

        self.assertRedirects(primer_response, url)
        self.assertRedirects(segundo_response, url)
        planes = list(PlanTratamientoPaciente.objects.filter(paciente=paciente))
        self.assertEqual(len(planes), 2)
        self.assertEqual(planes[0].texto, "Continuar curaciones y control en siete días.")
        self.assertEqual(planes[1].texto, "Paciente inicia curaciones cada ocho horas.")
        self.assertEqual(planes[0].empresa, self.empresa)
        self.assertEqual(planes[0].creado_por, self.user)
        self.assertEqual(planes[0].profesional, profesional)
        self.assertEqual(planes[0].profesional_nombre, "Dra. Candy Luque")
        self.assertTrue(planes[0].fecha_creacion)

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Nuevo Plan")
        self.assertContains(response, "Historial de planes")
        self.assertContains(response, "Dra. Candy Luque")
        self.assertLess(
            response.content.find(b"Continuar curaciones"),
            response.content.find(b"Paciente inicia curaciones"),
        )

    def test_plan_tratamiento_respeta_lectura_y_permiso_de_escritura(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-PLAN-READ",
            nombre="Paciente Lectura Plan",
            identidad="1101200800902",
        )
        PlanTratamientoPaciente.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            texto="Plan visible para enfermería.",
            creado_por=self.user,
        )
        rol_lectura = RolSistema.objects.create(
            nombre="Lectura pacientes",
            codigo="clinica-plan-lectura-test",
            activo=True,
            puede_clinica=True,
            puede_pacientes=True,
            puede_expediente_clinico=False,
        )
        usuario_lectura = get_user_model().objects.create_user(
            username="enfermeria_lectura_plan",
            password="pass",
            empresa=self.empresa,
            rol_sistema=rol_lectura,
        )
        self.client.force_login(usuario_lectura)
        url = reverse(
            "clinica_planes_tratamiento_paciente",
            args=[self.empresa.slug, paciente.id],
        )

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Plan visible para enfermería.")
        self.assertContains(response, "Puede consultar el historial")
        self.assertNotContains(response, "Guardar nuevo plan")

        response = self.client.post(url, {"texto": "Intento no autorizado"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            PlanTratamientoPaciente.objects.filter(texto="Intento no autorizado").exists()
        )

    def test_expediente_muestra_accesos_separados_a_plan_y_especialidades(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-PLAN-MENU",
            nombre="Paciente Menu Plan",
            identidad="1101200800903",
        )
        response = self.client.get(
            reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id])
        )
        plan_url = reverse(
            "clinica_planes_tratamiento_paciente",
            args=[self.empresa.slug, paciente.id],
        )
        especialidades_url = reverse(
            "clinica_historias_especialidad",
            args=[self.empresa.slug, paciente.id],
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{plan_url}"')
        self.assertContains(response, f'href="{especialidades_url}"')
        self.assertContains(response, "Plan y Tratamiento")
        self.assertContains(response, "Especialidades")

    def test_vista_clinica_completa_guarda_nota_inline_por_area(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-INLINE",
            nombre="Paciente Nota Inline",
            identidad="1101200800633",
            fecha_nacimiento="1990-01-01",
            sexo="masculino",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        pagina = self.client.get(url)
        self.assertEqual(pagina.status_code, 200)
        self.assertContains(
            pagina,
            "/static/clinica/alopecia-hamilton-norwood-i.png",
        )
        self.assertContains(pagina, "/static/clinica/alopecia-ludwig-iii.png")
        self.assertContains(pagina, "> Marcar</span>", count=11)
        self.assertContains(pagina, "Hallazgos tricológicos")
        self.assertContains(pagina, "Hair pull test positivo")
        self.assertContains(pagina, "Patrón clínico")
        contenido = pagina.content.decode()
        self.assertNotContains(pagina, 'name="historia_capilar-profesional"')
        self.assertLess(
            contenido.index('id="baseline-label-historia_capilar-capilar_hallazgos_tricologicos"'),
            contenido.index('<label for="id_historia_capilar-historia_enfermedad_actual">'),
        )
        self.assertLess(
            contenido.index('<label for="id_historia_capilar-historia_enfermedad_actual">'),
            contenido.index("<h5>Clasificación de Alopecia: Hamilton-Norwood / Ludwig</h5>"),
        )
        self.assertLess(
            contenido.index("<h5>Clasificación de Alopecia: Hamilton-Norwood / Ludwig</h5>"),
            contenido.index('<label for="id_historia_capilar-plan_tratamiento">'),
        )

        response = self.client.post(url, {
            "tipo_historia": "capilar",
            "historia_capilar-fecha_atencion": "2026-07-28T09:30",
            "historia_capilar-capilar_hallazgos_tricologicos": ["caida_activa", "miniaturizacion_folicular"],
            "historia_capilar-capilar_distribucion_tricologica": ["frontal", "vertice"],
            "historia_capilar-capilar_patron_clinico": ["otro"],
            "historia_capilar-capilar_patron_clinico_otros": "Patrón mixto",
            "historia_capilar-alopecia_grado": "I",
            "historia_capilar-historia_enfermedad_actual": "Evolución actual desde clínica completa.",
            "historia_capilar-plan_tratamiento": "Historia actual, diagnostico y plan desde clinica completa.",
            "historia_capilar-estado": "borrador",
        })

        self.assertRedirects(response, url)
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="capilar")
        self.assertEqual(historia.plan_tratamiento, "Historia actual, diagnostico y plan desde clinica completa.")
        self.assertEqual(historia.historia_enfermedad_actual, "Evolución actual desde clínica completa.")
        self.assertEqual(historia.creado_por, self.user)
        self.assertEqual(
            historia.datos_especialidad["capilar_hallazgos_tricologicos"],
            ["caida_activa", "miniaturizacion_folicular"],
        )
        self.assertEqual(historia.datos_especialidad["capilar_distribucion_tricologica"], ["frontal", "vertice"])
        self.assertEqual(historia.datos_especialidad["capilar_patron_clinico"], ["otro"])
        self.assertEqual(historia.datos_especialidad["capilar_patron_clinico_otros"], "Patrón mixto")

    def test_historial_clinico_guarda_funciones_organicas_y_examen_fisico_estructurados(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-EVAL-001",
            nombre="Paciente Evaluacion Integral",
            identidad="1101200800701",
            fecha_nacimiento="1990-01-01",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Funciones Orgánicas")
        self.assertContains(response, "Examen Físico")
        self.assertContains(response, "Programa completo de 22 sesiones")
        self.assertContains(response, "Cuadro por fases con 30 sesiones ampliables")
        self.assertContains(response, "Tricopigmentación")
        self.assertNotContains(response, 'href="#resumen-paciente">Datos generales</a>')
        self.assertEqual(
            list(response.context["evaluacion_form"].fields["funcion_cabeza"].choices),
            [("normal", "Normal"), ("alterada", "Alterada")],
        )

        datos_evaluacion = {
            f"evaluacion-funcion_{codigo}": "normal"
            for codigo, _etiqueta in FUNCIONES_ORGANICAS_SISTEMAS
        }
        datos_evaluacion.update({
            "accion": "guardar_evaluacion_integral",
            "evaluacion-fecha_atencion": "2026-08-27T10:30",
            "evaluacion-funciones_generales": "Apetito conservado, micción y sueño normales.",
            "evaluacion-funcion_cabeza": "normal",
            "evaluacion-funcion_ojos": "alterada",
            "evaluacion-funcion_ojos_detalle": "Visión borrosa ocasional.",
            "evaluacion-examen_peso": "68",
            "evaluacion-examen_estatura": "165",
            "evaluacion-examen_imc": "24.98",
            "evaluacion-examen_ta_sistolica": "120",
            "evaluacion-examen_ta_diastolica": "80",
            "evaluacion-examen_saturacion_spo2": "99%",
            "evaluacion-examen_fisico": "Paciente consciente y orientado.",
            "evaluacion-estado": "finalizada",
        })
        response = self.client.post(url, datos_evaluacion)

        self.assertRedirects(response, url)
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="evaluacion_integral")
        self.assertEqual(historia.datos_especialidad["funciones_organicas"]["cabeza"]["estado"], "normal")
        self.assertEqual(historia.datos_especialidad["funciones_organicas"]["ojos"]["estado"], "alterada")
        self.assertEqual(historia.datos_especialidad["examen_fisico"]["peso"], "68")
        self.assertEqual(historia.examen_fisico, "Paciente consciente y orientado.")
        self.assertIn("TA sistólica: 120", historia.signos_vitales)

    def test_historial_clinico_guarda_control_tricopigmentacion(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-TRICO-001",
            nombre="Paciente Tricopigmentacion",
            identidad="1101200800702",
            fecha_nacimiento="1990-01-01",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "accion": "guardar_tricopigmentacion",
            "tricopigmentacion-fecha_atencion": "2026-08-27T11:00",
            "tricopigmentacion-numero_sesion": "2",
            "tricopigmentacion-zona_tratada": "Línea frontal",
            "tricopigmentacion-pigmento": "Castaño medio",
            "tricopigmentacion-marca_lote": "Lote TC-2026",
            "tricopigmentacion-tecnica": "Punto a punto",
            "tricopigmentacion-aguja_cartucho": "1RL",
            "tricopigmentacion-evaluacion": "Evolución favorable.",
            "tricopigmentacion-procedimiento": "Refuerzo de densidad.",
            "tricopigmentacion-indicaciones": "No mojar por 24 horas.",
            "tricopigmentacion-proxima_sesion": "2026-09-10",
            "tricopigmentacion-observaciones": "Sin reacción adversa.",
            "tricopigmentacion-estado": "finalizada",
        })

        self.assertRedirects(response, url)
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="tricopigmentacion")
        self.assertEqual(historia.datos_especialidad["zona_tratada"], "Línea frontal")
        self.assertEqual(historia.datos_especialidad["proxima_sesion"], "2026-09-10")
        self.assertEqual(historia.procedimiento, "Refuerzo de densidad.")

    def test_historial_clinico_muestra_una_sola_seccion_por_navegacion(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-FOCO-001",
            nombre="Paciente Navegacion Enfocada",
            identidad="1101200800703",
            fecha_nacimiento="1990-01-01",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        funciones = self.client.get(f"{url}?seccion=funciones_organicas")
        self.assertEqual(funciones.status_code, 200)
        self.assertContains(funciones, 'id="funciones-organicas"')
        self.assertNotContains(funciones, 'id="examen-fisico"')
        self.assertNotContains(funciones, 'id="informacion-paciente"')
        self.assertNotContains(funciones, 'id="trabajo-clinico"')
        self.assertNotContains(funciones, 'id="tricopigmentacion"')

        examen = self.client.get(f"{url}?seccion=examen_fisico")
        self.assertEqual(examen.status_code, 200)
        self.assertContains(examen, 'id="examen-fisico"')
        self.assertNotContains(examen, 'id="funciones-organicas"')
        self.assertNotContains(examen, 'id="informacion-paciente"')
        self.assertNotContains(examen, 'id="trabajo-clinico"')

        diagnostico = self.client.get(f"{url}?seccion=diagnostico")
        self.assertEqual(diagnostico.status_code, 200)
        self.assertContains(diagnostico, 'id="trabajo-clinico"')
        self.assertContains(diagnostico, 'name="historia_capilar-diagnostico"')
        self.assertNotContains(diagnostico, 'name="historia_capilar-plan_tratamiento"')
        self.assertNotContains(diagnostico, 'id="funciones-organicas"')
        self.assertNotContains(diagnostico, 'id="examen-fisico"')

    def test_menu_expediente_inicia_cerrado_y_enlaza_secciones_independientes(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-MENU-001",
            nombre="Paciente Menu Acordeon",
            identidad="1101200800704",
            fecha_nacimiento="1990-01-01",
        )
        url = reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<details class="clinical-side-group" open>')
        self.assertContains(response, "?seccion=funciones_organicas#funciones-organicas")
        self.assertContains(response, "?seccion=examen_fisico#examen-fisico")
        self.assertContains(response, "?seccion=diagnostico#trabajo-clinico")
        self.assertContains(response, "Cámara Hiperbárica")
        self.assertContains(response, "Terapias Post Quirúrgicas")
        self.assertContains(response, 'group.addEventListener("toggle"')

    def test_funciones_y_examen_guardan_registros_independientes(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-SEP-001",
            nombre="Paciente Secciones Separadas",
            identidad="1101200800705",
            fecha_nacimiento="1990-01-01",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])
        datos_funciones = {
            f"funciones-funcion_{codigo}": "normal"
            for codigo, _etiqueta in FUNCIONES_ORGANICAS_SISTEMAS
        }
        datos_funciones.update({
            "accion": "guardar_funciones_organicas",
            "funciones-fecha_atencion": "2026-08-27T12:00",
            "funciones-funciones_generales": "Funciones conservadas.",
            "funciones-funcion_respiratorio": "alterada",
            "funciones-funcion_respiratorio_detalle": "Tos ocasional.",
            "funciones-estado": "finalizada",
        })

        response = self.client.post(f"{url}?seccion=funciones_organicas", datos_funciones)

        self.assertRedirects(response, f"{url}?seccion=funciones_organicas")
        funciones = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="evaluacion_integral")
        self.assertEqual(funciones.datos_especialidad["funciones_organicas"]["respiratorio"]["estado"], "alterada")
        self.assertFalse(any(funciones.datos_especialidad["examen_fisico"].values()))
        self.assertEqual(funciones.examen_fisico, "")

        response = self.client.post(f"{url}?seccion=examen_fisico", {
            "accion": "guardar_examen_fisico",
            "examen-fecha_atencion": "2026-08-27T12:30",
            "examen-examen_peso": "70",
            "examen-examen_estatura": "168",
            "examen-examen_fisico": "Sin hallazgos patológicos.",
            "examen-estado": "finalizada",
        })

        self.assertRedirects(response, f"{url}?seccion=examen_fisico")
        examen = HistoriaClinicaEspecialidad.objects.filter(
            paciente=paciente,
            tipo="evaluacion_integral",
        ).order_by("-id").first()
        self.assertEqual(examen.datos_especialidad["examen_fisico"]["peso"], "70")
        self.assertFalse(any(
            item["estado"] or item["detalle"]
            for item in examen.datos_especialidad["funciones_organicas"].values()
        ))
        self.assertEqual(examen.examen_fisico, "Sin hallazgos patológicos.")

    def test_vista_clinica_completa_edita_texto_inline(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-EDIT-INLINE",
            nombre="Paciente Editar Texto",
            identidad="1101200800644",
            fecha_nacimiento="1990-01-01",
        )
        historia = HistoriaClinicaEspecialidad.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="capilar",
            plan_tratamiento="Texto anterior",
            creado_por=self.user,
            actualizado_por=self.user,
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "accion": "editar_texto_historia",
            "historia_id": historia.id,
            "texto_historia": "Texto actualizado desde la vista completa.",
        })

        self.assertRedirects(response, url)
        historia.refresh_from_db()
        self.assertEqual(historia.plan_tratamiento, "Texto actualizado desde la vista completa.")
        self.assertEqual(historia.actualizado_por, self.user)

    def test_boton_eliminar_nota_solo_aparece_para_dueno_erp(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-DEL-VIS",
            nombre="Paciente Delete Visible",
            identidad="1101200800670",
            fecha_nacimiento="1990-01-01",
        )
        HistoriaClinicaEspecialidad.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="capilar",
            plan_tratamiento="Nota privada",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)
        self.assertNotContains(response, "Eliminar nota")

        dueno = get_user_model().objects.create_user(
            username="dannyvarela25",
            email="dannyvarela25@gmail.com",
            password="pass",
            empresa=self.empresa,
            rol_sistema=self.user.rol_sistema,
        )
        self.client.force_login(dueno)
        response = self.client.get(url)

        self.assertContains(response, "Eliminar nota")

    def test_solo_dueno_erp_puede_eliminar_nota_clinica(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-DEL-NOTA",
            nombre="Paciente Delete Nota",
            identidad="1101200800671",
            fecha_nacimiento="1990-01-01",
        )
        historia = HistoriaClinicaEspecialidad.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="capilar",
            plan_tratamiento="Nota a eliminar",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "accion": "eliminar_historia",
            "historia_id": historia.id,
        })
        self.assertRedirects(response, url)
        self.assertTrue(HistoriaClinicaEspecialidad.objects.filter(id=historia.id).exists())

        dueno = get_user_model().objects.create_user(
            username="daniel.varela",
            email="dannyvarela25@gmail.com",
            password="pass",
            empresa=self.empresa,
            rol_sistema=self.user.rol_sistema,
        )
        self.client.force_login(dueno)
        response = self.client.post(url, {
            "accion": "eliminar_historia",
            "historia_id": historia.id,
        })

        self.assertRedirects(response, url)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.filter(id=historia.id).exists())

    def test_seguimientos_paciente_tiene_pantalla_propia_y_edicion(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-SEG",
            nombre="Paciente Seguimiento",
            identidad="1101200800672",
            fecha_nacimiento="1990-01-01",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            nombre="Dra. Candy Luque",
            especialidad="Cirugia plastica",
        )
        cita = CitaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            profesional=profesional,
            fecha_hora=timezone.make_aware(datetime(2026, 8, 1, 14, 0)),
            estado="confirmada",
            canal="recepcion",
            motivo="Recordatorio: Botox",
            es_recordatorio_tratamiento=True,
            tratamiento_recordatorio="Botox",
        )
        url = reverse("clinica_seguimientos_paciente", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Seguimiento estético / clínico")
        self.assertContains(response, "Recordatorios del paciente")
        self.assertNotContains(response, "Agregar seleccionados")
        self.assertContains(response, 'id="treatmentReminderSubmit"')

        response = self.client.post(url, {
            "accion": "editar_recordatorio",
            "recordatorio_id": cita.id,
            "tratamiento": "Retoque de Botox actualizado",
            "fecha": "2026-08-15",
            "hora": "03:30",
            "periodo": "PM",
            "profesional": str(profesional.id),
            "nota": "Ajustado desde modulo de seguimientos.",
        })

        self.assertRedirects(response, url)
        cita.refresh_from_db()
        self.assertEqual(cita.tratamiento_recordatorio, "Retoque de Botox actualizado")
        self.assertEqual(timezone.localtime(cita.fecha_hora).hour, 15)
        self.assertEqual(timezone.localtime(cita.fecha_hora).minute, 30)

    def test_vista_clinica_completa_toma_profesional_del_usuario_vinculado(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-PRO-AUTO",
            nombre="Paciente Profesional Automatico",
            identidad="1101200800655",
            fecha_nacimiento="1990-01-01",
            sexo="masculino",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            usuario=self.user,
            nombre="Dra. Candy Luque",
            especialidad="Cirugia plastica",
        )
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "tipo_historia": "capilar",
            "historia_capilar-fecha_atencion": "2026-07-29T09:30",
            "historia_capilar-alopecia_escala": "hamilton_norwood",
            "historia_capilar-alopecia_grado": "I",
            "historia_capilar-plan_tratamiento": "Plan con profesional automatico.",
            "historia_capilar-estado": "borrador",
        })

        self.assertRedirects(response, url)
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="capilar")
        self.assertEqual(historia.profesional, profesional)

    def test_vista_clinica_completa_no_atribuye_profesional_por_coincidir_nombre(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-LUIS-AUTO",
            nombre="Paciente Luis Automatico",
            identidad="1101200800666",
            fecha_nacimiento="1990-01-01",
        )
        usuario_luis = get_user_model().objects.create_user(
            username="luis.gonzales",
            password="pass",
            empresa=self.empresa,
            rol_sistema=self.user.rol_sistema,
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            nombre="Dr. Luis Gonzales",
            especialidad="Cirugia",
        )
        self.client.force_login(usuario_luis)
        url = reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "tipo_historia": "cirugia_plastica",
            "historia_cirugia_plastica-fecha_atencion": "2026-07-29T10:30",
            "historia_cirugia_plastica-plan_tratamiento": "Plan asignado a Luis.",
            "historia_cirugia_plastica-estado": "borrador",
        })

        self.assertRedirects(response, url)
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente, tipo="cirugia_plastica")
        self.assertIsNone(historia.profesional_id)
        self.assertEqual((historia.creado_por_id, historia.actualizado_por_id), (usuario_luis.pk, usuario_luis.pk))
        self.assertIsNone(profesional.usuario_id)

    def test_editar_paciente_usa_formulario_general_moderno(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-EDIT",
            primer_nombre="Paciente",
            primer_apellido="Viejo",
            nombre="Paciente Viejo",
            identidad="0801199912345",
            fecha_nacimiento="1999-08-12",
            sexo="femenino",
            estado_civil="soltero",
            whatsapp="99990000",
            telefono="99990000",
        )
        url = reverse("clinica_editar_paciente", args=[self.empresa.slug, paciente.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Actualice los datos generales del paciente")
        self.assertContains(response, "Actualizar paciente")
        self.assertNotContains(response, "Foto inicial del paciente")

        data = self._datos_formulario_general(
            nombres="Paciente Actualizado",
            apellidos="Desde Formulario",
            identidad=paciente.identidad,
            telefono="98887777",
            correo="nuevo@example.com",
        )
        response = self.client.post(url, data)

        self.assertRedirects(response, reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]))
        paciente.refresh_from_db()
        self.assertEqual(paciente.nombre, "Paciente Actualizado Desde Formulario")
        self.assertEqual(paciente.whatsapp, "50498887777")
        self.assertEqual(paciente.correo, "nuevo@example.com")

    def test_editar_nombre_de_paciente_creado_desde_enlace_completado(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-EDIT-LINK",
            primer_nombre="Nombre",
            primer_apellido="Equivocado",
            nombre="Nombre Equivocado",
            identidad="0801199512345",
            fecha_nacimiento="1995-08-12",
            sexo="femenino",
            estado_civil="soltero",
            whatsapp="99990001",
            telefono="99990001",
        )
        PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="general",
            token_hash="edicion-desde-enlace-completado",
            token_preview="edicion...",
            estado="completada",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=30),
            fecha_completada=timezone.now(),
            datos_generales={
                "referido_por": "facebook",
                "informante": "yo_mismo",
                "formulario_general": {
                    "motivo_categoria": ["no_aplica"],
                    "procedimientos_interes": [],
                    "procedimientos_interes_otros": "",
                },
            },
        )
        url = reverse("clinica_editar_paciente", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url, {
            "nombres": "Nombre Correcto",
            "apellidos": "Paciente",
            "identidad": paciente.identidad,
            "fecha_nacimiento": "1995-08-12",
            "sexo": "femenino",
            "estado_civil": "soltero",
            "correo": "",
            "telefono_codigo_area": "504",
            "telefono": "99990001",
            "direccion": "",
            "lugar_nacimiento": "",
            "ocupacion": "",
            "lugar_trabajo": "",
            "informante": "yo_mismo",
            "contacto_emergencia_completo": "",
            "referido_por": "facebook",
            "motivo_categoria": ["no_aplica"],
            "procedimientos_interes_otros": "",
        })

        self.assertRedirects(response, reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]))
        paciente.refresh_from_db()
        self.assertEqual(paciente.nombre, "Nombre Correcto Paciente")

    def test_editar_paciente_libera_identidad_de_perfil_inactivo(self):
        identidad_anterior = "0801199413996"
        identidad_correcta = "0801199413997"
        cliente_anterior = Cliente.objects.create(
            empresa=self.empresa,
            nombre="Paciente Identidad Anterior",
            rtn=identidad_anterior,
        )
        cliente_correcto = Cliente.objects.create(
            empresa=self.empresa,
            nombre="Perfil Correcto",
            rtn=identidad_correcta,
        )
        cliente_correcto.activo = False
        cliente_correcto.save(update_fields=["activo"])
        paciente = Paciente.objects.get(cliente=cliente_anterior)
        paciente.primer_nombre = "Paciente"
        paciente.primer_apellido = "Identidad"
        paciente.fecha_nacimiento = "1994-01-13"
        paciente.sexo = "masculino"
        paciente.estado_civil = "soltero"
        paciente.whatsapp = "99990000"
        paciente.telefono = "99990000"
        paciente.save()

        response = self.client.post(
            reverse("clinica_editar_paciente", args=[self.empresa.slug, paciente.id]),
            self._datos_formulario_general(
                nombres="Paciente",
                apellidos="Identidad",
                identidad=identidad_correcta,
            ),
        )

        self.assertRedirects(
            response,
            reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]),
        )
        paciente.refresh_from_db()
        cliente_anterior.refresh_from_db()
        cliente_correcto.refresh_from_db()
        self.assertEqual(paciente.identidad, identidad_correcta)
        self.assertEqual(paciente.cliente_id, cliente_anterior.id)
        self.assertEqual(cliente_anterior.rtn, identidad_correcta)
        self.assertFalse(cliente_correcto.rtn)
        self.assertFalse(Paciente.objects.filter(
            empresa=self.empresa,
            identidad=identidad_anterior,
            activo=True,
        ).exists())

    def test_nuevo_paciente_reutiliza_identidad_de_expediente_inactivo(self):
        identidad = "0801199413996"
        paciente_inactivo = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-INACTIVO-ID",
            nombre="Paciente Inactivo",
            identidad=identidad,
            activo=False,
        )

        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(identidad=identidad),
        )

        self.assertEqual(response.status_code, 302)
        paciente_inactivo.refresh_from_db()
        self.assertFalse(paciente_inactivo.identidad)
        self.assertEqual(Paciente.objects.filter(
            empresa=self.empresa,
            identidad=identidad,
            activo=True,
        ).count(), 1)

    def test_nueva_cita_clinica_usa_control_unificado_am_pm(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa, expediente_codigo="HM-CITA", nombre="Paciente Cita"
        )
        profesional = ProfesionalSalud.objects.create(empresa=self.empresa, nombre="Dra. Cita")
        servicio = ServicioClinico.objects.create(empresa=self.empresa, nombre="Consulta General")
        url = reverse("clinica_crear_cita", args=[self.empresa.slug])

        response = self.client.get(url)
        self.assertContains(response, "clinic-datetime")
        self.assertContains(response, "Fecha y hora")

        response = self.client.post(url, {
            "paciente": paciente.id,
            "profesional": profesional.id,
            "servicio": servicio.id,
            "fecha_cita": "2026-06-26",
            "hora_cita": "03:15",
            "periodo_cita": "PM",
            "estado": "solicitada",
            "canal": "recepcion",
            "motivo": "Consulta de prueba",
            "pagada": "on",
            "sala": "1",
            "observaciones": "",
        })

        self.assertEqual(response.status_code, 302)
        cita = CitaClinica.objects.get(empresa=self.empresa, paciente=paciente)
        self.assertTrue(cita.pagada)
        self.assertEqual(timezone.localtime(cita.fecha_hora).hour, 15)
        self.assertEqual(timezone.localtime(cita.fecha_hora).minute, 15)
        agenda = CitaCliente.objects.get(empresa=self.empresa, cita_clinica=cita)
        self.assertTrue(agenda.pagada)
        self.assertTrue(agenda.enviar_confirmacion_whatsapp)
        self.assertTrue(agenda.recordatorio_semana_whatsapp)
        self.assertTrue(agenda.recordatorio_dia_whatsapp)

    def test_cita_clinica_cortesia_se_sincroniza_y_no_admite_pago(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CORTESIA",
            nombre="Paciente Cortesía",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            nombre="Dra. Cortesía",
        )
        servicio = ServicioClinico.objects.create(
            empresa=self.empresa,
            nombre="Consulta de cortesía",
        )
        url = reverse("clinica_crear_cita", args=[self.empresa.slug])
        datos = {
            "paciente": paciente.id,
            "profesional": profesional.id,
            "servicio": servicio.id,
            "fecha_cita": "2026-09-22",
            "hora_cita": "11:30",
            "periodo_cita": "AM",
            "estado": "solicitada",
            "canal": "recepcion",
            "motivo": "Atención sin cobro",
            "cortesia": "on",
            "sala": "1",
            "observaciones": "",
        }

        response = self.client.post(url, datos)

        self.assertEqual(response.status_code, 302)
        cita = CitaClinica.objects.get(empresa=self.empresa, paciente=paciente)
        self.assertTrue(cita.cortesia)
        self.assertFalse(cita.pagada)
        self.assertTrue(cita.cita_agenda.cortesia)
        calendario = self.client.get(reverse("clinica_citas", args=[self.empresa.slug]))
        self.assertContains(calendario, "is-courtesy")
        self.assertContains(calendario, "Cortesía")

        conflicto = CitaClinicaForm(
            {**datos, "pagada": "on"},
            empresa=self.empresa,
        )
        self.assertFalse(conflicto.is_valid())
        self.assertIn("no puede marcarse también como pagada", conflicto.errors.as_text())

    def test_paciente_medico_exige_identidad_en_validacion(self):
        for slug in ("hospital_mia", "medical_spa"):
            with self.subTest(slug=slug):
                self.empresa.slug = slug
                self.empresa.save(update_fields=["slug"])
                paciente = Paciente(
                    empresa=self.empresa,
                    expediente_codigo=f"{slug}-SIN-ID",
                    primer_nombre="Paciente",
                    primer_apellido="Sin Documento",
                    nombre="Paciente Sin Documento",
                )

                with self.assertRaisesMessage(ValidationError, "La identidad es obligatoria"):
                    paciente.full_clean()

    def test_nueva_cita_clinica_permite_crear_paciente_sin_salir(self):
        url = reverse("clinica_crear_cita", args=[self.empresa.slug])
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "+ Nuevo paciente")
        self.assertContains(response, "patientQuickModal")

        response = self.client.post(
            reverse("clinica_crear_paciente_rapido", args=[self.empresa.slug]),
            {
                "tipo_id": "dni",
                "identidad": "0801198812345",
                "primer_nombre": "Laura",
                "primer_apellido": "Martínez",
                "fecha_nacimiento": "1988-07-10",
                "sexo": "femenino",
                "whatsapp": "99887766",
                "correo": "laura@example.com",
            },
        )

        self.assertEqual(response.status_code, 200)
        paciente = Paciente.objects.get(id=response.json()["paciente"]["id"])
        self.assertEqual(paciente.nombre, "Laura Martínez")
        self.assertEqual(paciente.creado_por, self.user)
        self.assertIsNotNone(paciente.cliente_id)
        self.assertEqual(paciente.cliente.telefono_whatsapp, "99887766")

    def test_rol_con_expediente_puede_ver_preconsultas_sin_permiso_pacientes(self):
        rol_medico = RolSistema.objects.create(
            nombre="Medico expediente",
            codigo="medico-expediente-test",
            activo=True,
            puede_clinica=True,
            puede_pacientes=False,
            puede_expediente_clinico=True,
        )
        medico = get_user_model().objects.create_user(
            username="medico-expediente",
            password="pass",
            empresa=self.empresa,
            rol_sistema=rol_medico,
        )
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-PRE-001",
            nombre="Paciente Preconsulta",
            identidad="0801198800001",
        )
        preconsulta = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="general",
            token_hash="hash-preconsulta-detalle-test",
            token_preview="preview",
            estado="completada",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=1),
            fecha_completada=timezone.now(),
            motivo_consulta="Consulta completada",
            datos_generales={
                "nombres": "Paciente",
                "apellidos": "Preconsulta",
                "formulario_general": {"historia_mejorar": "Desea mejorar"},
            },
        )
        self.client.force_login(medico)

        response = self.client.get(
            reverse("clinica_preconsulta_detalle", args=[self.empresa.slug, paciente.id, preconsulta.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Consulta completada")
        self.assertContains(response, "Formulario completado · General")
        self.assertContains(response, "Información privada y confidencial")
        self.assertNotContains(response, "Ã")
        self.assertNotContains(response, "Â")

    def test_servicios_clinicos_incluyen_categoria_spa_estetica_no_medica(self):
        response = self.client.get(reverse("clinica_servicios", args=[self.empresa.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Faciales, masajes, hidrataciones, tratamientos esteticos no medicos",
        )

    def test_catalogo_tratamientos_de_citas_se_administra_desde_clinica(self):
        self.user.es_administrador_empresa = True
        self.user.save(update_fields=["es_administrador_empresa"])

        response = self.client.post(
            reverse("clinica_tratamientos", args=[self.empresa.slug]),
            {"accion": "crear_opcion_agenda", "nombre": "Terapia intravenosa"},
        )
        self.assertRedirects(response, reverse("clinica_tratamientos", args=[self.empresa.slug]))
        opcion = OpcionServicioAgenda.objects.get(
            empresa=self.empresa,
            categoria="tratamientos",
            nombre="Terapia intravenosa",
        )

        listado = self.client.get(reverse("clinica_tratamientos", args=[self.empresa.slug]))
        self.assertContains(listado, "Terapia intravenosa")
        self.assertContains(
            listado,
            reverse("clinica_tratamiento_agenda_editar", args=[self.empresa.slug, opcion.id]),
        )

        response = self.client.post(
            reverse("clinica_tratamiento_agenda_editar", args=[self.empresa.slug, opcion.id]),
            {"nombre": "Terapia intravenosa premium"},
        )
        self.assertRedirects(response, reverse("clinica_tratamientos", args=[self.empresa.slug]))
        opcion.refresh_from_db()
        self.assertEqual(opcion.nombre, "Terapia intravenosa premium")
        self.assertFalse(opcion.activo)

        response = self.client.post(
            reverse("clinica_tratamiento_agenda_eliminar", args=[self.empresa.slug, opcion.id]),
        )
        self.assertRedirects(response, reverse("clinica_tratamientos", args=[self.empresa.slug]))
        self.assertFalse(OpcionServicioAgenda.objects.filter(id=opcion.id).exists())

    def test_dueno_erp_puede_editar_y_eliminar_servicios_clinicos(self):
        servicio = ServicioClinico.objects.create(
            empresa=self.empresa,
            nombre="Servicio temporal",
            categoria="tratamiento",
            duracion_minutos=60,
        )
        dueno = get_user_model().objects.create_user(
            username="dannyvarela25",
            email="dannyvarela25@gmail.com",
            password="pass",
            empresa=self.empresa,
            rol_sistema=self.user.rol_sistema,
        )
        self.client.force_login(dueno)

        listado = self.client.get(reverse("clinica_servicios", args=[self.empresa.slug]))
        self.assertContains(listado, reverse("clinica_servicio_editar", args=[self.empresa.slug, servicio.id]))
        self.assertContains(listado, reverse("clinica_servicio_eliminar", args=[self.empresa.slug, servicio.id]))

        response = self.client.post(
            reverse("clinica_servicio_editar", args=[self.empresa.slug, servicio.id]),
            {
                "nombre": "Servicio actualizado",
                "categoria": "tratamiento",
                "duracion_minutos": 45,
                "color_calendario": "#2563eb",
                "precio_referencia": "100.00",
                "activo": "on",
            },
        )
        self.assertRedirects(response, reverse("clinica_servicios", args=[self.empresa.slug]))
        servicio.refresh_from_db()
        self.assertEqual(servicio.nombre, "Servicio actualizado")

        response = self.client.post(
            reverse("clinica_servicio_eliminar", args=[self.empresa.slug, servicio.id])
        )
        self.assertRedirects(response, reverse("clinica_servicios", args=[self.empresa.slug]))
        self.assertFalse(ServicioClinico.objects.filter(id=servicio.id).exists())

    def test_usuario_ajeno_no_puede_editar_ni_eliminar_servicios_clinicos(self):
        servicio = ServicioClinico.objects.create(
            empresa=self.empresa,
            nombre="Servicio protegido",
            categoria="consulta",
        )

        response = self.client.post(
            reverse("clinica_servicio_editar", args=[self.empresa.slug, servicio.id]),
            {
                "nombre": "Cambio no autorizado",
                "categoria": "consulta",
                "duracion_minutos": 60,
                "precio_referencia": "0.00",
            },
        )
        self.assertRedirects(response, reverse("clinica_servicios", args=[self.empresa.slug]))
        servicio.refresh_from_db()
        self.assertEqual(servicio.nombre, "Servicio protegido")

        response = self.client.post(
            reverse("clinica_servicio_eliminar", args=[self.empresa.slug, servicio.id])
        )
        self.assertRedirects(response, reverse("clinica_servicios", args=[self.empresa.slug]))
        self.assertTrue(ServicioClinico.objects.filter(id=servicio.id).exists())

    def test_crear_paciente_basico_no_inventa_alerta_alergica(self):
        response = self.client.get(reverse("clinica_crear_paciente", args=[self.empresa.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Formulario de historia clinica")
        self.assertContains(response, "Crear expediente")
        self.assertContains(response, "Subir archivo")

        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(
                alergias="Penicilina",
                alergias_seleccion=["medicamentos"],
            ),
        )

        self.assertEqual(response.status_code, 302)
        paciente = Paciente.objects.get(empresa=self.empresa, identidad="0801199912345")
        self.assertFalse(paciente.es_alergico)
        self.assertIsNone(paciente.alergias)
        self.assertIsNotNone(paciente.cliente)
        self.assertTrue(Cliente.objects.filter(empresa=self.empresa, rtn="0801199912345").exists())
        self.assertEqual(PreconsultaClinica.objects.filter(paciente=paciente, estado="completada").count(), 1)

        response = self.client.get(reverse("clinica_pacientes", args=[self.empresa.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ver")

        response = self.client.get(reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historial Clinico")
        self.assertContains(response, "Anexos")
        self.assertContains(response, "Datos generales")
        self.assertContains(response, "Motivo de consulta")
        self.assertContains(response, "Funciones orgánicas")
        self.assertContains(response, "Plan y tratamiento")
        self.assertContains(response, "Laboratorio")
        self.assertContains(response, "Radiografías")
        self.assertContains(response, "Recetas médicas")
        self.assertContains(response, "Fotografías / Videos")
        self.assertContains(response, "Cirugía Plástica")
        self.assertContains(response, "Seguimiento Estético / Clínico")
        self.assertContains(response, "Examen físico")
        self.assertContains(response, "Tricopigmentación")
        self.assertContains(response, "Cuadro longitudinal completo de 22 sesiones")
        self.assertContains(response, "Cuadro por fases con 30 sesiones ampliables")
        self.assertNotContains(response, 'class="clinical-side-actions"')
        self.assertNotContains(response, "Nueva nota clínica")
        self.assertContains(response, "Recordatorios de tratamiento al calendario")
        self.assertNotContains(response, "Evaluacion medica integral")
        self.assertNotContains(response, "Documentos clinicos")
        self.assertNotContains(response, "Biblioteca documental")
        self.assertContains(response, "Tratamientos del paciente")
        self.assertNotContains(response, "Biblioteca visual del paciente")
        self.assertNotContains(response, "Agenda del paciente")
        self.assertNotContains(response, "Agregar seleccionados")
        self.assertContains(response, "patient-evolution-carousel")
        self.assertContains(response, "patientPhotoModal")

    @patch("clinica.views._sincronizar_cliente_facturacion_paciente")
    def test_crear_paciente_muestra_error_si_falla_sincronizacion_cliente(self, sincronizar):
        sincronizar.side_effect = ValidationError({"rtn": "Ya existe un cliente con este RTN en la empresa."})

        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(identidad="0801199912350", nombres="Paciente", apellidos="ConError"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revise los campos marcados")
        self.assertFalse(Paciente.objects.filter(empresa=self.empresa, identidad="0801199912350").exists())

    def test_crear_paciente_no_se_bloquea_por_foto_inicial_mayor(self):
        image_buffer = BytesIO()
        Image.effect_noise((3200, 3200), 100).convert("RGB").save(image_buffer, format="JPEG", quality=95)
        self.assertGreater(len(image_buffer.getvalue()), 5 * 1024 * 1024)
        foto_grande = SimpleUploadedFile("grande.jpg", image_buffer.getvalue(), content_type="image/jpeg")

        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(identidad="0801199912351", nombres="Foto", apellidos="Grande", foto_perfil=foto_grande),
        )

        self.assertEqual(response.status_code, 302)
        paciente = Paciente.objects.get(empresa=self.empresa, identidad="0801199912351")
        self.assertFalse(bool(paciente.foto_perfil))

    def test_crear_paciente_refresca_expediente_si_el_codigo_ya_existe(self):
        Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-00001",
            nombre="Paciente Inicial",
            identidad="0801199900001",
        )
        Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-00118",
            nombre="Paciente Existente",
            identidad="0801199900118",
        )

        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(identidad="0801199912352", nombres="Codigo", apellidos="Nuevo"),
        )

        self.assertEqual(response.status_code, 302)
        paciente = Paciente.objects.get(empresa=self.empresa, identidad="0801199912352")
        self.assertEqual(paciente.expediente_codigo, "MIA-00119")

    def test_paciente_permite_subir_plan_consentimiento_pdf(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CONS",
            nombre="Paciente Consentimiento",
            identidad="0801199900001",
        )
        pdf = SimpleUploadedFile(
            "consentimiento.pdf",
            b"%PDF-1.4\n%test\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF",
            content_type="application/pdf",
        )
        response = self.client.post(
            reverse("clinica_subir_consentimiento_paciente", args=[self.empresa.slug, paciente.id]),
            {
                "titulo": "Consentimiento cirugía capilar",
                "version": "2026-07",
                "firmado_por": "Paciente Consentimiento",
                "fecha_firma": "2026-07-09T09:30",
                "estado": "firmado",
                "archivo": pdf,
            },
        )

        self.assertEqual(response.status_code, 302)
        consentimiento = ConsentimientoClinico.objects.get(paciente=paciente)
        self.assertEqual(consentimiento.titulo, "Consentimiento cirugía capilar")
        self.assertEqual(consentimiento.estado, "firmado")
        self.assertTrue(consentimiento.archivo.name.endswith(".pdf"))

        detalle = self.client.get(reverse("clinica_consentimientos_paciente", args=[self.empresa.slug, paciente.id]))
        self.assertEqual(detalle.status_code, 200)
        self.assertContains(detalle, "Biblioteca de PDF firmados")
        self.assertContains(detalle, "Consentimiento cirugía capilar")
        self.assertContains(detalle, "Abrir PDF")

    def test_paciente_permite_subir_examen_y_crear_receta_imprimible(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX",
            nombre="Paciente Receta",
            identidad="0801199900099",
        )
        archivo = SimpleUploadedFile("examen.pdf", b"%PDF-1.4 test", content_type="application/pdf")

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("clinica_subir_examen_paciente", args=[self.empresa.slug, paciente.id]),
                {
                    "titulo": "Hemograma",
                    "tipo": "laboratorio",
                    "fecha_examen": "2026-07-11",
                    "laboratorio": "Lab Demo",
                    "descripcion": "Resultado preoperatorio",
                    "archivo": archivo,
                },
            )
            self.assertEqual(response.status_code, 302)
            self.assertTrue(ExamenPaciente.objects.filter(paciente=paciente, titulo="Hemograma").exists())
            response = self.client.get(reverse("clinica_examenes_paciente", args=[self.empresa.slug, paciente.id]))
            self.assertContains(response, "Hemograma")

        response = self.client.post(
            reverse("clinica_crear_receta_paciente", args=[self.empresa.slug, paciente.id]),
            {
                "fecha": "2026-07-11",
                "diagnostico": "Control postoperatorio",
                "medicamento_producto_id": [""],
                "medicamento_manual": ["Antibiotico demo"],
                "medicamento_cantidad": ["10 tabletas"],
                "medicamento_indicaciones": ["Tomar 1 tableta cada 12 horas por 5 dias."],
                "medicamento_observaciones": [""],
                "indicaciones": "Tomar 1 tableta cada 12 horas por 5 dias.",
                "observaciones": "No suspender sin indicacion medica.",
            },
        )
        receta = RecetaMedica.objects.get(paciente=paciente)
        self.assertRedirects(response, reverse("clinica_receta_imprimir", args=[self.empresa.slug, paciente.id, receta.id]))
        response = self.client.get(reverse("clinica_receta_imprimir", args=[self.empresa.slug, paciente.id, receta.id]))
        self.assertContains(response, "Receta medica")
        self.assertContains(response, "Antibiotico demo")
        self.assertContains(response, "Tomar 1 tableta")

    def test_receta_avanzada_permite_busqueda_manual_y_plantillas(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX-ADV",
            nombre="Paciente Receta Avanzada",
            identidad="0801199900199",
        )
        response = self.client.post(
            reverse("clinica_crear_plantilla_receta", args=[self.empresa.slug]),
            {
                "nombre": "Plantilla control",
                "diagnostico": "Control clínico",
                "indicaciones_generales": "Mantener hidratación.",
                "observaciones": "Revisar en cinco días.",
                "activa": "on",
                "medicamento_producto_id": ["", ""],
                "medicamento_manual": ["Medicamento indicado", "Medicamento externo"],
                "medicamento_cantidad": ["1 caja", "10 tabletas"],
                "medicamento_indicaciones": ["Cada 12 horas", "Una diaria"],
                "medicamento_observaciones": ["Con alimentos", "Por la noche"],
            },
        )
        self.assertRedirects(response, reverse("clinica_plantillas_recetas", args=[self.empresa.slug]))
        plantilla = PlantillaReceta.objects.get(empresa=self.empresa, nombre="Plantilla control")
        self.assertEqual(plantilla.detalles.count(), 2)
        self.assertEqual(plantilla.detalles.filter(producto__isnull=True).count(), 2)
        self.assertEqual(plantilla.detalles.filter(medicamento_manual="Medicamento indicado").count(), 1)
        self.assertEqual(plantilla.detalles.filter(medicamento_manual="Medicamento externo").count(), 1)

        response = self.client.get(reverse("clinica_crear_receta_paciente", args=[self.empresa.slug, paciente.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Buscar por nombre o código")
        self.assertContains(response, "Plantilla control")

        response = self.client.post(
            reverse("clinica_crear_receta_paciente", args=[self.empresa.slug, paciente.id]),
            {
                "fecha": "2026-08-18",
                "diagnostico": "Control clínico",
                "indicaciones": "Mantener hidratación.",
                "observaciones": "Revisar en cinco días.",
                "medicamento_producto_id": ["", ""],
                "medicamento_manual": ["Medicamento indicado", "Medicamento externo"],
                "medicamento_cantidad": ["1 caja", "10 tabletas"],
                "medicamento_indicaciones": ["Cada 12 horas", "Una diaria"],
                "medicamento_observaciones": ["Con alimentos", "Por la noche"],
            },
        )
        receta = RecetaMedica.objects.get(paciente=paciente)
        self.assertRedirects(response, reverse("clinica_receta_imprimir", args=[self.empresa.slug, paciente.id, receta.id]))
        self.assertEqual(RecetaMedicaDetalle.objects.filter(receta=receta).count(), 2)
        self.assertEqual(list(receta.productos.values_list("id", flat=True)), [])
        response = self.client.get(reverse("clinica_receta_imprimir", args=[self.empresa.slug, paciente.id, receta.id]))
        self.assertContains(response, "Medicamento indicado")
        self.assertContains(response, "Medicamento externo")
        self.assertContains(response, "Cada 12 horas")

    def test_catalogo_recetas_comparte_solo_referencias_de_medical_spa_segun_empresa(self):
        modulo = Modulo.objects.get(codigo="clinica_medica")
        medical_spa = Empresa.objects.create(
            nombre="Medical Spa", slug="medical_spa", rtn="0801199900801", tipo_solucion="clinica"
        )
        luque = Empresa.objects.create(
            nombre="Luque Aestetic", slug="luque_aestetic", rtn="0801199900802", tipo_solucion="clinica"
        )
        servicios = Empresa.objects.create(
            nombre="Servicios Médicos", slug="serviciosmedicos", rtn="0801199900803", tipo_solucion="clinica"
        )
        for empresa in (medical_spa, luque, servicios):
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
        self.user.empresas_acceso.add(medical_spa, luque, servicios)

        producto_spa = Producto.objects.create(
            empresa=medical_spa, nombre="Producto Medical Spa", codigo="RX-SPA-01", precio=100
        )
        servicio_spa = Producto.objects.create(
            empresa=medical_spa,
            nombre="Servicio Medical Spa",
            codigo="RX-SPA-02",
            precio=200,
            tipo_item="servicio",
            controla_inventario=False,
        )
        producto_luque = Producto.objects.create(
            empresa=luque, nombre="Producto propio Luque", codigo="RX-LUQ-01", precio=150
        )
        producto_hospital = Producto.objects.create(
            empresa=self.empresa, nombre="Producto Hospital", codigo="RX-HM-01", precio=175
        )
        propietarios_iniciales = dict(Producto.objects.values_list("id", "empresa_id"))
        pacientes = {}
        for indice, empresa in enumerate((medical_spa, luque, servicios, self.empresa), start=1):
            pacientes[empresa.slug] = Paciente.objects.create(
                empresa=empresa,
                expediente_codigo=f"RX-CAT-{indice}",
                nombre=f"Paciente {empresa.nombre}",
                identidad=f"08011999008{indice:02d}",
            )

        receta_historica = RecetaMedica.objects.create(
            empresa=self.empresa,
            paciente=pacientes[self.empresa.slug],
            indicaciones="Receta hospitalaria emitida anteriormente.",
            creada_por=self.user,
        )
        receta_historica.productos.add(producto_hospital)
        RecetaMedicaDetalle.objects.create(
            receta=receta_historica,
            producto=producto_hospital,
            indicaciones="Mantener indicación histórica.",
        )

        ids_spa = {producto_spa.id, servicio_spa.id}
        for empresa in (medical_spa, luque, servicios):
            response = self.client.get(
                reverse("clinica_crear_receta_paciente", args=[empresa.slug, pacientes[empresa.slug].id])
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                {item["id"] for item in response.context["catalogo_medicamentos"]},
                ids_spa,
            )
            self.assertContains(response, 'role="combobox"', html=False)
            self.assertContains(response, 'search.addEventListener("click", renderResults)', html=False)
            self.assertContains(response, 'const matches = (query ? catalog.filter', html=False)
            self.assertContains(response, 'event.key === "ArrowDown"', html=False)

        response_hospital = self.client.get(
            reverse(
                "clinica_crear_receta_paciente",
                args=[self.empresa.slug, pacientes[self.empresa.slug].id],
            )
        )
        self.assertEqual(response_hospital.context["catalogo_medicamentos"], [])
        self.assertNotContains(response_hospital, producto_hospital.nombre)
        receta_impresa = self.client.get(
            reverse(
                "clinica_receta_imprimir",
                args=[self.empresa.slug, pacientes[self.empresa.slug].id, receta_historica.id],
            )
        )
        self.assertContains(receta_impresa, producto_hospital.nombre)

        receta_url = reverse(
            "clinica_crear_receta_paciente", args=[luque.slug, pacientes[luque.slug].id]
        )
        response = self.client.post(
            receta_url,
            {
                "fecha": "2026-09-14",
                "medicamento_producto_id": [str(producto_spa.id)],
                "medicamento_manual": [""],
                "medicamento_cantidad": ["1 unidad"],
                "medicamento_indicaciones": ["Aplicar según indicación médica"],
                "medicamento_observaciones": [""],
                "indicaciones": "Prescripción de referencia.",
            },
        )
        receta = RecetaMedica.objects.get(empresa=luque, paciente=pacientes[luque.slug])
        self.assertRedirects(
            response,
            reverse("clinica_receta_imprimir", args=[luque.slug, pacientes[luque.slug].id, receta.id]),
        )
        self.assertEqual(receta.detalles_medicamentos.get().producto_id, producto_spa.id)

        response = self.client.post(
            receta_url,
            {
                "fecha": "2026-09-14",
                "medicamento_producto_id": [str(producto_luque.id)],
                "medicamento_manual": [""],
                "medicamento_cantidad": ["1 unidad"],
                "medicamento_indicaciones": ["No debe aceptarse desde este catálogo"],
                "medicamento_observaciones": [""],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(RecetaMedica.objects.filter(empresa=luque).count(), 1)
        self.assertEqual(dict(Producto.objects.values_list("id", "empresa_id")), propietarios_iniciales)
        self.assertEqual(Producto.objects.count(), 4)

    def test_manuales_receta_se_guardan_por_empresa_y_permanecen_en_historial(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX-MAN",
            nombre="Paciente Manual",
            identidad="0801199900399",
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("clinica_crear_manual_receta", args=[self.empresa.slug]),
                {
                    "titulo": "Cuidados posteriores",
                    "descripcion": "Indicaciones para recuperación.",
                    "activo": "on",
                    "archivo": SimpleUploadedFile(
                        "cuidados.pdf",
                        b"%PDF-1.4\nmanual de prueba\n%%EOF",
                        content_type="application/pdf",
                    ),
                },
            )
            self.assertRedirects(response, reverse("clinica_manuales_recetas", args=[self.empresa.slug]))
            manual = ManualReceta.objects.get(empresa=self.empresa)

            response = self.client.post(
                reverse("clinica_crear_receta_paciente", args=[self.empresa.slug, paciente.id]),
                {
                    "fecha": "2026-09-13",
                    "diagnostico": "Control",
                    "indicaciones": "Continuar cuidados.",
                    "manuales": [str(manual.id)],
                },
            )
            receta = RecetaMedica.objects.get(paciente=paciente)
            self.assertRedirects(response, reverse("clinica_receta_imprimir", args=[self.empresa.slug, paciente.id, receta.id]))
            self.assertEqual(list(receta.manuales.values_list("id", flat=True)), [manual.id])
            with patch("clinica.views._generar_receta_pdf_bytes", return_value=b"%PDF-1.4 receta"):
                pdf_response = self.client.get(
                    reverse("clinica_receta_pdf", args=[self.empresa.slug, paciente.id, receta.id])
                )
            self.assertEqual(pdf_response.status_code, 200)
            self.assertEqual(pdf_response["Content-Type"], "application/pdf")
            self.assertTrue(pdf_response.content.startswith(b"%PDF"))

            manual.activo = False
            manual.save(update_fields=["activo"])
            historial = self.client.get(reverse("clinica_recetas_paciente", args=[self.empresa.slug, paciente.id]))
            self.assertContains(historial, "Manuales asociados")
            self.assertContains(historial, "Cuidados posteriores")
            descarga = self.client.get(reverse("clinica_archivo_manual_receta", args=[self.empresa.slug, manual.id]))
            self.assertEqual(descarga.status_code, 200)
            descarga.close()

    def test_manuales_receta_restringe_administracion_y_seleccion_a_la_empresa(self):
        rol = RolSistema.objects.create(
            nombre="Clínica sin configuración",
            codigo="clinica-sin-config-manuales",
            activo=True,
            puede_clinica=True,
            puede_pacientes=True,
        )
        usuario = get_user_model().objects.create_user(
            username="recetador-sin-config",
            password="pass",
            empresa=self.empresa,
            rol_sistema=rol,
        )
        self.client.force_login(usuario)
        response = self.client.get(reverse("clinica_manuales_recetas", args=[self.empresa.slug]))
        self.assertEqual(response.status_code, 403)

        otra_empresa = Empresa.objects.create(
            nombre="Otra clínica",
            slug="otra_clinica_manuales",
            rtn="0801199900799",
            tipo_solucion="clinica",
        )
        manual_ajeno = ManualReceta.objects.create(
            empresa=otra_empresa,
            titulo="Manual ajeno",
            archivo="clinica/manuales_recetas/empresa-ajena/ajeno.pdf",
        )
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX-AJENO",
            nombre="Paciente Empresa",
            identidad="0801199900699",
        )
        response = self.client.post(
            reverse("clinica_crear_receta_paciente", args=[self.empresa.slug, paciente.id]),
            {
                "fecha": "2026-09-13",
                "indicaciones": "Indicaciones",
                "manuales": [str(manual_ajeno.id)],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecetaMedica.objects.filter(paciente=paciente).exists())
        self.assertIn("manuales", response.context["form"].errors)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    @patch("clinica.views._generar_receta_pdf_bytes", return_value=b"%PDF-1.4 receta")
    def test_envio_receta_correo_incluye_pdf_y_manuales(self, _pdf_mock):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX-MAIL",
            nombre="Paciente Correo",
            identidad="0801199900499",
            correo="paciente@example.com",
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            manual = ManualReceta.objects.create(
                empresa=self.empresa,
                titulo="Manual correo",
                archivo=SimpleUploadedFile("manual-correo.pdf", b"%PDF-1.4 manual", content_type="application/pdf"),
                creado_por=self.user,
            )
            receta = RecetaMedica.objects.create(
                empresa=self.empresa,
                paciente=paciente,
                indicaciones="Indicaciones",
                creada_por=self.user,
            )
            receta.manuales.add(manual)
            response = self.client.post(
                reverse("clinica_enviar_receta_correo", args=[self.empresa.slug, paciente.id, receta.id])
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(len(mail.outbox[0].attachments), 2)
            self.assertEqual(mail.outbox[0].to, ["paciente@example.com"])

    @patch("clinica.views.enviar_documento_whatsapp")
    @patch("clinica.views.subir_documento_whatsapp", side_effect=["media-receta", "media-manual"])
    @patch("clinica.views._generar_receta_pdf_bytes", return_value=b"%PDF-1.4 receta")
    def test_envio_receta_whatsapp_incluye_pdf_y_manuales(self, _pdf_mock, subir_mock, enviar_mock):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-RX-WA",
            nombre="Paciente WhatsApp",
            identidad="0801199900599",
            whatsapp="99998888",
        )
        ConfiguracionCRM.objects.create(empresa=self.empresa, whatsapp_activo=True)
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            manual = ManualReceta.objects.create(
                empresa=self.empresa,
                titulo="Manual WhatsApp",
                archivo=SimpleUploadedFile("manual-whatsapp.pdf", b"%PDF-1.4 manual", content_type="application/pdf"),
                creado_por=self.user,
            )
            receta = RecetaMedica.objects.create(
                empresa=self.empresa,
                paciente=paciente,
                indicaciones="Indicaciones",
                creada_por=self.user,
            )
            receta.manuales.add(manual)
            response = self.client.post(
                reverse("clinica_enviar_receta_whatsapp", args=[self.empresa.slug, paciente.id, receta.id])
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(subir_mock.call_count, 2)
            self.assertEqual(enviar_mock.call_count, 2)

    def test_recetas_avanzadas_se_configuran_por_tipo_solucion_clinica(self):
        modulo = Modulo.objects.get(codigo="clinica_medica")
        empresas = [self.empresa]
        for slug, nombre, rtn in [
            ("serviciosmedicos", "Servicios Médicos", "0801199900301"),
            ("luque_aestetic", "Luque Aesthetic", "0801199900302"),
            ("medical_spa", "Medical Spa", "0801199900304"),
            ("clinica_futura", "Clínica Futura", "0801199900305"),
        ]:
            empresa = Empresa.objects.create(nombre=nombre, slug=slug, rtn=rtn, tipo_solucion="clinica")
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            empresas.append(empresa)
        self.user.empresas_acceso.add(*empresas[1:])

        for indice, empresa in enumerate(empresas, start=1):
            paciente = Paciente.objects.create(
                empresa=empresa,
                expediente_codigo=f"RX-EMP-{indice}",
                nombre=f"Paciente {empresa.nombre}",
                identidad=f"08011999002{indice:02d}",
            )
            response = self.client.get(reverse("clinica_crear_receta_paciente", args=[empresa.slug, paciente.id]))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Buscar por nombre o código")
            self.assertContains(response, "Administrar plantillas")

        empresa_fuera = Empresa.objects.create(
            nombre="Empresa sin recetas avanzadas",
            slug="empresa_general",
            rtn="0801199900303",
        )
        EmpresaModulo.objects.create(empresa=empresa_fuera, modulo=modulo, activo=True)
        self.user.empresas_acceso.add(empresa_fuera)
        paciente_fuera = Paciente.objects.create(
            empresa=empresa_fuera,
            expediente_codigo="RX-GENERAL",
            nombre="Paciente General",
            identidad="0801199900299",
        )
        response = self.client.get(
            reverse("clinica_crear_receta_paciente", args=[empresa_fuera.slug, paciente_fuera.id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Buscar por nombre o código")
        response = self.client.get(reverse("clinica_plantillas_recetas", args=[empresa_fuera.slug]))
        self.assertEqual(response.status_code, 404)

    def test_paciente_permite_documentos_clinicos_e_incapacidad_imprimible(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-DOC",
            nombre="Paciente Documentos",
            identidad="0801199900101",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            nombre="Dra. Demo",
            especialidad="Medicina",
            activo=True,
        )
        archivo = SimpleUploadedFile("resultado.pdf", b"%PDF-1.4 test", content_type="application/pdf")

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("clinica_subir_documento_categoria_paciente", args=[self.empresa.slug, paciente.id, "laboratorio"]),
                {
                    "titulo": "Quimica sanguinea",
                    "fecha_documento": "2026-07-12",
                    "entidad": "Lab Demo",
                    "descripcion": "Resultado externo",
                    "archivo": archivo,
                },
            )
            self.assertEqual(response.status_code, 302)
            self.assertTrue(
                DocumentoClinicoPaciente.objects.filter(
                    paciente=paciente,
                    categoria="laboratorio",
                    titulo="Quimica sanguinea",
                ).exists()
            )
            response = self.client.get(
                reverse("clinica_documentos_categoria_paciente", args=[self.empresa.slug, paciente.id, "laboratorio"])
            )
            self.assertContains(response, "Trabajos de laboratorio")
            self.assertContains(response, "Quimica sanguinea")

        response = self.client.post(
            reverse("clinica_subir_documento_categoria_paciente", args=[self.empresa.slug, paciente.id, "incapacidad"]),
            {
                "titulo": "Incapacidad medica",
                "fecha_documento": "2026-07-12",
                "fecha_inicio": "2026-07-12",
                "fecha_fin": "2026-07-14",
                "profesional": profesional.id,
                "descripcion": "Reposo medico por procedimiento ambulatorio.",
            },
        )
        self.assertEqual(response.status_code, 302)
        incapacidad = DocumentoClinicoPaciente.objects.get(paciente=paciente, categoria="incapacidad")
        self.assertEqual(incapacidad.dias, 3)
        response = self.client.get(
            reverse("clinica_incapacidad_imprimir", args=[self.empresa.slug, paciente.id, incapacidad.id])
        )
        self.assertContains(response, "Certificado de incapacidad")
        self.assertContains(response, "Reposo medico")

    def test_paciente_evolucion_muestra_fotos_y_videos_separados(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-EVO",
            nombre="Paciente Evolucion",
            identidad="0801199900002",
        )
        image_buffer = BytesIO()
        Image.new("RGB", (32, 32), color=(24, 130, 160)).save(image_buffer, format="JPEG")
        foto = SimpleUploadedFile("control.jpg", image_buffer.getvalue(), content_type="image/jpeg")
        video = SimpleUploadedFile("control.mp4", b"video-test", content_type="video/mp4")

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("clinica_registrar_foto_evolucion", args=[self.empresa.slug, paciente.id]),
                {
                    "tipo": "control",
                    "titulo": "Foto control inicial",
                    "descripcion": "Comparacion frontal",
                    "fecha": "2026-07-10T09:00",
                    "imagen": foto,
                },
            )
            self.assertRedirects(
                response,
                reverse("clinica_evolucion_paciente", args=[self.empresa.slug, paciente.id]),
            )

            response = self.client.post(
                reverse("clinica_registrar_foto_evolucion", args=[self.empresa.slug, paciente.id]),
                {
                    "tipo": "evolucion",
                    "titulo": "Video movilidad facial",
                    "descripcion": "Revision con movimiento",
                    "fecha": "2026-07-10T10:00",
                    "video": video,
                },
            )
            self.assertRedirects(
                response,
                reverse("clinica_evolucion_paciente", args=[self.empresa.slug, paciente.id]),
            )

            detalle = self.client.get(reverse("clinica_evolucion_paciente", args=[self.empresa.slug, paciente.id]))
            self.assertEqual(detalle.status_code, 200)
            self.assertContains(detalle, "Galeria fotografica")
            self.assertContains(detalle, "Registro audiovisual")
            self.assertContains(detalle, "Foto control inicial")
            self.assertContains(detalle, "Video movilidad facial")
            self.assertContains(detalle, "evoModal")

    def test_no_permite_identidad_con_guiones_o_espacios(self):
        response = self.client.post(
            reverse("clinica_crear_paciente", args=[self.empresa.slug]),
            self._datos_formulario_general(identidad="0801-1994-13996", nombres="Luis", apellidos="Lopez"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Utilice solamente numeros")
        self.assertFalse(Paciente.objects.filter(empresa=self.empresa, identidad="0801-1994-13996").exists())

    def test_lista_pacientes_prioriza_cumpleaneros_del_mes(self):
        hoy = timezone.localdate()
        paciente_normal = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0100",
            primer_nombre="Carlos",
            primer_apellido="Zuniga",
            nombre="Carlos Zuniga",
            identidad="0801199000001",
            fecha_nacimiento=hoy.replace(month=1 if hoy.month != 1 else 2, day=10),
        )
        cumpleanero = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0101",
            primer_nombre="Beatriz",
            primer_apellido="Aguilar",
            nombre="Beatriz Aguilar",
            identidad="0801199000002",
            fecha_nacimiento=hoy.replace(day=1),
            correo="beatriz@example.com",
            whatsapp="99990000",
        )

        response = self.client.get(reverse("clinica_pacientes", args=[self.empresa.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cumpleaños del mes")
        self.assertContains(response, "Cumple")
        nombres = list(response.context["pacientes"])
        self.assertEqual(nombres[0], cumpleanero)
        self.assertIn(paciente_normal, nombres)

    def test_lista_pacientes_hospital_mia_usa_vista_premium_con_acciones_rapidas(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-0550",
            primer_nombre="Sofia",
            primer_apellido="Reyes",
            nombre="Sofia Reyes",
            identidad="0801199600550",
            telefono="99990011",
            prefijo_telefono="504",
        )

        response = self.client.get(reverse("clinica_pacientes", args=[self.empresa.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["vista_premium_pacientes"])
        self.assertContains(response, "patients-web-premium")
        self.assertContains(response, "tel:+50499990011")
        self.assertContains(response, "https://wa.me/50499990011")
        self.assertContains(
            response,
            reverse("clinica_historial_clinico_consolidado", args=[self.empresa.slug, paciente.id]),
        )
        self.assertContains(response, "Historia clínica")

    def test_directorio_premium_se_comparte_con_las_cuatro_empresas_clinicas(self):
        modulo = Modulo.objects.get(codigo="clinica_medica")
        empresas = [self.empresa]
        for indice, (slug, nombre) in enumerate(
            [
                ("medical_spa", "Mia Medical Spa"),
                ("luque_aestetic", "Luque Aestetic"),
                ("serviciosmedicos", "Servicios Médicos"),
            ],
            start=1,
        ):
            empresa = Empresa.objects.create(
                nombre=nombre,
                slug=slug,
                rtn=f"08011999000{indice}",
                tipo_solucion="clinica",
            )
            EmpresaModulo.objects.create(empresa=empresa, modulo=modulo, activo=True)
            self.user.empresas_acceso.add(empresa)
            empresas.append(empresa)

        for empresa in empresas:
            with self.subTest(empresa=empresa.slug):
                response = self.client.get(reverse("clinica_pacientes", args=[empresa.slug]))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["vista_premium_pacientes"])
                self.assertContains(response, "patients-web-premium")
                self.assertContains(response, f"Directorio clínico · {empresa.nombre}")

    def test_sugerencias_pacientes_busca_por_documento(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0200",
            primer_nombre="Maria",
            primer_apellido="Reyes",
            nombre="Maria Reyes",
            identidad="0801199413996",
            whatsapp="99991111",
        )

        response = self.client.get(
            reverse("clinica_pacientes_sugerencias", args=[self.empresa.slug]),
            {"q": "08011994"},
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["results"][0]["id"], paciente.id)
        self.assertEqual(data["results"][0]["documento"], "0801199413996")

        response = self.client.get(
            reverse("clinica_pacientes_sugerencias", args=[self.empresa.slug]),
            {"q": "0"},
        )
        self.assertEqual(response.json()["results"], [])

    def test_historias_especialidad_permite_crear_y_editar_en_hospital_mia(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0300",
            primer_nombre="Andrea",
            primer_apellido="Lopez",
            nombre="Andrea Lopez",
            identidad="0801199500001",
            sexo="femenino",
        )

        selector = self.client.get(
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id])
        )
        self.assertEqual(selector.status_code, 200)
        for nombre in ["Capilar", "Cirugia plastica y reconstructiva", "Medicina Estética", "Enfermeria", "Terapias", "Camara hiperbarica"]:
            self.assertContains(selector, nombre)

        crear_url = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente.id, "capilar"],
        )
        response = self.client.post(
            crear_url,
            {
                "fecha_atencion": "2026-06-17T10:30",
                "alopecia_grado": "I",
                "motivo_consulta": "Caida de cabello",
                "antecedentes": "Sin antecedentes relevantes",
                "historia_enfermedad_actual": "Paciente refiere caida progresiva desde hace seis meses.",
                "signos_vitales": "PA 120/80",
                "examen_fisico": "Disminucion de densidad en region frontal.",
                "evaluacion_clinica": "Evaluacion capilar inicial",
                "diagnostico": "Alopecia en estudio",
                "analisis_clinico": "Probable alopecia androgenetica inicial.",
                "procedimiento": "Tricoscopia",
                "conducta": "Solicitar laboratorios y documentar fotografias.",
                "plan_tratamiento": "Paciente refiere caida progresiva desde hace seis meses.\nDisminucion de densidad en region frontal.\nProbable alopecia androgenetica inicial.\nSolicitar laboratorios y documentar fotografias.\nControl en 30 dias.\nPaciente ansiosa por evolucion del cuadro.",
                "indicaciones": "Aplicar tratamiento indicado",
                "observaciones": "Sin complicaciones",
                "notas_privadas_doctor": "Paciente ansiosa por evolucion del cuadro.",
                "estado": "borrador",
            },
        )
        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente)
        self.assertEqual(historia.tipo, "capilar")
        self.assertEqual(historia.creado_por, self.user)
        self.assertIn("caida progresiva", historia.plan_tratamiento)
        self.assertIn("region frontal", historia.plan_tratamiento)
        self.assertIn("alopecia androgenetica", historia.plan_tratamiento)
        self.assertIn("laboratorios", historia.plan_tratamiento)
        self.assertIn("ansiosa", historia.plan_tratamiento)

        editar_url = reverse(
            "clinica_editar_historia_especialidad",
            args=[self.empresa.slug, paciente.id, historia.id],
        )
        response = self.client.post(
            editar_url,
            {
                "fecha_atencion": "2026-06-17T10:30",
                "alopecia_grado": "I",
                "motivo_consulta": "Caida de cabello actualizada",
                "antecedentes": historia.antecedentes,
                "historia_enfermedad_actual": historia.historia_enfermedad_actual,
                "signos_vitales": historia.signos_vitales,
                "examen_fisico": historia.examen_fisico,
                "evaluacion_clinica": historia.evaluacion_clinica,
                "diagnostico": historia.diagnostico,
                "analisis_clinico": historia.analisis_clinico,
                "procedimiento": historia.procedimiento,
                "conducta": historia.conducta,
                "plan_tratamiento": "Caida de cabello actualizada\nControl en 30 dias",
                "indicaciones": historia.indicaciones,
                "observaciones": historia.observaciones,
                "notas_privadas_doctor": historia.notas_privadas_doctor,
                "estado": "finalizada",
            },
        )
        self.assertEqual(response.status_code, 302)
        historia.refresh_from_db()
        self.assertEqual(historia.estado, "finalizada")
        self.assertIn("Caida de cabello actualizada", historia.plan_tratamiento)
        self.assertEqual(historia.actualizado_por, self.user)

    def test_formulario_capilar_oculta_preguntas_retiradas_y_conserva_historial(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CAP-LEGACY",
            primer_nombre="Carla",
            primer_apellido="Mendez",
            nombre="Carla Mendez",
            identidad="0801199500888",
        )
        respuestas_retiradas = {
            "capilar_inicio": "1_3_anos",
            "capilar_estado_actual": "empeorando",
            "capilar_sintomas": ["picazon", "caspa"],
            "capilar_habitos": ["alcohol_ocasional"],
            "capilar_mujeres": ["cambios_hormonales"],
            "capilar_estres": ["estres_6_meses"],
            "capilar_expectativas": ["recuperar_densidad"],
        }
        historia = HistoriaClinicaEspecialidad.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="capilar",
            fecha_atencion=timezone.now(),
            plan_tratamiento="Plan capilar anterior",
            datos_especialidad={
                **respuestas_retiradas,
                "capilar_motivo": ["caida_excesiva", "entradas"],
            },
            estado="borrador",
            creado_por=self.user,
            actualizado_por=self.user,
        )
        editar_url = reverse(
            "clinica_editar_historia_especialidad",
            args=[self.empresa.slug, paciente.id, historia.id],
        )

        response = self.client.get(editar_url)

        self.assertEqual(response.status_code, 200)
        for opcion_visible in [
            "Caida excesiva del cabello",
            "Adelgazamiento del cabello",
            "Perdida de densidad",
            "Perdida de cejas",
            "Perdida de barba",
            "Picazon del cuero cabelludo",
            "Exceso de grasa",
        ]:
            self.assertContains(response, opcion_visible)
        for opcion_retirada in [
            "Entradas pronunciadas",
            "Alopecia en coronilla",
            "Alopecia difusa",
            "Alopecia femenina",
            "Alopecia masculina",
            "Caspa",
            "Desea trasplante capilar",
            "Seguimiento de tratamiento capilar",
        ]:
            self.assertNotContains(response, opcion_retirada)
        for campo in respuestas_retiradas:
            self.assertNotContains(response, f'name="{campo}"')
            self.assertNotContains(response, f'name="{campo}_otros"')
        self.assertContains(response, 'name="capilar_tipo_caida"')

        response = self.client.post(
            editar_url,
            {
                "fecha_atencion": "2026-08-31T10:00",
                "paciente_sexo_confirmado": "femenino",
                "alopecia_grado": "I",
                "capilar_motivo": ["cejas"],
                "editar_respuestas_base": "on",
                "version_respuestas_base": response.context["form"]["version_respuestas_base"].value(),
                "plan_tratamiento": "Plan capilar actualizado",
                "estado": "borrador",
            },
        )

        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia.refresh_from_db()
        for campo, valor in respuestas_retiradas.items():
            self.assertEqual(historia.datos_especialidad[campo], valor)
        self.assertEqual(
            historia.datos_especialidad["capilar_motivo"],
            ["cejas", "entradas"],
        )

    def test_formulario_capilar_guarda_clasificaciones_alopecia_sin_sobrescribir(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CAP-ALOPECIA",
            primer_nombre="Mario",
            primer_apellido="Pineda",
            nombre="Mario Pineda",
            identidad="0801198500889",
            sexo="masculino",
        )
        profesional = ProfesionalSalud.objects.create(
            empresa=self.empresa,
            usuario=self.user,
            nombre="Dra. Candy Luque",
            especialidad="Capilar",
        )
        crear_url = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente.id, "capilar"],
        )

        response = self.client.get(crear_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Clasificación de Alopecia")
        self.assertContains(response, "Hamilton-Norwood")
        self.assertContains(response, "III Vertex")
        self.assertContains(
            response,
            "/static/clinica/alopecia-hamilton-norwood-i.png",
        )
        self.assertContains(response, "/static/clinica/alopecia-ludwig-iii.png")
        self.assertContains(response, "> Marcar</span>", count=11)
        self.assertContains(response, "Hallazgos tricológicos")
        self.assertContains(response, "Área donante disminuida")
        self.assertContains(response, "Efluvio telógeno")
        contenido = response.content.decode()
        self.assertLess(
            contenido.index('id="baseline-label-capilar_hallazgos_tricologicos"'),
            contenido.index('<label for="id_historia_enfermedad_actual">'),
        )
        self.assertLess(
            contenido.index('<label for="id_historia_enfermedad_actual">'),
            contenido.index("<h3>Clasificación de Alopecia: Hamilton-Norwood / Ludwig</h3>"),
        )
        self.assertLess(
            contenido.index("<h3>Clasificación de Alopecia: Hamilton-Norwood / Ludwig</h3>"),
            contenido.index('<label for="id_plan_tratamiento">'),
        )
        self.assertContains(response, 'data-scale="ludwig" hidden')
        self.assertEqual(
            len(list(response.context["form"].fields["alopecia_grado"].choices)),
            8,
        )

        response = self.client.post(
            crear_url,
            {
                "fecha_atencion": "2026-09-08T09:15",
                "capilar_hallazgos_tricologicos": ["caida_activa", "disminucion_densidad"],
                "capilar_distribucion_tricologica": ["frontal", "frontotemporal"],
                "capilar_patron_clinico": ["androgenetico"],
                "alopecia_escala": "hamilton_norwood",
                "alopecia_grado": "III_VERTEX",
                "plan_tratamiento": "Evaluación capilar inicial.",
                "estado": "borrador",
            },
        )
        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        primera = ClasificacionAlopecia.objects.get(paciente=paciente)
        self.assertEqual(primera.escala, "hamilton_norwood")
        self.assertEqual(primera.grado, "III_VERTEX")
        self.assertEqual(primera.profesional, profesional)
        self.assertEqual(primera.creado_por, self.user)
        self.assertEqual(primera.empresa, self.empresa)
        self.assertEqual(primera.historia.tipo, "capilar")
        self.assertEqual(
            primera.historia.datos_especialidad["capilar_hallazgos_tricologicos"],
            ["caida_activa", "disminucion_densidad"],
        )
        self.assertEqual(
            primera.historia.datos_especialidad["capilar_patron_clinico"],
            ["androgenetico"],
        )

        response = self.client.post(
            crear_url,
            {
                "fecha_atencion": "2026-09-10T11:30",
                "alopecia_escala": "hamilton_norwood",
                "alopecia_grado": "IV",
                "plan_tratamiento": "Control de evolución capilar.",
                "estado": "borrador",
            },
        )
        self.assertEqual(response.status_code, 302)
        clasificaciones = list(ClasificacionAlopecia.objects.filter(paciente=paciente))
        self.assertEqual(len(clasificaciones), 2)
        self.assertEqual(clasificaciones[0].grado, "IV")
        self.assertEqual(clasificaciones[1].grado, "III_VERTEX")

        historial = self.client.get(crear_url)
        self.assertContains(historial, "Historial de clasificación")
        self.assertContains(historial, "08/09/2026 09:15")
        self.assertContains(historial, "10/09/2026 11:30")
        self.assertContains(historial, "Dra. Candy Luque")

    def test_formulario_capilar_prioriza_ludwig_y_exige_confirmar_sexo_historico(self):
        paciente_mujer = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CAP-LUDWIG",
            nombre="Paciente Ludwig",
            identidad="0801198500890",
            sexo="femenino",
        )
        url_mujer = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente_mujer.id, "capilar"],
        )
        response = self.client.get(url_mujer)
        self.assertContains(response, "Escala sugerida por sexo registrado")
        self.assertContains(response, 'value="ludwig"')
        self.assertContains(response, 'data-scale="hamilton_norwood" hidden')
        self.assertNotContains(response, 'class="alopecia-scale-options"')

        paciente_sin_sexo = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-CAP-MANUAL",
            nombre="Paciente Escala Manual",
            identidad="0801198500891",
            sexo="no_indicado",
        )
        url_manual = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente_sin_sexo.id, "capilar"],
        )
        response = self.client.get(url_manual)
        self.assertEqual(
            len(list(response.context["form"].fields["alopecia_escala"].choices)),
            2,
        )
        self.assertContains(response, "Especifique el sexo del paciente")
        self.assertContains(response, 'data-scale="hamilton_norwood" hidden')
        self.assertContains(response, 'data-scale="ludwig" hidden')

        otro_sin_detalle = self.client.post(
            url_manual,
            {
                "fecha_atencion": "2026-09-10T11:45",
                "paciente_sexo_confirmado": "femenino",
                "capilar_patron_clinico": ["otro"],
                "alopecia_escala": "ludwig",
                "alopecia_grado": "II",
                "plan_tratamiento": "Validación de patrón clínico.",
                "estado": "borrador",
            },
        )
        self.assertEqual(otro_sin_detalle.status_code, 200)
        self.assertContains(otro_sin_detalle, "Especifique el otro patrón clínico")
        self.assertFalse(ClasificacionAlopecia.objects.filter(paciente=paciente_sin_sexo).exists())

        invalido = self.client.post(
            url_manual,
            {
                "fecha_atencion": "2026-09-10T12:00",
                "paciente_sexo_confirmado": "femenino",
                "alopecia_escala": "ludwig",
                "alopecia_grado": "VII",
                "plan_tratamiento": "Prueba de validación.",
                "estado": "borrador",
            },
        )
        self.assertEqual(invalido.status_code, 200)
        self.assertContains(invalido, "El grado no corresponde a la escala seleccionada")
        self.assertFalse(ClasificacionAlopecia.objects.filter(paciente=paciente_sin_sexo).exists())

    def test_historia_camara_muestra_cuadro_longitudinal_de_22_sesiones(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-HBO-001",
            primer_nombre="Sofia",
            primer_apellido="Mendez",
            nombre="Sofia Mendez",
            identidad="0801199500911",
        )
        programa = ProgramaCamaraHiperbarica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            cirugia="Cirugía reconstructiva",
            programa="20x45",
            indicacion="Control postoperatorio",
            creado_por=self.user,
        )
        SesionCamaraHiperbarica.objects.create(
            programa=programa,
            empresa=self.empresa,
            paciente=paciente,
            numero_sesion=1,
            estado_general_estable="si",
            sin_fiebre="si",
            apto_para_sesion="si",
            presion_arterial_antes="120/80",
            tolerancia="buena",
            nota_enfermeria="Sesión tolerada sin complicaciones.",
            firma_enfermeria="Lic. Enfermería",
            estado="finalizada",
            creado_por=self.user,
        )

        response = self.client.get(
            reverse(
                "clinica_crear_historia_especialidad",
                args=[self.empresa.slug, paciente.id, "camara_hiperbarica"],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "clinica/historia_camara_hiperbarica.html")
        self.assertContains(response, "Programa longitudinal de 22 sesiones")
        self.assertContains(response, "Checklist antes de la sesión")
        self.assertContains(response, "Sesión tolerada sin complicaciones")
        self.assertContains(response, "Cirugía reconstructiva")
        self.assertEqual(len(response.context["tablero_sesiones_camara"]), 22)
        self.assertEqual(response.context["sesiones_finalizadas"], 1)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.filter(paciente=paciente).exists())

    def test_historia_terapias_postquirurgicas_muestra_cuadro_de_30_sesiones_por_fase(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-TPQ-001",
            primer_nombre="Andrea",
            primer_apellido="Reyes",
            nombre="Andrea Reyes",
            identidad="0801199500999",
        )
        programa = ProgramaTerapiaPostQuirurgica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            cirugia="Liposucción",
            fecha_cirugia=datetime(2026, 8, 20).date(),
            creado_por=self.user,
        )
        SesionTerapiaPostQuirurgica.objects.create(
            programa=programa,
            empresa=self.empresa,
            paciente=paciente,
            fase=1,
            numero_sesion=1,
            hora_inicio=datetime.strptime("09:00", "%H:%M").time(),
            hora_finalizacion=datetime.strptime("10:00", "%H:%M").time(),
            presion_arterial="118/76",
            frecuencia_cardiaca="74",
            frecuencia_respiratoria="18",
            saturacion_oxigeno="99",
            temperatura="36.4",
            escala_dolor=2,
            estado_paciente=["bueno", "edema"],
            equipos_utilizados=["usg", "presoterapia"],
            minutos_area="30 minutos en abdomen",
            cuidados_realizados=["drenaje_linfatico"],
            nota_enfermeria="Evolución postoperatoria satisfactoria.",
            enfermera_nombre="Lic. Enfermería",
            firma_enfermeria="Lic. Enfermería",
            estado="finalizada",
            creado_por=self.user,
        )

        response = self.client.get(
            reverse(
                "clinica_crear_historia_especialidad",
                args=[self.empresa.slug, paciente.id, "terapias_postquirurgicas"],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "clinica/historia_terapias_postquirurgicas.html")
        self.assertContains(response, "Registro de Terapias Postoperatorias")
        self.assertContains(response, "30 sesiones iniciales")
        self.assertContains(response, "Fase 1")
        self.assertContains(response, self.user.username)
        self.assertContains(response, "Evolución postoperatoria satisfactoria")
        self.assertContains(response, "Liposucción")
        self.assertEqual(len(response.context["tablero_sesiones_terapia"]), 30)
        self.assertEqual(response.context["sesiones_finalizadas"], 1)

    def test_registra_terapia_directamente_desde_historial_sin_cita_y_para_dos_sesiones(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-TPQ-DIRECTA",
            nombre="Paciente Sin Cita",
        )
        url = reverse(
            "clinica_registrar_control_especial",
            args=[self.empresa.slug, paciente.id, "terapias_postquirurgicas"],
        )

        formulario_directo = self.client.get(url, {"sesion": 4})
        self.assertEqual(formulario_directo.status_code, 200)
        self.assertTemplateUsed(formulario_directo, "crm/terapias_postquirurgicas.html")
        self.assertContains(formulario_directo, "Signos vitales")
        self.assertContains(formulario_directo, "Protocolo / máquinas")
        self.assertContains(formulario_directo, "Terapia manual / cuidados")
        self.assertContains(formulario_directo, "data-tpq-form", html=False)

        response = self.client.post(
            url,
            {
                "fase": "2",
                "cirugia": "Liposucción",
                "fecha_cirugia": "2026-08-20",
                "numero_sesion": "4",
                "numero_sesion_adicional": "5",
                "nota_enfermeria": "Ingreso directo a terapia.",
                "accion": "borrador",
            },
        )

        self.assertEqual(response.status_code, 302)
        sesion = SesionTerapiaPostQuirurgica.objects.get(paciente=paciente)
        self.assertIsNone(sesion.cita_id)
        self.assertEqual(sesion.fase, 2)
        self.assertEqual((sesion.numero_sesion, sesion.numero_sesion_adicional), (4, 5))
        historia = self.client.get(
            reverse(
                "clinica_crear_historia_especialidad",
                args=[self.empresa.slug, paciente.id, "terapias_postquirurgicas"],
            ),
            {"fase": 2},
        )
        self.assertEqual(historia.context["tablero_sesiones_terapia"][3]["registro"], sesion)
        self.assertEqual(historia.context["tablero_sesiones_terapia"][4]["registro"], sesion)
        self.assertContains(historia, "Registrar sesión sin cita")

    def test_terapia_postquirurgica_agrega_sesion_31_sin_alterar_registros(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-TPQ-031",
            nombre="Paciente Sesión Extendida",
        )
        programa = ProgramaTerapiaPostQuirurgica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            cirugia="Abdominoplastia",
            creado_por=self.user,
        )
        sesion_existente = SesionTerapiaPostQuirurgica.objects.create(
            programa=programa,
            empresa=self.empresa,
            paciente=paciente,
            fase=1,
            numero_sesion=1,
            nota_enfermeria="Registro que debe conservarse.",
            creado_por=self.user,
        )
        url = reverse(
            "clinica_agregar_sesion_terapia_postquirurgica",
            args=[self.empresa.slug, paciente.id],
        )

        response = self.client.post(url, {"programa_id": programa.id, "fase": 1})

        self.assertEqual(response.status_code, 302)
        programa.refresh_from_db()
        sesion_existente.refresh_from_db()
        self.assertEqual(programa.sesiones_habilitadas, 31)
        self.assertEqual(sesion_existente.nota_enfermeria, "Registro que debe conservarse.")
        historia = self.client.get(
            reverse(
                "clinica_crear_historia_especialidad",
                args=[self.empresa.slug, paciente.id, "terapias_postquirurgicas"],
            ),
            {"programa": programa.id, "fase": 1},
        )
        self.assertEqual(len(historia.context["tablero_sesiones_terapia"]), 31)
        self.assertEqual(historia.context["tablero_sesiones_terapia"][30]["numero"], 31)

    def test_camara_directa_reutiliza_el_mismo_formulario_de_agenda(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="MIA-HBO-DIRECTA",
            nombre="Paciente Cámara Directa",
        )
        url = reverse(
            "clinica_registrar_control_especial",
            args=[self.empresa.slug, paciente.id, "camara_hiperbarica"],
        )

        response = self.client.get(url, {"sesion": 8})

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "crm/camara_hiperbarica.html")
        self.assertContains(response, "Checklist antes de la sesión")
        self.assertContains(response, "Parámetros de la sesión y evolución")
        self.assertContains(response, "Nota de enfermería")
        self.assertContains(response, "data-hbo-form", html=False)
        self.assertContains(response, 'value="8"', html=False)

    def test_medicina_estetica_guarda_formulario_estructurado(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0301",
            primer_nombre="Diana",
            primer_apellido="Reyes",
            nombre="Diana Reyes",
            identidad="0801199600101",
        )
        crear_url = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente.id, "medicina_estetica"],
        )
        response = self.client.post(
            crear_url,
            {
                "fecha_atencion": "2026-06-17T11:30",
                "motivo_consulta": "Desea mejorar textura facial",
                "antecedentes": "Sin antecedentes",
                "signos_vitales": "",
                "evaluacion_clinica": "",
                "diagnostico": "",
                "procedimiento": "Valoracion inicial",
                "plan_tratamiento": "Plan facial personalizado",
                "indicaciones": "",
                "observaciones": "",
                "estado": "borrador",
                "estetica_motivo": ["arrugas", "manchas_faciales"],
                "estetica_motivo_otros": "Poros dilatados",
                "estetica_plan_recomendado": ["toxina", "hydrafacial"],
            },
        )

        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente)
        self.assertEqual(historia.tipo, "medicina_estetica")
        self.assertEqual(historia.datos_especialidad["estetica_motivo"], ["arrugas", "manchas_faciales"])
        self.assertEqual(historia.datos_especialidad["estetica_motivo_otros"], "Poros dilatados")
        self.assertEqual(historia.datos_especialidad["estetica_plan_recomendado"], ["toxina", "hydrafacial"])

        respuestas_retiradas = {
            "estetica_objetivo_principal": ["verse_mas_joven", "calidad_piel"],
            "estetica_objetivo_principal_otros": "Mantener un resultado natural",
            "estetica_tiempo": "1_3_anos",
            "estetica_ultimo_tratamiento": "3_6_meses",
            "estetica_cirugias": ["rinoplastia"],
            "estetica_satisfaccion": "4",
            "estetica_areas_cuerpo": ["brazos", "flancos"],
            "estetica_medicamentos_adelgazar": ["ozempic"],
            "estetica_bariatrica": "manga",
            "estetica_ejercicio": "3_4",
        }
        historia.datos_especialidad.update(respuestas_retiradas)
        historia.save(update_fields=["datos_especialidad"])
        editar_url = reverse(
            "clinica_editar_historia_especialidad",
            args=[self.empresa.slug, paciente.id, historia.id],
        )
        response = self.client.get(editar_url)
        self.assertContains(response, "Motivo de consulta (puede marcar más de una opción)")
        self.assertContains(response, "Hiperhidrosis (sudoración excesiva)")
        self.assertContains(response, "Rejuvenecimiento íntimo femenino")
        for pregunta_retirada in [
            "Objetivo principal del paciente",
            "¿Cuanto tiempo tiene esta preocupacion?",
            "¿Cuando fue su ultimo tratamiento?",
            "Antecedentes quirurgicos esteticos",
            "Satisfaccion personal - apariencia facial",
            "Evaluacion corporal - Areas que desea mejorar",
            "Medicamentos para adelgazar",
            "Cirugia bariatrica",
            "Actividad fisica",
        ]:
            self.assertNotContains(response, pregunta_retirada)
        for campo in respuestas_retiradas:
            self.assertNotContains(response, f'name="{campo}"')

        response = self.client.post(
            editar_url,
            {
                "fecha_atencion": "2026-06-17T11:30",
                "estetica_motivo": ["arrugas"],
                "editar_respuestas_base": "on",
                "version_respuestas_base": response.context["form"]["version_respuestas_base"].value(),
                "estetica_plan_recomendado": ["toxina"],
                "plan_tratamiento": "Plan facial actualizado",
                "estado": "borrador",
            },
        )
        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia.refresh_from_db()
        for campo, valor in respuestas_retiradas.items():
            self.assertEqual(historia.datos_especialidad[campo], valor)

    def test_enfermeria_guarda_bitacora_simple(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0302",
            primer_nombre="Luis",
            primer_apellido="Mora",
            nombre="Luis Mora",
            identidad="0801199000102",
        )
        crear_url = reverse(
            "clinica_crear_historia_especialidad",
            args=[self.empresa.slug, paciente.id, "enfermeria"],
        )
        response = self.client.post(
            crear_url,
            {
                "fecha_atencion": "2026-06-17T12:00",
                "observaciones": "Paciente recibe curacion y queda estable.",
                "estado": "finalizada",
            },
        )

        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia = HistoriaClinicaEspecialidad.objects.get(paciente=paciente)
        self.assertEqual(historia.tipo, "enfermeria")
        self.assertEqual(historia.observaciones, "Paciente recibe curacion y queda estable.")

        editar_url = reverse(
            "clinica_editar_historia_especialidad",
            args=[self.empresa.slug, paciente.id, historia.id],
        )
        response = self.client.post(
            editar_url,
            {
                "fecha_atencion": "2026-06-17T12:00",
                "observaciones": "Intento de modificación.",
                "estado": "finalizada",
            },
        )
        self.assertRedirects(
            response,
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id]),
        )
        historia.refresh_from_db()
        self.assertEqual(historia.observaciones, "Paciente recibe curacion y queda estable.")

        response = self.client.get(editar_url)
        self.assertContains(response, "bloqueada permanentemente")
        self.assertNotContains(response, "Guardar historia")

    def test_cada_especialidad_tiene_preconsulta_e_historial_independiente(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0303",
            nombre="Paciente Preconsultas",
            identidad="0801199000103",
        )
        preconsultas_iniciales = paciente.preconsultas.count()
        for tipo in dict(HistoriaClinicaEspecialidad.TIPO_CHOICES):
            response = self.client.post(
                reverse(
                    "clinica_generar_enlace_preconsulta_tipo",
                    args=[self.empresa.slug, paciente.id, tipo],
                )
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["preconsulta"].tipo, tipo)

        self.assertEqual(
            paciente.preconsultas.count(),
            preconsultas_iniciales + len(HistoriaClinicaEspecialidad.TIPO_CHOICES),
        )
        selector = self.client.get(
            reverse("clinica_historias_especialidad", args=[self.empresa.slug, paciente.id])
        )
        for nombre in [
            "Capilar",
            "Cirugia plastica y reconstructiva",
            "Medicina Estética",
            "Enfermeria",
            "Terapias",
            "Camara hiperbarica",
        ]:
            self.assertContains(selector, nombre)
        self.assertContains(
            selector,
            "Escribir en esta área",
            count=2 * len(HistoriaClinicaEspecialidad.TIPO_CHOICES),
        )

    def test_historias_especialidad_no_estan_disponibles_para_otra_empresa(self):
        otra_empresa = Empresa.objects.create(
            nombre="Mia Medical Spa",
            slug="medical_spa",
            rtn="08011999000999",
            tipo_solucion="clinica",
        )
        modulo = Modulo.objects.get(codigo="clinica_medica")
        EmpresaModulo.objects.create(empresa=otra_empresa, modulo=modulo, activo=True)
        paciente = Paciente.objects.create(
            empresa=otra_empresa,
            expediente_codigo="MMS-0001",
            nombre="Paciente Spa",
            identidad="0801199500002",
        )
        otro_usuario = get_user_model().objects.create_user(
            username="clinica_spa",
            password="pass",
            empresa=otra_empresa,
            rol_sistema=self.user.rol_sistema,
        )
        self.client.force_login(otro_usuario)

        response = self.client.get(
            reverse("clinica_historias_especialidad", args=[otra_empresa.slug, paciente.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Medicina Estética")

    def test_formulario_general_masculino_limpia_campos_ginecologicos(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0401",
            primer_nombre="Carlos",
            primer_apellido="Diaz",
            nombre="Carlos Diaz",
            identidad="0801199200002",
            whatsapp="99990003",
        )
        form = PreconsultaClinicaPublicaForm(
            data={
                "nombres": "Carlos",
                "apellidos": "Diaz",
                "primer_nombre": "Carlos",
                "segundo_nombre": "",
                "primer_apellido": "Diaz",
                "segundo_apellido": "",
                "identidad": "0801199200002",
                "fecha_nacimiento": "1992-05-10",
                "sexo": "masculino",
                "estado_civil": "soltero",
                "correo": "carlos@example.com",
                "telefono_codigo_area": "504",
                "telefono": "99990003",
                "lugar_nacimiento": "Tegucigalpa",
                "ocupacion": "Ingeniero",
                "informante": "yo_mismo",
                "contacto_emergencia": "Ana Diaz",
                "telefono_emergencia": "99990004",
                "referido_por": "facebook",
                "motivo_categoria": ["cirugia_mamaria"],
                "motivo_consulta": "Valoracion",
                "procedimientos_interes": ["aumento_mamario", "braquioplastia"],
                "procedimientos_interes_otros": "No aplica",
                "funcion_apetito": "normal",
                "funcion_sueno": "normal",
                "funcion_sed": "normal",
                "funcion_miccion": "normal",
                "funcion_evacuaciones": "normal",
                "diagnostico_medico": "no",
                "alergias_respuesta": "no",
                "medicamentos_respuesta": "no",
                "antecedentes_hospitalarios": ["no"],
                "antecedentes_personales": ["no_aplica"],
                "antecedentes_personales_detalle": "No aplica",
                "alergias_seleccion": ["ninguna"],
                "alergias_otras": "No aplica",
                "alergias": "No aplica",
                "medicamentos_habituales": ["no_aplica"],
                "medicamentos_habituales_detalle": "No aplica",
                "medicamentos_actuales_seleccion": ["ninguno"],
                "medicamentos_actuales_otros": "No aplica",
                "antecedentes_infecciosos": "No aplica",
                "antecedentes_hospitalarios_detalle": "No aplica",
                "quirurgicos_operado": ["no"],
                "quirurgicos_detalle": "No aplica",
                "consumo_riesgo": ["no"],
                "consumo_riesgo_detalle": "",
                "dieta": ["no"],
                "ejercicio": ["si"],
                "antecedentes_familiares": ["no_aplica"],
                "antecedentes_familiares_detalle": "No aplica",
                "riesgo_tromboembolico": ["ninguno"],
                "riesgo_tromboembolico_otros": "No aplica",
                "decision_cirugia": ["usted"],
                "evaluacion_psicologica": ["ninguna"],
                "evaluacion_psicologica_detalle": "No aplica",
                "expectativas_realistas": ["si"],
                "busca_perfeccion": ["no"],
                "multiples_cirugias_insatisfaccion": ["no"],
                "gine_gestas": "2",
                "gine_embarazada": ["si"],
                "gine_lactancia": ["si"],
                "gine_mamografia": ["si"],
                "gine_mamografia_fecha": "2026-01-10",
                "consentimiento_datos": "on",
            },
            paciente=paciente,
        )

        self.assertTrue(form.is_valid(), form.errors)
        datos = form.datos_generales_limpios()["formulario_general"]
        self.assertEqual(datos["procedimientos_interes"], ["aumento_mamario", "braquioplastia"])
        self.assertNotIn("gine_gestas", datos)
        self.assertNotIn("gine_embarazada", datos)
        self.assertNotIn("gine_mamografia_fecha", datos)

    def test_formulario_actualizado_preserva_campos_historicos_al_editar(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-HIST",
            primer_nombre="Ana",
            primer_apellido="Historica",
            nombre="Ana Historica",
            identidad="0801199200099",
            fecha_nacimiento="1992-05-10",
            sexo="femenino",
            estado_civil="soltero",
            whatsapp="99990099",
        )
        preconsulta = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            token_hash="historia-compatible-token",
            token_preview="historia",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=5),
            antecedentes_personales=["asma"],
            antecedentes_personales_detalle="Asma desde la infancia",
            medicamentos_habituales=["anticonceptivos"],
            medicamentos_habituales_detalle="Uso diario",
            datos_generales={
                "formulario_general_pendiente_doctor": True,
                "formulario_general": {
                    "medicamentos_actuales_seleccion": ["anticonceptivos"],
                    "expectativas_realistas": ["si"],
                    "busca_perfeccion": ["no"],
                },
            },
        )
        data = self._datos_formulario_general(
            identidad=paciente.identidad,
            nombres="Ana",
            apellidos="Historica",
            sexo="femenino",
            diagnostico_medico="si",
            diagnostico_medico_detalle="Asma controlada",
            alergias_respuesta="no",
            medicamentos_respuesta="si",
            medicamentos_detalle="Anticonceptivos de uso diario",
            consumo_riesgo=["si"],
            consumo_riesgo_detalle="Tabaco",
            evaluacion_psicologica=["otros"],
            evaluacion_psicologica_detalle="Estrés situacional",
        )

        response = self.client.post(
            reverse("clinica_completar_historia_clinica_paciente", args=[self.empresa.slug, paciente.id]),
            data,
        )

        self.assertRedirects(response, reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]))
        preconsulta.refresh_from_db()
        self.assertEqual(preconsulta.antecedentes_personales, ["asma"])
        self.assertEqual(preconsulta.medicamentos_habituales, ["anticonceptivos"])
        general = preconsulta.datos_generales["formulario_general"]
        self.assertEqual(general["medicamentos_actuales_seleccion"], ["anticonceptivos"])
        self.assertEqual(general["expectativas_realistas"], ["si"])
        self.assertEqual(general["diagnostico_medico_detalle"], "Asma controlada")
        self.assertEqual(general["alergias_respuesta"], "no")
        self.assertEqual(general["medicamentos_respuesta"], "si")
        self.assertEqual(general["medicamentos_detalle"], "Anticonceptivos de uso diario")
        self.assertEqual(general["medicamentos_detalle_historico"], "Uso diario")
        self.assertEqual(general["consumo_riesgo_detalle"], "Tabaco")
        self.assertEqual(general["evaluacion_psicologica_detalle"], "Estrés situacional")

        detalle = self.client.get(
            reverse("clinica_preconsulta_detalle", args=[self.empresa.slug, paciente.id, preconsulta.id])
        )
        self.assertContains(detalle, "Asma controlada")
        self.assertContains(detalle, "Expectativas realistas")

    def test_formulario_renderiza_nuevos_pasos_y_opciones_sin_campos_retirados(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-WIZARD",
            nombre="Paciente Wizard",
            identidad="0801199200088",
            sexo="femenino",
        )
        preconsulta = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            token_hash="wizard-compatible-token",
            token_preview="wizard",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=5),
        )

        response = self.client.get(
            reverse("clinica_completar_historia_clinica_paciente", args=[self.empresa.slug, paciente.id])
        )

        self.assertContains(response, "Paso 9 de 9")
        self.assertContains(response, "data-conditional-gine")
        self.assertContains(response, "Historia / Riesgo Ginecológico")
        self.assertContains(response, "Condiciones diagnosticadas por un médico")
        self.assertContains(response, "¿Tiene alergias?")
        self.assertContains(response, "¿Usa medicamentos de forma habitual?")
        self.assertNotContains(response, "Alergias y medicamentos de uso habitual")
        self.assertContains(response, "¿Hace dieta?")
        self.assertContains(response, "Indique qué consume")
        self.assertContains(response, "Medicina Estética")
        self.assertContains(response, "Cirugía Corporal")
        self.assertNotContains(response, "Medicamentos actuales")
        self.assertNotContains(response, "Expectativas realistas")
        self.assertNotContains(response, "Busca perfeccion absoluta")
        self.assertNotContains(response, "Ha tenido multiples cirugias por insatisfaccion")
        self.assertNotContains(response, 'value="enfermeria"')
        self.assertNotContains(response, 'value="tratamientos"')

    def test_alergias_y_medicamentos_validan_sus_detalles_por_separado(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-ALER-MED",
            nombre="Ana Mejia",
            identidad="0801199912345",
            sexo="masculino",
        )
        form_alergia_incompleta = PreconsultaClinicaPublicaForm(
            data=self._datos_formulario_general(
                alergias_respuesta="si",
                alergias_detalle="",
                medicamentos_respuesta="no",
                medicamentos_detalle="",
            ),
            paciente=paciente,
        )
        self.assertFalse(form_alergia_incompleta.is_valid())
        self.assertIn("alergias_detalle", form_alergia_incompleta.errors)
        self.assertNotIn("medicamentos_detalle", form_alergia_incompleta.errors)

        form_medicamento_incompleto = PreconsultaClinicaPublicaForm(
            data=self._datos_formulario_general(
                alergias_respuesta="no",
                alergias_detalle="",
                medicamentos_respuesta="si",
                medicamentos_detalle="",
            ),
            paciente=paciente,
        )
        self.assertFalse(form_medicamento_incompleto.is_valid())
        self.assertNotIn("alergias_detalle", form_medicamento_incompleto.errors)
        self.assertIn("medicamentos_detalle", form_medicamento_incompleto.errors)

    def test_preconsulta_publica_guarda_respuestas_por_consulta_sin_sobrescribir_paciente(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0400",
            primer_nombre="Laura",
            primer_apellido="Perez",
            nombre="Laura Perez",
            identidad="0801199600001",
            fecha_nacimiento="1996-04-10",
            sexo="femenino",
            estado_civil="soltero",
            correo="laura@example.com",
            telefono="99990001",
            whatsapp="99990001",
            es_alergico=True,
            alergias="Alergia de consulta anterior",
            medicamentos_actuales="Medicamento de consulta anterior",
            antecedentes_medicos="Antecedente de consulta anterior",
        )
        historia_anterior = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="general",
            token_hash="pasos-iniciales-completados",
            token_preview="iniciales",
            estado="completada",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=30),
            fecha_completada=timezone.now(),
            datos_generales={
                "formulario_general_pendiente_doctor": True,
                "referido_por": "instagram",
                "formulario_general": {
                    "pendiente_doctor_desde_paso": 4,
                    "motivo_categoria": ["cirugia_facial"],
                    "procedimientos_interes": ["rinoplastia"],
                    "procedimientos_interes_otros": "Revision de cicatriz previa",
                },
            },
        )
        generar_url = reverse(
            "clinica_generar_enlace_preconsulta",
            args=[self.empresa.slug, paciente.id],
        )
        response = self.client.post(generar_url)

        self.assertEqual(response.status_code, 200)
        enlace = response.context["enlace_publico"]
        token_raw = enlace.rstrip("/").rsplit("/", 1)[-1]
        preconsulta = PreconsultaClinica.objects.get(paciente=paciente, estado="pendiente")
        self.assertEqual(preconsulta.token_hash, hash_token_preconsulta(token_raw))
        self.assertNotEqual(preconsulta.token_hash, token_raw)
        self.assertEqual(preconsulta.datos_generales.get("formulario_general", {}), {})
        self.assertContains(response, "Enviar directo por WhatsApp")
        self.assertContains(response, "Abrir WhatsApp manual")

        self.client.logout()
        publica_url = reverse("clinica_preconsulta_publica", args=[token_raw])
        response = self.client.get(publica_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h2>Motivo de Consulta</h2>")
        self.assertContains(response, "Lea esto antes de empezar")
        self.assertContains(response, "contacte al admin DV Solutions")
        self.assertNotContains(response, "Datos generales")
        self.assertNotContains(response, "Datos generales de contacto")
        self.assertNotContains(response, "Motivo y procedimiento de interés")
        self.assertNotContains(response, 'name="nombres"')
        self.assertNotContains(response, 'name="telefono"')
        self.assertContains(response, 'data-history-reason-step')
        self.assertNotContains(response, 'data-step="1"')
        self.assertNotContains(response, 'data-step="2"')
        self.assertContains(response, "Paso 1 de 7")
        self.assertContains(response, "Paso 7 de 7")
        self.assertNotContains(response, "Braquioplastia (brazos: retirar flacidez o exceso de piel)")
        self.assertNotContains(response, "Facebook")
        self.assertNotContains(response, "Cocaina")
        self.assertNotContains(response, "Marihuana")
        self.assertNotContains(response, "Crack")
        self.assertNotContains(response, "Medicamentos actuales")
        self.assertNotContains(response, "Expectativas realistas")
        self.assertNotContains(response, "Estado de salud actual")
        self.assertNotContains(response, "Otras sustancias o drogas")
        self.assertNotContains(response, "Otro medicamento")

        response = self.client.post(
            publica_url,
            respuestas_pdf({
                "version_declaracion": "1",
                "nombres": "Nombre alterado",
                "identidad": paciente.identidad,
                "motivo_consulta": "Valoracion de cirugia facial",
                "motivo_categoria": ["cirugia_facial"],
                "procedimientos_interes": ["rinoplastia"],
                "procedimientos_interes_otros": "Revision de cicatriz previa",
                "historia_mejorar": "Perfil facial y densidad capilar",
                "historia_tiempo_preocupacion": "2 anos",
                "historia_tratamientos_previos": "Mesoterapia capilar",
                "historia_expectativas": "Resultado natural",
                "funcion_apetito": "normal",
                "funcion_sueno": "normal",
                "funcion_sed": "normal",
                "funcion_miccion": "alterada",
                "funciones_detalle": "Micción",
                "funcion_evacuaciones": "normal",
                "revision_sistemas": "normal",
                "revision_sistemas_detalle": "",
                "antecedentes_hospitalarios": ["si"],
                "antecedentes_hospitalarios_detalle": "Apendicectomia en 2018",
                "diagnostico_medico": "si",
                "diagnostico_medico_detalle": "Asma controlada e hipertensión",
                "alergias_respuesta": "si",
                "alergias_detalle": "Alergia a penicilina",
                "medicamentos_respuesta": "si",
                "medicamentos_detalle": "Anticonceptivos de uso diario",
                "antecedentes_familiares": ["diabetes"],
                "antecedentes_familiares_detalle": "Madre",
                "alergias_seleccion": ["medicamentos", "latex"],
                "alergias_otras": "Penicilina",
                "medicamentos_actuales_seleccion": ["anticonceptivos", "multivitaminicos"],
                "medicamentos_actuales_otros": "Vitamina D",
                "quirurgicos_operado": ["si"],
                "quirurgicos_detalle": "Apendicectomia en 2018",
                "tabaco_frecuencia": ["nunca"],
                "alcohol_frecuencia": ["ocasional"],
                "drogas_recreativas": ["si"],
                "drogas_recreativas_tipos": ["marihuana"],
                "drogas_recreativas_detalle": "Uso ocasional historico",
                "consumo_riesgo": ["no"],
                "consumo_riesgo_detalle": "",
                "riesgo_tromboembolico": ["ninguno"],
                "riesgo_tromboembolico_otros": "",
                "gine_menarca": "12",
                "gine_gestas": "0",
                "gine_partos": "0",
                "gine_cesareas": "0",
                "gine_abortos": "0",
                "gine_ultima_menstruacion": "2026-06-20",
                "gine_embarazada": ["no"],
                "gine_lactancia": ["no"],
                "gine_mamografia": ["no"],
                "decision_cirugia": ["usted"],
                "decision_cirugia_otros": "Decisión tomada por la paciente",
                "evaluacion_psicologica": ["ninguna"],
                "evaluacion_psicologica_detalle": "",
                "examen_peso": "64",
                "examen_talla": "165",
                "examen_imc": "23.5",
                "examen_pa": "120/80",
                "examen_fc": "72",
                "examen_sato2": "98",
                "dieta": ["si"],
                "ejercicio": ["si"],
                "habitos": "No fuma",
                "alergias": "Penicilina",
                "antecedentes_infecciosos": "COVID-19 en 2022",
                "consentimiento_datos": "on",
            }),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Información recibida")
        preconsulta.refresh_from_db()
        paciente.refresh_from_db()
        self.assertEqual(preconsulta.estado, "completada")
        self.assertEqual(preconsulta.funciones_organicas, "alterada")
        self.assertEqual(preconsulta.funciones_detalle, "Micción")
        formulario_general = preconsulta.datos_generales["formulario_general"]
        self.assertEqual(formulario_general["motivo_categoria"], ["cirugia_facial"])
        self.assertEqual(formulario_general["procedimientos_interes"], ["rinoplastia"])
        self.assertEqual(formulario_general["diagnostico_medico"], "si")
        self.assertEqual(formulario_general["alergias_farmacos_respuesta"], "si")
        self.assertEqual(formulario_general["alergias_farmacos_detalle"], "Alergia a penicilina")
        self.assertEqual(formulario_general["medicamentos_respuesta"], "si")
        self.assertEqual(formulario_general["medicamentos_detalle"], "Anticonceptivos de uso diario")
        self.assertEqual(formulario_general["examen_peso"], "64")
        self.assertEqual(formulario_general["examen_sato2"], "98")
        self.assertEqual(paciente.nombre, "Laura Perez")
        self.assertEqual(paciente.identidad, "0801199600001")
        self.assertEqual(paciente.correo, "laura@example.com")
        self.assertTrue(paciente.es_alergico)
        self.assertEqual(paciente.alergias, "Alergia de consulta anterior")
        self.assertEqual(paciente.medicamentos_actuales, "Medicamento de consulta anterior")
        self.assertEqual(paciente.antecedentes_medicos, "Antecedente de consulta anterior")
        self.assertEqual(preconsulta.medicamentos_habituales_detalle, "Anticonceptivos de uso diario")
        self.assertEqual(preconsulta.datos_generales["nombres"], "Nombre alterado")
        self.assertEqual(preconsulta.paciente_id, paciente.pk)
        historia_anterior.refresh_from_db()
        self.assertEqual(historia_anterior.estado, "completada")
        self.assertEqual(historia_anterior.datos_generales["formulario_general"], {
            "pendiente_doctor_desde_paso": 4,
            "motivo_categoria": ["cirugia_facial"],
            "procedimientos_interes": ["rinoplastia"],
            "procedimientos_interes_otros": "Revision de cicatriz previa",
        })

        response = self.client.get(publica_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Información recibida")

        self.client.force_login(self.user)
        response = self.client.get(reverse(
            "clinica_preconsulta_detalle", args=[self.empresa.slug, paciente.pk, preconsulta.pk],
        ))
        for respuesta_recibida in (
            "Valoracion de cirugia facial", "Micción", "Asma controlada e hipertensión",
            "Alergia a penicilina", "Anticonceptivos de uso diario", "64", "98",
        ):
            with self.subTest(respuesta=respuesta_recibida):
                self.assertContains(response, respuesta_recibida)

    def test_preconsulta_publica_muestra_soporte_si_ocurre_error_tecnico(self):
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-ERR",
            primer_nombre="Paciente",
            primer_apellido="Error",
            nombre="Paciente Error",
            identidad="0801199600100",
            whatsapp="99990010",
        )
        token_raw = "token-error-tecnico-preconsulta"
        preconsulta = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="general",
            token_hash=hash_token_preconsulta(token_raw),
            token_preview="token...",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
            creada_por=self.user,
        )
        self.client.logout()
        guardar_original = PreconsultaClinica.save

        def fallar_guardado_final(instancia, *args, **kwargs):
            if instancia.estado == "completada":
                raise RuntimeError("fallo controlado")
            return guardar_original(instancia, *args, **kwargs)

        with patch.object(PreconsultaClinica, "save", autospec=True, side_effect=fallar_guardado_final):
            response = self.client.post(
                reverse("clinica_preconsulta_publica", args=[token_raw]),
                respuestas_pdf(self._datos_formulario_general(
                    version_declaracion="1",
                    antecedentes_infecciosos="",
                    no_aplica_antecedentes_infecciosos="1",
                    antecedentes_hospitalarios_detalle="",
                    quirurgicos_detalle="",
                    antecedentes_familiares_detalle="",
                    riesgo_tromboembolico_otros="",
                    decision_cirugia=["no_decidido"],
                    nombres="Paciente",
                    apellidos="Error",
                    identidad="0801199600100",
                    telefono="99990010",
                )),
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No pudimos enviar todavía")
        self.assertContains(response, "contacte al admin DV Solutions")
        preconsulta.refresh_from_db()
        self.assertEqual(preconsulta.estado, "pendiente")
        self.assertIsNone(preconsulta.fecha_completada)
        self.assertEqual(preconsulta.ultimo_resultado, "error_tecnico")

    def test_solo_admin_empresa_puede_eliminar_paciente(self):
        cliente = Cliente.objects.create(
            empresa=self.empresa,
            nombre="Paciente Prueba",
            rtn="0801199900001",
        )
        paciente = Paciente.objects.get(cliente=cliente)
        paciente.expediente_codigo = "HM-DEL"
        paciente.primer_nombre = "Paciente"
        paciente.primer_apellido = "Prueba"
        paciente.save(update_fields=["expediente_codigo", "primer_nombre", "primer_apellido", "fecha_actualizacion"])
        url = reverse("clinica_eliminar_paciente", args=[self.empresa.slug, paciente.id])

        response = self.client.post(url)

        self.assertRedirects(response, reverse("clinica_paciente_detalle", args=[self.empresa.slug, paciente.id]))
        self.assertTrue(Paciente.objects.filter(id=paciente.id).exists())

        self.user.es_administrador_empresa = True
        self.user.save(update_fields=["es_administrador_empresa"])
        response = self.client.post(url)

        self.assertRedirects(response, reverse("clinica_pacientes", args=[self.empresa.slug]))
        paciente.refresh_from_db()
        cliente.refresh_from_db()
        self.assertFalse(paciente.activo)
        self.assertFalse(cliente.activo)

    def test_cliente_inactivo_no_recrea_paciente_compartido_eliminado(self):
        from .services_pacientes import asegurar_paciente_desde_cliente

        cliente = Cliente.objects.create(
            empresa=self.empresa,
            nombre="Paciente Inactivo",
            rtn="0801199900010",
            activo=False,
        )

        paciente, creado = asegurar_paciente_desde_cliente(cliente)

        self.assertIsNone(paciente)
        self.assertFalse(creado)
        self.assertFalse(Paciente.objects.filter(empresa=self.empresa, identidad="0801199900010").exists())

    @patch("clinica.views.enviar_plantilla_preconsulta_whatsapp")
    def test_preconsulta_se_envia_directo_por_whatsapp_api(self, enviar_mock):
        ConfiguracionCRM.objects.create(
            empresa=self.empresa,
            whatsapp_activo=True,
            whatsapp_phone_number_id="123",
            whatsapp_token="token-test",
            whatsapp_plantilla_preconsulta="preconsulta_paciente",
            whatsapp_idioma_preconsulta="es",
        )
        paciente = Paciente.objects.create(
            empresa=self.empresa,
            expediente_codigo="HM-0401",
            primer_nombre="Laura",
            primer_apellido="Perez",
            nombre="Laura Perez",
            identidad="0801199600002",
            whatsapp="99990002",
        )
        token_raw = "token-preconsulta-directa"
        preconsulta = PreconsultaClinica.objects.create(
            empresa=self.empresa,
            paciente=paciente,
            tipo="general",
            token_hash=hash_token_preconsulta(token_raw),
            token_preview="token...",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
            creada_por=self.user,
        )
        enlace_publico = f"https://dvsolutionshn.com/preconsulta/{token_raw}/"

        response = self.client.post(
            reverse("clinica_enviar_preconsulta_whatsapp", args=[self.empresa.slug, paciente.id, preconsulta.id]),
            {"enlace_publico": enlace_publico},
        )

        self.assertEqual(response.status_code, 200)
        enviar_mock.assert_called_once()
        _, numero = enviar_mock.call_args.args
        self.assertEqual(numero, "99990002")
        self.assertEqual(enviar_mock.call_args.kwargs["paciente"], "Laura Perez")
        self.assertEqual(enviar_mock.call_args.kwargs["tipo_preconsulta"], "General")
        self.assertEqual(enviar_mock.call_args.kwargs["enlace"], enlace_publico)
        self.assertContains(response, "Enviar directo por WhatsApp")
        self.assertContains(response, "Abrir WhatsApp manual")

    def test_control_enlaces_registro_es_privado_para_daniel_varela(self):
        url = reverse("clinica_control_enlaces_registro_paciente", args=[self.empresa.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

        dueno = get_user_model().objects.create_user(
            username="dannyvarela25@gmail.com",
            email="dannyvarela25@gmail.com",
            password="pass",
            empresa=self.empresa,
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(dueno)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Control de enlaces de pacientes")
        self.assertContains(response, "Generar nuevo enlace")

    def test_enlace_paciente_nuevo_registra_apertura_y_avance_sin_guardar_respuestas(self):
        token_raw = "token-seguimiento-registro"
        invitacion = InvitacionRegistroPaciente.objects.create(
            empresa=self.empresa,
            token_hash=hash_token_preconsulta(token_raw),
            token_preview="token-seg...",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
            creada_por=self.user,
        )
        self.client.logout()
        publica_url = reverse("clinica_registro_paciente_publico", args=[token_raw])
        response = self.client.get(publica_url)
        self.assertEqual(response.status_code, 200)
        invitacion.refresh_from_db()
        self.assertIsNotNone(invitacion.fecha_primera_apertura)
        self.assertIsNotNone(invitacion.fecha_ultima_actividad)
        self.assertEqual(invitacion.cantidad_aperturas, 1)
        self.assertEqual(invitacion.paso_maximo, 1)

        actividad_url = reverse("clinica_registro_paciente_actividad", args=[token_raw])
        response = self.client.post(actividad_url, {"paso": 3})
        self.assertEqual(response.status_code, 200)
        invitacion.refresh_from_db()
        self.assertEqual(invitacion.paso_maximo, 3)
        self.assertEqual(invitacion.intentos_envio, 0)
        self.assertIsNone(invitacion.paciente)

        self.client.post(actividad_url, {"paso": 1})
        invitacion.refresh_from_db()
        self.assertEqual(invitacion.paso_maximo, 3)

    def test_enlace_paciente_nuevo_distingue_intento_detenido_por_validacion(self):
        token_raw = "token-validacion-registro"
        invitacion = InvitacionRegistroPaciente.objects.create(
            empresa=self.empresa,
            token_hash=hash_token_preconsulta(token_raw),
            token_preview="token-val...",
            fecha_expiracion=timezone.now() + timezone.timedelta(days=7),
            creada_por=self.user,
        )
        self.client.logout()
        response = self.client.post(
            reverse("clinica_registro_paciente_publico", args=[token_raw]),
            {},
        )
        self.assertEqual(response.status_code, 200)
        invitacion.refresh_from_db()
        self.assertEqual(invitacion.intentos_envio, 1)
        self.assertEqual(invitacion.ultimo_resultado, "validacion")
        self.assertIsNotNone(invitacion.fecha_ultimo_intento)
        self.assertIsNone(invitacion.paciente)

    def test_generar_enlace_paciente_nuevo_ajax_devuelve_link_para_copiar(self):
        response = self.client.post(
            reverse("clinica_generar_enlace_registro_paciente", args=[self.empresa.slug]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertIn("fecha_expiracion", data)
        self.assertIn("api.whatsapp.com", data["whatsapp_url"])
        token_raw = data["enlace_publico"].rstrip("/").rsplit("/", 1)[-1]
        invitacion = InvitacionRegistroPaciente.objects.get()
        self.assertEqual(invitacion.token_hash, hash_token_preconsulta(token_raw))
        self.assertNotEqual(invitacion.token_hash, token_raw)

    def test_enlace_paciente_nuevo_crea_expediente_cliente_preconsulta_y_foto(self):
        response = self.client.get(reverse("clinica_pacientes", args=[self.empresa.slug]))
        self.assertContains(response, "Enlace para paciente nuevo")

        response = self.client.post(
            reverse("clinica_generar_enlace_registro_paciente", args=[self.empresa.slug])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Compartir por WhatsApp")
        enlace = response.context["enlace_publico"]
        token_raw = enlace.rstrip("/").rsplit("/", 1)[-1]
        invitacion = InvitacionRegistroPaciente.objects.get()
        self.assertEqual(invitacion.token_hash, hash_token_preconsulta(token_raw))
        self.assertNotEqual(invitacion.token_hash, token_raw)

        self.client.logout()
        publica_url = reverse("clinica_registro_paciente_publico", args=[token_raw])
        response = self.client.get(publica_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lea esto antes de empezar")
        self.assertContains(response, "contacte al admin DV Solutions")
        self.assertContains(response, "Abrir cámara")
        self.assertContains(response, "Subir archivo")
        self.assertContains(response, 'enctype="multipart/form-data"', html=False)

        image_buffer = BytesIO()
        Image.new("RGB", (32, 32), color=(24, 130, 160)).save(image_buffer, format="JPEG")
        foto = SimpleUploadedFile("paciente.jpg", image_buffer.getvalue(), content_type="image/jpeg")
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                publica_url,
                {
                    "nombres": "Ana María",
                    "apellidos": "López Rivera",
                    "identidad": "0801199900012",
                    "fecha_nacimiento": "1999-08-12",
                    "sexo": "femenino",
                    "estado_civil": "soltero",
                    "correo": "ana@example.com",
                    "telefono_codigo_area": "504",
                    "telefono": "99998888",
                    "informante": "yo_mismo",
                    "referido_por": "facebook",
                    "motivo_categoria": ["medicina_estetica"],
                    "procedimientos_interes": ["rejuvenecimiento_facial"],
                    "procedimientos_interes_otros": "No aplica",
                    "funciones_organicas": "normal",
                    "funciones_detalle": "No aplica",
                    "antecedentes_personales": ["no_aplica"],
                    "antecedentes_personales_detalle": "No aplica",
                    "alergias_seleccion": ["ninguna"],
                    "alergias_otras": "No aplica",
                    "alergias": "No aplica",
                    "medicamentos_habituales": ["no_aplica"],
                    "medicamentos_habituales_detalle": "No aplica",
                    "medicamentos_actuales_seleccion": ["ninguno"],
                    "medicamentos_actuales_otros": "No aplica",
                    "antecedentes_infecciosos": "No aplica",
                    "antecedentes_hospitalarios": ["no"],
                    "antecedentes_hospitalarios_detalle": "No aplica",
                    "quirurgicos_operado": ["no"],
                    "quirurgicos_detalle": "No aplica",
                    "consumo_riesgo": ["ninguno"],
                    "consumo_riesgo_detalle": "No aplica",
                    "dieta": ["balanceada"],
                    "ejercicio": ["ocasional"],
                    "antecedentes_familiares": ["no_aplica"],
                    "antecedentes_familiares_detalle": "No aplica",
                    "riesgo_tromboembolico": ["ninguno"],
                    "riesgo_tromboembolico_otros": "No aplica",
                    "evaluacion_psicologica": ["ninguna"],
                    "evaluacion_psicologica_detalle": "No aplica",
                    "expectativas_realistas": ["si"],
                    "busca_perfeccion": ["no"],
                    "multiples_cirugias_insatisfaccion": ["no"],
                    "motivo_consulta": "Valoración estética",
                    "consentimiento_datos": "on",
                    "foto_perfil": foto,
                },
            )

            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Expediente creado")
            paciente = Paciente.objects.get(identidad="0801199900012")
            self.assertEqual(paciente.nombre, "Ana María López Rivera")
            self.assertTrue(bool(paciente.foto_perfil))
            self.assertIsNotNone(paciente.cliente)
            self.assertEqual(paciente.cliente.rtn, paciente.identidad)
            self.assertTrue(PacienteFotoEvolucion.objects.filter(paciente=paciente, tipo="ingreso").exists())
            preconsulta = PreconsultaClinica.objects.get(paciente=paciente)
            self.assertEqual(preconsulta.estado, "completada")
            invitacion.refresh_from_db()
            self.assertEqual(invitacion.estado, "pendiente")
            self.assertEqual(invitacion.paciente, paciente)
            self.assertIsNone(invitacion.preconsulta)
            self.assertEqual(invitacion.ultimo_resultado, "completado")
            self.assertEqual(invitacion.paso_maximo, 3)

        response = self.client.get(publica_url)
        self.assertContains(response, "Formulario de historia clinica")

        response = self.client.post(
            publica_url,
            {
                "nombres": "Elvin Francisco",
                "apellidos": "Romero",
                "identidad": "0801199900099",
                "fecha_nacimiento": "1990-01-15",
                "sexo": "masculino",
                "estado_civil": "soltero",
                "telefono_codigo_area": "504",
                "telefono": "99997777",
                "informante": "yo_mismo",
                "referido_por": "facebook",
                "motivo_categoria": ["capilar"],
                "procedimientos_interes": ["evaluacion_alopecia"],
                "procedimientos_interes_otros": "No aplica",
                "funciones_organicas": "normal",
                "funciones_detalle": "No aplica",
                "antecedentes_personales": ["no_aplica"],
                "antecedentes_personales_detalle": "No aplica",
                "alergias_seleccion": ["ninguna"],
                "alergias_otras": "No aplica",
                "alergias": "No aplica",
                "medicamentos_habituales": ["no_aplica"],
                "medicamentos_habituales_detalle": "No aplica",
                "medicamentos_actuales_seleccion": ["ninguno"],
                "medicamentos_actuales_otros": "No aplica",
                "antecedentes_infecciosos": "No aplica",
                "antecedentes_hospitalarios": ["no"],
                "antecedentes_hospitalarios_detalle": "No aplica",
                "quirurgicos_operado": ["no"],
                "quirurgicos_detalle": "No aplica",
                "consumo_riesgo": ["ninguno"],
                "consumo_riesgo_detalle": "No aplica",
                "dieta": ["balanceada"],
                "ejercicio": ["ocasional"],
                "antecedentes_familiares": ["no_aplica"],
                "antecedentes_familiares_detalle": "No aplica",
                "riesgo_tromboembolico": ["ninguno"],
                "riesgo_tromboembolico_otros": "No aplica",
                "evaluacion_psicologica": ["ninguna"],
                "evaluacion_psicologica_detalle": "No aplica",
                "expectativas_realistas": ["si"],
                "busca_perfeccion": ["no"],
                "multiples_cirugias_insatisfaccion": ["no"],
                "motivo_consulta": "Registro nuevo desde el mismo enlace",
                "consentimiento_datos": "on",
                "foto_perfil": self._foto_prueba("segundo.jpg"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Expediente creado")
        segundo_paciente = Paciente.objects.get(identidad="0801199900099")
        self.assertEqual(segundo_paciente.nombre, "Elvin Francisco Romero")
        self.assertIsNotNone(segundo_paciente.cliente)
        self.assertEqual(PreconsultaClinica.objects.filter(paciente=segundo_paciente, estado="completada").count(), 1)

    def test_enlace_paciente_nuevo_crea_expediente_sin_foto_y_con_secciones_clinicas_omitidas(self):
        response = self.client.post(
            reverse("clinica_generar_enlace_registro_paciente", args=[self.empresa.slug])
        )
        enlace = response.context["enlace_publico"]
        token_raw = enlace.rstrip("/").rsplit("/", 1)[-1]

        self.client.logout()
        response = self.client.post(
            reverse("clinica_registro_paciente_publico", args=[token_raw]),
            {
                "nombres": "Paciente",
                "apellidos": "Sin Foto",
                "identidad": "0801199900199",
                "fecha_nacimiento": "1995-05-20",
                "sexo": "masculino",
                "estado_civil": "soltero",
                "telefono_codigo_area": "504",
                "telefono": "99996666",
                "informante": "yo_mismo",
                "referido_por": "no_aplica",
                "motivo_categoria": ["no_aplica"],
                "consentimiento_datos": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Expediente creado")
        paciente = Paciente.objects.get(identidad="0801199900199")
        self.assertFalse(bool(paciente.foto_perfil))
        preconsulta = PreconsultaClinica.objects.get(paciente=paciente)
        self.assertTrue(preconsulta.datos_generales["formulario_general_pendiente_doctor"])
        self.assertEqual(preconsulta.datos_generales["formulario_general"]["pendiente_doctor_desde_paso"], 4)
        self.assertEqual(preconsulta.datos_generales["formulario_general"]["motivo_categoria"], ["no_aplica"])
        self.assertIsNone(paciente.antecedentes_medicos)
        self.assertIsNone(paciente.alergias)
