"""Native presentation of existing Django forms; validation stays in Django."""

from datetime import date, datetime, time

from django import forms
from django.http import QueryDict
from django.utils import timezone
from django.utils.html import strip_tags

from .errors import APIError


class FormErrors(APIError):
    def __init__(self, form):
        super().__init__("validation_error", "Revisá los datos marcados. No se guardó ningún cambio.", 422)
        self.field_errors = {
            name: [strip_tags(str(error))[:600] for error in errors][:8]
            for name, errors in form.errors.items() if name != "__all__"
        }
        self.non_field_errors = [strip_tags(str(error))[:600] for error in form.non_field_errors()][:8]


def validation_error(form):
    raise FormErrors(form)


def _readonly(field):
    return bool(field.disabled or field.widget.attrs.get("readonly"))


def _editable(field):
    return not (field.widget.is_hidden or isinstance(field, forms.FileField) or _readonly(field))


def _legacy_too_long(field, value):
    return isinstance(field, forms.CharField) and isinstance(value, str) and len(value) > min(getattr(field, "max_length", None) or 16000, 16000)


def _scalar(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = timezone.localtime(value) if timezone.is_aware(value) else value
        return value.replace(tzinfo=None).isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def read_values(form, fields, *, allowed_names=None):
    """Strictly accept visible fields; omitted values retain form/model defaults.

    This is transport normalization only, NOT an alternate form.clean/save.
    Boolean false is explicit; absent file inputs never clear existing files.
    """
    if not isinstance(fields, dict) or len(fields) > 150:
        raise APIError("invalid_request", "Revisá los campos del formulario.")
    for name, value in fields.items():
        field = form.fields.get(name)
        if field is None or not _editable(field) or _legacy_too_long(field, form[name].value()) or (allowed_names is not None and name not in allowed_names):
            raise APIError("invalid_request", "El formulario contiene un campo no editable.")
        if isinstance(field, forms.MultipleChoiceField):
            if not isinstance(value, list) or len(value) > 80 or any(not isinstance(item, str) or len(item) > 500 for item in value):
                raise APIError("invalid_request", "Revisá las opciones seleccionadas.")
        elif isinstance(field, forms.BooleanField):
            if not isinstance(value, bool):
                raise APIError("invalid_request", "Revisá las marcas del formulario.")
        elif not isinstance(value, str) or len(value) > 16000 or "\x00" in value:
            raise APIError("invalid_request", "Revisá los valores del formulario.")
    data = QueryDict("", mutable=True)
    for name, field in form.fields.items():
        if isinstance(field, forms.FileField):
            continue
        value = fields.get(name, form[name].value())
        if isinstance(field, forms.MultipleChoiceField):
            data.setlist(name, [_scalar(item) for item in (value or [])])
        else:
            data[name] = _scalar(value)
    return data


def _kind(field):
    if isinstance(field, forms.ModelChoiceField):
        return "relation"
    if isinstance(field, forms.MultipleChoiceField):
        return "multichoice"
    if isinstance(field, forms.BooleanField):
        return "boolean"
    if isinstance(field, forms.DateTimeField):
        return "datetime"
    if isinstance(field, forms.DateField):
        return "date"
    if isinstance(field, forms.TimeField):
        return "time"
    if isinstance(field, forms.ChoiceField):
        return "choice"
    if isinstance(field, forms.EmailField):
        return "email"
    if isinstance(field, forms.IntegerField):
        return "integer"
    if isinstance(field, forms.DecimalField):
        return "decimal"
    if isinstance(field.widget, forms.Textarea):
        return "textarea"
    if getattr(field.widget, "input_type", None) == "tel" or field.widget.attrs.get("inputmode") == "tel":
        return "phone"
    return "text"


def _choices(choices):
    result = []
    for value, label in choices:
        if isinstance(label, (list, tuple)):
            result.extend(_choices(label))
        else:
            result.append({"value": _scalar(value), "label": strip_tags(str(label))})
        if len(result) > 500:
            raise APIError("form_unavailable", "Este catálogo requiere una búsqueda específica.", 503)
    return result


def form_schema(form, sections, *, resource_id, revision, submission_key, exact_decimal_types=False):
    rendered = []
    seen = set()
    for title, names in sections:
        items = []
        for name in names:
            if name in seen or name not in form.fields:
                continue
            seen.add(name)
            field = form.fields[name]
            if field.widget.is_hidden or isinstance(field, forms.FileField):
                continue
            # DecimalField subclasses IntegerField in Django. New inventory
            # forms opt into the precise keyboard/type without changing any
            # already-trained clinical form or its existing wire contract.
            kind = "decimal" if exact_decimal_types and isinstance(field, forms.DecimalField) else _kind(field)
            value = form[name].value()
            oversized = _legacy_too_long(field, value)
            item = {"name": name, "label": strip_tags(str(field.label or name)),
                    "type": kind, "required": field.required, "read_only": _readonly(field) or oversized}
            if kind == "relation":
                instance = field.queryset.filter(pk=getattr(value, "pk", value)).first() if value else None
                item["value"] = {"id": instance.pk, "label": strip_tags(str(field.label_from_instance(instance)))} if instance else None
                item["lookup"] = {"field": name}
            elif kind == "boolean":
                item["value"] = bool(value) and value not in {"false", "False", "0"}
            elif kind == "multichoice":
                item["value"] = [_scalar(option) for option in (value or [])]
                item["choices"] = _choices(field.choices)
            else:
                item["value"] = _scalar(value)
                if kind == "choice":
                    item["choices"] = _choices(field.choices)
            if field.help_text:
                item["help_text"] = strip_tags(str(field.help_text))[:1000]
            if oversized:
                item["help_text"] = "Contenido extenso existente: se conserva sin cambios. Su edición no está disponible en esta pantalla."
            if getattr(field, "max_length", None):
                item["max_length"] = field.max_length
            items.append(item)
        if items:
            rendered.append({"title": strip_tags(str(title)), "fields": items})
    return {"schema_version": 1, "resource_id": resource_id, "revision": revision,
            "submission_key": submission_key, "sections": rendered}
