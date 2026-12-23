"""Reuse role reads only for the authenticated actor's current safe request."""

from django.db import DEFAULT_DB_ALIAS
from django.utils.functional import SimpleLazyObject

from .audit_context import get_audit_context


def role_snapshot_cache(usuario, empresa_id):
    """Return a request-owned cache/key, or None when reads must stay fresh."""
    context = get_audit_context()
    request = context.get("request")
    request_id = context.get("request_id")
    lifecycle = context.get("request_lifecycle")
    if (
        request is None or request_id is None
        or not lifecycle or not lifecycle.get("active")
        or request.method not in {"GET", "HEAD"}
        or not usuario.pk or not usuario.is_authenticated
    ):
        return None
    actor = getattr(request, "user", None)
    if actor is not usuario and not (
        isinstance(actor, SimpleLazyObject) and actor._wrapped is usuario
    ):
        return None
    # The invocation token also invalidates a reused HttpRequest object. Pin the
    # actor by identity so replacing request.user cannot reuse another instance.
    snapshot = getattr(request, "_erp_permission_snapshot", None)
    if snapshot is None or snapshot[0] != request_id or snapshot[1] is not usuario:
        snapshot = (request_id, usuario, {})
        request._erp_permission_snapshot = snapshot
    key = (usuario._state.db or DEFAULT_DB_ALIAS, usuario.pk, empresa_id)
    return snapshot[2], key
