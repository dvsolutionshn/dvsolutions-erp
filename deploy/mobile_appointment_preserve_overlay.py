"""Eight-file APP appointment overlay, retaining the private active runtime."""
import ast
from difflib import SequenceMatcher
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import re

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _functions, _tree
    from .mobile_product_creation_overlay import checked_commit
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _functions, _tree
    from mobile_product_creation_overlay import checked_commit


BASE_COMMIT = "bd5a6641859a69e81e1c6c2fea8e3eef2534a1c7"
PREVIOUS_SCRIPT_COMMIT = "c8970dd2af41616efc0984acf63d1a8e780a8a8c"
VIEWS = "crm/views.py"
FORMS = "crm/forms.py"
AGENDA = "crm/templates/crm/agenda_mobile.html"
HELPER = "crm/mobile_appointment_validation.py"
PARTIAL = "crm/templates/crm/mobile_appointment_validation.html"
SCRIPT = "crm/static/crm/mobile_appointment_validation.js"
SURGERY_SCRIPT = "crm/static/crm/mobile_surgery_uploads.js"
SURGERY_PARTIAL = "crm/templates/crm/mobile_surgery_uploads.html"
NEW_FILES = (HELPER, PARTIAL, SCRIPT)
RUNTIME_FILES = (VIEWS, FORMS, AGENDA, *NEW_FILES, SURGERY_SCRIPT, SURGERY_PARTIAL)
STATIC_FILES = {SCRIPT: "mobile_appointment_validation.js", SURGERY_SCRIPT: "mobile_surgery_uploads.js"}
FUNCTIONS = {"agenda_mobile", "_formulario_agenda"}
AGENDA_POINT = '      {% csrf_token %}<input type="hidden" name="vista" value="{{ vista }}">{% if cita_editando %}<input type="hidden" name="cita_id" value="{{ cita_editando.id }}">{% endif %}\n'
AGENDA_HOOK = '      {% include "crm/mobile_appointment_validation.html" %}\n'
PRIVATE_REVIEW = '      {% include "crm/_aviso_citas_dia.html" %}\n'
CATALOG_POINT = '        empresa = kwargs.pop("empresa", None)\n'
CATALOG_FLAG = '        initialize_catalogs = kwargs.pop("initialize_catalogs", True)\n'
CATALOG_OLD = '        if empresa:\n            asegurar_profesionales_agenda_base(empresa)\n'
CATALOG_NEW = '        if empresa and initialize_catalogs:\n            asegurar_profesionales_agenda_base(empresa)\n'
QUERYSET_LINE = '            self.fields["cliente"].queryset = Cliente.objects.filter(empresa=empresa, activo=True).order_by("nombre")\n'
QUERYSET_SPLIT = '        if empresa:\n' + QUERYSET_LINE
BASE_SCRIPT_SHA256 = "2ac1e61e62baa3d8ebba58433f7d477f7711a22c7d14d0655d9363e4317ffbd9"


def static_prefix(commit):
    return "clinica/mobile-uploads/" + checked_commit(commit) + "/"


def _outside_views(source):
    tree = _tree(source)
    tree.body = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 or node.name not in FUNCTIONS]
    return ast.dump(tree, include_attributes=False)


def _operations(old, new):
    """Prefer preceding anchors, preserving private lines after an insertion."""
    left, right = old.splitlines(keepends=True), new.splitlines(keepends=True)
    groups = []
    for tag, a, b, c, d in SequenceMatcher(a=left, b=right, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        start, new_start = a, c
        before, after = "".join(left[a:b]), "".join(right[c:d])
        if not before or not after or old.count(before) != 1:
            # An APP review is inserted before a private legacy review. Requiring
            # trailing public context would either lose or reject that private
            # hook; use a nonempty, unambiguous preceding anchor instead.
            start = max(0, a - 2)
            prefix = "".join(left[start:a])
            while start > 0 and (not prefix.strip() or old.count(prefix) != 1):
                start -= 1
                prefix = "".join(left[start:a])
            if not prefix.strip() or old.count(prefix) != 1:
                raise OverlayError("La inserción móvil no tiene un ancla previa única.")
            new_start = c - (a - start)
        group = (start, b, new_start, d)
        # Nearby replacement/insertion anchors may overlap (for example the
        # wrapped success return followed by the invalid-response hook). Merge
        # them before extracting text, so the second anchor is never consumed
        # by applying the first operation and repeated application is exact.
        while groups and group[0] <= groups[-1][1]:
            previous = groups.pop()
            first = min(previous[0], group[0])
            group = (first, max(previous[1], group[1]),
                     previous[2] - (previous[0] - first), max(previous[3], group[3]))
        groups.append(group)
    if not groups:
        raise OverlayError("Falta la adaptación revisada de agenda.")
    operations = []
    for a, b, c, d in groups:
        before, after = "".join(left[a:b]), "".join(right[c:d])
        if not before or not after or old.count(before) != 1:
            raise OverlayError("Un cambio de agenda no tiene un contexto único.")
        operations.append((before, after))
    return operations


def _apply_operations(source, operations):
    states = []
    for before, after in operations:
        states.append("new" if source.count(after) == 1 else "old" if source.count(before) == 1 else "unknown")
    if "unknown" in states or len(set(states)) != 1:
        raise OverlayError("La adaptación de agenda está parcial o cambió.")
    if states == ["new"] * len(states):
        return source
    for before, after in operations:
        if source.count(before) != 1:
            raise OverlayError("La agenda privada cambió; no se sobrescribió.")
        source = source.replace(before, after, 1)
    return source


def patch_views(active, old, new):
    if _outside_views(old) != _outside_views(new):
        raise OverlayError("El cambio incluye vistas ajenas a la agenda móvil.")
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if any(name not in mapping for name in FUNCTIONS for mapping in (previous, desired, current)):
        raise OverlayError("Falta una función original de agenda.")
    rows = active.splitlines(keepends=True)
    for name in sorted(FUNCTIONS, key=lambda item: current[item][0], reverse=True):
        operations = _operations(previous[name][2], desired[name][2])
        if _apply_operations(previous[name][2], operations) != desired[name][2]:
            raise OverlayError("El parche público de agenda no tiene una transformación exacta.")
        start, end, block = current[name]
        replacement = _apply_operations(block, operations)
        if _apply_operations(replacement, operations) != replacement:
            raise OverlayError("La adaptación de agenda no es idempotente.")
        rows[start:end] = [replacement]
    result = "".join(rows)
    if _outside_views(active) != _outside_views(result):
        raise OverlayError("Se alteró código privado fuera de la agenda.")
    _tree(result)
    return result


def _constructor(source):
    tree = _tree(source)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "CitaClienteForm"]
    if len(classes) != 1:
        raise OverlayError("El formulario de cita no es único.")
    methods = [node for node in classes[0].body if isinstance(node, ast.FunctionDef) and node.name == "__init__"]
    if len(methods) != 1 or methods[0].decorator_list:
        raise OverlayError("El constructor de cita no es único o cambió de estructura.")
    node = methods[0]
    rows = source.splitlines(keepends=True)
    return node.lineno - 1, node.end_lineno, "".join(rows[node.lineno - 1:node.end_lineno])


def _outside_constructor(source):
    tree = _tree(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "CitaClienteForm":
            node.body = [item for item in node.body if not isinstance(item, ast.FunctionDef) or item.name != "__init__"]
    return ast.dump(tree, include_attributes=False)


def patch_forms(active, old, new):
    # The reviewed repository already has the optional switch. The private
    # active constructor may predate it; port only this switch, never validators.
    if old != new:
        raise OverlayError("El commit cambia formularios compartidos fuera de la compatibilidad revisada.")
    _, _, reference = _constructor(new)
    if reference.count(CATALOG_FLAG) != 1 or reference.count(CATALOG_NEW) != 1 or reference.count(QUERYSET_SPLIT) != 1:
        raise OverlayError("El formulario revisado no conserva la inicialización opcional y su default.")
    start, end, block = _constructor(active)
    flagged, guarded, split = block.count(CATALOG_FLAG), block.count(CATALOG_NEW), block.count(QUERYSET_SPLIT)
    if flagged or guarded or split:
        if flagged != 1 or guarded != 1 or split != 1 or CATALOG_OLD in block or block.count(CATALOG_POINT + CATALOG_FLAG) != 1:
            raise OverlayError("La compatibilidad de catálogos está parcial o cambió.")
        return active
    if ("initialize_catalogs" in block or block.count(CATALOG_POINT) != 1 or block.count(CATALOG_OLD) != 1
            or block.count(QUERYSET_LINE) != 1):
        raise OverlayError("El constructor privado no coincide con los tres puntos revisados.")
    replacement = (block.replace(CATALOG_POINT, CATALOG_POINT + CATALOG_FLAG, 1)
        .replace(CATALOG_OLD, CATALOG_NEW, 1).replace(QUERYSET_LINE, QUERYSET_SPLIT, 1))
    rows = active.splitlines(keepends=True)
    rows[start:end] = [replacement]
    result = "".join(rows)
    if _outside_constructor(active) != _outside_constructor(result):
        raise OverlayError("Se alteraron validadores o campos fuera del constructor.")
    _tree(result)
    return result


def patch_agenda(active, old, new):
    if old.count(AGENDA_POINT) != 1 or old.count(AGENDA_HOOK) or old.replace(AGENDA_POINT, AGENDA_POINT + AGENDA_HOOK, 1) != new:
        raise OverlayError("El template público cambia fuera de la inclusión móvil revisada.")
    if active.count(PRIVATE_REVIEW) > 1:
        raise OverlayError("La revisión privada de citas está duplicada.")
    if PRIVATE_REVIEW in active:
        if active.count(AGENDA_POINT + PRIVATE_REVIEW) != 1 or AGENDA_HOOK in active:
            raise OverlayError("La revisión móvil privada tiene una ubicación no revisada.")
        active = active.replace(AGENDA_POINT + PRIVATE_REVIEW, AGENDA_POINT, 1)
    if active.count(AGENDA_HOOK) == 1:
        if active.count(AGENDA_POINT + AGENDA_HOOK) != 1:
            raise OverlayError("La nueva revisión de citas está fuera del formulario original.")
        return active
    if "mobile_appointment_validation.html" in active or active.count(AGENDA_POINT) != 1:
        raise OverlayError("El punto del formulario móvil no es único.")
    return active.replace(AGENDA_POINT, AGENDA_POINT + AGENDA_HOOK, 1)


def version_reference(source, name, commit, *, allow_previous=False):
    target = "'" + static_prefix(commit) + name + "'"
    candidates = ["'crm/" + name + "'"]
    if allow_previous:
        candidates.append("'" + static_prefix(PREVIOUS_SCRIPT_COMMIT) + name + "'")
    if source.count(target) == 1 and not any(item in source for item in candidates):
        return source
    found = [item for item in candidates if source.count(item) == 1]
    if len(found) != 1 or target in source:
        raise OverlayError("La referencia de recursos móviles cambió o no es única.")
    return source.replace(found[0], target, 1)


def _without_static_reference(source, name):
    references = list(re.finditer("'(?:crm/|clinica/mobile-uploads/[0-9a-f]{40}/)" + re.escape(name) + "'", source))
    if len(references) != 1:
        raise OverlayError("El recurso móvil no tiene una referencia estática revisable.")
    match = references[0]
    return source[:match.start()] + "'crm/" + name + "'" + source[match.end():]


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, result = checked_root(active), {}
    for name in RUNTIME_FILES:
        path = _checked_path(root, name, required=name not in NEW_FILES)
        current = decode(path.read_bytes()) if path.exists() else None
        desired = decode(_git_file(Path(repo), commit, name))
        if not desired:
            raise OverlayError("Un componente de validación móvil está vacío.")
        if name in NEW_FILES:
            reviewed = version_reference(desired, "mobile_appointment_validation.js", commit) if name == PARTIAL else desired
            if current is not None and current not in (desired, reviewed):
                raise OverlayError("Un componente nuevo ya existe con contenido diferente.")
        else:
            old = decode(_git_file(Path(repo), BASE_COMMIT, name))
            if name == VIEWS:
                reviewed = patch_views(current, old, desired)
            elif name == FORMS:
                reviewed = patch_forms(current, old, desired)
            elif name == AGENDA:
                reviewed = patch_agenda(current, old, desired)
            elif name == SURGERY_PARTIAL:
                if old != desired:
                    raise OverlayError("El partial de cirugía sólo puede cambiar su URL estática al publicar.")
                reviewed = version_reference(current, "mobile_surgery_uploads.js", commit, allow_previous=True)
            else:
                if current not in (old, desired):
                    raise OverlayError("El script de cirugía contiene cambios ajenos; no se reemplazó.")
                reviewed = desired
        if name.endswith(".py"):
            _tree(reviewed)
        result[name] = reviewed.encode("utf-8")
    return result


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente ocho archivos móviles revisados.")
    paths = {name: _checked_path(root, name, required=name not in NEW_FILES) for name in files}
    # Validate the complete plan before replacing any file. NEW resources are
    # never used as permission to overwrite an operator's unknown source.
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("Un componente móvil no contiene bytes válidos.")
        if name.endswith(".py"):
            _tree(decode(content))
        if name in NEW_FILES and paths[name].exists() and decode(paths[name].read_bytes()) != decode(content):
            raise OverlayError("No se sobrescribió un componente móvil nuevo desconocido.")
        if name == VIEWS and _outside_views(decode(paths[name].read_bytes())) != _outside_views(decode(content)):
            raise OverlayError("La aplicación cambia vistas privadas ajenas a la agenda.")
        if name == FORMS and _outside_constructor(decode(paths[name].read_bytes())) != _outside_constructor(decode(content)):
            raise OverlayError("La aplicación cambia validadores compartidos.")
        if name == AGENDA:
            current, desired = decode(paths[name].read_bytes()), decode(content)
            if current.replace(PRIVATE_REVIEW, "").replace(AGENDA_HOOK, "") != desired.replace(AGENDA_HOOK, ""):
                raise OverlayError("La aplicación cambia el template privado fuera de la revisión móvil.")
        if name == SURGERY_SCRIPT:
            current, desired = decode(paths[name].read_bytes()), decode(content)
            if current != desired and hashlib.sha256(current.encode("utf-8")).hexdigest() != BASE_SCRIPT_SHA256:
                raise OverlayError("No se sobrescribió un script de cirugía desconocido.")
        if name == SURGERY_PARTIAL:
            if _without_static_reference(decode(paths[name].read_bytes()), "mobile_surgery_uploads.js") != _without_static_reference(decode(content), "mobile_surgery_uploads.js"):
                raise OverlayError("La aplicación cambia el partial privado de cirugía fuera de su URL.")
    for name, content in files.items():
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".mobile-appointment-preserve-", dir=path.parent)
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
