"""Synthetic parity and isolation for native stock/catalogue/history reads."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from crm.mobile_inventory import productos_inventario_app
from facturacion import views as original_views
from facturacion.models import (
    BodegaInventario, CategoriaProductoFarmaceutico, ExistenciaLoteBodega,
    InventarioProducto, LoteInventario, MovimientoInventario, MovimientoLoteBodega,
    PerfilFarmaceuticoProducto, Producto,
)
from . import inventory_reads as reads


class NativeInventoryEarlyDenyTests(SimpleTestCase):
    def test_anonymous_inactive_and_retired_are_denied_without_queries(self):
        for user in [None, SimpleNamespace(is_authenticated=False), SimpleNamespace(is_authenticated=True, is_active=False),
                     SimpleNamespace(is_authenticated=True, is_active=True, retirado_control=True)]:
            self.assertEqual(reads.permissions(SimpleNamespace(user=user, empresa_erp=SimpleNamespace(slug='hospital_mia'))),
                             dict(products_read=False, inventory_read=False, inventory_history_read=False))


class NativeInventoryReadsTests(TestCase):
    SLUGS = ('hospital_mia', 'medical_spa', 'luque_aestetic', 'serviciosmedicos')

    @classmethod
    def setUpTestData(cls):
        module, _ = Modulo.objects.get_or_create(codigo='facturacion', defaults={'nombre': 'Inventario sintético'})
        cls.companies, cls.products, cls.warehouses = {}, {}, {}
        for slug in cls.SLUGS:
            company = Empresa.objects.create(nombre=slug, slug=slug, rtn='SYN-' + slug, tipo_solucion='clinica', estado_licencia='activa')
            EmpresaModulo.objects.create(empresa=company, modulo=module)
            product = Producto.objects.create(empresa=company, nombre='Ácido ' + slug, codigo='Ñ-01', precio=Decimal('12.50'),
                costo_promedio=Decimal('999.9999'), costo_real_inventario=Decimal('888.8888'), controla_inventario=True)
            InventarioProducto.objects.create(empresa=company, producto=product, existencias=8, stock_minimo=10)
            warehouse = BodegaInventario.objects.create(empresa=company, nombre='Principal', tipo='principal')
            for number, days, quantity in [('EXPIRED', -1, 2), ('SOON', 20, 3), ('LATE', 100, 3), ('UNDATED', None, 0)]:
                lot = LoteInventario.objects.create(empresa=company, producto=product, numero_lote=number,
                    fecha_vencimiento=timezone.localdate() + timedelta(days=days) if days is not None else None)
                ExistenciaLoteBodega.objects.create(empresa=company, lote=lot, bodega=warehouse, cantidad=quantity)
            cls.companies[slug], cls.products[slug], cls.warehouses[slug] = company, product, warehouse
        cls.company = cls.companies['hospital_mia']
        cls.admin = Usuario.objects.create_user(username='native-inventory-admin', password='synthetic-only', empresa=cls.company,
                                              es_administrador_empresa=True)
        cls.admin.empresas_acceso.add(*cls.companies.values())

    def request(self, slug='hospital_mia', user=None):
        request = RequestFactory().get('/native/products/', secure=True)
        request.user, request.empresa_erp = user or self.admin, self.companies[slug]
        return request

    def actor(self, **flags):
        role = RolSistema.objects.create(nombre='Inventario sintético', codigo=f'inv-{RolSistema.objects.count()}', **flags)
        user = Usuario.objects.create_user(username=f'native-inv-{Usuario.objects.count()}', password='synthetic-only', empresa=self.company, rol_sistema=role)
        user.empresas_acceso.add(*self.companies.values())
        return user

    def test_four_companies_stock_matches_original_payload_and_no_writes(self):
        for slug in self.SLUGS:
            with self.subTest(slug=slug), CaptureQueriesContext(connection) as captured:
                native = reads.listing(self.request(slug), mode='stock')['data']['items'][0]
                original = productos_inventario_app(self.companies[slug])[0]
                self.assertEqual(native['id'], original['id'])
                for key, old in [('low', 'stock_bajo'), ('empty', 'sin_stock'), ('expired', 'vencido'), ('expiring', 'proximo_vencer')]:
                    self.assertEqual(native[key], original[old])
                self.assertEqual(Decimal(native['total']), Decimal(str(original['existencia'])))
                self.assertEqual(native['next_expiry'], original['proximo_vencimiento'])
                self.assertEqual(native['days_to_expiry'], original['dias_proximo_vencimiento'])
                self.assertNotIn('price', native)
                self.assertFalse(any(row['sql'].lstrip().split(' ', 1)[0].upper() in {'INSERT', 'UPDATE', 'DELETE'} for row in captured))

    def test_catalogue_only_does_not_query_stock_or_cost_columns(self):
        user = self.actor(puede_productos=True)
        with CaptureQueriesContext(connection) as captured:
            result = reads.listing(self.request(user=user))
            detail = reads.detail(self.request(user=user), self.products['hospital_mia'].pk)
        item = result['data']['items'][0]
        self.assertEqual(item['price'], '12.50')
        self.assertNotIn('total', item)
        self.assertEqual(detail['data']['mode'], 'catalog')
        for table in ('inventarioproducto', 'existencialotebodega', 'loteinventario', 'bodegainventario', 'costo_promedio', 'costo_real_inventario'):
            self.assertFalse(any(table in row['sql'].lower() for row in captured), table)
        with self.assertRaises(PermissionDenied):
            reads.listing(self.request(user=user), mode='stock')

    def test_stock_only_cannot_read_prices_catalogue_or_history_v2(self):
        user = self.actor(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
                          usa_permisos_clinicos_v2=True, puede_inventario=True)
        request = self.request(user=user)
        self.assertEqual(reads.permissions(request), dict(products_read=False, inventory_read=True, inventory_history_read=False))
        with CaptureQueriesContext(connection) as captured:
            reads.detail(request, self.products['hospital_mia'].pk, mode='stock')
        for field in ('precio', 'costo_promedio', 'costo_real_inventario', 'perfilfarmaceutico'):
            self.assertFalse(any(field in row['sql'].lower() for row in captured), field)
        for function in [lambda: reads.listing(request), lambda: reads.history(request, self.products['hospital_mia'].pk)]:
            with self.assertRaises(PermissionDenied):
                function()

    def test_stock_search_preserves_nfd_substring_and_filters(self):
        for query in ('acido', 'ÁCIDO', 'hospital_mia ñ-01', 'hospital_mia n-01'):
            self.assertEqual(reads.listing(self.request(), mode='stock', q=query)['meta']['total'], 1)
        self.assertEqual(reads.listing(self.request(), mode='stock', q='01 acido')['meta']['total'], 0)
        for value, count in [('all', 1), ('low', 1), ('empty', 0), ('expiring', 1)]:
            self.assertEqual(reads.listing(self.request(), mode='stock', stock_filter=value)['meta']['total'], count)

    def test_positive_row_offset_by_negative_warehouse_does_not_trigger_expiry(self):
        product = self.products['hospital_mia']
        lot = LoteInventario.objects.get(producto=product, numero_lote='SOON')
        warehouse = BodegaInventario.objects.create(empresa=self.company, nombre='Secundaria')
        ExistenciaLoteBodega.objects.create(empresa=self.company, lote=lot, bodega=warehouse, cantidad=-3)
        result = reads.detail(self.request(), product.pk, mode='stock')['data']['product']
        self.assertFalse(result['expiring'])
        self.assertEqual(result['expired'], productos_inventario_app(self.company)[0]['vencido'])

    def test_fefo_rows_are_bounded_and_preserve_zero_quantities(self):
        product = self.products['hospital_mia']
        result = reads.stock(self.request(), product.pk, page_size=2)
        self.assertEqual([row['lot_number'] for row in result['data']['items']], ['EXPIRED', 'SOON'])
        self.assertEqual(result['meta']['total'], 4)
        self.assertTrue(result['meta']['has_more'])
        tail = reads.stock(self.request(), product.pk, page=2, page_size=2)['data']['items']
        self.assertEqual([row['lot_number'] for row in tail], ['LATE', 'UNDATED'])
        self.assertEqual(tail[-1]['quantity'], '0.00')

    def test_warehouse_totals_include_all_lots_beyond_the_current_fefo_page(self):
        product, warehouse = self.products['hospital_mia'], self.warehouses['hospital_mia']
        for number in range(29):
            lot = LoteInventario.objects.create(empresa=self.company, producto=product,
                numero_lote=f'WAREHOUSE-TOTAL-{number:03}', fecha_vencimiento=timezone.localdate())
            ExistenciaLoteBodega.objects.create(empresa=self.company, lote=lot, bodega=warehouse, cantidad=Decimal('.10'))
        user = self.actor(puede_inventario=True)
        request = self.request(user=user)
        page = reads.stock(request, product.pk, page_size=25)
        with CaptureQueriesContext(connection) as captured:
            totals = reads.warehouses(request, product.pk, page_size=1)
        original = productos_inventario_app(self.company)[0]['bodegas'][0]['cantidad']
        self.assertEqual(Decimal(totals['data']['items'][0]['quantity']), Decimal(str(original)))
        self.assertEqual(Decimal(totals['data']['items'][0]['quantity']), Decimal('10.90'))
        self.assertNotEqual(sum(Decimal(row['quantity']) for row in page['data']['items']), Decimal('10.90'))
        self.assertEqual(Decimal(totals['data']['product']['total']), Decimal('8.00'))
        self.assertFalse(any(word in row['sql'].lower() for word in ('costo_promedio', 'costo_real_inventario', '"precio"') for row in captured))
        self.assertFalse(any(row['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) for row in captured))

    def test_warehouse_paging_keeps_zero_negative_and_excludes_inactive_rows(self):
        product = self.products['hospital_mia']
        lot = LoteInventario.objects.get(producto=product, numero_lote='SOON')
        for name, quantity, active in [('A cero', '0', True), ('B negativo', '-2', True), ('Inactiva', '100', False)]:
            warehouse = BodegaInventario.objects.create(empresa=self.company, nombre=name, activa=active)
            ExistenciaLoteBodega.objects.create(empresa=self.company, lote=lot, bodega=warehouse, cantidad=quantity)
        first = reads.warehouses(self.request(), product.pk, page_size=1)
        self.assertEqual(first['meta']['total'], 3)
        self.assertEqual(first['data']['items'][0]['name'], 'A cero')
        self.assertEqual(Decimal(first['data']['items'][0]['quantity']), Decimal('0'))
        second = reads.warehouses(self.request(), product.pk, page=2, page_size=1)
        self.assertEqual(Decimal(second['data']['items'][0]['quantity']), Decimal('-2'))
        with self.assertRaises(Http404):
            reads.warehouses(self.request(), self.products['medical_spa'].pk)
        with self.assertRaises(PermissionDenied):
            reads.warehouses(self.request(user=self.actor(puede_productos=True)), product.pk)
        with self.assertRaises(ValueError):
            reads.warehouses(self.request(), product.pk, page_size=51)

    def test_inactive_services_missing_inventory_and_historical_category_parity(self):
        service = Producto.objects.create(empresa=self.company, nombre='Servicio inactivo', precio=0, tipo_item='servicio', activo=False, controla_inventario=False)
        category = CategoriaProductoFarmaceutico.objects.create(empresa=self.company, nombre='Histórica', activa=False)
        PerfilFarmaceuticoProducto.objects.create(empresa=self.company, producto=service, categoria=category, principio_activo='Síntesis')
        self.assertEqual(reads.listing(self.request(), q='Síntesis')['meta']['total'], 1)
        self.assertEqual(reads.detail(self.request(), service.pk)['data']['product']['category'], 'Histórica')
        self.assertEqual(reads.listing(self.request(), mode='stock')['meta']['total'], 1)
        empty = Producto.objects.create(empresa=self.company, nombre='Sin inventario', precio=0, controla_inventario=True)
        item = reads.detail(self.request(), empty.pk, mode='stock')['data']['product']
        self.assertEqual(Decimal(item['total']), Decimal('0'))
        self.assertTrue(item['empty'])

    def test_foreign_relations_rejected_before_filter_or_total(self):
        product = self.products['hospital_mia']
        InventarioProducto.objects.filter(producto=product).update(empresa=self.companies['medical_spa'])
        with self.assertRaises(PermissionDenied):
            reads.listing(self.request(), mode='stock', q='no-match')
        # Independent catalogue remains usable, without reading the stock table.
        self.assertEqual(reads.listing(self.request())['meta']['total'], 1)
        InventarioProducto.objects.filter(producto=product).update(empresa=self.company)
        row = ExistenciaLoteBodega.objects.filter(lote__producto=product).first()
        ExistenciaLoteBodega.objects.filter(pk=row.pk).update(bodega=self.warehouses['medical_spa'])
        with self.assertRaises(PermissionDenied):
            reads.listing(self.request(), mode='stock', stock_filter='empty')

    def test_catalogue_profile_foreign_company_denied_without_stock_dependency(self):
        PerfilFarmaceuticoProducto.objects.create(empresa=self.companies['medical_spa'], producto=self.products['hospital_mia'])
        with self.assertRaises(PermissionDenied):
            reads.listing(self.request(), q='nothing')

    def movements(self):
        product, warehouse = self.products['hospital_mia'], self.warehouses['hospital_mia']
        lot = LoteInventario.objects.get(producto=product, numero_lote='SOON')
        now = timezone.now()
        general = MovimientoInventario.objects.create(empresa=self.company, producto=product, bodega=warehouse, tipo='regalia',
            cantidad=1, referencia='DEDUP', usuario=self.admin, fecha=now, existencia_anterior=8, existencia_resultante=7)
        duplicated = MovimientoLoteBodega.objects.create(empresa=self.company, lote=lot, bodega=warehouse, tipo='regalia',
            cantidad=1, referencia='DEDUP', usuario=self.admin, fecha=now)
        transfer = MovimientoLoteBodega.objects.create(empresa=self.company, lote=lot, bodega=warehouse, tipo='traslado_entrada',
            cantidad=2, usuario=self.admin, fecha=now)
        return general, duplicated, transfer

    def test_history_order_dedup_and_summaries_match_original_view(self):
        self.movements()
        product = self.products['hospital_mia']
        request = RequestFactory().get('/kardex/', {'app': '1', 'producto': product.pk})
        request.user = self.admin
        with patch('facturacion.mobile_kardex.render_kardex_app', side_effect=lambda req, comp, context, selected: context):
            original = original_views.kardex_inventario.__wrapped__(request, self.company.slug)
        with CaptureQueriesContext(connection) as captured:
            native = reads.history(self.request(), product.pk)
        expected = [(row.pk, 'lote' if row.lote_kardex else 'general') for row in original['movimientos']]
        self.assertEqual([(row['id'], row['origin']) for row in native['data']['items']], expected)
        self.assertEqual(native['data']['summary'], dict(total=original['resumen']['total_movimientos'], entries=original['resumen']['entradas'], exits=original['resumen']['salidas']))
        self.assertNotIn('valor_contable', str(native))
        self.assertNotIn('url', str(native))
        for field in ('costo_promedio', 'costo_real_inventario', 'valor_contable', '"precio"'):
            self.assertFalse(any(field in row['sql'].lower() for row in captured), field)

    def test_history_filter_applies_before_regalia_dedup_and_bounded_page(self):
        general, duplicate, transfer = self.movements()
        MovimientoInventario.objects.filter(pk=general.pk).update(fecha=timezone.now() - timedelta(days=10))
        today = timezone.localdate().isoformat()
        result = reads.history(self.request(), general.producto_id, date_from=today, page_size=1)
        self.assertEqual(result['meta']['total'], 2)
        self.assertEqual(result['data']['items'][0]['id'], transfer.pk)
        self.assertTrue(result['meta']['has_more'])
        result = reads.history(self.request(), general.producto_id, movement_type='regalia', date_from=today)
        self.assertEqual([(row['id'], row['origin']) for row in result['data']['items']], [(duplicate.pk, 'lote')])

    def test_company_product_method_and_parameter_guards(self):
        with self.assertRaises(Http404):
            reads.detail(self.request(), self.products['medical_spa'].pk)
        for kwargs in [{'mode': 'unknown'}, {'page_size': 51}, {'page': '01'}, {'q': 'a\n'}, {'stock_filter': 'low'}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                reads.listing(self.request(), **kwargs)
        request = self.request()
        request.method = 'POST'
        with self.assertRaises(PermissionDenied):
            reads.listing(request)
        for kwargs in [{'movement_type': 'invented'}, {'date_from': '2026-13-01'}, {'date_to': '20260101'}]:
            with self.assertRaises(ValueError):
                reads.history(self.request(), self.products['hospital_mia'].pk, **kwargs)

    def test_many_products_paging_and_history_permission_independent(self):
        Producto.objects.bulk_create([Producto(empresa=self.company, nombre=f'Paginado {index:03}', precio=0, controla_inventario=True) for index in range(58)])
        result = reads.listing(self.request(), mode='stock', q='paginado', page=2, page_size=25)
        self.assertEqual(result['meta']['total'], 58)
        self.assertEqual(len(result['data']['items']), 25)
        self.assertEqual(result['data']['items'][0]['name'], 'Paginado 025')
        user = self.actor(es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                          puede_inventario=True, puede_ver_kardex=True)
        self.assertTrue(reads.permissions(self.request(user=user))['inventory_history_read'])
        self.assertFalse(reads.permissions(self.request(user=user))['products_read'])

    def test_global_history_without_catalogue_scope_is_company_bounded(self):
        self.movements()
        user = self.actor(puede_inventario=True)
        request = self.request(user=user)
        result = reads.history(request)
        self.assertIsNone(result['data']['product'])
        self.assertEqual(result['meta']['total'], 2)
        self.assertTrue(all(row['product_id'] == self.products['hospital_mia'].pk for row in result['data']['items']))
        self.assertTrue(all(row['product_name'] == self.products['hospital_mia'].nombre for row in result['data']['items']))
        self.assertNotIn('price', str(result))
        with self.assertRaises(PermissionDenied):
            reads.listing(request, mode='catalog')
        for slug in self.SLUGS[1:]:
            self.assertEqual(reads.history(self.request(slug, user=user))['meta']['total'], 0)

    def test_history_requires_legacy_base_plus_granular_action_and_stable_ties(self):
        user = self.actor(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
                          usa_permisos_clinicos_v2=True, puede_ver_kardex=True)
        self.assertFalse(reads.permissions(self.request(user=user))['inventory_history_read'])
        product, warehouse = self.products['hospital_mia'], self.warehouses['hospital_mia']
        lot = LoteInventario.objects.get(producto=product, numero_lote='SOON')
        now = timezone.now()
        general = MovimientoInventario.objects.create(empresa=self.company, producto=product, tipo='entrada', cantidad=1, fecha=now)
        by_lot = MovimientoLoteBodega.objects.create(empresa=self.company, bodega=warehouse, lote=lot, tipo='traslado_entrada', cantidad=1, fecha=now)
        self.assertEqual(general.pk, by_lot.pk)
        result = reads.history(self.request(), product.pk)
        self.assertEqual([row['origin'] for row in result['data']['items']], ['general', 'lote'])

    def test_read_only_role_reads_without_writing_and_foreign_history_is_quarantined(self):
        user = self.actor(puede_inventario=True, solo_lectura_inventario=True)
        request = self.request(user=user)
        self.assertTrue(reads.permissions(request)['inventory_read'])
        self.assertTrue(reads.permissions(request)['inventory_history_read'])
        self.movements()
        MovimientoInventario.objects.filter(empresa=self.company).update(producto=self.products['medical_spa'])
        with self.assertRaises(PermissionDenied):
            reads.history(request, date_from='2099-01-01')
