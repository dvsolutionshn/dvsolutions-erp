"""Explicit QA-overlay real-policy HTTP proof; synthetic in-memory DB/media.

Private device-policy models are imported only in this opt-in integration file.
No deployment records, external sends, real prescriptions or PDF contents.
"""

import base64
from datetime import datetime, timezone as utc_timezone
import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from clinica.models import ManualReceta, PlantillaReceta
from core.models import ConfiguracionAvanzadaEmpresa, Usuario
from facturacion.models import Producto
from . import device_integration_cases as devices, workflow_integration_cases as workflows


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedAdministrationDocumentsIntegrationCases(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=utc_timezone.utc)
    PDF = b'%PDF-1.4\nSYNTHETIC-NATIVE-ADMINISTRATION-QA-ONLY\n%%EOF'
    activate = devices.ApprovedDevicePolicyIntegrationTests.activate
    approve = devices.ApprovedDevicePolicyIntegrationTests.approve
    login = devices.ApprovedDevicePolicyIntegrationTests.login
    get_data = devices.ApprovedDevicePolicyIntegrationTests.get_data
    read = workflows.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflows.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.headers)
    sanitized = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.sanitized)

    @classmethod
    def setUpTestData(cls):
        with patch('django.utils.timezone.now', return_value=cls.NOW):
            devices.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            cls.user.is_superuser = True
            cls.user.save(update_fields=['is_superuser'])
            for company in cls.companies.values():
                ConfiguracionAvanzadaEmpresa.objects.create(empresa=company, manuales_pdf_habilitados=True)
            cls.product = Producto.objects.create(empresa=cls.companies['medical_spa'], nombre='Medicamento sintético catálogo QA',
                codigo='SYN-ADMIN-DOC-001', precio=0)

    def setUp(self):
        temporary = TemporaryDirectory(prefix='native-administration-http-qa-')
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        setting = override_settings(MEDIA_ROOT=temporary.name)
        setting.enable()
        self.addCleanup(setting.disable)
        frozen = patch('django.utils.timezone.now', return_value=self.NOW)
        frozen.start()
        self.addCleanup(frozen.stop)
        for target in ('django.core.mail.EmailMessage.send', 'crm.services.enviar_plantilla_cita_whatsapp'):
            sender = patch(target)
            mocked = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mocked.assert_not_called)

    @staticmethod
    def path(feature, suffix='', *, action=None, record_id=None):
        path = f'workspace/administration/{feature}/' + suffix
        query = []
        if action:
            query.append('action=' + action)
        if record_id:
            query.append('record_id=' + str(record_id))
        return path + ('?' + '&'.join(query) if query else '')

    def form(self, token, feature, action='create', record_id=None, credential=None):
        return self.read(token, self.path(feature, 'form/', action=action, record_id=record_id), credential=credential)

    def post_manual(self, token, schema, fields, *, record_id=None, credential=None, content=None):
        data = {'fields': json.dumps(fields), 'revision': schema['revision'], 'submission_key': schema['submission_key'],
            'archivo': SimpleUploadedFile('synthetic.pdf', self.PDF if content is None else content, content_type='application/pdf')}
        return self.client.post('/api/clinica/mobile/v1/' + self.path('manuals', action='edit' if record_id else 'create', record_id=record_id),
            data, secure=True, **self.headers(token, credential))

    def test_four_companies_http_template_manual_full_body_metadata_and_sanitized_fixture(self):
        corpus = {}
        for slug, company in self.companies.items():
            logged = self.login(company)
            self.assertEqual(logged.status_code, 200, logged.content)
            token = logged.json()['token']
            template_schema = self.form(token, 'recipe_templates')
            fields = {'nombre': 'Plantilla sintética nativa QA', 'diagnostico': 'Diagnóstico ficticio QA',
                'indicaciones_generales': 'Texto sintético sin uso clínico', 'observaciones': 'Observación ficticia QA', 'activa': True,
                'medications': [{'producto_id': None, 'medicamento_manual': 'Medicamento escrito sintético QA',
                    'cantidad': 'Cantidad textual ficticia', 'indicaciones': 'Indicaciones sintéticas QA', 'observaciones': 'Nota sintética QA'}]}
            if slug != 'hospital_mia':
                fields['medications'].append({'producto_id': self.product.pk, 'medicamento_manual': '', 'cantidad': 'Cantidad ficticia catálogo',
                    'indicaciones': 'Texto ficticio catálogo', 'observaciones': ''})
            saved = self.post_json(token, self.path('recipe_templates', action='create'), template_schema['data'], fields)
            self.assertEqual(saved.status_code, 200, saved.content)
            self.assertEqual(self.post_json(token, self.path('recipe_templates', action='create'), template_schema['data'], fields).json(), saved.json())
            template_id = saved.json()['data']['id']
            self.assertEqual(PlantillaReceta.objects.get(pk=template_id).empresa_id, company.pk)
            self.assertEqual(PlantillaReceta.objects.get(pk=template_id).detalles.count(), len(fields['medications']))
            template_edit = self.form(token, 'recipe_templates', 'edit', template_id)
            fields['medications'][0]['observaciones'] = 'Observación modificada sintética QA'
            edited = self.post_json(token, self.path('recipe_templates', action='edit', record_id=template_id), template_edit['data'], fields)
            self.assertEqual(edited.status_code, 200, edited.content)
            self.assertEqual(PlantillaReceta.objects.get(pk=template_id).detalles.first().observaciones, fields['medications'][0]['observaciones'])
            manual_schema = self.form(token, 'manuals')
            self.assertEqual(manual_schema['data']['uploads'][0]['max_bytes'], 20 * 1024 * 1024)
            self.assertEqual(manual_schema['data']['multipart_max_bytes'], 32 * 1024 * 1024)
            manual_fields = {'titulo': 'Manual PDF sintético QA', 'descripcion': 'Texto de pruebas sin datos personales', 'activo': True}
            manual_saved = self.post_manual(token, manual_schema['data'], manual_fields)
            self.assertEqual(manual_saved.status_code, 200, manual_saved.content)
            manual_id = manual_saved.json()['data']['id']
            manual = ManualReceta.objects.get(pk=manual_id)
            first_file = manual.archivo.name
            self.assertEqual((self.media / first_file).read_bytes(), self.PDF)
            replay = self.post_manual(token, manual_schema['data'], manual_fields)
            self.assertEqual(replay.json(), manual_saved.json())
            self.assertEqual(ManualReceta.objects.filter(empresa=company).count(), 1)
            manual_edit = self.form(token, 'manuals', 'edit', manual_id)
            retained = self.post_json(token, self.path('manuals', action='edit', record_id=manual_id), manual_edit['data'], {'descripcion': 'Editado sin sustituir PDF'})
            self.assertEqual(retained.status_code, 200, retained.content)
            manual.refresh_from_db()
            self.assertEqual(manual.archivo.name, first_file)
            vector = {'bootstrap': self.read(token, 'bootstrap/'), 'catalog': self.read(token, 'workspace/'),
                'forms': {'recipe_templates_create': template_schema, 'recipe_templates_edit': self.form(token, 'recipe_templates', 'edit', template_id),
                          'manuals_create': manual_schema, 'manuals_edit': self.form(token, 'manuals', 'edit', manual_id)},
                'lists': {feature: self.read(token, self.path(feature)) for feature in ('recipe_templates', 'manuals')},
                'details': {'recipe_templates': self.read(token, self.path('recipe_templates', f'{template_id}/')),
                            'manuals': self.read(token, self.path('manuals', f'{manual_id}/'))},
                'options': {'recipe_template_products': self.read(token, self.path('recipe_templates', 'options/', action='create') + '&field=producto')},
                'saved': {'recipe_templates': saved.json(), 'manuals': manual_saved.json()}}
            corpus[slug] = self.sanitized(vector)
        if os.environ.get('CLINICA_NATIVE_EXPORT_ADMINISTRATION_DOCUMENTS_WIRE') == '1':
            text = json.dumps(corpus, ensure_ascii=False, separators=(',', ':'))
            self.assertFalse(any(key in text for key in ('"token"', '"password"', '"device_credential"', '"source_device_credential"')))
            print('NATIVE_SYNTHETIC_ADMINISTRATION_DOCUMENTS_WIRE=' + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_manual_real_device_revocation_denies_multipart_and_read(self):
        _, approval, credential = self.approve()
        logged = self.login(device_credential=credential)
        self.assertEqual(logged.status_code, 200, logged.content)
        token = logged.json()['token']
        schema = self.form(token, 'manuals', credential=credential)
        approval.revocado = True
        approval.save(update_fields=['revocado'])
        response = self.post_manual(token, schema['data'], {'titulo': 'No autorizado'}, credential=credential)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(self.get_data(token, self.path('manuals'), credential=credential).status_code, 403)
        self.assertFalse(ManualReceta.objects.exists())
        self.assertFalse(list(self.media.rglob('*.pdf')))

    def test_template_permission_revocation_and_foreign_record_never_write(self):
        logged = self.login()
        self.assertEqual(logged.status_code, 200, logged.content)
        token = logged.json()['token']
        schema = self.form(token, 'recipe_templates')
        foreign = PlantillaReceta.objects.create(empresa=self.companies['medical_spa'], nombre='Plantilla ajena sintética QA')
        self.assertEqual(self.get_data(token, self.path('recipe_templates', 'form/', action='edit', record_id=foreign.pk)).status_code, 404)
        Usuario.objects.filter(pk=self.user.pk).update(is_superuser=False, es_administrador_empresa=False)
        response = self.post_json(token, self.path('recipe_templates', action='create'), schema['data'],
            {'nombre': 'No autorizado', 'medications': [{'producto_id': None, 'medicamento_manual': 'Texto sintético', 'cantidad': '', 'indicaciones': '', 'observaciones': ''}]})
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(PlantillaReceta.objects.count(), 1)
