"""Mobile-only rescheduling over the existing appointment interval rules.

The adapter deliberately does not construct CitaClienteForm: its constructor
initializes clinic catalogs. Rescheduling must validate without those writes.
"""

from datetime import timedelta

from django import forms
from django.utils import timezone

from .availability import rango_cita
from .forms import CitaClienteForm


EMPRESAS_REAGENDADO_APP = frozenset({
    "hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos",
})


def rango_reagendable_cita(cita):
    """Return the stored interval, repairing only an invalid legacy end in memory.

    Older rescheduling clients moved the start without moving an explicit end.
    That stale end must not become a negative default in the mobile form.
    """
    inicio, fin = rango_cita(cita)
    if fin <= inicio:
        minutos = cita.duracion_minutos or getattr(cita.servicio_clinico, "duracion_minutos", None) or 30
        fin = inicio + timedelta(minutes=minutos)
    return inicio, fin


class ReagendarCitaAppForm(forms.Form):
    nueva_fecha_hora = forms.DateTimeField(
        label="Inicio",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 60}, format="%Y-%m-%dT%H:%M"),
        error_messages={"required": "Selecciona la fecha y hora de inicio.",
                        "invalid": "Selecciona una fecha y hora de inicio válida."},
    )
    nueva_fecha_hora_fin = forms.DateTimeField(
        label="Finalización",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 60}, format="%Y-%m-%dT%H:%M"),
        error_messages={"required": "Selecciona la fecha y hora de finalización.",
                        "invalid": "Selecciona una fecha y hora de finalización válida."},
    )

    # These are the original rule implementations, not copies or new policies.
    CAPACIDAD_RECURSOS_AGENDA = CitaClienteForm.CAPACIDAD_RECURSOS_AGENDA
    _recurso_capacidad_servicio = CitaClienteForm._recurso_capacidad_servicio
    _rango_bloqueado_cita = CitaClienteForm._rango_bloqueado_cita
    _validar_disponibilidad_profesional = CitaClienteForm._validar_disponibilidad_profesional
    _validar_capacidad_recurso = CitaClienteForm._validar_capacidad_recurso
    _validar_traslapes_agenda_extendida = CitaClienteForm._validar_traslapes_agenda_extendida

    def __init__(self, data=None, *, cita):
        super().__init__(data=data)
        self.instance = cita
        self.empresa = cita.empresa
        self.cirugia_extendida_activa = self.empresa.slug in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA
        self.inicio_anterior, self.fin_anterior = rango_reagendable_cita(cita)
        self.initial.update(nueva_fecha_hora=self.inicio_anterior, nueva_fecha_hora_fin=self.fin_anterior)
        self._fin_omitido = self.is_bound and "nueva_fecha_hora_fin" not in self.data
        if self._fin_omitido:
            # Installed older clients posted only the start. Explicitly empty
            # ends from the new form are still invalid, never silently replaced.
            self.fields["nueva_fecha_hora_fin"].required = False

    def clean(self):
        cleaned = super().clean()
        inicio = cleaned.get("nueva_fecha_hora")
        fin = cleaned.get("nueva_fecha_hora_fin")
        if inicio is not None and self._fin_omitido:
            fin = inicio + (self.fin_anterior - self.inicio_anterior)
            cleaned["nueva_fecha_hora_fin"] = fin
        if inicio is None or fin is None:
            return cleaned
        if inicio.second or inicio.microsecond:
            self.add_error("nueva_fecha_hora", "Selecciona la hora de inicio en minutos completos.")
        if fin.second or fin.microsecond:
            self.add_error("nueva_fecha_hora_fin", "Selecciona la hora de finalización en minutos completos.")
        if fin <= inicio:
            self.add_error("nueva_fecha_hora_fin", "La finalización debe ser posterior al inicio de la cita.")
        if timezone.localtime(inicio).date() != timezone.localtime(fin).date():
            self.add_error("nueva_fecha_hora_fin", "El inicio y la finalización deben pertenecer al mismo día.")
        if self.errors:
            return cleaned

        cleaned["duracion_minutos"] = int((fin - inicio).total_seconds() // 60)
        try:
            self._validar_disponibilidad_profesional(inicio, fin, self.instance.profesional_salud)
        except forms.ValidationError:
            self.add_error(None, "El profesional no está disponible en el horario seleccionado.")
            return cleaned
        try:
            usa_capacidad = self._validar_capacidad_recurso(inicio, fin, self.instance.servicio_clinico)
        except forms.ValidationError:
            self.add_error(None, "No hay capacidad disponible para este servicio en el horario seleccionado.")
            return cleaned
        if not usa_capacidad:
            try:
                self._validar_traslapes_agenda_extendida(inicio, fin, self.instance.profesional_salud)
            except forms.ValidationError:
                self.add_error(None, "El horario seleccionado se cruza con otra cita del profesional.")
        return cleaned
