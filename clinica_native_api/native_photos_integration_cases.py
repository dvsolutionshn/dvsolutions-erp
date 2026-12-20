"""Explicit QA-overlay HTTP photo proof with synthetic DB, storage and bytes.

Requires the reviewed device-policy QA overlay; never deployment data/media.
The exported corpus contains only fabricated JSON metadata and inert grants.
"""
import base64
from datetime import datetime, timezone as utc_timezone
import gzip
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from clinica.models import Paciente, PacienteFotoEvolucion, ProfesionalSalud, ServicioClinico
from core.models import EmpresaModulo, Modulo, RolSistema, Usuario
from crm.models import CitaCirugiaFoto, CitaCliente, NotificacionCitaWhatsApp
from facturacion.models import (ExistenciaLoteBodega, HistorialCostoRealProducto, InventarioProducto,
    LoteInventario, MovimientoLoteBodega, PerfilFarmaceuticoProducto, Producto)
from . import device_integration_cases as devices, workflow_integration_cases as workflows


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativePhotosIntegrationCases(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=utc_timezone.utc)
    activate = devices.ApprovedDevicePolicyIntegrationTests.activate
    approve = devices.ApprovedDevicePolicyIntegrationTests.approve
    login = devices.ApprovedDevicePolicyIntegrationTests.login
    get_data = devices.ApprovedDevicePolicyIntegrationTests.get_data
    read = workflows.ApprovedNativeWorkflowIntegrationTests.read
    headers = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.headers)
    sanitized = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.sanitized)
    STOCK_MODELS = (InventarioProducto, PerfilFarmaceuticoProducto, LoteInventario,
                    ExistenciaLoteBodega, HistorialCostoRealProducto, MovimientoLoteBodega)
    PARTS = {'product_photos': 'foto', 'patient_photos': 'foto_perfil', 'appointment_photos': 'fotos_cirugia'}

    @classmethod
    def setUpTestData(cls):
        with patch('django.utils.timezone.now', return_value=cls.NOW):
            devices.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            cls.user.is_superuser = True
            cls.user.save(update_fields=['is_superuser'])
            cls.products, cls.patients = {}, {}
            billing, _ = Modulo.objects.get_or_create(codigo='facturacion', defaults={'nombre': 'Facturación sintética QA'})
            for slug, company in cls.companies.items():
                EmpresaModulo.objects.get_or_create(empresa=company, modulo=billing, defaults={'activo': True})
                product = Producto.objects.create(empresa=company, nombre='Producto fotográfico sintético QA',
                    codigo='SYN-PHOTO-' + slug, precio='20.00', costo_real_inventario='5.00')
                cls.products[slug] = product
                cls.patients[slug] = Paciente.objects.get(empresa=company)
                InventarioProducto.objects.create(empresa=company, producto=product, existencias='4.00')
                PerfilFarmaceuticoProducto.objects.create(empresa=company, producto=product, principio_activo='SYNTHETIC-KEEP')
            professional = ProfesionalSalud.objects.create(empresa=cls.hospital, nombre='Dr. Luis Gonzales sintético QA')
            service = ServicioClinico.objects.create(empresa=cls.hospital, nombre='Cirugía sintética QA', categoria='cirugia')
            cls.appointment = CitaCliente.objects.create(empresa=cls.hospital, paciente=cls.patients['hospital_mia'],
                profesional_salud=professional, servicio_clinico=service, fecha_hora=cls.NOW,
                titulo='Cirugía sintética QA', cirugia_detalle='Texto sintético sin uso clínico')

    def setUp(self):
        temporary = TemporaryDirectory(prefix='native-photos-http-qa-')
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        setting = override_settings(MEDIA_ROOT=temporary.name)
        setting.enable()
        self.addCleanup(setting.disable)
        self.storage = FileSystemStorage(location=temporary.name)
        for model, field in ((Paciente, 'foto_perfil'), (Producto, 'foto'), (CitaCirugiaFoto, 'imagen'),
                             (PacienteFotoEvolucion, 'imagen'), (PacienteFotoEvolucion, 'video')):
            mocked = patch.object(model._meta.get_field(field), 'storage', self.storage)
            mocked.start()
            self.addCleanup(mocked.stop)
        frozen = patch('django.utils.timezone.now', return_value=self.NOW)
        frozen.start()
        self.addCleanup(frozen.stop)
        for target in ('django.core.mail.EmailMessage.send', 'crm.views._programar_whatsapp_cita',
                       'crm.views.programar_notificaciones_cita', 'crm.services.enviar_plantilla_cita_whatsapp'):
            sender = patch(target)
            mocked = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mocked.assert_not_called)

    @staticmethod
    def png(color='white'):
        stream = BytesIO()
        Image.new('RGB', (3, 3), color).save(stream, format='PNG')
        return stream.getvalue()

    def upload(self, color='white', body=None):
        return SimpleUploadedFile('synthetic.png', self.png(color) if body is None else body, content_type='image/png')

    def scope(self, feature, slug='hospital_mia'):
        return {'family': 'operations' if feature == 'product_photos' else 'clinical', 'feature': feature,
            'action': 'edit' if feature == 'product_photos' else 'configure',
            'record_id': self.products[slug].pk if feature == 'product_photos' else self.appointment.pk if feature == 'appointment_photos' else None,
            'patient_id': self.patients[slug].pk if feature == 'patient_photos' else None}

    @staticmethod
    def path(scope, suffix='', **query):
        fields = {key: value for key, value in scope.items() if key not in {'family', 'feature'} and value is not None}
        fields.update(query)
        return f'workspace/{scope["family"]}/{scope["feature"]}/' + suffix + '?' + urlencode(fields)

    def form(self, token, scope, credential=None):
        return self.read(token, self.path(scope, 'form/'), credential=credential)

    def post_photo(self, token, scope, schema, *, credential=None, color='white', body=None, fields=None):
        data = {'fields': json.dumps({} if fields is None else fields), 'revision': schema['revision'],
                'submission_key': schema['submission_key'], self.PARTS[scope['feature']]: self.upload(color, body)}
        return self.client.post('/api/clinica/mobile/v1/' + self.path(scope), data, secure=True, **self.headers(token, credential))

    def binary(self, token, scope, *, photo_id=None, head=False, credential=None):
        path = self.path(scope, 'file/', **({'photo_id': photo_id} if photo_id is not None else {}))
        response = self.client.generic('HEAD' if head else 'GET', '/api/clinica/mobile/v1/' + path,
            secure=True, **self.headers(token, credential))
        try:
            self.assertEqual(response.status_code, 200, response.content if not response.streaming else 'Unexpected streaming status')
            self.assertEqual(response['Content-Type'].split(';')[0], 'image/png')
            self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
            self.assertIn('no-store', response['Cache-Control'])
            self.assertNotIn('sessionid', response.cookies)
            self.assertNotIn('clinica/', str(dict(response.headers)))
            self.assertNotIn('productos/', str(dict(response.headers)))
            data = b''.join(response.streaming_content) if response.streaming else response.content
            self.assertEqual(data, b'' if head else self.png())
        finally:
            response.close()

    def listed(self, token, scope):
        response = self.read(token, self.path(scope, page=1, page_size=25))
        self.assertEqual(response['data']['scope'], scope)
        self.assertIsInstance(response['data']['can_upload'], bool)
        self.assertEqual(response['data']['unsupported_count'], 0)
        for row in response['data']['items']:
            self.assertEqual(set(row), {'photo_id', 'extension', 'mime_type', 'size', 'can_view', 'can_share', 'available', 'too_large'})
            self.assertEqual(row['extension'], '.png')
            self.assertEqual(row['mime_type'], 'image/png')
            self.assertEqual(row['size'], len(self.png()))
            self.assertFalse(row['can_share'])
            self.assertTrue(row['available'])
            self.assertTrue(row['can_view'])
            self.assertFalse(row['too_large'])
        self.assertNotIn(str(self.media), json.dumps(response))
        self.assertNotIn('productos/fotos/', json.dumps(response))
        self.assertNotIn('clinica/pacientes/', json.dumps(response))
        return response

    def stock_snapshot(self):
        return [list(model.objects.order_by('pk').values()) for model in self.STOCK_MODELS]

    def evolution_read(self, token, patient, item, expected):
        """The existing clinical annex reader remains valid for original aliases."""
        root = f'patients/{patient.pk}/documents/'
        listing = self.read(token, root + '?kind=evolucion')
        self.assertIn(item.pk, [row['id'] for row in listing['data']['items']])
        detail = self.read(token, root + f'evolucion/{item.pk}/')
        self.assertEqual(detail['data']['patient_id'], patient.pk)
        self.assertTrue(detail['data']['files'][0]['can_view'])
        self.assertTrue(detail['data']['files'][0]['available'])
        wire = json.dumps([listing, detail])
        for path in ('clinica/pacientes/perfil/', 'crm/citas/cirugias/', str(self.media)):
            self.assertNotIn(path, wire)
        response = self.get_data(token, root + f'evolucion/{item.pk}/file/?part=imagen')
        try:
            self.assertEqual(response.status_code, 200, response.content if not response.streaming else 'stream')
            self.assertEqual(response['Content-Type'].split(';')[0], 'image/png')
            self.assertIn('no-store', response['Cache-Control'])
            self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
            self.assertNotIn('sessionid', response.cookies)
            self.assertEqual(b''.join(response.streaming_content) if response.streaming else response.content, expected)
        finally:
            response.close()

    def test_four_companies_real_http_profile_product_and_original_surgery_alias_wire(self):
        corpus = {}
        stock_before = self.stock_snapshot()
        appointment_before = CitaCliente.objects.values().get(pk=self.appointment.pk)
        for slug, company in self.companies.items():
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()['token']
            vector = {'forms': {}, 'lists': {}, 'saved': {}}
            for feature, model, part, obj, prefix in (
                ('product_photos', Producto, 'foto', self.products[slug], 'productos/fotos/'),
                ('patient_photos', Paciente, 'foto_perfil', self.patients[slug], 'clinica/pacientes/perfil/')):
                old = self.storage.save(prefix + 'synthetic-old-' + slug + '.png', self.upload('black'))
                model.objects.filter(pk=obj.pk).update(**{part: old})
                historical = None
                if feature == 'patient_photos':
                    historical = PacienteFotoEvolucion.objects.create(empresa=company, paciente=obj, imagen=old,
                        titulo='Perfil histórico sintético QA', tipo='evolucion', creado_por=self.user)
                header_before = model.objects.values().get(pk=obj.pk)
                scope = self.scope(feature, slug)
                schema = self.form(token, scope)
                self.assertEqual(schema['data']['scope'], scope)
                if feature == 'patient_photos':
                    self.assertEqual(schema['data']['patient'], {'id': obj.pk, 'name': obj.nombre})
                else:
                    self.assertEqual(schema['data']['subject'], {'id': obj.pk, 'title': obj.nombre})
                self.assertEqual(schema['data']['uploads'][0]['max_bytes'], (8 if feature == 'patient_photos' else 30) * 1024 * 1024)
                saved = self.post_photo(token, scope, schema['data'])
                self.assertEqual(saved.status_code, 200, saved.content)
                replay = self.post_photo(token, scope, schema['data'])
                self.assertEqual(replay.status_code, 200, replay.content)
                self.assertEqual(replay.json(), saved.json())
                header_after = model.objects.values().get(pk=obj.pk)
                self.assertEqual({k: v for k, v in header_before.items() if k != part}, {k: v for k, v in header_after.items() if k != part})
                self.assertTrue(self.storage.exists(old))
                self.assertNotEqual(header_after[part], old)
                if feature == 'patient_photos':
                    self.assertEqual(PacienteFotoEvolucion.objects.filter(paciente=obj, empresa=company, imagen=header_after[part]).count(), 1)
                    current = PacienteFotoEvolucion.objects.get(paciente=obj, empresa=company, imagen=header_after[part])
                    self.evolution_read(token, obj, historical, self.png('black'))
                    self.evolution_read(token, obj, current, self.png())
                listed = self.listed(token, scope)
                self.assertEqual(len(listed['data']['items']), 1)
                self.assertIsNone(listed['data']['items'][0]['photo_id'])
                self.binary(token, scope)
                self.binary(token, scope, head=True)
                vector['forms'][feature], vector['lists'][feature], vector['saved'][feature] = schema, listed, saved.json()
            if slug in {'hospital_mia', 'serviciosmedicos'}:
                scope = self.scope('appointment_photos', slug)
                schema = self.form(token, scope)
                saved = self.post_photo(token, scope, schema['data'])
                self.assertEqual(saved.status_code, 200, saved.content)
                self.assertEqual(self.post_photo(token, scope, schema['data']).json(), saved.json())
                listed = self.listed(token, scope)
                photo_id = listed['data']['items'][-1]['photo_id']
                photo = CitaCirugiaFoto.objects.get(pk=photo_id)
                self.assertEqual(photo.empresa_id, self.hospital.pk)
                self.assertTrue(PacienteFotoEvolucion.objects.filter(empresa=self.hospital, paciente=self.appointment.paciente,
                    imagen=photo.imagen.name, tipo='preoperatorio').exists())
                # Shared-calendar photo authorization does not replace the
                # original clinical-history guard. Read in the source clinic.
                source_token = self.login(self.hospital).json()['token']
                evolution = PacienteFotoEvolucion.objects.get(empresa=self.hospital, paciente=self.appointment.paciente,
                    imagen=photo.imagen.name, tipo='preoperatorio')
                self.evolution_read(source_token, self.appointment.paciente, evolution, self.png())
                self.binary(token, scope, photo_id=photo_id)
                self.binary(token, scope, photo_id=photo_id, head=True)
                vector['forms']['appointment_photos'], vector['lists']['appointment_photos'], vector['saved']['appointment_photos'] = schema, listed, saved.json()
                vector['appointment_detail'] = self.read(token, f'agenda/{self.appointment.pk}/')
                self.assertEqual(vector['appointment_detail']['data']['photos']['scope'], scope)
            vector.update(bootstrap=self.read(token, 'bootstrap/'), patient_id=self.patients[slug].pk, product_id=self.products[slug].pk,
                patient_detail=self.read(token, f'patients/{self.patients[slug].pk}/'),
                product_detail=self.read(token, f'products/{self.products[slug].pk}/'))
            self.assertEqual(vector['patient_detail']['data']['photos']['scope'], self.scope('patient_photos', slug))
            self.assertEqual(vector['product_detail']['data']['photos']['scope'], self.scope('product_photos', slug))
            corpus[slug] = self.sanitized(vector)
        self.assertEqual(self.stock_snapshot(), stock_before)
        self.assertEqual(CitaCliente.objects.values().get(pk=self.appointment.pk), appointment_before)
        self.assertEqual(CitaCirugiaFoto.objects.count(), 2)
        self.assertEqual(NotificacionCitaWhatsApp.objects.count(), 0)
        if os.environ.get('CLINICA_NATIVE_EXPORT_PHOTOS_WIRE') == '1':
            text = json.dumps(corpus, ensure_ascii=False, separators=(',', ':'))
            self.assertFalse(any(word in text for word in ('"token"', '"password"', '"device_credential"', '"source_device_credential"')))
            self.assertFalse(any(path in text for path in ('productos/fotos/', 'clinica/pacientes/perfil/', 'crm/citas/cirugias/', str(self.media))))
            print('NATIVE_SYNTHETIC_PHOTOS_WIRE=' + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_real_policy_revocation_denies_photo_reads_and_upload_before_any_new_bytes(self):
        _, approval, credential = self.approve()
        response = self.login(device_credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        token, scope = response.json()['token'], self.scope('patient_photos')
        schema = self.form(token, scope, credential)
        approval.revocado = True
        approval.save(update_fields=['revocado'])
        denied = self.post_photo(token, scope, schema['data'], credential=credential)
        self.assertEqual(denied.status_code, 403, denied.content)
        self.assertEqual(self.get_data(token, self.path(scope), credential=credential).status_code, 403)
        self.assertFalse(list(self.media.rglob('*.png')))
        self.assertFalse(PacienteFotoEvolucion.objects.exists())

    def test_readonly_and_foreign_record_scope_do_not_gain_upload_or_binary(self):
        company = self.hospital
        role = RolSistema.objects.create(codigo='native-photos-http-readonly', nombre='Consulta sintética QA',
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_ver_pacientes=True, puede_editar_pacientes=True,
            puede_productos=True, puede_editar_productos=True, solo_lectura_clinica=True, solo_lectura_inventario=True)
        reader = Usuario.objects.create_user(username='native-photos-readonly-qa', password=self.password, empresa=company, rol_sistema=role)
        response = self.client.post('/api/clinica/mobile/v1/auth/login/', json.dumps({'company_slug': company.slug,
            'username': reader.username, 'password': self.password}), content_type='application/json', secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()['token']
        owner = self.login().json()['token']
        for feature in ('patient_photos', 'product_photos'):
            scope = self.scope(feature)
            self.assertEqual(self.get_data(token, self.path(scope, 'form/')).status_code, 403)
            schema = self.form(owner, scope)
            self.assertEqual(self.post_photo(token, scope, schema['data']).status_code, 403)
        for feature in ('patient_photos', 'product_photos'):
            foreign = self.scope(feature, 'medical_spa')
            self.assertEqual(self.get_data(owner, self.path(foreign, 'form/')).status_code, 404)
            response = self.get_data(owner, self.path(foreign, 'file/'))
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('foto', response.json().get('data', {}))
        self.assertFalse(list(self.media.rglob('*.png')))
        # Photo-edit permission alone must not grant clinical annex/history read.
        role.solo_lectura_clinica = False
        role.save(update_fields=['solo_lectura_clinica'])
        owner_scope = self.scope('patient_photos')
        owner_schema = self.form(owner, owner_scope)
        saved = self.post_photo(owner, owner_scope, owner_schema['data'])
        self.assertEqual(saved.status_code, 200, saved.content)
        editor_form = self.get_data(token, self.path(owner_scope, 'form/'))
        self.assertEqual(editor_form.status_code, 200, editor_form.content)
        patient = self.patients['hospital_mia']
        evolution = PacienteFotoEvolucion.objects.get(paciente=patient)
        root = f'patients/{patient.pk}/documents/'
        for path in (root + '?kind=evolucion', root + f'evolucion/{evolution.pk}/', root + f'evolucion/{evolution.pk}/file/?part=imagen'):
            self.assertEqual(self.get_data(token, path).status_code, 403)
        foreign_token = self.login(self.companies['medical_spa']).json()['token']
        for path in (root + '?kind=evolucion', root + f'evolucion/{evolution.pk}/', root + f'evolucion/{evolution.pk}/file/?part=imagen'):
            self.assertEqual(self.get_data(foreign_token, path).status_code, 404)

    def test_surgery_source_policy_foreign_photo_and_wrong_scope_never_expose_bytes(self):
        token = self.login().json()['token']
        scope = self.scope('appointment_photos')
        schema = self.form(token, scope)
        saved = self.post_photo(token, scope, schema['data'])
        self.assertEqual(saved.status_code, 200, saved.content)
        photo = CitaCirugiaFoto.objects.get(cita=self.appointment)
        for foreign_company in ('medical_spa', 'luque_aestetic'):
            foreign_token = self.login(self.companies[foreign_company]).json()['token']
            self.assertIn(self.get_data(foreign_token, self.path(scope, 'form/')).status_code, (403, 404))
        other = CitaCliente.objects.create(empresa=self.hospital, paciente=self.patients['hospital_mia'],
            profesional_salud=self.appointment.profesional_salud, servicio_clinico=self.appointment.servicio_clinico,
            fecha_hora=self.NOW, titulo='Otra cirugía sintética')
        other_scope = {**scope, 'record_id': other.pk}
        self.assertEqual(self.get_data(token, self.path(other_scope, 'file/', photo_id=photo.pk)).status_code, 404)
        wrong = {**scope, 'action': 'edit'}
        self.assertEqual(self.get_data(token, self.path(wrong, 'file/', photo_id=photo.pk)).status_code, 400)
        selected = self.companies['serviciosmedicos']
        selected_token = self.login(selected).json()['token']
        self.activate(self.hospital)
        response = self.get_data(selected_token, self.path(scope))
        self.assertIn(response.status_code, (401, 403), response.content)
        self.assertIn(response.json()['code'], ('source_authentication_required', 'permission_denied'))
        self.assertEqual(CitaCirugiaFoto.objects.count(), 1)

    def test_valid_mime_pdf_body_and_header_injection_never_write_photo(self):
        token = self.login().json()['token']
        for feature in self.PARTS:
            scope = self.scope(feature)
            schema = self.form(token, scope)
            for body, fields in ((b'%PDF-1.4\nnot-an-image', None), (None, {'empresa': '999'})):
                response = self.post_photo(token, scope, schema['data'], body=body, fields=fields)
                self.assertIn(response.status_code, (400, 422), response.content)
        self.assertFalse(list(self.media.rglob('*.png')))
        self.assertFalse(PacienteFotoEvolucion.objects.exists())
        self.assertFalse(CitaCirugiaFoto.objects.exists())
