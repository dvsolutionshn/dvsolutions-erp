import json
import unicodedata
from datetime import datetime, timedelta

from django import forms
from django.utils import timezone

from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
from facturacion.models import Cliente, Producto
from clinica.models import Paciente, ProfesionalSalud, ServicioClinico, asegurar_profesionales_agenda_base
from clinica.widgets_citas import PacienteCitaSelect

from .availability import bloqueos_en_conflicto, rango_bloqueo
from .constants import EMPRESA_RECORDATORIOS_CITA_AUTOMATICOS, EMPRESAS_WHATSAPP_CITAS
from .models import (
    BloqueoDisponibilidadMedica,
    CampaniaMarketing,
    CitaCliente,
    ConfiguracionCRM,
    OpcionServicioAgenda,
    PlantillaMensaje,
    ProgramaCamaraHiperbarica,
    ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica,
    SesionTerapiaPostQuirurgica,
)


def _normalizar_texto(valor):
    return (
        unicodedata.normalize("NFKD", str(valor or ""))
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        if not data:
            return []
        if not isinstance(data, (list, tuple)):
            data = [data]
        return [super(MultipleFileField, self).clean(item, initial) for item in data if item]


class SeleccionUnicaCheckboxField(forms.MultipleChoiceField):
    """Presenta opciones como casillas, pero conserva un unico valor en el modelo."""

    widget = forms.CheckboxSelectMultiple

    def prepare_value(self, value):
        if isinstance(value, str):
            return [value] if value else []
        return value

    def clean(self, value):
        valores = super().clean(value)
        if len(valores) > 1:
            raise forms.ValidationError("Seleccione solamente una opción.")
        return valores[0] if valores else ""


class ProgramaCamaraHiperbaricaForm(forms.ModelForm):
    class Meta:
        model = ProgramaCamaraHiperbarica
        fields = [
            "cirugia",
            "fecha_cirugia",
            "indicacion",
            "programa",
            "programa_otro",
            "orden_medica",
        ]
        widgets = {
            "fecha_cirugia": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "indicacion": forms.Textarea(attrs={"rows": 2}),
            "orden_medica": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "cirugia": "Cirugía o procedimiento relacionado",
            "fecha_cirugia": "Fecha de cirugía",
            "indicacion": "Indicación médica",
            "programa": "Programa indicado",
            "programa_otro": "Otro programa",
            "orden_medica": "Orden médica",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fecha_cirugia"].input_formats = ["%Y-%m-%d"]


class SesionCamaraHiperbaricaForm(forms.ModelForm):
    CAMPOS_SI_NO = [
        "estado_general_estable",
        "sin_fiebre",
        "sin_dificultad_respiratoria",
        "sin_dolor_toracico",
        "sin_sintomas_neurologicos",
        "sin_dolor_oido",
        "compensa_ambos_oidos",
        "area_quirurgica_revisada",
        "seguridad_camara_verificada",
        "apto_para_sesion",
    ]
    CAMPOS_REQUERIDOS_FINALIZAR = CAMPOS_SI_NO + [
        "observaciones_previas",
        "presion_arterial_antes",
        "saturacion_oxigeno_antes",
        "presion_camara",
        "tiempo_minutos",
        "compensacion_oidos",
        "tolerancia",
        "presion_arterial_despues",
        "saturacion_oxigeno_despues",
        "evolucion_evento_adverso",
        "firma_control_previo",
        "firma_parametros",
        "nota_enfermeria",
        "firma_enfermeria",
    ]

    estado_general_estable = SeleccionUnicaCheckboxField(
        label="Estado general estable", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    sin_fiebre = SeleccionUnicaCheckboxField(
        label="Sin fiebre", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    sin_dificultad_respiratoria = SeleccionUnicaCheckboxField(
        label="Sin dificultad respiratoria", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    sin_dolor_toracico = SeleccionUnicaCheckboxField(
        label="Sin dolor torácico", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    sin_sintomas_neurologicos = SeleccionUnicaCheckboxField(
        label="Sin síntomas neurológicos", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    sin_dolor_oido = SeleccionUnicaCheckboxField(
        label="Sin dolor de oído", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    compensa_ambos_oidos = SeleccionUnicaCheckboxField(
        label="Compensa ambos oídos", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    area_quirurgica_revisada = SeleccionUnicaCheckboxField(
        label="Área quirúrgica revisada", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    seguridad_camara_verificada = SeleccionUnicaCheckboxField(
        label="Seguridad de la cámara verificada", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    apto_para_sesion = SeleccionUnicaCheckboxField(
        label="Apto para la sesión", choices=SesionCamaraHiperbarica.RESPUESTA_CHOICES, required=False
    )
    tolerancia = SeleccionUnicaCheckboxField(
        label="Tolerancia", choices=SesionCamaraHiperbarica.TOLERANCIA_CHOICES, required=False
    )

    class Meta:
        model = SesionCamaraHiperbarica
        fields = [
            "numero_sesion",
            "numero_sesion_adicional",
            "estado_general_estable",
            "sin_fiebre",
            "sin_dificultad_respiratoria",
            "sin_dolor_toracico",
            "sin_sintomas_neurologicos",
            "sin_dolor_oido",
            "compensa_ambos_oidos",
            "area_quirurgica_revisada",
            "seguridad_camara_verificada",
            "apto_para_sesion",
            "observaciones_previas",
            "firma_control_previo",
            "presion_arterial_antes",
            "saturacion_oxigeno_antes",
            "presion_camara",
            "tiempo_minutos",
            "compensacion_oidos",
            "tolerancia",
            "presion_arterial_despues",
            "saturacion_oxigeno_despues",
            "evolucion_evento_adverso",
            "firma_parametros",
            "nota_enfermeria",
            "firma_enfermeria",
        ]
        widgets = {
            "numero_sesion": forms.NumberInput(attrs={"min": 1, "max": 22}),
            "numero_sesion_adicional": forms.NumberInput(attrs={"min": 1, "max": 22}),
            "observaciones_previas": forms.Textarea(attrs={"rows": 3}),
            "evolucion_evento_adverso": forms.Textarea(attrs={"rows": 3}),
            "nota_enfermeria": forms.Textarea(attrs={"rows": 4}),
            "tiempo_minutos": forms.NumberInput(attrs={"min": 1, "max": 300}),
        }
        labels = {
            "numero_sesion": "Número de sesión",
            "numero_sesion_adicional": "Segunda sesión (opcional)",
            "observaciones_previas": "Observaciones del control previo",
            "firma_control_previo": "Nombre y firma del personal que autoriza",
            "presion_arterial_antes": "Presión arterial antes",
            "saturacion_oxigeno_antes": "Saturación de oxígeno antes",
            "presion_camara": "Presión de cámara",
            "tiempo_minutos": "Tiempo en minutos",
            "compensacion_oidos": "Compensación de oídos",
            "presion_arterial_despues": "Presión arterial después",
            "saturacion_oxigeno_despues": "Saturación de oxígeno después",
            "evolucion_evento_adverso": "Evolución o evento adverso",
            "firma_parametros": "Nombre y firma del control de parámetros",
            "nota_enfermeria": "Observaciones y nota de enfermería",
            "firma_enfermeria": "Nombre y firma de enfermería",
        }

    def __init__(self, *args, finalizar=False, bloqueada=False, **kwargs):
        self.finalizar = finalizar
        self.bloqueada = bloqueada
        super().__init__(*args, **kwargs)
        if bloqueada:
            for campo in self.fields.values():
                campo.disabled = True

    def clean(self):
        datos = super().clean()
        if self.finalizar:
            for nombre in self.CAMPOS_REQUERIDOS_FINALIZAR:
                valor = datos.get(nombre)
                if valor in (None, "", []):
                    self.add_error(nombre, "Complete este campo antes de finalizar la sesión.")
        return datos


class ProgramaTerapiaPostQuirurgicaForm(forms.ModelForm):
    class Meta:
        model = ProgramaTerapiaPostQuirurgica
        fields = ["cirugia", "fecha_cirugia"]
        widgets = {"fecha_cirugia": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
        labels = {"cirugia": "Cirugía realizada", "fecha_cirugia": "Fecha de cirugía"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fecha_cirugia"].input_formats = ["%Y-%m-%d"]


class SesionTerapiaPostQuirurgicaForm(forms.ModelForm):
    fase = forms.TypedChoiceField(
        label="Fase del tratamiento",
        choices=(("", "Seleccione la fase"), *SesionTerapiaPostQuirurgica.FASE_CHOICES),
        coerce=int,
        required=True,
    )
    estado_paciente = forms.MultipleChoiceField(
        label="Estado del paciente",
        choices=SesionTerapiaPostQuirurgica.ESTADO_PACIENTE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    equipos_utilizados = forms.MultipleChoiceField(
        label="Protocolo / equipos utilizados",
        choices=SesionTerapiaPostQuirurgica.EQUIPO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    cuidados_realizados = forms.MultipleChoiceField(
        label="Terapia manual y cuidados",
        choices=SesionTerapiaPostQuirurgica.CUIDADO_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    CAMPOS_REQUERIDOS_FINALIZAR = [
        "hora_inicio", "hora_finalizacion", "presion_arterial", "frecuencia_cardiaca",
        "frecuencia_respiratoria", "saturacion_oxigeno", "temperatura", "escala_dolor",
        "estado_paciente", "equipos_utilizados", "minutos_area", "cuidados_realizados",
        "nota_enfermeria", "enfermera_nombre", "firma_enfermeria",
    ]

    class Meta:
        model = SesionTerapiaPostQuirurgica
        fields = [
            "fase", "numero_sesion", "numero_sesion_adicional", "hora_inicio", "hora_finalizacion", "presion_arterial",
            "frecuencia_cardiaca", "frecuencia_respiratoria", "saturacion_oxigeno",
            "temperatura", "escala_dolor", "estado_paciente", "equipos_utilizados",
            "minutos_area", "cuidados_realizados", "cuidado_otro", "nota_enfermeria",
            "enfermera_nombre", "firma_enfermeria",
        ]
        widgets = {
            "numero_sesion": forms.NumberInput(attrs={"min": 1}),
            "numero_sesion_adicional": forms.NumberInput(attrs={"min": 1}),
            "hora_inicio": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "hora_finalizacion": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "escala_dolor": forms.NumberInput(attrs={"min": 0, "max": 10}),
            "nota_enfermeria": forms.Textarea(attrs={"rows": 4}),
        }
        labels = {
            "fase": "Fase del tratamiento", "numero_sesion": "Sesión", "numero_sesion_adicional": "Segunda sesión (opcional)", "hora_inicio": "Hora inicio", "hora_finalizacion": "Hora final",
            "presion_arterial": "PA", "frecuencia_cardiaca": "FC", "frecuencia_respiratoria": "FR",
            "saturacion_oxigeno": "SpO₂", "temperatura": "Temperatura", "escala_dolor": "Dolor /10",
            "minutos_area": "Minutos / área", "cuidado_otro": "Otro cuidado",
            "nota_enfermeria": "Nota de enfermería", "enfermera_nombre": "Nombre de enfermera",
            "firma_enfermeria": "Firma",
        }

    def __init__(self, *args, finalizar=False, bloqueada=False, **kwargs):
        self.finalizar = finalizar
        super().__init__(*args, **kwargs)
        self.fields["hora_inicio"].input_formats = ["%H:%M"]
        self.fields["hora_finalizacion"].input_formats = ["%H:%M"]
        if bloqueada:
            for campo in self.fields.values():
                campo.disabled = True

    def clean(self):
        datos = super().clean()
        if self.finalizar:
            for nombre in self.CAMPOS_REQUERIDOS_FINALIZAR:
                if datos.get(nombre) in (None, "", []):
                    self.add_error(nombre, "Complete este campo antes de finalizar la sesión.")
        if "otro" in (datos.get("cuidados_realizados") or []) and not (datos.get("cuidado_otro") or "").strip():
            self.add_error("cuidado_otro", "Especifique el otro cuidado realizado.")
        return datos


class ConfiguracionCRMForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionCRM
        fields = [
            "whatsapp_activo",
            "whatsapp_api_version",
            "whatsapp_phone_number_id",
            "whatsapp_business_account_id",
            "whatsapp_token",
            "whatsapp_numero_prueba",
            "whatsapp_plantilla_prueba",
            "whatsapp_idioma_plantilla",
            "whatsapp_plantilla_marketing",
            "whatsapp_idioma_marketing",
            "whatsapp_plantilla_cita",
            "whatsapp_idioma_cita",
            "whatsapp_cita_incluir_enlace",
            "mensaje_cita_confirmacion",
            "mensaje_cita_recordatorio_7_dias",
            "mensaje_cita_recordatorio_3_dias",
            "mensaje_cita_recordatorio_1_dia",
            "mensaje_cita_cancelada",
            "mensaje_cita_reagendada",
            "whatsapp_plantilla_preconsulta",
            "whatsapp_idioma_preconsulta",
            "remitente_correo",
            "recordatorio_cumpleanos_activo",
            "cumpleanos_recordatorio_1_dia",
            "cumpleanos_recordatorio_7_dias",
            "recordatorio_citas_activo",
            "dias_alerta_producto",
        ]
        widgets = {
            "whatsapp_token": forms.PasswordInput(render_value=True),
            "mensaje_cita_confirmacion": forms.Textarea(attrs={"rows": 2}),
            "mensaje_cita_recordatorio_7_dias": forms.Textarea(attrs={"rows": 2}),
            "mensaje_cita_recordatorio_3_dias": forms.Textarea(attrs={"rows": 2}),
            "mensaje_cita_recordatorio_1_dia": forms.Textarea(attrs={"rows": 2}),
            "mensaje_cita_cancelada": forms.Textarea(attrs={"rows": 2}),
            "mensaje_cita_reagendada": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "whatsapp_numero_prueba": "Numero destinatario para pruebas",
            "whatsapp_cita_incluir_enlace": "La plantilla de citas incluye enlace de confirmacion",
            "mensaje_cita_confirmacion": "Texto para confirmacion de cita",
            "mensaje_cita_recordatorio_7_dias": "Texto para recordatorio 5 dias antes",
            "mensaje_cita_recordatorio_3_dias": "Texto para recordatorio 3 dias antes",
            "mensaje_cita_recordatorio_1_dia": "Texto para recordatorio 1 dia antes",
            "mensaje_cita_cancelada": "Texto para cita cancelada",
            "mensaje_cita_reagendada": "Texto para cita reagendada",
            "whatsapp_plantilla_preconsulta": "Plantilla WhatsApp para preconsulta",
            "whatsapp_idioma_preconsulta": "Idioma plantilla preconsulta",
            "recordatorio_cumpleanos_activo": "Enviar cumpleaños automaticamente",
            "cumpleanos_recordatorio_1_dia": "Enviar 1 día antes",
            "cumpleanos_recordatorio_7_dias": "Enviar 7 días antes",
        }
        help_texts = {
            "whatsapp_token": "Token de Meta/WhatsApp Cloud API. Guardalo solo si el cliente ya tiene credenciales.",
            "whatsapp_numero_prueba": "Numero autorizado para probar, con codigo de pais. Ejemplo: 50499999999.",
            "whatsapp_plantilla_prueba": "Para pruebas de Meta normalmente se usa hello_world.",
            "whatsapp_idioma_plantilla": "Para hello_world normalmente es en_US.",
            "whatsapp_plantilla_marketing": "Nombre exacto de la plantilla comercial aprobada en Meta. Puede ser el mismo nombre para varias empresas si comparten WhatsApp Business. Ejemplo: promo_general_imagen.",
            "whatsapp_idioma_marketing": "Idioma aprobado de la plantilla comercial. Para Spanish normalmente usa es.",
            "whatsapp_plantilla_cita": "Nombre exacto de la plantilla transaccional aprobada en Meta. Puede reutilizarse en varias empresas. Debe tener 6 variables: paciente, aviso, fecha, hora, tipo de consulta y profesional.",
            "whatsapp_idioma_cita": "Código de idioma aprobado para la plantilla de citas, normalmente es.",
            "whatsapp_cita_incluir_enlace": "Activalo solo cuando la plantilla aprobada en Meta tenga la variable del enlace para confirmar o cancelar la cita.",
            "mensaje_cita_confirmacion": "Texto que viaja como variable aviso. Ejemplo: confirmacion de cita.",
            "mensaje_cita_recordatorio_7_dias": "Texto que viaja como variable aviso. Ejemplo: recordatorio: faltan cinco dias.",
            "mensaje_cita_recordatorio_3_dias": "Texto que viaja como variable aviso. Ejemplo: recordatorio: faltan tres dias.",
            "mensaje_cita_recordatorio_1_dia": "Texto que viaja como variable aviso. Ejemplo: recordatorio: su cita es manana.",
            "mensaje_cita_cancelada": "Texto que viaja como variable aviso cuando se cancela desde el calendario.",
            "mensaje_cita_reagendada": "Texto que viaja como variable aviso cuando se cambia la fecha u hora.",
            "whatsapp_plantilla_preconsulta": "Nombre exacto aprobado en Meta. Puede reutilizarse en varias empresas. Debe tener 3 variables de cuerpo: paciente, tipo de preconsulta y enlace seguro.",
            "whatsapp_idioma_preconsulta": "Idioma exacto aprobado para esa plantilla. Si Meta la aprobo como Spanish, normalmente usa es.",
            "recordatorio_cumpleanos_activo": "El sistema revisa clientes activos con fecha de nacimiento y usa la plantilla activa de tipo Cumpleanos.",
            "cumpleanos_recordatorio_1_dia": "Programa el saludo a las 9:00 AM un dia antes del cumpleaños.",
            "cumpleanos_recordatorio_7_dias": "Programa el saludo a las 9:00 AM siete dias antes del cumpleaños.",
            "dias_alerta_producto": "Dias antes para alertar productos con fecha de seguimiento o vencimiento.",
        }


class PlantillaMensajeForm(forms.ModelForm):
    class Meta:
        model = PlantillaMensaje
        fields = ["nombre", "tipo", "canal", "asunto", "mensaje", "imagen_promocional", "activa"]
        widgets = {
            "mensaje": forms.Textarea(attrs={"rows": 6, "placeholder": "Ejemplo: Hola {{cliente}}, en {{empresa}} queremos celebrar contigo. Tenemos una atención especial por tu cumpleaños."}),
        }
        help_texts = {
            "mensaje": "Variables disponibles: {{cliente}}, {{empresa}}, {{fecha}}, {{producto}}.",
            "imagen_promocional": "Opcional. Se usa en campañas con imagen.",
        }


class CampaniaMarketingForm(forms.ModelForm):
    class Meta:
        model = CampaniaMarketing
        fields = ["nombre", "plantilla", "audiencia", "fecha_programada", "estado"]
        widgets = {
            "fecha_programada": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop("empresa", None)
        super().__init__(*args, **kwargs)
        if empresa:
            self.fields["plantilla"].queryset = PlantillaMensaje.objects.filter(empresa=empresa, activa=True)
        else:
            self.fields["plantilla"].queryset = PlantillaMensaje.objects.none()


class BloqueoDisponibilidadMedicaForm(forms.ModelForm):
    HORAS_12 = [
        (f"{hora:02d}:{minuto:02d}", f"{hora}:{minuto:02d}")
        for hora in range(1, 13)
        for minuto in (0, 15, 30, 45)
    ]
    PERIODOS = (("AM", "AM"), ("PM", "PM"))

    hora_inicio = forms.ChoiceField(label="Hora de inicio", required=False, choices=HORAS_12)
    hora_inicio_periodo = forms.ChoiceField(label="AM / PM inicio", required=False, choices=PERIODOS)
    hora_fin = forms.ChoiceField(label="Hora de finalización", required=False, choices=HORAS_12)
    hora_fin_periodo = forms.ChoiceField(label="AM / PM final", required=False, choices=PERIODOS)

    class Meta:
        model = BloqueoDisponibilidadMedica
        fields = [
            "profesional",
            "fecha",
            "hora_inicio",
            "hora_inicio_periodo",
            "fecha_fin",
            "hora_fin",
            "hora_fin_periodo",
            "dia_completo",
            "motivo",
        ]
        labels = {
            "profesional": "Doctor / profesional",
            "fecha": "Fecha de inicio",
            "fecha_fin": "Fecha final",
            "dia_completo": "Bloquear días completos",
            "motivo": "Motivo (opcional)",
        }
        widgets = {
            "fecha": forms.DateInput(attrs={"type": "date"}),
            "fecha_fin": forms.DateInput(attrs={"type": "date"}),
            "motivo": forms.TextInput(attrs={"placeholder": "Ejemplo: No disponible"}),
        }

    def __init__(self, *args, empresa=None, usuario=None, puede_gestionar_otros=False, **kwargs):
        self.empresa = empresa
        self.usuario = usuario
        self.puede_gestionar_otros = puede_gestionar_otros
        super().__init__(*args, **kwargs)
        profesionales = ProfesionalSalud.objects.none()
        if empresa:
            profesionales = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            if usuario and not puede_gestionar_otros:
                profesionales = profesionales.filter(usuario=usuario)
        self.fields["profesional"].queryset = profesionales
        if self.instance and self.instance.pk and not self.instance.dia_completo:
            for prefijo, valor in (("hora_inicio", self.instance.hora_inicio), ("hora_fin", self.instance.hora_fin)):
                if not valor:
                    continue
                hora_12 = valor.hour % 12 or 12
                valor_hora = f"{hora_12:02d}:{valor.minute:02d}"
                if valor_hora not in dict(self.HORAS_12):
                    self.fields[prefijo].choices = [*self.HORAS_12, (valor_hora, f"{hora_12}:{valor.minute:02d}")]
                self.initial[prefijo] = valor_hora
                self.initial[f"{prefijo}_periodo"] = "PM" if valor.hour >= 12 else "AM"

    @staticmethod
    def _convertir_hora_12(hora_texto, periodo):
        if not hora_texto or periodo not in {"AM", "PM"}:
            return None
        hora, minuto = (int(valor) for valor in hora_texto.split(":"))
        hora_24 = hora % 12 + (12 if periodo == "PM" else 0)
        return datetime.strptime(f"{hora_24:02d}:{minuto:02d}", "%H:%M").time()

    def clean(self):
        cleaned_data = super().clean()
        profesional = cleaned_data.get("profesional")
        fecha = cleaned_data.get("fecha")
        fecha_fin = cleaned_data.get("fecha_fin")
        dia_completo = bool(cleaned_data.get("dia_completo"))
        hora_inicio_texto = cleaned_data.get("hora_inicio")
        hora_inicio_periodo = cleaned_data.get("hora_inicio_periodo")
        hora_fin_texto = cleaned_data.get("hora_fin")
        hora_fin_periodo = cleaned_data.get("hora_fin_periodo")
        if profesional and self.empresa and profesional.empresa_id != self.empresa.id:
            self.add_error("profesional", "El profesional no pertenece a esta empresa.")
        if fecha and fecha_fin and fecha_fin < fecha:
            self.add_error("fecha_fin", "La fecha final no puede ser anterior a la fecha de inicio.")
        if dia_completo:
            cleaned_data["hora_inicio"] = None
            cleaned_data["hora_fin"] = None
        else:
            if not hora_inicio_texto:
                self.add_error("hora_inicio", "Selecciona la hora de inicio.")
            if not hora_inicio_periodo:
                self.add_error("hora_inicio_periodo", "Selecciona AM o PM.")
            if not hora_fin_texto:
                self.add_error("hora_fin", "Selecciona la hora de finalización.")
            if not hora_fin_periodo:
                self.add_error("hora_fin_periodo", "Selecciona AM o PM.")
            hora_inicio = self._convertir_hora_12(hora_inicio_texto, hora_inicio_periodo)
            hora_fin = self._convertir_hora_12(hora_fin_texto, hora_fin_periodo)
            cleaned_data["hora_inicio"] = hora_inicio
            cleaned_data["hora_fin"] = hora_fin
            if fecha and fecha_fin and hora_inicio and hora_fin:
                inicio, fin = rango_bloqueo(
                    fecha=fecha,
                    fecha_fin=fecha_fin,
                    dia_completo=False,
                    hora_inicio=hora_inicio,
                    hora_fin=hora_fin,
                )
                if fin <= inicio:
                    self.add_error("hora_fin", "La fecha y hora final deben ser posteriores al inicio.")
        if self.errors or not all((self.empresa, profesional, fecha, fecha_fin)):
            return cleaned_data
        inicio, fin = rango_bloqueo(
            fecha=fecha,
            fecha_fin=fecha_fin,
            dia_completo=dia_completo,
            hora_inicio=cleaned_data.get("hora_inicio"),
            hora_fin=cleaned_data.get("hora_fin"),
        )
        existentes = bloqueos_en_conflicto(
            empresa=self.empresa,
            profesional=profesional,
            inicio=inicio,
            fin=fin,
            excluir_id=self.instance.pk if self.instance and self.instance.pk else None,
        )
        if existentes:
            self.add_error(None, "Ya existe un bloqueo para ese profesional que se cruza con el horario seleccionado.")
        return cleaned_data


class CitaClienteForm(forms.ModelForm):
    EMPRESAS_WHATSAPP_CITAS = EMPRESAS_WHATSAPP_CITAS
    EMPRESAS_CIRUGIA_EXTENDIDA = {"hospital_mia", "serviciosmedicos"}
    CAPACIDAD_RECURSOS_AGENDA = {
        "tratamientos": {"nombre": "Tratamientos", "capacidad": 4},
        "camara_hiperbarica": {"nombre": "Camaras hiperbaricas", "capacidad": 3},
        "terapias": {"nombre": "Terapias", "capacidad": 3},
        "spa": {"nombre": "Spa", "capacidad": 6},
    }
    SERVICIOS_AGENDA_BASE = {
        "hospital_mia": True,
        "medical_spa": True,
        "luque_aestetic": True,
        "serviciosmedicos": True,
    }
    SERVICIOS_AGENDA_PREDEFINIDOS = [
        ("Tratamientos", "tratamiento", 60),
        ("Camara hiperbarica", "tratamiento", 60),
        ("Terapias", "tratamiento", 60),
        ("Spa", "spa", 60),
    ]
    SERVICIOS_AGENDA_HOSPITAL_MIA = [
        ("Post Cirugía", "tratamiento", 60),
    ]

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
        label="AM / PM",
        required=False,
        choices=(("AM", "AM"), ("PM", "PM")),
        widget=forms.Select(attrs={"aria-label": "AM / PM de inicio"}),
    )
    cirugia_hora_fin = forms.ChoiceField(label="Hora final estimada", required=False, choices=HORAS_12)
    cirugia_periodo_fin = forms.ChoiceField(
        label="AM / PM final",
        required=False,
        widget=forms.Select(attrs={"aria-label": "AM / PM de finalización"}),
        choices=(("AM", "AM"), ("PM", "PM")),
    )
    fotos_cirugia = MultipleFileField(
        label="Fotos o videos para la cirugia",
        required=False,
        widget=MultipleFileInput(attrs={"accept": "image/*,video/*", "multiple": True}),
        help_text="Adjunta fotos o videos de referencia al momento de programar la cirugia.",
    )
    detalles_agenda = forms.CharField(required=False, widget=forms.HiddenInput())
    crear_serie = forms.BooleanField(
        label="Agendar varias citas",
        required=False,
        help_text="Crea varias citas a la misma hora, avanzando por día y omitiendo los domingos.",
    )
    cantidad_serie = forms.IntegerField(
        label="Cantidad de citas",
        required=False,
        min_value=2,
        max_value=30,
        initial=7,
        widget=forms.NumberInput(attrs={"min": 2, "max": 30, "inputmode": "numeric"}),
    )

    class Meta:
        model = CitaCliente
        fields = ["cliente", "paciente", "tipo_paciente", "producto", "servicio_clinico", "titulo", "fecha_hora", "duracion_minutos", "responsable", "profesional_salud", "estado", "pagada", "cortesia", "virtual", "cirugia_detalle", "cirugia_fin_estimada", "observacion", "enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp", "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp", "crear_serie", "cantidad_serie"]
        widgets = {
            "fecha_hora": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "cirugia_detalle": forms.Textarea(attrs={"rows": 3, "placeholder": "Ejemplo: Abdominoplastia con liposuccion, zona a operar, preparacion especial o detalle clinico."}),
            "cirugia_fin_estimada": forms.HiddenInput(),
            "observacion": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop("empresa", None)
        self.usuario = kwargs.pop("usuario", None)
        self.empresa = empresa
        self.ocultar_datos_clinicos = kwargs.pop("ocultar_datos_clinicos", False)
        permitir_motivo_consulta = kwargs.pop("permitir_motivo_consulta", False)
        permitir_motivo_consulta_nueva = kwargs.pop("permitir_motivo_consulta_nueva", False)
        super().__init__(*args, **kwargs)
        if empresa:
            self.instance.empresa = empresa
        self.instance._restriccion_usuario = self.usuario
        self._paciente_original_id = self.instance.paciente_id
        self.es_clinica = bool(empresa and (empresa.tipo_solucion == "clinica" or empresa.tiene_modulo_activo("clinica_medica")))
        if not (self.es_clinica and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES):
            self.fields.pop("virtual", None)
        self.permitir_motivo_consulta = self.es_clinica and (
            permitir_motivo_consulta or permitir_motivo_consulta_nueva and not self.instance.pk
        )
        if self.permitir_motivo_consulta and self.instance.pk and self.is_bound:
            campo_motivo = self.add_prefix("observacion")
            if campo_motivo not in self.data:
                self.data = self.data.copy()
                self.data[campo_motivo] = self.instance.observacion
        self.notificaciones_cita_activas = bool(empresa and empresa.slug in self.EMPRESAS_WHATSAPP_CITAS)
        self.recordatorios_cita_automaticos = bool(
            empresa and empresa.slug == EMPRESA_RECORDATORIOS_CITA_AUTOMATICOS
        )
        self.cirugia_extendida_activa = bool(empresa and empresa.slug in self.EMPRESAS_CIRUGIA_EXTENDIDA)
        self.detalles_agenda_activos = bool(empresa and empresa.slug == "hospital_mia")
        if empresa:
            asegurar_profesionales_agenda_base(empresa)
            if empresa.slug in self.SERVICIOS_AGENDA_BASE:
                for servicio in ServicioClinico.objects.filter(empresa=empresa, activo=True):
                    nombre_normalizado = unicodedata.normalize("NFKD", servicio.nombre or "").encode("ascii", "ignore").decode("ascii").lower()
                    if "terapia" in nombre_normalizado and ("camara" in nombre_normalizado or "hiperbar" in nombre_normalizado):
                        ServicioClinico.objects.filter(pk=servicio.pk).update(activo=False)
                    if nombre_normalizado.strip() == "cita con nosotros":
                        ServicioClinico.objects.filter(pk=servicio.pk).update(activo=False)
                    if empresa.slug == "hospital_mia" and nombre_normalizado.strip() in {"hidrofacial", "hydrofacial"}:
                        ServicioClinico.objects.filter(pk=servicio.pk).update(activo=False)
                for nombre, categoria, duracion in self.SERVICIOS_AGENDA_PREDEFINIDOS:
                    servicio = (
                        ServicioClinico.objects.filter(empresa=empresa, nombre=nombre, activo=True).first()
                        or ServicioClinico.objects.filter(empresa=empresa, nombre=nombre).first()
                    )
                    if servicio:
                        cambios = []
                        if not servicio.activo:
                            servicio.activo = True
                            cambios.append("activo")
                        if servicio.categoria != categoria:
                            servicio.categoria = categoria
                            cambios.append("categoria")
                        if servicio.duracion_minutos != duracion:
                            servicio.duracion_minutos = duracion
                            cambios.append("duracion_minutos")
                        if cambios:
                            servicio.save(update_fields=cambios)
                    else:
                        ServicioClinico.objects.create(
                            empresa=empresa,
                            nombre=nombre,
                            categoria=categoria,
                            duracion_minutos=duracion,
                            activo=True,
                        )
                if empresa.slug == "hospital_mia":
                    for nombre, categoria, duracion in self.SERVICIOS_AGENDA_HOSPITAL_MIA:
                        servicio = (
                            ServicioClinico.objects.filter(empresa=empresa, nombre__iexact=nombre).first()
                        )
                        if servicio:
                            cambios = []
                            if not servicio.activo:
                                servicio.activo = True
                                cambios.append("activo")
                            if servicio.categoria != categoria:
                                servicio.categoria = categoria
                                cambios.append("categoria")
                            if servicio.duracion_minutos != duracion:
                                servicio.duracion_minutos = duracion
                                cambios.append("duracion_minutos")
                            if cambios:
                                servicio.save(update_fields=cambios)
                        else:
                            ServicioClinico.objects.create(
                                empresa=empresa,
                                nombre=nombre,
                                categoria=categoria,
                                duracion_minutos=duracion,
                                activo=True,
                            )
                    OpcionServicioAgenda.objects.get_or_create(
                        empresa=empresa,
                        categoria="tratamientos",
                        nombre="Hidrofacial",
                        defaults={"orden": 10, "activo": True},
                    )
            self.fields["cliente"].queryset = Cliente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["producto"].queryset = Producto.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["paciente"].queryset = Paciente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["servicio_clinico"].queryset = ServicioClinico.objects.filter(empresa=empresa, activo=True).order_by("nombre")
            self.fields["profesional_salud"].queryset = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).order_by("nombre")
        else:
            self.fields["cliente"].queryset = Cliente.objects.none()
            self.fields["producto"].queryset = Producto.objects.none()
            self.fields["paciente"].queryset = Paciente.objects.none()
            self.fields["servicio_clinico"].queryset = ServicioClinico.objects.none()
            self.fields["profesional_salud"].queryset = ProfesionalSalud.objects.none()
        self.fields["producto"].required = False
        self.fields["duracion_minutos"].label = "Duración (minutos)"
        self.fields.pop("fecha_hora")
        self.fields.pop("cirugia_fin_estimada")
        self.fields["cirugia_detalle"].label = "Tipo / detalle de cirugia"
        self.fields["cirugia_hora_fin"].label = "Hora final estimada"
        self.fields["cirugia_periodo_fin"].label = "AM / PM final"
        self.fields["cirugia_detalle"].required = False
        if self.instance and self.instance.pk:
            self.fields.pop("crear_serie", None)
            self.fields.pop("cantidad_serie", None)
        if self.instance and self.instance.pk and self.instance.fecha_hora:
            fecha_local = timezone.localtime(self.instance.fecha_hora)
            hora_12 = fecha_local.hour % 12 or 12
            valor_hora = f"{hora_12:02d}:{fecha_local.minute:02d}"
            if valor_hora not in dict(self.HORAS_12):
                self.fields["hora_cita"].choices = [
                    *self.HORAS_12,
                    (valor_hora, valor_hora),
                ]
            self.initial.update({
                "fecha_cita": fecha_local.date(),
                "hora_cita": valor_hora,
                "periodo_cita": "PM" if fecha_local.hour >= 12 else "AM",
            })
            if self.detalles_agenda_activos and (
                self.instance.opcion_servicio or self.instance.sesion_servicio
            ):
                recurso = self._recurso_capacidad_servicio(self.instance.servicio_clinico)
                opcion_id = ""
                if recurso == "tratamientos" and self.instance.opcion_servicio:
                    opcion = OpcionServicioAgenda.objects.filter(
                        empresa=empresa,
                        categoria="tratamientos",
                        nombre__iexact=self.instance.opcion_servicio,
                    ).first()
                    opcion_id = str(opcion.id) if opcion else ""
                elif recurso == "spa" and self.instance.opcion_servicio:
                    opciones_spa = {
                        "masaje": "masaje",
                        "hidroterapia": "hidroterapia",
                        "sauna": "sauna",
                        "vapor": "vapor",
                    }
                    opcion_id = opciones_spa.get(_normalizar_texto(self.instance.opcion_servicio).strip(), "")
                if recurso == "terapias":
                    clave = f"terapia-{self.instance.fase_servicio}-{self.instance.sesion_servicio}"
                elif recurso == "camara_hiperbarica":
                    clave = f"camara-{self.instance.sesion_servicio}"
                elif recurso == "tratamientos":
                    clave = f"tratamiento-{opcion_id or self.instance.opcion_servicio}"
                else:
                    clave = f"spa-{opcion_id or self.instance.opcion_servicio}"
                fin_local = (
                    timezone.localtime(self.instance.cirugia_fin_estimada)
                    if self.instance.cirugia_fin_estimada else None
                )
                fin_mismo_dia = fin_local and fin_local.date() == fecha_local.date()
                self.initial["detalles_agenda"] = json.dumps([{
                    "tipo": recurso,
                    "clave": clave,
                    "opcion_id": opcion_id,
                    "opcion_nombre": self.instance.opcion_servicio or "",
                    "fase": self.instance.fase_servicio,
                    "sesion": self.instance.sesion_servicio,
                    "hora": valor_hora,
                    "periodo": "PM" if fecha_local.hour >= 12 else "AM",
                    "hora_fin": f"{fin_local.hour % 12 or 12:02d}:{fin_local.minute:02d}" if fin_mismo_dia else "",
                    "periodo_fin": ("PM" if fin_local.hour >= 12 else "AM") if fin_mismo_dia else "",
                }])
        if self.instance and self.instance.pk and self.instance.cirugia_fin_estimada:
            fin_local = timezone.localtime(self.instance.cirugia_fin_estimada)
            hora_fin_12 = fin_local.hour % 12 or 12
            valor_hora_fin = f"{hora_fin_12:02d}:{fin_local.minute:02d}"
            if valor_hora_fin not in dict(self.HORAS_12):
                self.fields["cirugia_hora_fin"].choices = [
                    *self.HORAS_12,
                    (valor_hora_fin, valor_hora_fin),
                ]
            self.initial.update({
                "cirugia_hora_fin": valor_hora_fin,
                "cirugia_periodo_fin": "PM" if fin_local.hour >= 12 else "AM",
            })
        if not self.cirugia_extendida_activa:
            for nombre in ["cirugia_detalle", "cirugia_hora_fin", "cirugia_periodo_fin", "fotos_cirugia"]:
                self.fields.pop(nombre, None)
        if self.ocultar_datos_clinicos:
            campos_ocultos = ["cirugia_detalle", "fotos_cirugia"]
            if not self.permitir_motivo_consulta:
                campos_ocultos.append("observacion")
            for nombre in campos_ocultos:
                self.fields.pop(nombre, None)
                self.initial.pop(nombre, None)
        if not self.detalles_agenda_activos:
            self.fields.pop("detalles_agenda", None)
        if self.es_clinica:
            for nombre in ["cliente", "producto", "titulo", "responsable", "duracion_minutos"]:
                self.fields.pop(nombre)
            self.fields["paciente"].label = "Paciente"
            self.fields["paciente"].widget = PacienteCitaSelect(
                usuario=self.usuario, empresa=self.empresa,
                original_id=self._paciente_original_id,
            )
            self.fields["paciente"].widget.choices = self.fields["paciente"].choices
            self.fields["paciente"].required = True
            self.fields["paciente"].error_messages["required"] = "Selecciona el paciente de la lista antes de guardar la cita."
            self.fields["tipo_paciente"].choices = [("", "Sin clasificar"), *CitaCliente.TipoPaciente.choices]
            self.fields["tipo_paciente"].help_text = "Marca si es un paciente recién registrado o si ya se ha atendido antes."
            self.fields["servicio_clinico"].label = "Tipo de consulta"
            self.fields["servicio_clinico"].required = True
            self.fields["servicio_clinico"].error_messages["required"] = "Selecciona el tipo de consulta."
            self.fields["profesional_salud"].label = "Doctor / profesional"
            self.fields["profesional_salud"].required = True
            self.fields["profesional_salud"].error_messages["required"] = "Selecciona el doctor o profesional que atendera la cita."
            if "observacion" in self.fields:
                self.fields["observacion"].label = (
                    "Motivo de consulta" if self.permitir_motivo_consulta else "Motivo o notas de la cita"
                )
            self.fields["pagada"].label = "Cita pagada"
            self.fields["cortesia"].label = "Cita de cortesía"
            self.fields["enviar_confirmacion_whatsapp"].label = "Enviar confirmación por WhatsApp al guardar"
            self.fields["recordatorio_semana_whatsapp"].label = "Recordar 5 días antes"
            self.fields["recordatorio_tres_dias_whatsapp"].label = "Recordar 3 días antes"
            self.fields["recordatorio_dia_whatsapp"].label = "Recordar 1 día antes"
            if self.notificaciones_cita_activas and not (self.instance and self.instance.pk):
                self.initial.setdefault("enviar_confirmacion_whatsapp", True)
                self.initial.setdefault("recordatorio_semana_whatsapp", True)
                self.initial.setdefault("recordatorio_tres_dias_whatsapp", True)
                self.initial.setdefault("recordatorio_dia_whatsapp", True)
            if self.recordatorios_cita_automaticos or not self.notificaciones_cita_activas:
                for nombre in ["enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp", "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp"]:
                    self.fields.pop(nombre)
            self.order_fields(["paciente", "tipo_paciente", "servicio_clinico", "profesional_salud", "fecha_cita", "hora_cita", "periodo_cita", "crear_serie", "cantidad_serie", "detalles_agenda", "cirugia_hora_fin", "cirugia_periodo_fin", "cirugia_detalle", "fotos_cirugia", "estado", "pagada", "cortesia", "virtual", "observacion", "enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp", "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp"])
        else:
            for nombre in ["paciente", "tipo_paciente", "servicio_clinico", "profesional_salud", "cirugia_detalle", "cirugia_hora_fin", "cirugia_periodo_fin", "fotos_cirugia", "enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp", "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp"]:
                self.fields.pop(nombre, None)
            self.fields["pagada"].label = "Cita pagada"
            self.fields["cortesia"].label = "Cita de cortesía"
            self.order_fields(["cliente", "producto", "titulo", "fecha_cita", "hora_cita", "periodo_cita", "crear_serie", "cantidad_serie", "duracion_minutos", "responsable", "estado", "pagada", "cortesia", "observacion"])

    def _armar_fecha_hora(self, fecha, hora_texto, periodo):
        hora_12, minuto = (int(parte) for parte in hora_texto.split(":"))
        hora_24 = hora_12 % 12 + (12 if periodo == "PM" else 0)
        fecha_hora = datetime.combine(fecha, datetime.min.time()).replace(hour=hora_24, minute=minuto)
        return timezone.make_aware(fecha_hora)

    def limitar_profesionales_hospital_mia(self):
        campo = self.fields.get("profesional_salud")
        if campo is None:
            return
        profesionales = ProfesionalSalud.objects.filter(empresa=self.empresa)
        etiquetas = (
            ("Dr. Luis Gonzales", ("luis gonzales", "luis gonzalez")),
            ("Dra. Candy Luque", ("candy luque",)),
            ("Equipo de enfermería", ("equipo de enfermeria", "enfermera")),
        )
        activos_por_nombre = {}
        for profesional in profesionales.filter(activo=True).only("nombre", "usuario_id").order_by("pk"):
            partes = _normalizar_texto(profesional.nombre).replace(".", " ").split()
            if partes and partes[0] in {"dr", "dra", "doctor", "doctora"}:
                partes = partes[1:]
            nombre = " ".join(partes)
            preferido = activos_por_nombre.get(nombre)
            if preferido is None or (profesional.usuario_id and not preferido.usuario_id):
                activos_por_nombre[nombre] = profesional

        nombres = {}
        for etiqueta, alias in etiquetas:
            profesional = next((activos_por_nombre[nombre] for nombre in alias if nombre in activos_por_nombre), None)
            if profesional:
                nombres[profesional.pk] = etiqueta

        ids_permitidos = set(nombres)
        if self.instance.pk and self.instance.profesional_salud_id:
            # Mantiene la asignación al editar una cita ya registrada.
            ids_permitidos.add(self.instance.profesional_salud_id)
        campo.queryset = profesionales.filter(pk__in=ids_permitidos).order_by("nombre", "pk")
        campo.label_from_instance = lambda profesional: nombres.get(profesional.pk, profesional.nombre)

    @staticmethod
    def _inicios_serie(inicio, cantidad):
        inicios = [inicio]
        candidato = inicio
        while len(inicios) < cantidad:
            candidato += timedelta(days=1)
            if timezone.localtime(candidato).weekday() == 6:
                continue
            inicios.append(candidato)
        return inicios

    def _servicio_es_cirugia(self, servicio):
        if not servicio:
            return False
        categoria = (getattr(servicio, "categoria", "") or "").lower()
        nombre = _normalizar_texto(getattr(servicio, "nombre", "") or "")
        if "post cirugia" in nombre or "postquirurg" in nombre or "post quirurg" in nombre:
            return False
        return categoria == "cirugia" or "cirug" in nombre

    def _recurso_capacidad_servicio(self, servicio):
        if not servicio:
            return ""
        categoria = (getattr(servicio, "categoria", "") or "").lower()
        nombre = _normalizar_texto(getattr(servicio, "nombre", "") or "")
        if "post cirugia" in nombre or "postquirurg" in nombre or "post quirurg" in nombre:
            return ""
        texto = f"{categoria} {nombre}"
        if "camara" in texto or "cámara" in texto or "hiperbar" in texto:
            return "camara_hiperbarica"
        if "terapia" in texto:
            return "terapias"
        if categoria == "spa" or "spa" in texto:
            return "spa"
        if (
            categoria in {"tratamiento", "procedimiento"}
            or "tratamiento" in texto
            or "botox" in texto
            or "relleno" in texto
        ):
            return "tratamientos"
        return ""

    def _validar_capacidad_recurso(self, inicio, fin_bloque, servicio):
        recurso = self._recurso_capacidad_servicio(servicio)
        if not recurso or not self.empresa:
            return False

        config = self.CAPACIDAD_RECURSOS_AGENDA[recurso]
        citas = (
            CitaCliente.objects.filter(
                empresa=self.empresa,
                fecha_hora__date=timezone.localtime(inicio).date(),
            )
            .exclude(estado="cancelada")
            .select_related("servicio_clinico", "paciente", "cliente")
        )
        if self.instance and self.instance.pk:
            citas = citas.exclude(pk=self.instance.pk)

        ocupadas = 0
        ejemplos = []
        for cita in citas:
            if self._recurso_capacidad_servicio(cita.servicio_clinico) != recurso:
                continue
            cita_inicio, cita_fin = self._rango_bloqueado_cita(cita)
            if inicio < cita_fin and fin_bloque > cita_inicio:
                ocupadas += 1
                if len(ejemplos) < 3:
                    ejemplos.append(cita.display_cliente)

        if ocupadas >= config["capacidad"]:
            detalle = f" Pacientes en ese horario: {', '.join(ejemplos)}." if ejemplos else ""
            raise forms.ValidationError(
                f"No hay cubiculos disponibles para {config['nombre']} a esa hora. "
                f"Capacidad: {config['capacidad']}; ocupados: {ocupadas}.{detalle}"
            )
        return True

    def _rango_bloqueado_cita(self, cita):
        inicio = cita.fecha_hora
        if self.cirugia_extendida_activa and cita.cirugia_fin_estimada:
            return inicio, cita.cirugia_fin_estimada
        minutos = cita.duracion_minutos or getattr(cita.servicio_clinico, "duracion_minutos", None) or 30
        return inicio, inicio + timedelta(minutes=minutos)

    def _validar_disponibilidad_profesional(self, inicio, fin_bloque, profesional):
        if not self.empresa or not profesional:
            return
        if self.instance and self.instance.pk:
            original = (
                CitaCliente.objects.select_related("servicio_clinico")
                .filter(pk=self.instance.pk)
                .first()
            )
            if (
                original
                and original.profesional_salud_id == profesional.id
                and self._rango_bloqueado_cita(original) == (inicio, fin_bloque)
            ):
                return
        conflictos = bloqueos_en_conflicto(
            empresa=self.empresa,
            profesional=profesional,
            inicio=inicio,
            fin=fin_bloque,
        )
        if conflictos:
            bloqueo = conflictos[0]
            motivo = f" Motivo: {bloqueo.motivo}." if bloqueo.motivo else ""
            raise forms.ValidationError(
                f"{profesional.nombre} está marcado como No disponible: "
                f"{bloqueo.periodo_display}.{motivo}"
            )

    def _validar_traslapes_agenda_extendida(self, inicio, fin_bloque, profesional=None):
        if not self.cirugia_extendida_activa or not self.empresa:
            return
        citas = (
            CitaCliente.objects.filter(
                empresa=self.empresa,
                fecha_hora__date=timezone.localtime(inicio).date(),
            )
            .exclude(estado="cancelada")
            .select_related("servicio_clinico")
        )
        if profesional:
            citas = citas.filter(profesional_salud=profesional)
        if self.instance and self.instance.pk:
            citas = citas.exclude(pk=self.instance.pk)
        for cita in citas:
            cita_inicio, cita_fin = self._rango_bloqueado_cita(cita)
            if inicio < cita_fin and fin_bloque > cita_inicio:
                inicio_local = timezone.localtime(cita_inicio).strftime("%I:%M %p")
                fin_local = timezone.localtime(cita_fin).strftime("%I:%M %p")
                raise forms.ValidationError(
                    f"Ese horario se cruza con {cita.display_servicio} de {cita.display_cliente}, "
                    f"bloqueado de {inicio_local} a {fin_local}."
                )

    def _limpiar_detalles_agenda(self, servicio, fecha):
        if not self.detalles_agenda_activos or not servicio or not fecha:
            return []
        recurso = self._recurso_capacidad_servicio(servicio)
        if recurso not in {"terapias", "camara_hiperbarica", "tratamientos", "spa"}:
            return []
        bruto = (self.cleaned_data.get("detalles_agenda") or "").strip()
        if not bruto and "detalles_agenda" not in self.data:
            # Compatibilidad con integraciones anteriores que todavía envían una cita simple.
            return []
        if not bruto:
            self.add_error("detalles_agenda", "Selecciona al menos una sesión, tratamiento o servicio y asigna su hora.")
            return []
        try:
            filas = json.loads(bruto)
        except (TypeError, ValueError, json.JSONDecodeError):
            self.add_error("detalles_agenda", "No se pudo leer el detalle de la atención. Selecciona nuevamente las opciones.")
            return []
        if not isinstance(filas, list) or not filas or len(filas) > 32:
            self.add_error("detalles_agenda", "Selecciona entre 1 y 32 opciones para esta atención.")
            return []

        opciones_tratamiento = {
            str(opcion.id): opcion.nombre
            for opcion in OpcionServicioAgenda.objects.filter(
                empresa=self.empresa, categoria="tratamientos", activo=True
            )
        }
        opciones_spa = {"masaje": "Masaje", "hidroterapia": "Hidroterapia", "sauna": "Sauna", "vapor": "Vapor"}
        horas_inicio = dict(self.fields["hora_cita"].choices)
        horas_fin = dict(self.fields["cirugia_hora_fin"].choices)
        limpias = []
        claves = set()
        for posicion, fila in enumerate(filas, start=1):
            if not isinstance(fila, dict):
                self.add_error("detalles_agenda", f"La opción {posicion} no es válida.")
                continue
            clave = str(fila.get("clave") or "").strip()
            if not clave or clave in claves:
                self.add_error("detalles_agenda", "No repitas la misma sesión o servicio.")
                continue
            claves.add(clave)
            hora = str(fila.get("hora") or "").strip()
            periodo = str(fila.get("periodo") or "").strip().upper()
            if hora not in horas_inicio or periodo not in {"AM", "PM"}:
                self.add_error("detalles_agenda", f"Selecciona una hora válida para la opción {posicion}.")
                continue
            inicio = self._armar_fecha_hora(fecha, hora, periodo)
            limpia = {"clave": clave, "hora": hora, "periodo": periodo, "inicio": inicio, "opcion": "", "fase": None, "sesion": None}
            if "hora_fin" in fila or "periodo_fin" in fila:
                hora_fin = str(fila.get("hora_fin") or "").strip()
                periodo_fin = str(fila.get("periodo_fin") or "").strip().upper()
                limpia["fin_estimado"] = None
                if hora_fin or periodo_fin:
                    if hora_fin not in horas_fin or periodo_fin not in {"AM", "PM"}:
                        self.add_error("detalles_agenda", f"Selecciona una hora final y AM o PM para la opción {posicion}.")
                        continue
                    fin = self._armar_fecha_hora(fecha, hora_fin, periodo_fin)
                    if fin <= inicio:
                        self.add_error("detalles_agenda", f"La hora final de la opción {posicion} debe ser posterior al inicio.")
                        continue
                    limpia["fin_estimado"] = fin
            if recurso == "terapias":
                try:
                    fase = int(fila.get("fase"))
                    sesion = int(fila.get("sesion"))
                except (TypeError, ValueError):
                    fase = sesion = 0
                if fase not in {1, 2} or sesion < 1:
                    self.add_error("detalles_agenda", "Selecciona una sesión válida de Terapias.")
                    continue
                limpia.update({"fase": fase, "sesion": sesion})
            elif recurso == "camara_hiperbarica":
                try:
                    sesion = int(fila.get("sesion"))
                except (TypeError, ValueError):
                    sesion = 0
                if not 1 <= sesion <= 22:
                    self.add_error("detalles_agenda", "Selecciona una sesión válida de Cámara hiperbárica.")
                    continue
                limpia["sesion"] = sesion
            elif recurso == "tratamientos":
                opcion_id = str(fila.get("opcion_id") or "")
                if not opcion_id and fila.get("opcion_nombre"):
                    nombre_buscado = str(fila.get("opcion_nombre")).strip().casefold()
                    opcion_id = next((clave for clave, nombre in opciones_tratamiento.items() if nombre.casefold() == nombre_buscado), "")
                if opcion_id not in opciones_tratamiento:
                    self.add_error("detalles_agenda", "Selecciona un tratamiento vigente de la lista.")
                    continue
                limpia["opcion"] = opciones_tratamiento[opcion_id]
            else:
                opcion_id = str(fila.get("opcion_id") or "").lower()
                if not opcion_id and fila.get("opcion_nombre"):
                    nombre_buscado = str(fila.get("opcion_nombre")).strip().casefold()
                    opcion_id = next(
                        (clave for clave, nombre in opciones_spa.items() if nombre.casefold() == nombre_buscado),
                        "",
                    )
                if opcion_id not in opciones_spa:
                    self.add_error("detalles_agenda", "Selecciona una opción válida de Spa.")
                    continue
                limpia["opcion"] = opciones_spa[opcion_id]
            limpias.append(limpia)
        return limpias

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
        servicio = cleaned_data.get("servicio_clinico")
        detalles = self._limpiar_detalles_agenda(servicio, fecha)
        fin_por_detalle = bool(detalles) and "fin_estimado" in detalles[0]
        if detalles:
            if len(detalles) == 1 and not fin_por_detalle and hora_texto and periodo:
                # Los formularios anteriores de una sola sesión envían el horario en los campos generales.
                detalles[0]["hora"] = hora_texto
                detalles[0]["periodo"] = periodo
                detalles[0]["inicio"] = self._armar_fecha_hora(fecha, hora_texto, periodo)
            else:
                hora_texto = detalles[0]["hora"]
                periodo = detalles[0]["periodo"]
            cleaned_data["detalles_agenda_limpios"] = detalles

        # Compatibilidad con integraciones y formularios anteriores al selector AM/PM.
        fecha_hora_anterior = (self.data.get("fecha_hora") or "").strip()
        inicio = None
        if not all((fecha, hora_texto, periodo)) and fecha_hora_anterior:
            try:
                fecha_hora = datetime.strptime(fecha_hora_anterior, "%Y-%m-%dT%H:%M")
                inicio = timezone.make_aware(fecha_hora)
                fecha = timezone.localtime(inicio).date()
                cleaned_data["fecha_hora_compuesta"] = inicio
            except ValueError:
                pass

        if inicio is None:
            if not fecha:
                self.add_error("fecha_cita", "Selecciona la fecha de la cita.")
            if not hora_texto:
                self.add_error("hora_cita", "Selecciona la hora de la cita.")
            if not periodo:
                self.add_error("periodo_cita", "Selecciona AM o PM.")
            if not all((fecha, hora_texto, periodo)):
                return cleaned_data

            inicio = self._armar_fecha_hora(fecha, hora_texto, periodo)
            cleaned_data["fecha_hora_compuesta"] = inicio
        profesional = cleaned_data.get("profesional_salud")
        crear_serie = bool(cleaned_data.get("crear_serie"))
        cantidad_serie = cleaned_data.get("cantidad_serie")
        if self.instance and self.instance.pk and crear_serie:
            self.add_error("crear_serie", "La generación múltiple solo está disponible al crear citas nuevas.")
        if self.instance and self.instance.pk and len(detalles) > 1:
            self.add_error("detalles_agenda", "Al editar una cita conserva una sola sesión o servicio.")
        if crear_serie and not cantidad_serie:
            self.add_error("cantidad_serie", "Indica cuántas citas deseas generar.")
        if crear_serie and len(detalles) > 1:
            self.add_error(
                "detalles_agenda",
                "Para generar una serie selecciona una sola sesión o servicio; el sistema lo repetirá en cada fecha.",
            )
        duracion_base = getattr(servicio, "duracion_minutos", None) or cleaned_data.get("duracion_minutos") or 30
        fin_bloque = inicio + timedelta(minutes=duracion_base)
        hora_fin = cleaned_data.get("cirugia_hora_fin")
        periodo_fin = cleaned_data.get("cirugia_periodo_fin")
        fin_estimada = None

        if self.cirugia_extendida_activa and hora_fin and not fin_por_detalle:
            if not periodo_fin:
                self.add_error("cirugia_periodo_fin", "Selecciona AM o PM.")
            if periodo_fin:
                fin_estimada = self._armar_fecha_hora(fecha, hora_fin, periodo_fin)
                if fin_estimada <= inicio:
                    self.add_error(
                        "cirugia_hora_fin",
                        "La hora de finalizacion no puede ser igual ni menor que la hora de inicio. "
                        "Seleccione una hora final posterior para poder guardar la cita.",
                    )
                else:
                    cleaned_data["cirugia_fin_estimada_compuesta"] = fin_estimada
                    fin_bloque = fin_estimada

        if self.cirugia_extendida_activa and self._servicio_es_cirugia(servicio):
            if not self.ocultar_datos_clinicos and not (cleaned_data.get("cirugia_detalle") or "").strip():
                self.add_error("cirugia_detalle", "Describe el tipo de cirugia o el procedimiento.")
            if not hora_fin:
                self.add_error("cirugia_hora_fin", "Selecciona la hora final estimada.")
            if not periodo_fin:
                self.add_error("cirugia_periodo_fin", "Selecciona AM o PM.")
            if fin_estimada and fin_estimada > inicio:
                fin_bloque = fin_estimada
        else:
            if not self.ocultar_datos_clinicos:
                cleaned_data["cirugia_detalle"] = ""
            cleaned_data["cirugia_fin_estimada_compuesta"] = fin_estimada

        for indice, detalle in enumerate(detalles):
            detalle.setdefault("fin_estimado", fin_estimada if indice == 0 else None)
            detalle["fin"] = detalle["fin_estimado"] or detalle["inicio"] + timedelta(minutes=duracion_base)
        if detalles:
            fin_bloque = detalles[0]["fin"]
            cleaned_data["cirugia_fin_estimada_compuesta"] = detalles[0]["fin_estimado"]

        if not self.errors and crear_serie:
            duracion_serie = fin_bloque - inicio
            inicios_serie = self._inicios_serie(inicio, cantidad_serie)
            if detalles and detalles[0].get("sesion"):
                ultima_sesion = detalles[0]["sesion"] + cantidad_serie - 1
                if self._recurso_capacidad_servicio(servicio) == "camara_hiperbarica" and ultima_sesion > 22:
                    self.add_error("cantidad_serie", "La serie supera las 22 sesiones disponibles de Cámara hiperbárica.")
            if not self.errors:
                for inicio_serie in inicios_serie:
                    fin_serie = inicio_serie + duracion_serie
                    try:
                        self._validar_disponibilidad_profesional(inicio_serie, fin_serie, profesional)
                        usa_capacidad = self._validar_capacidad_recurso(inicio_serie, fin_serie, servicio)
                        if not usa_capacidad:
                            self._validar_traslapes_agenda_extendida(inicio_serie, fin_serie, profesional)
                    except forms.ValidationError as exc:
                        fecha_conflicto = timezone.localtime(inicio_serie).strftime("%d/%m/%Y")
                        self.add_error("cantidad_serie", f"No se puede crear la serie el {fecha_conflicto}: {exc.messages[0]}")
                        break
            if not self.errors:
                cleaned_data["inicios_serie"] = inicios_serie
                cleaned_data["duracion_serie"] = duracion_serie
        elif not self.errors and detalles:
            vistos = []
            for detalle in detalles:
                detalle_fin = detalle["fin"]
                try:
                    self._validar_disponibilidad_profesional(detalle["inicio"], detalle_fin, profesional)
                    usa_capacidad = self._validar_capacidad_recurso(detalle["inicio"], detalle_fin, servicio)
                    if not usa_capacidad:
                        self._validar_traslapes_agenda_extendida(detalle["inicio"], detalle_fin, profesional)
                except forms.ValidationError as exc:
                    self.add_error("detalles_agenda", exc)
                    break
                if any(detalle["inicio"] < fin and detalle_fin > otro_inicio for otro_inicio, fin in vistos):
                    self.add_error("detalles_agenda", "Las opciones de una misma atención no pueden cruzarse entre sí. Asigna horas consecutivas.")
                    break
                vistos.append((detalle["inicio"], detalle_fin))
        elif not self.errors:
            try:
                self._validar_disponibilidad_profesional(inicio, fin_bloque, profesional)
                usa_capacidad = self._validar_capacidad_recurso(inicio, fin_bloque, servicio)
                if not usa_capacidad:
                    self._validar_traslapes_agenda_extendida(inicio, fin_bloque, profesional)
            except forms.ValidationError as exc:
                self.add_error("fecha_cita", exc)
        return cleaned_data

    def save(self, commit=True):
        cita = super().save(commit=False)
        cita.fecha_hora = self.cleaned_data["fecha_hora_compuesta"]
        cita.cirugia_fin_estimada = self.cleaned_data.get("cirugia_fin_estimada_compuesta")
        if self.es_clinica:
            cita.titulo = cita.servicio_clinico.nombre
            cita.responsable = cita.profesional_salud.nombre
            cita.cliente = cita.paciente.cliente
            cita.producto = None
            cita.duracion_minutos = cita.servicio_clinico.duracion_minutos
        if cita.cirugia_fin_estimada and self.cleaned_data.get("detalles_agenda_limpios"):
            cita.duracion_minutos = int((cita.cirugia_fin_estimada - cita.fecha_hora).total_seconds() // 60)
        if commit:
            cita.save()
        return cita


class PacienteRapidoCitaForm(forms.ModelForm):
    class Meta:
        model = Paciente
        fields = [
            "tipo_id",
            "identidad",
            "primer_nombre",
            "segundo_nombre",
            "primer_apellido",
            "segundo_apellido",
            "fecha_nacimiento",
            "sexo",
            "telefono",
            "whatsapp",
            "correo",
        ]
        widgets = {
            "fecha_nacimiento": forms.DateInput(attrs={"type": "date"}),
        }
        labels = {
            "tipo_id": "Tipo de documento",
            "identidad": "No. de documento",
            "primer_nombre": "Primer nombre",
            "segundo_nombre": "Segundo nombre",
            "primer_apellido": "Primer apellido",
            "segundo_apellido": "Segundo apellido",
            "fecha_nacimiento": "Fecha de nacimiento",
            "telefono": "Teléfono",
            "whatsapp": "WhatsApp",
            "correo": "Correo electrónico",
        }

    def __init__(self, *args, empresa=None, **kwargs):
        self.empresa = empresa
        super().__init__(*args, **kwargs)
        self.fields["primer_nombre"].required = True
        self.fields["primer_apellido"].required = True
        self.fields["identidad"].required = bool(
            empresa and empresa.slug in CitaClienteForm.EMPRESAS_WHATSAPP_CITAS
        )
        if self.fields["identidad"].required:
            self.fields["identidad"].error_messages["required"] = "La identidad es obligatoria."
        from clinica.documentos_identidad import configurar_documento_formulario
        configurar_documento_formulario(self)
        self.fields["telefono"].widget.attrs.update({"inputmode": "tel"})
        self.fields["whatsapp"].widget.attrs.update({"inputmode": "tel"})

    def clean_tipo_id(self):
        from clinica.documentos_identidad import tipo_documento_formulario
        return tipo_documento_formulario(self)

    def clean_identidad(self):
        from clinica.documentos_identidad import validar_documento_formulario
        identidad = validar_documento_formulario(self, self.cleaned_data.get("identidad"))
        if identidad and self.empresa and Paciente.objects.filter(
            empresa=self.empresa,
            identidad__iexact=identidad,
            activo=True,
        ).exists():
            raise forms.ValidationError("Ya existe un paciente activo con este número de documento.")
        return identidad

    def clean(self):
        cleaned_data = super().clean()
        telefono = (cleaned_data.get("telefono") or "").strip()
        whatsapp = (cleaned_data.get("whatsapp") or "").strip()
        if not telefono and not whatsapp:
            self.add_error("whatsapp", "Ingresa al menos un teléfono o número de WhatsApp.")
        if whatsapp and not telefono:
            cleaned_data["telefono"] = whatsapp
        if telefono and not whatsapp:
            cleaned_data["whatsapp"] = telefono
        return cleaned_data
