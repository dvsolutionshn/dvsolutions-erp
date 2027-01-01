"""Seven-file Evolution batch overlay over the actual protected APP runtime."""
import ast
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _functions, _tree
    from .mobile_product_creation_overlay import checked_commit
    from .mobile_appointment_preserve_overlay import _operations, _apply_operations
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _functions, _tree
    from mobile_product_creation_overlay import checked_commit
    from mobile_appointment_preserve_overlay import _operations, _apply_operations


BASE_COMMIT = "66b2da82bb8c6557b45ff2960074380c2562d40e"
PREVIOUS_STATIC_COMMIT = "bd5a6641859a69e81e1c6c2fea8e3eef2534a1c7"
HELPER = "clinica/mobile_annex_uploads.py"
MODULE = "clinica/mobile_annexes.py"
URLS = "clinica/urls.py"
VIEWS = "clinica/views.py"
SCRIPT = "clinica/static/clinica/mobile_annexes.js"
FORM = "clinica/templates/clinica/mobile_annex_form.html"
BASE = "clinica/templates/clinica/mobile_annex_base.html"
RUNTIME_FILES = (HELPER, MODULE, URLS, VIEWS, SCRIPT, FORM, BASE)
STATIC_FILES = {SCRIPT: "mobile_annexes.js"}
REPLACE_FILES = {HELPER, SCRIPT, FORM}
BASE_DIGESTS = {
    HELPER: "b6344380a6f7d64fc70b689679de6f13a2b6cb0303e01fec9abe56561f8ae033",
    SCRIPT: "433dca6f73fe8092bef2217376d35abd4a88657c1fce4c1b6f598be51f5487f3",
    FORM: "5ea9df7f8ab7640e9fd2dba25c238f56105613ea99a4b6f78c44f5192ac74fdf",
}
ALIAS = "clinica_registrar_foto_evolucion_app"
ALIAS_ROUTE = "pacientes/<int:paciente_id>/evolucion/registrar/app/"


def static_prefix(commit):
    return "clinica/mobile-uploads/" + checked_commit(commit) + "/"


def _outside_function(source, function):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name != function]
    return ast.dump(tree, include_attributes=False)


def patch_function(active, old, new, function):
    if _outside_function(old, function) != _outside_function(new, function):
        raise OverlayError("El cambio incluye código ajeno a la función móvil revisada.")
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if any(function not in mapping for mapping in (previous, desired, current)):
        raise OverlayError("Falta una función original de anexos.")
    operations = _operations(previous[function][2], desired[function][2])
    if _apply_operations(previous[function][2], operations) != desired[function][2]:
        raise OverlayError("La transformación pública no coincide con el cambio revisado.")
    start, end, block = current[function]
    replacement = _apply_operations(block, operations)
    if _apply_operations(replacement, operations) != replacement:
        raise OverlayError("La adaptación móvil no es idempotente.")
    rows = active.splitlines(keepends=True)
    rows[start:end] = [replacement]
    result = "".join(rows)
    if _outside_function(active, function) != _outside_function(result, function):
        raise OverlayError("Se alteró código privado fuera de la función de anexos.")
    _tree(result)
    return result


def _urlpatterns(tree):
    nodes = [node for node in tree.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == "urlpatterns" for target in node.targets)]
    if len(nodes) != 1 or not isinstance(nodes[0].value, ast.List):
        raise OverlayError("Las rutas no contienen una única lista urlpatterns revisable.")
    return nodes[0]


def _has_import(tree):
    imports = [alias for node in tree.body if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None
               for alias in node.names if alias.name == "mobile_annex_uploads"]
    if len(imports) != 1 or imports[0].asname is not None:
        raise OverlayError("La importación original de anexos no es única.")


def _alias_node(tree):
    matches = []
    for node in _urlpatterns(tree).value.elts:
        if not isinstance(node, ast.Call):
            continue
        names = [item.value.value for item in node.keywords if item.arg == "name" and isinstance(item.value, ast.Constant)]
        route = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        if ALIAS not in names and route != ALIAS_ROUTE:
            continue
        endpoint = node.args[1] if len(node.args) >= 2 else None
        defaults = node.args[2] if len(node.args) == 3 else next((item.value for item in node.keywords if item.arg == "kwargs"), None)
        try:
            values = ast.literal_eval(defaults)
        except (TypeError, ValueError):
            values = None
        if (names != [ALIAS] or route != ALIAS_ROUTE or not isinstance(node.func, ast.Name) or node.func.id != "path"
                or not isinstance(endpoint, ast.Attribute) or endpoint.attr != "subir_anexo_app"
                or not isinstance(endpoint.value, ast.Name) or endpoint.value.id != "mobile_annex_uploads"
                or values != {"clase": "evolucion"}):
            raise OverlayError("El alias de evolución no coincide con la ruta y el wrapper revisados.")
        matches.append(node)
    if len(matches) > 1:
        raise OverlayError("El alias de evolución está duplicado.")
    return matches[0] if matches else None


def _without_alias(source):
    tree = _tree(source)
    node = _alias_node(tree)
    if node is not None:
        routes = _urlpatterns(tree).value
        routes.elts = [item for item in routes.elts if item is not node]
    return ast.dump(tree, include_attributes=False)


def patch_urls(active, old, new):
    previous, desired, current = _tree(old), _tree(new), _tree(active)
    for tree in (previous, desired, current):
        _has_import(tree)
    alias = _alias_node(desired)
    if _alias_node(previous) is not None or alias is None or _without_alias(old) != _without_alias(new):
        raise OverlayError("El cambio no agrega únicamente el alias móvil de evolución.")
    existing = _alias_node(current)
    if existing is not None:
        if ast.dump(existing, include_attributes=False) != ast.dump(alias, include_attributes=False):
            raise OverlayError("El alias activo de evolución cambió.")
        return active
    assignment = _urlpatterns(current)
    rows = active.splitlines(keepends=True)
    closing = assignment.end_lineno - 1
    if rows[closing].strip() != "]":
        raise OverlayError("La lista privada de rutas no tiene un cierre independiente.")
    rows[closing:closing] = ["    " + ast.get_source_segment(new, alias) + ",\n"]
    result = "".join(rows)
    if _without_alias(active) != _without_alias(result):
        raise OverlayError("Se alteraron otras rutas privadas.")
    _tree(result)
    return result


def version_reference(source, commit):
    name = "mobile_annexes.js"
    target = "'" + static_prefix(commit) + name + "'"
    candidates = ["'clinica/" + name + "'", "'" + static_prefix(PREVIOUS_STATIC_COMMIT) + name + "'"]
    if source.count(target) == 1 and not any(item in source for item in candidates):
        return source
    found = [item for item in candidates if source.count(item) == 1]
    if len(found) != 1 or target in source:
        raise OverlayError("La referencia estática de anexos cambió o no es única.")
    return source.replace(found[0], target, 1)


def _without_static_reference(source):
    matches = list(re.finditer("'clinica/(?:mobile-uploads/[0-9a-f]{40}/)?mobile_annexes\\.js'", source))
    if len(matches) != 1:
        raise OverlayError("La referencia estática de anexos no es revisable.")
    match = matches[0]
    return source[:match.start()] + "'clinica/mobile_annexes.js'" + source[match.end():]


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, result = checked_root(active), {}
    for name in RUNTIME_FILES:
        current = decode(_checked_path(root, name, required=True).read_bytes())
        desired = decode(_git_file(Path(repo), commit, name))
        old = decode(_git_file(Path(repo), BASE_COMMIT, name))
        if not desired:
            raise OverlayError("Un recurso móvil de anexos está vacío.")
        if name == MODULE:
            reviewed = patch_function(current, old, desired, "url_anexo_app")
        elif name == VIEWS:
            reviewed = patch_function(current, old, desired, "registrar_foto_evolucion")
        elif name == URLS:
            reviewed = patch_urls(current, old, desired)
        elif name == BASE:
            if old != desired:
                raise OverlayError("La base de anexos sólo puede cambiar su URL estática al publicar.")
            reviewed = version_reference(current, commit)
        else:
            if current not in (old, desired):
                raise OverlayError("Un recurso de anexos contiene cambios ajenos; se preservó.")
            reviewed = desired
        if name.endswith(".py"):
            _tree(reviewed)
        result[name] = reviewed.encode("utf-8")
    return result


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente siete archivos de anexos.")
    paths = {name: _checked_path(root, name, required=True) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("Un recurso de anexos no contiene bytes válidos.")
        current, desired = decode(paths[name].read_bytes()), decode(content)
        if name.endswith(".py"):
            _tree(desired)
        if name in REPLACE_FILES and current != desired and hashlib.sha256(current.encode()).hexdigest() != BASE_DIGESTS[name]:
            raise OverlayError("No se sobrescribió un recurso de anexos desconocido.")
        if name in {MODULE, VIEWS}:
            function = "url_anexo_app" if name == MODULE else "registrar_foto_evolucion"
            if _outside_function(current, function) != _outside_function(desired, function):
                raise OverlayError("La aplicación modifica otras funciones privadas.")
        if name == URLS and _without_alias(current) != _without_alias(desired):
            raise OverlayError("La aplicación modifica otras rutas privadas.")
        if name == BASE and _without_static_reference(current) != _without_static_reference(desired):
            raise OverlayError("La aplicación modifica la base privada de anexos fuera de su URL estática.")
    for name, content in files.items():
        path, info = paths[name], paths[name].stat()
        descriptor, temporary = tempfile.mkstemp(prefix=".mobile-annex-media-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
