"""Selected-company administrative adapters; no global account/role editor.

Existing forms, permission helpers, role descriptions and local-snapshot save
remain authoritative. GET never initializes catalogues or configuration. Secrets
and files are omitted, fiscal/licence/module identity fields are preserved.
"""

from dataclasses import dataclass
from types import SimpleNamespace

from django import forms
from django.conf import settings
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags

from clinica.forms import ProfesionalSaludForm, ServicioClinicoForm
from clinica.mobile_configuration import config_disponible_app, validar_profesionales_app
from clinica.mobile_agenda_catalog import catalogo_agenda_disponible_app, validar_relaciones_catalogo_agenda_app
from clinica.models import ProfesionalSalud, ServicioClinico
from clinica.views import _guardar_catalogo_configuracion_formulario, _validar_nombre_catalogo_agenda
from core.access import interfaz_clinica_activa, permiso_clinica_desde_ruta
from core.audit_context import audit_scope
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, PERMISOS_CLINICOS, TODOS_LOS_PERMISOS_CLINICOS, permiso_clinica_granular, rol_acciones_v3, rol_clinico_granular
from core.clinical_role_details import DESCRIPCIONES_PERMISOS, detalle_rol_clinico
from core.forms import EmpresaControlForm
from core.mobile_advanced_configuration import configuracion_avanzada_disponible_app, _validar_modulos
from core.mobile_company import configuracion_empresa_disponible_app, validar_relaciones_empresa_app
from core.mobile_user_permissions import _estado, _digest, guardar_permisos_locales_app, permisos_usuario_editables_app
from core.mobile_users import usuarios_disponibles_app, validar_usuarios_app
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, RolSistema, Usuario, UsuarioEmpresaPermiso
from core.read_only_permissions import rol_solo_lectura
from core.views import _usuarios_operativos_de_empresa
from crm.forms import ConfiguracionCRMForm
from crm.mobile_crm_configuration import SECCIONES_CRM_APP, adaptar_formulario_crm_app, configuracion_crm_disponible_app
from crm.models import ConfiguracionCRM, OpcionServicioAgenda
from . import mutations, queries, workspace_contract, write_forms
from .errors import APIError


TITLES = {'clinical': 'Configuración clínica', 'professionals': 'Profesionales', 'services': 'Servicios clínicos',
          'agenda_catalog': 'Catálogo de tratamientos de agenda', 'users': 'Usuarios y permisos', 'roles': 'Roles clínicos',
          'company': 'Configuración de empresa', 'advanced': 'Opciones avanzadas', 'communication': 'Agenda y comunicación'}
SINGLETONS = {'company', 'advanced', 'communication'}
COMPANY_EDITABLE = frozenset({'nombre', 'correo', 'telefono', 'sitio_web', 'direccion', 'ciudad', 'departamento', 'pais', 'slogan'})
ADVANCED_PROTECTED = frozenset({'empresa', 'usa_cierre_caja', 'usa_pagos_mixtos', 'usa_reporte_bancos',
                              'permite_cai_historico', 'permite_plantilla_factura_independiente'})
ADVANCED_EDITABLE = frozenset({'usa_inventario_farmaceutico', 'usa_control_lotes_fefo', 'manuales_pdf_habilitados',
    'usa_bodegas_internas', 'ventas_solo_desde_vitrina', 'modulos_adicionales_visibles_clinica', 'bodega_venta_predeterminada', 'notas'})


def _base(request):
    user, company = getattr(request, 'user', None), getattr(request, 'empresa_erp', None)
    return bool(user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', False)
        and not getattr(user, 'retirado_control', False) and callable(getattr(user, 'puede_acceder_empresa', None))
        and company and company.slug in EMPRESAS_CLINICAS_CON_ROLES
        and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa))


def _clinical_route(request, feature, action=None):
    user, company = request.user, request.empresa_erp
    if user.is_superuser or user.es_administrador_empresa:
        return True
    route = {'professionals': 'profesionales', 'services': 'servicios'}[feature]
    if action == 'edit':
        route += '/1/editar'
    method = 'POST' if action else 'GET'
    role, v3 = rol_clinico_granular(user, company), bool(rol_acciones_v3(user, company))
    permission = (permiso_clinica_granular(route, method, v3=v3) if role else permiso_clinica_desde_ruta(route))
    return bool(permission and user.tiene_permiso_erp(permission, company))


def _caps(request, feature):
    if feature not in TITLES:
        raise APIError('invalid_request', 'Esta función administrativa no está disponible.')
    if not _base(request):
        return False, False, False
    company, user = request.empresa_erp, request.user
    writing = bool(getattr(settings, 'CLINICA_NATIVE_WRITES_ENABLED', False))
    if feature == 'clinical':
        return config_disponible_app(request, company)['hub'], False, False
    if feature in {'professionals', 'services'}:
        original = 'profesionales' if feature == 'professionals' else 'servicios'
        flags = config_disponible_app(request, company)
        writable = writing and not rol_solo_lectura(user, company, 'clinica')
        return (bool(flags[original] and _clinical_route(request, feature)),
                bool(writable and flags[original] and _clinical_route(request, feature, 'create')),
                bool(writable and flags['editar_' + original] and _clinical_route(request, feature, 'edit')))
    if feature == 'agenda_catalog':
        flags = catalogo_agenda_disponible_app(request, company)
        return flags['ver'], bool(writing and flags['administrar'] and not rol_solo_lectura(user, company, 'clinica')), bool(writing and flags['administrar'] and not rol_solo_lectura(user, company, 'clinica'))
    if feature in {'users', 'roles'}:
        allowed = usuarios_disponibles_app(request, company)
        return allowed, False, bool(writing and allowed and feature == 'users')
    if feature == 'company':
        allowed = configuracion_empresa_disponible_app(request, company)
        return allowed, False, bool(writing and allowed)
    if feature == 'advanced':
        flags = configuracion_avanzada_disponible_app(request, company)
        existing = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company).exists() if any(flags.values()) else False
        return flags['ver'], False, bool(writing and (flags['editar'] if existing else flags['crear']))
    allowed = configuracion_crm_disponible_app(request, company)
    return allowed, False, bool(writing and allowed and not rol_solo_lectura(user, company, 'crm'))


def catalog(request):
    result = []
    for feature, title in TITLES.items():
        read, create, edit = _caps(request, feature)
        if read or create or edit:
            result.append({'family': 'administration', 'feature': feature, 'title': title,
                'kind': 'singleton' if feature in SINGLETONS else 'collection', 'can_read': read,
                'can_create': create, 'can_configure': edit if feature in SINGLETONS else False})
    return result


def permissions(request):
    flags = {f'workspace_administration_{feature}': any(_caps(request, feature)) for feature in TITLES}
    flags['workspace_administration'] = any(flags.values())
    return flags


def _require(request, feature, action=None):
    read, create, edit = _caps(request, feature)
    if not (create if action == 'create' else edit if action else read):
        raise PermissionDenied('No tiene permiso para esta función administrativa en la empresa activa.')
    return request.empresa_erp


def _records(request, feature):
    company = request.empresa_erp
    if feature == 'professionals':
        records = ProfesionalSalud.objects.filter(empresa=company)
        validar_profesionales_app(records)
        return records.order_by('nombre', 'pk')
    if feature == 'services':
        return ServicioClinico.objects.filter(empresa=company).order_by('nombre', 'pk')
    if feature == 'agenda_catalog':
        validar_relaciones_catalogo_agenda_app(company)
        return OpcionServicioAgenda.objects.filter(empresa=company, categoria='tratamientos').order_by('orden', 'nombre', 'pk')
    if feature == 'roles':
        return RolSistema.objects.filter(es_rol_clinico=True).order_by('nombre', 'pk')
    if feature == 'users':
        validar_usuarios_app(company)
        return _usuarios_operativos_de_empresa(company).select_related('rol_sistema').prefetch_related(
            Prefetch('permisos_por_empresa', queryset=UsuarioEmpresaPermiso.objects.filter(empresa=company, activo=True).select_related('rol_sistema'),
                     to_attr='native_company_assignments')).order_by('first_name', 'last_name', 'username')
    raise APIError('invalid_request', 'Esta función no tiene un catálogo de registros.')


def _check_patient(patient_id):
    if patient_id is not None:
        raise APIError('invalid_request', 'La administración no admite contexto de paciente.')


def _display_role(user, company):
    """Batch presentation of rol_para_empresa; never an authorization cache."""
    assignments = user.native_company_assignments
    if assignments:
        assignment = assignments[0]
        if assignment.permisos_personalizados is not None:
            from core.user_permissions import rol_desde_permisos_personalizados
            return rol_desde_permisos_personalizados(company, assignment.permisos_personalizados)
        return assignment.rol_sistema
    return user.rol_sistema


def listing(request, feature, *, q='', page=1, page_size=25, patient_id=None):
    _check_patient(patient_id)
    _require(request, feature)
    q, page, size = queries._parameters(q, page, page_size)
    if feature == 'clinical':
        from . import administration_documents
        available = [item for item in catalog(request) if item['feature'] != 'clinical'] + administration_documents.catalog(request)
        return {'data': {'title': TITLES[feature], 'items': [], 'features': available, 'can_create': False},
                'meta': {'page': page, 'page_size': size, 'total': 0, 'has_more': False, 'next_page': None}}
    if feature in SINGLETONS:
        data = detail(request, feature, request.empresa_erp.pk)
        return {'data': {'title': TITLES[feature], 'items': [{'id': request.empresa_erp.pk, 'title': TITLES[feature],
                  'subtitle': request.empresa_erp.nombre, 'can_open_detail': True, 'can_edit': data['can_edit']}], 'can_create': False},
                'meta': {'page': 1, 'page_size': size, 'total': 1, 'has_more': False, 'next_page': None}}
    queryset = _records(request, feature)
    if q:
        search = Q(nombre__icontains=q) if feature != 'users' else Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q) | Q(email__icontains=q)
        queryset = queryset.filter(search)
    total, start = queryset.count(), (page - 1) * size
    _, create, edit = _caps(request, feature)
    items = []
    for row in queryset[start:start + size]:
        role = _display_role(row, request.empresa_erp) if feature == 'users' else None
        items.append({'id': row.pk, 'title': (row.get_full_name().strip() or row.username) if feature == 'users' else row.nombre,
                      'subtitle': (role.nombre if role else 'Sin rol') if feature == 'users' else ('Activo' if row.activo else 'Inactivo'),
                      'can_edit': edit, 'can_open_detail': True})
    more = start + size < total
    return {'data': {'title': TITLES[feature], 'items': items, 'can_create': create},
            'meta': {'page': page, 'page_size': size, 'total': total, 'has_more': more, 'next_page': page + 1 if more else None}}


def _role_sections(role):
    data = detalle_rol_clinico(role)
    if data is None:
        return [{'title': 'Rol', 'fields': [{'label': 'Asignación', 'value': 'Sin rol. Las autorizaciones independientes de la cuenta permanecen.'}]}]
    return ([{'title': 'Rol', 'fields': [{'label': 'Estado', 'value': 'Activo' if data['activo'] else 'Inactivo'},
                                       {'label': 'Descripción', 'value': data['descripcion_registrada']}]}]
            + [{'title': group['grupo'], 'fields': [{'label': item['etiqueta'], 'value': item['descripcion']} for item in group['permisos']]} for group in data['grupos']]
            + [{'title': 'Alcance', 'fields': [{'label': 'Importante', 'value': warning} for warning in data['advertencias']]}])


def _read_form_fields(form):
    result = []
    for name, field in form.fields.items():
        if isinstance(field, forms.FileField) or field.widget.is_hidden:
            continue
        value = form[name].value()
        if isinstance(field, forms.MultipleChoiceField):
            labels = dict(field.choices)
            value = ', '.join(str(labels.get(str(item), item)) for item in (value or []))
        elif isinstance(field, forms.ModelChoiceField):
            value = field.queryset.filter(pk=getattr(value, 'pk', value)).first() if value else None
        elif isinstance(field, forms.BooleanField):
            value = 'Sí' if value else 'No'
        elif isinstance(field, forms.ChoiceField):
            value = dict(field.choices).get(value, value)
        result.append({'label': strip_tags(str(field.label or name)), 'value': str(value) if value is not None else ''})
    return result


def detail(request, feature, record_id, patient_id=None):
    _check_patient(patient_id)
    _require(request, feature)
    pk = queries._positive_integer(record_id, maximum=2**63 - 1)
    _, _, editable = _caps(request, feature)
    actions = []
    if feature in SINGLETONS:
        if pk != request.empresa_erp.pk:
            raise PermissionDenied('La empresa de este registro no coincide.')
        context = _context(request, feature, 'configure', authorize=False)
        sections = _read_form_fields(context.form)
        if editable:
            actions.append({'action': 'configure', 'label': 'Configurar'})
        return {'id': pk, 'title': TITLES[feature], 'sections': [{'title': TITLES[feature], 'fields': sections}], 'can_edit': editable, 'actions': actions}
    row = get_object_or_404(_records(request, feature), pk=pk)
    if feature == 'roles':
        sections = _role_sections(row)
    elif feature == 'users':
        role = _display_role(row, request.empresa_erp)
        sections = _role_sections(role)
        sections.insert(0, {'title': 'Usuario de esta empresa', 'fields': [
            {'label': 'Estado', 'value': 'Activo' if row.is_active else 'Inactivo'},
            {'label': 'Administración independiente', 'value': 'Sí; no se modifica desde esta pantalla.' if row.es_administrador_empresa else 'No'}]})
        if editable:
            actions.append({'action': 'edit', 'label': 'Asignar rol en esta empresa'})
            if permisos_usuario_editables_app(request, request.empresa_erp, role):
                actions.append({'action': 'configure', 'label': 'Editar permisos en esta empresa'})
    else:
        form = ProfesionalSaludForm(instance=row, empresa=request.empresa_erp) if feature == 'professionals' else ServicioClinicoForm(instance=row, empresa=request.empresa_erp) if feature == 'services' else _AgendaForm(company=request.empresa_erp, instance=row)
        sections = [{'title': TITLES[feature], 'fields': _read_form_fields(form)}]
        if editable:
            actions.append({'action': 'edit', 'label': 'Editar'})
    return {'id': row.pk, 'title': (row.get_full_name().strip() or row.username) if feature == 'users' else row.nombre,
            'sections': sections, 'can_edit': editable, 'actions': actions}


class _AgendaForm(forms.Form):
    nombre = forms.CharField(label='Nombre del tratamiento', help_text='Nombre original de 3 a 180 caracteres.')
    activo = forms.BooleanField(label='Activo', required=False, initial=True)

    def __init__(self, *args, company, instance=None, **kwargs):
        self.company, self.instance = company, instance
        super().__init__(*args, **kwargs)
        if instance:
            self.initial.update(nombre=instance.nombre, activo=instance.activo)
        else:
            self.fields.pop('activo')

    def clean_nombre(self):
        value, error = _validar_nombre_catalogo_agenda(self.company, self.cleaned_data['nombre'], self.instance.pk if self.instance else None)
        if error:
            raise forms.ValidationError('Escriba un nombre de tratamiento entre 3 y 180 caracteres.' if error == 'length' else 'Ese tratamiento ya existe en el catálogo de citas.')
        return value


class _PermissionForm(forms.Form):
    def __init__(self, *args, role, **kwargs):
        super().__init__(*args, **kwargs)
        self.permission_groups = []
        for index, (title, choices) in enumerate(PERMISOS_CLINICOS):
            for offset in range(0, len(choices), 80):
                key = f'permissions_{index}_{offset // 80}'
                group = choices[offset:offset + 80]
                self.fields[key] = forms.MultipleChoiceField(label=title, required=False,
                    choices=[(name, label + ' — ' + DESCRIPCIONES_PERMISOS.get(name, 'Sólo habilita esta acción; conserva los demás controles.')) for name, label in group],
                    initial=[name for name, _ in group if getattr(role, name, False)])
                self.permission_groups.append((title, [key]))


@dataclass
class _Context:
    feature: str
    action: str
    record_id: int | None
    company: Empresa
    obj: object
    form: forms.Form
    assignment: object = None
    role: object = None
    administrator: object = None


def _transport_multiple_choices(form):
    """Presentation only; POST is still validated by the original ModelForm.

    ModelMultipleChoiceField inherits ModelChoiceField, not MultipleChoiceField.
    Adapt just these new admin schemas without changing existing API parsers.
    """
    for name, field in list(form.fields.items()):
        if not isinstance(field, forms.ModelMultipleChoiceField):
            continue
        values = form[name].value() or []
        if len(values) > 80 or field.queryset.count() > 500:
            raise APIError('form_unavailable', 'Este catálogo supera el límite de edición nativa. No se omitió ninguna opción.', 503)
        initial = [str(getattr(item, 'pk', item)) for item in values]
        form.fields[name] = forms.MultipleChoiceField(label=field.label, required=field.required,
            help_text=field.help_text, disabled=field.disabled,
            choices=[(str(row.pk), str(field.label_from_instance(row))) for row in field.queryset], initial=initial)
        form.initial[name] = initial
        form._bound_fields_cache.pop(name, None)
    return form


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False, authorize=True):
    _check_patient(patient_id)
    workspace_contract.scope('administration', feature, action, record_id, None)
    if authorize:
        _require(request, feature, action)
    if (feature in SINGLETONS and (action != 'configure' or record_id is not None)
            or feature not in SINGLETONS and feature != 'users' and action not in {'create', 'edit'}
            or feature == 'users' and (action not in {'edit', 'configure'} or record_id is None)):
        raise APIError('invalid_request', 'La acción no coincide con este formulario.')
    company, obj, assignment, role, administrator = request.empresa_erp, None, None, None, None
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError('Administrative save requires atomic boundary')
        # User editor preserves the original sorted user-lock order. Do not
        # introduce a company FOR UPDATE ahead of those shared audit references.
        company = Empresa.objects.get(pk=company.pk) if feature == 'users' else Empresa.objects.select_for_update().get(pk=company.pk)
    if feature in {'professionals', 'services', 'agenda_catalog'}:
        records = _records(request, feature)
        if record_id is not None:
            obj = get_object_or_404(records.select_for_update() if lock else records, pk=record_id)
        form = ProfesionalSaludForm(empresa=company, instance=obj) if feature == 'professionals' else ServicioClinicoForm(empresa=company, instance=obj) if feature == 'services' else _AgendaForm(company=company, instance=obj)
    elif feature == 'users':
        validar_usuarios_app(company, record_id)
        obj = get_object_or_404(_usuarios_operativos_de_empresa(company), pk=record_id)
        if lock:
            locked = {row.pk: row for row in Usuario.objects.select_for_update().filter(pk__in={request.user.pk, obj.pk}).order_by('pk')}
            if not usuarios_disponibles_app(SimpleNamespace(user=locked[request.user.pk]), company):
                raise PermissionDenied('Ya no puede administrar este equipo.')
            obj = locked[obj.pk]
            if not _usuarios_operativos_de_empresa(company).filter(pk=obj.pk).exists():
                raise PermissionDenied('El usuario ya no pertenece al equipo de esta empresa.')
        assignment, role = _estado(obj, company, bloquear=lock)
        if action == 'configure':
            if not permisos_usuario_editables_app(request, company, role):
                raise PermissionDenied('Sólo se editan permisos de un rol clínico granular activo.')
            form = _PermissionForm(role=role)
        else:
            form = forms.Form()
            form.fields['rol_sistema'] = forms.ModelChoiceField(label='Rol de esta empresa', required=False,
                queryset=RolSistema.objects.filter(es_rol_clinico=True).order_by('nombre', 'pk'), initial=role.pk if role else None)
    elif feature == 'company':
        validar_relaciones_empresa_app(request, company)
        obj = company
        form = EmpresaControlForm(instance=company, inicializar_configuracion=False)
        for name, field in form.fields.items():
            if name not in COMPANY_EDITABLE:
                field.disabled = True
    elif feature == 'advanced':
        records = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company)
        obj = (records.select_for_update() if lock else records).first()
        if obj:
            _validar_modulos(obj.pk)
        administrator = admin.site.get_model_admin(ConfiguracionAvanzadaEmpresa)
        # Django strips change fields for a view-only user. The read projection
        # may build the same form without that write-only exclusion; no save is
        # authorized by this branch and every POST rechecks ModelAdmin rights.
        form_type = administrator.get_form(request, obj=obj, change=bool(obj) and authorize)
        form = form_type(instance=obj or ConfiguracionAvanzadaEmpresa(empresa=company))
        form.initial['empresa'] = company.pk
        form.fields['empresa'].queryset = Empresa.objects.filter(pk=company.pk)
        if set(form.fields) - (ADVANCED_PROTECTED | ADVANCED_EDITABLE):
            raise APIError('form_unavailable', 'La configuración contiene campos que requieren una revisión antes de adaptarlos.', 503)
        for name, field in form.fields.items():
            if name not in ADVANCED_EDITABLE:
                field.disabled = True
    elif feature == 'communication':
        records = ConfiguracionCRM.objects.filter(empresa=company)
        obj = (records.select_for_update() if lock else records).first()
        form = adaptar_formulario_crm_app(ConfiguracionCRMForm(instance=obj or ConfiguracionCRM(empresa=company)))
    else:
        raise PermissionDenied('Esta función es sólo de lectura.')
    if feature in {'company', 'advanced'}:
        _transport_multiple_choices(form)
    return _Context(feature, action, record_id, company, obj, form, assignment, role, administrator)


def _revision(request, context):
    if context.feature == 'users':
        state = _digest(request.user, context.company, context.obj, context.assignment, context.role)
    else:
        state = {field.attname: field.value_from_object(context.obj) for field in context.obj._meta.concrete_fields} if context.obj is not None else None
    related = {}
    if context.feature in {'company', 'advanced'}:
        cfg = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=context.company).first()
        related = {'configuration': list(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=context.company).values()),
                   'visible_modules': list(cfg.modulos_adicionales_visibles_clinica.order_by('pk').values_list('pk', flat=True)) if cfg else [],
                   'modules': list(context.company.empresamodulo_set.order_by('pk').values())}
    return mutations.fingerprint({'feature': context.feature, 'action': context.action, 'company': context.company.pk,
        'actor': request.user.pk, 'record': context.record_id, 'state': state, 'related': related})


def prepare(request, feature, action, record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    revision = _revision(request, context)
    scope = workspace_contract.scope('administration', feature, action, record_id, None)
    grant = mutations.issue(request, 'workspace_save', record_id, revision, scope=scope)
    sections = context.form.permission_groups if feature == 'users' and action == 'configure' else SECCIONES_CRM_APP if feature == 'communication' else [(TITLES[feature], list(context.form.fields))]
    schema = write_forms.form_schema(context.form, sections, resource_id=record_id, revision=revision, submission_key=grant, exact_decimal_types=True)
    schema['scope'] = scope
    if feature == 'users':
        if context.obj.pk != scope['record_id']:
            raise APIError('form_unavailable', 'El usuario no coincide con este formulario.', 503)
        schema['subject'] = {'id': context.obj.pk, 'title': context.obj.get_full_name().strip() or context.obj.username}
    schema['title'] = TITLES[feature]
    schema['submit_confirmation'] = {'always': True, 'title': 'Confirmar cambio administrativo',
        'message': f'Este cambio corresponde únicamente a {context.company.nombre}. No modifica cuentas, roles compartidos ni otras empresas.',
        'confirm_label': 'Guardar en esta empresa'}
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, q='', page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id)
    selected = context.form.fields.get(field)
    if not isinstance(selected, forms.ModelChoiceField) or selected.disabled:
        raise APIError('invalid_request', 'Este selector no está disponible.')
    q, page, size = queries._parameters(q, page, page_size)
    queryset = selected.queryset
    if q:
        queryset = queryset.filter(nombre__icontains=q)
    total, start = queryset.count(), (page - 1) * size
    items = [{'id': row.pk, 'label': strip_tags(str(selected.label_from_instance(row)))} for row in queryset[start:start + size]]
    more = start + size < total
    return {'data': {'items': items}, 'meta': {'page': page, 'page_size': size, 'total': total, 'has_more': more, 'next_page': page + 1 if more else None}}


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    scope = workspace_contract.scope('administration', feature, action, record_id, patient_id)

    def save(context, fields):
        data = write_forms.read_values(context.form, fields)
        if feature in {'professionals', 'services'}:
            form = type(context.form)(data, empresa=context.company, instance=context.obj)
        elif feature == 'agenda_catalog':
            form = _AgendaForm(data, company=context.company, instance=context.obj)
        elif feature == 'users' and action == 'configure':
            form = _PermissionForm(data, role=context.role)
        elif feature == 'users':
            form = forms.Form(data)
            form.fields = context.form.fields
        elif feature == 'company':
            form = EmpresaControlForm(data, instance=context.company, inicializar_configuracion=False)
            for name, field in form.fields.items():
                field.disabled = context.form.fields[name].disabled
        elif feature == 'advanced':
            form = type(context.form)(data, instance=context.form.instance)
            for name, field in form.fields.items():
                field.disabled = context.form.fields[name].disabled
                if name == 'empresa':
                    field.queryset = context.form.fields[name].queryset
                    form.initial[name] = context.company.pk
        else:
            form = adaptar_formulario_crm_app(ConfiguracionCRMForm(data, instance=context.form.instance))
        if not form.is_valid():
            write_forms.validation_error(form)
        with audit_scope(user=request.user, reason='Configuración desde aplicación clínica nativa'):
            if feature in {'professionals', 'services'}:
                result = form.save() if context.obj else _guardar_catalogo_configuracion_formulario(form, context.company)
            elif feature == 'agenda_catalog':
                if context.obj is None:
                    result = OpcionServicioAgenda.objects.create(empresa=context.company, categoria='tratamientos', nombre=form.cleaned_data['nombre'], creado_por=request.user)
                else:
                    result = context.obj
                    result.nombre, result.activo = form.cleaned_data['nombre'], form.cleaned_data['activo']
                    result.save(update_fields=['nombre', 'activo'])
            elif feature == 'users':
                if action == 'configure':
                    active = {name for selected in form.cleaned_data.values() for name in selected}
                    before = {name: bool(getattr(context.role, name)) for name in TODOS_LOS_PERMISOS_CLINICOS}
                    after = {name: name in active for name in TODOS_LOS_PERMISOS_CLINICOS}
                    guardar_permisos_locales_app(request, context.company, context.obj, context.assignment, context.role, before, after)
                else:
                    UsuarioEmpresaPermiso.objects.update_or_create(usuario=context.obj, empresa=context.company,
                        defaults={'rol_sistema': form.cleaned_data['rol_sistema'], 'activo': True, 'permisos_personalizados': None})
                result = context.obj
            elif feature == 'advanced':
                result = form.save(commit=False)
                change = bool(context.obj)
                context.administrator.save_model(request, result, form, change)
                context.administrator.save_related(request, form, [], change)
                if change:
                    context.administrator.log_change(request, result, 'Configuración clínica nativa')
                else:
                    context.administrator.log_addition(request, result, 'Configuración clínica nativa')
            elif feature == 'company':
                # The full ERP Form.save deliberately activates profile modules.
                # A contact-only native edit must not run that broader action.
                result = form.save(commit=False)
                result.save(update_fields=sorted(COMPANY_EDITABLE))
            else:
                result = form.save()
        return result.pk

    return mutations.execute(request, 'workspace_save', record_id, payload,
        authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
        revision=lambda context: _revision(request, context), save=save, scope=scope)
