"""Synthetic selected-company administration; no real accounts or transports."""

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.forms import ProfesionalSaludForm, ServicioClinicoForm
from clinica.models import ProfesionalSalud, ServicioClinico
from core.forms import EmpresaControlForm
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario, UsuarioEmpresaPermiso
from core.mobile_user_permissions import guardar_permisos_locales_app
from crm.forms import ConfiguracionCRMForm
from crm.models import ConfiguracionCRM, OpcionServicioAgenda
from . import administration as api, auth, mutations
from .errors import APIError
from .write_forms import FormErrors


class NativeAdministrationEarlyDenyTests(SimpleTestCase):
    def test_invalid_actor_returns_no_capabilities_without_queries(self):
        for user in (None, SimpleNamespace(is_authenticated=False), SimpleNamespace(is_authenticated=True, is_active=False),
                     SimpleNamespace(is_authenticated=True, is_active=True)):
            request = SimpleNamespace(user=user, empresa_erp=SimpleNamespace(slug='hospital_mia'))
            self.assertFalse(any(api.permissions(request).values()))
            self.assertEqual(api.catalog(request), [])


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, ENABLE_DJANGO_ADMIN=True)
class NativeAdministrationTests(TestCase):
    SLUGS = ('hospital_mia', 'medical_spa', 'luque_aestetic', 'serviciosmedicos')

    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.professionals, cls.services, cls.options = {}, {}, {}, {}
        for slug in cls.SLUGS:
            company = Empresa.objects.create(nombre='Administración ficticia ' + slug, slug=slug, rtn='SYN-' + slug,
                tipo_solucion='clinica', estado_licencia='activa', correo='ficticio@example.test')
            cls.companies[slug] = company
            for code in ('facturacion', 'punto_venta', 'clinica_medica', 'agenda_citas', 'crm_marketing'):
                module, _ = Modulo.objects.get_or_create(codigo=code, defaults={'nombre': 'Módulo ' + code})
                EmpresaModulo.objects.create(empresa=company, modulo=module)
            ConfiguracionAvanzadaEmpresa.objects.create(empresa=company, manuales_pdf_habilitados=True)
            ConfiguracionCRM.objects.create(empresa=company, whatsapp_token='SYNTHETIC-SECRET-NEVER-RETURN', mensaje_cita_confirmacion='Mensaje ficticio anterior')
            cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, nombre='Profesional ficticio ' + slug)
            cls.services[slug] = ServicioClinico.objects.create(empresa=company, nombre='Servicio ficticio ' + slug)
            cls.options[slug] = OpcionServicioAgenda.objects.create(empresa=company, categoria='tratamientos', nombre='Tratamiento ficticio ' + slug)
        cls.company = cls.companies['hospital_mia']
        cls.owner = Usuario.objects.create_user(username='native-admin-super', empresa=cls.company, is_superuser=True, is_staff=True)
        cls.owner.empresas_acceso.add(*cls.companies.values())
        cls.role = RolSistema.objects.create(nombre='Rol clínico ficticio', codigo='native-admin-role', es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, puede_ver_pacientes=True)
        cls.target = Usuario.objects.create_user(username='native-admin-target', empresa=cls.company, rol_sistema=cls.role)
        cls.target.empresas_acceso.add(*cls.companies.values())

    def setUp(self):
        self.serial = 0
        mocked = patch.object(auth, 'authenticate_request', side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug='hospital_mia', actor=None):
        request = RequestFactory().get('/api/clinica/mobile/v1/workspace/administration/', secure=True)
        request.user, request.empresa_erp = actor or self.owner, self.companies[slug]
        session = SessionStore()
        session.update({'clinica_audience': auth.AUDIENCE, 'clinica_user': str(request.user.pk), 'clinica_company': request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, *, admin=False, manage_users=False, staff=False, **flags):
        self.serial += 1
        role = RolSistema.objects.create(nombre='Actor administrativo sintético', codigo=f'native-admin-{self.serial}',
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f'native-admin-actor-{self.serial}', empresa=self.company, rol_sistema=role,
            es_administrador_empresa=admin, puede_administrar_usuarios_clinicos=manage_users, is_staff=staff)
        user.empresas_acceso.add(*self.companies.values())
        return user

    @staticmethod
    def fields(schema):
        return {field['name']: field for section in schema['sections'] for field in section['fields']}

    def payload(self, request, feature, action, fields, record_id=None):
        schema = api.prepare(request, feature, action, record_id)
        return {'fields': fields, 'revision': schema['revision'], 'submission_key': schema['submission_key']}

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by('pk').values()) for model in (
            Empresa, EmpresaModulo, ConfiguracionAvanzadaEmpresa, ConfiguracionCRM, Usuario, RolSistema, UsuarioEmpresaPermiso,
            ProfesionalSalud, ServicioClinico, OpcionServicioAgenda, RegistroAuditoria))

    def test_four_company_reads_and_schema_gets_never_initialize_business_records_or_secrets(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            with CaptureQueriesContext(connection) as captured:
                modules = api.catalog(request)
                self.assertEqual({row['feature'] for row in modules}, set(api.TITLES))
                for feature in ('professionals', 'services', 'agenda_catalog', 'users', 'roles'):
                    result = api.listing(request, feature, page_size=1)
                    self.assertLessEqual(len(result['data']['items']), 1)
                    if result['data']['items']:
                        api.detail(request, feature, result['data']['items'][0]['id'])
                for feature in ('company', 'advanced', 'communication'):
                    detail = api.detail(request, feature, request.empresa_erp.pk)
                    self.assertNotIn('SYNTHETIC-SECRET', str(detail))
                    schema = api.prepare(request, feature, 'configure')
                    self.assertNotIn('whatsapp_token', self.fields(schema))
                for feature in ('professionals', 'services', 'agenda_catalog'):
                    api.prepare(request, feature, 'create')
            self.assertFalse(any(row['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) and
                any(table in row['sql'] for table in ('clinica_', 'crm_', 'core_registroauditoria', 'core_configuracion')) for row in captured))
        self.assertEqual(before, self.snapshot())

    def test_four_company_original_professional_and_service_create_edit_and_replay(self):
        actor = self.actor(puede_configuracion_clinica=True, puede_crear_profesionales_clinicos=True,
            puede_editar_profesionales_clinicos=True, puede_crear_servicios_clinicos=True, puede_editar_servicios_clinicos=True)
        for slug in self.SLUGS:
            request = self.request(slug, actor)
            for feature, model in [('professionals', ProfesionalSalud), ('services', ServicioClinico)]:
                fields = {'nombre': 'Registro nativo ficticio ' + slug, 'activo': True}
                if feature == 'services':
                    fields.update(categoria='consulta', duracion_minutos='45', precio_referencia='125.50')
                body = self.payload(request, feature, 'create', fields)
                result = api.submit(request, feature, 'create', body)
                self.assertEqual(api.submit(request, feature, 'create', body), result)
                row = model.objects.get(pk=result['id'])
                self.assertEqual(row.empresa_id, self.companies[slug].pk)
                body = self.payload(request, feature, 'edit', {'nombre': 'Nombre actualizado ficticio'}, row.pk)
                api.submit(request, feature, 'edit', body, row.pk)
                row.refresh_from_db()
                self.assertEqual(row.nombre, 'Nombre actualizado ficticio')

    def test_agenda_catalog_reuses_normalization_duplicate_and_explicit_activity(self):
        request = self.request()
        body = self.payload(request, 'agenda_catalog', 'create', {'nombre': '  Tratamiento   nuevo  '})
        result = api.submit(request, 'agenda_catalog', 'create', body)
        option = OpcionServicioAgenda.objects.get(pk=result['id'])
        self.assertEqual(option.nombre, 'Tratamiento nuevo')
        for value in ('AB', 'tratamiento NUEVO'):
            with self.assertRaises(FormErrors):
                api.submit(request, 'agenda_catalog', 'create', self.payload(request, 'agenda_catalog', 'create', {'nombre': value}))
        api.submit(request, 'agenda_catalog', 'edit', self.payload(request, 'agenda_catalog', 'edit', {'activo': False}, option.pk), option.pk)
        option.refresh_from_db()
        self.assertFalse(option.activo)

    def test_v3_action_and_readonly_intersections_do_not_expand_rights(self):
        reader = self.actor(puede_configuracion_clinica=True)
        request = self.request(actor=reader)
        self.assertTrue(api.listing(request, 'professionals')['data']['items'])
        for feature in ('professionals', 'services'):
            with self.assertRaises(PermissionDenied):
                api.prepare(request, feature, 'create')
        creator = self.actor(puede_configuracion_clinica=True, puede_crear_profesionales_clinicos=True)
        self.assertTrue(api.prepare(self.request(actor=creator), 'professionals', 'create')['sections'])
        with self.assertRaises(PermissionDenied):
            api.prepare(self.request(actor=creator), 'professionals', 'edit', self.professionals['hospital_mia'].pk)
        readonly = self.actor(puede_configuracion_clinica=True, puede_crear_profesionales_clinicos=True, solo_lectura_clinica=True)
        with self.assertRaises(PermissionDenied):
            api.prepare(self.request(actor=readonly), 'professionals', 'create')

    def test_company_is_superuser_only_contact_fields_and_files_preserve_fiscal_identity(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            fields = self.fields(api.prepare(request, 'company', 'configure'))
            self.assertEqual({name for name, field in fields.items() if not field['read_only']}, api.COMPANY_EDITABLE)
            before = Empresa.objects.get(pk=request.empresa_erp.pk)
            api.submit(request, 'company', 'configure', self.payload(request, 'company', 'configure', {'telefono': '5550001'}))
            after = Empresa.objects.get(pk=before.pk)
            self.assertEqual(after.telefono, '5550001')
            for name in ('slug', 'tipo_solucion', 'rtn', 'estado_licencia', 'activa', 'logo', 'plan_comercial_id', 'condiciones_pago'):
                self.assertEqual(getattr(before, name), getattr(after, name))
            with self.assertRaises(APIError):
                api.submit(request, 'company', 'configure', self.payload(request, 'company', 'configure', {'rtn': 'CHANGED'}))
        with self.assertRaises(PermissionDenied):
            api.prepare(self.request(actor=self.actor(admin=True)), 'company', 'configure')

    def test_company_contact_save_does_not_initialize_configuration_or_reactivate_modules(self):
        ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.company).delete()
        EmpresaModulo.objects.filter(empresa=self.company, modulo__codigo='punto_venta').update(activo=False)
        before = list(EmpresaModulo.objects.filter(empresa=self.company).order_by('pk').values())
        request = self.request()
        api.submit(request, 'company', 'configure', self.payload(request, 'company', 'configure', {'correo': 'nuevo@example.test'}))
        self.assertFalse(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.company).exists())
        self.assertEqual(list(EmpresaModulo.objects.filter(empresa=self.company).order_by('pk').values()), before)

    def test_crm_original_form_preserves_secret_and_never_sends_or_connects(self):
        request = self.request(actor=self.actor(puede_configuracion_crm=True))
        before = ConfiguracionCRM.objects.get(empresa=self.company)
        with patch('crm.views.enviar_documento_whatsapp', create=True, side_effect=AssertionError('No transport')):
            body = self.payload(request, 'communication', 'configure', {'mensaje_cita_confirmacion': 'Mensaje nativo ficticio'})
            api.submit(request, 'communication', 'configure', body)
        after = ConfiguracionCRM.objects.get(pk=before.pk)
        self.assertEqual(after.mensaje_cita_confirmacion, 'Mensaje nativo ficticio')
        self.assertEqual(after.whatsapp_token, before.whatsapp_token)
        with self.assertRaises(APIError):
            api.submit(request, 'communication', 'configure', self.payload(request, 'communication', 'configure', {'whatsapp_token': 'forbidden'}))

    def test_advanced_uses_django_permissions_and_preserves_fiscal_fields(self):
        actor = self.actor(staff=True)
        actor.user_permissions.add(*Permission.objects.filter(codename__in=['view_configuracionavanzadaempresa', 'change_configuracionavanzadaempresa']))
        request = self.request(actor=actor)
        schema = api.prepare(request, 'advanced', 'configure')
        fields = self.fields(schema)
        for name in api.ADVANCED_PROTECTED:
            self.assertTrue(fields[name]['read_only'])
        before = ConfiguracionAvanzadaEmpresa.objects.get(empresa=self.company)
        api.submit(request, 'advanced', 'configure', self.payload(request, 'advanced', 'configure', {'manuales_pdf_habilitados': False}))
        after = ConfiguracionAvanzadaEmpresa.objects.get(pk=before.pk)
        self.assertFalse(after.manuales_pdf_habilitados)
        self.assertEqual(after.permite_cai_historico, before.permite_cai_historico)
        with self.assertRaises(PermissionDenied):
            api.prepare(self.request(actor=self.actor(staff=True)), 'advanced', 'configure')

    def test_user_assignment_is_local_and_does_not_edit_accounts_or_global_roles(self):
        actor = self.actor(manage_users=True)
        request = self.request(actor=actor)
        second = RolSistema.objects.create(nombre='Rol alternativo ficticio', codigo='native-admin-second', es_rol_clinico=True)
        previous = Usuario.objects.get(pk=self.target.pk)
        schema = api.prepare(request, 'users', 'edit', self.target.pk)
        self.assertEqual(schema['subject'], {'id': schema['scope']['record_id'], 'title': self.target.username})
        self.assertEqual(set(schema['subject']), {'id', 'title'})
        body = self.payload(request, 'users', 'edit', {'rol_sistema': str(second.pk)}, self.target.pk)
        api.submit(request, 'users', 'edit', body, self.target.pk)
        self.assertEqual(api.submit(request, 'users', 'edit', body, self.target.pk)['id'], self.target.pk)
        self.assertEqual(UsuarioEmpresaPermiso.objects.get(usuario=self.target, empresa=self.company).rol_sistema_id, second.pk)
        current = Usuario.objects.get(pk=previous.pk)
        self.assertEqual(current.rol_sistema_id, previous.rol_sistema_id)
        self.assertEqual(current.is_active, previous.is_active)
        self.assertFalse(UsuarioEmpresaPermiso.objects.filter(usuario=self.target).exclude(empresa=self.company).exists())
        with self.assertRaises((APIError, PermissionDenied)):
            api.prepare(request, 'users', 'create')

    def test_local_permission_editor_preserves_other_companies_global_role_and_independent_admin(self):
        request = self.request(actor=self.actor(admin=True, manage_users=True))
        original = RolSistema.objects.get(pk=self.role.pk)
        Usuario.objects.filter(pk=self.target.pk).update(first_name='  Persona', last_name='ficticia  ')
        schema = api.prepare(request, 'users', 'configure', self.target.pk)
        self.assertEqual(schema['subject'], {'id': schema['scope']['record_id'], 'title': 'Persona ficticia'})
        fields = self.fields(schema)
        all_choices = {choice['value'] for field in fields.values() for choice in field['choices']}
        self.assertEqual(all_choices, set(api.TODOS_LOS_PERMISOS_CLINICOS))
        self.assertTrue(all(len(field['choices']) <= 80 for field in fields.values()))
        name = next(name for name, field in fields.items() if any(choice['value'] == 'puede_crear_pacientes' for choice in field['choices']))
        values = fields[name]['value'] + ['puede_crear_pacientes']
        body = {'fields': {name: values}, 'revision': schema['revision'], 'submission_key': schema['submission_key']}
        with patch.object(api, 'guardar_permisos_locales_app', wraps=guardar_permisos_locales_app) as canonical:
            api.submit(request, 'users', 'configure', body, self.target.pk)
        canonical.assert_called_once()
        selected = Usuario.objects.get(pk=self.target.pk).rol_para_empresa(self.company)
        self.assertTrue(selected.puede_crear_pacientes)
        self.assertTrue(selected.puede_ver_calendario)
        self.assertFalse(RolSistema.objects.get(pk=original.pk).puede_crear_pacientes)
        for slug in self.SLUGS[1:]:
            self.assertEqual(Usuario.objects.get(pk=self.target.pk).rol_para_empresa(self.companies[slug]).pk, original.pk)
        self.assertTrue(Usuario.objects.get(pk=request.user.pk).es_administrador_empresa)

    def test_scope_quarantine_revisions_revocation_and_receipt_failure_fail_closed(self):
        request = self.request()
        record = self.professionals['hospital_mia']
        body = self.payload(request, 'professionals', 'edit', {'nombre': 'Sin sobrescribir'}, record.pk)
        ProfesionalSalud.objects.filter(pk=record.pk).update(nombre='Cambio concurrente')
        with self.assertRaises(APIError) as conflict:
            api.submit(request, 'professionals', 'edit', body, record.pk)
        self.assertEqual(conflict.exception.status, 409)
        with self.assertRaises(Http404):
            api.prepare(request, 'professionals', 'edit', self.professionals['medical_spa'].pk)
        with self.assertRaises(APIError):
            api.prepare(request, 'professionals', 'create', patient_id=1)
        body = self.payload(request, 'professionals', 'create', {'nombre': 'Debe revertirse'})
        before = self.snapshot()
        with patch.object(mutations, '_store', side_effect=RuntimeError('synthetic receipt failure')):
            with self.assertRaises(RuntimeError):
                api.submit(request, 'professionals', 'create', body)
        self.assertEqual(before, self.snapshot())
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            with self.assertRaises(PermissionDenied):
                api.submit(request, 'professionals', 'create', body)

    def test_readonly_roles_are_explained_without_global_or_foreign_account_editor(self):
        request = self.request(actor=self.actor(manage_users=True))
        detail = api.detail(request, 'roles', self.role.pk)
        self.assertFalse(detail['can_edit'])
        self.assertTrue(any('Consultar el calendario' in str(section) for section in detail['sections']))
        with self.assertRaises(APIError):
            api.prepare(request, 'roles', 'edit', self.role.pk)
        with self.assertRaises(Http404):
            api.detail(request, 'users', self.owner.pk)
