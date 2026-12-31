"""Six-file APP document-200 MiB overlay over the reviewed c897 release."""
import ast
import hashlib
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _functions, _tree, patch_text
    from .mobile_product_creation_overlay import checked_commit
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _functions, _tree, patch_text
    from mobile_product_creation_overlay import checked_commit


BASE_COMMIT = "c8970dd2af41616efc0984acf63d1a8e780a8a8c"
HELPER = "clinica/mobile_annex_uploads.py"
MODULE = "clinica/mobile_annexes.py"
URLS = "clinica/urls.py"
SCRIPT = "clinica/static/clinica/mobile_annexes.js"
FORM = "clinica/templates/clinica/mobile_annex_form.html"
BASE = "clinica/templates/clinica/mobile_annex_base.html"
RUNTIME_FILES = (HELPER, MODULE, URLS, SCRIPT, FORM, BASE)
STATIC_FILES = {SCRIPT: "mobile_annexes.js"}
REPLACE_FILES = {HELPER, SCRIPT, FORM}
BASE_DIGESTS = {
    HELPER: "ef5f82f6a456b98bb6762598424842f7cfb25073d7d82ee9c9434cddc233fd19",
    SCRIPT: "1cce0746c4833e36e6e468ccc9297d7d287107c1c80b16660606c5328e6f76f9",
    FORM: "9ed661c310ea0cb7aa14d263e0d26eb42a264a74b1942fe940c354d121a6c44f",
}
ALIASES = {
    "clinica_subir_examen_paciente_app": ("pacientes/<int:paciente_id>/examenes/subir/app/", "examen"),
    "clinica_subir_consentimiento_paciente_app": ("pacientes/<int:paciente_id>/consentimientos/subir/app/", "consentimiento"),
    "clinica_subir_documento_categoria_paciente_app": ("pacientes/<int:paciente_id>/documentos/<slug:categoria>/subir/app/", "documento"),
}


def _digest(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def static_prefix(commit):
    return "clinica/mobile-uploads/" + checked_commit(commit) + "/"


def _outside_function(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 or node.name != "url_anexo_app"]
    return ast.dump(tree, include_attributes=False)


def patch_module(active, old, new):
    if _outside_function(old) != _outside_function(new):
        raise OverlayError("El módulo cambia código ajeno a url_anexo_app.")
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if any("url_anexo_app" not in mapping for mapping in (previous, desired, current)):
        raise OverlayError("Falta la función documental revisada.")
    start, end, block = current["url_anexo_app"]
    replacement = patch_text(block, previous["url_anexo_app"][2], desired["url_anexo_app"][2])
    rows = active.splitlines(keepends=True)
    rows[start:end] = [replacement]
    result = "".join(rows)
    if _outside_function(active) != _outside_function(result):
        raise OverlayError("Se alteró código privado fuera de url_anexo_app.")
    return result


def _urlpatterns(tree):
    nodes = [node for node in tree.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == "urlpatterns" for target in node.targets)]
    if len(nodes) != 1 or not isinstance(nodes[0].value, ast.List):
        raise OverlayError("Las rutas no contienen una única lista urlpatterns revisable.")
    return nodes[0]


def _alias_nodes(tree):
    result = {}
    for node in _urlpatterns(tree).value.elts:
        if not isinstance(node, ast.Call):
            continue
        names = [item.value.value for item in node.keywords if item.arg == "name" and isinstance(item.value, ast.Constant)]
        route = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        known_names = [name for name in names if name in ALIASES]
        if not known_names and route not in {item[0] for item in ALIASES.values()}:
            continue
        if len(known_names) != 1 or len(names) != 1:
            raise OverlayError("Un alias APP es ambiguo o usa otro nombre.")
        name = known_names[0]
        expected_route, expected_class = ALIASES[name]
        defaults = node.args[2] if len(node.args) == 3 else next((item.value for item in node.keywords if item.arg == "kwargs"), None)
        try:
            values = ast.literal_eval(defaults)
        except (ValueError, TypeError):
            values = None
        endpoint = node.args[1] if len(node.args) >= 2 else None
        if (name in result or route != expected_route or not isinstance(node.func, ast.Name) or node.func.id != "path"
                or not isinstance(endpoint, ast.Attribute) or endpoint.attr != "subir_anexo_app"
                or not isinstance(endpoint.value, ast.Name) or endpoint.value.id != "mobile_annex_uploads"
                or values != {"clase": expected_class}):
            raise OverlayError("Un alias APP no coincide con el wrapper y clase revisados.")
        result[name] = node
    return result


def _has_import(tree):
    names = [alias for node in tree.body if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None
             for alias in node.names if alias.name == "mobile_annex_uploads"]
    if len(names) > 1 or any(alias.asname is not None for alias in names):
        raise OverlayError("La importación del wrapper documental no es única.")
    return bool(names)


def _without_url_changes(source):
    tree = _tree(source)
    aliases = _alias_nodes(tree)
    route_list = _urlpatterns(tree).value
    route_list.elts = [node for node in route_list.elts if node not in aliases.values()]
    body = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            node.names = [alias for alias in node.names if alias.name != "mobile_annex_uploads"]
            if not node.names:
                continue
        body.append(node)
    tree.body = body
    return ast.dump(tree, include_attributes=False)


def patch_urls(active, old, new):
    old_tree, desired_tree, active_tree = _tree(old), _tree(new), _tree(active)
    desired = _alias_nodes(desired_tree)
    if _alias_nodes(old_tree) or _has_import(old_tree) or set(desired) != set(ALIASES) or not _has_import(desired_tree):
        raise OverlayError("El cambio de URLs no parte del baseline ni agrega exactamente tres aliases.")
    if _without_url_changes(old) != _without_url_changes(new):
        raise OverlayError("El cambio incluye URLs o código ajenos a los tres aliases APP.")
    present = _alias_nodes(active_tree)
    imported = _has_import(active_tree)
    if present or imported:
        if set(present) != set(ALIASES) or not imported or any(
                ast.dump(present[name], include_attributes=False) != ast.dump(desired[name], include_attributes=False) for name in ALIASES):
            raise OverlayError("La adaptación documental de URLs está parcial o cambió.")
        return active
    assignment = _urlpatterns(active_tree)
    rows = active.splitlines(keepends=True)
    closing = assignment.end_lineno - 1
    if rows[closing].strip() != "]":
        raise OverlayError("La lista de rutas no tiene un cierre independiente revisable.")
    additions = ["    " + ast.get_source_segment(new, desired[name]) + ",\n" for name in ALIASES]
    rows[closing:closing] = additions
    rows[assignment.lineno - 1:assignment.lineno - 1] = ["from . import mobile_annex_uploads\n\n"]
    result = "".join(rows)
    if _without_url_changes(active) != _without_url_changes(result):
        raise OverlayError("Se alteraron rutas o código privados fuera de los aliases.")
    _tree(result)
    return result


def version_reference(source, commit):
    name = "mobile_annexes.js"
    target = "'" + static_prefix(commit) + name + "'"
    candidates = ["'clinica/" + name + "'", "'" + static_prefix(BASE_COMMIT) + name + "'"]
    if source.count(target) == 1 and not any(item in source for item in candidates):
        return source
    found = [item for item in candidates if source.count(item) == 1]
    if len(found) != 1 or target in source:
        raise OverlayError("La URL estática de anexos cambió o no es única.")
    return source.replace(found[0], target, 1)


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, result = checked_root(active), {}
    for name in RUNTIME_FILES:
        current = decode(_checked_path(root, name, required=True).read_bytes())
        old = decode(_git_file(Path(repo), BASE_COMMIT, name))
        desired = decode(_git_file(Path(repo), commit, name))
        if not desired:
            raise OverlayError("Un recurso documental está vacío.")
        if name == MODULE:
            reviewed = patch_module(current, old, desired)
        elif name == URLS:
            reviewed = patch_urls(current, old, desired)
        elif name == BASE:
            if desired != old:
                raise OverlayError("El template base sólo puede cambiar su URL estática durante la publicación.")
            reviewed = version_reference(current, commit)
        else:
            if current not in (old, desired):
                raise OverlayError("Un recurso documental contiene cambios ajenos; no se sobrescribió.")
            reviewed = desired
        if name.endswith(".py"):
            _tree(reviewed)
        result[name] = reviewed.encode("utf-8")
    return result


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente seis archivos documentales.")
    paths = {name: _checked_path(root, name, required=True) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("Un recurso documental no contiene bytes válidos.")
        desired, current = decode(content), decode(paths[name].read_bytes())
        if name.endswith(".py"):
            _tree(desired)
        if name in REPLACE_FILES and current != desired and _digest(current) != BASE_DIGESTS[name]:
            raise OverlayError("No se sobrescribió un recurso documental desconocido.")
        if name == MODULE and _outside_function(current) != _outside_function(desired):
            raise OverlayError("La aplicación no preserva el módulo documental privado.")
        if name == URLS and _without_url_changes(current) != _without_url_changes(desired):
            raise OverlayError("La aplicación no preserva las rutas privadas.")
    for name, content in files.items():
        path, info = paths[name], paths[name].stat()
        descriptor, temporary = tempfile.mkstemp(prefix=".mobile-annex-200mb-", dir=path.parent)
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
