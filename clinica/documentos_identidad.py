"""Validación común del documento del paciente en los flujos de ingreso."""

import re

from django.core.exceptions import ValidationError


TIPOS_NUMERICOS = frozenset({"cc", "dni", "rtn"})
MAX_DOCUMENTO = 20  # El cliente comercial vinculado admite la misma longitud.


def validar_documento(valor, tipo, *, valor_anterior=None, tipo_anterior=None):
    valor = (valor or "").strip()
    anterior = (valor_anterior or "").strip()
    if anterior and valor == anterior and tipo == tipo_anterior:
        # Una importación antigua no impide editar los otros datos del paciente.
        return valor
    if not valor:
        return valor
    if len(valor) > MAX_DOCUMENTO:
        raise ValidationError("El número de documento no puede superar 20 caracteres.")
    if tipo in TIPOS_NUMERICOS:
        if not valor.isascii() or not valor.isdecimal():
            raise ValidationError("Este tipo de documento solo admite números. Para un pasaporte o carné de residente, seleccione el tipo correspondiente.")
    elif not re.fullmatch(r"[A-Za-z0-9 ._/-]+", valor) or not any(c.isalnum() for c in valor):
        raise ValidationError("Ingrese un número de documento válido, con letras, números o separadores habituales.")
    return valor


def tipo_documento_formulario(form):
    return (
        getattr(form, "cleaned_data", {}).get("tipo_id")
        or (form.data.get(form.add_prefix("tipo_id")) if form.is_bound else None)
        or (form.initial.get("tipo_id") if not form.is_bound else None)
        or form._documento_tipo_anterior
        or "cc"
    )


def configurar_documento_formulario(form):
    paciente = getattr(form, "paciente", None) or getattr(form, "instance", None)
    form._documento_valor_anterior = getattr(paciente, "identidad", None)
    form._documento_tipo_anterior = getattr(paciente, "tipo_id", None) or "cc"
    if "tipo_id" not in form.initial and getattr(paciente, "tipo_id", None):
        form.initial["tipo_id"] = paciente.tipo_id
    campo_tipo = form.fields["tipo_id"]
    campo_tipo.required = False  # Peticiones/borradores anteriores no enviaban este control.
    campo_tipo.widget.attrs["data-document-type"] = "true"
    campo_numero = form.fields["identidad"]
    campo_numero.label = "Número de documento"
    attrs = campo_numero.widget.attrs
    attrs.update({"data-document-number": "true", "autocomplete": "off"})
    numero_anterior = str(form._documento_valor_anterior or "")
    legado = bool(numero_anterior and (
        len(numero_anterior) > MAX_DOCUMENTO
        or (form._documento_tipo_anterior in TIPOS_NUMERICOS and not numero_anterior.isascii())
        or (form._documento_tipo_anterior in TIPOS_NUMERICOS and not numero_anterior.isdecimal())
    ))
    if legado:
        attrs["data-document-original-value"] = numero_anterior
        attrs["data-document-original-type"] = form._documento_tipo_anterior
    attrs["maxlength"] = max(MAX_DOCUMENTO, len(numero_anterior)) if legado else MAX_DOCUMENTO
    tipo = tipo_documento_formulario(form)
    if tipo in TIPOS_NUMERICOS and not (legado and tipo == form._documento_tipo_anterior):
        attrs.update({"inputmode": "numeric", "pattern": "[0-9]*", "placeholder": "Solo números, sin guiones"})
    else:
        attrs.pop("pattern", None)
        attrs.update({"inputmode": "text", "placeholder": "Letras y números del documento"})


def validar_documento_formulario(form, valor):
    return validar_documento(
        valor, tipo_documento_formulario(form),
        valor_anterior=form._documento_valor_anterior,
        tipo_anterior=form._documento_tipo_anterior,
    )
