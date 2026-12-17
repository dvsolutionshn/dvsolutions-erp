"""Recordatorios de calendario desde las especialidades, sin enviar la atención."""

from types import SimpleNamespace

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.access import interfaz_clinica_activa
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, historial_paciente_limitado, rol_clinico_granular
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from .models import CitaClinica, Paciente, ProfesionalSalud
from .restricciones_citas import MENSAJE_NO_AGENDAR, mensaje_restriccion, validar_paciente_para_cita
from .treatment_reminders import ResultadoRecordatorios, programar_recordatorios_tratamiento


TIPOS_RECORDATORIOS_ESPECIALIDAD = frozenset({
    "capilar", "cirugia_plastica", "medicina_estetica", "terapias",
    "evaluacion_integral", "tricopigmentacion", "camara_hiperbarica", "terapias_postquirurgicas",
})
ROW_FIELDS = ("tratamiento", "fecha", "hora", "periodo", "profesional", "nota")
POST_FIELDS = frozenset({"csrfmiddlewaretoken"} | {name + "[]" for name in ROW_FIELDS})
MAX_RECORDATORIOS = 40
SAVED_FALLBACK_HTML = (
    '<div data-specialty-reminder-content><p role="status" data-reminder-saved>'
    'Los recordatorios confirmados quedaron guardados en el calendario. '
    'Cierre y vuelva a abrir para actualizar la lista.'
    '</p></div>'
)
HORA_CHOICES = [("", "Seleccione la hora")] + [
    (f"{hora:02}:{minuto:02}", f"{hora:02}:{minuto:02}")
    for hora in range(1, 13) for minuto in (0, 15, 30, 45)
]
# Mismos tratamientos y plazos que el panel original del expediente.
# Son sugerencias para una fecha editable; no generan recurrencias.
REMINDER_PRESETS = (
    {'id':'0','treatment':'Retoque de Botox','months':4,'days':0,'label':'Botox','hint':'Retoque sugerido en 4 meses'},
    {'id':'1','treatment':'Retoque de Fillers','months':10,'days':0,'label':'Fillers','hint':'Retoque sugerido en 10 meses'},
    {'id':'2','treatment':'Control de Hilos tensores','months':10,'days':0,'label':'Hilos tensores','hint':'Control sugerido en 10 meses'},
    {'id':'3','treatment':'Control de Bioestimuladores Colageno','months':10,'days':0,'label':'Bioestimuladores Colageno','hint':'Control sugerido en 10 meses'},
    {'id':'4','treatment':'Seguimiento de Manchas','months':1,'days':0,'label':'Manchas','hint':'Seguimiento sugerido en 1 mes'},
    {'id':'5','treatment':'Seguimiento de Alopecia','months':1,'days':0,'label':'Alopecia','hint':'Seguimiento sugerido en 1 mes'},
    {'id':'6','treatment':'Control de Sueroterapia','months':2,'days':0,'label':'Sueroterapias','hint':'Control sugerido en 2 meses'},
    {'id':'7','treatment':'Revision post trasplante','months':3,'days':0,'label':'Revision post trasplante','hint':'Control sugerido cada 3 meses'},
    {'id':'8','treatment':'Seguimiento de Acne','months':1,'days':0,'label':'Acne','hint':'Seguimiento sugerido cada mes'},
    {'id':'9','treatment':'Control de Skinbooster','months':3,'days':0,'label':'Skinbooster','hint':'Control sugerido en 3 meses'},
    {'id':'10','treatment':'Control de PDRN salmon','months':1,'days':0,'label':'PDRN salmon','hint':'Control sugerido en 1 mes'},
    {'id':'11','treatment':'PRP facial','months':3,'days':0,'label':'PRP facial','hint':'Control sugerido cada 3 meses'},
    {'id':'12','treatment':'Exosomas','months':3,'days':0,'label':'Exosomas','hint':'Control sugerido cada 3 meses'},
    {'id':'13','treatment':'Rejuvenecimiento facial','months':10,'days':0,'label':'Rejuvenecimiento facial','hint':'Control sugerido en 10 meses'},
    {'id':'14','treatment':'Fototerapia LED','months':1,'days':0,'label':'Fototerapia LED','hint':'Control sugerido en 1 mes'},
    {'id':'15','treatment':'Radiofrecuencia facial Exilis','months':0,'days':7,'label':'Radiofrecuencia facial (Exilis)','hint':'Seguimiento semanal'},
    {'id':'16','treatment':'Radiofrecuencia fraccionada con microagujas Matrix Pro','months':3,'days':0,'label':'Matrix Pro','hint':'Control sugerido cada 3 meses'},
    {'id':'17','treatment':'IPL para manchas','months':2,'days':0,'label':'IPL para manchas','hint':'Control sugerido en 2 meses'},
    {'id':'18','treatment':'Laser CO2 fraccionado','months':3,'days':0,'label':'Laser CO2 fraccionado','hint':'Control sugerido en 3 meses'},
    {'id':'19','treatment':'Hollywood Peel','months':1,'days':0,'label':'Hollywood Peel','hint':'Control sugerido en 1 mes'},
    {'id':'20','treatment':'Spectra laser','months':2,'days':0,'label':'Spectra laser','hint':'Control sugerido en 2 meses'},
    {'id':'21','treatment':'Depilacion laser','months':1,'days':0,'label':'Depilacion laser','hint':'Sesion sugerida cada mes'},
    {'id':'22','treatment':'Reposicion linea cremas piel/cabello','months':3,'days':0,'label':'Reposicion cremas piel/cabello','hint':'Seguimiento sugerido cada 3 meses'},
    {'id':'23','treatment':'Paciente que no ha venido','months':7,'days':0,'label':'Paciente que no ha venido','hint':'Alerta sugerida en 7 meses'},
)


def puede_usar_recordatorios_especialidad(usuario, empresa, tipo):
    """No confundir permiso para escribir una historia con permiso para agendar."""
    from .views import _puede_historia_tipo

    if not (
        tipo in TIPOS_RECORDATORIOS_ESPECIALIDAD
        and empresa and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and empresa.activa and interfaz_clinica_activa(empresa)
        and getattr(usuario, "is_authenticated", False) and getattr(usuario, "is_active", False)
        and usuario.puede_acceder_empresa(empresa)
        and (usuario.is_superuser or empresa.licencia_operativa)
        and empresa.tiene_modulo_activo("clinica_medica")
    ):
        return False
    if rol_solo_lectura(usuario, empresa, "clinica") or historial_paciente_limitado(usuario, empresa):
        return False
    permiso = "puede_crear_recordatorios_paciente" if rol_clinico_granular(usuario, empresa) else "puede_pacientes"
    return bool(
        usuario.tiene_permiso_erp(permiso, empresa)
        and (_puede_historia_tipo(usuario, empresa, tipo, crear=True)
             or _puede_historia_tipo(usuario, empresa, tipo, editar=True))
    )


class RecordatorioEspecialidadForm(forms.Form):
    tratamiento = forms.CharField(label="Tratamiento / seguimiento", max_length=180,
        widget=forms.TextInput(attrs={"placeholder": "Ej. Control capilar o próxima aplicación"}))
    fecha = forms.DateField(label="Fecha", input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    hora = forms.ChoiceField(label="Hora", choices=HORA_CHOICES)
    periodo = forms.ChoiceField(label="AM / PM", choices=[("AM", "AM"), ("PM", "PM")])
    profesional = forms.ModelChoiceField(label="Profesional de la cita", required=False,
        queryset=ProfesionalSalud.objects.none(), empty_label="Sin asignar",
        help_text="Opcional: profesional que atenderá el seguimiento.")
    nota = forms.CharField(label="Nota del recordatorio", required=False, max_length=4000,
        widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, empresa, index=0, **kwargs):
        kwargs.setdefault("initial", {"hora": "09:00", "periodo": "AM"})
        super().__init__(*args, **kwargs)
        self.fields["profesional"].queryset = ProfesionalSalud.objects.filter(
            empresa=empresa, activo=True,
        ).order_by("nombre", "pk")
        self.fields["fecha"].widget.attrs["min"] = timezone.localdate().isoformat()
        for name, field in self.fields.items():
            field.widget.attrs["id"] = f"specialty-reminder-row-{index}-{name}"

    def add_prefix(self, field_name):
        return field_name + "[]"

    def clean(self):
        from .views import _fecha_hora_recordatorio_desde_post

        cleaned = super().clean()
        if all(cleaned.get(name) for name in ("fecha", "hora", "periodo")):
            try:
                momento = _fecha_hora_recordatorio_desde_post(
                    cleaned["fecha"].isoformat(), cleaned["hora"], cleaned["periodo"],
                )
            except ValueError:
                raise forms.ValidationError("Revise la fecha y hora del recordatorio.") from None
            if momento <= timezone.now():
                raise forms.ValidationError("Seleccione una fecha y hora futuras para el recordatorio.")
        return cleaned


def url_recordatorios_especialidad(empresa, paciente_id, tipo, *, app=False):
    url = reverse("clinica_recordatorios_especialidad", args=[empresa.slug, paciente_id, tipo])
    return url + ("?app=1" if app else "")


def _json(*, ok=False, html="", status=200):
    response = JsonResponse({"ok": ok, "html": html}, status=status)
    response["Cache-Control"] = "private, no-store"
    response["Vary"] = "Cookie"
    return response


def _items(empresa, paciente):
    recordatorios = CitaClinica.objects.filter(
        empresa=empresa, paciente=paciente, es_recordatorio_tratamiento=True,
        fecha_hora__gte=timezone.now(), estado__in=["solicitada", "confirmada", "en_atencion"],
    ).filter(Q(profesional__isnull=True) | Q(profesional__empresa=empresa)).select_related(
        "profesional",
    ).order_by("fecha_hora", "pk")[:8]
    return [{
        "tratamiento": item.tratamiento_recordatorio or item.motivo,
        "fecha_hora": item.fecha_hora,
        "profesional": item.profesional.nombre if item.profesional_id else "Sin asignar",
        "estado": item.estado, "estado_label": item.get_estado_display(),
    } for item in recordatorios]


def _fragment(request, empresa, paciente, tipo, rows, *, saved=False, message="", errors=(), warnings=(), blocked=False, blocked_message=""):
    items = _items(empresa, paciente)
    rows = list(rows) or [RecordatorioEspecialidadForm(empresa=empresa)]
    if blocked:
        for form in rows:
            for campo in form.fields.values():
                campo.widget.attrs["disabled"] = True
    caption = "Seleccione uno o varios tratamientos, revise las fechas sugeridas y envíelos al calendario."
    return render_to_string("clinica/includes/specialty_reminder_dialog.html", {
        "empresa": SimpleNamespace(pk=empresa.pk, id=empresa.pk, slug=empresa.slug, nombre=empresa.nombre),
        "paciente": SimpleNamespace(pk=paciente.pk, id=paciente.pk, nombre=paciente.nombre),
        "tipo": tipo, "reminder_form": rows[0], "reminder_rows": rows,
        "reminder_row_template": RecordatorioEspecialidadForm(empresa=empresa, index="__ROW__"),
        "reminder_presets": REMINDER_PRESETS, "reminder_today": timezone.localdate().isoformat(),
        "reminder_max_rows": MAX_RECORDATORIOS,
        "reminder_items": items, "recordatorios_tratamiento": items,
        "reminder_post_url": url_recordatorios_especialidad(empresa, paciente.pk, tipo, app=request.GET.get("app") == "1"),
        "reminder_saved": saved, "reminder_message": message,
        "reminder_errors": list(errors), "reminder_warnings": list(warnings),
        "reminder_blocked": blocked, "reminder_blocked_message": blocked_message or (message if blocked and not saved else ""),
        "reminder_caption": caption, "reminder_description": caption,
    }, request=request)


def _respuesta_fragmento(request, empresa, paciente, tipo, rows, *, ok=False, status=200, **kwargs):
    try:
        html = _fragment(request, empresa, paciente, tipo, rows, **kwargs)
    except Exception:
        if not kwargs.get("saved"):
            return _json(status=503)
        # No invitar a repetir un lote que el servidor ya confirmó.
        html = SAVED_FALLBACK_HTML
    return _json(ok=ok, html=html, status=status)


def _filas_post(post):
    total = len(post.getlist("tratamiento[]"))
    if not 1 <= total <= MAX_RECORDATORIOS:
        raise ValueError("invalid row count")
    for name in ROW_FIELDS:
        count = len(post.getlist(name + "[]"))
        if count != total and not (name in {"profesional", "nota"} and count == 0):
            raise ValueError("misaligned rows")
    filas = []
    for index in range(total):
        data = {
            name + "[]": post.getlist(name + "[]")[index] if name + "[]" in post else ""
            for name in ROW_FIELDS
        }
        # Una fila manual vacía no impide enviar otros tratamientos completos.
        if any(data[name + "[]"].strip() for name in ("tratamiento", "fecha", "profesional", "nota")):
            filas.append(data)
    return filas or [{name + "[]": "" for name in ROW_FIELDS}]


def recordatorios_especialidad(request, empresa_slug, paciente_id, tipo):
    if request.method not in {"GET", "HEAD", "POST"}:
        response = _json(status=405)
        response["Allow"] = "GET, HEAD, POST"
        return response
    empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
    if not puede_usar_recordatorios_especialidad(request.user, empresa, tipo):
        return _json(status=403)
    if (
        set(request.GET) - {"app"}
        or ("app" in request.GET and request.GET.getlist("app") != ["1"])
        or any(len(request.GET.getlist(key)) != 1 for key in request.GET)
        or request.FILES
        or (request.method != "POST" and (request.POST or request.body))
        or (request.method == "POST" and (set(request.POST) - POST_FIELDS
            or len(request.POST.getlist("csrfmiddlewaretoken")) > 1))
    ):
        return _json(status=400)
    if request.method == "HEAD":
        return _json(ok=True)
    paciente = Paciente.objects.filter(pk=paciente_id, empresa=empresa).first()
    if paciente is None:
        return _json(status=404)
    if request.method == "GET":
        blocked = bool(paciente.no_agendar)
        return _respuesta_fragmento(request, empresa, paciente, tipo,
            [RecordatorioEspecialidadForm(empresa=empresa)], ok=True,
            blocked=blocked, message=mensaje_restriccion(paciente, request.user) if blocked else "")
    try:
        datos = _filas_post(request.POST)
    except ValueError:
        return _json(status=400)
    rows = [RecordatorioEspecialidadForm(data, empresa=empresa, index=i) for i, data in enumerate(datos)]
    try:
        validar_paciente_para_cita(paciente.pk, empresa.pk, usuario=request.user)
    except ValidationError as exc:
        return _respuesta_fragmento(request, empresa, paciente, tipo, rows,
            blocked=True, message=" ".join(exc.messages), status=403)
    validas = [form.is_valid() for form in rows]
    if not all(validas):
        return _respuesta_fragmento(request, empresa, paciente, tipo, rows, status=400)
    cleaned = [form.cleaned_data for form in rows]
    resultado = ResultadoRecordatorios()
    pending = []
    # Reutilizar el bloqueo y la validación de NO AGENDAR de cada guardado.
    # No retener un bloqueo del paciente durante la sincronización de agenda:
    # ésta tiene sus propios bloqueos y conserva el orden del flujo original.
    for index, row in enumerate(cleaned):
        guardado = programar_recordatorios_tratamiento(
            empresa=empresa, paciente=paciente, usuario=request.user,
            tratamientos=[row["tratamiento"]], fechas=[row["fecha"].isoformat()],
            horas=[row["hora"]], periodos=[row["periodo"]],
            profesionales_ids=[str(row["profesional"].pk) if row["profesional"] else ""],
            notas=[row["nota"]],
        )
        resultado.creadas += guardado.creadas
        resultado.citas.extend(guardado.citas)
        resultado.errores.extend(
            error.replace("Fila 1:", f"Fila {index + 1}:", 1) for error in guardado.errores
        )
        resultado.advertencias.extend(guardado.advertencias)
        if not guardado.creadas:
            pending.append(rows[index])
        if guardado.restriccion or any(MENSAJE_NO_AGENDAR in error for error in guardado.errores):
            resultado.restriccion = True
            pending.extend(rows[index + 1:])
            break
    blocked = resultado.restriccion or any(MENSAJE_NO_AGENDAR in error for error in resultado.errores)
    if not resultado.creadas:
        return _respuesta_fragmento(request, empresa, paciente, tipo, rows,
            blocked=blocked, message=" ".join(resultado.errores) if blocked else "",
            errors=[] if blocked else resultado.errores, status=403 if blocked else 400)
    # Los pendientes se identifican por fila, incluso si una fila intermedia
    # quedó inválida. No devolver guardados como pendientes para repetirlos.
    message = f"{resultado.creadas} recordatorio(s) guardado(s) en el calendario."
    if pending:
        message += f" Quedan {len(pending)} sin programar."
    return _respuesta_fragmento(request, empresa, paciente, tipo,
        pending or [RecordatorioEspecialidadForm(empresa=empresa)], ok=True, status=201,
        saved=True, message=message, errors=[] if blocked else resultado.errores,
        warnings=resultado.advertencias,
        blocked=blocked, blocked_message=" ".join(resultado.errores) if blocked else "")
