"""Recordatorios reutilizables con plazo fijo desde la atención clínica."""

from datetime import datetime
import re
from types import SimpleNamespace
from urllib.parse import urlencode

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
from .reminder_types import (
    REMINDER_PRESETS, PLAZO_CHOICES, calcular_fecha_recomendacion,
    catalogo_recordatorios, crear_tipo_recordatorio,
)
from .restricciones_citas import MENSAJE_NO_AGENDAR, mensaje_restriccion, validar_paciente_para_cita
from .treatment_reminders import ResultadoRecordatorios, programar_recordatorios_tratamiento


TIPOS_RECORDATORIOS_ESPECIALIDAD = frozenset({
    "capilar", "cirugia_plastica", "medicina_estetica", "terapias",
    "evaluacion_integral", "tricopigmentacion", "camara_hiperbarica", "terapias_postquirurgicas", "enfermeria",
})
ROW_FIELDS = ("tratamiento", "fecha", "hora", "periodo", "profesional", "nota")
TYPED_ROW_FIELDS = ("tipo_recordatorio", "hora", "periodo", "profesional", "nota")
POST_FIELDS = frozenset({"csrfmiddlewaretoken"} | {name + "[]" for name in ROW_FIELDS})
TYPED_POST_FIELDS = frozenset({"csrfmiddlewaretoken", "fecha_atencion"} | {name + "[]" for name in TYPED_ROW_FIELDS})
TYPE_POST_FIELDS = frozenset({"csrfmiddlewaretoken", "accion", "nombre", "plazo", "fecha_atencion"})
MAX_RECORDATORIOS = 40
ATTENTION_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?\Z")
SAVED_FALLBACK_HTML = (
    '<div data-specialty-reminder-content><p role="status" data-reminder-saved>'
    'Los recordatorios confirmados quedaron guardados en el calendario. '
    'Cierre y vuelva a abrir para actualizar la lista.</p></div>'
)
CAPTURE_SAVED_FALLBACK_HTML = (
    '<div data-specialty-reminder-content><p role="status" data-reminder-saved>'
    'Los recordatorios confirmados quedaron guardados en el calendario. '
    'Puede cerrar esta ventana y continuar con el formulario clínico.</p></div>'
)
TYPE_SAVED_FALLBACK_HTML = (
    '<div data-specialty-reminder-content><p role="status" data-reminder-type-saved>'
    'El tipo de recordatorio quedó guardado con su plazo. '
    'Cierre y vuelva a abrir para actualizar el catálogo.</p></div>'
)
HORA_CHOICES = [("", "Seleccione la hora")] + [
    (f"{hora:02}:{minuto:02}", f"{hora:02}:{minuto:02}")
    for hora in range(1, 13) for minuto in (0, 15, 30, 45)
]


def puede_programar_recordatorios_enfermeria(usuario, empresa):
    """Programar recordatorios no requiere escribir ni leer notas de Enfermería."""
    return bool(
        empresa and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and empresa.activa and interfaz_clinica_activa(empresa)
        and getattr(usuario, "is_authenticated", False) and getattr(usuario, "is_active", False)
        and usuario.puede_acceder_empresa(empresa)
        and (usuario.is_superuser or empresa.licencia_operativa)
        and empresa.tiene_modulo_activo("clinica_medica")
        and not rol_solo_lectura(usuario, empresa, "clinica")
        and usuario.tiene_permiso_erp("puede_crear_recordatorios_paciente", empresa)
    )


def puede_usar_recordatorios_especialidad(usuario, empresa, tipo, *, captura=False):
    """No confundir permiso para escribir una historia con permiso para agendar."""
    if captura:
        from .limited_specialty_entry import puede_capturar_especialidad

        return bool(
            puede_capturar_especialidad(usuario, empresa, tipo)
            and puede_programar_recordatorios_enfermeria(usuario, empresa)
        )
    from .views import _puede_historia_tipo

    if tipo == "enfermeria":
        return puede_programar_recordatorios_enfermeria(usuario, empresa)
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


def puede_crear_tipos_recordatorio(usuario, empresa, tipo):
    """Conservar la autoridad de catálogo previa al acceso de Enfermería."""
    anteriores = TIPOS_RECORDATORIOS_ESPECIALIDAD - {"enfermeria"}
    if tipo in anteriores:
        return puede_usar_recordatorios_especialidad(usuario, empresa, tipo)
    return any(puede_usar_recordatorios_especialidad(usuario, empresa, codigo) for codigo in anteriores)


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


class RecordatorioTipoEspecialidadForm(RecordatorioEspecialidadForm):
    tipo_recordatorio = forms.ChoiceField(label="Tipo de recordatorio", choices=(), widget=forms.HiddenInput)
    recomendacion = forms.CharField(label="Recomendar en", required=False, disabled=True)

    def __init__(self, *args, empresa, fecha_atencion=None, catalogo=None, **kwargs):
        super().__init__(*args, empresa=empresa, **kwargs)
        self.fecha_atencion = fecha_atencion
        self.calculation_error = None
        self.catalogo = {item["id"]: item for item in (
            catalogo if catalogo is not None else catalogo_recordatorios(empresa)
        )}
        self.fields["tipo_recordatorio"].choices = [(key, value["label"]) for key, value in self.catalogo.items()]
        for name in ("tratamiento", "fecha"):
            self.fields[name].required = False
            self.fields[name].disabled = True
        self.fields["fecha"].label = "Fecha recomendada"
        self.fields["fecha"].widget.attrs.pop("min", None)
        key = self.data.get("tipo_recordatorio[]") if self.is_bound else self.initial.get("tipo_recordatorio")
        opcion = self.catalogo.get(key)
        if opcion:
            self.initial["tratamiento"] = opcion["treatment"]
            self.initial["recomendacion"] = opcion["plazo_label"]
            if fecha_atencion is not None:
                try:
                    self.initial["fecha"] = calcular_fecha_recomendacion(
                        fecha_atencion.date(), opcion["months"], opcion["days"],
                    )
                except ValidationError as exc:
                    self.calculation_error = " ".join(exc.messages)
        self.order_fields(["tipo_recordatorio", "tratamiento", "recomendacion", "fecha",
            "hora", "periodo", "profesional", "nota"])

    def clean(self):
        cleaned = super().clean()
        if self.fecha_atencion is None:
            raise forms.ValidationError("Complete la fecha de atención clínica antes de programar.")
        if self.calculation_error:
            raise forms.ValidationError(self.calculation_error)
        # La selección, el nombre, el plazo y la fecha provienen del catálogo
        # de esta empresa. Los campos de presentación no aceptan sobreescrituras.
        opcion = self.catalogo.get(cleaned.get("tipo_recordatorio"))
        if opcion:
            cleaned["tratamiento"] = opcion["treatment"]
            cleaned["fecha"] = calcular_fecha_recomendacion(
                self.fecha_atencion.date(), opcion["months"], opcion["days"],
            )
        return cleaned


class CrearTipoRecordatorioForm(forms.Form):
    nombre = forms.CharField(label="Nombre del recordatorio", max_length=180)
    plazo = forms.ChoiceField(label="Recomendar en", choices=[("", "Seleccione el plazo"), *PLAZO_CHOICES])


def _fecha_atencion(value, *, required=False):
    if not value and not required:
        return None
    if not isinstance(value, str) or not ATTENTION_PATTERN.fullmatch(value):
        raise ValidationError("Revise la fecha de atención clínica.")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError("Revise la fecha de atención clínica.") from None


def url_recordatorios_especialidad(empresa, paciente_id, tipo, *, app=False, fecha_atencion="", captura=False):
    url = reverse("clinica_recordatorios_especialidad", args=[empresa.slug, paciente_id, tipo])
    params = {}
    if app:
        params["app"] = "1"
    if captura:
        params["captura"] = "1"
    # Browsers with the previous script append the date to the button URL
    # and compare it verbatim with the form action before submitting.
    if fecha_atencion:
        params["fecha_atencion"] = fecha_atencion
    return url + ("?" + urlencode(params) if params else "")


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


def _fragment(request, empresa, paciente, tipo, rows, *, saved=False, message="", errors=(),
        warnings=(), blocked=False, blocked_message="", fecha_atencion=None, attention_value="",
        catalogo=None, type_form=None, type_saved=False, type_message="", type_errors=(), captura=False):
    # Capturing a new note does not grant access to earlier reminders or the
    # shared type catalogue editor, even when the caller has broader permissions.
    items = [] if captura else _items(empresa, paciente)
    can_create_type = not captura and puede_crear_tipos_recordatorio(request.user, empresa, tipo)
    if paciente.no_agendar:
        blocked = True
        blocked_message = MENSAJE_NO_AGENDAR if captura else blocked_message or mensaje_restriccion(paciente, request.user)
    catalogo = catalogo if catalogo is not None else catalogo_recordatorios(empresa)
    rows = list(rows) or [RecordatorioTipoEspecialidadForm(
        empresa=empresa, fecha_atencion=fecha_atencion, catalogo=catalogo)]
    legacy = any(not isinstance(form, RecordatorioTipoEspecialidadForm) for form in rows)
    if blocked:
        for form in rows:
            for campo in form.fields.values():
                campo.widget.attrs["disabled"] = True
    schedule_enabled = legacy or fecha_atencion is not None
    return render_to_string("clinica/includes/specialty_reminder_dialog.html", {
        "empresa": SimpleNamespace(pk=empresa.pk, id=empresa.pk, slug=empresa.slug, nombre=empresa.nombre),
        "paciente": SimpleNamespace(pk=paciente.pk, id=paciente.pk, nombre=paciente.nombre),
        "tipo": tipo, "reminder_form": rows[0], "reminder_rows": rows,
        "reminder_row_template": (RecordatorioEspecialidadForm(empresa=empresa, index="__ROW__") if legacy else
            RecordatorioTipoEspecialidadForm(empresa=empresa, index="__ROW__", fecha_atencion=fecha_atencion, catalogo=catalogo)),
        "reminder_presets": catalogo, "reminder_today": timezone.localdate().isoformat(),
        "reminder_attention_value": attention_value,
        "reminder_base_date": fecha_atencion.date().isoformat() if fecha_atencion else "",
        "reminder_schedule_enabled": schedule_enabled, "reminder_legacy": legacy,
        "reminder_max_rows": MAX_RECORDATORIOS,
        "reminder_items": items, "recordatorios_tratamiento": items,
        "reminder_capture_mode": captura,
        "reminder_post_url": url_recordatorios_especialidad(empresa, paciente.pk, tipo,
            app=request.GET.get("app") == "1", fecha_atencion=attention_value, captura=captura),
        "reminder_saved": saved, "reminder_message": message,
        "reminder_errors": list(errors), "reminder_warnings": list(warnings),
        "reminder_blocked": blocked, "reminder_blocked_message": blocked_message or (message if blocked and not saved else ""),
        "reminder_can_create_type": can_create_type,
        "type_form": (type_form if type_form is not None else CrearTipoRecordatorioForm(auto_id="reminder-type-%s")) if can_create_type else False,
        "reminder_type_saved": type_saved, "reminder_type_message": type_message,
        "reminder_type_errors": list(type_errors),
    }, request=request)


def _respuesta_fragmento(request, empresa, paciente, tipo, rows, *, ok=False, status=200, **kwargs):
    try:
        html = _fragment(request, empresa, paciente, tipo, rows, **kwargs)
    except Exception:
        if kwargs.get("saved"):
            html = CAPTURE_SAVED_FALLBACK_HTML if kwargs.get("captura") else SAVED_FALLBACK_HTML
        elif kwargs.get("type_saved"):
            html = TYPE_SAVED_FALLBACK_HTML
        else:
            return _json(status=503)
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


def _filas_tipos(post):
    total = len(post.getlist("tipo_recordatorio[]"))
    if not 1 <= total <= MAX_RECORDATORIOS:
        raise ValueError("invalid row count")
    for name in TYPED_ROW_FIELDS:
        count = len(post.getlist(name + "[]"))
        if count != total and not (name in {"profesional", "nota"} and count == 0):
            raise ValueError("misaligned rows")
    return [{
        name + "[]": post.getlist(name + "[]")[index] if name + "[]" in post else ""
        for name in TYPED_ROW_FIELDS
    } for index in range(total)]


def recordatorios_especialidad(request, empresa_slug, paciente_id, tipo):
    if request.method not in {"GET", "HEAD", "POST"}:
        response = _json(status=405)
        response["Allow"] = "GET, HEAD, POST"
        return response
    if "captura" in request.GET and request.GET.getlist("captura") != ["1"]:
        return _json(status=400)
    captura = request.GET.get("captura") == "1"
    empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
    if not puede_usar_recordatorios_especialidad(request.user, empresa, tipo, captura=captura):
        return _json(status=403)
    crear_tipo = request.method == "POST" and request.POST.get("accion") == "crear_tipo"
    if crear_tipo and (captura or not puede_crear_tipos_recordatorio(request.user, empresa, tipo)):
        return _json(status=403)
    typed = request.method == "POST" and "tipo_recordatorio[]" in request.POST
    if captura and request.method == "POST" and not typed:
        return _json(status=400)
    allowed = TYPE_POST_FIELDS if crear_tipo else TYPED_POST_FIELDS if typed else POST_FIELDS
    if (
        set(request.GET) - {"app", "fecha_atencion", "captura"}
        or ("app" in request.GET and request.GET.getlist("app") != ["1"])
        or any(len(request.GET.getlist(key)) != 1 for key in request.GET)
        or request.FILES
        or (request.method != "POST" and (request.POST or request.body))
        or (request.method == "POST" and (set(request.POST) - allowed
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST if not key.endswith("[]"))))
    ):
        return _json(status=400)
    attention_value = request.GET.get("fecha_atencion", "")
    if "fecha_atencion" in request.GET and not attention_value:
        return _json(status=400)
    if typed and not request.POST.get("fecha_atencion"):
        return _json(status=400)
    if request.method == "POST" and (typed or crear_tipo):
        body_base = request.POST.get("fecha_atencion", "")
        if attention_value and body_base and attention_value != body_base:
            return _json(status=400)
        attention_value = body_base or attention_value
    try:
        attention = _fecha_atencion(attention_value, required=typed or captura)
    except ValidationError:
        return _json(status=400)
    if request.method == "HEAD":
        return _json(ok=True)
    pacientes = Paciente.objects.filter(pk=paciente_id, empresa=empresa)
    if captura:
        pacientes = pacientes.only("pk", "empresa_id", "nombre", "no_agendar")
    paciente = pacientes.first()
    if paciente is None:
        return _json(status=404)
    catalogo = catalogo_recordatorios(empresa)
    ctx = {"fecha_atencion": attention, "attention_value": attention_value, "catalogo": catalogo, "captura": captura}
    initial_rows = [RecordatorioTipoEspecialidadForm(empresa=empresa, fecha_atencion=attention, catalogo=catalogo)]
    if request.method == "GET":
        blocked = bool(paciente.no_agendar)
        return _respuesta_fragmento(request, empresa, paciente, tipo, initial_rows, ok=True,
            blocked=blocked, message=(MENSAJE_NO_AGENDAR if captura else mensaje_restriccion(paciente, request.user)) if blocked else "", **ctx)
    if crear_tipo:
        form = CrearTipoRecordatorioForm(request.POST, auto_id="reminder-type-%s")
        if not form.is_valid():
            return _respuesta_fragmento(request, empresa, paciente, tipo, initial_rows, type_form=form, status=400, **ctx)
        try:
            nuevo, created = crear_tipo_recordatorio(empresa=empresa, usuario=request.user,
                nombre=form.cleaned_data["nombre"], plazo=form.cleaned_data["plazo"])
        except ValidationError as exc:
            for key, messages in getattr(exc, "message_dict", {None: exc.messages}).items():
                for message in messages:
                    form.add_error(key if key in form.fields else None, message)
            return _respuesta_fragmento(request, empresa, paciente, tipo, initial_rows, type_form=form, status=400, **ctx)
        # Un tipo confirmado no debe parecer fallido por un error de presentación.
        try:
            ctx["catalogo"] = catalogo_recordatorios(empresa)
            initial_rows = [RecordatorioTipoEspecialidadForm(empresa=empresa, fecha_atencion=attention, catalogo=ctx["catalogo"])]
        except Exception:
            return _json(ok=True, html=TYPE_SAVED_FALLBACK_HTML, status=201 if created else 200)
        return _respuesta_fragmento(request, empresa, paciente, tipo, initial_rows, ok=True,
            status=201 if created else 200, type_saved=True,
            type_message="Tipo de recordatorio guardado con su plazo fijo." if created else "Este tipo de recordatorio ya estaba guardado.",
            **ctx)
    try:
        datos = _filas_tipos(request.POST) if typed else _filas_post(request.POST)
    except ValueError:
        return _json(status=400)
    rows = [RecordatorioTipoEspecialidadForm(data, empresa=empresa, index=i,
        fecha_atencion=attention, catalogo=catalogo) if typed else
        RecordatorioEspecialidadForm(data, empresa=empresa, index=i) for i, data in enumerate(datos)]
    try:
        validar_paciente_para_cita(paciente.pk, empresa.pk, usuario=request.user)
    except ValidationError as exc:
        return _respuesta_fragmento(request, empresa, paciente, tipo, rows,
            blocked=True, message=MENSAJE_NO_AGENDAR if captura else " ".join(exc.messages), status=403, **ctx)
    if not all([form.is_valid() for form in rows]):
        return _respuesta_fragmento(request, empresa, paciente, tipo, rows, status=400, **ctx)
    resultado = ResultadoRecordatorios()
    pending = []
    # Conservar el guardado y su validación por fila antes de sincronizar.
    # No prolongar un bloqueo del paciente durante los bloqueos de agenda.
    for index, form in enumerate(rows):
        row = form.cleaned_data
        guardado = programar_recordatorios_tratamiento(
            empresa=empresa, paciente=paciente, usuario=request.user,
            tratamientos=[row["tratamiento"]], fechas=[row["fecha"].isoformat()],
            horas=[row["hora"]], periodos=[row["periodo"]],
            profesionales_ids=[str(row["profesional"].pk) if row["profesional"] else ""],
            notas=[row["nota"]],
        )
        resultado.creadas += guardado.creadas
        resultado.citas.extend(guardado.citas)
        resultado.errores.extend(error.replace("Fila 1:", f"Fila {index + 1}:", 1) for error in guardado.errores)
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
            blocked=blocked, message=(MENSAJE_NO_AGENDAR if captura else " ".join(resultado.errores)) if blocked else "",
            errors=[] if blocked else resultado.errores, status=403 if blocked else 400, **ctx)
    message = f"{resultado.creadas} recordatorio(s) guardado(s) en el calendario."
    if pending:
        message += f" Quedan {len(pending)} sin programar."
    return _respuesta_fragmento(request, empresa, paciente, tipo, pending or initial_rows,
        ok=True, status=201, saved=True, message=message, errors=[] if blocked else resultado.errores,
        warnings=resultado.advertencias, blocked=blocked,
        blocked_message=(MENSAJE_NO_AGENDAR if captura else " ".join(resultado.errores)) if blocked else "", **ctx)
