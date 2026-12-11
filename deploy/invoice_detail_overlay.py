"""Overlay limitado al detalle web de factura; nunca activa servicios ni escribe datos."""
import ast
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file


BASE_REF = "9e092ac54968c1a55da58d39e5af8faee48415a5"
VIEWS = "facturacion/views.py"
TEMPLATE = "facturacion/templates/facturacion/ver_factura_premium.html"
HELPER = "facturacion/historial_documento.py"
CSS = "facturacion/static/facturacion/factura_detalle.css"
RUNTIME_FILES = (VIEWS, TEMPLATE, HELPER, CSS)
TARGET_HASHES = {
    TEMPLATE: "28654b7b4dd2d5f8cfd13f5c831f65f555c1c0918216052389bd9d1ba8f2fb65",
    HELPER: "6e40ab273fe91289d2c3b889dec7fde765ef78f70b5ef6bc8a9bcdab7d091ded",
    CSS: "447318d47d8e2f80e8f2ba790db9e53b715246ed2edda639eab59d6a7c813937",
}
HOOK = (
    "    else:\n"
    "        from .historial_documento import preparar_historial_documento\n"
    '        contexto["historial_documento_resumido"] = preparar_historial_documento(factura)\n'
)


def digest(content):
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def decode(content):
    try:
        return content.decode("utf-8")
    except UnicodeError:
        raise OverlayError("El detalle de factura debe usar UTF-8 valido.") from None


def _tree(source):
    try:
        tree = ast.parse(source.lstrip("\ufeff"))
        compile(tree, "<invoice-detail-overlay>", "exec")
        return tree
    except (SyntaxError, ValueError):
        raise OverlayError("El modulo de factura no es Python valido.") from None


def _dump(node):
    return ast.dump(node, include_attributes=False)


def _branch(source):
    functions = [node for node in _tree(source).body if isinstance(node, ast.FunctionDef) and node.name == "ver_factura"]
    if len(functions) != 1:
        raise OverlayError("Debe existir exactamente una funcion ver_factura.")
    function = functions[0]
    expected_test = _dump(ast.parse("_factura_modo_app(request)", mode="eval").body)
    branches = [node for node in ast.walk(function) if isinstance(node, ast.If) and _dump(node.test) == expected_test]
    if len(branches) != 1 or branches[0] not in function.body:
        raise OverlayError("La rama movil de ver_factura no es unica o tiene una estructura desconocida.")
    branch = branches[0]
    position = function.body.index(branch)
    expected_return = ast.parse("return _render_factura(request, template_name, contexto)").body[0]
    expected_template = ast.parse('template_name = "facturacion/ver_factura_premium.html"').body[0]
    if (position == 0 or _dump(function.body[position - 1]) != _dump(expected_template)
            or position + 1 != len(function.body) - 1 or _dump(function.body[-1]) != _dump(expected_return)):
        raise OverlayError("Los anclajes del detalle de factura contienen cambios no revisados.")
    return branch


def _expected_else():
    return ast.parse("def f():\n    if True:\n        pass\n" + HOOK).body[0].body[0].orelse


def overlay_view(active_source, baseline_source):
    """Añade solo tres líneas, conservando íntegro el resto del runtime activo."""
    branch, baseline = _branch(active_source), _branch(baseline_source)
    if [_dump(node) for node in branch.body] != [_dump(node) for node in baseline.body] or baseline.orelse:
        raise OverlayError("La rama movil activa contiene cambios no revisados.")
    if branch.orelse:
        if [_dump(node) for node in branch.orelse] != [_dump(node) for node in _expected_else()]:
            raise OverlayError("La rama web activa contiene cambios no revisados.")
        return active_source
    lines = active_source.splitlines(keepends=True)
    ending = "\r\n" if lines[branch.lineno - 1].endswith("\r\n") else "\n"
    lines[branch.end_lineno:branch.end_lineno] = [HOOK.replace("\n", ending)]
    result = "".join(lines)
    _tree(result)
    return result


def resolve_ref(repo, ref="HEAD"):
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--end-of-options", str(ref) + "^{commit}"],
        capture_output=True, text=True,
    )
    commit = result.stdout.strip()
    if result.returncode or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise OverlayError("No se pudo resolver el commit del detalle de factura.")
    return commit


def _root(path):
    root = Path(path)
    if root.is_symlink() or not root.is_dir():
        raise OverlayError("La version debe ser un directorio regular existente.")
    return root


def validate_target(files, baseline_source):
    if set(files) != set(RUNTIME_FILES) or any(not isinstance(content, bytes) or not content for content in files.values()):
        raise OverlayError("El detalle requiere exactamente cuatro archivos revisados.")
    if set(TARGET_HASHES) != {TEMPLATE, HELPER, CSS}:
        raise OverlayError("El manifiesto de archivos aprobados esta incompleto.")
    for name, expected in TARGET_HASHES.items():
        if digest(files[name]) != expected:
            raise OverlayError("El contenido no coincide con el detalle aprobado: " + name)
    source = decode(files[VIEWS])
    if not _branch(source).orelse or overlay_view(source, baseline_source) != source:
        raise OverlayError("El commit no contiene el enlace web de historial revisado.")
    _tree(decode(files[HELPER]))


def build_overlay(active, repo, ref="HEAD"):
    """Lectura pura de Git y la release activa; no reemplaza views.py completo."""
    active, repo = _root(active), Path(repo)
    baseline_source = decode(_git_file(repo, BASE_REF, VIEWS))
    desired = {name: _git_file(repo, ref, name) for name in RUNTIME_FILES}
    validate_target(desired, baseline_source)
    paths = {name: _checked_path(active, name, required=name in {VIEWS, TEMPLATE}) for name in RUNTIME_FILES}
    baseline_template = _git_file(repo, BASE_REF, TEMPLATE)
    if digest(paths[TEMPLATE].read_bytes()) not in {digest(baseline_template), TARGET_HASHES[TEMPLATE]}:
        raise OverlayError("La plantilla activa contiene cambios no revisados.")
    for name in (HELPER, CSS):
        if paths[name].exists() and digest(paths[name].read_bytes()) != TARGET_HASHES[name]:
            raise OverlayError("El archivo activo contiene cambios no revisados: " + name)
    desired[VIEWS] = overlay_view(decode(paths[VIEWS].read_bytes()), baseline_source).encode("utf-8")
    validate_target(desired, baseline_source)
    return desired


def apply_overlay(destination, files, repo, ref="HEAD"):
    """Escribe únicamente en la copia inactiva; activación a cargo del orquestador."""
    destination = _root(destination)
    if build_overlay(destination, repo, ref) != files:
        raise OverlayError("La copia cambio despues de preparar el detalle.")
    paths = {name: _checked_path(destination, name, required=name in {VIEWS, TEMPLATE}) for name in RUNTIME_FILES}
    if any(not path.parent.is_dir() for path in paths.values()):
        raise OverlayError("Falta un directorio requerido del detalle de factura.")
    for name in (HELPER, CSS, TEMPLATE, VIEWS):
        path = paths[name]
        info = path.stat() if path.exists() else None
        descriptor, temporary = tempfile.mkstemp(prefix=".invoice-detail-", dir=path.parent)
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
