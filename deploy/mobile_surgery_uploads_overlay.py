"""Five-file surgery upload APP overlay, preserving the private runtime."""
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


BASE_COMMIT = "607ba4d5d4ce08807cc3eea7a5fd20de0d2f11b3"
VIEW_FILE = "crm/views.py"
AGENDA_TEMPLATE = "crm/templates/crm/agenda_mobile.html"
HELPER_FILE = "crm/mobile_surgery_uploads.py"
PARTIAL = "crm/templates/crm/mobile_surgery_uploads.html"
SCRIPT = "crm/static/crm/mobile_surgery_uploads.js"
EXISTING_FILES = (VIEW_FILE, AGENDA_TEMPLATE)
NEW_FILES = (HELPER_FILE, PARTIAL, SCRIPT)
RUNTIME_FILES = (*EXISTING_FILES, *NEW_FILES)
FUNCTION = "agenda_mobile"
POINT = "    respetar_nombre_profesional_app(form, empresa)\n"
HOOK = ("    from .mobile_surgery_uploads import configurar_subida_cirugia_app\n"
        "    configurar_subida_cirugia_app(form, empresa)\n")
HTML_POINT = '{% include "clinica/includes/patient_document_script.html" %}\n'
HTML_HOOK = '{% if form.surgery_upload_max_bytes %}{% include "crm/mobile_surgery_uploads.html" %}{% endif %}\n'


def static_prefix(commit):
    return "crm/surgery-uploads/" + checked_commit(commit) + "/"


def _insert(source, point, hook):
    if source.count(point) != 1:
        raise OverlayError("El punto móvil de subida no existe o no es único.")
    if hook in source:
        if source.count(point + hook) != 1 or source.count(hook) != 1:
            raise OverlayError("La protección de subidas está repetida o mal ubicada.")
        return source
    if "mobile_surgery_uploads" in source or "configurar_subida_cirugia_app" in source:
        raise OverlayError("La protección de subidas está parcial o tiene cambios no revisados.")
    return source.replace(point, point + hook, 1)


def _outside(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == FUNCTION)]
    return ast.dump(tree, include_attributes=False)


def patch_views(active, old, new):
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if not all(FUNCTION in mapping for mapping in (previous, desired, current)):
        raise OverlayError("Falta la agenda móvil revisada.")
    if (_outside(old) != _outside(new)
            or ast.dump(_tree(_insert(previous[FUNCTION][2], POINT, HOOK)), include_attributes=False)
            != ast.dump(_tree(desired[FUNCTION][2]), include_attributes=False)):
        raise OverlayError("El parche cambia vistas o guardados ajenos a la subida móvil.")
    block = current[FUNCTION]
    rows = active.splitlines(keepends=True)
    rows[block[0]:block[1]] = [_insert(block[2], POINT, HOOK)]
    result = "".join(rows)
    if _outside(active) != _outside(result):
        raise OverlayError("La copia cambió código privado fuera de agenda_mobile.")
    return result


def patch_agenda_template(active, old, new):
    if _insert(old, HTML_POINT, HTML_HOOK) != new:
        raise OverlayError("El template público cambia fuera de la inclusión móvil revisada.")
    return _insert(active, HTML_POINT, HTML_HOOK)


def version_partial(source, commit):
    plain = "'crm/mobile_surgery_uploads.js'"
    versioned = "'" + static_prefix(commit) + "mobile_surgery_uploads.js'"
    if source.count(plain) == 1 and source.count(versioned) == 0:
        return source.replace(plain, versioned)
    if source.count(plain) == 0 and source.count(versioned) == 1:
        return source
    raise OverlayError("El recurso de subidas no tiene una referencia única y revisada.")


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, result = checked_root(active), {}
    for name in RUNTIME_FILES:
        path = _checked_path(root, name, required=name in EXISTING_FILES)
        source = decode(_git_file(Path(repo), commit, name))
        if not source:
            raise OverlayError("La subida móvil contiene un archivo vacío.")
        if name in EXISTING_FILES:
            old = decode(_git_file(Path(repo), BASE_COMMIT, name))
            current = decode(path.read_bytes())
            source = (patch_views if name == VIEW_FILE else patch_agenda_template)(current, old, source)
        else:
            if name == PARTIAL:
                source = version_partial(source, commit)
            if path.exists() and decode(path.read_bytes()) != source:
                raise OverlayError("Un recurso nuevo ya existe con contenido diferente; no se reemplazó.")
        if name.endswith(".py"):
            _tree(source)
        result[name] = source.encode("utf-8")
    return result


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente los cinco archivos móviles revisados.")
    paths = {name: _checked_path(root, name, required=name in EXISTING_FILES) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("La protección de subidas tiene contenido no válido.")
        text = decode(content)
        if name.endswith(".py"):
            _tree(text)
        if name in NEW_FILES and paths[name].exists() and decode(paths[name].read_bytes()) != text:
            raise OverlayError("No se sobrescribió un componente nuevo no revisado.")
    for name, content in files.items():
        path = paths[name]
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        _checked_path(root, name)
        info = path.stat() if path.exists() else None
        fd, temporary = tempfile.mkstemp(prefix=".mobile-surgery-upload-", dir=path.parent)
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
