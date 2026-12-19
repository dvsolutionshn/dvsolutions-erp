"""Opt-in real-policy HTTP contracts for fabricated company administration.

Execute only in the reviewed private-policy QA overlay, SQLite memory and the
NoNetworkRunner. Export contains no bearer, device credential or usable grant.
"""

import base64
from datetime import datetime, timezone as datetime_timezone
import gzip
import json
import os
from unittest.mock import patch

from django.test import TestCase, override_settings

from clinica.models import ProfesionalSalud, ServicioClinico
from core.models import ConfiguracionAvanzadaEmpresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from crm.models import ConfiguracionCRM, OpcionServicioAgenda
from . import device_integration_cases as devices, workflow_integration_cases as workflows


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, ENABLE_DJANGO_ADMIN=True)
class ApprovedNativeAdministrationIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=datetime_timezone.utc)
    activate = devices.ApprovedDevicePolicyIntegrationTests.activate
    approve = devices.ApprovedDevicePolicyIntegrationTests.approve
    login = devices.ApprovedDevicePolicyIntegrationTests.login
    get_data = devices.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.sanitized)
    read = workflows.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflows.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.headers)

    @classmethod
    def setUpTestData(cls):
        with patch('django.utils.timezone.now', return_value=cls.NOW):
            devices.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            cls.role = RolSistema.objects.create(nombre='Rol clínico sintético QA', codigo='native-administration-qa',
                es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                usa_permisos_acciones_v3=True, puede_ver_pacientes=True, puede_ver_calendario=True)
            cls.user.is_superuser, cls.user.is_staff, cls.user.rol_sistema = True, True, cls.role
            cls.user.save(update_fields=['is_superuser', 'is_staff', 'rol_sistema'])
            cls.target = Usuario.objects.create_user(username='native-administration-team', password=cls.password,
                                                     empresa=cls.hospital, rol_sistema=cls.role)
            cls.target.empresas_acceso.add(*cls.companies.values())
            cls.professionals, cls.services = {}, {}
            for slug, company in cls.companies.items():
                for code in ('facturacion', 'punto_venta', 'crm_marketing'):
                    module, _ = Modulo.objects.get_or_create(codigo=code, defaults={'nombre': code})
                    EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={'activo': True})
                ConfiguracionAvanzadaEmpresa.objects.get_or_create(empresa=company)
                ConfiguracionCRM.objects.create(empresa=company, whatsapp_token='SECRET-SYNTHETIC-NEVER-EXPORT')
                cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, nombre='Profesional sintético QA')
                cls.services[slug] = ServicioClinico.objects.create(empresa=company, nombre='Servicio sintético QA')
                OpcionServicioAgenda.objects.create(empresa=company, categoria='tratamientos', nombre='Tratamiento sintético QA')

    def setUp(self):
        frozen = patch('django.utils.timezone.now', return_value=self.NOW)
        frozen.start()
        self.addCleanup(frozen.stop)

    @staticmethod
    def path(feature, suffix=''):
        return f'workspace/administration/{feature}/' + suffix

    def form(self, token, feature, action, record_id=None, credential=None):
        return self.read(token, self.path(feature, f'form/?action={action}' + (f'&record_id={record_id}' if record_id else '')), credential=credential)

    def save(self, token, feature, action, schema, fields, record_id=None, credential=None):
        path = self.path(feature, f'?action={action}' + (f'&record_id={record_id}' if record_id else ''))
        response = self.post_json(token, path, schema['data'], fields, credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_four_companies_http_read_forms_local_permissions_and_sanitized_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            logged = self.login(company)
            self.assertEqual(logged.status_code, 200, logged.content)
            token = logged.json()['token']
            vector = {'bootstrap': self.read(token, 'bootstrap/'), 'catalog': self.read(token, 'workspace/'),
                      'lists': {}, 'details': {}, 'forms': {}, 'options': {}}
            for feature in ('clinical', 'professionals', 'services', 'agenda_catalog', 'users', 'roles', 'company', 'advanced', 'communication'):
                listed = self.read(token, self.path(feature))
                vector['lists'][feature] = listed
                if listed['data']['items']:
                    row_id = self.target.pk if feature == 'users' else self.role.pk if feature == 'roles' else listed['data']['items'][0]['id']
                    vector['details'][feature] = self.read(token, self.path(feature, f'{row_id}/'))
            for feature in ('professionals', 'services', 'agenda_catalog'):
                vector['forms'][feature + '_create'] = self.form(token, feature, 'create')
            for feature in ('company', 'advanced', 'communication'):
                vector['forms'][feature + '_configure'] = self.form(token, feature, 'configure')
            vector['forms']['users_edit'] = self.form(token, 'users', 'edit', self.target.pk)
            vector['forms']['users_configure'] = self.form(token, 'users', 'configure', self.target.pk)
            vector['options']['roles'] = self.read(token, self.path('users', f'options/?action=edit&record_id={self.target.pk}&field=rol_sistema'))
            created = self.save(token, 'professionals', 'create', vector['forms']['professionals_create'], {'nombre': 'Profesional creado nativo QA', 'activo': True})
            created_id = created['data']['id']
            self.assertEqual(ProfesionalSalud.objects.get(pk=created_id).empresa_id, company.pk)
            edit = self.form(token, 'professionals', 'edit', created_id)
            self.save(token, 'professionals', 'edit', edit, {'telefono': '5550101'}, created_id)
            self.save(token, 'company', 'configure', vector['forms']['company_configure'], {'telefono': '5550102'})
            previous_token = ConfiguracionCRM.objects.get(empresa=company).whatsapp_token
            self.save(token, 'communication', 'configure', vector['forms']['communication_configure'], {'mensaje_cita_confirmacion': 'Mensaje ficticio autorizado'})
            self.assertEqual(ConfiguracionCRM.objects.get(empresa=company).whatsapp_token, previous_token)
            # A separate record grant is acquired after every earlier permission
            # change; no stale schema or response can retarget another company.
            schema = self.form(token, 'users', 'configure', self.target.pk)
            field = next(field for section in schema['data']['sections'] for field in section['fields']
                         if any(choice['value'] == 'puede_crear_pacientes' for choice in field.get('choices', [])))
            selected = list(field['value'])
            if 'puede_crear_pacientes' not in selected:
                selected.append('puede_crear_pacientes')
            result = self.save(token, 'users', 'configure', schema, {field['name']: selected}, self.target.pk)
            snapshot_count = RolSistema.objects.count()
            self.assertEqual(self.save(token, 'users', 'configure', schema, {field['name']: selected}, self.target.pk), result)
            self.assertEqual(RolSistema.objects.count(), snapshot_count)
            self.assertTrue(UsuarioEmpresaPermiso.objects.get(usuario=self.target, empresa=company).rol_sistema.puede_crear_pacientes)
            self.assertFalse(RolSistema.objects.get(pk=self.role.pk).puede_crear_pacientes)
            vector['saved'] = created
            sanitized = self.sanitized(vector)
            self.assertNotIn('SECRET-SYNTHETIC', json.dumps(sanitized))
            corpus[slug] = sanitized
        if os.environ.get('CLINICA_NATIVE_EXPORT_ADMINISTRATION_WIRE') == '1':
            text = json.dumps(corpus, ensure_ascii=False, separators=(',', ':'))
            self.assertFalse(any(key in text for key in ('"token"', '"password"', '"device_credential"', '"source_device_credential"')))
            print('NATIVE_SYNTHETIC_ADMINISTRATION_WIRE=' + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_team_scope_and_local_control_do_not_grant_accounts_global_roles_or_company(self):
        company = self.companies['serviciosmedicos']
        manager = Usuario.objects.create_user(username='native-team-manager-qa', password=self.password,
                                             empresa=company, puede_administrar_usuarios_clinicos=True)
        login = self.client.post('/api/clinica/mobile/v1/auth/login/', json.dumps({'company_slug': company.slug,
            'username': manager.username, 'password': self.password}), content_type='application/json', secure=True)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()['token']
        self.assertEqual(self.get_data(token, self.path('roles')).status_code, 200)
        self.assertEqual(self.get_data(token, self.path('company', 'form/?action=configure')).status_code, 403)
        self.assertEqual(self.get_data(token, self.path('advanced', 'form/?action=configure')).status_code, 403)
        self.assertEqual(self.get_data(token, self.path('roles', f'form/?action=edit&record_id={self.role.pk}')).status_code, 400)
        self.assertEqual(self.get_data(token, self.path('users', 'form/?action=create')).status_code, 403)
        foreign = Usuario.objects.create_user(username='native-unrelated-team-qa', empresa=self.hospital)
        self.assertEqual(self.get_data(token, self.path('users', f'{foreign.pk}/')).status_code, 404)

    def test_selected_policy_revocation_blocks_exact_local_receipt_without_new_snapshot(self):
        _, approval, credential = self.approve()
        login = self.login(device_credential=credential)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()['token']
        schema = self.form(token, 'users', 'edit', self.target.pk, credential=credential)
        self.save(token, 'users', 'edit', schema, {'rol_sistema': str(self.role.pk)}, self.target.pk, credential=credential)
        count = (Usuario.objects.count(), RolSistema.objects.count(), UsuarioEmpresaPermiso.objects.count())
        approval.revocado = True
        approval.save(update_fields=['revocado'])
        response = self.post_json(token, self.path('users', f'?action=edit&record_id={self.target.pk}'), schema['data'],
                                  {'rol_sistema': str(self.role.pk)}, credential=credential)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual((Usuario.objects.count(), RolSistema.objects.count(), UsuarioEmpresaPermiso.objects.count()), count)
