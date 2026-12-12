"""Original new-patient invitations, without persisting their bearer URL.

The database keeps only the original token hash/preview. A mutation receipt
stores the generated invitation ID, never its raw token or URL. Only the first
response can return the transient URL; an explicit retry confirms generation
without issuing another invitation or reconstructing an unrecoverable secret.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import URLValidator
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from clinica.models import InvitacionRegistroPaciente
from clinica.views import _crear_invitacion_registro_paciente
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import pacientes_solo_tarjetas, rol_clinico_granular
from core.read_only_permissions import rol_solo_lectura

from . import mutations, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError


TITLE = "Enlace para paciente nuevo"
HELP = ("Generá un enlace seguro válido durante siete días. El expediente se crea cuando el paciente completa "
        "el formulario original. La dirección sólo se muestra en este momento; no se guarda en la app ni se envía automáticamente.")


def permissions(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    allowed = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
        and user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
        and not getattr(user, "retirado_control", False)
        and company and company.slug in ALLOWED_COMPANIES and company.activa
        and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa)
        and company.tiene_modulo_activo("clinica_medica") and not rol_solo_lectura(user, company, "clinica"))
    if allowed:
        names = (("puede_generar_enlace_paciente_nuevo", "puede_crear_pacientes")
                 if rol_clinico_granular(user, company) else ("puede_pacientes",))
        allowed = any(user.tiene_permiso_erp(name, company) for name in names)
        # The original middleware applies this card-only restriction BEFORE
        # its ordinary clinical mapper. The broad view's OR does not bypass it.
        if allowed and pacientes_solo_tarjetas(user, company):
            allowed = user.tiene_permiso_erp("puede_generar_enlace_paciente_nuevo", company)
    return {"patient_registration_link": bool(allowed)}


def _canonical_origin():
    candidate = getattr(settings, "ACCESS_PUBLIC_BASE_URL", "") or getattr(settings, "PUBLIC_BASE_URL", "")
    if not isinstance(candidate, str) or not candidate or len(candidate) > 2048 or any(character.isspace() or ord(character) < 32 for character in candidate):
        raise APIError("registration_origin_unavailable", "El origen seguro del enlace no está configurado.", 503)
    try:
        parsed = urlsplit(candidate)
        URLValidator(schemes=["https"])(candidate)
        parsed.port  # Validate invalid/out-of-range configured ports as well.
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("Invalid public origin")
    except (ValueError, ValidationError):
        raise APIError("registration_origin_unavailable", "El origen seguro del enlace no está configurado.", 503) from None
    return candidate.rstrip("/")


@dataclass
class _Context:
    company: object
    origin: str


def _context(request):
    if not permissions(request)["patient_registration_link"]:
        raise PermissionDenied("No tiene permiso para generar un enlace de paciente nuevo.")
    return _Context(request.empresa_erp, _canonical_origin())


def _revision(request, context):
    return mutations.fingerprint({"kind": "patient_registration", "company": context.company.pk,
                                  "user": request.user.pk, "origin": context.origin})


def prepare(request):
    context = _context(request)
    revision = _revision(request, context)
    key = mutations.issue(request, "registration_link_create", None, revision)
    schema = write_forms.form_schema(forms.Form(), [], resource_id=None, revision=revision, submission_key=key)
    schema.update({"title": TITLE, "help_text": HELP})
    return schema


@sensitive_variables()
def submit(request, payload):
    # Input and server configuration are validated before any secret is made.
    context = _context(request)
    if not isinstance(payload, dict) or not isinstance(payload.get("fields"), dict) or payload["fields"]:
        raise APIError("invalid_request", "La generación del enlace no admite campos ni direcciones del cliente.")
    generated = {}

    @sensitive_variables()
    def save(fresh, fields):
        if fields:
            raise APIError("invalid_request", "La generación del enlace no admite campos del cliente.")
        with audit_scope(user=request.user, reason="Invitación de paciente nuevo desde aplicación clínica nativa"):
            invitation, raw_token = _crear_invitacion_registro_paciente(fresh.company, request.user)
        path = reverse("clinica_registro_paciente_publico", args=[raw_token])
        if not path.startswith("/") or path.startswith("//") or urlsplit(path).query or urlsplit(path).fragment:
            raise APIError("registration_origin_unavailable", "No se pudo construir el enlace seguro.", 503)
        generated.update({"url": f"{fresh.origin}{path}", "expires_at": invitation.fecha_expiracion.isoformat()})
        return invitation.pk

    result = mutations.execute(request, "registration_link_create", None, payload,
        authorize=lambda: _context(request), revision=lambda fresh: _revision(request, fresh), save=save)
    # execute reauthenticates before both a fresh save and a receipt replay.
    # It binds the receipt to the native company/user; the ID is never accepted
    # as a client lookup, and only this actor's exact invitation is projected.
    invitation = InvitacionRegistroPaciente.objects.filter(pk=result["id"], empresa=request.empresa_erp,
        creada_por=request.user).only("id", "fecha_expiracion").first()
    if invitation is None:
        raise APIError("registration_link_unavailable", "La generación quedó registrada, pero el enlace ya no está disponible. No se generó otro automáticamente.", 409)
    return {"id": invitation.pk, "generated": True, "token_available": bool(generated),
            "url": generated.get("url"), "expires_at": invitation.fecha_expiracion.isoformat()}
