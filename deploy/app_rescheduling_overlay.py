"""Pinned APP rescheduling fix over the actual active code, never whole views."""
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .app_startup_overlay import digest, decode, checked_root
    from .virtual_appointments_overlay import blocks, block_digest
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from app_startup_overlay import digest, decode, checked_root
    from virtual_appointments_overlay import blocks, block_digest

BASE_COMMIT = "7901270c6904c012e532fb0317f7de5ca9ccf7fc"
FIX_COMMIT = "817235436009a202c4793abf663f66ba89837ad9"
FUNCTION = "reagendar_cita_whatsapp"
VIEWS = "crm/views.py"
TEMPLATE = "crm/templates/crm/agenda_mobile.html"
NEW_FILES = (
    "crm/mobile_rescheduling.py",
    "crm/templatetags/__init__.py",
    "crm/templatetags/mobile_agenda.py",
    "crm/templates/crm/mobile_rescheduling.html",
)
RUNTIME_FILES = (VIEWS, TEMPLATE, *NEW_FILES)
TARGET_HASHES = {
    "crm/views.py": "8929d87d28b4b130a3f41a213b14a0720d466409ccc2299bc56f560cc049ffac",
    "crm/templates/crm/agenda_mobile.html": "70612493af172bcd9ac2bddb6a985699197075dc64768be3c42f37059ffa7880",
    "crm/mobile_rescheduling.py": "dea1a2d7778ee805cc7dfa107e5f8b215dbdad6c7fd67e16c46f219a9fc40f50",
    "crm/templatetags/__init__.py": "22f904f9550e351c21c388afc0151f60c5c8cba969bd5bc0e3ed3841f022f9c5",
    "crm/templatetags/mobile_agenda.py": "e57c8db4ed98e9c193395d24510c4b2a350a719b53cd3752e23d2ef9d86107fb",
    "crm/templates/crm/mobile_rescheduling.html": "8116f9e41f28edfaffd6c56101bfffc5dca8c03f4097932a86f8351292b46c3f",
}


def function_hash(content):
    return block_digest(blocks(decode(content), (FUNCTION,))[FUNCTION][2])


def validate(files):
    if set(files) != set(RUNTIME_FILES) or any(not isinstance(data, bytes) or not data for data in files.values()):
        raise OverlayError("El reagendado requiere exactamente seis archivos revisados.")
    if set(TARGET_HASHES) != set(RUNTIME_FILES):
        raise OverlayError("Falta el manifiesto revisado de reagendado.")
    for name, content in files.items():
        decode(content)
        actual = function_hash(content) if name == VIEWS else digest(content)
        if actual != TARGET_HASHES[name]:
            raise OverlayError("Un archivo no coincide con el reagendado revisado: " + name)
        if name.endswith(".py"):
            try:
                compile(decode(content).lstrip("\ufeff"), name, "exec")
            except (SyntaxError, ValueError):
                raise OverlayError("Un modulo de reagendado no es Python valido.") from None


def build_overlay(active, repo):
    active = checked_root(active)
    desired = {name: _git_file(Path(repo), FIX_COMMIT, name) for name in RUNTIME_FILES}
    validate(desired)
    baseline = {name: _git_file(Path(repo), BASE_COMMIT, name) for name in (VIEWS, TEMPLATE)}
    paths = {name: _checked_path(active, name, required=name in (VIEWS, TEMPLATE)) for name in RUNTIME_FILES}
    for name in (TEMPLATE, *NEW_FILES):
        if paths[name].exists():
            allowed = {digest(desired[name])}
            if name in baseline:
                allowed.add(digest(baseline[name]))
            if digest(paths[name].read_bytes()) not in allowed:
                raise OverlayError("Un archivo activo contiene cambios no revisados: " + name)
    current = paths[VIEWS].read_bytes()
    if function_hash(current) not in {function_hash(baseline[VIEWS]), function_hash(desired[VIEWS])}:
        raise OverlayError("El reagendado activo contiene cambios no revisados.")
    source = decode(current)
    first, last, _ = blocks(source, (FUNCTION,))[FUNCTION]
    lines = source.splitlines(keepends=True)
    lines[first:last] = [blocks(decode(desired[VIEWS]), (FUNCTION,))[FUNCTION][2].rstrip("\n") + "\n"]
    desired[VIEWS] = "".join(lines).encode()
    validate(desired)
    return desired


def apply_overlay(destination, files, repo):
    validate(files)
    destination = checked_root(destination)
    if build_overlay(destination, repo) != files:
        raise OverlayError("La copia cambio durante la preparacion de reagendado.")
    paths = {name: _checked_path(destination, name, required=name in (VIEWS, TEMPLATE)) for name in RUNTIME_FILES}
    tag_directory = destination / "crm/templatetags"
    if tag_directory.is_symlink() or tag_directory.exists() and not tag_directory.is_dir():
        raise OverlayError("El directorio de tags no es seguro.")
    tag_directory.mkdir(mode=0o755, exist_ok=True)
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido de reagendado.")
    for name in (*NEW_FILES, TEMPLATE, VIEWS):
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".app-rescheduling-", dir=path.parent)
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
