"""Company-scoped adapters for the original recipe templates and PDF manuals.

The original forms, recipe parser and extracted save bodies stay authoritative.
No account/role editor, clinical inference, sends or old-PDF deletion. File
rollback is limited to this attempt's unreferenced UUID files, and uncertain
database outcomes keep bytes. ManualRecetaForm keeps its original 20 MiB limit.
"""

from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404

from clinica import views as original
from clinica.forms import ManualRecetaForm, PlantillaRecetaForm, productos_disponibles_receta
from clinica.mobile_recipe_templates import permiso_plantillas_app
from clinica.models import ManualReceta, PlantillaReceta, PlantillaRecetaDetalle
from core.access import manuales_pdf_habilitados
from core.audit_context import audit_scope
from core.read_only_permissions import rol_solo_lectura
from . import administration, documents, mutations, product_writes, queries, recipes, workspace_contract, write_forms
from .errors import APIError


TITLES = {'recipe_templates': 'Plantillas de recetas', 'manuals': 'Administrar manuales PDF'}
TEMPLATE_FIELDS = ('nombre', 'diagnostico', 'indicaciones_generales', 'observaciones', 'activa')
MANUAL_FIELDS = ('titulo', 'descripcion', 'activo')
FILE_KEY = documents.FILE_FINGERPRINT_KEY


def _allowed(request, feature, *, write=False):
    if feature not in TITLES or not administration._base(request):
        return False
    company = request.empresa_erp
    if not company.tiene_modulo_activo('clinica_medica'):
        return False
    if feature == 'recipe_templates':
        allowed = original._recetas_avanzadas_activas(company) and permiso_plantillas_app(request, company)
    else:
        allowed = manuales_pdf_habilitados(company) and original._puede_administrar_manuales_receta(request.user, company)
    return bool(allowed and (not write or (getattr(settings, 'CLINICA_NATIVE_WRITES_ENABLED', False)
        and not rol_solo_lectura(request.user, company, 'clinica'))))


def permissions(request):
    return {f'workspace_administration_{name}': _allowed(request, name) for name in TITLES}


def catalog(request):
    return [{'family': 'administration', 'feature': name, 'title': title, 'kind': 'collection',
             'can_read': True, 'can_create': _allowed(request, name, write=True), 'can_configure': False}
            for name, title in TITLES.items() if _allowed(request, name)]


def _require(request, feature, patient_id=None, *, write=False):
    if patient_id is not None or not _allowed(request, feature, write=write):
        raise PermissionDenied('No tiene permiso para esta administración clínica en la empresa activa.')
    return request.empresa_erp


def _records(request, feature):
    company = request.empresa_erp
    if feature == 'manuals':
        records = ManualReceta.objects.filter(empresa=company)
        if records.filter(creado_por_id__isnull=False).exclude(creado_por_id__in=get_user_model().objects.values('pk')).exists():
            raise PermissionDenied('El manual contiene un autor inexistente.')
        return records.order_by('titulo', 'pk')
    records = PlantillaReceta.objects.filter(empresa=company)
    details = PlantillaRecetaDetalle.objects.filter(plantilla_id__in=records.values('pk'))
    if (records.filter(creada_por_id__isnull=False).exclude(creada_por_id__in=get_user_model().objects.values('pk')).exists()
        or details.filter(producto_id__isnull=False).exclude(producto_id__in=productos_disponibles_receta(company).values('pk')).exists()):
        raise PermissionDenied('La plantilla contiene una relación fuera de su catálogo autorizado actual.')
    return records.order_by('nombre', 'pk')


def listing(request, feature, *, q='', page=1, page_size=25, patient_id=None):
    _require(request, feature, patient_id)
    q, page, size = queries._parameters(q, page, page_size)
    records = _records(request, feature)
    if q:
        records = records.filter(**{('titulo' if feature == 'manuals' else 'nombre') + '__icontains': q})
    total, start = records.count(), (page - 1) * size
    writable = _allowed(request, feature, write=True)
    items = [{'id': row.pk, 'title': row.titulo if feature == 'manuals' else row.nombre,
              'subtitle': 'Activo' if (row.activo if feature == 'manuals' else row.activa) else 'Inactivo',
              'can_open_detail': True, 'can_edit': writable} for row in records[start:start + size]]
    return {'data': {'title': TITLES[feature], 'items': items, 'can_create': writable},
            'meta': {'page': page, 'page_size': size, 'total': total, 'has_more': start + size < total,
                     'next_page': page + 1 if start + size < total else None}}


def _lines(template):
    details = list(template.detalles.select_related('producto').all()[:recipes.MAX_MEDICATIONS + 1])
    if len(details) > recipes.MAX_MEDICATIONS:
        raise APIError('form_unavailable', 'La plantilla supera las 80 líneas del editor nativo; no se omitió ningún medicamento.', 503)
    return [recipes._line(row) for row in details]


def detail(request, feature, record_id, patient_id=None):
    _require(request, feature, patient_id)
    row = get_object_or_404(_records(request, feature), pk=queries._positive_integer(record_id, maximum=2**63 - 1))
    form = ManualRecetaForm(instance=row, empresa=request.empresa_erp) if feature == 'manuals' else PlantillaRecetaForm(instance=row, empresa=request.empresa_erp)
    sections = [{'title': TITLES[feature], 'fields': administration._read_form_fields(form)}]
    if feature == 'recipe_templates':
        for index, item in enumerate(_lines(row), 1):
            # Bounded sections independent of medication count for shared DTOs.
            if index % 15 == 1:
                sections.append({'title': f'Medicamentos ({(index - 1) // 15 + 1})', 'fields': []})
            sections[-1]['fields'].extend([{'label': f'{index}. {item["nombre"]}', 'value': item['cantidad']},
                {'label': 'Indicaciones', 'value': item['indicaciones']}, {'label': 'Observaciones', 'value': item['observaciones']}])
    return {'id': row.pk, 'title': row.titulo if feature == 'manuals' else row.nombre,
            'sections': sections, 'can_edit': _allowed(request, feature, write=True),
            'actions': [{'action': 'edit', 'label': 'Editar'}] if _allowed(request, feature, write=True) else []}


@dataclass
class _Context:
    company: object
    feature: str
    action: str
    record_id: int | None
    obj: object
    form: object


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False):
    company = _require(request, feature, patient_id, write=True)
    workspace_contract.scope('administration', feature, action, record_id, None)
    if action not in {'create', 'edit'}:
        raise APIError('invalid_request', 'Esta administración no admite configurar cuentas ni acciones globales.')
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError('Administration document save requires atomic boundary')
        company = type(company).objects.select_for_update().get(pk=company.pk)
    records = _records(request, feature)
    obj = get_object_or_404(records.select_for_update() if lock else records, pk=record_id) if record_id else None
    form = ManualRecetaForm(instance=obj, empresa=company) if feature == 'manuals' else PlantillaRecetaForm(instance=obj, empresa=company)
    if obj and feature == 'manuals' and obj.archivo:
        documents._safe_path(obj.archivo, f'clinica/manuales_recetas/empresa_{company.pk}/')
    if obj and feature == 'recipe_templates':
        _lines(obj)
    return _Context(company, feature, action, record_id, obj, form)


def _save_helpers(feature):
    save = getattr(original, '_guardar_manual_receta_formulario' if feature == 'manuals' else '_guardar_plantilla_receta_formulario', None)
    writer = getattr(documents, '_write_one_file', None)
    fingerprint = getattr(documents, '_fingerprint_uploads', None)
    if not callable(save) or (feature == 'manuals' and not (callable(writer) and callable(fingerprint))):
        raise APIError('administration_document_unavailable', 'Este subbloque requiere sus guardados compartidos revisados antes de activarse.', 503)
    return save, writer


def _manual_uploads(required):
    return [{'name': 'archivo', 'label': 'Archivo PDF', 'required': bool(required),
        'max_bytes': ManualRecetaForm.MAX_ARCHIVO_MB * documents.MIB, 'allowed_extensions': ['.pdf'],
        'content_types': ['application/pdf', 'application/x-pdf'], 'media_kind': 'file'}]


def _cleanup_created(created):
    """Keep bytes if an existing/manual reference or transaction doubt remains."""
    unreferenced = []
    for entry in created:
        try:
            if not ManualReceta.objects.filter(archivo=entry[1]).exists():
                unreferenced.append(entry)
        except Exception:
            # A failed reference check is never evidence that a file is ours
            # to delete. The original error is returned; nothing is logged.
            continue
    documents._cleanup(unreferenced)


def _save_template(saver, form, context, user, lines):
    """Original app duplicate handling, outside its failed inner savepoint."""
    try:
        with transaction.atomic():
            return saver(form, lines, context.company, user)
    except IntegrityError:
        duplicate = PlantillaReceta.objects.filter(empresa=context.company, nombre=form.cleaned_data.get('nombre'))
        duplicate = duplicate.exclude(pk=context.obj.pk if context.obj else None)
        if not duplicate.exists():
            raise
        form.add_error('nombre', 'Ya existe una plantilla con este nombre en esta empresa.')
        write_forms.validation_error(form)


def _revision(request, context):
    state = {field.attname: field.value_from_object(context.obj) for field in context.obj._meta.concrete_fields} if context.obj else None
    lines = product_writes._digest(context.obj.detalles.all()) if context.obj and context.feature == 'recipe_templates' else ''
    return mutations.fingerprint({'company': context.company.pk, 'actor': request.user.pk, 'feature': context.feature,
                                  'action': context.action, 'record_id': context.record_id, 'state': state, 'lines': lines})


def prepare(request, feature, action, record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    _save_helpers(feature)  # Fail closed if a shared save primitive is absent.
    revision = _revision(request, context)
    scope = workspace_contract.scope('administration', feature, action, record_id, None)
    key = mutations.issue(request, 'workspace_save', record_id, revision, scope=scope)
    names = MANUAL_FIELDS if feature == 'manuals' else TEMPLATE_FIELDS
    schema = write_forms.form_schema(context.form, [(TITLES[feature], names)], resource_id=record_id,
                                    revision=revision, submission_key=key)
    schema.update(scope=scope, title=TITLES[feature])
    if feature == 'manuals':
        schema.update(uploads=_manual_uploads(not bool(context.obj)), multipart_max_bytes=documents.MAX_MULTIPART_BYTES)
    else:
        schema['recipe'] = {'medications': _lines(context.obj) if context.obj else [], 'max_medications': recipes.MAX_MEDICATIONS,
                            'manual_ids': [], 'catalogue_enabled': productos_disponibles_receta(context.company).exists()}
    return schema


def medication_data(form, fields):
    """Wire normalization only; the existing recipe parser decides medicines."""
    if not isinstance(fields, dict) or set(fields) - {*TEMPLATE_FIELDS, 'medications'}:
        raise APIError('invalid_request', 'La plantilla contiene un campo no editable.')
    data = write_forms.read_values(form, {key: value for key, value in fields.items() if key != 'medications'})
    medications = fields.get('medications')
    if not isinstance(medications, list) or not 1 <= len(medications) <= recipes.MAX_MEDICATIONS:
        raise APIError('invalid_request', 'Agregá entre uno y 80 medicamentos sin omitir líneas existentes.')
    for key in ('medicamento_producto_id', 'medicamento_manual', 'medicamento_cantidad', 'medicamento_indicaciones', 'medicamento_observaciones'):
        data.setlist(key, [])
    for line in medications:
        if not isinstance(line, dict) or set(line) - recipes._LINE_FIELDS:
            raise APIError('invalid_request', 'La línea de medicamento contiene campos no editables.')
        product_id = line.get('producto_id')
        if product_id is not None and not workspace_contract.positive_id(product_id):
            raise APIError('invalid_request', 'El identificador del medicamento no es válido.')
        data.appendlist('medicamento_producto_id', '' if product_id is None else str(product_id))
        for name, target, limit in [('medicamento_manual', 'medicamento_manual', 220), ('cantidad', 'medicamento_cantidad', 100),
            ('indicaciones', 'medicamento_indicaciones', 16000), ('observaciones', 'medicamento_observaciones', 16000)]:
            value = line.get(name, '')
            if not isinstance(value, str) or len(value) > limit or '\x00' in value:
                raise APIError('invalid_request', 'El texto de la línea de medicamento no es válido.')
            data.appendlist(target, value)
    return data


def options(request, feature, action, field, *, record_id=None, patient_id=None, q='', page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id)
    if feature != 'recipe_templates' or field != 'producto':
        raise APIError('invalid_request', 'Este formulario no tiene ese selector.')
    q, page, size = queries._parameters(q, page, page_size)
    rows = productos_disponibles_receta(context.company).order_by('nombre', 'pk')
    if q:
        rows = rows.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
    return queries._page(rows, page, size, 'recipe_template_products', lambda row: {'id': row.pk, 'label': row.nombre})


def submit(request, feature, action, payload, record_id=None, patient_id=None, *, files=None):
    """Save with original validators and the shared atomic native receipt."""
    _context(request, feature, action, record_id, patient_id)
    saver, writer = _save_helpers(feature)
    if not isinstance(payload, dict) or not isinstance(payload.get('fields'), dict) or FILE_KEY in payload['fields']:
        raise APIError('invalid_request', 'Revisá el formulario administrativo.')
    if files:
        # No fallback to implicit ModelForm file writes.
        fingerprint = getattr(documents, '_fingerprint_uploads', None)
        if feature != 'manuals' or not callable(fingerprint):
            raise APIError('administration_document_unavailable', 'Falta la adaptación revisada de archivos de este subbloque.', 503)
        prepared = {**payload, 'fields': {**payload['fields'], FILE_KEY: fingerprint(files, _manual_uploads(False))}}
    else:
        prepared = payload
    created = []

    def save(context, fields):
        fields = {key: value for key, value in fields.items() if key != FILE_KEY}
        if feature == 'recipe_templates':
            data = medication_data(context.form, fields)
            form = PlantillaRecetaForm(data, instance=context.obj, empresa=context.company)
            valid = form.is_valid()
            lines, errors = original._extraer_lineas_receta(data, context.company)
            if not lines:
                errors.append('Agregue al menos un medicamento a la plantilla.')
            for message in errors:
                form.add_error(None, message)
            if not valid or errors:
                write_forms.validation_error(form)
            with audit_scope(user=request.user, reason='Plantilla de receta desde aplicación clínica nativa'):
                return _save_template(saver, form, context, request.user, lines).pk
        data = write_forms.read_values(context.form, fields, allowed_names=MANUAL_FIELDS)
        form = ManualRecetaForm(data, files=files, instance=context.obj, empresa=context.company)
        if not form.is_valid():
            write_forms.validation_error(form)
        record = form.save(commit=False)
        record.empresa = context.company
        if files:
            writer(record, 'archivo', f'clinica/manuales_recetas/empresa_{context.company.pk}/', created)
        with audit_scope(user=request.user, reason='Manual PDF desde aplicación clínica nativa'):
            return saver(form, context.company, request.user).pk

    try:
        return mutations.execute(request, 'workspace_save', record_id, prepared,
            authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
            revision=lambda current: _revision(request, current), save=save,
            scope=workspace_contract.scope('administration', feature, action, record_id, patient_id))
    except Exception:
        # Do not delete any name that could already belong to a committed manual.
        _cleanup_created(created)
        raise
