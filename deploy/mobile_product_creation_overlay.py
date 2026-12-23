"""Strict app-only product presentation overlay, with immutable static URLs."""
import ast
import copy
import os
from pathlib import Path
import re
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _tree
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _tree


BASE_COMMIT = "81b3375a667f7f0ff039a0da1d1ac7c3ce8cea1c"
MANAGEMENT_FILE = "facturacion/mobile_product_management.py"
FORM_TEMPLATE = "facturacion/templates/facturacion/mobile_product_form.html"
EXISTING_FILES = (
    MANAGEMENT_FILE, FORM_TEMPLATE,
    "facturacion/templates/facturacion/mobile_product_management_field.html",
    "facturacion/static/facturacion/mobile_product_management.css",
)
NEW_FILES = (
    "facturacion/static/facturacion/mobile_product_form.js",
    "facturacion/static/facturacion/mobile_product_scanner.js",
    "facturacion/static/facturacion/vendor/zxing-browser-0.2.1.min.js",
    "facturacion/static/facturacion/vendor/README-product-scanner.md",
    "facturacion/static/facturacion/vendor/zxing-browser-LICENSE.txt",
    "facturacion/static/facturacion/vendor/zxing-library-LICENSE.txt",
)
RUNTIME_FILES = (*EXISTING_FILES, *NEW_FILES)
STATIC_FILES = {
    name: name.removeprefix("facturacion/static/facturacion/")
    for name in RUNTIME_FILES if name.startswith("facturacion/static/facturacion/")
}
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")
HELPER_NAME = "_contexto_lotes_producto_app"


def checked_commit(commit):
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise OverlayError("Se requiere el SHA completo del commit revisado.")
    return commit


def static_prefix(commit):
    return "facturacion/product-creation/" + checked_commit(commit) + "/"


def version_product_template(source, commit):
    """Only this app template gets the new immutable URLs; PC assets stay put."""
    prefix = static_prefix(commit)
    references = (
        ("facturacion/mobile_product_management.css", "mobile_product_management.css"),
        ("facturacion/mobile_product_form.js", "mobile_product_form.js"),
        ("facturacion/mobile_product_scanner.js", "mobile_product_scanner.js"),
        ("facturacion/vendor/zxing-browser-0.2.1.min.js", "vendor/zxing-browser-0.2.1.min.js"),
    )
    counts = [(source.count("'" + original + "'"), source.count("'" + prefix + relative + "'"))
              for original, relative in references]
    if counts == [(0, 1)] * len(references):
        return source
    if counts != [(1, 0)] * len(references):
        raise OverlayError("Las referencias estáticas del formulario no coinciden con las revisadas.")
    for original, relative in references:
        old, new = "'" + original + "'", "'" + prefix + relative + "'"
        source = source.replace(old, new)
    return source


def _identity(node):
    return ast.dump(node, include_attributes=False)


def _readonly_helper(node):
    allowed_names = {"stock_disponible_app", "_numero_canonico", "list", "F", "reverse", "url_stock_app", "len"}
    allowed_attributes = {"filter", "only", "first", "order_by", "values", "asc"}
    for item in ast.walk(node):
        if isinstance(item, (ast.Import, ast.ImportFrom)):
            if (not isinstance(item, ast.ImportFrom) or item.level != 1 or item.module != "mobile_stock_operations"
                    or [(alias.name, alias.asname) for alias in item.names] != [("stock_disponible_app", None), ("url_stock_app", None)]):
                raise OverlayError("El helper de lotes incluye una dependencia no revisada.")
        if isinstance(item, (ast.Global, ast.Nonlocal, ast.With, ast.AsyncWith, ast.Await, ast.Yield, ast.YieldFrom)):
            raise OverlayError("El helper de lotes incluye instrucciones no revisadas.")
        if isinstance(item, ast.Call):
            if isinstance(item.func, ast.Name) and item.func.id in allowed_names:
                continue
            if isinstance(item.func, ast.Attribute):
                if item.func.attr in allowed_attributes:
                    continue
                if item.func.attr == "update" and isinstance(item.func.value, ast.Name) and item.func.value.id == "contexto":
                    continue
            raise OverlayError("El helper de lotes incluye una llamada fuera de la consulta revisada.")


def patch_management(old, new):
    """Allow the read-only helper/import and two presentation context entries."""
    original = _tree(old)
    desired = copy.deepcopy(_tree(new))
    if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == HELPER_NAME
           for node in original.body):
        raise OverlayError("El baseline ya contiene un helper de lotes no previsto.")
    helpers = [node for node in desired.body if isinstance(node, ast.FunctionDef) and node.name == HELPER_NAME]
    if len(helpers) != 1 or helpers[0].decorator_list:
        raise OverlayError("Falta el helper de consulta de lotes o tiene decoradores no revisados.")
    helper = helpers[0]
    if _identity(helper.args) != _identity(ast.parse(
            "def f(request, empresa, producto_original=None): pass").body[0].args):
        raise OverlayError("El helper de lotes no tiene la firma revisada.")
    _readonly_helper(helper)
    desired.body.remove(helper)
    imports = [node for node in desired.body if isinstance(node, ast.ImportFrom)
               and node.module == "django.db.models" and node.level == 0]
    if len(imports) != 1 or [(item.name, item.asname) for item in imports[0].names] != [("F", None), ("Q", None)]:
        raise OverlayError("Cambió una dependencia no revisada del formulario móvil.")
    imports[0].names = [ast.alias(name="Q", asname=None)]
    renders = [node for node in desired.body if isinstance(node, ast.FunctionDef)
               and node.name == "render_gestion_producto_app"]
    if len(renders) != 1:
        raise OverlayError("Falta el renderer original de productos móviles.")
    contexts = [node.value for node in renders[0].body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "contexto" for target in node.targets)
                and isinstance(node.value, ast.Dict)]
    if len(contexts) != 1:
        raise OverlayError("El contexto del producto móvil no coincide con el revisado.")
    context = contexts[0]
    expected_service = ast.parse(
        'bool(form["tipo_item"].value() == "servicio" and form["unidad_medida"].value() '
        'and not form["unidad_medida"].errors)', mode="eval").body
    expected_helper = ast.parse(
        HELPER_NAME + "(request, empresa, producto_original)", mode="eval").body
    keys, values, removed = [], [], []
    for key, value in zip(context.keys, context.values):
        if isinstance(key, ast.Constant) and key.value == "mobile_product_is_service":
            if _identity(value) != _identity(expected_service):
                raise OverlayError("La presentación de servicios incluye cambios no revisados.")
            removed.append("service")
        elif key is None and _identity(value) == _identity(expected_helper):
            removed.append("lots")
        else:
            keys.append(key)
            values.append(value)
    if sorted(removed) != ["lots", "service"]:
        raise OverlayError("El contexto no incluye exactamente las dos extensiones revisadas.")
    context.keys, context.values = keys, values
    if _identity(original) != _identity(desired):
        raise OverlayError("El cambio incluye permisos, guardados u otra lógica no autorizada.")
    return new


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, output = checked_root(active), {}
    for name in RUNTIME_FILES:
        path = _checked_path(root, name, required=name in EXISTING_FILES)
        current = decode(path.read_bytes()) if path.is_file() else None
        new = decode(_git_file(Path(repo), commit, name))
        if not new:
            raise OverlayError("El parche incluye un archivo vacío.")
        if name in EXISTING_FILES:
            old = decode(_git_file(Path(repo), BASE_COMMIT, name))
            if name == MANAGEMENT_FILE:
                patch_management(old, new)
            reviewed = version_product_template(new, commit) if name == FORM_TEMPLATE else new
            if current not in (old, new, reviewed):
                raise OverlayError("Un archivo móvil activo contiene cambios ajenos; no se sobrescribió.")
        else:
            reviewed = new
            if current is not None and current != new:
                raise OverlayError("Un recurso nuevo ya existe con contenido diferente; no se reemplazó.")
        output[name] = reviewed.encode("utf-8")
    return output


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente los diez archivos de productos revisados.")
    paths = {name: _checked_path(root, name, required=name in EXISTING_FILES) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El contenido del parche no es válido.")
        text = decode(content)
        if name.endswith(".py"):
            _tree(text)
        if name in NEW_FILES and paths[name].exists() and decode(paths[name].read_bytes()) != text:
            raise OverlayError("Un recurso nuevo de la copia contiene cambios no revisados.")
    for name, content in files.items():
        path = paths[name]
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        _checked_path(root, name, required=False)
        info = path.stat() if path.exists() else None
        fd, temporary = tempfile.mkstemp(prefix=".mobile-product-", dir=path.parent)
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
