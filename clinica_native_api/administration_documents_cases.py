"""Explicit synthetic template/manual tests; no deployment DB or real PDFs."""

from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection
from django.http import Http404
from django.test import SimpleTestCase, TestCase, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.models import ManualReceta, PlantillaReceta, PlantillaRecetaDetalle
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from facturacion.models import Producto

from . import administration_documents as api
from . import auth, mutations
from .errors import APIError
from .write_forms import FormErrors


class AdministrationDocumentTransportCases(SimpleTestCase):
    def form(self):
        form = forms.Form()
        for name in api.TEMPLATE_FIELDS:
            form.fields[name] = forms.BooleanField(required=False) if name == 'activa' else forms.CharField(required=False)
        return form

    def test_unknown_actor_does_not_gain_template_or_manual_administration(self):
        request = SimpleNamespace(user=SimpleNamespace(is_authenticated=False), empresa_erp=None)
        self.assertFalse(any(api.permissions(request).values()))
        self.assertEqual(api.catalog(request), [])

    def test_template_payload_reuses_existing_parser_input_names_without_medical_inference(self):
        data = api.medication_data(self.form(), {'nombre': 'Ficticia', 'medications': [
            {'producto_id': None, 'medicamento_manual': 'Texto sintético', 'cantidad': '10 ml', 'indicaciones': 'Indicaciones ficticias'}]})
        self.assertEqual(data.getlist('medicamento_manual'), ['Texto sintético'])
        self.assertEqual(data.getlist('medicamento_cantidad'), ['10 ml'])
        self.assertNotIn('empresa', data)

    def test_template_payload_cannot_assign_company_patient_or_control_fields(self):
        for extra in ('empresa', 'paciente', 'creada_por', 'id', 'activo'):
            with self.assertRaises(APIError):
                api.medication_data(self.form(), {extra: '1', 'medications': []})
        for rows in ([], [{}] * 81, [{'producto_id': True}], [{'producto_id': -1}], [{'cantidad': 2}], [{'secret': 'x'}]):
            with self.assertRaises(APIError):
                api.medication_data(self.form(), {'medications': rows})

    def test_missing_unlanded_save_helpers_fails_closed_before_any_file_operation(self):
        for feature in api.TITLES:
            with patch.object(api.original, '_guardar_manual_receta_formulario', None, create=True), \
                    patch.object(api.original, '_guardar_plantilla_receta_formulario', None, create=True), \
                    self.assertRaises(APIError) as blocked:
                api._save_helpers(feature)
            self.assertEqual(blocked.exception.status, 503)

    def test_manual_requires_both_reviewed_upload_primitives_before_issuing_grant(self):
        with patch.object(api.original, '_guardar_manual_receta_formulario', Mock(), create=True), \
                patch.object(api.documents, '_write_one_file', Mock(), create=True), \
                patch.object(api.documents, '_fingerprint_uploads', None, create=True), \
                patch.object(api, '_context', return_value=SimpleNamespace()), \
                patch.object(api.mutations, 'issue') as issue:
            with self.assertRaises(APIError) as blocked:
                api.prepare(SimpleNamespace(), 'manuals', 'create')
            self.assertEqual(blocked.exception.status, 503)
            issue.assert_not_called()

    def test_manual_metadata_uses_original_twenty_mib_pdf_limit_and_edit_is_optional(self):
        create = api._manual_uploads(True)[0]
        edit = api._manual_uploads(False)[0]
        self.assertEqual(create['max_bytes'], api.ManualRecetaForm.MAX_ARCHIVO_MB * 1024 * 1024)
        self.assertEqual(create['max_bytes'], 20 * 1024 * 1024)
        self.assertEqual(create['allowed_extensions'], ['.pdf'])
        self.assertEqual(set(create['content_types']), {'application/pdf', 'application/x-pdf'})
        self.assertTrue(create['required'])
        self.assertFalse(edit['required'])
        for name, body, mime, oversize, valid in (
                ('manual.pdf', b'%PDF-synthetic', 'application/pdf', False, True),
                ('manual.PDF', b'%PDF-synthetic', 'application/x-pdf', False, True),
                ('manual.pdf', b'not a pdf', 'application/pdf', False, False),
                ('manual.png', b'%PDF-synthetic', 'application/pdf', False, False),
                ('manual.pdf', b'%PDF-synthetic', 'image/png', False, False),
                ('manual.pdf', b'%PDF-synthetic', 'application/pdf', True, False)):
            upload = SimpleUploadedFile(name, body, content_type=mime)
            if oversize:
                upload.size = 20 * 1024 * 1024 + 1
            form = api.ManualRecetaForm()
            form.cleaned_data = {'archivo': upload}
            with self.subTest(name=name, mime=mime, oversize=oversize):
                if valid:
                    self.assertIs(form.clean_archivo(), upload)
                    self.assertEqual(upload.tell(), 0)
                else:
                    with self.assertRaises(forms.ValidationError):
                        form.clean_archivo()

    def test_manual_rollback_never_deletes_referenced_or_unknown_outcome_bytes(self):
        entries = [(object(), 'synthetic/new.pdf', 'new'),
                   (object(), 'synthetic/committed.pdf', 'committed'),
                   (object(), 'synthetic/uncertain.pdf', 'uncertain')]
        with patch.object(api.ManualReceta.objects, 'filter') as rows, patch.object(api.documents, '_cleanup') as cleanup:
            rows.return_value.exists.side_effect = [False, True, RuntimeError('synthetic database unavailable')]
            api._cleanup_created(entries)
        cleanup.assert_called_once_with([entries[0]])

    def test_template_duplicate_handling_keeps_original_form_error_after_inner_savepoint(self):
        context = SimpleNamespace(company=object(), obj=SimpleNamespace(pk=9))
        form = self.form()
        form.is_bound, form.data = True, {'nombre': 'Ficticia'}
        self.assertTrue(form.is_valid())
        failure = IntegrityError('synthetic concurrent duplicate')
        saver = Mock(side_effect=failure)
        with patch.object(api.transaction, 'atomic', return_value=nullcontext()), \
                patch.object(api.PlantillaReceta.objects, 'filter') as rows:
            rows.return_value.exclude.return_value.exists.return_value = True
            with self.assertRaises(FormErrors) as duplicate:
                api._save_template(saver, form, context, object(), [])
        self.assertEqual(duplicate.exception.status, 422)
        self.assertIn('nombre', duplicate.exception.field_errors)
        rows.return_value.exclude.assert_called_once_with(pk=9)
        saver.assert_called_once()


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class AdministrationDocumentCrudCases(TestCase):
    SLUGS = ('hospital_mia', 'medical_spa', 'luque_aestetic', 'serviciosmedicos')
    PDF = b'%PDF-1.4\nSYNTHETIC-NATIVE-QA-ONLY\n%%EOF'

    @classmethod
    def setUpTestData(cls):
        cls.companies = {}
        module, _ = Modulo.objects.get_or_create(codigo='clinica_medica', defaults={'nombre': 'Clínica sintética'})
        for slug in cls.SLUGS:
            company = Empresa.objects.create(nombre='Clínica sintética ' + slug, slug=slug, rtn='SYN-DOC-' + slug,
                tipo_solucion='clinica', estado_licencia='activa')
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            ConfiguracionAvanzadaEmpresa.objects.create(empresa=company, manuales_pdf_habilitados=True)
            cls.companies[slug] = company
        cls.owner = Usuario.objects.create_user(username='native-document-owner-qa', empresa=cls.companies['hospital_mia'],
                                               es_administrador_empresa=True)
        role = RolSistema.objects.create(codigo='native-document-reader-qa', nombre='Consulta sintética',
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_editar_historia_clinica=True,
            puede_administrar_manuales_pdf=True, solo_lectura_clinica=True)
        cls.reader = Usuario.objects.create_user(username='native-document-reader-qa', empresa=cls.companies['hospital_mia'], rol_sistema=role)
        for user in (cls.owner, cls.reader):
            user.empresas_acceso.add(*cls.companies.values())
        cls.catalog_product = Producto.objects.create(empresa=cls.companies['medical_spa'], nombre='Medicamento sintético catálogo',
            codigo='SYN-DOC-001', precio=0)
        cls.foreign_product = Producto.objects.create(empresa=cls.companies['hospital_mia'], nombre='Producto no disponible para prescribir',
            codigo='SYN-DOC-002', precio=0)

    def setUp(self):
        temporary = TemporaryDirectory(prefix='native-administration-doc-qa-')
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        setting = override_settings(MEDIA_ROOT=temporary.name)
        setting.enable()
        self.addCleanup(setting.disable)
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

    @staticmethod
    def payload(schema, fields):
        return {key: schema[key] for key in ('revision', 'submission_key')} | {'fields': fields}

    @staticmethod
    def medications(count=2, product=None):
        return [{'producto_id': product if index == 0 else None, 'medicamento_manual': '' if index == 0 and product else f'Texto sintético {index}',
                 'cantidad': f'Cantidad ficticia {index}', 'indicaciones': f'Indicaciones de prueba {index}',
                 'observaciones': f'Observación ficticia {index}'} for index in range(count)]

    def upload(self, content=None):
        return SimpleUploadedFile('synthetic.pdf', self.PDF if content is None else content, content_type='application/pdf')

    def create_manual(self, request, title='Manual sintético'):
        schema = api.prepare(request, 'manuals', 'create')
        fields = {'titulo': title, 'descripcion': 'Descripción sintética', 'activo': True}
        payload = self.payload(schema, fields)
        result = api.submit(request, 'manuals', 'create', payload, files={'archivo': self.upload()})
        return ManualReceta.objects.get(pk=result['id']), schema, payload, result

    def test_four_companies_template_crud_preserves_every_medication_and_exact_receipt(self):
        access_before = tuple(list(model.objects.order_by('pk').values()) for model in (Usuario, RolSistema))
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                request = self.request(slug)
                schema = api.prepare(request, 'recipe_templates', 'create')
                self.assertEqual(schema['recipe']['catalogue_enabled'], slug != 'hospital_mia')
                product_id = None if slug == 'hospital_mia' else self.catalog_product.pk
                fields = {'nombre': 'Plantilla sintética', 'diagnostico': 'Diagnóstico ficticio',
                    'indicaciones_generales': 'Texto sin uso clínico', 'observaciones': 'Notas sintéticas', 'activa': True,
                    'medications': self.medications(80, product_id)}
                payload = self.payload(schema, fields)
                result = api.submit(request, 'recipe_templates', 'create', payload)
                self.assertEqual(api.submit(request, 'recipe_templates', 'create', payload), result)
                row = PlantillaReceta.objects.get(pk=result['id'])
                self.assertEqual(row.empresa_id, request.empresa_erp.pk)
                self.assertEqual(row.creada_por_id, self.owner.pk)
                lines = list(row.detalles.order_by('orden', 'pk'))
                self.assertEqual(len(lines), 80)
                self.assertEqual(lines[-1].observaciones, fields['medications'][-1]['observaciones'])
                edit = api.prepare(request, 'recipe_templates', 'edit', row.pk)
                self.assertEqual(len(edit['recipe']['medications']), 80)
                self.assertEqual(edit['recipe']['medications'][-1]['indicaciones'], fields['medications'][-1]['indicaciones'])
                fields['medications'][0]['cantidad'] = 'Cantidad modificada sintética'
                fields['activa'] = False
                api.submit(request, 'recipe_templates', 'edit', self.payload(edit, fields), row.pk)
                row.refresh_from_db()
                self.assertFalse(row.activa)
                self.assertEqual(row.detalles.first().cantidad, 'Cantidad modificada sintética')
                self.assertEqual(row.detalles.count(), 80)
                self.assertEqual(api.listing(request, 'recipe_templates')['meta']['total'], 1)
                self.assertEqual(api.detail(request, 'recipe_templates', row.pk)['id'], row.pk)
        self.assertEqual(access_before, tuple(list(model.objects.order_by('pk').values()) for model in (Usuario, RolSistema)))

    def test_template_duplicates_revision_foreign_products_and_foreign_records_are_closed(self):
        request = self.request()
        row = PlantillaReceta.objects.create(empresa=request.empresa_erp, nombre='Existente sintética', creada_por=self.owner)
        PlantillaRecetaDetalle.objects.create(plantilla=row, medicamento_manual='Texto original', cantidad='Original')
        schema = api.prepare(request, 'recipe_templates', 'create')
        with self.assertRaises(FormErrors):
            api.submit(request, 'recipe_templates', 'create', self.payload(schema, {'nombre': row.nombre, 'medications': self.medications()}))
        self.assertEqual(PlantillaReceta.objects.count(), 1)
        edit = api.prepare(request, 'recipe_templates', 'edit', row.pk)
        row.detalles.update(cantidad='Cambio paralelo sintético')
        with self.assertRaises(APIError) as conflict:
            api.submit(request, 'recipe_templates', 'edit', self.payload(edit, {'medications': self.medications()}), row.pk)
        self.assertEqual(conflict.exception.code, 'revision_conflict')
        for slug in self.SLUGS:
            current = self.request(slug)
            schema = api.prepare(current, 'recipe_templates', 'create')
            with self.assertRaises(FormErrors):
                api.submit(current, 'recipe_templates', 'create', self.payload(schema,
                    {'nombre': 'Producto ajeno', 'medications': self.medications(product=self.foreign_product.pk)}))
        with self.assertRaises(Http404):
            api.prepare(self.request('medical_spa'), 'recipe_templates', 'edit', row.pk)
        self.assertEqual(row.detalles.get().cantidad, 'Cambio paralelo sintético')

    def test_readonly_disabled_switch_patient_scope_and_revocation_block_even_replays(self):
        request = self.request()
        row, schema, payload, result = self.create_manual(request)
        for feature in api.TITLES:
            reader = self.request(actor=self.reader)
            self.assertFalse(api._allowed(reader, feature, write=True))
            with self.assertRaises(PermissionDenied):
                api.prepare(reader, feature, 'create')
            with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False), self.assertRaises(PermissionDenied):
                api.prepare(request, feature, 'create')
            with self.assertRaises(PermissionDenied):
                api.prepare(request, feature, 'create', patient_id=1)
        Usuario.objects.filter(pk=self.owner.pk).update(es_administrador_empresa=False)
        with self.assertRaises(PermissionDenied):
            api.submit(request, 'manuals', 'create', payload, files={'archivo': self.upload()})
        self.assertEqual(ManualReceta.objects.count(), 1)
        self.assertTrue((self.media / row.archivo.name).exists())

    def test_four_companies_manual_pdf_crud_omission_preserves_old_file_and_replay_never_writes(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            row, schema, payload, result = self.create_manual(request)
            self.assertEqual(row.creado_por_id, self.owner.pk)
            first = row.archivo.name
            self.assertTrue(first.startswith(f'clinica/manuales_recetas/empresa_{request.empresa_erp.pk}/'))
            self.assertEqual((self.media / first).read_bytes(), self.PDF)
            with patch.object(api.documents, '_write_one_file', side_effect=AssertionError('Unexpected replay file write')):
                self.assertEqual(api.submit(request, 'manuals', 'create', payload, files={'archivo': self.upload()}), result)
            edit = api.prepare(request, 'manuals', 'edit', row.pk)
            self.assertFalse(edit['uploads'][0]['required'])
            self.assertEqual(edit['multipart_max_bytes'], 32 * 1024 * 1024)
            api.submit(request, 'manuals', 'edit', self.payload(edit, {'titulo': 'Manual editado sin sustituir'}), row.pk)
            row.refresh_from_db()
            self.assertEqual(row.archivo.name, first)
            edit = api.prepare(request, 'manuals', 'edit', row.pk)
            api.submit(request, 'manuals', 'edit', self.payload(edit, {'activo': False}), row.pk, files={'archivo': self.upload(self.PDF + b'\nREPLACEMENT')})
            row.refresh_from_db()
            self.assertNotEqual(first, row.archivo.name)
            self.assertEqual((self.media / first).read_bytes(), self.PDF)
            self.assertEqual((self.media / row.archivo.name).read_bytes(), self.PDF + b'\nREPLACEMENT')
            self.assertFalse(row.activo)
            self.assertEqual(api.listing(request, 'manuals')['meta']['total'], 1)
            self.assertEqual(api.detail(request, 'manuals', row.pk)['id'], row.pk)

    def test_manual_rejects_missing_invalid_pdf_unknown_uploads_stale_and_cross_company(self):
        request = self.request()
        schema = api.prepare(request, 'manuals', 'create')
        payload = self.payload(schema, {'titulo': 'PDF sintético'})
        for files in (None, {'archivo': self.upload(b'NOT-A-PDF')}, {'unknown': self.upload()}):
            with self.assertRaises((APIError, FormErrors)):
                api.submit(request, 'manuals', 'create', payload, files=files)
        self.assertFalse(ManualReceta.objects.exists())
        self.assertFalse(list(self.media.rglob('*.pdf')))
        row, _, _, _ = self.create_manual(request)
        edit = api.prepare(request, 'manuals', 'edit', row.pk)
        ManualReceta.objects.filter(pk=row.pk).update(descripcion='Edición paralela')
        with self.assertRaises(APIError) as conflict:
            api.submit(request, 'manuals', 'edit', self.payload(edit, {'titulo': 'No debe guardarse'}), row.pk)
        self.assertEqual(conflict.exception.code, 'revision_conflict')
        with self.assertRaises(Http404):
            api.prepare(self.request('medical_spa'), 'manuals', 'edit', row.pk)

    def test_manual_replay_changed_file_conflicts_and_cleanup_keeps_committed_bytes(self):
        request = self.request()
        row, _, payload, _ = self.create_manual(request)
        with patch.object(api.documents, '_write_one_file', side_effect=AssertionError('Unexpected conflicting replay write')):
            with self.assertRaises(APIError) as conflict:
                api.submit(request, 'manuals', 'create', payload, files={'archivo': self.upload(self.PDF + b'\nDIFFERENT')})
        self.assertEqual(conflict.exception.code, 'submission_conflict')
        created = [(row.archivo.storage, row.archivo.name, Path(row.archivo.name).stem)]
        api._cleanup_created(created)
        self.assertEqual((self.media / row.archivo.name).read_bytes(), self.PDF)
        with patch.object(api.ManualReceta.objects, 'filter', side_effect=RuntimeError('synthetic unknown database outcome')):
            api._cleanup_created(created)
        self.assertEqual((self.media / row.archivo.name).read_bytes(), self.PDF)
        self.assertEqual(ManualReceta.objects.count(), 1)

    def test_failed_save_and_failed_receipt_roll_back_manual_and_delete_only_new_bytes(self):
        request = self.request()
        row, _, _, _ = self.create_manual(request)
        first = row.archivo.name
        for failure_point in ('_guardar_manual_receta_formulario', 'receipt'):
            edit = api.prepare(request, 'manuals', 'edit', row.pk)
            target = patch.object(api.original, failure_point, side_effect=RuntimeError('synthetic failed save')) if failure_point != 'receipt' else patch.object(mutations, '_store', side_effect=RuntimeError('synthetic failed receipt'))
            with target, self.assertRaises(RuntimeError):
                api.submit(request, 'manuals', 'edit', self.payload(edit, {'titulo': 'Not committed'}), row.pk, files={'archivo': self.upload()})
            row.refresh_from_db()
            self.assertEqual(row.archivo.name, first)
            self.assertEqual(row.titulo, 'Manual sintético')
            self.assertEqual(list(self.media.rglob('*.pdf')), [self.media / first])
        edit = api.prepare(request, 'manuals', 'edit', row.pk)
        payload = self.payload(edit, {'titulo': 'Guardado tras rollback'})
        api.submit(request, 'manuals', 'edit', payload, row.pk)
        self.assertEqual(ManualReceta.objects.get(pk=row.pk).titulo, 'Guardado tras rollback')

    def test_gets_never_create_or_change_domain_rows(self):
        request = self.request()
        row = PlantillaReceta.objects.create(empresa=request.empresa_erp, nombre='Lectura sintética')
        PlantillaRecetaDetalle.objects.create(plantilla=row, medicamento_manual='Texto sintético')
        with CaptureQueriesContext(connection) as queries:
            api.permissions(request)
            api.catalog(request)
            for feature in api.TITLES:
                api.listing(request, feature)
                api.prepare(request, feature, 'create')
            api.detail(request, 'recipe_templates', row.pk)
            api.options(request, 'recipe_templates', 'create', 'producto')
        domain_writes = [query['sql'] for query in queries if query['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE'))
                         and 'django_session' not in query['sql']]
        self.assertEqual(domain_writes, [])

    def test_template_more_than_editor_limit_fails_instead_of_truncating(self):
        request = self.request()
        row = PlantillaReceta.objects.create(empresa=request.empresa_erp, nombre='Plantilla extensa sintética')
        PlantillaRecetaDetalle.objects.bulk_create([PlantillaRecetaDetalle(plantilla=row, medicamento_manual=f'Texto {index}', orden=index) for index in range(81)])
        with self.assertRaises(APIError) as blocked:
            api.prepare(request, 'recipe_templates', 'edit', row.pk)
        self.assertEqual(blocked.exception.status, 503)
        self.assertEqual(row.detalles.count(), 81)
