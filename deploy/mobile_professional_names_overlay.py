"""Two-file APP label overlay: preserve the active professional identities."""
import ast
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _functions, _tree
    from .mobile_product_creation_overlay import checked_commit
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _functions, _tree
    from mobile_product_creation_overlay import checked_commit


BASE_COMMIT = "bdc70b9fe5f1908de72bb146bd1a3917338e6faa"
VIEW_FILE = "crm/views.py"
HELPER_FILE = "crm/mobile_professional_names.py"
RUNTIME_FILES = (VIEW_FILE, HELPER_FILE)
FUNCTION = "agenda_mobile"
POINT = "    form, objeto = _formulario_agenda(request, empresa, empresa_agenda)\n"
HOOK = ("    from .mobile_professional_names import respetar_nombre_profesional_app\n"
        "    respetar_nombre_profesional_app(form, empresa)\n")


def _identity(source):
    return ast.dump(_tree(source), include_attributes=False)


def _outside(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == FUNCTION)]
    return ast.dump(tree, include_attributes=False)


def _insert_hook(block):
    if block.count(POINT) != 1:
        raise OverlayError("El formulario móvil activo no tiene un punto de presentación único.")
    if HOOK in block:
        if (block.count(POINT + HOOK) != 1 or block.count("mobile_professional_names") != 1
                or block.count("respetar_nombre_profesional_app(") != 1):
            raise OverlayError("La etiqueta móvil contiene una actualización parcial o ambigua.")
        return block
    if "mobile_professional_names" in block or "respetar_nombre_profesional_app" in block:
        raise OverlayError("La etiqueta móvil activa tiene un cambio no revisado.")
    return block.replace(POINT, POINT + HOOK, 1)


def patch_views(active, old, new):
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if not all(FUNCTION in mapping for mapping in (previous, desired, current)):
        raise OverlayError("Falta la agenda móvil original.")
    if _outside(old) != _outside(new):
        raise OverlayError("El cambio incluye vistas, formularios o permisos ajenos a la etiqueta móvil.")
    if _identity(_insert_hook(previous[FUNCTION][2])) != _identity(desired[FUNCTION][2]):
        raise OverlayError("La agenda pública cambió fuera de las dos líneas revisadas.")
    block = current[FUNCTION]
    replacement = _insert_hook(block[2])
    rows = active.splitlines(keepends=True)
    rows[block[0]:block[1]] = [replacement]
    result = "".join(rows)
    if _outside(active) != _outside(result):
        raise OverlayError("Se alteró código activo ajeno a la agenda móvil.")
    return result


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root = checked_root(active)
    old = decode(_git_file(Path(repo), BASE_COMMIT, VIEW_FILE))
    new = decode(_git_file(Path(repo), commit, VIEW_FILE))
    current = decode(_checked_path(root, VIEW_FILE, required=True).read_bytes())
    helper = decode(_git_file(Path(repo), commit, HELPER_FILE))
    if not helper:
        raise OverlayError("El componente de etiqueta móvil está vacío.")
    _tree(helper)
    path = _checked_path(root, HELPER_FILE)
    if path.exists() and decode(path.read_bytes()) != helper:
        raise OverlayError("El componente móvil ya existe con contenido diferente; no se reemplazó.")
    return {VIEW_FILE: patch_views(current, old, new).encode("utf-8"), HELPER_FILE: helper.encode("utf-8")}


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente los dos archivos de etiquetas móviles.")
    paths = {name: _checked_path(root, name, required=name == VIEW_FILE) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El contenido de la etiqueta móvil no es válido.")
        _tree(decode(content))
        if name == HELPER_FILE and paths[name].exists() and decode(paths[name].read_bytes()) != decode(content):
            raise OverlayError("No se sobrescribió un componente móvil de contenido diferente.")
    for name, content in files.items():
        path = paths[name]
        info = path.stat() if path.exists() else None
        fd, temporary = tempfile.mkstemp(prefix=".mobile-professional-label-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(info.st_mode) if info else 0o644)
            if info and hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
