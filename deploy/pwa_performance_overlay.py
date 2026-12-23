"""Strict PWA-only changes over the actual active release, not a checkout swap.

Apply reviewed context edits to two existing Python functions and two templates,
preserving unrelated source and refusing ambiguous/changed contexts.
"""
import ast
import difflib
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file

BASE_COMMIT = "d24c8dc1d66b3f65f0edf4d8d5ec5a0fd11a923a"
PYTHON_FILE = "crm/views.py"
CHANGED_FUNCTIONS = {"agenda_mobile", "_contexto_calendario"}
EXISTING_FILES = (PYTHON_FILE, "crm/templates/crm/agenda_mobile.html",
                  "crm/templates/crm/mobile_agenda_navigation.html")
NEW_FILES = ("crm/mobile_pwa_panels.py", "crm/templates/crm/mobile_pwa_panels.html",
             "crm/templates/crm/mobile_pwa_invoice_rows.html")
RUNTIME_FILES = (*EXISTING_FILES, *NEW_FILES)
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def decode(value):
    try:
        return value.decode("utf-8-sig").replace("\r\n", "\n")
    except (UnicodeError, AttributeError):
        raise OverlayError("Un archivo del parche no es UTF-8 válido.") from None


def digest(value):
    return hashlib.sha256(value).hexdigest()


def checked_root(value):
    root = Path(value).absolute()
    if root.is_symlink() or root.resolve(strict=True) != root or not root.is_dir():
        raise OverlayError("La carpeta del release no es una ruta canónica segura.")
    return root


def _tree(source):
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        raise OverlayError("Un archivo Python de la PWA no es válido.") from None


def _functions(source):
    rows, found = source.splitlines(keepends=True), {}
    for node in _tree(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in found:
                raise OverlayError("Hay funciones duplicadas; no se aplicó el parche.")
            start = min([node.lineno] + [item.lineno for item in node.decorator_list]) - 1
            found[node.name] = (start, node.end_lineno, "".join(rows[start:node.end_lineno]))
    return found


def _strict_forward(active, old, new):
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    groups = list(difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_grouped_opcodes(3))
    result = active
    for group in groups:
        first, last = group[0], group[-1]
        before = "".join(old_lines[first[1]:last[2]])
        after = "".join(new_lines[first[3]:last[4]])
        if not before or result.count(before) != 1:
            raise OverlayError("El código activo cambió o el contexto no es único; no se sobrescribió.")
        result = result.replace(before, after, 1)
    return result


def patch_text(active, old, new):
    if old == new:
        return active
    try:
        return _strict_forward(active, old, new)
    except OverlayError:
        # Exact same patch may already be active. A partial or unfamiliar edit
        # still fails closed: both reverse and round-trip must be unambiguous.
        reverse = _strict_forward(active, new, old)
        if _strict_forward(reverse, old, new) != active:
            raise OverlayError("La actualización parcial requiere revisión manual.") from None
        return active


def patch_views(active, old, new):
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    if not CHANGED_FUNCTIONS <= previous.keys() or not CHANGED_FUNCTIONS <= current.keys():
        raise OverlayError("Faltan los puntos de entrada originales de la PWA.")
    additions = set(desired) - set(previous)
    if not additions or any(not name.startswith("_mobile_pwa_") for name in additions):
        raise OverlayError("El parche incluye funciones ajenas a la PWA.")
    def untouched(source, exclude):
        tree = _tree(source)
        tree.body = [node for node in tree.body if not (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in exclude)]
        return ast.dump(tree, include_attributes=False)
    if untouched(old, CHANGED_FUNCTIONS) != untouched(new, CHANGED_FUNCTIONS | additions):
        raise OverlayError("El parche cambia código fuera de los puntos PWA revisados.")
    edits = []
    for name in CHANGED_FUNCTIONS:
        replacement = patch_text(current[name][2], previous[name][2], desired[name][2])
        if replacement != current[name][2]:
            edits.append((current[name][0], current[name][1], replacement))
    missing = []
    for name in sorted(additions):
        if name in current:
            if ast.dump(_tree(current[name][2])) != ast.dump(_tree(desired[name][2])):
                raise OverlayError("Un helper PWA activo tiene cambios no revisados.")
        else:
            missing.append(desired[name][2].rstrip("\n") + "\n\n\n")
    if missing:
        edits.append((current["agenda_mobile"][0], current["agenda_mobile"][0], "".join(missing)))
    rows = active.splitlines(keepends=True)
    # At the same index, replace the existing function before inserting helpers.
    for start, end, value in sorted(edits, key=lambda row: (row[0], row[1]), reverse=True):
        rows[start:end] = [value]
    result = "".join(rows)
    _tree(result)
    return result


def build_overlay(active, repo, commit):
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise OverlayError("Se requiere el commit completo revisado, no una rama mutable.")
    active = checked_root(active)
    output = {}
    for name in EXISTING_FILES:
        path = _checked_path(active, name, required=True)
        old, new = decode(_git_file(Path(repo), BASE_COMMIT, name)), decode(_git_file(Path(repo), commit, name))
        current = decode(path.read_bytes())
        result = patch_views(current, old, new) if name == PYTHON_FILE else patch_text(current, old, new)
        output[name] = result.encode("utf-8")
    for name in NEW_FILES:
        path = _checked_path(active, name, required=False)
        content = _git_file(Path(repo), commit, name)
        decode(content)
        if not content or path.exists() and decode(path.read_bytes()) != decode(content):
            raise OverlayError("Un archivo nuevo está vacío o ya tiene cambios ajenos: " + name)
        output[name] = content
    return output


def apply_overlay(destination, files):
    destination = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("La PWA requiere exactamente los archivos revisados.")
    paths = {name: _checked_path(destination, name, required=name in EXISTING_FILES) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El contenido del parche no es válido.")
        text = decode(content)
        if name.endswith(".py"):
            _tree(text)
        if not paths[name].parent.is_dir():
            raise OverlayError("Falta una carpeta destino; no se creó fuera del release.")
    for name, content in files.items():
        path = paths[name]
        info = path.stat() if path.exists() else None
        fd, temporary = tempfile.mkstemp(prefix=".pwa-performance-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(info.st_mode) if info else 0o644)
            if info and hasattr(os, "chown") and os.geteuid() == 0:
                os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
