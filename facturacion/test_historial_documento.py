from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
import uuid

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from core.models import Empresa, RegistroAuditoria, Usuario
from .historial_documento import preparar_historial_documento
from .models import Cliente, Factura, LineaFactura, TipoImpuesto


class HistorialDocumentoResumidoTests(TestCase):
    NOW = datetime(2026, 12, 11, 15, 30, tzinfo=dt_timezone.utc)

    @classmethod
    def setUpTestData(cls):
        cls.empresa = Empresa.objects.create(nombre="Empresa historial", slug="historial-factura", rtn="HISTORIAL-UNO")
        cls.otra_empresa = Empresa.objects.create(nombre="Otra empresa historial", slug="historial-ajeno", rtn="HISTORIAL-DOS")
        cls.autora = Usuario.objects.create_user(username="contadora-historial", first_name="Ana", last_name="Pérez")
        cls.editor = Usuario.objects.create_user(username="editor-historial")
        cls.cliente = Cliente.objects.create(empresa=cls.empresa, nombre="Cliente de demostración")
        cls.otro_cliente = Cliente.objects.create(empresa=cls.otra_empresa, nombre="Otro cliente")
        cls.factura = Factura.objects.create(empresa=cls.empresa, cliente=cls.cliente, vendedor=cls.editor)
        cls.otra_factura = Factura.objects.create(empresa=cls.empresa, cliente=cls.cliente)
        cls.factura_ajena = Factura.objects.create(empresa=cls.otra_empresa, cliente=cls.otro_cliente)
        cls.impuesto = TipoImpuesto.objects.create(nombre="Sin impuesto historial", porcentaje=0)
        cls.linea = LineaFactura.objects.create(
            factura=cls.factura, descripcion_manual="Servicio de demostración", cantidad=1,
            precio_unitario=Decimal("1250.00"), impuesto=cls.impuesto,
        )
        cls.otra_linea = LineaFactura.objects.create(
            factura=cls.otra_factura, descripcion_manual="Servicio de otra factura", cantidad=1,
            precio_unitario=Decimal("20.00"), impuesto=cls.impuesto,
        )
        RegistroAuditoria.objects.all().delete()

    def evento(self, *, fecha=None, **cambios):
        datos = {
            "empresa": self.empresa, "usuario": self.autora, "accion": "modificar",
            "modulo": "Facturacion", "app_label": "facturacion", "modelo": "factura",
            "objeto_id": str(self.factura.pk), "objeto_representacion": "Factura de demostración",
            "cambios": {}, "motivo": "Corrección solicitada por el cliente", "ruta": "/historial-factura/editar/",
            "identificador_solicitud": uuid.uuid4(),
        }
        datos.update(cambios)
        evento = RegistroAuditoria.objects.create(**datos)
        RegistroAuditoria.objects.filter(pk=evento.pk).update(fecha=fecha or self.NOW)
        evento.refresh_from_db()
        return evento

    def test_creacion_linea_y_recalculo_se_muestran_una_sola_vez(self):
        solicitud = uuid.uuid4()
        self.evento(
            accion="crear", identificador_solicitud=solicitud, fecha=self.NOW,
            motivo="Crear desde /historial-factura/crear/",
        )
        self.evento(
            modelo="lineafactura", objeto_id=str(self.linea.pk), accion="crear",
            identificador_solicitud=solicitud, fecha=self.NOW + timedelta(microseconds=100),
            motivo="Crear desde /historial-factura/crear/",
            cambios={"factura": {"anterior": None, "nuevo": self.factura.pk}},
        )
        self.evento(
            identificador_solicitud=solicitud, fecha=self.NOW + timedelta(microseconds=200),
            motivo="Modificar desde /historial-factura/crear/",
            cambios={"total": {"anterior": "0.00", "nuevo": "1250.00"}},
        )

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0], {
            "accion": "crear", "etiqueta": "Creación", "usuario": "Ana Pérez",
            "fecha": self.NOW, "motivo": "Sin motivo registrado",
        })
        self.assertEqual(RegistroAuditoria.objects.count(), 3)

    def test_creacion_antigua_se_conserva_y_limite_aplica_a_operaciones(self):
        antigua = self.NOW - timedelta(days=100)
        self.evento(accion="crear", fecha=antigua, motivo="Registro inicial autorizado")
        for numero in range(10):
            solicitud = uuid.uuid4()
            for paso in range(4):
                self.evento(
                    identificador_solicitud=solicitud,
                    fecha=self.NOW + timedelta(days=numero, microseconds=paso),
                    motivo=f"Revisión {numero}",
                )

        filas = preparar_historial_documento(self.factura, limite=6)

        self.assertEqual(len(filas), 7)
        self.assertEqual(filas[0]["fecha"], antigua)
        self.assertEqual([fila["motivo"] for fila in filas[1:]], [f"Revisión {n}" for n in range(9, 3, -1)])
        self.assertTrue(all(fila["accion"] == "modificar" for fila in filas[1:]))

    def test_solo_cuenta_factura_y_empresa_aunque_compartan_solicitud(self):
        solicitud = uuid.uuid4()
        self.evento(identificador_solicitud=solicitud, motivo="Cambio propio")
        self.evento(
            identificador_solicitud=solicitud, objeto_id=str(self.otra_factura.pk),
            accion="crear", motivo="Otra factura, misma solicitud",
        )
        self.evento(
            identificador_solicitud=solicitud, modelo="lineafactura", objeto_id=str(self.otra_linea.pk),
            cambios={"factura": {"nuevo": self.otra_factura.pk}}, motivo="Línea ajena",
        )
        self.evento(
            identificador_solicitud=solicitud, empresa=self.otra_empresa,
            objeto_id=str(self.factura.pk), motivo="Otra empresa, id coincidente",
        )
        self.evento(identificador_solicitud=solicitud, modelo="producto", motivo="Producto ajeno al historial")

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(len(filas), 2)
        self.assertEqual(filas[1]["motivo"], "Cambio propio")

    def test_edicion_solo_de_linea_actual_no_se_pierde(self):
        self.evento(
            modelo="lineafactura", objeto_id=str(self.linea.pk), usuario=self.editor,
            motivo="Corrección de la descripción", cambios={"descripcion_manual": {"anterior": "A", "nuevo": "B"}},
        )

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(filas[1]["etiqueta"], "Modificación")
        self.assertEqual(filas[1]["usuario"], "editor-historial")
        self.assertEqual(filas[1]["motivo"], "Corrección de la descripción")

    def test_linea_eliminada_se_vincula_por_su_snapshot(self):
        self.evento(
            modelo="lineafactura", objeto_id="linea-eliminada", accion="eliminar",
            motivo="Retiro autorizado de la línea", cambios={
                "registro_eliminado": {"anterior": {"factura": self.factura.pk, "cantidad": "1.00"}, "nuevo": None},
            },
        )

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(filas[1]["motivo"], "Retiro autorizado de la línea")

    def test_sin_auditoria_no_atribuye_creacion_al_vendedor(self):
        filas = preparar_historial_documento(self.factura)

        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]["usuario"], "Sin registro")
        self.assertEqual(filas[0]["fecha"], self.factura.fecha_creacion)
        self.assertNotEqual(filas[0]["usuario"], self.editor.username)

    def test_solicitudes_distintas_no_se_fusionan_por_hora_o_motivo(self):
        self.evento(motivo="El mismo motivo", fecha=self.NOW)
        self.evento(motivo="El mismo motivo", fecha=self.NOW)

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(len(filas), 3)
        self.assertEqual([fila["motivo"] for fila in filas[1:]], ["El mismo motivo", "El mismo motivo"])

    def test_identificador_vacio_no_agrupa_operaciones_distintas(self):
        vacio = uuid.UUID(int=0)
        self.evento(identificador_solicitud=vacio, motivo="Primera modificación")
        self.evento(identificador_solicitud=vacio, motivo="Segunda modificación")

        filas = preparar_historial_documento(self.factura)

        self.assertEqual(len(filas), 3)
        self.assertCountEqual([fila["motivo"] for fila in filas[1:]], ["Primera modificación", "Segunda modificación"])

    def test_autores_distintos_no_se_mezclan_en_una_solicitud(self):
        solicitud = uuid.uuid4()
        self.evento(identificador_solicitud=solicitud, usuario=self.autora, motivo="Revisión contadora")
        self.evento(identificador_solicitud=solicitud, usuario=self.editor, motivo="Revisión editor")

        filas = preparar_historial_documento(self.factura)

        self.assertCountEqual([fila["usuario"] for fila in filas[1:]], ["Ana Pérez", "editor-historial"])

    def test_motivo_humano_se_conserva_sin_exponer_metadatos_tecnicos(self):
        motivo = '<script>texto que debe escapar la plantilla</script> Corrección autorizada'
        self.evento(motivo=motivo)

        fila = preparar_historial_documento(self.factura)[1]

        self.assertEqual(fila["motivo"], motivo)
        self.assertEqual(set(fila), {"accion", "etiqueta", "usuario", "fecha", "motivo"})

    def test_consulta_no_escribe_auditoria_ni_importes(self):
        self.evento(accion="crear")
        self.evento()
        auditoria_antes = list(RegistroAuditoria.objects.order_by("pk").values())
        factura_antes = Factura.objects.values().get(pk=self.factura.pk)

        with CaptureQueriesContext(connection) as capturadas:
            preparar_historial_documento(self.factura)

        self.assertTrue(capturadas)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in capturadas))
        self.assertEqual(list(RegistroAuditoria.objects.order_by("pk").values()), auditoria_antes)
        self.assertEqual(Factura.objects.values().get(pk=self.factura.pk), factura_antes)

    def test_documento_sin_empresa_o_sin_guardar_no_consulta_auditoria(self):
        with self.assertNumQueries(0):
            self.assertEqual(preparar_historial_documento(SimpleNamespace(pk=None, empresa_id=self.empresa.pk)), [])
            self.assertEqual(preparar_historial_documento(SimpleNamespace(pk=self.factura.pk, empresa_id=None)), [])
