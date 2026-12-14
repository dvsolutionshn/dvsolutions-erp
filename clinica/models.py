import unicodedata
import uuid
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, router, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.text import get_valid_filename

from core.models import Empresa
from facturacion.models import Cliente, Producto


class BorradorFormularioClinico(models.Model):
    """Texto aún no confirmado: no es una nota ni ejecuta acciones clínicas."""

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    paciente = models.ForeignKey("Paciente", on_delete=models.CASCADE)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    clave = models.CharField(max_length=64)
    generacion = models.UUIDField(default=uuid.uuid4)
    revision = models.PositiveIntegerField(default=0)
    contenido = models.JSONField(default=dict, blank=True)
    consumido = models.BooleanField(default=False)
    huella_origen = models.CharField(max_length=64, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("empresa", "paciente", "usuario", "clave"), name="clinica_borrador_contexto_unico",
        )]


class ConfirmacionGuardadoClinico(models.Model):
    """Comprobante sin contenido clínico, ligado a un guardado real e idempotente."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    paciente = models.ForeignKey("Paciente", on_delete=models.CASCADE)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    submission = models.UUIDField()
    contrato = models.JSONField(default=dict)
    nombre_formulario = models.CharField(max_length=150)
    modelo = models.CharField(max_length=100)
    registro_id = models.PositiveBigIntegerField()
    estado = models.CharField(max_length=30, blank=True)
    estado_label = models.CharField(max_length=80, blank=True)
    destino = models.CharField(max_length=1200)
    creado = models.BooleanField(default=False)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("usuario", "submission"), name="clinica_guardado_solicitud_unica",
        )]

EMPRESAS_IDENTIDAD_PACIENTE_OBLIGATORIA = frozenset({"hospital_mia", "medical_spa"})


def _normalizar_texto(valor):
    texto = unicodedata.normalize("NFKD", str(valor or "")).encode("ascii", "ignore").decode("ascii")
    return texto.lower().strip()


class ConfiguracionClinica(models.Model):
    empresa = models.OneToOneField(Empresa, on_delete=models.CASCADE, related_name="configuracion_clinica")
    nombre_comercial = models.CharField(max_length=180, default="Unidad Clinica")
    especialidad_principal = models.CharField(max_length=140, default="Cirugia plastica y medicina estetica")
    requiere_consentimiento_procedimientos = models.BooleanField(default=True)
    alertas_postoperatorias_activas = models.BooleanField(default=True)
    dias_alerta_cumpleanos = models.PositiveIntegerField(default=7)
    notas = models.TextField(blank=True, null=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuracion clinica"
        verbose_name_plural = "Configuraciones clinicas"

    def __str__(self):
        return f"Clinica - {self.empresa.nombre}"


class ProfesionalSalud(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="profesionales_salud")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    nombre = models.CharField(max_length=160)
    especialidad = models.CharField(max_length=140, blank=True, null=True)
    colegiacion = models.CharField(max_length=80, blank=True, null=True)
    telefono = models.CharField(max_length=30, blank=True, null=True)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nombre"]
        verbose_name = "Profesional de salud"
        verbose_name_plural = "Profesionales de salud"

    def __str__(self):
        return self.nombre


EMPRESAS_AGENDA_CLINICA_BASE = {"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"}

PROFESIONALES_AGENDA_BASE = [
    ("Licenciada en enfermeria", "Enfermeria"),
    ("Enfermera", "Enfermeria"),
]


def asegurar_profesionales_agenda_base(empresa):
    if not empresa or empresa.slug not in EMPRESAS_AGENDA_CLINICA_BASE:
        return
    for nombre, especialidad in PROFESIONALES_AGENDA_BASE:
        ProfesionalSalud.objects.get_or_create(
            empresa=empresa,
            nombre=nombre,
            defaults={"especialidad": especialidad, "activo": True},
        )


class Paciente(models.Model):
    TIPO_ID_CHOICES = [
        ("cc", "CC Cedula ciudadania"),
        ("dni", "DNI"),
        ("pasaporte", "Pasaporte"),
        ("residente", "Carné de residente"),
        ("rtn", "RTN"),
        ("otro", "Otro"),
    ]
    SEXO_CHOICES = [
        ("femenino", "Femenino"),
        ("masculino", "Masculino"),
        ("otro", "Otro"),
        ("no_indicado", "No indicado"),
    ]
    ESTADO_CIVIL_CHOICES = [
        ("soltero", "Soltero/a"),
        ("casado", "Casado/a"),
        ("union_libre", "Union libre"),
        ("divorciado", "Divorciado/a"),
        ("viudo", "Viudo/a"),
        ("no_indicado", "No indicado"),
    ]
    GENERO_CHOICES = [
        ("femenino", "Femenino"),
        ("masculino", "Masculino"),
        ("no_binario", "No binario"),
        ("otro", "Otro"),
        ("no_indicado", "No indicado"),
    ]
    ZONA_RESIDENCIAL_CHOICES = [
        ("urbana", "Urbana"),
        ("rural", "Rural"),
        ("no_indicada", "No indicada"),
    ]
    RELACION_CHOICES = [
        ("madre", "Madre"),
        ("padre", "Padre"),
        ("hijo", "Hijo/a"),
        ("conyuge", "Conyuge"),
        ("familiar", "Familiar"),
        ("amigo", "Amigo/a"),
        ("tutor", "Tutor/a"),
        ("otro", "Otro"),
        ("no_indicada", "No indicada"),
    ]
    ESCOLARIDAD_CHOICES = [
        ("ninguna", "Ninguna"),
        ("primaria", "Primaria"),
        ("secundaria", "Secundaria"),
        ("tecnica", "Tecnica"),
        ("universitaria", "Universitaria"),
        ("postgrado", "Postgrado"),
        ("no_indicada", "No indicada"),
    ]
    ETNIA_CHOICES = [
        ("mestizo", "Mestizo"),
        ("garifuna", "Garifuna"),
        ("lenca", "Lenca"),
        ("miskito", "Miskito"),
        ("tolupan", "Tolupan"),
        ("chorti", "Chorti"),
        ("pech", "Pech"),
        ("tawahka", "Tawahka"),
        ("nahua", "Nahua"),
        ("otra", "Otra"),
        ("no_indicada", "No indicada"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="pacientes")
    cliente = models.ForeignKey(Cliente, on_delete=models.SET_NULL, null=True, blank=True, related_name="pacientes_clinicos")
    expediente_codigo = models.CharField(max_length=40)
    tipo_id = models.CharField(max_length=20, choices=TIPO_ID_CHOICES, default="cc")
    identidad = models.CharField(max_length=30, blank=True, null=True)
    nombre = models.CharField(max_length=160)
    primer_nombre = models.CharField(max_length=80, blank=True, null=True)
    segundo_nombre = models.CharField(max_length=80, blank=True, null=True)
    primer_apellido = models.CharField(max_length=80, blank=True, null=True)
    segundo_apellido = models.CharField(max_length=80, blank=True, null=True)
    fecha_nacimiento = models.DateField(blank=True, null=True)
    sexo = models.CharField(max_length=20, choices=SEXO_CHOICES, default="no_indicado")
    genero = models.CharField(max_length=20, choices=GENERO_CHOICES, default="no_indicado")
    estado_civil = models.CharField(max_length=20, choices=ESTADO_CIVIL_CHOICES, default="no_indicado")
    rh = models.CharField(max_length=6, blank=True, null=True)
    foto_perfil = models.ImageField(upload_to="clinica/pacientes/perfil/", blank=True, null=True)
    telefono = models.CharField(max_length=30, blank=True, null=True)
    prefijo_telefono = models.CharField(max_length=20, default="Honduras (+504)")
    whatsapp = models.CharField(max_length=30, blank=True, null=True)
    celular_2 = models.CharField(max_length=30, blank=True, null=True)
    correo = models.EmailField(blank=True, null=True)
    recibir_email = models.BooleanField(default=False)
    extranjero = models.BooleanField(default=False)
    direccion = models.TextField(blank=True, null=True)
    departamento = models.CharField(max_length=120, blank=True, null=True)
    municipio = models.CharField(max_length=120, blank=True, null=True)
    zona_residencial = models.CharField(max_length=20, choices=ZONA_RESIDENCIAL_CHOICES, default="urbana")
    codigo_postal = models.CharField(max_length=20, blank=True, null=True)
    barrio = models.CharField(max_length=120, blank=True, null=True)
    pais = models.CharField(max_length=120, default="Honduras")
    lugar_nacimiento = models.CharField(max_length=160, blank=True, null=True)
    ocupacion = models.CharField(max_length=160, blank=True, null=True)
    otra_ocupacion = models.CharField(max_length=160, blank=True, null=True)
    comentarios = models.TextField(blank=True, null=True)
    acompanante_nombre = models.CharField(max_length=180, blank=True, null=True)
    acompanante_relacion = models.CharField(max_length=20, choices=RELACION_CHOICES, default="no_indicada")
    acompanante_telefono = models.CharField(max_length=30, blank=True, null=True)
    acompanante_celular = models.CharField(max_length=30, blank=True, null=True)
    acompanante_email = models.EmailField(blank=True, null=True)
    responsable_nombre = models.CharField(max_length=180, blank=True, null=True)
    responsable_telefono = models.CharField(max_length=30, blank=True, null=True)
    responsable_relacion = models.CharField(max_length=20, choices=RELACION_CHOICES, default="no_indicada")
    escolaridad = models.CharField(max_length=20, choices=ESCOLARIDAD_CHOICES, default="no_indicada")
    pertenencia_etnica = models.CharField(max_length=20, choices=ETNIA_CHOICES, default="no_indicada")
    procedencia = models.CharField(max_length=160, blank=True, null=True)
    nacionalidad = models.CharField(max_length=120, default="Honduras")
    contacto_emergencia = models.CharField(max_length=180, blank=True, null=True)
    telefono_emergencia = models.CharField(max_length=30, blank=True, null=True)
    es_alergico = models.BooleanField(default=False)
    alergias = models.TextField(blank=True, null=True)
    antecedentes_medicos = models.TextField(blank=True, null=True)
    medicamentos_actuales = models.TextField(blank=True, null=True)
    notas_privadas = models.TextField(blank=True, null=True)
    acepta_promociones = models.BooleanField(default=False)
    activo = models.BooleanField(default=True)
    no_agendar = models.BooleanField(default=False, editable=False, db_index=True)
    motivo_no_agendar = models.TextField(blank=True, editable=False)
    observacion_no_agendar = models.TextField(blank=True, editable=False)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="pacientes_creados")
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("empresa", "expediente_codigo")
        ordering = ["nombre"]
        verbose_name = "Paciente"
        verbose_name_plural = "Pacientes"

    def __str__(self):
        return f"{self.expediente_codigo} - {self.nombre}"

    def clean(self):
        super().clean()
        if (
            self._state.adding
            and self.empresa_id
            and self.empresa.slug in EMPRESAS_IDENTIDAD_PACIENTE_OBLIGATORIA
            and not (self.identidad or "").strip()
        ):
            raise ValidationError({
                "identidad": "La identidad es obligatoria para crear pacientes en esta empresa."
            })

    def save(self, *args, **kwargs):
        partes_nombre = [
            self.primer_nombre,
            self.segundo_nombre,
            self.primer_apellido,
            self.segundo_apellido,
        ]
        nombre_compuesto = " ".join(parte.strip() for parte in partes_nombre if parte and parte.strip())
        if nombre_compuesto:
            self.nombre = nombre_compuesto
        if self.pk and not getattr(self, "_actualizando_restriccion_citas", False):
            # Un formulario abierto antes de restringir no debe restaurar el
            # estado viejo al guardar otros datos generales del paciente.
            with transaction.atomic():
                actual = type(self).objects.select_for_update().filter(pk=self.pk).values(
                    "no_agendar", "motivo_no_agendar", "observacion_no_agendar",
                ).first()
                if actual:
                    for campo, valor in actual.items():
                        setattr(self, campo, valor)
                return super().save(*args, **kwargs)
        super().save(*args, **kwargs)

    @property
    def edad(self):
        if not self.fecha_nacimiento:
            return None
        hoy = timezone.localdate()
        return hoy.year - self.fecha_nacimiento.year - (
            (hoy.month, hoy.day) < (self.fecha_nacimiento.month, self.fecha_nacimiento.day)
        )

    @property
    def sexo_normalizado(self):
        """Valor estable para decisiones visuales sin modificar datos históricos."""
        return (self.sexo or "").strip().lower()


class HistorialRestriccionCitasPaciente(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.PROTECT, related_name="restricciones_citas_pacientes")
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="historial_restricciones_citas")
    estado_anterior = models.BooleanField()
    estado_nuevo = models.BooleanField()
    motivo = models.TextField()
    observacion = models.TextField(blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="restricciones_citas_aplicadas")
    usuario_nombre = models.CharField(max_length=180, blank=True)
    fecha = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-fecha", "-pk"]
        indexes = [models.Index(fields=["empresa", "paciente", "fecha"], name="clinica_restriccion_hist_idx")]
        verbose_name = "Historial de restricción de citas"
        verbose_name_plural = "Historial de restricciones de citas"

    def __str__(self):
        return f"{self.paciente} - {'NO AGENDAR' if self.estado_nuevo else 'Habilitado'}"


class PacienteFotoEvolucion(models.Model):
    TIPO_CHOICES = [
        ("ingreso", "Ingreso"),
        ("preoperatorio", "Preoperatorio"),
        ("procedimiento", "Procedimiento"),
        ("postoperatorio", "Postoperatorio"),
        ("control", "Control"),
        ("evolucion", "Evolucion"),
        ("otro", "Otro"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="fotos_evolucion_pacientes")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="fotos_evolucion")
    imagen = models.ImageField(upload_to="clinica/pacientes/evolucion/", blank=True, null=True)
    video = models.FileField(upload_to="clinica/pacientes/evolucion/videos/", blank=True, null=True)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default="ingreso")
    titulo = models.CharField(max_length=160, default="Foto de ingreso")
    descripcion = models.TextField(blank=True, null=True)
    fecha = models.DateTimeField(default=timezone.now)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        verbose_name = "Foto de evolucion del paciente"
        verbose_name_plural = "Fotos de evolucion del paciente"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.titulo}"


class ServicioClinico(models.Model):
    CATEGORIA_CHOICES = [
        ("consulta", "Consulta"),
        ("procedimiento", "Procedimiento"),
        ("cirugia", "Cirugia"),
        ("tratamiento", "Tratamiento"),
        ("spa", "Faciales, masajes, hidrataciones, tratamientos esteticos no medicos"),
        ("control", "Control"),
        ("laboratorio", "Laboratorio"),
        ("imagen", "Imagen"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="servicios_clinicos")
    nombre = models.CharField(max_length=180)
    categoria = models.CharField(max_length=30, choices=CATEGORIA_CHOICES, default="consulta")
    duracion_minutos = models.PositiveIntegerField(default=60)
    color_calendario = models.CharField(max_length=7, blank=True, default="")
    precio_referencia = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    requiere_consentimiento = models.BooleanField(default=False)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["categoria", "nombre"]
        verbose_name = "Servicio clinico"
        verbose_name_plural = "Servicios clinicos"

    def __str__(self):
        return self.nombre


class CitaClinica(models.Model):
    ESTADO_CHOICES = [
        ("solicitada", "Solicitada"),
        ("confirmada", "Confirmada"),
        ("en_atencion", "En atencion"),
        ("completada", "Completada"),
        ("cancelada", "Cancelada"),
        ("no_asistio", "No asistio"),
    ]
    CANAL_CHOICES = [
        ("recepcion", "Recepcion"),
        ("whatsapp", "WhatsApp"),
        ("instagram", "Instagram"),
        ("telefono", "Telefono"),
        ("referido", "Referido"),
        ("otro", "Otro"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="citas_clinicas")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="citas")
    profesional = models.ForeignKey(ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True, related_name="citas_clinicas")
    servicio = models.ForeignKey(ServicioClinico, on_delete=models.SET_NULL, null=True, blank=True, related_name="citas")
    fecha_hora = models.DateTimeField()
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="solicitada")
    canal = models.CharField(max_length=20, choices=CANAL_CHOICES, default="recepcion")
    motivo = models.CharField(max_length=220)
    pagada = models.BooleanField(default=False)
    cortesia = models.BooleanField(default=False)
    virtual = models.BooleanField("Cita virtual", default=False, db_default=False)
    es_recordatorio_tratamiento = models.BooleanField(default=False)
    tratamiento_recordatorio = models.CharField(max_length=180, blank=True, null=True)
    sala = models.CharField(max_length=80, blank=True, null=True)
    observaciones = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["fecha_hora"]
        verbose_name = "Cita clinica"
        verbose_name_plural = "Citas clinicas"
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(pagada=True, cortesia=True),
                name="clinica_cita_no_pagada_y_cortesia",
            ),
        ]

    def __str__(self):
        return f"{self.paciente.nombre} - {self.fecha_hora:%d/%m/%Y %H:%M}"

    def validar_restriccion_citas(self, *, bloquear=False):
        if not self.empresa_id or not self.paciente_id:
            return
        if not self._state.adding and self.pk:
            anterior = type(self).objects.filter(pk=self.pk).values("empresa_id", "paciente_id").first()
            if anterior and anterior["empresa_id"] == self.empresa_id and anterior["paciente_id"] == self.paciente_id:
                return
        origen_id = getattr(self, "_cita_agenda_origen_id", None)
        if self._state.adding and origen_id:
            from crm.models import CitaCliente

            if CitaCliente.objects.filter(
                pk=origen_id, empresa_id=self.empresa_id, paciente_id=self.paciente_id,
                fecha_hora=self.fecha_hora, cita_clinica__isnull=True,
            ).exists():
                return
        from .restricciones_citas import validar_paciente_para_cita

        validar_paciente_para_cita(
            self.paciente_id, self.empresa_id,
            usuario=getattr(self, "_restriccion_usuario", None), bloquear=bloquear,
        )

    def clean(self):
        super().clean()
        self.validar_restriccion_citas()

    def save(self, *args, **kwargs):
        with transaction.atomic():
            self.validar_restriccion_citas(bloquear=True)
            return super().save(*args, **kwargs)

    @property
    def agenda_color(self):
        if self.es_recordatorio_tratamiento:
            return "recordatorio"
        if self.servicio_id and self.servicio.color_calendario:
            return f"servicio-{self.servicio_id}"
        servicio = _normalizar_texto(self.servicio.nombre if self.servicio_id else self.motivo)
        categoria = _normalizar_texto(self.servicio.categoria if self.servicio_id else "")
        if "camara" in servicio or "hiperbar" in servicio:
            return "camara_hiperbarica"
        if "terapia" in servicio:
            return "terapias"
        if categoria == "consulta" or "consulta" in servicio or "evaluacion" in servicio or "valoracion" in servicio:
            return "consulta"
        if categoria == "spa" or any(
            palabra in servicio
            for palabra in ["facial", "masaje", "hidratacion", "spa", "estetico no medico"]
        ):
            return "spa"
        if categoria == "cirugia" or "cirug" in servicio:
            return "cirugias"
        if categoria in {"tratamiento", "procedimiento"} or "tratamiento" in servicio:
            return "tratamientos"
        if categoria == "control" or "control" in servicio or "seguimiento" in servicio:
            return "control"
        if categoria == "laboratorio" or "laboratorio" in servicio or "lab" in servicio:
            return "laboratorio"
        if categoria == "imagen" or "ultrasonido" in servicio or "imagen" in servicio:
            return "imagen"
        return "general"

    @property
    def agenda_color_label(self):
        if self.servicio_id and self.servicio.color_calendario:
            return self.servicio.nombre
        etiquetas = {
            "consulta": "Consulta",
            "terapias": "Terapias",
            "camara_hiperbarica": "Camara hiperbarica",
            "tratamientos": "Tratamientos",
            "cirugias": "Cirugias",
            "spa": "Spa",
            "control": "Control / seguimiento",
            "laboratorio": "Laboratorio",
            "imagen": "Imagen",
            "general": "General",
            "recordatorio": "Recordatorio de tratamiento",
        }
        return etiquetas.get(self.agenda_color, "General")

    @property
    def agenda_color_personalizado(self):
        if self.servicio_id:
            return self.servicio.color_calendario or ""
        return ""

    @property
    def agenda_profesional_color(self):
        profesional = self.profesional
        combinado = _normalizar_texto(
            f"{profesional.nombre if profesional else ''} {profesional.especialidad if profesional else ''}"
        )
        if "luis" in combinado:
            return "doctor-luis"
        if "candy" in combinado or "luque" in combinado:
            return "dra-candy"
        if "licenciada" in combinado and "enfermer" in combinado:
            return "lic-enfermeria"
        if "enfermer" in combinado:
            return "enfermera"
        if "doctor" in combinado or "dr " in combinado or "dra " in combinado:
            return "medico"
        return "profesional"

    @property
    def agenda_profesional_color_label(self):
        etiquetas = {
            "doctor-luis": "Dr Luis",
            "dra-candy": "Dra Candy",
            "lic-enfermeria": "Licenciada en enfermeria",
            "enfermera": "Enfermera",
            "medico": "Medico",
            "profesional": "Profesional",
        }
        return etiquetas.get(self.agenda_profesional_color, "Profesional")


class RecordatorioTratamientoWhatsApp(models.Model):
    class Tipo(models.TextChoices):
        TRATAMIENTO = "tratamiento", "Seguimiento de tratamiento"
        PLANIFICACION_CIRUGIA = "planificacion_cirugia", "Planificación de cirugía"

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        EN_PROCESO = "en_proceso", "En proceso"
        ENVIADO = "enviado", "Enviado"
        ERROR = "error", "No enviado"
        INCIERTO = "incierto", "Envío sin confirmar"
        OMITIDO = "omitido", "Omitido"
        CANCELADO = "cancelado", "Cancelado"

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="recordatorios_tratamiento_whatsapp")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="recordatorios_tratamiento_whatsapp")
    profesional = models.ForeignKey(ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True)
    servicio = models.ForeignKey(ServicioClinico, on_delete=models.SET_NULL, null=True, blank=True)
    cita_clinica_agendada = models.OneToOneField(
        CitaClinica, on_delete=models.SET_NULL, null=True, blank=True, related_name="recordatorio_tratamiento_origen",
    )
    fecha_agendada = models.DateTimeField(null=True, blank=True)
    tipo = models.CharField(
        max_length=24, choices=Tipo.choices, default=Tipo.TRATAMIENTO, db_default="tratamiento",
    )
    tratamiento = models.CharField(max_length=180)
    nota = models.TextField(blank=True)
    programada_para = models.DateTimeField()
    fecha_recomendada = models.DateField()
    whatsapp_autorizado_en = models.DateTimeField()
    destino_huella = models.CharField(max_length=64, editable=False)
    creada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    estado = models.CharField(max_length=16, choices=Estado.choices, default=Estado.PENDIENTE)
    intentos = models.PositiveSmallIntegerField(default=0)
    ultimo_intento_en = models.DateTimeField(null=True, blank=True)
    ultimo_error = models.CharField(max_length=240, blank=True)
    respuesta = models.JSONField(default=dict, blank=True)
    enviada_en = models.DateTimeField(null=True, blank=True)
    enlace_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    vencimiento_enlace = models.DateTimeField(null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["programada_para", "pk"]
        verbose_name = "Recordatorio de tratamiento por WhatsApp"
        verbose_name_plural = "Recordatorios de tratamiento por WhatsApp"
        indexes = [models.Index(fields=["empresa", "estado", "programada_para"], name="clin_trat_reminder_queue_idx")]
        constraints = [models.UniqueConstraint(
            fields=["empresa", "paciente", "tipo", "tratamiento", "programada_para"],
            name="clin_trat_reminder_unique_slot",
        )]

    def clean(self):
        super().clean()
        for campo in ("paciente", "profesional", "servicio", "cita_clinica_agendada"):
            relacionado = getattr(self, campo, None)
            if relacionado and relacionado.empresa_id != self.empresa_id:
                raise ValidationError({campo: "El registro no pertenece a esta empresa."})
        if self.cita_clinica_agendada_id and self.cita_clinica_agendada.paciente_id != self.paciente_id:
            raise ValidationError({"cita_clinica_agendada": "La cita no pertenece a este paciente."})


class TratamientoPaciente(models.Model):
    ESTADO_CHOICES = [
        ("planificado", "Planificado"),
        ("en_proceso", "En proceso"),
        ("completado", "Completado"),
        ("pausado", "Pausado"),
        ("cancelado", "Cancelado"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="tratamientos_pacientes")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="tratamientos")
    servicio = models.ForeignKey(ServicioClinico, on_delete=models.SET_NULL, null=True, blank=True)
    profesional = models.ForeignKey(ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True)
    nombre = models.CharField(max_length=180)
    fecha_inicio = models.DateField(default=timezone.localdate)
    fecha_fin_estimada = models.DateField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="planificado")
    objetivo = models.TextField(blank=True, null=True)
    plan_clinico = models.TextField(blank=True, null=True)
    monto_estimado = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ["-fecha_inicio", "nombre"]
        verbose_name = "Tratamiento de paciente"
        verbose_name_plural = "Tratamientos de pacientes"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.nombre}"


class PlanTratamientoPaciente(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="planes_tratamiento_pacientes",
    )
    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="planes_tratamiento",
    )
    texto = models.TextField()
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="planes_tratamiento_creados",
    )
    profesional_nombre = models.CharField(max_length=180, blank=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="planes_tratamiento_clinico_creados",
    )
    autor_nombre = models.CharField(max_length=180, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        indexes = [
            models.Index(fields=["empresa", "paciente", "fecha_creacion"]),
        ]
        verbose_name = "Plan y tratamiento del paciente"
        verbose_name_plural = "Planes y tratamientos del paciente"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.fecha_creacion:%d/%m/%Y %H:%M}"

    def save(self, *args, **kwargs):
        if self.profesional_id and not self.profesional_nombre:
            self.profesional_nombre = self.profesional.nombre
        if self.creado_por_id and not self.autor_nombre:
            self.autor_nombre = (
                self.creado_por.get_full_name().strip()
                or self.creado_por.username
            )
        super().save(*args, **kwargs)

    @property
    def responsable_display(self):
        return (
            self.profesional_nombre
            or (self.profesional.nombre if self.profesional_id else "")
            or self.autor_nombre
            or (self.creado_por.get_full_name().strip() if self.creado_por_id else "")
            or (self.creado_por.username if self.creado_por_id else "")
            or "Usuario no disponible"
        )


class AntecedenteAdicionalPaciente(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="antecedentes_adicionales_pacientes",
    )
    paciente = models.OneToOneField(
        Paciente,
        on_delete=models.CASCADE,
        related_name="antecedente_adicional",
    )
    contenido = models.TextField(blank=True)
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="antecedentes_adicionales_actualizados",
    )
    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="antecedentes_adicionales_actualizados",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["-fecha_actualizacion", "-id"]
        verbose_name = "Antecedente adicional del paciente"
        verbose_name_plural = "Antecedentes adicionales de pacientes"

    def __str__(self):
        return f"Antecedentes adicionales - {self.paciente.nombre}"

    @property
    def responsable_display(self):
        if self.profesional_id:
            return self.profesional.nombre
        if self.actualizado_por_id:
            return (
                self.actualizado_por.get_full_name().strip()
                or self.actualizado_por.username
            )
        return "Usuario no disponible"


class AntecedenteAdicionalHistorial(models.Model):
    antecedente = models.ForeignKey(
        AntecedenteAdicionalPaciente,
        on_delete=models.CASCADE,
        related_name="historial",
    )
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="historial_antecedentes_adicionales",
    )
    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="historial_antecedentes_adicionales",
    )
    texto_anterior = models.TextField(blank=True)
    texto_nuevo = models.TextField(blank=True)
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cambios_antecedentes_adicionales",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cambios_antecedentes_adicionales",
    )
    responsable_nombre = models.CharField(max_length=180, blank=True)
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        indexes = [
            models.Index(fields=["empresa", "paciente", "-fecha"]),
        ]
        verbose_name = "Cambio de antecedentes adicionales"
        verbose_name_plural = "Cambios de antecedentes adicionales"

    def __str__(self):
        return f"Cambio de antecedentes - {self.paciente.nombre} - {self.fecha:%d/%m/%Y %H:%M}"

    def save(self, *args, **kwargs):
        if not self.responsable_nombre:
            self.responsable_nombre = (
                self.profesional.nombre if self.profesional_id else ""
            ) or (
                self.usuario.get_full_name().strip() if self.usuario_id else ""
            ) or (
                self.usuario.username if self.usuario_id else ""
            )
        super().save(*args, **kwargs)

    @property
    def responsable_display(self):
        return self.responsable_nombre or "Usuario no disponible"


class ClasificacionAlopecia(models.Model):
    ESCALA_HAMILTON_NORWOOD = "hamilton_norwood"
    ESCALA_LUDWIG = "ludwig"
    ESCALA_CHOICES = [
        (ESCALA_HAMILTON_NORWOOD, "Hamilton-Norwood"),
        (ESCALA_LUDWIG, "Ludwig"),
    ]
    GRADOS_HAMILTON_NORWOOD = ["I", "II", "III", "III_VERTEX", "IV", "V", "VI", "VII"]
    GRADOS_LUDWIG = ["I", "II", "III"]

    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="clasificaciones_alopecia",
    )
    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="clasificaciones_alopecia",
    )
    historia = models.ForeignKey(
        "HistoriaClinicaEspecialidad",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clasificaciones_alopecia",
    )
    escala = models.CharField(max_length=30, choices=ESCALA_CHOICES)
    grado = models.CharField(max_length=20)
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clasificaciones_alopecia",
    )
    profesional_nombre = models.CharField(max_length=180, blank=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clasificaciones_alopecia_creadas",
    )
    autor_nombre = models.CharField(max_length=180, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        indexes = [
            models.Index(fields=["empresa", "paciente", "fecha"]),
            models.Index(fields=["escala", "grado"]),
        ]
        verbose_name = "Clasificación de alopecia"
        verbose_name_plural = "Clasificaciones de alopecia"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.get_escala_display()} {self.grado_display}"

    def clean(self):
        super().clean()
        grados_validos = {
            self.ESCALA_HAMILTON_NORWOOD: self.GRADOS_HAMILTON_NORWOOD,
            self.ESCALA_LUDWIG: self.GRADOS_LUDWIG,
        }
        if self.escala and self.grado not in grados_validos.get(self.escala, []):
            raise ValidationError({"grado": "El grado no corresponde a la escala seleccionada."})

    def save(self, *args, **kwargs):
        if self.profesional_id and not self.profesional_nombre:
            self.profesional_nombre = self.profesional.nombre
        if self.creado_por_id and not self.autor_nombre:
            self.autor_nombre = (
                self.creado_por.get_full_name().strip()
                or self.creado_por.username
            )
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def grado_display(self):
        return "III Vertex" if self.grado == "III_VERTEX" else self.grado

    @property
    def responsable_display(self):
        return (
            self.profesional_nombre
            or (self.profesional.nombre if self.profesional_id else "")
            or self.autor_nombre
            or (self.creado_por.get_full_name().strip() if self.creado_por_id else "")
            or (self.creado_por.username if self.creado_por_id else "")
            or "Usuario no disponible"
        )


class ExpedienteEvento(models.Model):
    TIPO_CHOICES = [
        ("consulta", "Consulta"),
        ("evaluacion", "Evaluacion"),
        ("evolucion", "Evolucion"),
        ("tratamiento", "Tratamiento"),
        ("procedimiento", "Procedimiento"),
        ("medicamento", "Medicamento"),
        ("seguimiento", "Seguimiento"),
        ("nota", "Nota interna"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="eventos_expediente")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="eventos_expediente")
    cita = models.ForeignKey(CitaClinica, on_delete=models.SET_NULL, null=True, blank=True, related_name="eventos_expediente")
    tratamiento = models.ForeignKey(TratamientoPaciente, on_delete=models.SET_NULL, null=True, blank=True, related_name="eventos_expediente")
    profesional = models.ForeignKey(ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default="consulta")
    fecha = models.DateTimeField(default=timezone.now)
    titulo = models.CharField(max_length=180)
    descripcion = models.TextField()
    diagnostico = models.TextField(blank=True, null=True)
    plan = models.TextField(blank=True, null=True)
    signos_vitales = models.TextField(blank=True, null=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "Evento de expediente"
        verbose_name_plural = "Eventos de expediente"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.titulo}"


class HistoriaClinicaEspecialidad(models.Model):
    TIPO_CHOICES = [
        ("evaluacion_integral", "Evaluacion medica integral"),
        ("capilar", "Capilar"),
        ("tricopigmentacion", "Tricopigmentacion"),
        ("cirugia_plastica", "Cirugia plastica y reconstructiva"),
        ("medicina_estetica", "Medicina Estética"),
        ("enfermeria", "Enfermeria"),
        ("terapias", "Terapias"),
        ("camara_hiperbarica", "Camara hiperbarica"),
        ("terapias_postquirurgicas", "Terapias Post Quirurgicas"),
    ]
    ESTADO_CHOICES = [
        ("borrador", "Borrador"),
        ("finalizada", "Finalizada"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="historias_clinicas_especialidad")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="historias_especialidad")
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="historias_clinicas_especialidad",
    )
    tipo = models.CharField(max_length=30, choices=TIPO_CHOICES)
    fecha_atencion = models.DateTimeField(default=timezone.now)
    motivo_consulta = models.TextField(blank=True)
    antecedentes = models.TextField(blank=True)
    historia_enfermedad_actual = models.TextField(blank=True)
    signos_vitales = models.TextField(blank=True)
    examen_fisico = models.TextField(blank=True)
    evaluacion_clinica = models.TextField(blank=True)
    diagnostico = models.TextField(blank=True)
    analisis_clinico = models.TextField(blank=True)
    procedimiento = models.TextField(blank=True)
    conducta = models.TextField(blank=True)
    plan_tratamiento = models.TextField(blank=True)
    indicaciones = models.TextField(blank=True)
    observaciones = models.TextField(blank=True)
    notas_privadas_doctor = models.TextField(blank=True)
    datos_especialidad = models.JSONField(default=dict, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="borrador")
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="historias_clinicas_creadas",
    )
    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="historias_clinicas_actualizadas",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha_atencion", "-id"]
        indexes = [
            models.Index(fields=["empresa", "paciente", "tipo"]),
            models.Index(fields=["empresa", "fecha_atencion"]),
        ]
        verbose_name = "Historia clinica por especialidad"
        verbose_name_plural = "Historias clinicas por especialidad"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.get_tipo_display()} - {self.fecha_atencion:%d/%m/%Y}"

    @property
    def bloqueada(self):
        return self.tipo == "enfermeria" and self.estado == "finalizada"

    def _validar_nota_finalizada(self, usando, *, bloquear=False):
        if not self.pk:
            return
        consulta = type(self).objects.using(usando).filter(pk=self.pk)
        if bloquear:
            consulta = consulta.select_for_update()
        original = consulta.values("tipo", "estado").first()
        if original and original["tipo"] == "enfermeria" and original["estado"] == "finalizada":
            raise ValidationError("La nota de enfermeria finalizada esta bloqueada y no puede modificarse.")

    def clean(self):
        super().clean()
        self._validar_nota_finalizada(self._state.db)

    def save(self, *args, **kwargs):
        if self.pk and self.tipo == "enfermeria":
            usando = kwargs.get("using") or router.db_for_write(type(self), instance=self)
            with transaction.atomic(using=usando):
                self._validar_nota_finalizada(usando, bloquear=True)
                self.full_clean()
                return super().save(*args, **kwargs)
        self.full_clean()
        return super().save(*args, **kwargs)


class PreconsultaClinica(models.Model):
    TIPO_CHOICES = [
        ("general", "General"),
        *HistoriaClinicaEspecialidad.TIPO_CHOICES,
    ]
    ESTADO_CHOICES = [
        ("pendiente", "Pendiente"),
        ("completada", "Completada"),
        ("revocada", "Revocada"),
    ]
    REVISION_CHOICES = [
        ("no_aplica", "No aplica"),
        ("normal", "Normal"),
        ("alterada", "Alterada"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="preconsultas_clinicas")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="preconsultas")
    cita = models.ForeignKey(
        CitaClinica, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="preconsultas",
    )
    tipo = models.CharField(max_length=30, choices=TIPO_CHOICES, default="general")
    sin_datos_previos = models.BooleanField(default=False, db_default=False)
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    token_preview = models.CharField(max_length=16)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    fecha_expiracion = models.DateTimeField()
    fecha_completada = models.DateTimeField(blank=True, null=True)
    datos_generales = models.JSONField(default=dict, blank=True)
    motivo_consulta = models.TextField(blank=True)
    funciones_organicas = models.CharField(max_length=20, choices=REVISION_CHOICES, blank=True)
    funciones_detalle = models.TextField(blank=True)
    revision_sistemas = models.CharField(max_length=20, choices=REVISION_CHOICES, blank=True)
    revision_sistemas_detalle = models.TextField(blank=True)
    antecedentes_hospitalarios = models.BooleanField(default=False)
    antecedentes_hospitalarios_detalle = models.TextField(blank=True)
    antecedentes_personales = models.JSONField(default=list, blank=True)
    antecedentes_personales_detalle = models.TextField(blank=True)
    medicamentos_habituales = models.JSONField(default=list, blank=True)
    medicamentos_habituales_detalle = models.TextField(blank=True)
    antecedentes_familiares = models.JSONField(default=list, blank=True)
    antecedentes_familiares_detalle = models.TextField(blank=True)
    dieta = models.TextField(blank=True)
    ejercicio = models.TextField(blank=True)
    habitos = models.TextField(blank=True)
    alergias = models.TextField(blank=True)
    antecedentes_infecciosos = models.TextField(blank=True)
    consentimiento_datos = models.BooleanField(default=False)
    ip_completada = models.GenericIPAddressField(blank=True, null=True)
    creada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="preconsultas_clinicas_creadas",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    fecha_primera_apertura = models.DateTimeField(blank=True, null=True)
    fecha_ultima_actividad = models.DateTimeField(blank=True, null=True)
    paso_maximo = models.PositiveSmallIntegerField(default=0, db_default=0)
    cantidad_aperturas = models.PositiveIntegerField(default=0, db_default=0)
    intentos_envio = models.PositiveIntegerField(default=0, db_default=0)
    fecha_ultimo_intento = models.DateTimeField(blank=True, null=True)
    ultimo_resultado = models.CharField(
        max_length=20,
        choices=[
            ("sin_intento", "Sin intento de envío"),
            ("validacion", "Detenido por validación"),
            ("error_tecnico", "Error técnico"),
            ("completado", "Completado"),
        ],
        default="sin_intento", db_default="sin_intento",
    )

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        indexes = [
            models.Index(fields=["empresa", "paciente", "estado"]),
            models.Index(fields=["empresa", "paciente", "tipo"]),
            models.Index(fields=["empresa", "fecha_creacion"]),
        ]
        verbose_name = "Preconsulta clinica"
        verbose_name_plural = "Preconsultas clinicas"

    def clean(self):
        super().clean()
        if self.paciente_id and self.empresa_id and self.paciente.empresa_id != self.empresa_id:
            raise ValidationError("El paciente no pertenece a la empresa del formulario.")
        if self.cita_id and (
            self.cita.empresa_id != self.empresa_id or self.cita.paciente_id != self.paciente_id
        ):
            raise ValidationError("La cita no corresponde al paciente y empresa del formulario.")

    @property
    def vigente(self):
        return self.estado == "pendiente" and self.fecha_expiracion > timezone.now()

    def __str__(self):
        return f"Preconsulta {self.get_tipo_display()} - {self.paciente.nombre} - {self.get_estado_display()}"


class InvitacionRegistroPaciente(models.Model):
    ESTADO_CHOICES = [
        ("pendiente", "Pendiente"),
        ("completada", "Completada"),
        ("revocada", "Revocada"),
    ]
    RESULTADO_CHOICES = [
        ("sin_intento", "Sin intento de envio"),
        ("validacion", "Detenido por validacion"),
        ("error_tecnico", "Error tecnico"),
        ("completado", "Completado"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="invitaciones_registro_paciente")
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    token_preview = models.CharField(max_length=16)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    fecha_expiracion = models.DateTimeField()
    fecha_completada = models.DateTimeField(blank=True, null=True)
    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitaciones_registro",
    )
    preconsulta = models.OneToOneField(
        PreconsultaClinica,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitacion_registro",
    )
    creada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitaciones_registro_paciente_creadas",
    )
    ip_completada = models.GenericIPAddressField(blank=True, null=True)
    fecha_primera_apertura = models.DateTimeField(blank=True, null=True)
    fecha_ultima_actividad = models.DateTimeField(blank=True, null=True)
    paso_maximo = models.PositiveSmallIntegerField(default=0)
    cantidad_aperturas = models.PositiveIntegerField(default=0)
    intentos_envio = models.PositiveIntegerField(default=0)
    fecha_ultimo_intento = models.DateTimeField(blank=True, null=True)
    ultimo_resultado = models.CharField(
        max_length=20,
        choices=RESULTADO_CHOICES,
        default="sin_intento",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        indexes = [
            models.Index(fields=["empresa", "estado", "fecha_expiracion"]),
        ]

    @property
    def vigente(self):
        return self.estado == "pendiente" and self.fecha_expiracion > timezone.now()

    def __str__(self):
        return f"Registro nuevo paciente {self.token_preview} - {self.get_estado_display()}"


class MedicamentoPrescrito(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="medicamentos_prescritos")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="medicamentos_prescritos")
    evento = models.ForeignKey(ExpedienteEvento, on_delete=models.SET_NULL, null=True, blank=True, related_name="medicamentos")
    tratamiento = models.ForeignKey(TratamientoPaciente, on_delete=models.SET_NULL, null=True, blank=True, related_name="medicamentos")
    medicamento = models.CharField(max_length=180)
    dosis = models.CharField(max_length=120)
    frecuencia = models.CharField(max_length=120)
    duracion = models.CharField(max_length=120, blank=True, null=True)
    indicaciones = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    fecha_prescripcion = models.DateField(default=timezone.localdate)

    class Meta:
        ordering = ["-fecha_prescripcion", "medicamento"]
        verbose_name = "Medicamento prescrito"
        verbose_name_plural = "Medicamentos prescritos"

    def __str__(self):
        return f"{self.medicamento} - {self.paciente.nombre}"


class ConsentimientoClinico(models.Model):
    ESTADO_CHOICES = [
        ("pendiente", "Pendiente"),
        ("firmado", "Firmado"),
        ("revocado", "Revocado"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="consentimientos_clinicos")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="consentimientos")
    tratamiento = models.ForeignKey(TratamientoPaciente, on_delete=models.SET_NULL, null=True, blank=True, related_name="consentimientos")
    cita = models.ForeignKey(CitaClinica, on_delete=models.SET_NULL, null=True, blank=True, related_name="consentimientos")
    titulo = models.CharField(max_length=180)
    version = models.CharField(max_length=40, default="1.0")
    contenido = models.TextField()
    firmado_por = models.CharField(max_length=160, blank=True, null=True)
    fecha_firma = models.DateTimeField(blank=True, null=True)
    archivo = models.FileField(upload_to="clinica/consentimientos/", blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_creacion"]
        verbose_name = "Consentimiento clinico"
        verbose_name_plural = "Consentimientos clinicos"

    def __str__(self):
        return f"{self.titulo} - {self.paciente.nombre}"


class ExamenPaciente(models.Model):
    TIPO_CHOICES = [
        ("laboratorio", "Laboratorio"),
        ("imagen", "Imagen / radiologia"),
        ("preoperatorio", "Preoperatorio"),
        ("otro", "Otro"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="examenes_pacientes")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="examenes")
    titulo = models.CharField(max_length=180)
    tipo = models.CharField(max_length=30, choices=TIPO_CHOICES, default="laboratorio")
    fecha_examen = models.DateField(default=timezone.localdate)
    laboratorio = models.CharField(max_length=180, blank=True, null=True)
    descripcion = models.TextField(blank=True, null=True)
    archivo = models.FileField(upload_to="clinica/examenes/")
    subido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_examen", "-fecha_creacion"]
        verbose_name = "Examen de paciente"
        verbose_name_plural = "Examenes de pacientes"

    def __str__(self):
        return f"{self.titulo} - {self.paciente.nombre}"

    @property
    def es_imagen(self):
        nombre = (self.archivo.name or "").lower()
        return nombre.endswith((".jpg", ".jpeg", ".png", ".webp"))


class DocumentoClinicoPaciente(models.Model):
    CATEGORIA_CHOICES = [
        ("laboratorio", "Trabajos de laboratorio"),
        ("radiologico", "Solicitud estudio radiologico"),
        ("documento", "Documentos"),
        ("remision", "Remision y contraremision"),
        ("detalle_remision", "Detalle remisiones"),
        ("incapacidad", "Incapacidades"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="documentos_clinicos_pacientes")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="documentos_clinicos")
    categoria = models.CharField(max_length=40, choices=CATEGORIA_CHOICES)
    titulo = models.CharField(max_length=180)
    fecha_documento = models.DateField(default=timezone.localdate)
    entidad = models.CharField(max_length=180, blank=True, null=True)
    descripcion = models.TextField(blank=True, null=True)
    archivo = models.FileField(upload_to="clinica/documentos/", blank=True, null=True)
    profesional = models.ForeignKey(
        ProfesionalSalud,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documentos_clinicos_emitidos",
    )
    fecha_inicio = models.DateField(blank=True, null=True)
    fecha_fin = models.DateField(blank=True, null=True)
    dias = models.PositiveIntegerField(blank=True, null=True)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_documento", "-fecha_creacion"]
        verbose_name = "Documento clinico de paciente"
        verbose_name_plural = "Documentos clinicos de pacientes"

    def __str__(self):
        return f"{self.get_categoria_display()} - {self.titulo} - {self.paciente.nombre}"

    @property
    def es_imagen(self):
        nombre = (self.archivo.name or "").lower()
        return nombre.endswith((".jpg", ".jpeg", ".png", ".webp"))

    @property
    def es_pdf(self):
        return (self.archivo.name or "").lower().endswith(".pdf")


def manual_receta_upload_to(instance, filename):
    nombre = get_valid_filename(Path(filename or "manual.pdf").name) or "manual.pdf"
    return f"clinica/manuales_recetas/empresa_{instance.empresa_id}/{nombre}"


class ManualReceta(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="manuales_recetas")
    titulo = models.CharField(max_length=180)
    descripcion = models.TextField(blank=True)
    archivo = models.FileField(upload_to=manual_receta_upload_to)
    activo = models.BooleanField(default=True)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="manuales_recetas_creados",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["titulo", "id"]
        verbose_name = "Manual de receta"
        verbose_name_plural = "Manuales de recetas"

    def __str__(self):
        return self.titulo


class EnvioManualPDF(models.Model):
    CANAL_WHATSAPP = "whatsapp"
    CANAL_WHATSAPP_MANUAL = "whatsapp_manual"
    CANAL_CORREO = "correo"
    CANAL_CHOICES = [
        (CANAL_WHATSAPP, "WhatsApp"),
        (CANAL_WHATSAPP_MANUAL, "WhatsApp Web"),
        (CANAL_CORREO, "Correo"),
    ]
    ESTADO_PREPARADO = "preparado"
    ESTADO_ENVIADO = "enviado"
    ESTADO_PARCIAL = "parcial"
    ESTADO_FALLIDO = "fallido"
    ESTADO_CHOICES = [
        (ESTADO_PREPARADO, "Preparado manualmente"),
        (ESTADO_ENVIADO, "Enviado"),
        (ESTADO_PARCIAL, "Envío parcial"),
        (ESTADO_FALLIDO, "Fallido"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="envios_manuales_pdf")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="envios_manuales_pdf")
    manuales = models.ManyToManyField(ManualReceta, related_name="envios")
    fecha_envio = models.DateTimeField(auto_now_add=True)
    enviado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="envios_manuales_pdf",
    )
    canal = models.CharField(max_length=20, choices=CANAL_CHOICES)
    destinatario = models.CharField(max_length=254)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default=ESTADO_ENVIADO)
    detalle_error = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_envio", "-id"]
        verbose_name = "Envío de manual PDF"
        verbose_name_plural = "Envíos de manuales PDF"

    def __str__(self):
        fecha = self.fecha_envio.strftime("%d/%m/%Y %H:%M") if self.fecha_envio else "sin fecha"
        return f"{self.paciente.nombre} · {self.get_canal_display()} · {fecha}"


class RecetaMedica(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="recetas_medicas")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="recetas")
    fecha = models.DateField(default=timezone.localdate)
    diagnostico = models.CharField(max_length=240, blank=True, null=True)
    indicaciones = models.TextField(help_text="Detalle libre de medicamentos, dosis, frecuencia, duracion e indicaciones.")
    productos = models.ManyToManyField(Producto, blank=True, related_name="recetas_clinicas")
    manuales = models.ManyToManyField(ManualReceta, blank=True, related_name="recetas")
    profesional = models.ForeignKey(ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True, related_name="recetas_emitidas")
    observaciones = models.TextField(blank=True, null=True)
    creada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha", "-fecha_creacion"]
        verbose_name = "Receta medica"
        verbose_name_plural = "Recetas medicas"

    def __str__(self):
        return f"Receta {self.fecha:%d/%m/%Y} - {self.paciente.nombre}"


class RecetaMedicaDetalle(models.Model):
    receta = models.ForeignKey(RecetaMedica, on_delete=models.CASCADE, related_name="detalles_medicamentos")
    producto = models.ForeignKey(
        Producto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="detalles_recetas_clinicas",
    )
    medicamento_manual = models.CharField(max_length=220, blank=True)
    cantidad = models.CharField(max_length=100, blank=True)
    indicaciones = models.TextField(blank=True)
    observaciones = models.TextField(blank=True)
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["orden", "id"]
        verbose_name = "Detalle de receta medica"
        verbose_name_plural = "Detalles de recetas medicas"

    @property
    def nombre_medicamento(self):
        return self.producto.nombre if self.producto_id else self.medicamento_manual

    def clean(self):
        super().clean()
        if not self.producto_id and not (self.medicamento_manual or "").strip():
            raise ValidationError({"medicamento_manual": "Seleccione o escriba un medicamento."})
        if self.producto_id and self.receta_id and self.producto.empresa_id != self.receta.empresa_id:
            raise ValidationError({"producto": "El producto no pertenece a la empresa de la receta."})

    def __str__(self):
        return f"{self.nombre_medicamento} - {self.receta}"


class PlantillaReceta(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="plantillas_recetas")
    nombre = models.CharField(max_length=180)
    diagnostico = models.CharField(max_length=240, blank=True)
    indicaciones_generales = models.TextField(blank=True)
    observaciones = models.TextField(blank=True)
    activa = models.BooleanField(default=True)
    creada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plantillas_recetas_creadas",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(fields=["empresa", "nombre"], name="uniq_plantilla_receta_empresa_nombre"),
        ]
        verbose_name = "Plantilla de receta"
        verbose_name_plural = "Plantillas de recetas"

    def __str__(self):
        return f"{self.nombre} - {self.empresa.nombre}"


class PlantillaRecetaDetalle(models.Model):
    plantilla = models.ForeignKey(PlantillaReceta, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey(
        Producto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="detalles_plantillas_recetas",
    )
    medicamento_manual = models.CharField(max_length=220, blank=True)
    cantidad = models.CharField(max_length=100, blank=True)
    indicaciones = models.TextField(blank=True)
    observaciones = models.TextField(blank=True)
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["orden", "id"]
        verbose_name = "Detalle de plantilla de receta"
        verbose_name_plural = "Detalles de plantillas de recetas"

    @property
    def nombre_medicamento(self):
        return self.producto.nombre if self.producto_id else self.medicamento_manual

    def clean(self):
        super().clean()
        if not self.producto_id and not (self.medicamento_manual or "").strip():
            raise ValidationError({"medicamento_manual": "Seleccione o escriba un medicamento."})
        if self.producto_id and self.plantilla_id and self.producto.empresa_id != self.plantilla.empresa_id:
            raise ValidationError({"producto": "El producto no pertenece a la empresa de la plantilla."})

    def __str__(self):
        return f"{self.nombre_medicamento} - {self.plantilla.nombre}"


class SeguimientoPostOperatorio(models.Model):
    ESTADO_CHOICES = [
        ("pendiente", "Pendiente"),
        ("contactado", "Contactado"),
        ("requiere_revision", "Requiere revision"),
        ("cerrado", "Cerrado"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="seguimientos_postoperatorios")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="seguimientos_postoperatorios")
    tratamiento = models.ForeignKey(TratamientoPaciente, on_delete=models.CASCADE, related_name="seguimientos_postoperatorios")
    fecha_programada = models.DateField()
    tipo = models.CharField(max_length=120, default="Control postoperatorio")
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    notas = models.TextField(blank=True, null=True)
    signos_alarma = models.TextField(blank=True, null=True)
    proxima_revision = models.DateField(blank=True, null=True)

    class Meta:
        ordering = ["fecha_programada"]
        verbose_name = "Seguimiento postoperatorio"
        verbose_name_plural = "Seguimientos postoperatorios"

    def __str__(self):
        return f"{self.paciente.nombre} - {self.fecha_programada:%d/%m/%Y}"


class GastoAdicional(models.Model):
    """Documento clínico interno; su numeración es independiente del CAI."""

    empresa = models.ForeignKey(Empresa, on_delete=models.PROTECT, related_name="gastos_adicionales")
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name="gastos_adicionales")
    profesional = models.ForeignKey(
        ProfesionalSalud, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="gastos_adicionales",
    )
    profesional_nombre = models.CharField(max_length=160, default="Dr. Luis González", editable=False)
    tipo_cirugia = models.CharField(max_length=64, blank=True, default="")
    tipo_cirugia_nombre = models.CharField(max_length=220, blank=True, default="")
    fecha = models.DateField(default=timezone.localdate, db_index=True)
    correlativo = models.PositiveIntegerField(editable=False)
    numero = models.CharField(max_length=24, editable=False)
    observacion = models.TextField(blank=True)
    precio_incluye_impuesto = models.BooleanField(default=False, editable=False)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="gastos_adicionales_creados",
    )
    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="gastos_adicionales_actualizados",
    )
    factura = models.OneToOneField(
        "facturacion.Factura", on_delete=models.PROTECT, null=True, blank=True,
        related_name="gasto_adicional_origen",
    )
    convertido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="gastos_adicionales_convertidos",
    )
    fecha_conversion = models.DateTimeField(null=True, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        verbose_name = "Gasto adicional"
        verbose_name_plural = "Gastos adicionales"
        constraints = [
            models.UniqueConstraint(fields=["empresa", "numero"], name="uniq_ga_empresa_numero"),
            models.UniqueConstraint(fields=["empresa", "correlativo"], name="uniq_ga_empresa_correlativo"),
        ]

    def __str__(self):
        return f"{self.numero} - {self.paciente.nombre}"

    @property
    def estado(self):
        return "facturado" if self.factura_id and self.factura.estado == "emitida" else "pendiente"

    def get_estado_display(self):
        return "Facturado" if self.estado == "facturado" else "Pendiente"

    @property
    def editable(self):
        return not self.factura_id

    @property
    def tipo_cirugia_label(self):
        from .catalogo_cirugias_gastos_adicionales import nombre_cirugia_gasto_adicional
        return self.tipo_cirugia_nombre or nombre_cirugia_gasto_adicional(self.tipo_cirugia)

    def clean(self):
        super().clean()
        if self.paciente_id and self.empresa_id and self.paciente.empresa_id != self.empresa_id:
            raise ValidationError({"paciente": "El paciente debe pertenecer a la empresa del documento."})
        if self.profesional_id and self.empresa_id and self.profesional.empresa_id != self.empresa_id:
            raise ValidationError({"profesional": "El profesional debe pertenecer a la empresa del documento."})
        if self.factura_id and self.empresa_id and self.factura.empresa_id != self.empresa_id:
            raise ValidationError({"factura": "La factura debe pertenecer a la empresa del documento."})
        if self.tipo_cirugia:
            from .catalogo_cirugias_gastos_adicionales import nombre_cirugia_gasto_adicional
            if not nombre_cirugia_gasto_adicional(self.tipo_cirugia):
                raise ValidationError({"tipo_cirugia": "Seleccione un tipo de cirugía válido."})
        if self.subtotal < 0 or self.total < 0:
            raise ValidationError("El total del documento no puede ser negativo.")

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self._state.adding:
                # Esta fila existe antes del primer GA y serializa la numeración
                # también cuando todavía no hay documentos de la empresa.
                Empresa.objects.select_for_update().get(pk=self.empresa_id)
                ultimo = type(self).objects.filter(empresa_id=self.empresa_id).aggregate(
                    ultimo=Max("correlativo")
                )["ultimo"] or 0
                self.correlativo = ultimo + 1
                self.numero = f"GA-{self.correlativo:06d}"
                from facturacion.views import _precios_incluyen_impuesto
                self.precio_incluye_impuesto = _precios_incluyen_impuesto(self.empresa)
            else:
                original = type(self).objects.select_for_update().get(pk=self.pk)
                if (
                    self.empresa_id != original.empresa_id
                    or self.numero != original.numero
                    or self.correlativo != original.correlativo
                    or self.creado_por_id != original.creado_por_id
                    or self.precio_incluye_impuesto != original.precio_incluye_impuesto
                ):
                    raise ValidationError("La empresa, numeración, autor y configuración original no se pueden cambiar.")
                if original.factura_id:
                    campos_inmutables = (
                        "paciente_id", "profesional_id", "fecha", "observacion", "subtotal", "total",
                        "factura_id", "convertido_por_id", "fecha_conversion", "actualizado_por_id",
                        "tipo_cirugia", "tipo_cirugia_nombre", "profesional_nombre",
                    )
                    if any(getattr(self, campo) != getattr(original, campo) for campo in campos_inmutables):
                        raise ValidationError("El gasto ya tiene una factura vinculada y se conserva como documento histórico.")
            self.full_clean()
            super().save(*args, **kwargs)

    def calcular_totales(self):
        self.subtotal = sum((linea.subtotal for linea in self.lineas.all()), Decimal("0.00"))
        self.total = self.subtotal

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            original = type(self).objects.select_for_update().get(pk=self.pk)
            if original.factura_id:
                raise ValidationError("El gasto con factura vinculada debe conservarse como documento histórico.")
            return super().delete(*args, **kwargs)


class LineaGastoAdicional(models.Model):
    gasto = models.ForeignKey(GastoAdicional, on_delete=models.CASCADE, related_name="lineas")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="lineas_gastos_adicionales")
    descripcion = models.CharField(max_length=255, blank=True)
    cantidad = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))],
    )
    precio_unitario = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))],
    )
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)

    class Meta:
        ordering = ["id"]
        verbose_name = "Línea de gasto adicional"
        verbose_name_plural = "Líneas de gastos adicionales"

    def __str__(self):
        return self.descripcion

    def clean(self):
        super().clean()
        from .catalogo_gastos_adicionales import producto_permitido_gasto
        if self.producto_id and self.gasto_id and not producto_permitido_gasto(self.gasto.empresa, self.producto):
            raise ValidationError({"producto": "El producto no pertenece al catálogo permitido de Gastos Adicionales."})
        if self.gasto_id and self.gasto.factura_id:
            raise ValidationError("No se pueden modificar las líneas de un gasto con factura vinculada.")

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self.gasto_id:
                self.gasto = GastoAdicional.objects.select_for_update().get(pk=self.gasto_id)
            if self.pk:
                original = type(self).objects.get(pk=self.pk)
                if original.gasto_id != self.gasto_id:
                    raise ValidationError("Una línea no puede trasladarse a otro documento.")
            if self._state.adding or (self.pk and original.producto_id != self.producto_id):
                self.descripcion = self.producto.nombre
            # Valida cantidad y precio antes de multiplicar para rechazar valores
            # no finitos, negativos o con más precisión que Facturación.
            self.full_clean(exclude=["subtotal"])
            self.subtotal = (self.cantidad * self.precio_unitario).quantize(Decimal("0.01"))
            self.full_clean()
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            gasto = GastoAdicional.objects.select_for_update().get(pk=self.gasto_id)
            if gasto.factura_id:
                raise ValidationError("No se pueden eliminar líneas de un gasto con factura vinculada.")
            return super().delete(*args, **kwargs)
