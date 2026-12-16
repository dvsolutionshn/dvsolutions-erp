"""Programación rápida de recordatorios desde un formulario clínico editable."""

from datetime import datetime, time
from importlib import import_module
from importlib.util import find_spec
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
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
from .treatment_reminders import programar_recordatorios_tratamiento


TIPOS_RECORDATORIOS_ESPECIALIDAD = frozenset({
    "capilar", "cirugia_plastica", "medicina_estetica", "terapias",
    "evaluacion_integral", "tricopigmentacion", "camara_hiperbarica", "terapias_postquirurgicas",
})
POST_FIELDS = frozenset({"csrfmiddlewaretoken", "tratamiento", "fecha", "hora", "periodo", "profesional", "nota"})
QUEUE_POST_FIELDS = frozenset({"csrfmiddlewaretoken", "tratamiento", "fecha", "fecha_recomendada", "profesional", "servicio", "nota"})
HONDURAS = ZoneInfo("America/Tegucigalpa")
SAVED_FALLBACK_HTML = (
    '<div data-specialty-reminder-content><p role="status" data-reminder-saved>'
    'El recordatorio quedó programado. Cierre y vuelva a abrir para actualizar la lista.'
    '</p></div>'
)
HORA_CHOICES = [("", "Seleccione la hora")] + [
    (f"{hora:02}:{minuto:02}", f"{hora:02}:{minuto:02}")
    for hora in range(1, 13) for minuto in (0, 15, 30, 45)
]


class _AdaptadorNoDisponible(Exception):
    """Una integración ya instalada no se sustituye silenciosamente por otra."""


def _adaptador_recordatorios_empresa(empresa):
    if empresa.slug != "hospital_mia":
        return None
    nombre = "clinica.programar_recordatorios_tratamiento"
    try:
        if find_spec(nombre) is None:
            return None
        modulo = import_module(nombre)
        if modulo.EMPRESA_RECORDATORIOS_TRATAMIENTO != empresa.slug or not all(
            callable(getattr(modulo, nombre, None)) for nombre in (
                "puede_programar_recordatorios_tratamiento", "contexto_recordatorios_tratamiento",
                "programar_recordatorios_whatsapp",
            )
        ):
            raise _AdaptadorNoDisponible
        return modulo
    except Exception:
        raise _AdaptadorNoDisponible from None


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
    tratamiento = forms.CharField(label="Tratamiento o seguimiento", max_length=180,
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

    def __init__(self, *args, empresa, contexto_cola=None, **kwargs):
        kwargs.setdefault("auto_id", "specialty-reminder-%s")
        kwargs.setdefault("initial", {"hora": "09:00", "periodo": "AM"})
        super().__init__(*args, **kwargs)
        self.modo_cola = contexto_cola is not None
        self.fields["profesional"].queryset = ProfesionalSalud.objects.filter(
            empresa=empresa, activo=True,
        ).order_by("nombre", "pk")
        hoy = timezone.localdate(timezone=HONDURAS) if self.modo_cola else timezone.localdate()
        self.fields["fecha"].widget.attrs["min"] = hoy.isoformat()
        if self.modo_cola:
            self.fields.pop("hora")
            self.fields.pop("periodo")
            self.fields["fecha"].label = "Fecha de envío del recordatorio"
            self.fields["fecha"].help_text = "Envío programado a las 9:00 a. m., hora de Honduras."
            self.fields["profesional"].required = True
            self.fields["profesional"].empty_label = "Seleccione el profesional"
            self.fields["profesional"].help_text = "Profesional que atenderá la próxima cita."
            self.fields["fecha_recomendada"] = forms.DateField(
                label="Fecha recomendada para la cita", input_formats=["%Y-%m-%d"],
                widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "min": hoy.isoformat()}),
            )
            self.fields["servicio"] = forms.ModelChoiceField(
                label="Servicio de la próxima cita", empty_label="Seleccione el servicio",
                queryset=contexto_cola["servicios_recordatorios"].filter(empresa=empresa, activo=True),
            )
            self.fields["nota"] = forms.CharField(label="Nota del recordatorio", required=False, max_length=2000,
                widget=forms.Textarea(attrs={"rows": 2}))
            self.order_fields(["tratamiento", "fecha", "fecha_recomendada", "profesional", "servicio", "nota"])

    def clean(self):
        from .views import _fecha_hora_recordatorio_desde_post

        cleaned = super().clean()
        if self.modo_cola:
            fecha, recomendada = cleaned.get("fecha"), cleaned.get("fecha_recomendada")
            if fecha and datetime.combine(fecha, time(9), HONDURAS) <= timezone.now():
                self.add_error("fecha", "Seleccione una fecha cuyo envío de las 9:00 a. m. esté en el futuro.")
            if recomendada and (recomendada.year > timezone.localdate(timezone=HONDURAS).year + 10
                    or (fecha and recomendada < fecha)):
                self.add_error("fecha_recomendada", "La fecha recomendada debe ser igual o posterior al envío, dentro de los próximos diez años.")
            return cleaned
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


def _items(empresa, paciente, contexto_cola=None):
    if contexto_cola is not None:
        items = []
        for item in contexto_cola["recordatorios_whatsapp"]:
            if (item.empresa_id != empresa.pk or item.paciente_id != paciente.pk or item.tipo != "tratamiento"
                    or (item.profesional_id and item.profesional.empresa_id != empresa.pk)
                    or (item.servicio_id and item.servicio.empresa_id != empresa.pk)):
                continue
            items.append({
                "tratamiento": item.tratamiento, "fecha_hora": item.programada_para,
                "fecha_recomendada": item.fecha_recomendada,
                "profesional": item.profesional.nombre if item.profesional_id else "Sin asignar",
                "servicio": item.servicio.nombre if item.servicio_id else "",
                "estado": item.estado, "estado_label": item.get_estado_display(),
            })
            if len(items) == 8:
                break
        return items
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


def _fragment(request, empresa, paciente, tipo, form, *, contexto_cola=None, saved=False, message="", errors=(), warnings=(), blocked=False):
    items = _items(empresa, paciente, contexto_cola)
    caption = (
        "Programe el envío por WhatsApp a las 9:00 a. m. y la fecha recomendada para la próxima cita."
        if contexto_cola is not None else "Programe un seguimiento en el calendario del paciente."
    )
    if blocked:
        for campo in form.fields.values():
            campo.widget.attrs["disabled"] = True
    return render_to_string("clinica/includes/specialty_reminder_dialog.html", {
        "empresa": SimpleNamespace(pk=empresa.pk, id=empresa.pk, slug=empresa.slug, nombre=empresa.nombre),
        "paciente": SimpleNamespace(pk=paciente.pk, id=paciente.pk, nombre=paciente.nombre),
        "tipo": tipo, "reminder_form": form,
        "reminder_items": items, "recordatorios_tratamiento": items,
        "reminder_post_url": url_recordatorios_especialidad(empresa, paciente.pk, tipo, app=request.GET.get("app") == "1"),
        "reminder_saved": saved, "reminder_message": message,
        "reminder_errors": list(errors), "reminder_warnings": list(warnings),
        "reminder_blocked": blocked, "reminder_blocked_message": message if blocked else "",
        "reminder_queue": contexto_cola is not None,
        "reminder_caption": caption, "reminder_description": caption,
    }, request=request)


def _respuesta_fragmento(request, empresa, paciente, tipo, form, *, ok=False, status=200, **kwargs):
    try:
        html = _fragment(request, empresa, paciente, tipo, form, **kwargs)
    except Exception:
        if not kwargs.get("saved"):
            return _json(status=503)
        # El guardado ya terminó; un fallo de presentación no debe invitar a
        # repetir una programación que el servidor confirmó.
        html = SAVED_FALLBACK_HTML
    return _json(ok=ok, html=html, status=status)


def _contexto_cola(adaptador, usuario, empresa, paciente):
    if adaptador is None:
        return None
    try:
        contexto = adaptador.contexto_recordatorios_tratamiento(usuario, empresa, paciente)
        if (not isinstance(contexto, dict) or "recordatorios_whatsapp" not in contexto
                or "servicios_recordatorios" not in contexto):
            raise _AdaptadorNoDisponible
        return contexto
    except Exception:
        raise _AdaptadorNoDisponible from None


def _es_restriccion(exc):
    return getattr(exc, "code", None) == "paciente_no_agendar" or any(
        MENSAJE_NO_AGENDAR in message for message in exc.messages
    )


def recordatorios_especialidad(request, empresa_slug, paciente_id, tipo):
    if request.method not in {"GET", "HEAD", "POST"}:
        response = _json(status=405)
        response["Allow"] = "GET, HEAD, POST"
        return response
    empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
    if not puede_usar_recordatorios_especialidad(request.user, empresa, tipo):
        return _json(status=403)
    try:
        adaptador = _adaptador_recordatorios_empresa(empresa)
        if adaptador is not None and not adaptador.puede_programar_recordatorios_tratamiento(request.user, empresa):
            return _json(status=403)
    except PermissionDenied:
        return _json(status=403)
    except Exception:
        return _json(status=503)
    permitidos = QUEUE_POST_FIELDS if adaptador is not None else POST_FIELDS
    if (
        set(request.GET) - {"app"}
        or ("app" in request.GET and request.GET.getlist("app") != ["1"])
        or any(len(request.GET.getlist(key)) != 1 for key in request.GET)
        or request.FILES
        or (request.method != "POST" and (request.POST or request.body))
        or (request.method == "POST" and (set(request.POST) - permitidos
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST)))
    ):
        return _json(status=400)
    if request.method == "HEAD":
        return _json(ok=True)
    paciente = Paciente.objects.filter(pk=paciente_id, empresa=empresa).first()
    if paciente is None:
        return _json(status=404)
    try:
        contexto_cola = _contexto_cola(adaptador, request.user, empresa, paciente)
        form = RecordatorioEspecialidadForm(request.POST if request.method == "POST" else None,
            empresa=empresa, contexto_cola=contexto_cola)
    except Exception:
        return _json(status=503)
    if request.method == "GET":
        blocked = bool(paciente.no_agendar)
        return _respuesta_fragmento(request, empresa, paciente, tipo, form, ok=True,
            contexto_cola=contexto_cola, blocked=blocked, message=mensaje_restriccion(paciente, request.user) if blocked else "")
    try:
        validar_paciente_para_cita(paciente.pk, empresa.pk, usuario=request.user)
    except ValidationError as exc:
        return _respuesta_fragmento(request, empresa, paciente, tipo, form, contexto_cola=contexto_cola,
            blocked=True, message=" ".join(exc.messages), status=403)
    if not form.is_valid():
        return _respuesta_fragmento(request, empresa, paciente, tipo, form, contexto_cola=contexto_cola, status=400)
    cleaned = form.cleaned_data
    if adaptador is not None:
        datos = {
            "tratamiento[]": [cleaned["tratamiento"]], "fecha[]": [cleaned["fecha"].isoformat()],
            "fecha_recomendada[]": [cleaned["fecha_recomendada"].isoformat()],
            "profesional[]": [str(cleaned["profesional"].pk)], "servicio[]": [str(cleaned["servicio"].pk)],
            "nota[]": [cleaned["nota"]],
        }
        # El planificador instalado usa QueryDict.getlist; no se copia su cola ni
        # se sustituye por una cita de calendario si la integración falla.
        from django.http import QueryDict
        datos_filas = QueryDict("", mutable=True)
        for name, values in datos.items():
            datos_filas.setlist(name, values)
        try:
            creados = adaptador.programar_recordatorios_whatsapp(
                usuario=request.user, empresa=empresa, paciente_id=paciente.pk, datos=datos_filas,
            )
        except ValidationError as exc:
            blocked = _es_restriccion(exc)
            return _respuesta_fragmento(request, empresa, paciente, tipo, form, contexto_cola=contexto_cola,
                blocked=blocked, message=" ".join(exc.messages) if blocked else "",
                errors=[] if blocked else exc.messages, status=403 if blocked else 400)
        except PermissionDenied:
            return _json(status=403)
        except Exception:
            return _json(status=503)
        if type(creados) is not int or creados < 0:
            return _json(status=503)
        try:
            contexto_cola = _contexto_cola(adaptador, request.user, empresa, paciente)
            html = _fragment(request, empresa, paciente, tipo,
                RecordatorioEspecialidadForm(empresa=empresa, contexto_cola=contexto_cola), contexto_cola=contexto_cola,
                saved=True, message="Recordatorio de WhatsApp programado." if creados else "Este recordatorio ya estaba programado.")
        except Exception:
            # La programación ya fue confirmada. No inducir un segundo envío
            # por un fallo al volver a consultar la lista del diálogo.
            html = SAVED_FALLBACK_HTML
        return _json(ok=True, html=html, status=201 if creados else 200)
    resultado = programar_recordatorios_tratamiento(
        empresa=empresa, paciente=paciente, usuario=request.user,
        tratamientos=[cleaned["tratamiento"]], fechas=[cleaned["fecha"].isoformat()],
        horas=[cleaned["hora"]], periodos=[cleaned["periodo"]],
        profesionales_ids=[str(cleaned["profesional"].pk) if cleaned["profesional"] else ""],
        notas=[cleaned["nota"]],
    )
    if not resultado.creadas:
        return _respuesta_fragmento(request, empresa, paciente, tipo, form,
            blocked=resultado.restriccion, message=" ".join(resultado.errores) if resultado.restriccion else "",
            errors=[] if resultado.restriccion else resultado.errores, status=403 if resultado.restriccion else 400)
    return _respuesta_fragmento(request, empresa, paciente, tipo, RecordatorioEspecialidadForm(empresa=empresa),
        ok=True, status=201,
        saved=True, message="Recordatorio programado en el calendario.", warnings=resultado.advertencias)
