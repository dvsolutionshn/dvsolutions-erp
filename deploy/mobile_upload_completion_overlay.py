"""APP-only 500 MiB surgery and 2 MiB document-batch runtime overlay."""
import ast
from difflib import SequenceMatcher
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


BASE_COMMIT = "e6b57821f5ffcf7304bd646d9c033e6a861583cf"
SURGERY_HELPER = "crm/mobile_surgery_uploads.py"
SURGERY_SCRIPT = "crm/static/crm/mobile_surgery_uploads.js"
SURGERY_TEMPLATE = "crm/templates/crm/mobile_surgery_uploads.html"
VIEW_FILE = "clinica/views.py"
ANNEX_HELPER = "clinica/mobile_annex_uploads.py"
ANNEX_SCRIPT = "clinica/static/clinica/mobile_annexes.js"
ANNEX_FORM = "clinica/templates/clinica/mobile_annex_form.html"
ANNEX_BASE = "clinica/templates/clinica/mobile_annex_base.html"
RUNTIME_FILES = (SURGERY_HELPER, SURGERY_SCRIPT, SURGERY_TEMPLATE, VIEW_FILE,
                 ANNEX_HELPER, ANNEX_SCRIPT, ANNEX_FORM, ANNEX_BASE)
FUNCTIONS = {"subir_documento_clinico_paciente", "subir_examen_paciente", "subir_consentimiento_paciente"}
STATIC_FILES = {SURGERY_SCRIPT: "mobile_surgery_uploads.js", ANNEX_SCRIPT: "mobile_annexes.js"}


def static_prefix(commit):
    return "clinica/mobile-uploads/" + checked_commit(commit) + "/"


def _outside(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in FUNCTIONS)]
    return ast.dump(tree, include_attributes=False)


def _operations(old, new):
    left, right = old.splitlines(keepends=True), new.splitlines(keepends=True)
    changes = []
    for tag, a, b, c, d in SequenceMatcher(a=left, b=right, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        before, after = "".join(left[a:b]), "".join(right[c:d])
        if not before or not after:
            raise OverlayError("Un cambio del guardado no tiene un ancla completa y revisable.")
        changes.append((before, after))
    if not changes:
        raise OverlayError("Falta la adaptación revisada de anexos.")
    return changes


def _apply_changes(source, operations):
    for before, after in operations:
        if source.count(before) != 1:
            raise OverlayError("El guardado privado de anexos cambió; no se reemplazó.")
        source = source.replace(before, after, 1)
    return source


def patch_views(active, old, new):
    if _outside(old) != _outside(new):
        raise OverlayError("El cambio incluye vistas ajenas a los tres formularios documentales.")
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if any(name not in mapping for name in FUNCTIONS for mapping in (previous, desired, current)):
        raise OverlayError("Falta una vista original de anexos.")
    rows = active.splitlines(keepends=True)
    for name in sorted(FUNCTIONS, key=lambda name: current[name][0], reverse=True):
        operations = _operations(previous[name][2], desired[name][2])
        start, end, block = current[name]
        if "mobile_annex_uploads" in block:
            restored = _apply_changes(block, [(after, before) for before, after in reversed(operations)])
            if _apply_changes(restored, operations) != block:
                raise OverlayError("La adaptación de anexos está parcial o tiene cambios no revisados.")
            replacement = block
        else:
            replacement = _apply_changes(block, operations)
        rows[start:end] = [replacement]
    result = "".join(rows)
    if _outside(active) != _outside(result):
        raise OverlayError("Se alteró código privado fuera de las vistas documentales.")
    return result


def version_reference(source, name, commit):
    target = "'" + static_prefix(commit) + name + "'"
    canonical = "'" + ("crm/" if name == "mobile_surgery_uploads.js" else "clinica/") + name + "'"
    candidates = [canonical]
    if name == "mobile_surgery_uploads.js":
        candidates.append("'crm/surgery-uploads/" + BASE_COMMIT + "/" + name + "'")
    if source.count(target) == 1 and not any(item in source for item in candidates):
        return source
    found = [item for item in candidates if source.count(item) == 1]
    if len(found) != 1 or target in source:
        raise OverlayError("La referencia de recursos móviles cambió o no es única.")
    return source.replace(found[0], target, 1)


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, result = checked_root(active), {}
    for name in RUNTIME_FILES:
        path = _checked_path(root, name, required=name != ANNEX_HELPER)
        current = decode(path.read_bytes()) if path.exists() else None
        desired = decode(_git_file(Path(repo), commit, name))
        if not desired:
            raise OverlayError("Un recurso de subidas está vacío.")
        if name == ANNEX_HELPER:
            if current is not None and current != desired:
                raise OverlayError("El nuevo helper ya existe con contenido diferente.")
            reviewed = desired
        else:
            old = decode(_git_file(Path(repo), BASE_COMMIT, name))
            if name == VIEW_FILE:
                reviewed = patch_views(current, old, desired)
            elif name in {SURGERY_TEMPLATE, ANNEX_BASE}:
                if desired != old:
                    raise OverlayError("Los templates base sólo pueden cambiar su URL estática revisada.")
                resource = "mobile_surgery_uploads.js" if name == SURGERY_TEMPLATE else "mobile_annexes.js"
                reviewed = version_reference(current, resource, commit)
            else:
                if current not in (old, desired):
                    raise OverlayError("Un archivo móvil contiene cambios ajenos; se preservó sin reemplazar.")
                reviewed = desired
        if name.endswith(".py"):
            _tree(reviewed)
        result[name] = reviewed.encode("utf-8")
    return result


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente ocho archivos móviles revisados.")
    paths = {name: _checked_path(root, name, required=name != ANNEX_HELPER) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El recurso móvil no contiene bytes válidos.")
        if name.endswith(".py"):
            _tree(decode(content))
        if name == ANNEX_HELPER and paths[name].exists() and decode(paths[name].read_bytes()) != decode(content):
            raise OverlayError("No se sobrescribió un helper de anexos desconocido.")
    for name, content in files.items():
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".mobile-upload-completion-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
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
