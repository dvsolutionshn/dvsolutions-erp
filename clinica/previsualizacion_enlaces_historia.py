"""Conteo de destinatarios de enlaces de historia general, sin emitir enlaces."""

import re
from collections import Counter

from django.db.models import F, Q
from django.utils import timezone

from core.phone_prefixes import apply_phone_prefix, normalize_phone_prefix
from crm.models import ConfiguracionCRM

from .historia_completitud import pacientes_con_historia_general_completa
from .models import Paciente, PreconsultaClinica


def _normalizar_contacto(numero, prefijo):
    numero = (numero or "").strip()
    if not re.fullmatch(r"\+?[0-9() .\-]+", numero):
        return ""
    digitos = re.sub(r"[^0-9]", "", numero)
    if numero.startswith("+"):
        internacional = digitos
    elif digitos.startswith("00"):
        internacional = digitos[2:]
    elif normalize_phone_prefix(prefijo) == "504" and len(digitos) == 8:
        internacional = "504" + digitos
    elif normalize_phone_prefix(prefijo) == "504":
        internacional = digitos if len(digitos) >= 11 else ""
    else:
        internacional = apply_phone_prefix(numero, prefijo)
    if internacional.startswith("504"):
        return internacional if re.fullmatch(r"504[2389][0-9]{7}", internacional) else ""
    return internacional if re.fullmatch(r"[1-9][0-9]{7,14}", internacional) else ""


def previsualizar_enlaces_historia_lote(empresa):
    """Devuelve únicamente totales de pacientes activos de la empresa."""
    activos = Paciente.objects.filter(empresa=empresa, activo=True)
    completos = pacientes_con_historia_general_completa(empresa, activos.values("pk"))
    con_enlace = set(
        PreconsultaClinica.objects.filter(
            empresa=empresa, paciente__in=activos, tipo="general",
            estado="pendiente", fecha_expiracion__gt=timezone.now(),
        ).filter(
            Q(cita__isnull=True) | Q(cita__empresa_id=F("empresa_id"), cita__paciente_id=F("paciente_id")),
        ).values_list("paciente_id", flat=True)
    )

    contactos = {}
    usos = Counter()
    for paciente_id, whatsapp, telefono, prefijo in activos.values_list("pk", "whatsapp", "telefono", "prefijo_telefono").iterator():
        contactos_paciente = dict.fromkeys(
            _normalizar_contacto(numero, prefijo) for numero in (whatsapp, telefono)
        )
        contactos_paciente.pop("", None)
        usos.update(contactos_paciente.keys())
        if paciente_id not in completos:
            contactos[paciente_id] = next(iter(contactos_paciente), "")

    resumen = dict.fromkeys(("elegibles", "sin_numero_valido", "numero_compartido", "enlace_vigente"), 0)
    for paciente_id, numero in contactos.items():
        if not numero:
            resumen["sin_numero_valido"] += 1
        elif usos[numero] > 1:
            resumen["numero_compartido"] += 1
        elif paciente_id in con_enlace:
            resumen["enlace_vigente"] += 1
        else:
            resumen["elegibles"] += 1
    return {"pendientes": len(contactos), **resumen}


def whatsapp_configurado_para_enlaces(empresa):
    config = ConfiguracionCRM.objects.filter(empresa=empresa, whatsapp_activo=True).values_list(
        "whatsapp_phone_number_id", "whatsapp_token", "whatsapp_plantilla_preconsulta",
    ).first()
    return bool(config and all((valor or "").strip() for valor in config))
