"""El encabezado identifica al creador, no al profesional ni al último editor."""

import re
from pathlib import Path
from types import SimpleNamespace

from django import forms
from django.template import Context, Engine
from django.test import SimpleTestCase
from django.utils import timezone

from core.models import Empresa, Usuario

from .models import HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud
from .templatetags.clinical_authorship import autor_registro


class ClinicalAuthorDisplayTests(SimpleTestCase):
    def setUp(self):
        self.author = Usuario(username="enfermera.ana", first_name="Ana", last_name="Pineda")
        self.editor = Usuario(username="enfermera.lucia", first_name="Lucía", last_name="Reyes")
        self.professional = ProfesionalSalud(nombre="Licenciada en enfermería")

    def historia(self, author):
        return HistoriaClinicaEspecialidad(
            pk=12, creado_por=author, actualizado_por=self.editor,
            profesional=self.professional, tipo="enfermeria", estado="borrador",
            fecha_atencion=timezone.now(), fecha_actualizacion=timezone.now(),
            plan_tratamiento="Seguimiento de prueba",
        )

    def test_modelo_muestra_creador_y_no_responsable_o_editor(self):
        self.assertEqual(autor_registro(self.historia(self.author)), "Ana Pineda")

    def test_diccionario_movil_usa_el_mismo_creador(self):
        self.assertEqual(autor_registro({
            "creado_por": self.author, "actualizado_por": self.editor,
            "profesional": self.professional,
        }), "Ana Pineda")

    def test_nombre_vacio_usa_identificador_del_usuario(self):
        self.author.first_name = "  "
        self.author.last_name = "  "
        self.assertEqual(autor_registro(self.historia(self.author)), "enfermera.ana")

    def test_nombre_completo_elimina_espacios_exteriores(self):
        self.author.first_name = " Ana"
        self.author.last_name = "Pineda "
        self.assertEqual(autor_registro(self.historia(self.author)), "Ana Pineda")

    def test_creadora_con_nombre_de_campo_femenino(self):
        self.assertEqual(autor_registro({"creada_por": self.author}), "Ana Pineda")

    def test_sin_creador_no_adivina_usando_profesional_o_editor(self):
        self.assertEqual(autor_registro(self.historia(None)), "Autor no identificado")
        self.assertEqual(autor_registro({
            "creado_por": None, "actualizado_por": self.editor,
            "profesional": self.professional,
        }), "Autor no identificado")
        self.assertEqual(autor_registro(None), "Autor no identificado")

    def test_nombre_y_username_se_escapan_como_texto(self):
        engine = Engine(libraries={"clinical_authorship": "clinica.templatetags.clinical_authorship"})
        template = engine.from_string("{% load clinical_authorship %}{{ registro|autor_registro }}")
        self.author.first_name = '<script>alert("nombre")</script>'
        self.author.last_name = ""
        html = template.render(Context({"registro": self.historia(self.author)}))
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.author.first_name = ""
        self.author.username = '<img src=x onerror="alert(1)">'
        html = template.render(Context({"registro": {"creado_por": self.author}}))
        self.assertIn("&lt;img", html)
        self.assertNotIn("<img", html)

    def test_encabezados_web_y_app_identifican_al_creador_en_cuatro_clinicas(self):
        # El layout vacío conserva el render real de cada plantilla y parcial,
        # sin cargar navegación de módulos ajenos ni requerir una base de datos.
        engine = Engine(
            dirs=[str(Path(__file__).parent / "templates")],
            loaders=[
                ("django.template.loaders.locmem.Loader", {
                    "core/erp_base.html": "{% block content %}{% endblock %}",
                }),
                "django.template.loaders.filesystem.Loader",
            ],
            libraries={
                "static": "django.templatetags.static",
                "clinical_workflow": "clinica.templatetags.clinical_workflow",
                "clinical_authorship": "clinica.templatetags.clinical_authorship",
            },
        )
        templates = {
            "historias_especialidad.html": r'<div class="clinical-note-meta">(.*?)</div>',
            "historial_clinico_consolidado.html": r'<div class="doctor-note-meta">(.*?)</div>',
            "historia_especialidad_form.html": r'<div class="clinical-timeline-date">(.*?)</div>',
            "includes/historial_funciones_organicas.html": r"<summary>(.*?)</summary>",
            "includes/historial_examen_fisico.html": r"<summary>(.*?)</summary>",
            "includes/historial_tricopigmentacion.html": r"<summary>(.*?)</summary>",
            "mobile_patient_note.html": r"<summary>(.*?)</summary>",
        }
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            empresa = Empresa(pk=1, slug=slug, nombre="Clínica de prueba")
            paciente = Paciente(pk=2, empresa=empresa, nombre="Paciente sintético")
            for author in (self.author, None):
                historia = self.historia(author)
                area = {"codigo": "enfermeria", "nombre": "Enfermería", "historias": [historia]}
                contexto = {
                    "empresa": empresa, "paciente": paciente, "tipos": [area],
                    "request": SimpleNamespace(user=self.editor, _clinical_workflow_assets=True),
                    "tipo": "enfermeria", "tipo_nombre": "Enfermería", "seccion_activa": "especialidad",
                    "historias": [historia], "historias_previas": [historia],
                    "historias_funciones": [historia], "historias_examen": [historia],
                    "historias_tricopigmentacion": [historia], "form": forms.Form(),
                    "erp_access": {}, "bloqueada": True,
                    "nota": {"id": historia.pk, "tipo": historia.tipo, "titulo": "Enfermería", "fecha": historia.fecha_atencion,
                             "creado_por": author, "actualizado_por": self.editor, "profesional": self.professional},
                }
                expected = "Ana Pineda" if author else "Autor no identificado"
                for nombre, pattern in templates.items():
                    with self.subTest(empresa=slug, plantilla=nombre, con_autor=bool(author)):
                        html = engine.get_template("clinica/" + nombre).render(Context(contexto))
                        match = re.search(pattern, html, re.DOTALL)
                        self.assertIsNotNone(match, nombre)
                        header = match.group(1)
                        self.assertIn(expected, header)
                        self.assertNotIn(self.professional.nombre, header)
                        self.assertNotIn(self.editor.get_full_name(), header)
