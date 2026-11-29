"""Pinned template-only APP calendar fix; never replace backend or web files."""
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

BASE_COMMIT = "751de9ea04c81bae8d07e3925b95d3a4589ccc0a"
FIX_COMMIT = "72e32320b77140eaf2143b749cac1abd14e6af62"
FILES = (
    "crm/templates/crm/agenda_mobile.html",
    "crm/templates/crm/mobile_agenda_navigation.html",
)
NEW_FILES = (
    "crm/templates/crm/mobile_calendar_gestures.html",
    "crm/templates/crm/mobile_calendar_media.html",
)
RUNTIME_FILES = (*FILES, *NEW_FILES)
TARGET_HASHES = {
    "crm/templates/crm/agenda_mobile.html": "fa193e38d56a213f2406fff74379810121ae06e907c7d1040ec9ed5f776b442b",
    "crm/templates/crm/mobile_agenda_navigation.html": "553d47a984bb77decca87e376e1f17a5a369a39024684890edc76a6119edea10",
    "crm/templates/crm/mobile_calendar_gestures.html": "aa5390d24ddedeac2c87245eea47feae25147adda8c3cee6a4580a3151450274",
    "crm/templates/crm/mobile_calendar_media.html": "34e5ef9071605617507ae79821c2b6bf7b3b75a2d882a34fd2b999b49e122d8c",
}


def validate(files):
    if set(files) != set(RUNTIME_FILES) or any(not isinstance(content, bytes) or not content for content in files.values()):
        raise OverlayError("La correccion de agenda requiere exactamente cuatro templates revisados.")
    if set(TARGET_HASHES) != set(RUNTIME_FILES):
        raise OverlayError("Falta el manifiesto revisado de agenda.")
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
        raise OverlayError("La copia cambio durante la preparacion de agenda.")
    paths = {name: _checked_path(destination, name, required=name in FILES) for name in RUNTIME_FILES}
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido de templates.")
    for name in (*NEW_FILES, FILES[1], FILES[0]):
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".app-calendar-", dir=path.parent)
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
