"""Pinned single-template APP day-tap fix; never replace backend or web files."""
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .app_startup_overlay import digest, decode, checked_root
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from app_startup_overlay import digest, decode, checked_root

BASE_COMMIT = "1683648e6fb7c34ad99bfad9fad8351b1f32cc7d"
FIX_COMMIT = "50d385e3884e74ed9baaf16511eea0c5a965af6c"
FILES = ("crm/templates/crm/mobile_calendar_gestures.html",)
RUNTIME_FILES = FILES
TARGET_HASHES = {
    "crm/templates/crm/mobile_calendar_gestures.html": "0ae690ece0d11f3e37db1a4935ecc2108aae70513e60231b950d32e680b363a0",
}


def validate(files):
    if set(files) != set(RUNTIME_FILES) or any(not isinstance(content, bytes) or not content for content in files.values()):
        raise OverlayError("La correccion de agenda requiere exactamente un template revisado.")
    if set(TARGET_HASHES) != set(RUNTIME_FILES):
        raise OverlayError("Falta el manifiesto revisado del toque de dias.")
    for name, content in files.items():
        decode(content)
        if digest(content) != TARGET_HASHES[name]:
            raise OverlayError("Un template no coincide con la correccion revisada: " + name)


def build_overlay(active, repo):
    active = checked_root(active)
    desired = {name: _git_file(Path(repo), FIX_COMMIT, name) for name in RUNTIME_FILES}
    validate(desired)
    for name in RUNTIME_FILES:
        path = _checked_path(active, name, required=name in FILES)
        if path.exists():
            allowed = {digest(desired[name])}
            if name in FILES:
                allowed.add(digest(_git_file(Path(repo), BASE_COMMIT, name)))
            if digest(path.read_bytes()) not in allowed:
                raise OverlayError("Un template activo contiene cambios no revisados: " + name)
    return desired


def apply_overlay(destination, files, repo):
    validate(files)
    destination = checked_root(destination)
    if build_overlay(destination, repo) != files:
        raise OverlayError("La copia cambio durante la preparacion del toque de dias.")
    paths = {name: _checked_path(destination, name, required=name in FILES) for name in RUNTIME_FILES}
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido de templates.")
    for name in RUNTIME_FILES:
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".app-day-tap-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(files[name])
                stream.flush()
                os.fsync(stream.fileno())
                if info is not None and hasattr(os, "fchown"):
                    os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            os.chmod(temporary, stat.S_IMODE(info.st_mode) if info else 0o644)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
