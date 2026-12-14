from collections import OrderedDict
from copy import copy, deepcopy
from datetime import date, datetime

from django import forms
from django.core import signing
from django.utils import timezone

from core.phone_prefixes import PHONE_PREFIX_CHOICES, apply_phone_prefix, normalize_phone_prefix
from core.access import manuales_pdf_habilitados
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
from .widgets_citas import PacienteCitaSelect
from .autoria import asignar_autoria_clinica
from .documentos_identidad import configurar_documento_formulario, tipo_documento_formulario, validar_documento_formulario
from .specialty_followup import (
    BASE_KEY, extraer_respuestas, firmar_version, leer_version,
    nueva_metadata, obtener_respuestas_base, puede_editar_respuestas, puede_ver_respuestas,
    tiene_respuestas,
)

from .models import (
    AntecedenteAdicionalPaciente,
    CitaClinica,
    ClasificacionAlopecia,
    ConsentimientoClinico,
    DocumentoClinicoPaciente,
    ExamenPaciente,
    ExpedienteEvento,
    HistoriaClinicaEspecialidad,
    ManualReceta,
    MedicamentoPrescrito,
    Paciente,
    PacienteFotoEvolucion,
    PlanTratamientoPaciente,
    PreconsultaClinica,
    ProfesionalSalud,
    RecetaMedica,
    PlantillaReceta,
    ServicioClinico,
    TratamientoPaciente,
    asegurar_profesionales_agenda_base,
)

RH_CHOICES = [
    ("", "No indicado"),
    ("O+", "O+"),
    ("O-", "O-"),
    ("A+", "A+"),
    ("A-", "A-"),
    ("B+", "B+"),
    ("B-", "B-"),
    ("AB+", "AB+"),
    ("AB-", "AB-"),
]


EMPRESAS_RECETA_CATALOGO_MEDICAL_SPA = frozenset({
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
})


def productos_disponibles_receta(empresa):
    """Catálogo visible únicamente al prescribir; no altera propiedad ni inventario."""
    from core.models import Empresa
    from facturacion.models import Producto

    disponibles = Producto.objects.filter(activo=True, eliminado=False)
    if empresa.slug == "hospital_mia":
        return disponibles.none()
    if empresa.slug in EMPRESAS_RECETA_CATALOGO_MEDICAL_SPA:
        empresa_catalogo_id = Empresa.objects.filter(slug="medical_spa").values_list("id", flat=True).first()
        return disponibles.filter(empresa_id=empresa_catalogo_id) if empresa_catalogo_id else disponibles.none()
    return disponibles.filter(empresa=empresa)


class BaseClinicaForm(forms.ModelForm):
    autoria_automatica = False

    def __init__(self, *args, empresa=None, usuario=None, **kwargs):
        self.usuario = usuario
        self.empresa = empresa
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.Textarea):
                field.widget.attrs.setdefault("rows", 3)

    def save(self, commit=True):
        if not self.autoria_automatica:
            return super().save(commit=commit)
        registro = super().save(commit=False)
        asignar_autoria_clinica(registro, self.empresa, self.usuario)
        if commit:
            registro.save()
            self.save_m2m()
        return registro


class PacienteForm(BaseClinicaForm):
    SEXO_FORM_CHOICES = [
        ("femenino", "Femenino"),
        ("masculino", "Masculino"),
    ]

    class Meta:
        model = Paciente
        fields = [
            "expediente_codigo",
            "tipo_id",
            "identidad",
            "primer_apellido",
            "segundo_apellido",
            "primer_nombre",
            "segundo_nombre",
            "nombre",
            "fecha_nacimiento",
            "rh",
            "sexo",
            "estado_civil",
            "genero",
            "foto_perfil",
            "telefono",
            "prefijo_telefono",
            "whatsapp",
            "celular_2",
            "correo",
            "recibir_email",
            "extranjero",
            "direccion",
            "departamento",
            "municipio",
            "zona_residencial",
            "codigo_postal",
            "barrio",
            "pais",
            "lugar_nacimiento",
            "ocupacion",
            "otra_ocupacion",
            "comentarios",
            "acompanante_nombre",
            "acompanante_relacion",
            "acompanante_telefono",
            "acompanante_celular",
            "acompanante_email",
            "responsable_nombre",
            "responsable_telefono",
            "responsable_relacion",
            "escolaridad",
            "pertenencia_etnica",
            "procedencia",
            "nacionalidad",
            "contacto_emergencia",
            "telefono_emergencia",
            "es_alergico",
            "alergias",
            "antecedentes_medicos",
            "medicamentos_actuales",
            "notas_privadas",
            "acepta_promociones",
            "activo",
        ]
        widgets = {
            "fecha_nacimiento": forms.DateInput(attrs={"type": "date"}),
            "foto_perfil": forms.ClearableFileInput(attrs={"accept": "image/*"}),
            "nombre": forms.HiddenInput(),
            "rh": forms.Select(choices=RH_CHOICES),
        }
        labels = {
            "tipo_id": "Tipo de ID",
            "identidad": "No. de documento",
            "primer_apellido": "1er apellido",
            "segundo_apellido": "2do apellido",
            "primer_nombre": "1er nombre",
            "segundo_nombre": "2do nombre",
            "fecha_nacimiento": "Fecha de nacimiento",
            "rh": "RH",
            "estado_civil": "Estado civil",
            "genero": "Genero",
            "foto_perfil": "Foto inicial del paciente",
            "prefijo_telefono": "Prefijo",
            "telefono": "Telefono",
            "whatsapp": "Celular",
            "celular_2": "Celular 2",
            "correo": "Email",
            "recibir_email": "Recibir email",
            "extranjero": "Extranjero",
            "direccion": "Direccion",
            "lugar_nacimiento": "Lugar de nacimiento",
            "otra_ocupacion": "Otra ocupacion",
            "zona_residencial": "Zona residencial",
            "codigo_postal": "Codigo postal",
            "pais": "Pais",
            "acompanante_nombre": "Nombre",
            "acompanante_relacion": "Relacion",
            "acompanante_telefono": "Telefono",
            "acompanante_celular": "Celular",
            "acompanante_email": "Email",
            "responsable_nombre": "Nombre responsable",
            "responsable_telefono": "Telefono responsable",
            "responsable_relacion": "Relacion responsable",
            "pertenencia_etnica": "Pertenencia etnica",
            "es_alergico": "Alergico",
            "alergias": "Detalle de alergias",
        }
        help_texts = {
            "foto_perfil": "Se guardara como primera foto de evolucion del expediente.",
            "expediente_codigo": "Codigo automatico del expediente clinico.",
            "comentarios": "Notas administrativas de ingreso o recepcion.",
            "alergias": "Indica medicamento, alimento, material o sustancia que provoca reaccion.",
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields["sexo"].choices = self.SEXO_FORM_CHOICES
        self.fields["sexo"].required = True
        self.fields["nombre"].required = False
        self.fields["expediente_codigo"].widget.attrs["readonly"] = "readonly"
        self.fields["prefijo_telefono"].widget = forms.Select(choices=CODIGO_AREA_CHOICES)
        configurar_documento_formulario(self)
        prefijo_actual = self.fields["prefijo_telefono"].initial or getattr(self.instance, "prefijo_telefono", "") or "504"
        self.fields["prefijo_telefono"].initial = normalize_phone_prefix(prefijo_actual)
        for field_name in ["primer_nombre", "primer_apellido", "identidad"]:
            self.fields[field_name].required = True

    def clean_tipo_id(self):
        return tipo_documento_formulario(self)

    def clean_identidad(self):
        identidad = validar_documento_formulario(self, self.cleaned_data.get("identidad"))
        if identidad and self.empresa and Paciente.objects.filter(
            empresa=self.empresa, identidad__iexact=identidad, activo=True,
        ).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un paciente activo con este número de documento.")
        return identidad

    def clean_foto_perfil(self):
        foto = self.cleaned_data.get("foto_perfil")
        if not foto or isinstance(foto, bool):
            return foto
        if foto.size > 5 * 1024 * 1024:
            raise forms.ValidationError("La foto inicial no puede superar 5 MB. Use una imagen mas liviana.")
        if getattr(foto, "content_type", "") not in {"image/jpeg", "image/png", "image/webp"}:
            raise forms.ValidationError("Utilice una foto JPG, PNG o WebP.")
        return foto

    def clean(self):
        cleaned_data = super().clean()
        cleaned_data["prefijo_telefono"] = normalize_phone_prefix(cleaned_data.get("prefijo_telefono"))
        partes_nombre = [
            cleaned_data.get("primer_nombre"),
            cleaned_data.get("segundo_nombre"),
            cleaned_data.get("primer_apellido"),
            cleaned_data.get("segundo_apellido"),
        ]
        nombre = " ".join(parte.strip() for parte in partes_nombre if parte and parte.strip())
        if nombre:
            cleaned_data["nombre"] = nombre
        if not cleaned_data.get("es_alergico"):
            cleaned_data["alergias"] = ""
        elif not (cleaned_data.get("alergias") or "").strip():
            self.add_error("alergias", "Indica a que es alergico el paciente.")
        return cleaned_data


class ProfesionalSaludForm(BaseClinicaForm):
    class Meta:
        model = ProfesionalSalud
        fields = ["nombre", "especialidad", "colegiacion", "telefono", "activo"]


class ServicioClinicoForm(BaseClinicaForm):
    class Meta:
        model = ServicioClinico
        fields = ["nombre", "categoria", "duracion_minutos", "color_calendario", "precio_referencia", "requiere_consentimiento", "activo"]
        widgets = {"color_calendario": forms.TextInput(attrs={"type": "color"})}


class CitaClinicaForm(BaseClinicaForm):
    HORAS_12 = [
        (f"{hora:02d}:{minuto:02d}", f"{hora:02d}:{minuto:02d}")
        for hora in range(1, 13)
        for minuto in (0, 15, 30, 45)
    ]
    fecha_cita = forms.DateField(
        label="Fecha y hora",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    hora_cita = forms.ChoiceField(label="Hora", required=False, choices=HORAS_12)
    periodo_cita = forms.ChoiceField(
        label="AM / PM", required=False, choices=(("AM", "AM"), ("PM", "PM"))
    )

    class Meta:
        model = CitaClinica
        fields = ["paciente", "profesional", "servicio", "fecha_hora", "estado", "canal", "motivo", "pagada", "cortesia", "virtual", "sala", "observaciones"]

    def __init__(self, *args, empresa=None, usuario=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        if not (empresa and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES):
            self.fields.pop("virtual", None)
        self.usuario = usuario
        self._paciente_original_id = self.instance.paciente_id
        self.instance._restriccion_usuario = usuario
        if empresa:
            self.instance.empresa = empresa
        self.fields["paciente"].widget = PacienteCitaSelect(
            usuario=usuario, empresa=empresa, original_id=self._paciente_original_id,
        )
        if empresa:
            asegurar_profesionales_agenda_base(empresa)
            self.fields["paciente"].queryset = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["profesional"].queryset = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["servicio"].queryset = ServicioClinico.objects.filter(empresa=empresa, activo=True).order_by("nombre")
        else:
            self.fields["paciente"].queryset = Paciente.objects.none()
            self.fields["profesional"].queryset = ProfesionalSalud.objects.none()
            self.fields["servicio"].queryset = ServicioClinico.objects.none()
        self.fields["profesional"].required = False
        self.fields["servicio"].required = False
        self.fields["pagada"].label = "Cita pagada"
        self.fields["cortesia"].label = "Cita de cortesía"
        self.fields.pop("fecha_hora")
        if self.instance and self.instance.pk and self.instance.fecha_hora:
            fecha_local = timezone.localtime(self.instance.fecha_hora)
            hora_12 = fecha_local.hour % 12 or 12
            valor_hora = f"{hora_12:02d}:{fecha_local.minute:02d}"
            if valor_hora not in dict(self.HORAS_12):
                self.fields["hora_cita"].choices = [*self.HORAS_12, (valor_hora, valor_hora)]
            self.initial.update({
                "fecha_cita": fecha_local.date(),
                "hora_cita": valor_hora,
                "periodo_cita": "PM" if fecha_local.hour >= 12 else "AM",
            })
        self.order_fields([
            "paciente", "profesional", "servicio", "fecha_cita", "hora_cita",
            "periodo_cita", "estado", "canal", "motivo", "pagada", "cortesia", "virtual", "sala", "observaciones",
        ])

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("pagada") and cleaned_data.get("cortesia"):
            self.add_error(
                "cortesia",
                "Una cita de cortesía no puede marcarse también como pagada.",
            )
        fecha = cleaned_data.get("fecha_cita")
        hora_texto = cleaned_data.get("hora_cita")
        periodo = cleaned_data.get("periodo_cita")
        fecha_hora_anterior = (self.data.get("fecha_hora") or "").strip()
        if not all((fecha, hora_texto, periodo)) and fecha_hora_anterior:
            try:
                fecha_hora = datetime.strptime(fecha_hora_anterior, "%Y-%m-%dT%H:%M")
                cleaned_data["fecha_hora_compuesta"] = timezone.make_aware(fecha_hora)
                return cleaned_data
            except ValueError:
                pass
        if not fecha:
            self.add_error("fecha_cita", "Selecciona la fecha de la cita.")
        if not hora_texto:
            self.add_error("hora_cita", "Selecciona la hora de la cita.")
        if not periodo:
            self.add_error("periodo_cita", "Selecciona AM o PM.")
        if not all((fecha, hora_texto, periodo)):
            return cleaned_data
        hora_12, minuto = (int(parte) for parte in hora_texto.split(":"))
        hora_24 = hora_12 % 12 + (12 if periodo == "PM" else 0)
        fecha_hora = datetime.combine(fecha, datetime.min.time()).replace(hour=hora_24, minute=minuto)
        cleaned_data["fecha_hora_compuesta"] = timezone.make_aware(fecha_hora)
        return cleaned_data

    def save(self, commit=True):
        cita = super().save(commit=False)
        cita.fecha_hora = self.cleaned_data["fecha_hora_compuesta"]
        if commit:
            cita.save()
        return cita


class TratamientoPacienteForm(BaseClinicaForm):
    autoria_automatica = True

    class Meta:
        model = TratamientoPaciente
        fields = ["paciente", "servicio", "nombre", "fecha_inicio", "fecha_fin_estimada", "estado", "objetivo", "plan_clinico", "monto_estimado"]
        widgets = {
            "fecha_inicio": forms.DateInput(attrs={"type": "date"}),
            "fecha_fin_estimada": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        if empresa:
            self.fields["paciente"].queryset = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["servicio"].queryset = ServicioClinico.objects.filter(empresa=empresa, activo=True).order_by("nombre")
        else:
            self.fields["paciente"].queryset = Paciente.objects.none()
            self.fields["servicio"].queryset = ServicioClinico.objects.none()
        self.fields["servicio"].required = False


class PlanTratamientoPacienteForm(BaseClinicaForm):
    class Meta:
        model = PlanTratamientoPaciente
        fields = ["texto"]
        labels = {"texto": "Plan actual"}
        widgets = {
            "texto": forms.Textarea(
                attrs={
                    "rows": 8,
                    "placeholder": (
                        "Escriba indicaciones, tratamientos, cuidados o instrucciones "
                        "para el equipo clínico."
                    ),
                }
            ),
        }

    def clean_texto(self):
        texto = (self.cleaned_data.get("texto") or "").strip()
        if not texto:
            raise forms.ValidationError("Escriba el plan antes de guardarlo.")
        return texto


class AntecedenteAdicionalPacienteForm(BaseClinicaForm):
    class Meta:
        model = AntecedenteAdicionalPaciente
        fields = ["contenido"]
        labels = {"contenido": "Antecedentes adicionales"}
        widgets = {
            "contenido": forms.Textarea(
                attrs={
                    "rows": 8,
                    "placeholder": (
                        "Escriba antecedentes, observaciones o información clínica "
                        "relevante que no esté contemplada en los campos anteriores."
                    ),
                }
            ),
        }

    def clean_contenido(self):
        return (self.cleaned_data.get("contenido") or "").strip()


class ExpedienteEventoForm(BaseClinicaForm):
    autoria_automatica = True

    class Meta:
        model = ExpedienteEvento
        fields = ["paciente", "cita", "tratamiento", "tipo", "fecha", "titulo", "descripcion", "diagnostico", "plan", "signos_vitales"]
        widgets = {
            "fecha": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, *args, empresa=None, paciente=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        if empresa:
            pacientes = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            if paciente:
                pacientes = pacientes.filter(id=paciente.id)
            self.fields["paciente"].queryset = pacientes
            self.fields["cita"].queryset = CitaClinica.objects.filter(empresa=empresa).order_by("-fecha_hora")
            self.fields["tratamiento"].queryset = TratamientoPaciente.objects.filter(empresa=empresa).order_by("-fecha_inicio")
        else:
            self.fields["paciente"].queryset = Paciente.objects.none()
            self.fields["cita"].queryset = CitaClinica.objects.none()
            self.fields["tratamiento"].queryset = TratamientoPaciente.objects.none()
        self.fields["cita"].required = False
        self.fields["tratamiento"].required = False


class PacienteFotoEvolucionForm(BaseClinicaForm):
    class Meta:
        model = PacienteFotoEvolucion
        fields = ["tipo", "titulo", "descripcion", "fecha", "imagen", "video"]
        widgets = {
            "fecha": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "imagen": forms.ClearableFileInput(attrs={"accept": "image/*"}),
            "video": forms.ClearableFileInput(attrs={"accept": "video/mp4,video/webm,video/quicktime,.mp4,.mov,.webm"}),
        }
        labels = {
            "imagen": "Foto de evolucion",
            "video": "Video de evolucion",
        }
        help_texts = {
            "imagen": "Use JPG, PNG o WebP. Puede dejarlo vacio si subira video.",
            "video": "Use MP4, MOV o WebM. Puede dejarlo vacio si subira foto.",
        }

    def clean_imagen(self):
        imagen = self.cleaned_data.get("imagen")
        if imagen and imagen.size > 10 * 1024 * 1024:
            raise forms.ValidationError("La foto no puede superar 10 MB.")
        if imagen and getattr(imagen, "content_type", "") not in {"image/jpeg", "image/png", "image/webp"}:
            raise forms.ValidationError("Utilice una foto JPG, PNG o WebP.")
        return imagen

    def clean_video(self):
        video = self.cleaned_data.get("video")
        if video and video.size > 120 * 1024 * 1024:
            raise forms.ValidationError("El video no puede superar 120 MB.")
        tipos_permitidos = {"video/mp4", "video/webm", "video/quicktime", "video/x-msvideo"}
        if video and getattr(video, "content_type", "") not in tipos_permitidos:
            raise forms.ValidationError("Utilice un video MP4, MOV o WebM.")
        return video

    def clean(self):
        cleaned_data = super().clean()
        imagen = cleaned_data.get("imagen")
        video = cleaned_data.get("video")
        if not imagen and not video:
            raise forms.ValidationError("Suba una foto o un video para registrar la evolucion.")
        if imagen and video:
            raise forms.ValidationError("Suba solo una foto o solo un video por registro para mantener el historial ordenado.")
        return cleaned_data


class PlanConsentimientoPDFForm(BaseClinicaForm):
    class Meta:
        model = ConsentimientoClinico
        fields = ["titulo", "version", "firmado_por", "fecha_firma", "estado", "archivo"]
        widgets = {
            "fecha_firma": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "archivo": forms.ClearableFileInput(attrs={"accept": "application/pdf,.pdf"}),
        }
        labels = {
            "titulo": "Tipo de plan / consentimiento",
            "archivo": "PDF firmado",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["archivo"].required = True
        self.fields["fecha_firma"].required = False
        self.fields["firmado_por"].required = False
        self.fields["version"].help_text = "Ejemplo: 1.0, 2026-07 o version interna del documento."

    def clean_archivo(self):
        archivo = self.cleaned_data.get("archivo")
        if archivo and archivo.size > 15 * 1024 * 1024:
            raise forms.ValidationError("El PDF no puede superar 15 MB.")
        if archivo and getattr(archivo, "content_type", "") not in {"application/pdf", "application/x-pdf"}:
            raise forms.ValidationError("Solo se permiten archivos PDF.")
        return archivo


class ExamenPacienteForm(BaseClinicaForm):
    MAX_ARCHIVO_MB = 50

    class Meta:
        model = ExamenPaciente
        fields = ["titulo", "tipo", "fecha_examen", "laboratorio", "descripcion", "archivo"]
        widgets = {
            "fecha_examen": forms.DateInput(attrs={"type": "date"}),
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            "archivo": forms.ClearableFileInput(attrs={"accept": "application/pdf,image/*,.pdf,.jpg,.jpeg,.png,.webp"}),
        }
        labels = {
            "titulo": "Nombre del examen",
            "fecha_examen": "Fecha del examen",
            "laboratorio": "Laboratorio / centro",
            "archivo": "PDF o foto del examen",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["archivo"].required = True
        self.fields["archivo"].help_text = (
            f"Puede subir PDF o imagen JPG, PNG o WebP. Tamano maximo: {self.MAX_ARCHIVO_MB} MB."
        )

    def clean_archivo(self):
        archivo = self.cleaned_data.get("archivo")
        if archivo and archivo.size > self.MAX_ARCHIVO_MB * 1024 * 1024:
            raise forms.ValidationError(f"El archivo no puede superar {self.MAX_ARCHIVO_MB} MB.")
        permitidos = {"application/pdf", "application/x-pdf", "image/jpeg", "image/png", "image/webp"}
        if archivo and getattr(archivo, "content_type", "") not in permitidos:
            raise forms.ValidationError("Solo se permiten PDF o imagenes JPG, PNG o WebP.")
        return archivo


class DocumentoClinicoPacienteForm(BaseClinicaForm):
    MAX_ARCHIVO_MB = 50
    LABELS_POR_CATEGORIA = {
        "laboratorio": {
            "titulo": "Nombre del resultado / solicitud",
            "entidad": "Laboratorio / centro",
            "archivo": "PDF o foto del resultado",
        },
        "radiologico": {
            "titulo": "Nombre del estudio radiologico",
            "entidad": "Centro de imagenologia",
            "archivo": "PDF o foto del estudio",
        },
        "documento": {
            "titulo": "Nombre del documento",
            "entidad": "Origen / area",
            "archivo": "Archivo del documento",
        },
        "remision": {
            "titulo": "Remision o contraremision",
            "entidad": "Centro o profesional externo",
            "archivo": "Archivo de remision",
        },
        "detalle_remision": {
            "titulo": "Detalle de remision",
            "entidad": "Institucion / referencia",
            "archivo": "Archivo de seguimiento",
        },
    }

    class Meta:
        model = DocumentoClinicoPaciente
        fields = ["titulo", "fecha_documento", "entidad", "descripcion", "archivo"]
        widgets = {
            "fecha_documento": forms.DateInput(attrs={"type": "date"}),
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            "archivo": forms.ClearableFileInput(
                attrs={"accept": "application/pdf,image/*,.pdf,.jpg,.jpeg,.png,.webp,.doc,.docx"}
            ),
        }
        labels = {
            "titulo": "Nombre del documento",
            "fecha_documento": "Fecha del documento",
            "entidad": "Origen / centro",
            "descripcion": "Descripcion o notas",
            "archivo": "Archivo",
        }

    def __init__(self, *args, categoria=None, **kwargs):
        super().__init__(*args, **kwargs)
        labels = self.LABELS_POR_CATEGORIA.get(categoria or "", {})
        for campo, label in labels.items():
            self.fields[campo].label = label
        self.fields["archivo"].required = True
        self.fields["archivo"].help_text = (
            f"Puede subir PDF, imagen JPG/PNG/WebP o documento Word. Tamano maximo: {self.MAX_ARCHIVO_MB} MB."
        )

    def clean_archivo(self):
        archivo = self.cleaned_data.get("archivo")
        if archivo and archivo.size > self.MAX_ARCHIVO_MB * 1024 * 1024:
            raise forms.ValidationError(f"El archivo no puede superar {self.MAX_ARCHIVO_MB} MB.")
        if archivo:
            nombre = (archivo.name or "").lower()
            extensiones = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".doc", ".docx")
            if not nombre.endswith(extensiones):
                raise forms.ValidationError("Solo se permiten PDF, imagenes JPG/PNG/WebP o documentos Word.")
        return archivo


class IncapacidadClinicaForm(BaseClinicaForm):
    autoria_automatica = True

    class Meta:
        model = DocumentoClinicoPaciente
        fields = ["titulo", "fecha_documento", "fecha_inicio", "fecha_fin", "dias", "descripcion", "archivo"]
        widgets = {
            "fecha_documento": forms.DateInput(attrs={"type": "date"}),
            "fecha_inicio": forms.DateInput(attrs={"type": "date"}),
            "fecha_fin": forms.DateInput(attrs={"type": "date"}),
            "descripcion": forms.Textarea(attrs={"rows": 6, "placeholder": "Diagnostico, motivo clinico, reposo indicado e indicaciones generales."}),
            "archivo": forms.ClearableFileInput(attrs={"accept": "application/pdf,image/*,.pdf,.jpg,.jpeg,.png,.webp"}),
        }
        labels = {
            "titulo": "Titulo del certificado",
            "fecha_documento": "Fecha de emision",
            "fecha_inicio": "Inicio de incapacidad",
            "fecha_fin": "Fin de incapacidad",
            "dias": "Dias indicados",
            "descripcion": "Motivo e indicaciones",
            "archivo": "Adjunto firmado (opcional)",
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields["archivo"].required = False
        self.fields["titulo"].initial = self.fields["titulo"].initial or "Incapacidad medica"

    def clean(self):
        cleaned_data = super().clean()
        inicio = cleaned_data.get("fecha_inicio")
        fin = cleaned_data.get("fecha_fin")
        dias = cleaned_data.get("dias")
        if inicio and fin:
            if fin < inicio:
                raise forms.ValidationError("La fecha final no puede ser anterior a la fecha inicial.")
            if not dias:
                cleaned_data["dias"] = (fin - inicio).days + 1
        return cleaned_data


class RecetaMedicaForm(BaseClinicaForm):
    autoria_automatica = True

    class Meta:
        model = RecetaMedica
        fields = ["fecha", "diagnostico", "productos", "indicaciones", "observaciones", "manuales"]
        widgets = {
            "fecha": forms.DateInput(attrs={"type": "date"}),
            "diagnostico": forms.TextInput(attrs={"placeholder": "Diagnóstico o motivo clínico"}),
            "indicaciones": forms.Textarea(attrs={"rows": 4, "placeholder": "Indicaciones generales para el paciente"}),
            "observaciones": forms.Textarea(attrs={"rows": 3, "placeholder": "Observaciones adicionales de la receta"}),
            "manuales": forms.CheckboxSelectMultiple(),
        }
        labels = {
            "indicaciones": "Indicaciones generales",
            "manuales": "Adjuntar manual",
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop("empresa", None)
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields["productos"].required = False
        self.fields["indicaciones"].required = False
        self.fields["manuales"].required = False
        self.fields["manuales"].queryset = ManualReceta.objects.none()
        self.fields["manuales"].help_text = "Opcional. Puede seleccionar uno o varios PDF activos."
        if empresa:
            self.fields["productos"].queryset = productos_disponibles_receta(empresa).order_by("nombre")
            if manuales_pdf_habilitados(empresa):
                self.fields["manuales"].queryset = ManualReceta.objects.filter(empresa=empresa, activo=True).order_by("titulo")
        self.fields["productos"].widget.attrs.update({"size": "8"})


class ManualRecetaForm(BaseClinicaForm):
    MAX_ARCHIVO_MB = 20

    class Meta:
        model = ManualReceta
        fields = ["titulo", "descripcion", "archivo", "activo"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 4, "placeholder": "Descripción opcional del instructivo"}),
            "archivo": forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
        }
        labels = {
            "titulo": "Nombre o título",
            "archivo": "Archivo PDF",
            "activo": "Disponible para adjuntar en recetas",
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields["archivo"].required = not bool(self.instance and self.instance.pk)
        self.fields["archivo"].help_text = (
            f"Solo PDF, máximo {self.MAX_ARCHIVO_MB} MB. Al editar puede conservar el archivo actual."
        )

    def clean_archivo(self):
        archivo = self.cleaned_data.get("archivo")
        if not archivo:
            return archivo
        if not hasattr(archivo, "content_type"):
            return archivo
        if archivo.size > self.MAX_ARCHIVO_MB * 1024 * 1024:
            raise forms.ValidationError(f"El PDF no puede superar {self.MAX_ARCHIVO_MB} MB.")
        if not (archivo.name or "").lower().endswith(".pdf"):
            raise forms.ValidationError("Solo se permiten archivos PDF.")
        content_type = getattr(archivo, "content_type", "")
        if content_type and content_type not in {"application/pdf", "application/x-pdf"}:
            raise forms.ValidationError("Solo se permiten archivos PDF.")
        encabezado = archivo.read(5)
        archivo.seek(0)
        if encabezado != b"%PDF-":
            raise forms.ValidationError("El archivo no contiene un PDF válido.")
        return archivo


class PlantillaRecetaForm(BaseClinicaForm):
    class Meta:
        model = PlantillaReceta
        fields = ["nombre", "diagnostico", "indicaciones_generales", "observaciones", "activa"]
        widgets = {
            "nombre": forms.TextInput(attrs={"placeholder": "Ejemplo: Control postoperatorio"}),
            "diagnostico": forms.TextInput(attrs={"placeholder": "Diagnóstico sugerido (opcional)"}),
            "indicaciones_generales": forms.Textarea(attrs={"rows": 4, "placeholder": "Indicaciones generales que se cargarán al usar la plantilla"}),
            "observaciones": forms.Textarea(attrs={"rows": 3, "placeholder": "Observaciones predeterminadas"}),
        }
        labels = {
            "indicaciones_generales": "Indicaciones generales",
            "activa": "Plantilla disponible para usar",
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fields["indicaciones_generales"].required = False


CAPILAR_FORMULARIO = [
    ("capilar_hallazgos_tricologicos", "Hallazgos tricológicos", [
        ("caida_activa", "Caída capilar activa"),
        ("hair_pull_positivo", "Hair pull test positivo"),
        ("disminucion_densidad", "Disminución de densidad capilar"),
        ("miniaturizacion_folicular", "Miniaturización folicular"),
        ("variacion_grosor", "Variación en el grosor del cabello"),
        ("finos_quebradizos", "Cabellos finos / quebradizos"),
        ("recrecimiento_corto", "Cabellos cortos en recrecimiento"),
        ("seborrea_descamacion", "Seborrea / descamación"),
        ("eritema_irritacion", "Eritema o irritación del cuero cabelludo"),
        ("foliculitis", "Foliculitis"),
        ("alopecia_cicatricial", "Signos de alopecia cicatricial"),
        ("donante_adecuada", "Área donante adecuada"),
        ("donante_disminuida", "Área donante disminuida"),
    ], True),
    ("capilar_distribucion_tricologica", "Distribución", [
        ("frontal", "Frontal"),
        ("frontotemporal", "Frontotemporal"),
        ("vertice", "Vértice"),
        ("central", "Central"),
        ("difusa", "Difusa"),
    ], True),
    ("capilar_patron_clinico", "Patrón clínico", [
        ("androgenetico", "Androgenético"),
        ("efluvio_telogeno", "Efluvio telógeno"),
        ("areata", "Areata"),
        ("otro", "Otro"),
    ], True),
    ("capilar_motivo", "Motivo de consulta - ¿Que le preocupa principalmente?", [
        ("caida_excesiva", "Caida excesiva del cabello"), ("adelgazamiento", "Adelgazamiento del cabello"),
        ("perdida_densidad", "Perdida de densidad"), ("cejas", "Perdida de cejas"),
        ("barba", "Perdida de barba"), ("picazon", "Picazon del cuero cabelludo"),
        ("grasa", "Exceso de grasa"),
    ], True),
    ("capilar_tipo_caida", "La caida es", [("gradual", "Gradual"), ("repentina", "Repentina"), ("intermitente", "Intermitente"), ("constante", "Constante")], False),
    ("capilar_familiares", "Antecedentes familiares - ¿Tiene familiares con alopecia?", [
        ("padre", "Padre"), ("madre", "Madre"), ("abuelo_paterno", "Abuelo paterno"), ("abuelo_materno", "Abuelo materno"), ("hermanos", "Hermanos"), ("ninguno", "Ninguno"),
    ], True),
    ("capilar_areas", "Areas afectadas", [
        ("entradas", "Entradas"), ("linea_frontal", "Linea frontal"), ("temporal", "Region temporal"), ("coronilla", "Coronilla"), ("superior", "Parte superior"), ("todo", "Todo el cuero cabelludo"), ("cejas", "Cejas"), ("barba", "Barba"),
    ], True),
    ("capilar_tratamientos_previos", "Tratamientos capilares previos - ¿Cuales?", [
        ("minoxidil", "Minoxidil"), ("finasteride", "Finasteride"), ("dutasteride", "Dutasteride"), ("prp", "PRP Capilar"), ("mesoterapia", "Mesoterapia Capilar"), ("exosomas", "Exosomas"), ("laser", "Laser Capilar"), ("vitaminas", "Vitaminas capilares"), ("shampoo", "Shampoo anticaida"), ("suplementos", "Suplementos nutricionales"), ("trasplante", "Trasplante capilar"),
    ], True),
    ("capilar_antecedentes_medicos", "Antecedentes medicos", [
        ("hipertension", "Hipertension"), ("diabetes", "Diabetes"), ("hipotiroidismo", "Hipotiroidismo"), ("hipertiroidismo", "Hipertiroidismo"), ("anemia", "Anemia"), ("lupus", "Lupus"), ("psoriasis", "Psoriasis"), ("dermatitis", "Dermatitis"), ("ansiedad", "Ansiedad"), ("depresion", "Depresion"), ("sop", "SOP"), ("ninguna", "Ninguna"),
    ], True),
    ("capilar_medicamentos", "Medicamentos actuales", [
        ("anticonceptivos", "Anticonceptivos"), ("hormonas", "Hormonas"), ("finasteride", "Finasteride"), ("dutasteride", "Dutasteride"), ("minoxidil_oral", "Minoxidil oral"), ("minoxidil_topico", "Minoxidil topico"), ("multivitaminicos", "Multivitaminicos"), ("ozempic", "Ozempic"), ("mounjaro", "Mounjaro"), ("ninguno", "Ninguno"),
    ], True),
]

MEDICINA_ESTETICA_FORMULARIO = [
    ("estetica_motivo", "Motivo de consulta (puede marcar más de una opción)", [
        ("rejuvenecimiento_facial", "Rejuvenecimiento facial"),
        ("prevencion_envejecimiento", "Prevención del envejecimiento"),
        ("arrugas", "Arrugas o líneas de expresión"),
        ("flacidez_facial", "Flacidez facial"),
        ("volumen_facial", "Pérdida de volumen facial"),
        ("labios", "Aumento de labios"),
        ("rinomodelacion", "Rinomodelación"),
        ("mandibula_menton", "Definición de mandíbula y mentón"),
        ("ojeras", "Ojeras"),
        ("manchas_faciales", "Manchas faciales"),
        ("melasma", "Melasma"),
        ("acne", "Acné activo"),
        ("cicatrices_acne", "Cicatrices de acné"),
        ("poros_dilatados", "Poros dilatados"),
        ("piel_grasa", "Piel grasa"),
        ("piel_seca_deshidratada", "Piel seca o deshidratada"),
        ("rosacea", "Rosácea"),
        ("enrojecimiento_facial", "Enrojecimiento facial"),
        ("textura_irregular", "Textura irregular de la piel"),
        ("luminosidad_piel", "Luminosidad de la piel"),
        ("cuello_escote", "Rejuvenecimiento de cuello y escote"),
        ("papada", "Papada"),
        ("celulitis", "Celulitis"),
        ("flacidez_corporal", "Flacidez corporal"),
        ("estrias", "Estrías"),
        ("cicatrices_corporales", "Cicatrices corporales"),
        ("hiperhidrosis", "Hiperhidrosis (sudoración excesiva)"),
        ("alopecia", "Alopecia / caída del cabello"),
        ("rejuvenecimiento_intimo", "Rejuvenecimiento íntimo femenino"),
    ], True),
    ("estetica_tratamientos_previos", "Antecedentes de tratamientos esteticos", [
        ("botox", "Botox"), ("acido_hialuronico", "Acido hialuronico"), ("bioestimuladores", "Bioestimuladores de colageno"), ("hilos", "Hilos tensores"), ("prp_facial", "PRP facial"), ("prp_capilar", "PRP capilar"), ("mesoterapia_facial", "Mesoterapia facial"), ("mesoterapia_corporal", "Mesoterapia corporal"), ("mesoterapia_capilar", "Mesoterapia capilar"), ("dermapen", "Dermapen"), ("microneedling", "Microneedling"), ("peelings", "Peelings quimicos"), ("hydrafacial", "Hydrafacial"), ("radiofrecuencia", "Radiofrecuencia"), ("rf_microagujas", "Radiofrecuencia con microagujas"), ("ipl", "IPL"), ("laser_co2", "Laser CO2"), ("hollywood_peel", "Hollywood Peel"), ("depilacion_laser", "Depilacion laser"), ("criolipolisis", "Criolipolisis"), ("exilis", "Exilis"), ("hifem", "HIFEM / Emsculpt"), ("sueroterapia", "Sueroterapia intravenosa"), ("trasplante_capilar", "Trasplante capilar"),
    ], True),
    ("estetica_cuidado_piel", "Habitos de cuidado de la piel", [
        ("protector_solar", "Utiliza protector solar diariamente"), ("productos_piel", "Utiliza productos para cuidado de la piel"), ("lavado_1", "Lava rostro 1 vez al dia"), ("lavado_2", "Lava rostro 2 veces al dia"), ("lavado_3", "Lava rostro 3 o mas veces al dia"), ("sol_frecuente", "Se expone frecuentemente al sol"),
    ], True),
    ("estetica_preocupacion_corporal", "Principal preocupacion corporal", [
        ("grasa_localizada", "Grasa localizada"), ("flacidez", "Flacidez"), ("celulitis", "Celulitis"), ("estrias", "Estrias"), ("sobrepeso", "Sobrepeso"), ("retencion_liquidos", "Retencion de liquidos"), ("fibrosis", "Fibrosis postquirurgica"), ("cicatrices", "Cicatrices"), ("asimetria", "Asimetrias corporales"), ("postoperatorio", "Recuperacion postoperatoria"),
    ], True),
    ("estetica_intima_femenina", "Zona intima femenina - motivo de consulta", [
        ("rejuvenecimiento_vaginal", "Rejuvenecimiento vaginal"), ("flacidez_postparto", "Flacidez vaginal postparto"), ("incontinencia", "Incontinencia urinaria leve"), ("sequedad", "Sequedad vaginal"), ("sensibilidad", "Disminucion de sensibilidad sexual"), ("oscurecimiento", "Oscurecimiento intimo"), ("labios_menores", "Hipertrofia de labios menores"), ("labios_mayores", "Perdida de volumen de labios mayores"), ("asimetria", "Asimetria genital"),
    ], True),
    ("estetica_evaluacion_facial", "Evaluacion facial detallada", [
        ("piel_normal", "Piel normal"), ("piel_seca", "Piel seca"), ("piel_grasa", "Piel grasa"), ("piel_mixta", "Piel mixta"), ("piel_sensible", "Piel sensible"), ("melasma", "Melasma"), ("acne_activo", "Acne activo"), ("comedones", "Comedones"), ("rosacea", "Rosacea"), ("lineas_frontales", "Lineas frontales"), ("patas_gallo", "Patas de gallo"), ("papada", "Papada"), ("flacidez_cervical", "Flacidez cervical"),
    ], True),
    ("estetica_plan_recomendado", "Plan recomendado", [
        ("toxina", "Toxina botulinica"), ("acido_hialuronico", "Acido hialuronico"), ("skinbooster", "Skinbooster"), ("bioestimuladores", "Bioestimuladores"), ("hilos", "Hilos tensores"), ("prp_facial", "PRP facial"), ("dermapen", "Dermapen"), ("rf_microagujas", "Matrix Pro RF Microagujas"), ("ipl", "IPL Luminous Light"), ("laser_co2", "Laser CO2 fraccionado"), ("hollywood", "Hollywood Carbon Peel"), ("hydrafacial", "Hydrafacial Elite"), ("exilis_body", "Exilis RF Body"), ("hifem", "Sculpt Body Definition HIFEM"), ("drenaje", "Drenaje linfatico"), ("celulitis", "Tratamiento celulitis"), ("estrias", "Tratamiento estrias"), ("mesoterapia_corporal", "Mesoterapia corporal"), ("sueroterapia", "Sueroterapia IV"), ("prp_capilar", "PRP Capilar"), ("exosomas", "Exosomas"), ("trasplante_capilar", "Trasplante Capilar"), ("radiofrecuencia_vaginal", "Radiofrecuencia vaginal"), ("prp_intimo", "PRP intimo"), ("blanqueamiento_intimo", "Blanqueamiento intimo"),
    ], True),
]

CIRUGIA_PLASTICA_FORMULARIO = [
    ("cirugia_facial", "Cirugía facial de interés", [
        ("blefaroplastia_superior", "Blefaroplastia superior (retirar exceso de piel del párpado superior)"),
        ("blefaroplastia_inferior", "Blefaroplastia inferior (mejorar bolsas u ojeras del párpado inferior)"),
        ("lifting_facial", "Lifting facial (rejuvenecimiento y flacidez del rostro)"),
        ("lifting_cervical", "Lifting cervical (mejorar flacidez del cuello)"),
        ("rinoplastia", "Rinoplastia (cirugía estética o funcional de la nariz)"),
        ("otoplastia", "Otoplastia (corrección de orejas prominentes)"),
        ("bichectomia", "Bichectomía (reducción de bolsas de Bichat en mejillas)"),
        ("mentoplastia", "Mentoplastia (mejorar forma o proyección del mentón)"),
    ], True),
    ("cirugia_mamaria", "Cirugía mamaria de interés", [
        ("aumento_mamario", "Aumento mamario (colocación de implantes o aumento de volumen)"),
        ("levantamiento_mamario", "Levantamiento mamario / mastopexia (elevar y mejorar forma del busto)"),
        ("reduccion_mamaria", "Reducción mamaria (disminuir volumen del busto)"),
        ("recambio_implantes", "Recambio de implantes (cambiar implantes previos)"),
        ("retiro_implantes", "Retiro de implantes (extraer implantes mamarios)"),
        ("ginecomastia", "Ginecomastia (reducción de tejido mamario en hombres)"),
    ], True),
    ("contorno_corporal", "Cirugía Corporal de interés", [
        ("liposuccion", "Liposucción (retirar grasa localizada)"),
        ("lipoescultura", "Lipoescultura (moldear el contorno corporal)"),
        ("abdominoplastia", "Abdominoplastia (retirar exceso de piel y reparar abdomen)"),
        ("lipoabdominoplastia", "Lipoabdominoplastia (liposucción más abdominoplastia)"),
        ("braquioplastia", "Braquioplastia (brazos: retirar flacidez o exceso de piel)"),
        ("musloplastia", "Musloplastia (piernas/muslos: retirar flacidez o exceso de piel)"),
        ("gluteoplastia", "Gluteoplastia (glúteos: mejorar forma o volumen)"),
    ], True),
    ("cirugia_intima", "Cirugía íntima femenina de interés", [
        ("labioplastia", "Labioplastia (mejorar tamaño o forma de labios menores)"),
        ("rejuvenecimiento_vaginal", "Rejuvenecimiento vaginal (mejorar tonicidad o molestias íntimas)"),
        ("monte_venus", "Monte de Venus (mejorar volumen o contorno de la zona suprapúbica)"),
    ], True),
    ("riesgo_quirurgico", "Aspectos importantes para valorar riesgo quirúrgico", [
        ("fumador", "Fuma actualmente"),
        ("anticoagulantes", "Usa anticoagulantes o aspirina"),
        ("diabetes", "Diabetes"),
        ("hipertension", "Hipertensión"),
        ("trombosis", "Antecedente de trombosis"),
        ("cirugia_previa", "Cirugía previa relevante"),
        ("ninguno", "Ninguno / no aplica"),
    ], True),
]

FORMULARIOS_ESTRUCTURADOS = {
    "capilar": CAPILAR_FORMULARIO,
    "cirugia_plastica": CIRUGIA_PLASTICA_FORMULARIO,
    "medicina_estetica": MEDICINA_ESTETICA_FORMULARIO,
}

BITACORA_TIPOS = {"enfermeria", "terapias", "camara_hiperbarica"}

ALOPECIA_HAMILTON_NORWOOD_GRADOS = [
    {"value": "I", "label": "I", "descripcion": "Mínima recesión", "imagen": "clinica/alopecia-hamilton-norwood-i.png"},
    {"value": "II", "label": "II", "descripcion": "Recesión leve", "imagen": "clinica/alopecia-hamilton-norwood-ii.png"},
    {"value": "III", "label": "III", "descripcion": "Recesión frontal", "imagen": "clinica/alopecia-hamilton-norwood-iii.png"},
    {"value": "III_VERTEX", "label": "III Vertex", "descripcion": "Compromiso de vértex", "imagen": "clinica/alopecia-hamilton-norwood-iii-vertex.png"},
    {"value": "IV", "label": "IV", "descripcion": "Pérdida frontal y vértex", "imagen": "clinica/alopecia-hamilton-norwood-iv.png"},
    {"value": "V", "label": "V", "descripcion": "Pérdida extensa frontal y vértex", "imagen": "clinica/alopecia-hamilton-norwood-v.png"},
    {"value": "VI", "label": "VI", "descripcion": "Pérdida avanzada", "imagen": "clinica/alopecia-hamilton-norwood-vi.png"},
    {"value": "VII", "label": "VII", "descripcion": "Pérdida muy avanzada", "imagen": "clinica/alopecia-hamilton-norwood-vii.png"},
]

ALOPECIA_LUDWIG_GRADOS = [
    {"value": "I", "label": "I", "descripcion": "Aclaramiento leve", "imagen": "clinica/alopecia-ludwig-i.png"},
    {"value": "II", "label": "II", "descripcion": "Aclaramiento moderado", "imagen": "clinica/alopecia-ludwig-ii.png"},
    {"value": "III", "label": "III", "descripcion": "Aclaramiento severo", "imagen": "clinica/alopecia-ludwig-iii.png"},
]


FUNCIONES_ORGANICAS_SISTEMAS = [
    ("cabeza", "Cabeza"),
    ("ojos", "Ojos"),
    ("nariz", "Nariz"),
    ("boca", "Boca"),
    ("oidos", "Oídos"),
    ("cuello", "Cuello"),
    ("respiratorio", "Respiratorio"),
    ("cardiovascular", "Cardiovascular"),
    ("gastrointestinal", "Gastrointestinal"),
    ("genitourinario", "Genitourinario"),
    ("extremidades", "Extremidades"),
    ("endocrino", "Endocrino"),
    ("piel", "Piel"),
    ("faneras", "Faneras"),
]

EXAMEN_FISICO_CAMPOS = [
    ("peso", "Peso (kg)"),
    ("estatura", "Estatura (cm)"),
    ("imc", "IMC"),
    ("perimetro_abdominal", "Perímetro abdominal"),
    ("perimetro_cefalico", "Perímetro cefálico"),
    ("temperatura", "Temperatura (°C)"),
    ("frecuencia_cardiaca", "Frecuencia cardiaca (minutos)"),
    ("frecuencia_respiratoria", "Frecuencia respiratoria (minutos)"),
    ("ta_sistolica", "TA sistólica"),
    ("ta_diastolica", "TA diastólica"),
    ("glucometria", "Glucometría"),
    ("saturacion_spo2", "Saturación SpO2"),
]


class EvaluacionClinicaIntegralForm(forms.Form):
    autoria_automatica = True
    fecha_atencion = forms.DateTimeField(
        label="Fecha de evaluación",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    funciones_generales = forms.CharField(
        required=False,
        label="Funciones orgánicas generales (apetito, micción, defecación, sueño)",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    examen_fisico = forms.CharField(
        required=False,
        label="Examen físico",
        widget=forms.Textarea(attrs={"rows": 5}),
    )
    historia_enfermedad_actual = forms.CharField(
        required=False,
        label="Historia de la enfermedad actual",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    diagnostico = forms.CharField(
        required=False,
        label="Diagnóstico",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    plan_tratamiento = forms.CharField(
        required=False,
        label="Plan y tratamiento",
        help_text="Lo escrito aquí se mostrará en Plan y tratamiento al personal autorizado, incluidas las enfermeras.",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    estado = forms.ChoiceField(choices=HistoriaClinicaEspecialidad.ESTADO_CHOICES, initial="borrador")

    def __init__(self, *args, empresa=None, usuario=None, instance=None, seccion=None, **kwargs):
        self.instance = instance
        self.seccion = seccion
        self.usuario = usuario
        super().__init__(*args, **kwargs)
        opciones_revision = [("normal", "Normal"), ("alterada", "Alterada")]
        campos = OrderedDict()
        campos["fecha_atencion"] = self.fields["fecha_atencion"]
        if self.seccion != "examen_fisico":
            campos["funciones_generales"] = self.fields["funciones_generales"]
            for codigo, etiqueta in FUNCIONES_ORGANICAS_SISTEMAS:
                campos[f"funcion_{codigo}"] = forms.ChoiceField(
                    required=True,
                    label=etiqueta,
                    choices=opciones_revision,
                )
                campos[f"funcion_{codigo}_detalle"] = forms.CharField(
                    required=False,
                    label=f"Si hay alteración en {etiqueta.lower()}, explique",
                )
        if self.seccion != "funciones_organicas":
            for codigo, etiqueta in EXAMEN_FISICO_CAMPOS:
                campos[f"examen_{codigo}"] = forms.CharField(required=False, label=etiqueta)
            campos["examen_fisico"] = self.fields["examen_fisico"]
        if self.seccion not in {"funciones_organicas", "examen_fisico"}:
            campos["historia_enfermedad_actual"] = self.fields["historia_enfermedad_actual"]
            campos["diagnostico"] = self.fields["diagnostico"]
            campos["plan_tratamiento"] = self.fields["plan_tratamiento"]
        campos["estado"] = self.fields["estado"]
        self.fields = campos

        if instance and not self.is_bound:
            datos = instance.datos_especialidad if isinstance(instance.datos_especialidad, dict) else {}
            self.initial.update({
                "fecha_atencion": timezone.localtime(instance.fecha_atencion).strftime("%Y-%m-%dT%H:%M"),
                "funciones_generales": datos.get("funciones_generales", ""),
                "examen_fisico": instance.examen_fisico,
                "historia_enfermedad_actual": instance.historia_enfermedad_actual,
                "diagnostico": instance.diagnostico,
                "plan_tratamiento": instance.plan_tratamiento,
                "estado": instance.estado,
            })
            for codigo, _etiqueta in FUNCIONES_ORGANICAS_SISTEMAS:
                funcion = (datos.get("funciones_organicas", {}) or {}).get(codigo, {})
                self.initial[f"funcion_{codigo}"] = funcion.get("estado", "")
                self.initial[f"funcion_{codigo}_detalle"] = funcion.get("detalle", "")
            for codigo, _etiqueta in EXAMEN_FISICO_CAMPOS:
                self.initial[f"examen_{codigo}"] = (datos.get("examen_fisico", {}) or {}).get(codigo, "")

    def datos_estructurados(self):
        return {
            "funciones_generales": self.cleaned_data.get("funciones_generales", ""),
            "funciones_organicas": {
                codigo: {
                    "estado": self.cleaned_data.get(f"funcion_{codigo}", ""),
                    "detalle": self.cleaned_data.get(f"funcion_{codigo}_detalle", ""),
                }
                for codigo, _etiqueta in FUNCIONES_ORGANICAS_SISTEMAS
            },
            "examen_fisico": {
                codigo: self.cleaned_data.get(f"examen_{codigo}", "")
                for codigo, _etiqueta in EXAMEN_FISICO_CAMPOS
            },
        }


class TricopigmentacionForm(forms.Form):
    autoria_automatica = True
    fecha_atencion = forms.DateTimeField(
        label="Fecha de atención",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    numero_sesion = forms.CharField(required=False, label="Número de sesión")
    zona_tratada = forms.CharField(required=False, label="Zona tratada")
    pigmento = forms.CharField(required=False, label="Pigmento / color")
    marca_lote = forms.CharField(required=False, label="Marca y lote")
    tecnica = forms.CharField(required=False, label="Técnica aplicada")
    aguja_cartucho = forms.CharField(required=False, label="Aguja / cartucho")
    evaluacion = forms.CharField(required=False, label="Evaluación y evolución", widget=forms.Textarea(attrs={"rows": 4}))
    procedimiento = forms.CharField(required=False, label="Procedimiento realizado", widget=forms.Textarea(attrs={"rows": 4}))
    indicaciones = forms.CharField(required=False, label="Indicaciones y cuidados", widget=forms.Textarea(attrs={"rows": 4}))
    proxima_sesion = forms.DateField(required=False, label="Próxima sesión", widget=forms.DateInput(attrs={"type": "date"}))
    observaciones = forms.CharField(required=False, label="Observaciones", widget=forms.Textarea(attrs={"rows": 4}))
    historia_enfermedad_actual = forms.CharField(
        required=False,
        label="Historia de la enfermedad actual",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    diagnostico = forms.CharField(
        required=False,
        label="Diagnóstico",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    plan_tratamiento = forms.CharField(
        required=False,
        label="Plan y tratamiento",
        help_text="Lo escrito aquí se mostrará en Plan y tratamiento al personal autorizado, incluidas las enfermeras.",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    estado = forms.ChoiceField(choices=HistoriaClinicaEspecialidad.ESTADO_CHOICES, initial="borrador")

    CAMPOS_DATOS = ["numero_sesion", "zona_tratada", "pigmento", "marca_lote", "tecnica", "aguja_cartucho", "proxima_sesion"]

    def __init__(self, *args, empresa=None, usuario=None, **kwargs):
        self.usuario = usuario
        super().__init__(*args, **kwargs)

    def datos_estructurados(self):
        datos = {campo: self.cleaned_data.get(campo) for campo in self.CAMPOS_DATOS}
        if datos.get("proxima_sesion"):
            datos["proxima_sesion"] = datos["proxima_sesion"].isoformat()
        return datos


class HistoriaClinicaEspecialidadForm(BaseClinicaForm):
    autoria_automatica = True

    @property
    def preguntas_respuestas_base(self):
        return [
            {"campo": self[nombre], "detalle": self[f"{nombre}_otros"]}
            for nombre, *_resto in self.campos_estructurados
            if nombre in self.fields and f"{nombre}_otros" in self.fields
        ]

    editar_respuestas_base = forms.BooleanField(
        required=False,
        label="Editar respuestas guardadas",
        help_text="Actualice las respuestas solo cuando sea necesario. Las atenciones anteriores se conservan.",
    )
    version_respuestas_base = forms.CharField(required=False, widget=forms.HiddenInput())

    CAMPOS_POR_TIPO = {
        "capilar": {
            "motivo_consulta": "Motivo de consulta capilar",
            "antecedentes": "Antecedentes personales y capilares",
            "historia_enfermedad_actual": "Historia de la enfermedad actual capilar",
            "examen_fisico": "Examen fisico capilar / tricologico",
            "evaluacion_clinica": "Evaluacion capilar y hallazgos",
            "analisis_clinico": "Impresion diagnostica capilar",
            "procedimiento": "Procedimiento o tecnica realizada",
            "conducta": "Conducta medica capilar",
            "plan_tratamiento": "Plan capilar",
        },
        "cirugia_plastica": {
            "motivo_consulta": "Motivo y expectativa quirurgica",
            "antecedentes": "Antecedentes medicos y quirurgicos",
            "historia_enfermedad_actual": "Historia de la enfermedad actual / motivo quirurgico",
            "examen_fisico": "Examen fisico preoperatorio",
            "evaluacion_clinica": "Examen fisico y valoracion preoperatoria",
            "analisis_clinico": "Analisis del caso e impresion quirurgica",
            "procedimiento": "Procedimiento propuesto o realizado",
            "conducta": "Conducta quirurgica",
            "plan_tratamiento": "Plan quirurgico y seguimiento",
        },
        "medicina_estetica": {
            "motivo_consulta": "Explique con sus propias palabras que desea mejorar",
            "antecedentes": "Antecedentes esteticos, quirurgicos y medicos relevantes",
            "historia_enfermedad_actual": "Historia de la enfermedad actual estetica",
            "examen_fisico": "Examen fisico / evaluacion objetiva",
            "evaluacion_clinica": "Evaluacion estetica facial/corporal",
            "analisis_clinico": "Analisis estetico e impresion clinica",
            "procedimiento": "Procedimiento recomendado o realizado",
            "conducta": "Conducta medica estetica",
            "plan_tratamiento": "HEA y plan estetico",
        },
        "enfermeria": {
            "observaciones": "Nota de bitacora de enfermeria",
        },
        "terapias": {
            "observaciones": "Nota de bitacora de terapias",
        },
        "camara_hiperbarica": {
            "observaciones": "Nota de bitacora de camara hiperbarica",
        },
    }

    class Meta:
        model = HistoriaClinicaEspecialidad
        fields = [
            "fecha_atencion",
            "motivo_consulta",
            "antecedentes",
            "historia_enfermedad_actual",
            "signos_vitales",
            "examen_fisico",
            "evaluacion_clinica",
            "diagnostico",
            "analisis_clinico",
            "procedimiento",
            "conducta",
            "plan_tratamiento",
            "indicaciones",
            "observaciones",
            "notas_privadas_doctor",
            "estado",
        ]
        widgets = {
            "fecha_atencion": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *args, empresa=None, tipo=None, seccion=None, paciente=None,
                 puede_editar_respuestas_base=None, puede_ver_respuestas_base=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.tipo = tipo or getattr(self.instance, "tipo", None)
        self._plan_anterior = self.instance.plan_tratamiento or ""
        self.seccion = seccion
        self.paciente = paciente or getattr(self.instance, "paciente", None)
        from core.clinical_permissions import historial_paciente_limitado

        self.es_bitacora = self.tipo == "enfermeria" or (
            self.tipo == "terapias" and self.usuario and historial_paciente_limitado(self.usuario, empresa)
        )
        self.fields["fecha_atencion"].input_formats = ["%Y-%m-%dT%H:%M"]
        for campo, etiqueta in self.CAMPOS_POR_TIPO.get(self.tipo, {}).items():
            self.fields[campo].label = etiqueta
        if self.es_bitacora:
            for campo in [
                "motivo_consulta", "antecedentes", "historia_enfermedad_actual",
                "signos_vitales", "examen_fisico", "evaluacion_clinica",
                "diagnostico", "analisis_clinico", "procedimiento", "conducta",
                "plan_tratamiento", "indicaciones", "notas_privadas_doctor",
            ]:
                self.fields.pop(campo, None)
            self.fields["observaciones"].widget.attrs.update({
                "rows": 8,
                "placeholder": "Escriba aqui la nota de bitacora. Se guardara con fecha, hora y usuario.",
            })
        self.campos_estructurados = (
            []
            if self.seccion in {"diagnostico", "plan_tratamiento"}
            else FORMULARIOS_ESTRUCTURADOS.get(self.tipo, [])
        )
        self.nombres_respuestas_base = {
            nombre_campo
            for nombre, *_resto in self.campos_estructurados
            for nombre_campo in (nombre, f"{nombre}_otros")
        }
        self.respuestas_base_guardadas = False
        self.puede_editar_respuestas_base = False
        self.puede_ver_respuestas_base = False
        self.resumen_respuestas_base = []
        self._base_respuestas_actual = None
        self._editar_respuestas_base = False
        self._edicion_respuestas_solicitada = False
        self.captura_inicial_desactualizada = False
        self._datos_snapshot = deepcopy(
            self.instance.datos_especialidad
            if self.instance and isinstance(self.instance.datos_especialidad, dict)
            else {}
        )
        datos = self._datos_snapshot
        if self.campos_estructurados:
            self._base_respuestas_actual = obtener_respuestas_base(
                empresa, self.paciente, self.tipo, self.campos_estructurados,
            )
            self.respuestas_base_guardadas = bool(
                self._base_respuestas_actual
                or tiene_respuestas(self._datos_snapshot, self.campos_estructurados)
            )
            self.puede_editar_respuestas_base = (
                puede_editar_respuestas(self.usuario, empresa, self.tipo)
                if puede_editar_respuestas_base is None
                else bool(puede_editar_respuestas_base)
            )
            self.puede_ver_respuestas_base = self.puede_editar_respuestas_base or (
                puede_ver_respuestas(self.usuario, empresa, self.tipo)
                if puede_ver_respuestas_base is None
                else bool(puede_ver_respuestas_base)
            )
            if not self.instance.pk and self._base_respuestas_actual:
                datos = deepcopy(self._base_respuestas_actual.datos)
                datos[BASE_KEY] = deepcopy(self._base_respuestas_actual.metadata)
            self._datos_respuestas_origen = deepcopy(datos)
            self._edicion_respuestas_solicitada = bool(
                self.is_bound and self.fields["editar_respuestas_base"].to_python(
                    self.data.get(self.add_prefix("editar_respuestas_base")),
                )
            )
            self._editar_respuestas_base = (
                not self.respuestas_base_guardadas
                or (self._edicion_respuestas_solicitada and self.puede_editar_respuestas_base)
            )
            self.fields["version_respuestas_base"].initial = firmar_version(
                empresa, self.paciente, self.tipo,
                self._base_respuestas_actual.version if self._base_respuestas_actual else "",
            )
            self.fields["version_respuestas_base"].widget.attrs["data-specialty-baseline-version"] = "1"
            if self.is_bound and self._base_respuestas_actual:
                token_presentado = self.data.get(self.add_prefix("version_respuestas_base"))
                if token_presentado:
                    try:
                        self.captura_inicial_desactualizada = leer_version(
                            token_presentado, empresa, self.paciente, self.tipo,
                        ) == ""
                    except (signing.BadSignature, TypeError, ValueError):
                        pass
            if self.is_bound and not self._editar_respuestas_base and not self.captura_inicial_desactualizada:
                # No confiar en controles ocultos/deshabilitados por el navegador.
                # Se validan y guardan las respuestas persistidas, incluso si el
                # cliente intenta inyectar opciones diferentes o inválidas.
                self.data = self.data.copy()
                for nombre, _etiqueta, opciones, multiple in self.campos_estructurados:
                    permitidos = dict(opciones)
                    datos_visibles = datos if self.puede_ver_respuestas_base else {}
                    valor = datos_visibles.get(nombre)
                    if multiple:
                        valores = valor if isinstance(valor, (list, tuple)) else ([valor] if valor else [])
                        valor = [item for item in valores if item in permitidos]
                    elif valor not in permitidos:
                        valor = ""
                    if multiple and hasattr(self.data, "setlist"):
                        self.data.setlist(self.add_prefix(nombre), valor)
                    else:
                        self.data[self.add_prefix(nombre)] = valor
                    self.data[self.add_prefix(f"{nombre}_otros")] = datos_visibles.get(f"{nombre}_otros", "")
            if self.respuestas_base_guardadas and not self.puede_ver_respuestas_base:
                datos = {}
        else:
            self.fields.pop("editar_respuestas_base", None)
            self.fields.pop("version_respuestas_base", None)
        self.muestra_clasificacion_alopecia = self.tipo == "capilar" and self.seccion not in {"diagnostico", "plan_tratamiento"}
        clasificacion_previa = None
        if self.muestra_clasificacion_alopecia and self.instance and self.instance.pk:
            clasificacion_previa = self.instance.clasificaciones_alopecia.order_by("-fecha", "-id").first()
        if self.muestra_clasificacion_alopecia:
            sexo = getattr(
                self.paciente,
                "sexo_normalizado",
                (getattr(self.paciente, "sexo", "") or "").strip().lower(),
            )
            self.sexo_paciente_original = sexo
            sexo_confirmado = (
                (self.data.get(self.add_prefix("paciente_sexo_confirmado")) or "").strip().lower()
                if self.is_bound
                else ""
            )
            if sexo not in {"femenino", "masculino"}:
                self.fields["paciente_sexo_confirmado"] = forms.ChoiceField(
                    required=True,
                    label="Especifique el sexo del paciente",
                    choices=[
                        ("", "Seleccione una opción"),
                        ("femenino", "Femenino"),
                        ("masculino", "Masculino"),
                    ],
                    widget=forms.RadioSelect(attrs={"class": "alopecia-sex-options"}),
                )
            sexo_para_escala = sexo if sexo in {"femenino", "masculino"} else sexo_confirmado
            escala_inicial = ""
            if sexo_para_escala == "masculino":
                escala_inicial = ClasificacionAlopecia.ESCALA_HAMILTON_NORWOOD
            elif sexo_para_escala == "femenino":
                escala_inicial = ClasificacionAlopecia.ESCALA_LUDWIG
            self.fields["alopecia_escala"] = forms.ChoiceField(
                required=False,
                label="Escala utilizada",
                choices=ClasificacionAlopecia.ESCALA_CHOICES,
                widget=forms.HiddenInput(),
                initial=escala_inicial,
            )
            if sexo not in {"femenino", "masculino"}:
                grados = list(dict.fromkeys([
                    *ClasificacionAlopecia.GRADOS_HAMILTON_NORWOOD,
                    *ClasificacionAlopecia.GRADOS_LUDWIG,
                ]))
            elif escala_inicial == ClasificacionAlopecia.ESCALA_HAMILTON_NORWOOD:
                grados = ClasificacionAlopecia.GRADOS_HAMILTON_NORWOOD
            elif escala_inicial == ClasificacionAlopecia.ESCALA_LUDWIG:
                grados = ClasificacionAlopecia.GRADOS_LUDWIG
            else:
                grados = list(dict.fromkeys([
                    *ClasificacionAlopecia.GRADOS_HAMILTON_NORWOOD,
                    *ClasificacionAlopecia.GRADOS_LUDWIG,
                ]))
            self.fields["alopecia_grado"] = forms.ChoiceField(
                required=False,
                label="Grado actual",
                choices=[(grado, "III Vertex" if grado == "III_VERTEX" else grado) for grado in grados],
                widget=forms.RadioSelect(attrs={"class": "alopecia-grade-options"}),
                initial=(
                    clasificacion_previa.grado
                    if clasificacion_previa and clasificacion_previa.escala == escala_inicial
                    else ""
                ),
            )
            self.escala_alopecia_activa = escala_inicial
        for nombre, etiqueta, opciones, multiple in self.campos_estructurados:
            field_class = forms.MultipleChoiceField if multiple else forms.ChoiceField
            choices = opciones if multiple else [("", "Seleccione una opcion"), *opciones]
            self.fields[nombre] = field_class(
                required=False,
                label=etiqueta,
                choices=choices,
                widget=forms.CheckboxSelectMultiple(attrs={"class": "clinical-check-list"}) if multiple else forms.RadioSelect(attrs={"class": "clinical-check-list"}),
                initial=datos.get(nombre),
            )
            self.fields[f"{nombre}_otros"] = forms.CharField(
                required=False,
                label="Otro:" if nombre == "estetica_motivo" else "Otros / detalle",
                widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Detalle si aplica."}),
                initial=datos.get(f"{nombre}_otros", ""),
            )
            for campo in (nombre, f"{nombre}_otros"):
                self.fields[campo].widget.attrs["data-specialty-baseline-input"] = "1"
            valor_resumen = datos.get(nombre)
            valores_resumen = valor_resumen if isinstance(valor_resumen, (list, tuple)) else ([valor_resumen] if valor_resumen else [])
            texto_resumen = ", ".join(str(dict(opciones).get(item, item)) for item in valores_resumen)
            detalle_resumen = datos.get(f"{nombre}_otros")
            if detalle_resumen:
                texto_resumen = f"{texto_resumen}. {detalle_resumen}" if texto_resumen else str(detalle_resumen)
            if texto_resumen:
                self.resumen_respuestas_base.append({"label": etiqueta, "value": texto_resumen})
        if self.campos_estructurados:
            campos_texto_a_ocultar = [
                "motivo_consulta", "antecedentes",
                "signos_vitales", "examen_fisico", "evaluacion_clinica",
                "analisis_clinico", "procedimiento", "conducta",
                "indicaciones", "observaciones", "notas_privadas_doctor",
            ]
            for campo in campos_texto_a_ocultar:
                self.fields.pop(campo, None)
            self.fields["historia_enfermedad_actual"].label = "Historia de la enfermedad actual"
            self.fields["historia_enfermedad_actual"].widget.attrs.update({
                "rows": 6,
                "placeholder": "Describa la evolución y los hallazgos de esta atención.",
            })
            if "plan_tratamiento" in self.fields:
                self.fields["plan_tratamiento"].label = "Plan y tratamiento"
                self.fields["plan_tratamiento"].widget.attrs.update({
                    "rows": 6,
                    "placeholder": "Escriba el tratamiento, las indicaciones y el seguimiento de esta atención.",
                })
            orden = ["fecha_atencion", "editar_respuestas_base", "version_respuestas_base"]
            if self.muestra_clasificacion_alopecia:
                if "paciente_sexo_confirmado" in self.fields:
                    orden.append("paciente_sexo_confirmado")
                orden.extend(["alopecia_escala", "alopecia_grado"])
            for nombre, *_resto in self.campos_estructurados:
                orden.extend([nombre, f"{nombre}_otros"])
            orden.extend(["historia_enfermedad_actual", "diagnostico", "plan_tratamiento", "estado"])
            self.fields = OrderedDict(
                (nombre, self.fields[nombre])
                for nombre in orden
                if nombre in self.fields
            )
        placeholders = {
            "motivo_consulta": "Resumen breve del motivo principal referido en consulta.",
            "antecedentes": "Antecedentes relevantes tomados del paciente y confirmados por la doctora.",
            "historia_enfermedad_actual": "Campo privado de la doctora: evolución, tiempo, síntomas, tratamientos previos y contexto clínico actual.",
            "signos_vitales": "PA, FC, FR, temperatura, SatO2, peso, talla, IMC u otros datos tomados por enfermería.",
            "examen_fisico": "Campo interno: hallazgos objetivos del examen físico por regiones o área evaluada.",
            "evaluacion_clinica": "Valoración clínica, hallazgos relevantes y correlación con la preconsulta.",
            "diagnostico": "Diagnóstico o diagnósticos clínicos.",
            "analisis_clinico": "Impresión clínica, criterio médico y razonamiento del caso.",
            "procedimiento": "Procedimiento recomendado, realizado o pendiente.",
            "conducta": "Decisión tomada: indicar estudios, programar procedimiento, manejo médico, referir, observar o controlar.",
            "plan_tratamiento": "Plan terapéutico, quirúrgico o estético acordado.",
            "indicaciones": "Indicaciones para el paciente, cuidados, medicamentos, alarmas y seguimiento.",
            "observaciones": "Notas complementarias visibles en esta historia.",
            "notas_privadas_doctor": "Notas privadas internas de la doctora/equipo. No corresponden al formulario público del paciente.",
        }
        labels_generales = {
            "historia_enfermedad_actual": "Historia de la enfermedad actual (privado doctora)",
            "signos_vitales": "Signos vitales / datos de enfermería",
            "examen_fisico": "Examen físico (médico o enfermería)",
            "analisis_clinico": "Análisis clínico / impresión médica",
            "conducta": "Conducta médica",
            "notas_privadas_doctor": "Notas privadas del equipo médico",
        }
        for nombre, etiqueta in labels_generales.items():
            if nombre in self.fields:
                self.fields[nombre].label = etiqueta
        if self.campos_estructurados:
            self.fields["historia_enfermedad_actual"].label = "Historia de la enfermedad actual"
        for nombre, placeholder in placeholders.items():
            if nombre in self.fields:
                self.fields[nombre].widget.attrs.setdefault("placeholder", placeholder)
        for nombre in [
            "motivo_consulta", "antecedentes", "historia_enfermedad_actual",
            "signos_vitales", "examen_fisico", "evaluacion_clinica", "diagnostico",
            "analisis_clinico", "procedimiento", "conducta", "plan_tratamiento",
            "indicaciones", "observaciones", "notas_privadas_doctor",
        ]:
            if nombre in self.fields and self.tipo in FORMULARIOS_ESTRUCTURADOS:
                self.fields[nombre].widget.attrs.setdefault("rows", 3)
        if self.seccion in {"diagnostico", "plan_tratamiento"}:
            campo_clinico = "diagnostico" if self.seccion == "diagnostico" else "plan_tratamiento"
            orden = ["fecha_atencion", campo_clinico, "estado"]
            self.fields = OrderedDict(
                (nombre, self.fields[nombre])
                for nombre in orden
                if nombre in self.fields
            )
        elif self.tipo in {"terapias", "camara_hiperbarica", "terapias_postquirurgicas"} and not self.es_bitacora:
            self.fields = OrderedDict(
                (nombre, self.fields[nombre])
                for nombre in ("fecha_atencion", "historia_enfermedad_actual", "diagnostico", "plan_tratamiento", "estado")
            )
        if self.tipo != "enfermeria":
            if "diagnostico" in self.fields:
                self.fields["diagnostico"].label = "Diagnóstico"
                self.fields["diagnostico"].widget.attrs.update({"rows": 4})
            if "historia_enfermedad_actual" in self.fields:
                self.fields["historia_enfermedad_actual"].label = "Historia de la enfermedad actual"
                self.fields["historia_enfermedad_actual"].widget.attrs.update({"rows": 6})
            if "plan_tratamiento" in self.fields:
                self.fields["plan_tratamiento"].label = "Plan y tratamiento"
                self.fields["plan_tratamiento"].help_text = (
                    "Lo escrito aquí se mostrará en Plan y tratamiento al personal autorizado, incluidas las enfermeras."
                )
                if self.instance.pk and self._plan_anterior.strip() and not (
                    isinstance(self.instance.datos_especialidad, dict) and self.instance.datos_especialidad.get("_plan_compartido") is True
                ):
                    self.fields["plan_tratamiento"].help_text = (
                        "Este registro anterior puede contener historia y plan juntos. Revise y separe la historia privada; "
                        "al actualizar el texto del plan se mostrará en Plan y tratamiento al personal autorizado."
                    )
                self.fields["plan_tratamiento"].widget.attrs.update({"rows": 6})
        if self.instance.pk and self.is_bound and "diagnostico" in self.fields:
            nombre_diagnostico = self.add_prefix("diagnostico")
            if nombre_diagnostico not in self.data:
                # Una pantalla abierta antes de incorporar el cuadro no debe
                # borrar un diagnóstico anterior al guardar otros cambios.
                self.data = self.data.copy()
                self.data[nombre_diagnostico] = self.instance.diagnostico

    def clean(self):
        cleaned_data = super().clean()
        if self.campos_estructurados:
            self._validar_version_respuestas(cleaned_data)
        if self.tipo == "capilar" and "capilar_patron_clinico" in self.fields and self._editar_respuestas_base:
            patrones = cleaned_data.get("capilar_patron_clinico") or []
            detalle_otro = (cleaned_data.get("capilar_patron_clinico_otros") or "").strip()
            if "otro" in patrones and not detalle_otro:
                self.add_error(
                    "capilar_patron_clinico_otros",
                    "Especifique el otro patrón clínico.",
                )
            elif "otro" not in patrones:
                cleaned_data["capilar_patron_clinico_otros"] = ""
        if not self.muestra_clasificacion_alopecia:
            return cleaned_data
        escala = cleaned_data.get("alopecia_escala")
        grado = cleaned_data.get("alopecia_grado")
        sexo = getattr(
            self.paciente,
            "sexo_normalizado",
            (getattr(self.paciente, "sexo", "") or "").strip().lower(),
        )
        sexo_confirmado = cleaned_data.get("paciente_sexo_confirmado")
        if sexo not in {"femenino", "masculino"}:
            sexo = sexo_confirmado or ""
        escala_por_sexo = {
            "femenino": ClasificacionAlopecia.ESCALA_LUDWIG,
            "masculino": ClasificacionAlopecia.ESCALA_HAMILTON_NORWOOD,
        }.get(sexo)
        if escala_por_sexo:
            escala = escala_por_sexo
            cleaned_data["alopecia_escala"] = escala_por_sexo
        if escala and not grado:
            self.add_error("alopecia_grado", "Seleccione el grado actual de alopecia.")
        elif grado and not escala:
            self.add_error("alopecia_escala", "Seleccione la escala utilizada.")
        if escala and grado:
            permitidos = {
                ClasificacionAlopecia.ESCALA_HAMILTON_NORWOOD: ClasificacionAlopecia.GRADOS_HAMILTON_NORWOOD,
                ClasificacionAlopecia.ESCALA_LUDWIG: ClasificacionAlopecia.GRADOS_LUDWIG,
            }
            if grado not in permitidos.get(escala, []):
                self.add_error("alopecia_grado", "El grado no corresponde a la escala seleccionada.")
        return cleaned_data

    def _validar_version_respuestas(self, cleaned_data):
        if self._edicion_respuestas_solicitada and self.respuestas_base_guardadas and not self.puede_editar_respuestas_base:
            self.add_error("editar_respuestas_base", "No tiene permiso para editar las respuestas guardadas.")
            return
        token = cleaned_data.get("version_respuestas_base")
        if not token:
            if self.respuestas_base_guardadas and self._edicion_respuestas_solicitada:
                self.add_error(None, "Vuelva a abrir el formulario antes de editar las respuestas guardadas.")
            return
        try:
            version_vista = leer_version(token, self.empresa, self.paciente, self.tipo)
        except (signing.BadSignature, TypeError, ValueError):
            self.add_error(None, "La versión de las respuestas no es válida. Vuelva a abrir el formulario.")
            return
        actual = obtener_respuestas_base(self.empresa, self.paciente, self.tipo, self.campos_estructurados)
        version_actual = actual.version if actual else ""
        # Una primera captura abierta antes de que otro usuario registrase las
        # respuestas tampoco puede sobrescribir esa versión inadvertidamente.
        if version_actual != version_vista and (self._edicion_respuestas_solicitada or not version_vista):
            self.add_error(None, "Las respuestas guardadas cambiaron en otra atención. Vuelva a abrir el formulario para revisarlas antes de editar.")

    def clasificacion_alopecia_limpia(self):
        if not self.muestra_clasificacion_alopecia:
            return None
        escala = self.cleaned_data.get("alopecia_escala")
        grado = self.cleaned_data.get("alopecia_grado")
        if not escala or not grado:
            return None
        return {"escala": escala, "grado": grado}

    def save(self, commit=True):
        historia = super().save(commit=False)
        if self.campos_estructurados and (self._editar_respuestas_base or not self.instance.pk):
            datos_existentes = self._datos_respuestas_origen
            # Las preguntas u opciones retiradas dejan de mostrarse, pero sus
            # respuestas permanecen intactas al editar un registro historico.
            datos = dict(datos_existentes)
            resumen = []
            for nombre, etiqueta, opciones, multiple in self.campos_estructurados:
                if not self._editar_respuestas_base:
                    break
                valor = self.cleaned_data.get(nombre)
                otros = self.cleaned_data.get(f"{nombre}_otros")
                etiquetas = dict(opciones)
                valor_resumen = valor
                if multiple:
                    seleccion = list(valor or [])
                    valor_anterior = datos_existentes.get(nombre) or []
                    if not isinstance(valor_anterior, (list, tuple)):
                        valor_anterior = [valor_anterior]
                    valores_retirados = [
                        item
                        for item in valor_anterior
                        if item not in etiquetas
                    ]
                    valor = list(dict.fromkeys([*seleccion, *valores_retirados]))
                elif not valor and datos_existentes.get(nombre) not in (None, "", []):
                    valor_anterior = datos_existentes[nombre]
                    if valor_anterior not in etiquetas:
                        valor = valor_anterior
                if valor not in (None, "", []):
                    datos[nombre] = valor
                else:
                    datos.pop(nombre, None)
                if valor_resumen not in (None, "", []):
                    seleccion = valor if isinstance(valor, list) else [valor]
                    resumen.append(f"{etiqueta}: " + ", ".join(
                        etiquetas.get(item, item)
                        for item in seleccion
                        if item in etiquetas
                    ))
                if otros:
                    datos[f"{nombre}_otros"] = otros
                    resumen.append(f"{etiqueta} - otros/detalle: {otros}")
                else:
                    datos.pop(f"{nombre}_otros", None)
            if self._editar_respuestas_base:
                base_actual = self._base_respuestas_actual
                if base_actual and extraer_respuestas(datos) == base_actual.datos:
                    datos[BASE_KEY] = deepcopy(base_actual.metadata)
                elif self.respuestas_base_guardadas or tiene_respuestas(datos, self.campos_estructurados):
                    # Una nota sin respuestas no significa que se haya llenado
                    # el cuestionario. Vaciar expresamente una base existente
                    # sí debe conservar su versión para no revivir datos viejos.
                    datos[BASE_KEY] = nueva_metadata(self.usuario)
            historia.datos_especialidad = datos
            if not historia.evaluacion_clinica:
                historia.evaluacion_clinica = "\n".join(resumen[:12])
        if self.tipo != "enfermeria" and "plan_tratamiento" in self.fields:
            from .specialty_plans import actualizar_plan_compartido

            actualizar_plan_compartido(historia, plan_anterior=self._plan_anterior, nuevo=not historia.pk)
        if commit:
            historia.save()
            self.save_m2m()
        return historia



ANTECEDENTES_PERSONALES_CHOICES = [
    ("no_aplica", "No aplica / no tengo diagnosticos conocidos"),
    ("diabetes", "Diabetes mellitus"),
    ("asma", "Asma bronquial"),
    ("tiroides", "Enfermedad tiroidea"),
    ("hipertension", "Hipertension arterial"),
    ("infarto_cardiaco", "Infarto al corazon"),
    ("evento_cerebral", "Infarto o evento cerebral"),
    ("tromboflebitis", "Tromboflebitis"),
    ("tromboembolia", "Tromboembolia"),
    ("tuberculosis", "Tuberculosis"),
    ("cirrosis", "Cirrosis"),
    ("pancreatitis", "Pancreatitis"),
    ("renal", "Enfermedad renal"),
    ("gastrointestinal", "Enfermedad gastrointestinal"),
    ("cancer", "Cancer"),
    ("ovario_poliquistico", "Sindrome de ovario poliquistico"),
    ("salud_mental", "Condicion psicologica o psiquiatrica"),
    ("hernia", "Hernia abdominal"),
    ("obesidad", "Obesidad"),
    ("otra", "Otra condicion"),
]

MEDICAMENTOS_HABITUALES_CHOICES = [
    ("no_aplica", "No aplica / no tomo medicamentos habituales"),
    ("ibuprofeno", "Ibuprofeno"),
    ("acetaminofen", "Acetaminofen o paracetamol"),
    ("aspirina", "Aspirina"),
    ("esteroides", "Esteroides"),
    ("diclofenaco", "Diclofenaco"),
    ("naproxeno", "Naproxeno"),
    ("vitamina_k", "Vitamina K"),
    ("vitamina_e", "Vitamina E"),
    ("anticonceptivos", "Anticonceptivos orales"),
    ("anticoagulantes", "Anticoagulantes"),
    ("antibioticos", "Antibioticos"),
]

REFERIDO_POR_CHOICES = [
    ("", "Seleccione una opcion"),
    ("facebook", "Facebook"),
    ("instagram", "Instagram"),
    ("x", "X"),
    ("tiktok", "TikTok"),
    ("youtube", "YouTube"),
    ("google", "Google"),
    ("whatsapp", "WhatsApp"),
    ("referencia", "Referencia"),
    ("otro", "Otro"),
    ("no_aplica", "No aplica / no deseo responder"),
]

CODIGO_AREA_CHOICES = [
    ("504", "Honduras (+504)"),
    ("1", "Estados Unidos / Canadá (+1)"),
    ("52", "México (+52)"),
    ("34", "España (+34)"),
    ("502", "Guatemala (+502)"),
    ("503", "El Salvador (+503)"),
    ("505", "Nicaragua (+505)"),
    ("506", "Costa Rica (+506)"),
    ("507", "Panamá (+507)"),
    ("57", "Colombia (+57)"),
]

CODIGO_AREA_CHOICES = PHONE_PREFIX_CHOICES

INFORMANTE_CHOICES = [
    ("yo_mismo", "Yo mismo/a"),
    ("familiar", "Familiar"),
    ("amigo", "Amigo/a"),
    ("menor_edad", "Menor de edad"),
]

DROGAS_RECREATIVAS_CHOICES = [
    ("cocaina", "Cocaina"),
    ("marihuana", "Marihuana"),
    ("crack", "Crack"),
]

ANTECEDENTES_FAMILIARES_CHOICES = [
    ("no_aplica", "No aplica / no conozco antecedentes familiares"),
    ("diabetes", "Diabetes mellitus"),
    ("asma", "Asma bronquial"),
    ("tiroides", "Enfermedad tiroidea"),
    ("hipertension", "Hipertension arterial"),
    ("cardiaco", "Enfermedad cardiaca"),
    ("cerebral", "Evento cerebral"),
    ("trombosis", "Trombosis o tromboembolia"),
    ("renal", "Enfermedad renal"),
    ("cancer", "Cancer"),
    ("obesidad", "Obesidad"),
    ("otra", "Otra condicion familiar"),
]

PROCEDIMIENTOS_GENERALES_GRUPOS = [
    (
        "Cirugia facial",
        [
            ("blefaroplastia_superior", "Blefaroplastia superior (retirar exceso de piel del parpado superior)"),
            ("blefaroplastia_inferior", "Blefaroplastia inferior (mejorar bolsas u ojeras del parpado inferior)"),
            ("lifting_facial", "Lifting facial (rejuvenecimiento del rostro y flacidez facial)"),
            ("lifting_cervical", "Lifting cervical (mejorar flacidez del cuello)"),
            ("rinoplastia", "Rinoplastia (cirugia estetica o funcional de la nariz)"),
            ("otoplastia", "Otoplastia (correccion de orejas prominentes)"),
            ("lip_lift", "Lip Lift (levantamiento del labio superior)"),
            ("bichectomia", "Bichectomia (reduccion de bolsas de Bichat en mejillas)"),
            ("lipoinjerto_facial", "Lipoinjerto facial (relleno con grasa propia)"),
            ("mentoplastia", "Mentoplastia (mejorar forma o proyeccion del menton)"),
        ],
    ),
    (
        "Cirugia mamaria",
        [
            ("aumento_mamario", "Aumento mamario (colocacion de implantes o aumento de volumen)"),
            ("levantamiento_mamario", "Levantamiento mamario / Mastopexia (elevar y mejorar forma del busto)"),
            ("reduccion_mamaria", "Reduccion mamaria (disminuir volumen del busto)"),
            ("recambio_implantes", "Recambio de implantes (cambiar implantes previos)"),
            ("contractura_capsular", "Correccion de contractura capsular (dureza o molestia alrededor del implante)"),
            ("ginecomastia", "Ginecomastia (reduccion de pecho masculino)"),
            ("reconstruccion_mamaria", "Reconstruccion mamaria (reconstruccion posterior a cirugia o enfermedad)"),
        ],
    ),
    (
        "Cirugía Corporal",
        [
            ("liposuccion", "Liposuccion (retirar grasa localizada)"),
            ("liposuccion_hd", "Liposuccion HD (definicion corporal de alta marcacion)"),
            ("lipoescultura", "Lipoescultura (moldear el cuerpo con grasa propia)"),
            ("abdominoplastia", "Abdominoplastia (retirar exceso de piel y mejorar abdomen)"),
            ("lipoabdominoplastia", "Lipoabdominoplastia (liposuccion + abdominoplastia)"),
            ("braquioplastia", "Braquioplastia (brazos: retirar flacidez o exceso de piel)"),
            ("musloplastia", "Musloplastia (piernas/muslos: retirar flacidez o exceso de piel)"),
            ("gluteoplastia", "Gluteoplastia (gluteos: mejorar forma o volumen)"),
            ("lipoinjerto_gluteo", "Lipoinjerto gluteo (aumento de gluteos con grasa propia)"),
            ("mommy_makeover", "Mommy Makeover (combinacion de cirugias post embarazo)"),
        ],
    ),
    (
        "Cirugia intima femenina",
        [
            ("labioplastia", "Labioplastia (mejorar tamano o forma de labios menores)"),
            ("vaginoplastia", "Vaginoplastia (reparacion o estrechamiento vaginal)"),
            ("hoodplasty", "Hoodplasty (mejorar exceso de piel sobre el clitoris)"),
            ("rejuvenecimiento_vaginal", "Rejuvenecimiento vaginal (mejorar firmeza o molestias intimas)"),
        ],
    ),
    (
        "Capilar",
        [
            ("evaluacion_alopecia", "Evaluacion de alopecia (diagnostico de perdida de cabello)"),
            ("prp_capilar", "PRP capilar (plasma rico en plaquetas para estimular cabello)"),
            ("mesoterapia_capilar", "Mesoterapia capilar (microinyecciones nutritivas en cuero cabelludo)"),
            ("trasplante_capilar", "Trasplante capilar (implante de foliculos en areas con perdida)"),
        ],
    ),
    (
        "Medicina Estética",
        [
            ("rejuvenecimiento_facial", "Rejuvenecimiento facial"),
            ("prevencion_envejecimiento", "Prevencion del envejecimiento"),
            ("arrugas_lineas_expresion", "Arrugas o lineas de expresion"),
            ("flacidez_facial", "Flacidez facial"),
            ("perdida_volumen_facial", "Perdida de volumen facial"),
            ("aumento_labios", "Aumento de labios"),
            ("rinomodelacion", "Rinomodelacion"),
            ("definicion_mandibula_menton", "Definicion de mandibula y menton"),
            ("ojeras", "Ojeras"),
            ("manchas_faciales", "Manchas faciales"),
            ("melasma", "Melasma"),
            ("acne_activo", "Acne activo"),
            ("cicatrices_acne", "Cicatrices de acne"),
            ("poros_dilatados", "Poros dilatados"),
            ("piel_grasa", "Piel grasa"),
            ("piel_seca_deshidratada", "Piel seca o deshidratada"),
            ("rosacea", "Rosacea"),
            ("enrojecimiento_facial", "Enrojecimiento facial"),
            ("textura_irregular_piel", "Textura irregular de la piel"),
            ("luminosidad_piel", "Luminosidad de la piel"),
            ("rejuvenecimiento_cuello_escote", "Rejuvenecimiento de cuello y escote"),
            ("papada", "Papada"),
            ("celulitis", "Celulitis"),
            ("flacidez_corporal", "Flacidez corporal"),
            ("estrias", "Estrias"),
            ("cicatrices_corporales", "Cicatrices corporales"),
            ("hiperhidrosis", "Hiperhidrosis (sudoracion excesiva)"),
            ("alopecia_caida_cabello", "Alopecia / caida del cabello"),
            ("rejuvenecimiento_intimo_femenino", "Rejuvenecimiento intimo femenino"),
            ("verse_mas_joven", "Objetivo: verse mas joven"),
            ("mejorar_calidad_piel", "Objetivo: mejorar la calidad de la piel"),
            ("armonizar_rostro", "Objetivo: armonizar el rostro"),
            ("mejorar_autoestima", "Objetivo: mejorar la autoestima"),
            ("prevenir_envejecimiento", "Objetivo: prevenir el envejecimiento"),
            ("corregir_preocupacion_especifica", "Objetivo: corregir una preocupacion especifica"),
            ("mantener_resultados_previos", "Objetivo: mantener resultados previos"),
        ],
    ),
]

MOTIVO_CATEGORIA_CHOICES = [
    *[
        (
            titulo.lower()
            .replace(" ", "_")
            .replace("í", "i")
            .replace("é", "e")
            .replace("á", "a")
            .replace("ó", "o")
            .replace("ú", "u"),
            titulo,
        )
        for titulo, _opciones in PROCEDIMIENTOS_GENERALES_GRUPOS
    ],
]

MOTIVO_CATEGORIA_CHOICES = [
    (
        "medicina_estetica" if etiqueta == "Medicina Estética"
        else "contorno_corporal" if etiqueta == "Cirugía Corporal"
        else valor,
        etiqueta,
    )
    for valor, etiqueta in MOTIVO_CATEGORIA_CHOICES
]
MOTIVO_CATEGORIA_CHOICES.extend([
    ("camara_hiperbarica", "Camara hiperbarica"),
])
MOTIVO_CATEGORIA_CHOICES.append(("no_aplica", "No aplica / no estoy seguro todavia"))

def _codigo_grupo_procedimiento(titulo):
    if titulo == "Medicina Estética":
        return "medicina_estetica"
    if titulo == "Cirugía Corporal":
        return "contorno_corporal"
    return (
        titulo.lower()
        .replace(" ", "_")
        .replace("/", "")
        .replace("Ã­", "i")
        .replace("Ã©", "e")
        .replace("Ã¡", "a")
        .replace("Ã³", "o")
        .replace("Ãº", "u")
    )


PROCEDIMIENTOS_GENERALES_CHOICES = [
    opcion
    for titulo, opciones in PROCEDIMIENTOS_GENERALES_GRUPOS
    for opcion in [*opciones, (f"no_aplica_{_codigo_grupo_procedimiento(titulo)}", "No aplica / solo deseo valoracion")]
]

ALERGIAS_GENERALES_CHOICES = [
    ("no_aplica", "No aplica"),
    ("medicamentos", "Medicamentos"),
    ("penicilina", "Penicilina u otros antibioticos"),
    ("aines", "Antiinflamatorios / analgesicos"),
    ("latex", "Latex"),
    ("yodo", "Yodo"),
    ("mariscos", "Mariscos"),
    ("mani_nueces", "Mani, nueces u otros frutos secos"),
    ("lacteos", "Leche o derivados lacteos"),
    ("huevo", "Huevo"),
    ("soya", "Soya"),
    ("alimentos", "Otros alimentos"),
    ("adhesivos", "Adhesivos"),
    ("ninguna", "Ninguna"),
]

MEDICAMENTOS_ACTUALES_CHOICES = [
    ("no_aplica", "No aplica"),
    ("aspirina", "Aspirina"),
    ("clopidogrel", "Clopidogrel"),
    ("warfarina", "Warfarina"),
    ("rivaroxaban", "Rivaroxaban"),
    ("apixaban", "Apixaban"),
    ("anticonceptivos", "Anticonceptivos"),
    ("terapia_hormonal", "Terapia hormonal"),
    ("corticoides", "Corticoides"),
    ("antidepresivos", "Antidepresivos"),
    ("multivitaminicos", "Multivitaminicos"),
    ("ozempic", "Ozempic (Semaglutide)"),
    ("wegovy", "Wegovy"),
    ("mounjaro", "Mounjaro (Tirzepatide)"),
    ("saxenda", "Saxenda"),
    ("ninguno", "Ninguno"),
]

RIESGO_TROMBOEMBOLICO_CHOICES = [
    ("no_aplica", "No aplica"),
    ("trombosis_venosa_profunda", "Trombosis venosa profunda"),
    ("embolia_pulmonar", "Embolia pulmonar"),
    ("trombofilia", "Trombofilia"),
    ("abortos_recurrentes", "Abortos recurrentes"),
    ("varices_severas", "Varices severas"),
    ("historia_familiar_trombosis", "Historia familiar de trombosis"),
    ("ninguno", "Ninguno"),
]

FRECUENCIA_CHOICES = [
    ("nunca", "Nunca"),
    ("ocasional", "Ocasional"),
    ("frecuente", "Frecuente"),
]

SI_NO_CHOICES = [("si", "Si"), ("no", "No")]

DECISION_CIRUGIA_CHOICES = [
    ("usted", "Usted"),
    ("pareja", "Pareja"),
    ("familia", "Familia"),
    ("redes_sociales", "Redes sociales"),
]

CONSUMO_RIESGO_CHOICES = [
    ("no_aplica", "No aplica"),
    ("tabaco", "Tabaco / cigarrillo"),
    ("vape", "Vapeador"),
    ("alcohol", "Alcohol"),
    ("marihuana", "Marihuana"),
    ("cocaina", "Cocaina"),
    ("crack", "Crack"),
    ("ninguno", "Ninguno"),
]

PSICOLOGICA_CHOICES = [
    ("ansiedad", "Ansiedad"),
    ("depresion", "Depresion"),
    ("ninguna", "Ninguno"),
    ("otros", "Otros"),
]

PSICOLOGICA_HISTORICA_CHOICES = [
    *PSICOLOGICA_CHOICES,
    ("no_aplica", "No aplica"),
    ("tratamiento_psicologico", "Recibe o ha recibido tratamiento psicologico"),
    ("tratamiento_psiquiatrico", "Recibe o ha recibido tratamiento psiquiatrico"),
    ("autoestima", "Busca sentirse mejor consigo mismo/a"),
    ("perfeccion", "Siente que busca perfeccion absoluta"),
    ("presion_externa", "Siente presion de otra persona para operarse"),
]


class PreconsultaClinicaPublicaForm(forms.ModelForm):
    # Sólo respuestas clínicas de texto admiten la respuesta explícita «No aplica».
    # No se usa para formatos administrativos (correo, fecha, teléfono, etc.).
    CAMPOS_NO_APLICA_CLINICOS = frozenset({
        "motivo_consulta", "funciones_detalle", "revision_sistemas_detalle",
        "antecedentes_hospitalarios_detalle", "diagnostico_medico_detalle",
        "alergias_detalle", "medicamentos_detalle", "antecedentes_familiares_detalle",
        "habitos", "antecedentes_infecciosos", "historia_mejorar",
        "historia_tiempo_preocupacion", "historia_tratamientos_previos", "historia_expectativas",
        "quirurgicos_detalle", "consumo_riesgo_detalle", "riesgo_tromboembolico_otros",
        "gine_menarca", "gine_gestas", "gine_partos", "gine_cesareas", "gine_abortos",
        "gine_ultima_menstruacion", "decision_cirugia_otros", "evaluacion_psicologica_detalle",
        "examen_peso", "examen_talla", "examen_imc", "examen_pa", "examen_fc", "examen_sato2",
        "procedimientos_interes_otros",
    })
    FUNCIONES_ORGANICAS_CAMPOS = [
        ("funcion_apetito", "Apetito"),
        ("funcion_sueno", "Sueño"),
        ("funcion_sed", "Sed"),
        ("funcion_miccion", "Micción"),
        ("funcion_evacuaciones", "Evacuaciones"),
    ]
    FUNCION_CHOICES = [("normal", "Normal"), ("alterada", "Alterada")]

    foto_perfil = forms.FileField(
        required=False,
        label="Fotografía del paciente",
        help_text="Puede tomarla con la cámara o seleccionar una imagen del dispositivo.",
        widget=forms.ClearableFileInput(attrs={
            "accept": "image/jpeg,image/png,image/webp",
            "class": "photo-file-input",
        }),
    )
    nombres = forms.CharField(max_length=170, label="Primer y segundo nombre")
    apellidos = forms.CharField(max_length=170, label="Primer y segundo apellido")
    primer_nombre = forms.CharField(max_length=80, required=False, widget=forms.HiddenInput())
    segundo_nombre = forms.CharField(max_length=80, required=False, widget=forms.HiddenInput())
    primer_apellido = forms.CharField(max_length=80, required=False, widget=forms.HiddenInput())
    segundo_apellido = forms.CharField(max_length=80, required=False, widget=forms.HiddenInput())
    tipo_id = forms.ChoiceField(choices=Paciente.TIPO_ID_CHOICES, required=False, initial="cc", label="Tipo de documento")
    identidad = forms.CharField(max_length=30, label="Número de documento")
    fecha_nacimiento = forms.DateField(label="Fecha de nacimiento", widget=forms.DateInput(attrs={"type": "date"}))
    sexo = forms.ChoiceField(
        label="Sexo",
        choices=[
            ("", "Seleccione una opcion"),
            ("femenino", "Femenino"),
            ("masculino", "Masculino"),
        ],
    )
    estado_civil = forms.ChoiceField(label="Estado civil", choices=[("", "Seleccione una opcion"), *Paciente.ESTADO_CIVIL_CHOICES])
    correo = forms.EmailField(required=False, label="Correo electronico")
    telefono_codigo_area = forms.ChoiceField(
        required=False,
        choices=CODIGO_AREA_CHOICES,
        initial="504",
        label="Codigo de area",
    )
    telefono = forms.CharField(max_length=30, label="Telefono o WhatsApp")
    direccion = forms.CharField(required=False, label="Lugar de residencia", widget=forms.Textarea(attrs={"rows": 2}))
    lugar_nacimiento = forms.CharField(max_length=160, required=False, label="Lugar de nacimiento")
    ocupacion = forms.CharField(max_length=160, required=False, label="Profesion u ocupacion")
    lugar_trabajo = forms.CharField(max_length=180, required=False, label="Lugar de trabajo")
    informante = forms.ChoiceField(
        choices=INFORMANTE_CHOICES,
        initial="yo_mismo",
        label="Persona que proporciona la informacion",
    )
    informante_detalle = forms.CharField(
        max_length=180,
        required=False,
        label="Nombre de la persona que proporciona la informacion",
        help_text="Completar cuando la informacion la proporciona un familiar, amigo o encargado de un menor de edad.",
    )
    contacto_emergencia_completo = forms.CharField(
        max_length=220,
        required=False,
        label="Nombre y numero de contacto de emergencia",
        help_text="Ejemplo: Maria Perez - 9999-9999",
    )
    contacto_emergencia = forms.CharField(max_length=180, required=False, widget=forms.HiddenInput())
    telefono_emergencia = forms.CharField(max_length=30, required=False, widget=forms.HiddenInput())
    referido_por = forms.ChoiceField(required=True, choices=REFERIDO_POR_CHOICES, label="Como conocio la clinica")
    referido_por_detalle = forms.CharField(
        max_length=180,
        required=False,
        label="Quien lo refirio",
        help_text="Solo complete este campo si selecciono Referencia.",
    )
    diagnostico_medico = forms.ChoiceField(
        required=True,
        choices=SI_NO_CHOICES,
        widget=forms.RadioSelect,
        label="Condiciones diagnosticadas por un médico",
    )
    diagnostico_medico_detalle = forms.CharField(
        required=False,
        label="Detalle de las condiciones diagnosticadas",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    alergias_respuesta = forms.ChoiceField(
        required=True,
        choices=SI_NO_CHOICES,
        widget=forms.RadioSelect,
        label="¿Tiene alergias?",
    )
    alergias_detalle = forms.CharField(
        required=False,
        label="¿Cuáles alergias?",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    medicamentos_respuesta = forms.ChoiceField(
        required=True,
        choices=SI_NO_CHOICES,
        widget=forms.RadioSelect,
        label="¿Usa medicamentos de forma habitual?",
    )
    medicamentos_detalle = forms.CharField(
        required=False,
        label="¿Cuáles medicamentos usa habitualmente?",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    antecedentes_familiares = forms.MultipleChoiceField(
        required=False,
        choices=ANTECEDENTES_FAMILIARES_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Antecedentes familiares",
    )
    procedimientos_interes = forms.MultipleChoiceField(
        required=False,
        choices=PROCEDIMIENTOS_GENERALES_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Que procedimiento desea realizarse",
    )
    motivo_categoria = forms.MultipleChoiceField(
        required=True,
        choices=MOTIVO_CATEGORIA_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Motivo principal de consulta",
        help_text="Seleccione el área principal para mostrar las opciones correspondientes.",
    )
    funcion_apetito = forms.ChoiceField(required=True, choices=FUNCION_CHOICES, widget=forms.RadioSelect, label="Apetito")
    funcion_sueno = forms.ChoiceField(required=True, choices=FUNCION_CHOICES, widget=forms.RadioSelect, label="Sueño")
    funcion_sed = forms.ChoiceField(required=True, choices=FUNCION_CHOICES, widget=forms.RadioSelect, label="Sed")
    funcion_miccion = forms.ChoiceField(required=True, choices=FUNCION_CHOICES, widget=forms.RadioSelect, label="Micción")
    funcion_evacuaciones = forms.ChoiceField(required=True, choices=FUNCION_CHOICES, widget=forms.RadioSelect, label="Evacuaciones")
    procedimientos_interes_otros = forms.CharField(
        required=False,
        label="Otros procedimientos",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Especifique otro procedimiento o area de interes."}),
    )
    historia_mejorar = forms.CharField(required=False, label="Que le gustaria mejorar", widget=forms.Textarea(attrs={"rows": 2}))
    historia_tiempo_preocupacion = forms.CharField(required=False, label="Cuanto tiempo tiene esta preocupacion", widget=forms.Textarea(attrs={"rows": 2}))
    historia_tratamientos_previos = forms.CharField(required=False, label="Tratamientos previos", widget=forms.Textarea(attrs={"rows": 2}))
    historia_expectativas = forms.CharField(required=False, label="Expectativas del procedimiento", widget=forms.Textarea(attrs={"rows": 2}))
    quirurgicos_operado = forms.MultipleChoiceField(
        required=False,
        choices=SI_NO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Ha sido operado anteriormente",
    )
    quirurgicos_detalle = forms.CharField(required=False, label="Detalle cirugias previas, plasticas u otras", widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Indique año, procedimiento, lugar y si tuvo alguna complicacion."}))
    antecedentes_hospitalarios = forms.MultipleChoiceField(
        required=True,
        choices=SI_NO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="He tenido hospitalizaciones, accidentes, fracturas o cirugias previas",
    )
    consumo_riesgo = forms.MultipleChoiceField(
        required=False,
        choices=SI_NO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Habitos de riesgo o consumo actual",
    )
    consumo_riesgo_detalle = forms.CharField(required=False, label="Indique qué consume", widget=forms.Textarea(attrs={"rows": 2}))
    dieta = forms.MultipleChoiceField(
        required=False,
        choices=SI_NO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="¿Hace dieta?",
    )
    ejercicio = forms.MultipleChoiceField(
        required=False,
        choices=SI_NO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Ejercicio o actividad fisica",
    )
    riesgo_tromboembolico = forms.MultipleChoiceField(
        required=False,
        choices=RIESGO_TROMBOEMBOLICO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Riesgo tromboembolico",
    )
    riesgo_tromboembolico_otros = forms.CharField(required=False, label="Otros riesgos tromboembolicos", widget=forms.Textarea(attrs={"rows": 2}))
    gine_menarca = forms.CharField(required=False, label="Menarca (edad de su primera menstruacion)")
    gine_gestas = forms.CharField(required=False, label="Gestas (cuantas veces ha estado embarazada)")
    gine_partos = forms.CharField(required=False, label="Partos (partos vaginales)")
    gine_cesareas = forms.CharField(required=False, label="Cesareas (nacimientos por cesarea)")
    gine_abortos = forms.CharField(required=False, label="Abortos (perdidas o interrupciones del embarazo)")
    gine_ultima_menstruacion = forms.CharField(required=False, label="Ultima menstruacion (fecha aproximada)")
    gine_embarazada = forms.MultipleChoiceField(required=False, choices=SI_NO_CHOICES, widget=forms.CheckboxSelectMultiple, label="Esta embarazada")
    gine_lactancia = forms.MultipleChoiceField(required=False, choices=SI_NO_CHOICES, widget=forms.CheckboxSelectMultiple, label="Lactancia")
    gine_mamografia = forms.MultipleChoiceField(required=False, choices=SI_NO_CHOICES, widget=forms.CheckboxSelectMultiple, label="Ha tenido mamografia o ultrasonido mamario")
    gine_mamografia_fecha = forms.DateField(required=False, label="Fecha de la ultima mamografia o ultrasonido", widget=forms.DateInput(attrs={"type": "date"}))
    decision_cirugia = forms.MultipleChoiceField(required=False, choices=DECISION_CIRUGIA_CHOICES, widget=forms.CheckboxSelectMultiple, label="Quien tomo la decision de operarse")
    decision_cirugia_otros = forms.CharField(required=False, label="Otros en decision de cirugia")
    evaluacion_psicologica = forms.MultipleChoiceField(
        required=False,
        choices=PSICOLOGICA_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label="Evaluacion psicologica y emocional",
    )
    evaluacion_psicologica_detalle = forms.CharField(
        required=False,
        label="Especifique otros",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    examen_peso = forms.CharField(required=False, label="Peso (kg)")
    examen_talla = forms.CharField(required=False, label="Talla (cm)")
    examen_imc = forms.CharField(required=False, label="IMC")
    examen_pa = forms.CharField(required=False, label="PA")
    examen_fc = forms.CharField(required=False, label="FC")
    examen_sato2 = forms.CharField(required=False, label="SatO2")
    consentimiento_datos = forms.BooleanField(
        required=True,
        label="Confirmo que la informacion es correcta y autorizo su uso para mi atencion medica.",
    )
    CHECKBOX_DEFAULTS = {
        "motivo_categoria": ["no_aplica"],
        "antecedentes_familiares": ["no_aplica"],
        "antecedentes_hospitalarios": ["no"],
        "quirurgicos_operado": ["no"],
        "consumo_riesgo": ["no"],
        "dieta": ["no"],
        "ejercicio": ["no"],
        "riesgo_tromboembolico": ["ninguno"],
        "evaluacion_psicologica": ["ninguna"],
    }
    TEXT_DEFAULTS = {
        "procedimientos_interes_otros": "No aplica",
        "antecedentes_infecciosos": "No aplica",
        "antecedentes_hospitalarios_detalle": "No aplica",
        "quirurgicos_detalle": "No aplica",
        "antecedentes_familiares_detalle": "No aplica",
        "riesgo_tromboembolico_otros": "No aplica",
    }

    class Meta:
        model = PreconsultaClinica
        fields = [
            "nombres", "apellidos", "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
            "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "telefono_codigo_area", "telefono",
            "direccion", "lugar_nacimiento", "ocupacion", "lugar_trabajo",
            "informante", "informante_detalle", "contacto_emergencia_completo", "contacto_emergencia", "telefono_emergencia",
            "referido_por", "referido_por_detalle",
            "motivo_categoria", "procedimientos_interes", "procedimientos_interes_otros",
            "motivo_consulta", "funciones_organicas", "funciones_detalle",
            "funcion_apetito", "funcion_sueno", "funcion_sed", "funcion_miccion", "funcion_evacuaciones",
            "revision_sistemas",
            "revision_sistemas_detalle", "antecedentes_hospitalarios",
            "antecedentes_hospitalarios_detalle", "diagnostico_medico", "diagnostico_medico_detalle",
            "alergias_respuesta", "alergias_detalle", "medicamentos_respuesta", "medicamentos_detalle",
            "antecedentes_familiares",
            "antecedentes_familiares_detalle", "dieta", "ejercicio", "habitos",
            "antecedentes_infecciosos", "historia_mejorar", "historia_tiempo_preocupacion",
            "historia_tratamientos_previos", "historia_expectativas",
            "quirurgicos_operado", "quirurgicos_detalle", "riesgo_tromboembolico",
            "consumo_riesgo", "consumo_riesgo_detalle", "riesgo_tromboembolico_otros", "gine_menarca", "gine_gestas", "gine_partos",
            "gine_cesareas", "gine_abortos", "gine_ultima_menstruacion", "gine_embarazada",
            "gine_lactancia", "gine_mamografia", "gine_mamografia_fecha", "decision_cirugia",
            "decision_cirugia_otros", "evaluacion_psicologica", "evaluacion_psicologica_detalle",
            "examen_peso", "examen_talla", "examen_imc",
            "examen_pa", "examen_fc", "examen_sato2", "consentimiento_datos",
        ]
        widgets = {
            "motivo_consulta": forms.Textarea(attrs={"rows": 3, "placeholder": "Cuentenos brevemente que desea consultar o que procedimiento le interesa."}),
            "funciones_detalle": forms.Textarea(attrs={"rows": 2}),
            "revision_sistemas": forms.RadioSelect,
            "revision_sistemas_detalle": forms.Textarea(attrs={"rows": 2}),
            "antecedentes_hospitalarios_detalle": forms.Textarea(attrs={"rows": 3}),
            "antecedentes_familiares_detalle": forms.Textarea(attrs={"rows": 3}),
            "dieta": forms.Textarea(attrs={"rows": 2}),
            "ejercicio": forms.Textarea(attrs={"rows": 2}),
            "habitos": forms.Textarea(attrs={"rows": 2}),
            "antecedentes_infecciosos": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "motivo_consulta": "Motivo principal de consulta",
            "funciones_organicas": "Funciones organicas generales: apetito, sueno, sed, miccion y evacuaciones",
            "funciones_detalle": "Explique cualquier alteracion",
            "revision_sistemas": "Revision general de organos y sistemas",
            "revision_sistemas_detalle": "Explique sintomas o alteraciones",
            "antecedentes_hospitalarios": "He tenido hospitalizaciones, accidentes, fracturas o cirugias previas",
            "antecedentes_hospitalarios_detalle": "Detalle fechas, lugar, motivo, procedimiento y si hubo complicaciones",
            "antecedentes_familiares_detalle": "Indique familiar cercano y condicion",
            "dieta": "Dieta o alimentacion habitual",
            "ejercicio": "Ejercicio o actividad fisica",
            "habitos": "Otros habitos no patologicos",
            "antecedentes_infecciosos": "Enfermedades infecciosas previas, incluido COVID-19",
        }

    CAMPOS_PASOS_INICIALES = {
        "nombres", "apellidos", "primer_nombre", "segundo_nombre",
        "primer_apellido", "segundo_apellido", "tipo_id", "identidad", "fecha_nacimiento",
        "sexo", "estado_civil", "correo", "telefono_codigo_area", "telefono",
        "direccion", "lugar_nacimiento", "ocupacion", "lugar_trabajo",
        "informante", "informante_detalle", "contacto_emergencia_completo",
        "contacto_emergencia", "telefono_emergencia", "referido_por",
        "referido_por_detalle", "motivo_categoria", "procedimientos_interes",
        "procedimientos_interes_otros",
    }

    def __init__(
        self,
        *args,
        paciente=None,
        empresa=None,
        modo_basico_paciente_nuevo=False,
        omitir_pasos_iniciales=False,
        sin_datos_previos=False,
        formulario_paciente_existente=False,
        negativas_explicitas=False,
        **kwargs,
    ):
        self.negativas_explicitas = bool(negativas_explicitas and not modo_basico_paciente_nuevo)
        self.paciente = paciente
        self.empresa = empresa or getattr(paciente, "empresa", None)
        self.modo_basico_paciente_nuevo = modo_basico_paciente_nuevo
        self.formulario_paciente_existente = formulario_paciente_existente
        self.omitir_pasos_iniciales = omitir_pasos_iniciales or formulario_paciente_existente
        self.sin_datos_previos = sin_datos_previos
        super().__init__(*args, **kwargs)
        if self.formulario_paciente_existente and paciente:
            self.fields["motivo_consulta"].label = "Motivo de consulta"
            self.fields["motivo_consulta"].widget.attrs["placeholder"] = (
                "Explique con sus propias palabras por qué agendó su cita."
            )
        self._valores_modelo_historicos = {}
        if self.sin_datos_previos:
            self.initial.clear()
        else:
            self._valores_modelo_historicos = {
                campo: getattr(self.instance, campo, "")
                for campo in [
                    "funciones_organicas", "funciones_detalle", "dieta", "ejercicio",
                    "alergias", "medicamentos_habituales_detalle", "antecedentes_infecciosos",
                    "antecedentes_familiares_detalle",
                ]
            }
        if paciente is None:
            self.fields["foto_perfil"].required = False
            self.fields["foto_perfil"].help_text = (
                "Opcional. Si la camara o la foto falla, puede enviar el formulario y la fotografia se completa en recepcion."
            )
        if paciente and not self.sin_datos_previos and (not self.is_bound or self.omitir_pasos_iniciales):
            for campo in [
                "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
                "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "direccion",
                "lugar_nacimiento", "ocupacion", "contacto_emergencia", "telefono_emergencia",
            ]:
                self.fields[campo].initial = getattr(paciente, campo, None)
            self.fields["telefono_codigo_area"].initial = (paciente.prefijo_telefono or "504").replace("Honduras (+504)", "504")
            self.fields["nombres"].initial = " ".join(
                parte for parte in [paciente.primer_nombre, paciente.segundo_nombre] if parte
            ) or paciente.nombre
            self.fields["apellidos"].initial = " ".join(
                parte for parte in [paciente.primer_apellido, paciente.segundo_apellido] if parte
            )
            self.fields["contacto_emergencia_completo"].initial = " - ".join(
                parte for parte in [paciente.contacto_emergencia, paciente.telefono_emergencia] if parte
            )
            self.fields["telefono"].initial = paciente.whatsapp or paciente.telefono
        self.fields["telefono"].widget.attrs.update({
            "inputmode": "tel",
            "placeholder": "Ejemplo: 9999-9999",
        })
        datos_generales = (
            self.instance.datos_generales
            if not self.sin_datos_previos and self.instance and isinstance(self.instance.datos_generales, dict)
            else {}
        )
        formulario_general = datos_generales.get("formulario_general", {}) or {}
        if datos_generales and (not self.is_bound or self.omitir_pasos_iniciales):
            for campo, valor in datos_generales.items():
                if (
                    campo in self.fields
                    and campo != "formulario_general"
                    and self.fields[campo].initial in (None, "", [])
                ):
                    self.fields[campo].initial = valor
        if formulario_general and (not self.is_bound or self.omitir_pasos_iniciales):
            for campo, valor in formulario_general.items():
                if campo in self.fields:
                    if campo == "motivo_categoria" and isinstance(valor, str):
                        valor = [valor]
                    self.fields[campo].initial = valor
        if not self.is_bound and not self.modo_basico_paciente_nuevo and not self.sin_datos_previos:
            estado_funciones = self.instance.funciones_organicas if self.instance else ""
            for campo, _etiqueta in self.FUNCIONES_ORGANICAS_CAMPOS:
                if not formulario_general.get(campo):
                    self.fields[campo].initial = estado_funciones if estado_funciones in {"normal", "alterada"} else "normal"

            antecedentes_previos = self.instance.antecedentes_personales if self.instance else []
            if not formulario_general.get("diagnostico_medico"):
                self.fields["diagnostico_medico"].initial = "si" if antecedentes_previos and antecedentes_previos != ["no_aplica"] else "no"
            if not formulario_general.get("diagnostico_medico_detalle") and self.instance:
                self.fields["diagnostico_medico_detalle"].initial = self.instance.antecedentes_personales_detalle
            respuesta_combinada = formulario_general.get("alergias_medicamentos")
            detalle_combinado = formulario_general.get("alergias_medicamentos_detalle", "")
            alergias_detalle = (
                formulario_general.get("alergias_detalle")
                or (self.instance.alergias if self.instance else "")
                or (getattr(self.paciente, "alergias", "") if self.paciente else "")
                or detalle_combinado
            )
            medicamentos_detalle = (
                formulario_general.get("medicamentos_detalle")
                or (self.instance.medicamentos_habituales_detalle if self.instance else "")
                or (getattr(self.paciente, "medicamentos_actuales", "") if self.paciente else "")
                or detalle_combinado
            )
            for respuesta, detalle, valor_detalle in [
                ("alergias_respuesta", "alergias_detalle", alergias_detalle),
                ("medicamentos_respuesta", "medicamentos_detalle", medicamentos_detalle),
            ]:
                tiene_detalle = bool(
                    valor_detalle
                    and str(valor_detalle).strip().lower() not in {"no", "no aplica", "ninguna", "ninguno"}
                )
                self.fields[respuesta].initial = (
                    formulario_general.get(respuesta)
                    or ("si" if tiene_detalle else respuesta_combinada)
                    or "no"
                )
                self.fields[detalle].initial = valor_detalle if tiene_detalle else ""

            valores_si_no = {
                "consumo_riesgo": formulario_general.get("consumo_riesgo"),
                "dieta": self.instance.dieta if self.instance else "",
                "ejercicio": self.instance.ejercicio if self.instance else "",
            }
            for campo, valor in valores_si_no.items():
                if formulario_general.get(campo) in (["si"], ["no"]):
                    continue
                if isinstance(valor, list):
                    respuesta = "no" if not valor or set(valor) <= {"no", "ninguno", "no_aplica"} else "si"
                else:
                    respuesta = "no" if not valor or str(valor).strip().lower() in {"no", "no aplica", "ninguno"} else "si"
                self.fields[campo].initial = [respuesta]

            psicologica_previa = formulario_general.get("evaluacion_psicologica") or []
            compatibles = [valor for valor in psicologica_previa if valor in dict(PSICOLOGICA_CHOICES)]
            self.fields["evaluacion_psicologica"].initial = compatibles or ["ninguna"]

        for campo in [
            "motivo_categoria", "funciones_organicas", "antecedentes_familiares",
            "antecedentes_hospitalarios", "quirurgicos_operado",
            "consumo_riesgo", "dieta", "ejercicio", "riesgo_tromboembolico", "gine_embarazada", "gine_lactancia", "gine_mamografia",
            "decision_cirugia", "evaluacion_psicologica",
        ]:
            if campo in self.fields:
                self.fields[campo].widget.attrs["class"] = "animated-check-list"
        for campo in [
            "motivo_categoria", "funciones_organicas", "antecedentes_familiares",
            "antecedentes_hospitalarios", "quirurgicos_operado", "consumo_riesgo", "dieta", "ejercicio", "riesgo_tromboembolico",
            "evaluacion_psicologica",
        ]:
            if campo in self.fields:
                self.fields[campo].required = False
        for campo in [
            "funciones_organicas", "funciones_detalle", "procedimientos_interes_otros",
            "diagnostico_medico_detalle", "alergias_detalle", "medicamentos_detalle",
            "antecedentes_infecciosos", "antecedentes_hospitalarios_detalle",
            "quirurgicos_detalle", "consumo_riesgo_detalle",
            "antecedentes_familiares_detalle", "riesgo_tromboembolico_otros",
            "evaluacion_psicologica_detalle",
        ]:
            if campo in self.fields:
                self.fields[campo].required = False
        if self.modo_basico_paciente_nuevo:
            campos_paciente_nuevo = {
                "foto_perfil",
                "nombres", "apellidos", "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
                "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "telefono_codigo_area", "telefono",
                "direccion", "lugar_nacimiento", "ocupacion", "lugar_trabajo",
                "informante", "informante_detalle", "contacto_emergencia_completo", "contacto_emergencia", "telefono_emergencia",
                "referido_por", "referido_por_detalle", "consentimiento_datos",
                "motivo_categoria", "procedimientos_interes", "procedimientos_interes_otros",
            }
            # El flujo corto solo recopila los tres pasos administrativos.
            # Quitar los campos clinicos evita que Django valide como opciones
            # nuevas los textos historicos guardados por formularios anteriores.
            # Al no formar parte de cleaned_data, ModelForm conserva esos valores
            # en la instancia y el segundo formulario puede completarlos despues.
            self._meta = copy(self._meta)
            self._meta.fields = [
                campo for campo in self._meta.fields
                if campo in campos_paciente_nuevo
            ]
            for campo in list(self.fields):
                if campo not in campos_paciente_nuevo:
                    self.fields.pop(campo)
            self.fields["foto_perfil"].required = False
            self.fields["consentimiento_datos"].required = False
            self.fields["motivo_categoria"].required = True
        if self.formulario_paciente_existente and paciente:
            self.initial["sexo"] = (
                paciente.sexo if paciente.sexo in dict(self.fields["sexo"].choices) else ""
            )
        if self.omitir_pasos_iniciales:
            for campo in self.CAMPOS_PASOS_INICIALES:
                if campo in self.fields:
                    self.fields[campo].required = False
                    respuesta_anterior_enviada = (
                        self.formulario_paciente_existente and self.is_bound and campo != "sexo"
                        and self.add_prefix(campo) in self.data
                    )
                    self.fields[campo].disabled = not respuesta_anterior_enviada
        self._campos_no_aplica = set()
        for nombre in self.CAMPOS_NO_APLICA_CLINICOS:
            campo = self.fields.get(nombre)
            if not isinstance(campo, forms.CharField) or campo.required or campo.disabled:
                continue
            marcador = self.add_prefix(f"no_aplica_{nombre}")
            campo.widget.attrs["data-no-aplica-name"] = marcador
            valores = self.data.getlist(marcador) if hasattr(self.data, "getlist") else [self.data.get(marcador)]
            if self.is_bound and valores == ["1"]:
                self._campos_no_aplica.add(nombre)
                campo.widget.attrs["data-no-aplica-selected"] = "true"
        configurar_documento_formulario(self)
        if self.negativas_explicitas:
            # Incluso un enlace sin precarga conserva las respuestas antiguas
            # de controles retirados o cuya estructura acaba de cambiar.
            for nombre in (
                "funciones_organicas", "funciones_detalle", "dieta", "ejercicio",
                "alergias", "medicamentos_habituales_detalle",
                "antecedentes_infecciosos", "antecedentes_familiares_detalle",
            ):
                self._valores_modelo_historicos[nombre] = getattr(self.instance, nombre, "")
            from .preconsulta_negativas import configurar_negativas
            configurar_negativas(self)

    @property
    def campos_administrativos_reintento(self):
        campos = {"errores": [], "conservar": []}
        if not self.formulario_paciente_existente or not self.is_bound:
            return campos
        for nombre in self.fields:
            if nombre == "sexo" or nombre not in self.CAMPOS_PASOS_INICIALES or self.add_prefix(nombre) not in self.data:
                continue
            campo = self[nombre]
            if campo.errors:
                if campo.is_hidden:
                    campo.field.widget = forms.TextInput(attrs=campo.field.widget.attrs.copy())
                campos["errores"].append(campo)
            else:
                campos["conservar"].append(campo)
        return campos

    def clean_tipo_id(self):
        return tipo_documento_formulario(self)

    def clean_identidad(self):
        identidad = (self.cleaned_data.get("identidad") or "").strip()
        if self.omitir_pasos_iniciales and not identidad:
            return (getattr(self.paciente, "identidad", None) or "").strip()
        identidad = validar_documento_formulario(self, identidad)
        if self.sin_datos_previos:
            identidad_paciente = (getattr(self.paciente, "identidad", "") or "").strip()
            if identidad_paciente and identidad.casefold() != identidad_paciente.casefold():
                raise forms.ValidationError("Verifique el número de documento.")
            return identidad
        if self.empresa and Paciente.objects.filter(
            empresa=self.empresa,
            identidad__iexact=identidad,
            activo=True,
        ).exclude(pk=getattr(self.paciente, "pk", None)).exists():
            raise forms.ValidationError("Este numero de identidad ya pertenece a otro expediente.")
        return identidad

    def clean_foto_perfil(self):
        foto = self.cleaned_data.get("foto_perfil")
        if foto and foto.size > 8 * 1024 * 1024:
            return None
        if foto and getattr(foto, "content_type", "") not in {"image/jpeg", "image/png", "image/webp"}:
            return None
        return foto

    def clean(self):
        cleaned_data = super().clean()
        if self.negativas_explicitas:
            from .preconsulta_negativas import validar_negativas
            validar_negativas(self, cleaned_data)
        else:
            for campo in self._campos_no_aplica:
                if campo not in self._errors:
                    cleaned_data[campo] = "No aplica"
            if self.modo_basico_paciente_nuevo:
                cleaned_data["consentimiento_datos"] = True
            for campo, valor in self.CHECKBOX_DEFAULTS.items():
                if campo in self.fields and not cleaned_data.get(campo):
                    cleaned_data[campo] = list(valor)
            for campo, valor in self.TEXT_DEFAULTS.items():
                if campo in self.fields and not (cleaned_data.get(campo) or "").strip():
                    cleaned_data[campo] = valor
        nombres = (cleaned_data.get("nombres") or "").strip()
        apellidos = (cleaned_data.get("apellidos") or "").strip()
        partes_nombre = nombres.split()
        partes_apellido = apellidos.split()
        if nombres:
            cleaned_data["primer_nombre"] = partes_nombre[0]
            cleaned_data["segundo_nombre"] = " ".join(partes_nombre[1:])
        if apellidos:
            cleaned_data["primer_apellido"] = partes_apellido[0]
            cleaned_data["segundo_apellido"] = " ".join(partes_apellido[1:])

        contacto = (cleaned_data.get("contacto_emergencia_completo") or "").strip()
        if contacto:
            if " - " in contacto:
                nombre_contacto, telefono_contacto = contacto.split(" - ", 1)
            else:
                nombre_contacto, telefono_contacto = contacto, ""
            cleaned_data["contacto_emergencia"] = nombre_contacto.strip()
            cleaned_data["telefono_emergencia"] = telefono_contacto.strip()

        cleaned_data["telefono_codigo_area"] = normalize_phone_prefix(cleaned_data.get("telefono_codigo_area"))
        cleaned_data["telefono"] = apply_phone_prefix(
            cleaned_data.get("telefono"),
            cleaned_data.get("telefono_codigo_area"),
        )

        if cleaned_data.get("informante") == "yo_mismo":
            cleaned_data["informante_detalle"] = ""
        elif not (cleaned_data.get("informante_detalle") or "").strip():
            self.add_error("informante_detalle", "Indique el nombre de la persona que proporciona la informacion.")

        if cleaned_data.get("referido_por") != "referencia":
            cleaned_data["referido_por_detalle"] = ""

        respuestas_funciones = [cleaned_data.get(campo) for campo, _etiqueta in self.FUNCIONES_ORGANICAS_CAMPOS if cleaned_data.get(campo)]
        cleaned_data["funciones_organicas"] = "alterada" if "alterada" in respuestas_funciones else "normal"
        alteradas = [etiqueta for campo, etiqueta in self.FUNCIONES_ORGANICAS_CAMPOS if cleaned_data.get(campo) == "alterada"]
        detalle_funciones = (cleaned_data.get("funciones_detalle") or "").strip()
        cleaned_data["funciones_detalle"] = detalle_funciones if self.negativas_explicitas else detalle_funciones or ", ".join(alteradas)

        for respuesta, detalle, mensaje in [
            ("diagnostico_medico", "diagnostico_medico_detalle", "Detalle las condiciones diagnosticadas por un médico."),
            ("alergias_respuesta", "alergias_detalle", "Detalle cuáles alergias tiene."),
            ("medicamentos_respuesta", "medicamentos_detalle", "Detalle cuáles medicamentos usa habitualmente."),
        ]:
            if respuesta not in self.fields or (self.negativas_explicitas and respuesta == "diagnostico_medico"):
                continue
            if cleaned_data.get(respuesta) == "si":
                if not (cleaned_data.get(detalle) or "").strip():
                    self.add_error(detalle, mensaje)
            else:
                cleaned_data[detalle] = ""

        antecedentes_hospitalarios = cleaned_data.get("antecedentes_hospitalarios") or []
        if isinstance(antecedentes_hospitalarios, list):
            if len(antecedentes_hospitalarios) > 1:
                self.add_error("antecedentes_hospitalarios", "Seleccione solo una opcion.")
            tiene_hospitalarios = antecedentes_hospitalarios[:1] == ["si"]
        else:
            tiene_hospitalarios = bool(antecedentes_hospitalarios)
        cleaned_data["antecedentes_hospitalarios"] = tiene_hospitalarios
        if tiene_hospitalarios and not (cleaned_data.get("antecedentes_hospitalarios_detalle") or "").strip():
            self.add_error("antecedentes_hospitalarios_detalle", "Detalle fechas, lugar, motivo, procedimiento y si hubo complicaciones.")
        if not tiene_hospitalarios:
            cleaned_data["antecedentes_hospitalarios_detalle"] = ""

        quirurgicos_operado = cleaned_data.get("quirurgicos_operado") or []
        if isinstance(quirurgicos_operado, list) and len(quirurgicos_operado) > 1:
            self.add_error("quirurgicos_operado", "Seleccione solo una opcion.")
        if "si" in quirurgicos_operado and not (cleaned_data.get("quirurgicos_detalle") or "").strip():
            self.add_error("quirurgicos_detalle", "Detalle cirugias previas, plasticas u otras.")
        if "si" not in quirurgicos_operado:
            cleaned_data["quirurgicos_detalle"] = ""

        categorias = set(cleaned_data.get("motivo_categoria") or [])
        categorias_sin_procedimiento = {"no_aplica", "camara_hiperbarica"}
        categorias_con_procedimiento = {
            _codigo_grupo_procedimiento(titulo)
            for titulo, _opciones in PROCEDIMIENTOS_GENERALES_GRUPOS
        }
        if categorias and categorias.issubset(categorias_sin_procedimiento):
            cleaned_data["procedimientos_interes"] = []
            cleaned_data["procedimientos_interes_otros"] = ""
        elif categorias.intersection(categorias_con_procedimiento) and not cleaned_data.get("procedimientos_interes"):
            cleaned_data["procedimientos_interes"] = [
                f"no_aplica_{categoria}"
                for categoria in categorias
                if categoria in categorias_con_procedimiento
            ]

        if self.negativas_explicitas and self.mostrar_ginecologia is False:
            pass  # Las respuestas heredadas de preguntas no mostradas se conservan en el JSON.
        elif not self.formulario_paciente_existente and cleaned_data.get("sexo") != "femenino":
            for campo in [
                "gine_menarca", "gine_gestas", "gine_partos", "gine_cesareas", "gine_abortos",
                "gine_ultima_menstruacion", "gine_embarazada", "gine_lactancia",
                "gine_mamografia", "gine_mamografia_fecha",
            ]:
                cleaned_data[campo] = [] if isinstance(self.fields.get(campo), forms.MultipleChoiceField) else ""
        elif "si" in (cleaned_data.get("gine_mamografia") or []) and not cleaned_data.get("gine_mamografia_fecha"):
            self.add_error("gine_mamografia_fecha", "Indique la fecha aproximada de la ultima mamografia o ultrasonido.")
        if self.formulario_paciente_existente and "no" in (cleaned_data.get("gine_mamografia") or []):
            cleaned_data["gine_mamografia_fecha"] = None
        consumo_riesgo = cleaned_data.get("consumo_riesgo") or []
        if len(consumo_riesgo) > 1:
            self.add_error("consumo_riesgo", "Seleccione solo una opción.")
        if "si" in consumo_riesgo:
            if not (cleaned_data.get("consumo_riesgo_detalle") or "").strip():
                self.add_error("consumo_riesgo_detalle", "Indique qué consume.")
        else:
            cleaned_data["consumo_riesgo_detalle"] = ""

        for campo in ["dieta", "ejercicio"]:
            if len(cleaned_data.get(campo) or []) > 1:
                self.add_error(campo, "Seleccione solo una opción.")
        etiquetas_dieta = dict(SI_NO_CHOICES)
        etiquetas_ejercicio = dict(SI_NO_CHOICES)
        dieta_valores = cleaned_data.get("dieta") or []
        ejercicio_valores = cleaned_data.get("ejercicio") or []
        cleaned_data["dieta"] = ", ".join(etiquetas_dieta.get(valor, valor) for valor in dieta_valores)
        cleaned_data["ejercicio"] = ", ".join(etiquetas_ejercicio.get(valor, valor) for valor in ejercicio_valores)
        evaluacion = cleaned_data.get("evaluacion_psicologica") or []
        if len(evaluacion) > 1:
            self.add_error("evaluacion_psicologica", "Seleccione solo una opción.")
        if "otros" in evaluacion:
            if not (cleaned_data.get("evaluacion_psicologica_detalle") or "").strip():
                self.add_error("evaluacion_psicologica_detalle", "Especifique la opción Otros.")
        else:
            cleaned_data["evaluacion_psicologica_detalle"] = ""
        categorias_cirugia = {
            "cirugia_facial", "cirugia_mamaria", "contorno_corporal", "cirugia_intima_femenina"
        }
        if not self.formulario_paciente_existente and categorias.isdisjoint(categorias_cirugia):
            cleaned_data["decision_cirugia"] = []
            cleaned_data["decision_cirugia_otros"] = ""
        return cleaned_data

    @property
    def procedimientos_interes_grupos(self):
        valores = self["procedimientos_interes"].value() or []
        seleccionados = {str(valor) for valor in valores}

        def codigo_grupo(titulo):
            return _codigo_grupo_procedimiento(titulo)

        return [
            {
                "titulo": titulo,
                "codigo": _codigo_grupo_procedimiento(titulo),
                "opciones": [
                    {
                        "value": valor,
                        "label": etiqueta,
                        "selected": str(valor) in seleccionados,
                    }
                    for valor, etiqueta in [
                        *opciones,
                        (f"no_aplica_{_codigo_grupo_procedimiento(titulo)}", "No aplica / solo deseo valoracion"),
                    ]
                ],
            }
            for titulo, opciones in PROCEDIMIENTOS_GENERALES_GRUPOS
        ]
    def datos_generales_limpios(self):
        campos = [
            "nombres", "apellidos", "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
            "tipo_id", "identidad", "fecha_nacimiento", "sexo", "estado_civil", "correo", "telefono_codigo_area", "telefono",
            "direccion", "lugar_nacimiento", "ocupacion", "lugar_trabajo",
            "informante", "informante_detalle", "contacto_emergencia_completo", "contacto_emergencia", "telefono_emergencia",
            "referido_por", "referido_por_detalle",
        ]
        datos = {}
        if not self.sin_datos_previos and self.instance and isinstance(self.instance.datos_generales, dict):
            datos = dict(self.instance.datos_generales)
        if self.formulario_paciente_existente:
            campos_recibidos = {
                campo for campo in campos
                if campo != "sexo" and self.is_bound and self.add_prefix(campo) in self.data
            }
            if "nombres" in campos_recibidos:
                campos_recibidos.update({"primer_nombre", "segundo_nombre"})
            if "apellidos" in campos_recibidos:
                campos_recibidos.update({"primer_apellido", "segundo_apellido"})
            if "contacto_emergencia_completo" in campos_recibidos:
                campos_recibidos.update({"contacto_emergencia", "telefono_emergencia"})
            datos.update({campo: self.cleaned_data.get(campo) for campo in campos_recibidos})
        else:
            datos.update({campo: self.cleaned_data.get(campo) for campo in campos})
        if isinstance(datos.get("fecha_nacimiento"), date):
            datos["fecha_nacimiento"] = datos["fecha_nacimiento"].isoformat()
        if self.modo_basico_paciente_nuevo:
            for campo in ["motivo_categoria", "procedimientos_interes", "procedimientos_interes_otros"]:
                valor = self.cleaned_data.get(campo)
                if valor not in (None, "", []):
                    datos[campo] = valor
            datos["formulario_general_pendiente_doctor"] = True
            datos["formulario_general"] = {
                "pendiente_doctor_desde_paso": 4,
                "motivo_categoria": self.cleaned_data.get("motivo_categoria") or [],
                "procedimientos_interes": self.cleaned_data.get("procedimientos_interes") or [],
                "procedimientos_interes_otros": self.cleaned_data.get("procedimientos_interes_otros") or "",
            }
            return datos
        campos_generales = [
            "motivo_categoria", "procedimientos_interes", "procedimientos_interes_otros", "historia_mejorar",
            "historia_tiempo_preocupacion", "historia_tratamientos_previos", "historia_expectativas",
            "funcion_apetito", "funcion_sueno", "funcion_sed", "funcion_miccion", "funcion_evacuaciones",
            "diagnostico_medico", "diagnostico_medico_detalle", "alergias_respuesta", "alergias_detalle",
            "medicamentos_respuesta", "medicamentos_detalle",
            "quirurgicos_operado", "quirurgicos_detalle",
            "consumo_riesgo", "consumo_riesgo_detalle", "riesgo_tromboembolico", "riesgo_tromboembolico_otros", "gine_menarca", "gine_gestas",
            "gine_partos", "gine_cesareas", "gine_abortos", "gine_ultima_menstruacion",
            "gine_embarazada", "gine_lactancia", "gine_mamografia", "gine_mamografia_fecha",
            "decision_cirugia", "decision_cirugia_otros", "evaluacion_psicologica", "evaluacion_psicologica_detalle",
            "examen_peso", "examen_talla", "examen_imc",
            "examen_pa", "examen_fc", "examen_sato2",
        ]
        formulario_previo = datos.get("formulario_general", {})
        if not isinstance(formulario_previo, dict):
            formulario_previo = {}
        formulario_actualizado = dict(formulario_previo)
        for campo_modelo, campo_nuevo, campo_historico in [
            ("alergias", "alergias_detalle", "alergias_detalle_historico"),
            (
                "medicamentos_habituales_detalle",
                "medicamentos_detalle",
                "medicamentos_detalle_historico",
            ),
        ]:
            valor_historico = self._valores_modelo_historicos.get(campo_modelo, "")
            valor_nuevo = (self.cleaned_data.get(campo_nuevo) or "").strip()
            if valor_historico and valor_historico.strip() != valor_nuevo:
                formulario_actualizado.setdefault(campo_historico, valor_historico)
        for campo in ["funciones_organicas", "funciones_detalle", "dieta", "ejercicio"]:
            valor_historico = self._valores_modelo_historicos.get(campo)
            if valor_historico and valor_historico != self.cleaned_data.get(campo):
                formulario_actualizado.setdefault(f"{campo}_historico", valor_historico)
        consumo_previo = formulario_previo.get("consumo_riesgo")
        if consumo_previo and consumo_previo not in (["si"], ["no"]):
            formulario_actualizado.setdefault("consumo_riesgo_historico", consumo_previo)
            if formulario_previo.get("consumo_riesgo_detalle"):
                formulario_actualizado.setdefault(
                    "consumo_riesgo_detalle_historico",
                    formulario_previo["consumo_riesgo_detalle"],
                )
        evaluacion_previa = formulario_previo.get("evaluacion_psicologica") or []
        if isinstance(evaluacion_previa, str):
            evaluacion_previa = [evaluacion_previa]
        if any(valor not in dict(PSICOLOGICA_CHOICES) for valor in evaluacion_previa):
            formulario_actualizado.setdefault("evaluacion_psicologica_historica", evaluacion_previa)
            if formulario_previo.get("evaluacion_psicologica_detalle"):
                formulario_actualizado.setdefault(
                    "evaluacion_psicologica_detalle_historico",
                    formulario_previo["evaluacion_psicologica_detalle"],
                )
        for campo in campos_generales:
            if campo not in self.fields:
                continue
            valor = self.cleaned_data.get(campo)
            if valor in (None, "", []):
                formulario_actualizado.pop(campo, None)
            else:
                formulario_actualizado[campo] = valor
        datos["formulario_general"] = formulario_actualizado
        if self.negativas_explicitas:
            from .preconsulta_mejoras_pdf import CAMPOS_NUEVOS
            for campo in CAMPOS_NUEVOS:
                valor = self.cleaned_data.get(campo)
                if valor in (None, "", []):
                    formulario_actualizado.pop(campo, None)
                else:
                    formulario_actualizado[campo] = valor
        for campo in ["gine_mamografia_fecha"]:
            if datos["formulario_general"].get(campo):
                datos["formulario_general"][campo] = datos["formulario_general"][campo].isoformat()
        if self.negativas_explicitas:
            from .preconsulta_negativas import guardar_negativas
            return guardar_negativas(self, datos)
        return datos

    def save(self, commit=True):
        preconsulta = super().save(commit=False)
        if not self.modo_basico_paciente_nuevo:
            if not self.negativas_explicitas:
                preconsulta.alergias = (
                    (self.cleaned_data.get("alergias_detalle") or "").strip()
                    if self.cleaned_data.get("alergias_respuesta") == "si"
                    else ""
                )
            preconsulta.medicamentos_habituales_detalle = (
                (self.cleaned_data.get("medicamentos_detalle") or "").strip()
                if self.cleaned_data.get("medicamentos_respuesta") == "si"
                else ""
            )
        if commit:
            preconsulta.save()
            self.save_m2m()
        return preconsulta


class MedicamentoPrescritoForm(BaseClinicaForm):
    class Meta:
        model = MedicamentoPrescrito
        fields = ["paciente", "tratamiento", "medicamento", "dosis", "frecuencia", "duracion", "indicaciones", "activo", "fecha_prescripcion"]
        widgets = {
            "fecha_prescripcion": forms.DateInput(attrs={"type": "date"}),
        }


class ConsentimientoClinicoForm(BaseClinicaForm):
    class Meta:
        model = ConsentimientoClinico
        fields = ["paciente", "tratamiento", "cita", "titulo", "version", "contenido", "firmado_por", "fecha_firma", "archivo", "estado"]
        widgets = {
            "fecha_firma": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }
