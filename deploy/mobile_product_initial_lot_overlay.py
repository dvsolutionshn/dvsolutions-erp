"""Strict first-lot APP overlay over the active private product pipeline."""
import ast
import copy
import os
from pathlib import Path
import stat
import tempfile

try:
    from .inventory_overlay import OverlayError, _checked_path, _git_file
    from .pwa_performance_overlay import checked_root, decode, _functions, _tree
    from .mobile_product_creation_overlay import checked_commit, version_product_template
except ImportError:
    from inventory_overlay import OverlayError, _checked_path, _git_file
    from pwa_performance_overlay import checked_root, decode, _functions, _tree
    from mobile_product_creation_overlay import checked_commit, version_product_template


BASE_COMMIT = "9c7cdba35ddd587d6473f24bac6c1f7b9322d3f5"
VIEW_FILE = "facturacion/views.py"
MANAGEMENT_FILE = "facturacion/mobile_product_management.py"
FORM_TEMPLATE = "facturacion/templates/facturacion/mobile_product_form.html"
EXISTING_FILES = (VIEW_FILE, MANAGEMENT_FILE, FORM_TEMPLATE)
NEW_FILES = (
    "facturacion/mobile_product_initial_lot.py",
    "facturacion/templates/facturacion/mobile_product_initial_lot.html",
    "facturacion/static/facturacion/mobile_product_initial_lot.js",
    "facturacion/static/facturacion/mobile_product_initial_lot.css",
)
RUNTIME_FILES = (*EXISTING_FILES, *NEW_FILES)
STATIC_FILES = {name: name.removeprefix("facturacion/static/facturacion/")
                for name in NEW_FILES if "/static/" in name}
_IMPORT = "from .mobile_product_initial_lot import transaccion_primer_lote_app"


def static_prefix(commit):
    return "facturacion/product-initial-lot/" + checked_commit(commit) + "/"


def version_initial_lot_template(source, commit):
    # Preserve the four URLs deployed in the preceding barcode maintenance.
    source = version_product_template(source, BASE_COMMIT)
    prefix = static_prefix(commit)
    references = ("mobile_product_initial_lot.js", "mobile_product_initial_lot.css")
    counts = [(source.count("'facturacion/" + name + "'"), source.count("'" + prefix + name + "'"))
              for name in references]
    if counts == [(0, 1)] * len(references):
        return source
    if counts != [(1, 0)] * len(references):
        raise OverlayError("Las referencias del primer lote no coinciden con las revisadas.")
    for name in references:
        source = source.replace("'facturacion/" + name + "'", "'" + prefix + name + "'")
    return source


def _identity(source):
    return ast.dump(_tree(source), include_attributes=False)


def _replace(source, old, new):
    if source.count(old) != 1:
        raise OverlayError("Un punto de creación de producto cambió o no es único; no se reemplazó.")
    return source.replace(old, new, 1)


def _create_operations(public):
    imports = (
        "        validar_preparacion_bodegas_producto_app, volver_gestion_producto_app,\n    )\n",
        "        validar_preparacion_bodegas_producto_app, volver_gestion_producto_app,\n    )\n"
        "    from .mobile_product_initial_lot import (\n"
        "        guardar_lote_inicial_app, preparar_lote_inicial_app,\n"
        "        validar_lote_inicial_app,\n    )\n",
    )
    validation = (
        "        if modo_app:\n            validar_formulario_producto_app(request, form)\n        if form.is_valid():\n",
        "        if modo_app:\n            validar_formulario_producto_app(request, form)\n"
        "            preparar_lote_inicial_app(request, empresa, form)\n"
        "        producto_valido = form.is_valid()\n"
        "        lote_valido = validar_lote_inicial_app(form) if modo_app else True\n"
        "        if producto_valido and lote_valido and not form.errors:\n",
    )
    message = (
        '                messages.success(request, "Producto creado correctamente.")\n',
        '                messages.success(\n                    request,\n'
        '                    "Producto, primer lote y existencia inicial registrados correctamente."\n'
        '                    if modo_app and getattr(form, "mobile_initial_lot_selected", False)\n'
        '                    else "Producto creado correctamente.",\n                )\n',
    )
    get_form = (
        '    else:\n        form = ProductoForm(empresa=empresa)\n        nombre_prefill = ',
        '    else:\n        form = ProductoForm(empresa=empresa)\n'
        '        if modo_app:\n            preparar_lote_inicial_app(request, empresa, form)\n'
        '        nombre_prefill = ',
    )
    if public:
        save = (
            '                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True)\n',
            '                finalizar = (\n'
            '                    (lambda producto: guardar_lote_inicial_app(request, empresa, producto, form))\n'
            '                    if modo_app and getattr(form, "mobile_initial_lot_selected", False) else None\n'
            '                )\n'
            '                producto = _guardar_producto_formulario(form, empresa, request.user, crear=True, finalizar=finalizar)\n',
        )
    else:
        save = (
            '                    _aplicar_distribucion_bodegas_producto(producto, form, usuario=request.user)\n',
            '                    if modo_app and getattr(form, "mobile_initial_lot_selected", False):\n'
            '                        guardar_lote_inicial_app(request, empresa, producto, form)\n'
            '                    else:\n'
            '                        _aplicar_distribucion_bodegas_producto(producto, form, usuario=request.user)\n',
        )
    return (
        ("@login_required\n@xframe_options_sameorigin\ndef crear_producto", "@login_required\n@xframe_options_sameorigin\n@transaccion_primer_lote_app\ndef crear_producto"),
        imports, validation, save, message, get_form,
    )


def _create_variant(source, public):
    operations = _create_operations(public)
    if "@transaccion_primer_lote_app\n" in source:
        original = source
        for old, new in reversed(operations):
            original = _replace(original, new, old)
        result = original
        for old, new in operations:
            result = _replace(result, old, new)
        if result != source:
            raise OverlayError("La creación de producto tiene una actualización parcial no revisada.")
        return source
    for old, new in operations:
        source = _replace(source, old, new)
    return source


def _save_variant(source):
    operations = (
        ('*, crear=False, costo_anterior=None):', '*, crear=False, costo_anterior=None, finalizar=None):'),
        ('        _aplicar_distribucion_bodegas_producto(producto, form, usuario=usuario)\n',
         '        if finalizar is None:\n            _aplicar_distribucion_bodegas_producto(producto, form, usuario=usuario)\n'
         '        else:\n            finalizar(producto)\n'),
    )
    if "finalizar=None" in source:
        original = source
        for old, new in reversed(operations):
            original = _replace(original, new, old)
        if _save_variant(original) != source:
            raise OverlayError("El guardado común de producto no coincide con el revisado.")
        return source
    for old, new in operations:
        source = _replace(source, old, new)
    return source


def _view_rest(source):
    tree = copy.deepcopy(_tree(source))
    tree.body = [node for node in tree.body if not (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"crear_producto", "_guardar_producto_formulario"})
        and not (isinstance(node, ast.ImportFrom) and node.level == 1
                 and node.module == "mobile_product_initial_lot")]
    return ast.dump(tree, include_attributes=False)


def _decorator_import(source):
    tree = _tree(source)
    found = [node for node in tree.body if isinstance(node, ast.ImportFrom)
             and node.level == 1 and node.module == "mobile_product_initial_lot"]
    if found and (len(found) != 1 or [(alias.name, alias.asname) for alias in found[0].names]
                  != [("transaccion_primer_lote_app", None)]):
        raise OverlayError("Una importación de creación móvil no coincide con la revisada.")
    for node in tree.body:
        if node in found:
            continue
        bindings = set()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bindings = {alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                        for alias in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings = {node.name}
        elif isinstance(node, ast.Assign):
            bindings = {target.id for target in node.targets if isinstance(target, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bindings = {node.target.id}
        if "transaccion_primer_lote_app" in bindings:
            raise OverlayError("El decorador de alta colisiona con una dependencia activa.")
    return bool(found)


def _require_private_atomic(block):
    tree = _tree(block)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "_aplicar_distribucion_bodegas_producto"]
    if len(calls) != 1:
        raise OverlayError("La distribución privada no tiene un punto único de guardado.")
    parent = parents.get(calls[0])
    while parent is not None:
        if isinstance(parent, ast.Try):
            raise OverlayError("La distribución privada captura errores antes de su transacción.")
        if isinstance(parent, ast.With) and any(
            isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Attribute)
            and isinstance(item.context_expr.func.value, ast.Name)
            and item.context_expr.func.value.id == "transaction" and item.context_expr.func.attr == "atomic"
            for item in parent.items
        ):
            if not any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                       and isinstance(node.func.value, ast.Name) and node.func.value.id == "producto"
                       and node.func.attr == "save" for node in ast.walk(parent)):
                raise OverlayError("La transacción privada no incluye el guardado del producto.")
            return
        parent = parents.get(parent)
    raise OverlayError("El alta privada no conserva su transacción original.")


def patch_views(active, old, new):
    previous, desired, current = _functions(old), _functions(new), _functions(active)
    names = {"crear_producto", "_guardar_producto_formulario"}
    if not names <= previous.keys() or not names <= desired.keys() or "crear_producto" not in current:
        raise OverlayError("Faltan los puntos originales de creación de producto.")
    if _view_rest(old) != _view_rest(new) or not _decorator_import(new):
        raise OverlayError("El parche cambia vistas, permisos o reglas fuera del alta móvil.")
    if (_identity(_create_variant(previous["crear_producto"][2], True)) != _identity(desired["crear_producto"][2])
            or _identity(_save_variant(previous["_guardar_producto_formulario"][2])) != _identity(desired["_guardar_producto_formulario"][2])):
        raise OverlayError("Los cambios públicos del alta no son exactamente los revisados.")
    already_imported = _decorator_import(active)
    public = "_guardar_producto_formulario" in current
    edits = []
    block = current["crear_producto"]
    if not public:
        _require_private_atomic(block[2])
    replacement = _create_variant(block[2], public)
    if not already_imported:
        replacement = _IMPORT + "\n\n\n" + replacement
    edits.append((block[0], block[1], replacement))
    if public:
        saved = current["_guardar_producto_formulario"]
        edits.append((saved[0], saved[1], _save_variant(saved[2])))
    rows = active.splitlines(keepends=True)
    for start, end, value in sorted(edits, reverse=True):
        rows[start:end] = [value]
    result = "".join(rows)
    if _view_rest(active) != _view_rest(result):
        raise OverlayError("La copia cambió fuera del alta de producto autorizada.")
    _decorator_import(result)
    return result


def patch_management(active, old, new):
    editable = {"autorizar_gestion_producto_app", "validar_formulario_producto_app", "render_gestion_producto_app"}
    def rest(source):
        tree = _tree(source)
        tree.body = [node for node in tree.body if not (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in editable)]
        return ast.dump(tree, include_attributes=False)
    if rest(old) != rest(new):
        raise OverlayError("El parche cambió permisos o consultas ajenos al formulario inicial.")
    previous, desired = _functions(old), _functions(new)
    if not editable <= previous.keys() or not editable <= desired.keys():
        raise OverlayError("Faltan los controles originales del formulario de productos.")
    expected = {
        "autorizar_gestion_producto_app": _replace(
            previous["autorizar_gestion_producto_app"][2],
            '        permitidos = _campos_post(ProductoForm.base_fields)\n',
            '        permitidos = _campos_post(ProductoForm.base_fields)\n'
            '        if accion == "crear":\n'
            '            from .mobile_product_initial_lot import campos_lote_inicial_app\n'
            '            permitidos |= campos_lote_inicial_app()\n',
        ),
        "validar_formulario_producto_app": _replace(
            previous["validar_formulario_producto_app"][2],
            '    if request.method == "POST" and (\n'
            '        set(request.POST) - _campos_post(form.fields)\n'
            '        or any(nombre not in request.POST for _, nombre in form.bodega_stock_fields)\n',
            '    from .mobile_product_initial_lot import campos_lote_inicial_app, solicita_lote_inicial_app\n\n'
            '    alta = not bool(getattr(form.instance, "pk", None))\n'
            '    primer_lote = alta and solicita_lote_inicial_app(request)\n'
            '    permitidos = _campos_post(form.fields) | (campos_lote_inicial_app() if alta else set())\n'
            '    if request.method == "POST" and (\n'
            '        set(request.POST) - permitidos\n'
            '        or (not primer_lote and any(nombre not in request.POST for _, nombre in form.bodega_stock_fields))\n',
        ),
        "render_gestion_producto_app": _replace(
            previous["render_gestion_producto_app"][2],
            '        "producto_actual": producto_original, "mobile_product_editing": edicion,\n',
            '        "producto_actual": producto_original, "mobile_product_editing": edicion,\n'
            '        "mobile_initial_lot_available": bool(not edicion and getattr(form, "mobile_initial_lot_available", False)),\n'
            '        "mobile_initial_lot_selected": bool(not edicion and getattr(form, "mobile_initial_lot_selected", False)),\n'
            '        "mobile_initial_lot_form": getattr(form, "mobile_initial_lot_form", None) if not edicion else None,\n',
        ),
    }
    if any(_identity(expected[name]) != _identity(desired[name][2]) for name in editable):
        raise OverlayError("El formulario cambió una guarda o un dato fuera de las extensiones revisadas.")
    if active not in (old, new):
        raise OverlayError("El adaptador de productos tiene cambios ajenos; no se reemplazó.")
    return new


def build_overlay(active, repo, commit):
    checked_commit(commit)
    root, files = checked_root(active), {}
    for name in RUNTIME_FILES:
        path = _checked_path(root, name, required=name in EXISTING_FILES)
        current = decode(path.read_bytes()) if path.is_file() else None
        new = decode(_git_file(Path(repo), commit, name))
        if name in EXISTING_FILES:
            old = decode(_git_file(Path(repo), BASE_COMMIT, name))
            if name == VIEW_FILE:
                result = patch_views(current, old, new)
            elif name == MANAGEMENT_FILE:
                result = patch_management(current, old, new)
            else:
                deployed_old = version_product_template(old, BASE_COMMIT)
                result = version_initial_lot_template(new, commit)
                if current not in (old, deployed_old, new, result):
                    raise OverlayError("La plantilla móvil activa tiene cambios o recursos diferentes.")
        else:
            if not new or current is not None and current != new:
                raise OverlayError("Un recurso nuevo está vacío o tiene cambios no revisados.")
            result = new
        files[name] = result.encode("utf-8")
    return files


def apply_overlay(destination, files):
    root = checked_root(destination)
    if set(files) != set(RUNTIME_FILES):
        raise OverlayError("Se requieren exactamente los siete archivos del primer lote.")
    paths = {name: _checked_path(root, name, required=name in EXISTING_FILES) for name in files}
    for name, content in files.items():
        if not isinstance(content, bytes) or not content:
            raise OverlayError("El contenido del primer lote no es válido.")
        text = decode(content)
        if name.endswith(".py"):
            _tree(text)
        if name in NEW_FILES and paths[name].exists() and decode(paths[name].read_bytes()) != text:
            raise OverlayError("No se reemplazó un recurso nuevo de contenido diferente.")
    for name, content in files.items():
        path = paths[name]
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        _checked_path(root, name)
        info = path.stat() if path.exists() else None
        fd, temporary = tempfile.mkstemp(prefix=".mobile-first-lot-", dir=path.parent)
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
