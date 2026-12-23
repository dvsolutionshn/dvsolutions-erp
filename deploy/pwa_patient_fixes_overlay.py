"""Strict incremental app-only patient fixes over the actual active release."""
import ast
from collections import Counter
import os
from pathlib import Path
import re
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, patch_text, _functions, _tree
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, patch_text, _functions, _tree

BASE_COMMIT = "f68bc49e3a96cd3f1d01eebecb73f2fbc7b4bf02"
VIEW_HELPER = "_mobile_pwa_patients_payload"
RUNTIME_FILES = ("crm/views.py", "crm/mobile_pwa_panels.py",
                 "crm/templates/crm/agenda_mobile.html", "crm/templates/crm/mobile_pwa_panels.html")
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def _without_helper(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 or node.name != VIEW_HELPER]
    return ast.dump(tree, include_attributes=False)


def patch_views(active, old, new):
    if _without_helper(old) != _without_helper(new):
        raise OverlayError("La corrección incluye vistas o permisos fuera del directorio móvil.")
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if not all(VIEW_HELPER in mapping for mapping in (previous, desired, current)):
        raise OverlayError("Falta la proyección original de pacientes móviles.")
    block = current[VIEW_HELPER]
    replacement = patch_text(block[2], previous[VIEW_HELPER][2], desired[VIEW_HELPER][2])
    rows = active.splitlines(keepends=True)
    rows[block[0]:block[1]] = [replacement]
    result = "".join(rows)
    _tree(result)
    return result


def patch_panel_module(active, old, new):
    previous, desired = _functions(old), _functions(new)
    editable = {"_parameters", "panel_response", "patients_payload"}
    for name in previous.keys() - editable:
        if name not in desired or ast.dump(_tree(previous[name][2])) != ast.dump(_tree(desired[name][2])):
            raise OverlayError("Cambió un lector ajeno a pacientes, incluidas facturas/productos/contactos.")
    def constants(source):
        return {node.targets[0].id: ast.dump(node.value, include_attributes=False)
                for node in _tree(source).body if isinstance(node, ast.Assign)
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}
    existing, updated = constants(old), constants(new)
    if any(updated.get(name) != value for name, value in existing.items()):
        raise OverlayError("Cambió una constante original de alcance, facturas o productos.")
    _guard_panel_bindings(old, new)
    # This module was introduced in the preceding reviewed PWA release and has
    # no private overlays. Unknown active edits require review, not replacement.
    if active not in (old, new):
        raise OverlayError("El lector móvil activo tiene cambios ajenos; no se sobrescribió.")
    return new


def _node_bindings(node):
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                for alias in node.names}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {target.id for target in node.targets if isinstance(target, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _guard_panel_bindings(old, new):
    previous, desired = _tree(old).body, _tree(new).body
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    def code_statement(node):
        return not isinstance(node, functions) and not (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str))
    original_sequence = [ast.dump(node, include_attributes=False) for node in previous if code_statement(node)]
    original = Counter(original_sequence)
    original_position = 0
    occupied = set().union(*(_node_bindings(node) for node in previous))
    old_functions = {node.name for node in previous if isinstance(node, functions)}
    for node in desired:
        if isinstance(node, functions):
            if node.name in old_functions:
                continue
            if not node.name.startswith(("_patient_", "_directory_", "patient_")):
                raise OverlayError("Una función nueva no pertenece al directorio de pacientes.")
            if node.decorator_list or any(isinstance(item, ast.Call) for value in
                    [*node.args.defaults, *(value for value in node.args.kw_defaults if value is not None)]
                    for item in ast.walk(value)):
                raise OverlayError("Un helper nuevo ejecuta código al declarar su firma.")
        elif not code_statement(node):
            continue
        else:
            identity = ast.dump(node, include_attributes=False)
            if original[identity]:
                if original_sequence[original_position] != identity:
                    raise OverlayError("Cambió el orden de las dependencias originales del lector.")
                original[identity] -= 1
                original_position += 1
                continue
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module]
                reviewed_model = (isinstance(node, ast.ImportFrom) and node.level == 1
                    and node.module == "models" and {(alias.name, alias.asname) for alias in node.names} == {("CitaCliente", None)})
                if isinstance(node, ast.ImportFrom) and node.level and not reviewed_model:
                    raise OverlayError("Una importación relativa nueva requiere revisión explícita.")
                if not reviewed_model and any(module not in {"json", "collections", "django.db.models"} for module in modules):
                    raise OverlayError("Una dependencia nueva del lector móvil no está revisada.")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset" and len(value.args) == 1 and not value.keywords:
                    value = value.args[0]
                try:
                    ast.literal_eval(value)
                except (ValueError, TypeError, SyntaxError):
                    raise OverlayError("Una instrucción nueva ejecuta código al importar el lector.") from None
            else:
                raise OverlayError("Una instrucción de módulo no pertenece a la corrección revisada.")
        bindings = _node_bindings(node)
        if not bindings or bindings & occupied:
            raise OverlayError("Una instrucción nueva sustituye una dependencia o un permiso original.")
        occupied.update(bindings)
    if any(original.values()):
        raise OverlayError("Se cambió o eliminó una importación/constante original del lector.")


def build_overlay(active, repo, commit):
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise OverlayError("Se requiere el SHA completo del commit revisado.")
    root = checked_root(active)
    output = {}
    for name in RUNTIME_FILES:
        current = decode(_checked_path(root, name, required=True).read_bytes())
        old = decode(_git_file(Path(repo), BASE_COMMIT, name))
        new = decode(_git_file(Path(repo), commit, name))
        transform = patch_views if name == "crm/views.py" else (
            patch_panel_module if name == "crm/mobile_pwa_panels.py" else patch_text)
        output[name] = transform(current, old, new).encode("utf-8")
    return output


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente los cuatro archivos móviles revisados.")
    paths = {name: _checked_path(root, name, required=True) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El contenido de la corrección no es válido.")
        text = decode(content)
        if name.endswith(".py"):
            _tree(text)
    for name, content in files.items():
        path = paths[name]
        info = path.stat()
        fd, temporary = tempfile.mkstemp(prefix=".pwa-patient-fixes-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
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
