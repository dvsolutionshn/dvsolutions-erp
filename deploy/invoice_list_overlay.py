"""Overlay puro de los dos archivos aprobados de la lista web de facturas."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file


BASE_REF = "126381548386e4f6ae6de1f875653d308495904b"
TEMPLATE = "facturacion/templates/facturacion/facturas_premium.html"
CSS = "facturacion/static/facturacion/facturas_lista.css"
RUNTIME_FILES = (TEMPLATE, CSS)
# Blobs Git aprobados; solo se normaliza CRLF para aceptar checkouts Windows.
BASE_TEMPLATE_HASH = "c8203d316cd93b302ec0bc4b3aac74e086249a007257963de90bbd6e49bf9f29"
TARGET_HASHES = {
    TEMPLATE: "21a97ab17c9cef01dac4ee091d874d50d0b4b8e21f976a70ae4974754071922d",
    CSS: "2b479d08a677ebf66b09ef23d8a642b2aabbdca881e79a8789a50544b458bf5e",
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
        raise OverlayError("La lista requiere exactamente dos archivos revisados.")
    if set(TARGET_HASHES) != set(RUNTIME_FILES):
        raise OverlayError("El manifiesto de archivos aprobados esta incompleto.")
    for name in RUNTIME_FILES:
        if digest(files[name]) != TARGET_HASHES[name]:
            raise OverlayError("El contenido no coincide con la lista aprobada: " + name)


def build_overlay(active, repo, ref="HEAD"):
    """Lee exclusivamente el payload Git y la release; nunca escribe archivos."""
    active, repo = _root(active), Path(repo)
    desired = {name: _git_file(repo, ref, name) for name in RUNTIME_FILES}
    validate_target(desired)
    paths = {name: _checked_path(active, name, required=name == TEMPLATE) for name in RUNTIME_FILES}
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido de la lista de facturas.")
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
        raise OverlayError("La copia cambio despues de preparar la lista de facturas.")
    # Toda la validacion sucede antes de la primera escritura. CSS precede a la
    # plantilla que lo referencia; la activacion pertenece al orquestador.
    for name in (CSS, TEMPLATE):
        path = _checked_path(destination, name, required=name == TEMPLATE)
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".invoice-list-", dir=path.parent)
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
