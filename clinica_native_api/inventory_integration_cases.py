"""Opt-in inventory HTTP QA with the approved device policy, fabricated data.

Run only in the isolated reviewed-policy overlay with SQLite memory and the
NoNetworkRunner. Wire export never contains credentials or usable form grants.
"""

import base64
from datetime import datetime, timezone as datetime_timezone
from decimal import Decimal
import gzip
import json
import os
from unittest.mock import patch

from django.test import TestCase, override_settings

from core.models import ConfiguracionAvanzadaEmpresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from facturacion.models import (
    BodegaInventario, CategoriaProductoFarmaceutico, ExistenciaLoteBodega, InventarioProducto,
    LoteInventario, MovimientoInventario, MovimientoLoteBodega, PerfilFarmaceuticoProducto,
    Producto, TipoImpuesto,
)
from . import device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeInventoryIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 10, 12, tzinfo=datetime_timezone.utc)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)
    read = workflow_cases.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflow_cases.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.headers)

    @classmethod
    def setUpTestData(cls):
        with patch('django.utils.timezone.now', return_value=cls.NOW):
            device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            module, _ = Modulo.objects.get_or_create(codigo='facturacion', defaults={'nombre': 'Inventario ficticio QA'})
            cls.tax = TipoImpuesto.objects.create(nombre='Impuesto sintético QA', porcentaje=15, activo=True)
            cls.products, cls.warehouses, cls.categories = {}, {}, {}
            for slug, company in cls.companies.items():
                EmpresaModulo.objects.create(empresa=company, modulo=module)
                ConfiguracionAvanzadaEmpresa.objects.create(empresa=company, usa_bodegas_internas=True,
                    usa_inventario_farmaceutico=True, ventas_solo_desde_vitrina=False)
                names = (('Bodega Principal', 'principal'), ('Bodega Clinica', 'provisional')) if slug == 'luque_aestetic' else (
                    (('Bodega General', 'principal'), ('Bodega Hospital', 'provisional'), ('Vitrina', 'vitrina'))
                    if slug in {'hospital_mia', 'medical_spa'} else
                    (('Bodega principal', 'principal'), ('Bodega provisional', 'provisional'), ('Vitrina', 'vitrina')))
                cls.warehouses[slug] = [BodegaInventario.objects.create(empresa=company, nombre=name, tipo=kind) for name, kind in names]
                cls.categories[slug] = CategoriaProductoFarmaceutico.objects.create(empresa=company, nombre='Categoría sintética ' + slug)
                product = Producto.objects.create(empresa=company, nombre='Producto ficticio ' + slug, codigo='SYN-' + slug,
                    precio=Decimal('115.00'), controla_inventario=True, impuesto_predeterminado=cls.tax, descripcion='Texto ficticio, sin uso clínico')
                cls.products[slug] = product
                PerfilFarmaceuticoProducto.objects.create(empresa=company, producto=product, categoria=cls.categories[slug], principio_activo='Principio sintético QA')
                inventory = InventarioProducto.objects.create(empresa=company, producto=product, existencias=10, stock_minimo=12)
                lot = LoteInventario.objects.create(empresa=company, producto=product, numero_lote='SYN-INITIAL-' + slug, fecha_vencimiento='2027-08-31')
                for index, warehouse in enumerate(cls.warehouses[slug]):
                    ExistenciaLoteBodega.objects.create(empresa=company, bodega=warehouse, lote=lot,
                        cantidad=Decimal('7.50') if index == 0 else Decimal('2.50') if index == 1 else Decimal('0.00'))
                MovimientoInventario.objects.create(empresa=company, producto=product, bodega=cls.warehouses[slug][0], tipo='entrada',
                    cantidad=10, existencia_anterior=0, existencia_resultante=inventory.existencias,
                    referencia='Entrada ficticia inicial', usuario=cls.user)

    def setUp(self):
        clock = patch('django.utils.timezone.now', return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by('pk').values()) for model in (
            Producto, PerfilFarmaceuticoProducto, InventarioProducto, LoteInventario, ExistenciaLoteBodega,
            BodegaInventario, ConfiguracionAvanzadaEmpresa, MovimientoInventario, MovimientoLoteBodega, RegistroAuditoria))

    def logged(self, company=None, **credentials):
        response = self.login(company, **credentials)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['token']

    def save(self, token, path, schema, fields, credential=None):
        result = self.post_json(token, path, schema['data'], fields, credential=credential)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertTrue(result.json()['data']['saved'])
        return result.json()

    def operation(self, token, slug, name, fields):
        product = self.products[slug]
        path = f'inventory/operations/{name}/?product_id={product.pk}'
        schema = self.read(token, f'inventory/operations/{name}/form/?product_id={product.pk}')
        saved = self.save(token, path, schema, fields)
        before = self.snapshot()
        self.assertEqual(self.save(token, path, schema, fields), saved)
        self.assertEqual(self.snapshot(), before)
        return schema, saved

    def lot_fields(self, slug, **overrides):
        fields = {'producto': str(self.products[slug].pk), 'numero_lote': 'SYN-NEW-' + slug, 'fecha_vencimiento': '2027-09-30',
                  'bodega': str(self.warehouses[slug][0].pk), 'cantidad': '2.00', 'observacion': 'Lote ficticio QA'}
        fields.update(overrides)
        return fields

    def transfer_fields(self, slug, **overrides):
        origin, destination = self.warehouses[slug][:2]
        stock = ExistenciaLoteBodega.objects.get(bodega=origin, lote__producto=self.products[slug], lote__numero_lote='SYN-INITIAL-' + slug)
        fields = {'bodega_origen': str(origin.pk), 'bodega_destino': str(destination.pk), 'existencia': str(stock.pk),
                  'cantidad': '0.50', 'observacion': 'Traslado ficticio QA'}
        fields.update(overrides)
        return fields

    def test_four_companies_real_http_catalogue_stock_forms_mutations_and_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            token, product = self.logged(company), self.products[slug]
            before = self.snapshot()
            vector = {'bootstrap': self.read(token, 'bootstrap/'),
                'products_catalog': self.read(token, 'products/?mode=catalog'),
                'products_stock': self.read(token, 'products/?mode=stock'),
                'product_catalog_detail': self.read(token, f'products/{product.pk}/?mode=catalog'),
                'product_stock_detail': self.read(token, f'products/{product.pk}/?mode=stock'),
                'stock_rows': self.read(token, f'products/{product.pk}/stock/'),
                'warehouse_rows': self.read(token, f'products/{product.pk}/warehouses/'),
                'history_global': self.read(token, 'inventory/history/'),
                'history_product': self.read(token, f'products/{product.pk}/history/'),
                'product_create_form': self.read(token, 'products/form/'),
                'product_edit_form': self.read(token, f'products/{product.pk}/form/'),
                'product_options': {field: self.read(token, 'products/form/options/?field=' + field)
                                    for field in ('impuesto_predeterminado', 'categoria_farmaceutica')},
                'stock_forms': {}, 'stock_options': {}, 'stock_saved': {}}
            for operation, fields in {'lot': ('producto', 'bodega', 'proveedor'),
                                      'transfer': ('bodega_origen', 'bodega_destino', 'existencia'),
                                      'adjust': ('producto',)}.items():
                vector['stock_forms'][operation] = self.read(token, f'inventory/operations/{operation}/form/?product_id={product.pk}')
                vector['stock_options'][operation] = {field: self.read(token,
                    f'inventory/operations/{operation}/options/?product_id={product.pk}&field={field}') for field in fields}
            self.assertEqual(self.snapshot(), before, 'GET changed product/stock/configuration or business audit')
            self.assertFalse(vector['bootstrap']['capabilities']['stock_entry'])
            self.assertTrue(vector['bootstrap']['capabilities']['stock_lot_create'])
            created = self.save(token, 'products/', vector['product_create_form'], {
                'nombre': 'Producto nuevo ficticio ' + slug, 'codigo': 'SYN-CREATED-' + slug,
                'tipo_item': 'producto', 'unidad_medida': 'unidad', 'precio': '25.00',
                'controla_inventario': True, 'activo': True, 'impuesto_predeterminado': str(self.tax.pk),
                'categoria_farmaceutica': str(self.categories[slug].pk)})
            self.assertEqual(Producto.objects.get(pk=created['data']['id']).empresa_id, company.pk)
            vector['product_created'] = created
            vector['product_edited'] = self.save(token, f'products/{product.pk}/', vector['product_edit_form'],
                                                  {'descripcion': 'Descripción actualizada ficticia QA'})
            product.refresh_from_db()
            self.assertEqual(product.descripcion, 'Descripción actualizada ficticia QA')
            lot_schema, saved = self.operation(token, slug, 'lot', self.lot_fields(slug))
            vector['stock_saved']['lot'] = saved
            self.assertEqual(LoteInventario.objects.get(pk=saved['data']['id']).producto_id, product.pk)
            _, saved = self.operation(token, slug, 'transfer', self.transfer_fields(slug))
            vector['stock_saved']['transfer'] = saved
            self.assertEqual(MovimientoLoteBodega.objects.get(pk=saved['data']['id']).empresa_id, company.pk)
            _, saved = self.operation(token, slug, 'adjust', {'producto': str(product.pk), 'tipo_ajuste': 'ajuste_salida',
                                                            'cantidad': '0.50', 'observacion': 'Ajuste ficticio QA'})
            vector['stock_saved']['adjust'] = saved
            self.assertEqual(MovimientoInventario.objects.get(pk=saved['data']['id']).empresa_id, company.pk)
            self.assertEqual(InventarioProducto.objects.get(producto=product).existencias, Decimal('11.50'))
            corpus[slug] = self.sanitized(vector)
        if os.environ.get('CLINICA_NATIVE_EXPORT_INVENTORY_WIRE') == '1':
            encoded = json.dumps(corpus, ensure_ascii=False, separators=(',', ':'))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, encoded)
            print('NATIVE_SYNTHETIC_INVENTORY_WIRE=' + base64.b64encode(gzip.compress(encoded.encode(), mtime=0)).decode())

    def test_action_only_roles_keep_original_authority_without_catalogue_or_stock_reads(self):
        company = self.companies['serviciosmedicos']
        product = self.products[company.slug]
        for label, flags, expected in (
            ('catalogue', {'puede_productos': True}, {'products_read'}),
            ('stock', {'puede_inventario': True}, {'inventory_read'}),
            ('transfer', {'puede_transferir_inventario': True}, {'stock_transfer'}),
            ('lot', {'puede_crear_lotes': True}, {'stock_lot_create'}),
            ('readonly', {'solo_lectura_inventario': True, 'puede_crear_lotes': True, 'puede_transferir_inventario': True}, set()),
        ):
            role = RolSistema.objects.create(nombre='Inventario ficticio ' + label, codigo='native-inventory-http-' + label,
                es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                usa_permisos_acciones_v3=True, **flags)
            actor = Usuario.objects.create_user(username='native-inventory-http-' + label, password=self.password, empresa=company, rol_sistema=role)
            response = self.client.post('/api/clinica/mobile/v1/auth/login/', json.dumps({'company_slug': company.slug,
                'username': actor.username, 'password': self.password}), content_type='application/json', secure=True)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()['token']
            caps = self.read(token, 'bootstrap/')['capabilities']
            for cap in ('product_create', 'product_edit', 'stock_transfer', 'stock_adjust', 'stock_lot_create', 'stock_entry'):
                self.assertEqual(caps[cap], cap in expected)
            for mode, cap in [('catalog', 'products_read'), ('stock', 'inventory_read')]:
                response = self.get_data(token, 'products/?mode=' + mode)
                self.assertEqual(response.status_code, 200 if cap in expected or label == 'readonly' else 403, response.content)
            if label == 'transfer':
                self.operation(token, company.slug, 'transfer', self.transfer_fields(company.slug))
            elif label == 'lot':
                self.operation(token, company.slug, 'lot', self.lot_fields(company.slug))
            elif label == 'readonly':
                self.assertEqual(self.get_data(token, 'inventory/operations/lot/form/').status_code, 403)
            self.assertEqual(self.get_data(token, f'products/{self.products["hospital_mia"].pk}/?mode=stock').status_code,
                             404 if caps['inventory_read'] else 403)

    def test_owner_agenda_denial_does_not_block_stock_and_selected_revocation_denies_replay(self):
        self.activate(self.hospital)
        selected = self.companies['serviciosmedicos']
        token = self.logged(selected)
        self.assertIn(self.get_data(token, 'agenda/').status_code, (401, 403))
        self.assertEqual(self.read(token, 'products/?mode=stock')['meta']['total'], 1)
        self.assertEqual(self.read(token, 'inventory/history/')['meta']['total'], 1)
        # The approved policy is deliberately a two-company pilot. Do not
        # invent device restrictions for Servicios/Luque in a four-clinic API.
        selected = self.companies['medical_spa']
        _, approval, credential = self.approve(selected)
        token = self.logged(selected, device_credential=credential)
        product = self.products[selected.slug]
        schema = self.read(token, f'inventory/operations/lot/form/?product_id={product.pk}', credential=credential)
        fields = self.lot_fields(selected.slug)
        self.save(token, f'inventory/operations/lot/?product_id={product.pk}', schema, fields, credential=credential)
        approval.revocado = True
        approval.save(update_fields=['revocado'])
        before = self.snapshot()
        result = self.post_json(token, f'inventory/operations/lot/?product_id={product.pk}', schema['data'], fields, credential=credential)
        self.assertEqual(result.status_code, 403, result.content)
        # Existing security-denial auditing is allowed; clinical/stock data is not.
        self.assertEqual(self.snapshot()[:-1], before[:-1])

    def test_foreign_choices_and_failure_roll_back_without_retargeting_or_deleting(self):
        selected = self.companies['hospital_mia']
        token, product = self.logged(selected), self.products[selected.slug]
        schema = self.read(token, f'inventory/operations/lot/form/?product_id={product.pk}')
        before = self.snapshot()
        invalid = self.post_json(token, f'inventory/operations/lot/?product_id={product.pk}', schema['data'],
                                 self.lot_fields(selected.slug, bodega=str(self.warehouses['medical_spa'][0].pk)))
        self.assertEqual(invalid.status_code, 422, invalid.content)
        self.assertEqual(self.snapshot(), before)
        # Reuse the same uncommitted grant after correcting invalid input, then
        # simulate a receipt failure to verify the canonical stock save rolls back.
        with patch('clinica_native_api.mutations._store', side_effect=RuntimeError('synthetic receipt failure')):
            response = self.post_json(token, f'inventory/operations/lot/?product_id={product.pk}', schema['data'], self.lot_fields(selected.slug))
        self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(self.snapshot(), before)
        other = self.logged(self.companies['medical_spa'])
        result = self.post_json(other, f'inventory/operations/lot/?product_id={self.products["medical_spa"].pk}', schema['data'], self.lot_fields('medical_spa'))
        self.assertEqual(result.status_code, 409, result.content)
        for path in ('products/', f'products/{product.pk}/', f'products/{product.pk}/stock/', 'inventory/history/'):
            response = self.client.delete('/api/clinica/mobile/v1/' + path, secure=True, **self.headers(token))
            self.assertEqual(response.status_code, 405, response.content)
        self.assertEqual(self.snapshot(), before)
