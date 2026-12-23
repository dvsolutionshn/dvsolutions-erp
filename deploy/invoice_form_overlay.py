"""Overlay puro de los dos archivos aprobados del formulario web de factura."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file


BASE_REF = "063ffb194a2a98db4277cef87d7aa2eb105d74c9"
TEMPLATE = "facturacion/templates/facturacion/crear_factura_premium.html"
CSS = "facturacion/static/facturacion/factura_formulario.css"
RUNTIME_FILES = (TEMPLATE, CSS)
# Blobs Git aprobados; solo se normaliza CRLF para aceptar checkouts Windows.
BASE_TEMPLATE_HASH = "0a0654292c27335b041a590e8652849cf68c092851130092a6cddc8fa091be1c"
TARGET_HASHES = {
    TEMPLATE: "75e6b76b11ddff8b267e5239644afd20f6864c6fdeadb9b613098dddd58b775f",
    CSS: "daa32329299779f52953d8e3b344e4f4f2fcef943225037b4ae1579ab8a9ff86",
}


def digest(content):
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def _root(path):
    root = Path(path)
    if root.is_symlink() or not root.is_dir():
        raise OverlayError("La version debe ser un directorio regular existente.")
    return root


def validate_target(files):
    if set(files) != set(RUNTIME_FILES) or any(not isinstance(data, bytes) or not data for data in files.values()):
        raise OverlayError("El formulario requiere exactamente dos archivos revisados.")
    if set(TARGET_HASHES) != set(RUNTIME_FILES):
        raise OverlayError("El manifiesto de archivos aprobados esta incompleto.")
    for name in RUNTIME_FILES:
        if digest(files[name]) != TARGET_HASHES[name]:
            raise OverlayError("El contenido no coincide con el formulario aprobado: " + name)


def build_overlay(active, repo, ref="HEAD"):
    """Lee exclusivamente el payload Git y la release; nunca escribe archivos."""
    active, repo = _root(active), Path(repo)
    desired = {name: _git_file(repo, ref, name) for name in RUNTIME_FILES}
    validate_target(desired)
    paths = {name: _checked_path(active, name, required=name == TEMPLATE) for name in RUNTIME_FILES}
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido del formulario de factura.")
    if digest(paths[TEMPLATE].read_bytes()) not in {BASE_TEMPLATE_HASH, TARGET_HASHES[TEMPLATE]}:
        raise OverlayError("La plantilla activa contiene cambios no revisados.")
    if paths[CSS].exists() and digest(paths[CSS].read_bytes()) != TARGET_HASHES[CSS]:
        raise OverlayError("El CSS activo contiene cambios no revisados.")
    return desired


def apply_overlay(destination, files, repo, ref="HEAD"):
    """Escribe solo en una copia inactiva y vuelve a comprobar sus dos rutas."""
    destination = _root(destination)
    validate_target(files)
    if build_overlay(destination, repo, ref) != files:
        raise OverlayError("La copia cambio despues de preparar el formulario de factura.")
    # Toda la validacion sucede antes de la primera escritura. CSS precede a la
    # plantilla que lo referencia; la activacion pertenece al orquestador.
    for name in (CSS, TEMPLATE):
        path = _checked_path(destination, name, required=name == TEMPLATE)
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".invoice-form-", dir=path.parent)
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
