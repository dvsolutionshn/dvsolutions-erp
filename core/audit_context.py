from contextlib import contextmanager
from contextvars import ContextVar
import uuid


_audit_context = ContextVar("dvsolutions_audit_context", default=None)


def set_audit_request(request):
    return _audit_context.set({
        "request": request,
        "request_id": uuid.uuid4(),
        "request_lifecycle": {"active": True},
        "reason": "",
        "user": None,
    })


def reset_audit_request(token):
    # Copied async/background contexts retain the same marker, so they cannot
    # keep using a finished HTTP request's permission snapshot after reset.
    lifecycle = get_audit_context().get("request_lifecycle")
    if lifecycle is not None:
        lifecycle["active"] = False
    _audit_context.reset(token)


def get_audit_context():
    return _audit_context.get() or {}


@contextmanager
def audit_scope(*, user=None, reason="", request_id=None):
    contexto_anterior = get_audit_context()
    token = _audit_context.set({
        "request": contexto_anterior.get("request"),
        "request_id": request_id or contexto_anterior.get("request_id") or uuid.uuid4(),
        "request_lifecycle": contexto_anterior.get("request_lifecycle"),
        "reason": (reason or "").strip(),
        "user": user or contexto_anterior.get("user"),
    })
    try:
        yield
    finally:
        _audit_context.reset(token)
