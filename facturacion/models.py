from datetime import timedelta
import re
import uuid
from decimal import Decimal, ROUND_HALF_UP

from django.core.validators import MaxValueValidator, MinValueValidator
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F
from django.utils import timezone
from num2words import num2words

from core.models import ConfiguracionAvanzadaEmpresa, Empresa, Usuario

DOS_DECIMALES = Decimal("0.01")
EMPRESAS_PRECIO_FINAL_CON_IMPUESTO = frozenset({"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"})
EMPRESAS_IDENTIDAD_CLIENTE_OBLIGATORIA = frozenset({"hospital_mia", "medical_spa"})
EMPRESAS_FACTURACION_SOLO_CONTADO = frozenset({
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
})


def empresa_permite_plantilla_ejecutiva(empresa):
    if empresa is None:
        return False
    slug = (empresa.slug or "").strip().lower()
    return slug == "marcela_hilsaca" or "amkt" in slug or "amkt" in (empresa.nombre or "").lower()


def _monto_en_letras_con_centavos(total, moneda_codigo):
    total = Decimal(total or 0).quantize(DOS_DECIMALES)
    entero = int(total)
    centavos = int((total - Decimal(entero)) * 100)
    moneda_texto = "LEMPIRAS" if moneda_codigo == "HNL" else "DOLARES"
    letras = num2words(entero, lang='es').upper()
    return f"SON: {letras} {moneda_texto} CON {centavos:02d}/100"


class ConfiguracionFacturacionEmpresa(models.Model):
    PLANTILLAS_FACTURA = (
        ('normal', 'Factura clasica'),
        ('alternativa', 'Factura alternativa'),
        ('notas_extensas', 'Factura notas extensas'),
        ('independiente', 'Factura independiente'),
        ('termica_80mm', 'Factura termica 80 mm'),
        ('ejecutiva_amkt', 'Factura ejecutiva AMKT'),
    )

    empresa = models.OneToOneField(Empresa, on_delete=models.CASCADE, related_name='configuracion_facturacion')
    plantilla_factura_pdf = models.CharField(max_length=20, choices=PLANTILLAS_FACTURA, default='normal')
    nombre_comercial_documentos = models.CharField(max_length=200, blank=True, null=True)
    color_primario = models.CharField(max_length=20, default='#334155')
    color_secundario = models.CharField(max_length=20, default='#94a3b8')
    logo_ancho_pdf = models.PositiveIntegerField(
        default=110,
        validators=[MinValueValidator(40), MaxValueValidator(260)],
    )
    logo_alto_pdf = models.PositiveIntegerField(
        default=60,
        validators=[MinValueValidator(30), MaxValueValidator(160)],
    )
    mostrar_vendedor = models.BooleanField(default=False)
    mostrar_descuentos = models.BooleanField(default=True)
    mostrar_notas_linea = models.BooleanField(default=True)
    precios_incluyen_impuesto = models.BooleanField(
        default=False,
        help_text='El precio del catalogo se interpreta como total final con impuesto incluido.',
    )
    leyenda_factura = models.CharField(max_length=255, blank=True, null=True)
    pie_factura = models.TextField(blank=True, null=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuracion de facturacion por empresa'
        verbose_name_plural = 'Configuraciones de facturacion por empresa'

    def __str__(self):
        return f"Configuracion Facturacion - {self.empresa.nombre}"


# ==========================
# CAI
# ==========================

class CAI(models.Model):
    USOS_DOCUMENTO = (
        ('factura', 'Factura'),
        ('nota_credito', 'Nota de Credito'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)

    numero_cai = models.CharField(max_length=50)
    uso_documento = models.CharField(max_length=20, choices=USOS_DOCUMENTO, default='factura')
    establecimiento = models.CharField(max_length=3)
    punto_emision = models.CharField(max_length=3)
    tipo_documento = models.CharField(max_length=2)

    rango_inicial = models.IntegerField()
    rango_final = models.IntegerField()
    correlativo_actual = models.IntegerField(default=0)

    fecha_activacion = models.DateField(default=timezone.localdate)
    fecha_limite = models.DateField()
    activo = models.BooleanField(default=True)

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.fecha_activacion and self.fecha_limite and self.fecha_activacion > self.fecha_limite:
            raise ValidationError("La fecha de activacion no puede ser mayor que la fecha de vencimiento del CAI.")
        if not self.pk:
            return

        original = CAI.objects.get(pk=self.pk)
        campos_bloqueados = [
            'numero_cai',
            'uso_documento',
            'establecimiento',
            'punto_emision',
            'tipo_documento',
            'rango_inicial',
            'rango_final',
            'fecha_activacion',
            'fecha_limite',
            'empresa_id',
        ]

        cai_ya_usado = (
            self.factura_set.filter(estado='emitida').exists() or
            self.notacredito_set.filter(estado='emitida').exists()
        )

        config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(self.empresa)

        if cai_ya_usado and not config_avanzada.permite_gestion_fiscal_historica:
            cambios = [
                campo for campo in campos_bloqueados
                if getattr(original, campo) != getattr(self, campo)
            ]
            if cambios:
                raise ValidationError(
                    "No se pueden cambiar los datos fiscales de un CAI que ya fue usado en documentos emitidos."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.numero_cai} - {self.empresa.nombre}"


# ==========================
# CLIENTE
# ==========================

class Cliente(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    perfil_compartido_id = models.UUIDField(default=uuid.uuid4, db_index=True, editable=False)

    nombre = models.CharField(max_length=200)
    rtn = models.CharField(max_length=20, blank=True, null=True)
    correo = models.EmailField(blank=True, null=True)
    telefono = models.CharField(max_length=30, blank=True, null=True)
    telefono_whatsapp = models.CharField(max_length=30, blank=True, null=True)
    fecha_nacimiento = models.DateField(blank=True, null=True)
    acepta_promociones = models.BooleanField(default=False)
    canal_preferido = models.CharField(
        max_length=20,
        choices=[
            ("whatsapp", "WhatsApp"),
            ("correo", "Correo"),
            ("telefono", "Telefono"),
        ],
        default="whatsapp",
    )
    direccion = models.TextField(blank=True, null=True)
    ciudad = models.CharField(max_length=100, blank=True, null=True)
    cuenta_contable = models.ForeignKey(
        "contabilidad.CuentaContable",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="clientes_cxc",
    )

    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if (
            self._state.adding
            and self.empresa_id
            and self.empresa.slug in EMPRESAS_IDENTIDAD_CLIENTE_OBLIGATORIA
            and not (self.rtn or "").strip()
        ):
            raise ValidationError({
                "rtn": "La identidad/RTN es obligatoria para crear clientes en esta empresa."
            })

        if self.empresa_id and self.nombre:
            nombre_normalizado = self.nombre.strip()
            existe_nombre = Cliente.objects.filter(
                empresa=self.empresa,
                nombre__iexact=nombre_normalizado,
            ).exclude(pk=self.pk)
            if existe_nombre.exists():
                raise ValidationError({
                    "nombre": "Ya existe un cliente con este nombre en la empresa."
                })

        if self.empresa_id and self.rtn:
            rtn_normalizado = self.rtn.strip()
            existe_rtn = Cliente.objects.filter(
                empresa=self.empresa,
                rtn__iexact=rtn_normalizado,
            ).exclude(pk=self.pk)
            if existe_rtn.exists():
                raise ValidationError({
                    "rtn": "Ya existe un cliente con este RTN en la empresa."
                })
            self.rtn = rtn_normalizado

        if self.nombre:
            self.nombre = self.nombre.strip()

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre


# ==========================
# TIPO IMPUESTO
# ==========================

class TipoImpuesto(models.Model):
    nombre = models.CharField(max_length=50)
    porcentaje = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    activo = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.nombre} ({self.porcentaje}%)"


# ==========================
# PRODUCTO
# ==========================

class Producto(models.Model):
    TIPOS_ITEM = (
        ('producto', 'Producto'),
        ('servicio', 'Servicio'),
    )

    UNIDADES_MEDIDA = (
        ('unidad', 'Unidad'),
        ('caja', 'Caja'),
        ('paquete', 'Paquete'),
        ('libra', 'Libra'),
        ('kilogramo', 'Kilogramo'),
        ('litro', 'Litro'),
        ('galon', 'Galon'),
        ('hora', 'Hora'),
        ('dia', 'Dia'),
        ('mes', 'Mes'),
        ('servicio', 'Servicio'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)

    nombre = models.CharField(max_length=200)
    codigo = models.CharField(max_length=50, blank=True, null=True)
    tipo_item = models.CharField(max_length=15, choices=TIPOS_ITEM, default='producto')
    unidad_medida = models.CharField(max_length=20, choices=UNIDADES_MEDIDA, default='unidad')
    descripcion = models.TextField(blank=True, null=True)
    precio = models.DecimalField(max_digits=12, decimal_places=2)
    costo_promedio = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    costo_real_inventario = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    fecha_referencia = models.DateField(blank=True, null=True)
    fecha_alerta = models.DateField(blank=True, null=True)
    nota_fecha = models.CharField(max_length=200, blank=True, null=True)
    foto = models.ImageField(upload_to='productos/fotos/', blank=True, null=True)
    controla_inventario = models.BooleanField(default=True)
    permitir_venta_lotes_vencidos = models.BooleanField(default=False, db_default=False)
    impuesto_predeterminado = models.ForeignKey(
        TipoImpuesto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='productos_predeterminados'
    )

    activo = models.BooleanField(default=True)
    eliminado = models.BooleanField(default=False)
    fecha_eliminacion = models.DateTimeField(blank=True, null=True)
    eliminado_por = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='productos_eliminados',
    )
    motivo_eliminacion = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()

        if self.codigo and self.empresa_id:
            existe_codigo = Producto.objects.filter(
                empresa=self.empresa,
                codigo__iexact=self.codigo
            ).exclude(pk=self.pk)
            if existe_codigo.exists():
                raise ValidationError({
                    'codigo': 'Ya existe un producto o servicio con este codigo en la empresa.'
                })

        if self.tipo_item == 'servicio' and self.controla_inventario:
            raise ValidationError({
                'controla_inventario': 'Un servicio no debe controlar inventario.'
            })

        if self.costo_real_inventario is not None and self.costo_real_inventario < 0:
            raise ValidationError({
                'costo_real_inventario': 'El costo real de inventario no puede ser negativo.'
            })

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre

    @property
    def stock_actual(self):
        if not self.controla_inventario:
            return Decimal('0.00')
        inventario = getattr(self, 'inventario', None)
        return inventario.existencias if inventario else Decimal('0.00')

    @property
    def costo_real_analisis(self):
        return self.costo_real_inventario or Decimal('0.00')

    @property
    def venta_real_inventario(self):
        if self.costo_real_analisis <= 0:
            return None
        return (self.precio - self.costo_real_analisis).quantize(Decimal('0.01'))

    @property
    def porcentaje_venta_real(self):
        utilidad = self.venta_real_inventario
        if utilidad is None or not self.precio:
            return None
        return ((utilidad / self.precio) * Decimal('100')).quantize(Decimal('0.01'))


class PromocionPuntoVenta(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='promociones_pos')
    nombre = models.CharField(max_length=120, default='Promocion 3 + 1 gratis')
    activa = models.BooleanField(default=False)
    cantidad_pagada = models.PositiveIntegerField(default=3)
    cantidad_gratis = models.PositiveIntegerField(default=1)
    fecha_inicio = models.DateField(blank=True, null=True)
    fecha_fin = models.DateField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Promocion de punto de venta'
        verbose_name_plural = 'Promociones de punto de venta'
        ordering = ['empresa__nombre', 'nombre']

    def clean(self):
        super().clean()
        if self.cantidad_pagada < 1:
            raise ValidationError({'cantidad_pagada': 'La cantidad pagada debe ser mayor que cero.'})
        if self.cantidad_gratis < 1:
            raise ValidationError({'cantidad_gratis': 'La cantidad gratis debe ser mayor que cero.'})
        if self.fecha_inicio and self.fecha_fin and self.fecha_inicio > self.fecha_fin:
            raise ValidationError({'fecha_fin': 'La fecha final no puede ser menor que la fecha inicial.'})

    def vigente_en(self, fecha):
        if not self.activa:
            return False
        if self.fecha_inicio and fecha < self.fecha_inicio:
            return False
        if self.fecha_fin and fecha > self.fecha_fin:
            return False
        return True

    def __str__(self):
        return f'{self.empresa} - {self.nombre}'


class ProductoPromocionPuntoVenta(models.Model):
    promocion = models.ForeignKey(
        PromocionPuntoVenta,
        on_delete=models.CASCADE,
        related_name='productos_configurados',
    )
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name='promociones_pos')
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Producto en promocion POS'
        verbose_name_plural = 'Productos en promocion POS'
        unique_together = ('promocion', 'producto')
        ordering = ['producto__nombre']

    def clean(self):
        super().clean()
        if self.promocion_id and self.producto_id and self.promocion.empresa_id != self.producto.empresa_id:
            raise ValidationError('El producto debe pertenecer a la misma empresa de la promocion.')

    def __str__(self):
        return f'{self.producto} en {self.promocion.nombre}'


class HistorialCostoRealProducto(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name='historial_costos_reales_producto',
    )
    producto = models.ForeignKey(
        Producto,
        on_delete=models.CASCADE,
        related_name='historial_costos_reales',
    )
    costo_anterior = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    costo_nuevo = models.DecimalField(max_digits=12, decimal_places=4)
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cambios_costos_reales_producto',
    )
    fecha = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Historial de costo real de producto'
        verbose_name_plural = 'Historial de costos reales de productos'

    def __str__(self):
        return f'{self.producto} - {self.costo_nuevo}'


class BitacoraProductoEliminado(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='bitacora_productos_eliminados')
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name='bitacora_eliminaciones')
    usuario = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True)
    motivo = models.TextField()
    nombre_producto = models.CharField(max_length=200)
    codigo_producto = models.CharField(max_length=50, blank=True, null=True)
    tipo_item = models.CharField(max_length=15)
    precio = models.DecimalField(max_digits=12, decimal_places=2)
    controlaba_inventario = models.BooleanField(default=False)
    stock_al_momento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fecha_eliminacion = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha_eliminacion']
        verbose_name = 'Bitacora de producto eliminado'
        verbose_name_plural = 'Bitacora de productos eliminados'

    def __str__(self):
        return f"{self.nombre_producto} - {self.fecha_eliminacion:%d/%m/%Y %H:%M}"


class CategoriaProductoFarmaceutico(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='categorias_farmaceuticas')
    nombre = models.CharField(max_length=120)
    descripcion = models.TextField(blank=True, null=True)
    requiere_receta_default = models.BooleanField(default=False)
    requiere_refrigeracion_default = models.BooleanField(default=False)
    producto_controlado_default = models.BooleanField(default=False)
    activa = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        unique_together = ('empresa', 'nombre')

    def __str__(self):
        return self.nombre


class PerfilFarmaceuticoProducto(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='perfiles_farmaceuticos_producto')
    producto = models.OneToOneField(Producto, on_delete=models.CASCADE, related_name='perfil_farmaceutico')
    categoria = models.ForeignKey(
        CategoriaProductoFarmaceutico,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='productos',
    )
    principio_activo = models.CharField(max_length=160, blank=True, null=True)
    presentacion = models.CharField(max_length=160, blank=True, null=True)
    concentracion = models.CharField(max_length=120, blank=True, null=True)
    laboratorio = models.CharField(max_length=160, blank=True, null=True)
    registro_sanitario = models.CharField(max_length=120, blank=True, null=True)
    requiere_receta = models.BooleanField(default=False)
    requiere_refrigeracion = models.BooleanField(default=False)
    producto_controlado = models.BooleanField(default=False)
    alerta_vencimiento_dias = models.PositiveIntegerField(default=60)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['producto__nombre']

    def clean(self):
        super().clean()
        if self.producto_id and self.producto.empresa_id != self.empresa_id:
            raise ValidationError("El producto farmaceutico debe pertenecer a la misma empresa.")
        if self.categoria_id and self.categoria.empresa_id != self.empresa_id:
            raise ValidationError("La categoria farmaceutica debe pertenecer a la misma empresa.")

    def __str__(self):
        return f"Perfil farmaceutico - {self.producto.nombre}"


class ClienteContable(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='clientes_contables')
    nombre = models.CharField(max_length=200)
    razon_social = models.CharField(max_length=200, blank=True)
    rtn = models.CharField(max_length=20, blank=True)
    activo = models.BooleanField(default=True)
    usuarios = models.ManyToManyField(Usuario, blank=True, related_name='clientes_contables_asignados')

    class Meta:
        ordering = ['nombre', 'pk']
        constraints = [models.UniqueConstraint(fields=['empresa', 'nombre'], name='unique_cliente_contable_nombre')]

    def clean(self):
        super().clean()
        if self.empresa_id and self.empresa.slug != 'dubon_asociados':
            raise ValidationError('Los clientes contables están habilitados solo en dubon_asociados.')

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre


class Proveedor(models.Model):
    CONDICIONES_PAGO = (
        ('contado', 'Contado'),
        ('credito', 'Credito'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)

    nombre = models.CharField(max_length=200)
    rtn = models.CharField(max_length=20, blank=True, null=True)
    cliente_contable = models.ForeignKey(ClienteContable, null=True, blank=True, on_delete=models.PROTECT,
                                         related_name='proveedores')
    contacto = models.CharField(max_length=150, blank=True, null=True)
    telefono = models.CharField(max_length=50, blank=True, null=True)
    correo = models.EmailField(blank=True, null=True)
    direccion = models.TextField(blank=True, null=True)
    ciudad = models.CharField(max_length=100, blank=True, null=True)
    cuenta_contable = models.ForeignKey(
        "contabilidad.CuentaContable",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="proveedores_cxp",
    )
    cuenta_habitual = models.ForeignKey('CuentaAcumuladoCompra', null=True, blank=True,
        on_delete=models.PROTECT, related_name='proveedores_habituales', verbose_name='Cuenta contable habitual')
    cuenta_habitual_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='cuentas_habituales_configuradas')
    cuenta_habitual_en = models.DateTimeField(null=True, blank=True)
    condicion_pago = models.CharField(max_length=20, choices=CONDICIONES_PAGO, default='contado')
    dias_credito = models.PositiveIntegerField(default=0)

    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.cliente_contable_id and self.cliente_contable.empresa_id != self.empresa_id:
            raise ValidationError({'cliente_contable': 'El cliente contable debe pertenecer a la empresa del proveedor.'})
        if self.cliente_contable_id and self.cuenta_contable_id:
            raise ValidationError({'cuenta_contable': 'No se comparten cuentas de la administradora con clientes contables.'})
        if self.cuenta_habitual_id and self.cuenta_habitual.cliente_contable_id != self.cliente_contable_id:
            raise ValidationError({'cuenta_habitual': 'La cuenta habitual debe pertenecer al mismo cliente.'})
        if self.condicion_pago == 'contado':
            self.dias_credito = 0

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre


class InventarioProducto(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    producto = models.OneToOneField(
        Producto,
        on_delete=models.CASCADE,
        related_name='inventario'
    )
    existencias = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_contable = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True, editable=False)
    stock_minimo = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Inventario {self.producto.nombre}"


class BodegaInventario(models.Model):
    TIPOS = (
        ('principal', 'Bodega principal'),
        ('provisional', 'Bodega provisional'),
        ('vitrina', 'Vitrina'),
        ('otra', 'Otra'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='bodegas_inventario')
    nombre = models.CharField(max_length=120)
    tipo = models.CharField(max_length=20, choices=TIPOS, default='otra')
    activa = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['tipo', 'nombre']
        unique_together = ('empresa', 'nombre')

    def __str__(self):
        return self.nombre


class LoteInventario(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='lotes_inventario')
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name='lotes_inventario')
    numero_lote = models.CharField(max_length=80)
    fecha_vencimiento = models.DateField(blank=True, null=True)
    proveedor = models.ForeignKey(Proveedor, on_delete=models.SET_NULL, blank=True, null=True, related_name='lotes_inventario')
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fecha_vencimiento', 'producto__nombre', 'numero_lote']
        unique_together = ('empresa', 'producto', 'numero_lote')

    def clean(self):
        super().clean()
        if self.producto_id and self.empresa_id != self.producto.empresa_id:
            raise ValidationError("El producto y el lote deben pertenecer a la misma empresa.")
        if self.proveedor_id and self.empresa_id != self.proveedor.empresa_id:
            raise ValidationError("El proveedor del lote debe pertenecer a la misma empresa.")

    @property
    def dias_para_vencer(self):
        if not self.fecha_vencimiento:
            return None
        return (self.fecha_vencimiento - timezone.localdate()).days

    @property
    def vencido(self):
        dias = self.dias_para_vencer
        return dias is not None and dias < 0

    @property
    def por_vencer(self):
        dias = self.dias_para_vencer
        return dias is not None and 0 <= dias <= 60

    def __str__(self):
        return f"{self.producto.nombre} - {self.numero_lote}"


class ExistenciaLoteBodega(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='existencias_lote_bodega')
    bodega = models.ForeignKey(BodegaInventario, on_delete=models.CASCADE, related_name='existencias')
    lote = models.ForeignKey(LoteInventario, on_delete=models.CASCADE, related_name='existencias_bodega')
    cantidad = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['bodega__nombre', 'lote__producto__nombre', 'lote__fecha_vencimiento']
        unique_together = ('bodega', 'lote')

    def clean(self):
        super().clean()
        if self.bodega_id and self.empresa_id != self.bodega.empresa_id:
            raise ValidationError("La existencia y la bodega deben pertenecer a la misma empresa.")
        if self.lote_id and self.empresa_id != self.lote.empresa_id:
            raise ValidationError("La existencia y el lote deben pertenecer a la misma empresa.")
        if self.bodega_id and self.lote_id and self.bodega.empresa_id != self.lote.empresa_id:
            raise ValidationError("La bodega y el lote deben pertenecer a la misma empresa.")

    def __str__(self):
        return f"{self.bodega} / {self.lote}: {self.cantidad}"


class MovimientoLoteBodega(models.Model):
    TIPOS = (
        ('entrada', 'Entrada'),
        ('salida_factura', 'Salida por factura'),
        ('traslado_salida', 'Traslado salida'),
        ('traslado_entrada', 'Traslado entrada'),
        ('ajuste', 'Ajuste'),
        ('regalia', 'Regalia'),
        ('reversion', 'Reversion'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='movimientos_lote_bodega')
    bodega = models.ForeignKey(BodegaInventario, on_delete=models.PROTECT, related_name='movimientos')
    lote = models.ForeignKey(LoteInventario, on_delete=models.PROTECT, related_name='movimientos_bodega')
    tipo = models.CharField(max_length=30, choices=TIPOS)
    cantidad = models.DecimalField(max_digits=12, decimal_places=2)
    existencia_anterior = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    existencia_resultante = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    referencia = models.CharField(max_length=140, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    factura = models.ForeignKey('Factura', on_delete=models.SET_NULL, null=True, blank=True, related_name='movimientos_lotes')
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='movimientos_lote_bodega',
    )
    fecha = models.DateTimeField(default=timezone.now)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def clean(self):
        super().clean()
        if self.bodega_id and self.empresa_id != self.bodega.empresa_id:
            raise ValidationError("El movimiento y la bodega deben pertenecer a la misma empresa.")
        if self.lote_id and self.empresa_id != self.lote.empresa_id:
            raise ValidationError("El movimiento y el lote deben pertenecer a la misma empresa.")
        if self.factura_id and self.empresa_id != self.factura.empresa_id:
            raise ValidationError("La factura del movimiento debe pertenecer a la misma empresa.")

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.lote} - {self.cantidad}"

class MovimientoInventario(models.Model):
    TIPOS = (
        ('entrada', 'Entrada'),
        ('entrada_compra', 'Entrada por Compra'),
        ('salida_factura', 'Salida por Factura'),
        ('devolucion_nota_credito', 'Entrada por Nota de Credito'),
        ('ajuste_entrada', 'Ajuste Positivo'),
        ('ajuste_salida', 'Ajuste Negativo'),
        ('regalia', 'Regalia'),
        ('reversion_factura', 'Reversion de Factura'),
        ('reversion_nota_credito', 'Reversion de Nota de Credito'),
        ('reversion_compra', 'Reversion de Compra'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name='movimientos_inventario')
    bodega = models.ForeignKey(
        BodegaInventario,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='movimientos_generales',
    )
    tipo = models.CharField(max_length=30, choices=TIPOS)
    cantidad = models.DecimalField(max_digits=12, decimal_places=2)
    existencia_anterior = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    existencia_resultante = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_contable = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, editable=False)
    referencia = models.CharField(max_length=120, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    factura = models.ForeignKey('Factura', on_delete=models.SET_NULL, null=True, blank=True)
    nota_credito = models.ForeignKey('NotaCredito', on_delete=models.SET_NULL, null=True, blank=True)
    entrada_documento = models.ForeignKey('EntradaInventarioDocumento', on_delete=models.SET_NULL, null=True, blank=True)
    compra_documento = models.ForeignKey('CompraInventario', on_delete=models.SET_NULL, null=True, blank=True)
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='movimientos_inventario_registrados',
    )
    fecha = models.DateTimeField(default=timezone.now)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.producto.nombre} - {self.cantidad}"


class EntradaInventarioDocumento(models.Model):
    ESTADOS = (
        ('borrador', 'Borrador'),
        ('aplicada', 'Aplicada'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    referencia = models.CharField(max_length=120)
    fecha_documento = models.DateField(default=timezone.now)
    observacion = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='borrador')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_documento', '-id']

    def __str__(self):
        return self.referencia

    @property
    def total_unidades(self):
        return sum((linea.cantidad for linea in self.lineas.all()), Decimal('0.00'))


class LineaEntradaInventario(models.Model):
    entrada = models.ForeignKey(
        EntradaInventarioDocumento,
        on_delete=models.CASCADE,
        related_name='lineas'
    )
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT)
    cantidad = models.DecimalField(max_digits=12, decimal_places=2)
    comentario = models.CharField(max_length=150, blank=True, null=True)

    def __str__(self):
        return f"{self.producto.nombre} - {self.cantidad}"


class CompraInventario(models.Model):
    CONDICIONES_PAGO = Proveedor.CONDICIONES_PAGO
    METODOS_PAGO = (
        ('efectivo', 'Efectivo'),
        ('tarjeta', 'Tarjeta'),
        ('transferencia', 'Transferencia'),
        ('cheque', 'Cheque'),
    )

    ESTADOS = (
        ('borrador', 'Borrador'),
        ('aplicada', 'Aplicada'),
        ('anulada', 'Anulada'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    numero_compra = models.CharField(max_length=20, blank=True, null=True, unique=True)
    proveedor = models.ForeignKey('Proveedor', on_delete=models.PROTECT, null=True, blank=True)
    proveedor_nombre = models.CharField(max_length=200)
    referencia_documento = models.CharField(max_length=120, blank=True, null=True)
    fecha_documento = models.DateField(default=timezone.now)
    condicion_pago = models.CharField(max_length=20, choices=CONDICIONES_PAGO, default='contado')
    metodo_pago = models.CharField(max_length=20, choices=METODOS_PAGO, default='efectivo')
    cuenta_financiera_pago = models.ForeignKey(
        'contabilidad.CuentaFinanciera',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='compras_contado',
    )
    dias_credito = models.PositiveIntegerField(default=0)
    fecha_vencimiento = models.DateField(blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='borrador')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_documento', '-id']

    def clean(self):
        super().clean()
        if self.condicion_pago == 'contado':
            self.dias_credito = 0
            if self.fecha_documento:
                self.fecha_vencimiento = self.fecha_documento
        elif self.fecha_documento and self.fecha_vencimiento is None:
            self.fecha_vencimiento = self.fecha_documento + timedelta(days=self.dias_credito or 0)
        if self.cuenta_financiera_pago_id and self.cuenta_financiera_pago.empresa_id != self.empresa_id:
            raise ValidationError({
                'cuenta_financiera_pago': 'La cuenta financiera debe pertenecer a la misma empresa de la compra.'
            })

    def save(self, *args, **kwargs):
        if not self.numero_compra:
            ultima = CompraInventario.objects.order_by('-id').first()
            siguiente = 1 if not ultima else ultima.id + 1
            while True:
                numero = f"COM-{str(siguiente).zfill(8)}"
                if not CompraInventario.objects.filter(numero_compra=numero).exists():
                    self.numero_compra = numero
                    break
                siguiente += 1
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.numero_compra or f"Compra {self.pk}"

    @property
    def total_unidades(self):
        return sum((linea.cantidad for linea in self.lineas.all()), Decimal('0.00'))

    @property
    def total_documento(self):
        return sum((linea.total_linea for linea in self.lineas.all()), Decimal('0.00')).quantize(Decimal("0.01"))

    @property
    def total_pagado(self):
        return sum((pago.monto for pago in self.pagos_compra.all()), Decimal('0.00')).quantize(Decimal("0.01"))

    @property
    def saldo_pendiente(self):
        saldo = (self.total_documento - self.total_pagado).quantize(Decimal("0.01"))
        return saldo if saldo > 0 else Decimal('0.00')

    @property
    def estado_pago(self):
        total_documento = self.total_documento
        if total_documento <= 0:
            return 'pagado'
        if self.total_pagado <= 0:
            return 'pendiente'
        if self.total_pagado < total_documento:
            return 'parcial'
        return 'pagado'

    @property
    def puede_registrar_pago(self):
        return self.estado == 'aplicada' and self.saldo_pendiente > 0

    @property
    def motivo_bloqueo_pago(self):
        if self.estado == 'borrador':
            return 'La compra aun esta en borrador y no debe pagarse hasta aplicarla.'
        if self.estado == 'anulada':
            return 'La compra fue anulada y ya no admite pagos.'
        if self.saldo_pendiente <= 0:
            return 'La compra ya fue pagada en su totalidad.'
        return ''

    @property
    def fecha_control_cxp(self):
        return self.fecha_vencimiento or self.fecha_documento

    @property
    def esta_vencida(self):
        return self.saldo_pendiente > 0 and self.fecha_control_cxp < timezone.now().date()


class LibroCompraMensual(models.Model):
    """Cabecera; los documentos se relacionan por empresa + periodo_anio/mes existentes."""
    ESTADOS = (('en_proceso', 'En proceso'), ('finalizado', 'Finalizado'))
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    cliente_contable = models.ForeignKey(ClienteContable, null=True, blank=True, on_delete=models.PROTECT,
                                         related_name='libros_compras')
    anio = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(9999)])
    mes = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(12)])
    estado = models.CharField(max_length=15, choices=ESTADOS, default='en_proceso')
    actualizado_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.SET_NULL)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['empresa', 'anio', 'mes'], condition=models.Q(cliente_contable__isnull=True), name='unique_libro_compra_mes'),
            models.UniqueConstraint(fields=['empresa', 'cliente_contable', 'anio', 'mes'], name='unique_libro_cliente_mes'),
        ]

    def clean(self):
        super().clean()
        if self.cliente_contable_id and self.cliente_contable.empresa_id != self.empresa_id:
            raise ValidationError('El cliente contable no pertenece a esta empresa.')

    @property
    def registros(self):
        return RegistroCompraFiscal.objects.filter(empresa=self.empresa, cliente_contable_id=self.cliente_contable_id,
                                                   periodo_anio=self.anio, periodo_mes=self.mes)

    def __str__(self):
        return f'{self.empresa_id} / {self.anio} / {self.mes}'


class CuentaAcumuladoCompra(models.Model):
    """Cuenta de presentación por cliente; no genera asientos ni guarda importes."""
    GRUPOS = (('costo', 'Costo de producción y venta'),
              ('gasto', 'Gastos de operación y administración'),
              ('financiero', 'Gastos financieros'))
    cliente_contable = models.ForeignKey(ClienteContable, on_delete=models.PROTECT, related_name='cuentas_acumulado')
    nombre = models.CharField(max_length=200)
    grupo = models.CharField(max_length=20, choices=GRUPOS)
    orden = models.PositiveIntegerField(default=100)
    activa = models.BooleanField(default=True)

    class Meta:
        ordering = ['orden', 'pk']
        constraints = [models.UniqueConstraint(fields=['cliente_contable', 'nombre'], name='unique_cuenta_acumulado_cliente')]

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class RegistroCompraFiscal(models.Model):
    ESTADOS = (
        ('registrada', 'Registrada'),
        ('anulada', 'Anulada'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    cliente_contable = models.ForeignKey(ClienteContable, null=True, blank=True, on_delete=models.PROTECT,
                                         related_name='compras_fiscales')
    proveedor = models.ForeignKey('Proveedor', on_delete=models.SET_NULL, null=True, blank=True)
    proveedor_nombre = models.CharField(max_length=200)
    proveedor_rtn = models.CharField(max_length=20, blank=True, null=True)
    numero_factura = models.CharField(max_length=120, blank=True)
    clave_importacion = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)
    cuenta_acumulado = models.ForeignKey(CuentaAcumuladoCompra, null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='compras')
    clasificado_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='compras_clasificadas')
    clasificado_en = models.DateTimeField(null=True, blank=True)
    proveedor_vinculado_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='proveedores_compras_vinculados')
    proveedor_vinculado_en = models.DateTimeField(null=True, blank=True)
    # La captura rapida completa estos campos sin reescribir el historial.
    numero_factura_normalizado = models.CharField(max_length=120, null=True, blank=True)
    identidad_captura = models.CharField(max_length=40, null=True, blank=True, editable=False)
    creado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='compras_fiscales_capturadas')
    cai = models.CharField(max_length=80, blank=True, null=True)
    clasificacion_contable = models.ForeignKey(
        'contabilidad.ClasificacionCompraFiscal',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compras_fiscales',
    )
    fecha_documento = models.DateField()
    periodo_anio = models.PositiveIntegerField()
    periodo_mes = models.PositiveIntegerField()
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    base_15 = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    isv_15 = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    base_18 = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    isv_18 = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    exento = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    exonerado = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='registrada')
    origen_importacion = models.CharField(max_length=150, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_documento', '-id']
        indexes = [
            models.Index(fields=['empresa', 'numero_factura']),
            models.Index(fields=['empresa', 'periodo_anio', 'periodo_mes']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['empresa', 'identidad_captura', 'numero_factura_normalizado'],
                                    condition=models.Q(cliente_contable__isnull=True),
                                    name='unique_compra_captura_rapida'),
            models.UniqueConstraint(fields=['empresa', 'cliente_contable', 'identidad_captura', 'numero_factura_normalizado'],
                                    name='unique_compra_cliente_captura'),
        ]

    def clean(self):
        super().clean()
        if self.cliente_contable_id and self.cliente_contable.empresa_id != self.empresa_id:
            raise ValidationError('El cliente contable no pertenece a esta empresa.')
        if self.proveedor_id and (self.proveedor.empresa_id != self.empresa_id or
                                   self.proveedor.cliente_contable_id != self.cliente_contable_id):
            raise ValidationError({'proveedor': 'El proveedor debe pertenecer a la misma empresa y cliente contable.'})
        if self.cliente_contable_id and self.clasificacion_contable_id:
            raise ValidationError('No se comparten clasificaciones de la administradora con clientes contables.')
        if self.cuenta_acumulado_id and self.cuenta_acumulado.cliente_contable_id != self.cliente_contable_id:
            raise ValidationError({'cuenta_acumulado': 'La cuenta debe pertenecer al mismo cliente contable.'})
        if not self.numero_factura and not (self.cliente_contable_id and self.clave_importacion):
            raise ValidationError({'numero_factura': 'El número es obligatorio fuera de una importación histórica.'})
        if self.fecha_documento:
            self.periodo_anio = self.periodo_anio or self.fecha_documento.year
            self.periodo_mes = self.periodo_mes or self.fecha_documento.month
        if self.periodo_mes and (self.periodo_mes < 1 or self.periodo_mes > 12):
            raise ValidationError({'periodo_mes': 'El mes debe estar entre 1 y 12.'})
        duplicada = self.buscar_duplicada()
        if duplicada:
            raise ValidationError(
                f"Esta factura ya existe en el libro de compras: {duplicada.numero_factura} "
                f"del proveedor {duplicada.proveedor_nombre} en {duplicada.periodo_mes}/{duplicada.periodo_anio}."
            )

    def save(self, *args, **kwargs):
        if self.fecha_documento:
            self.periodo_anio = self.periodo_anio or self.fecha_documento.year
            self.periodo_mes = self.periodo_mes or self.fecha_documento.month
        self.full_clean()
        super().save(*args, **kwargs)

    def buscar_duplicada(self):
        if not self.empresa_id or not self.numero_factura:
            return None
        queryset = RegistroCompraFiscal.objects.filter(
            empresa=self.empresa,
            cliente_contable_id=self.cliente_contable_id,
            numero_factura__iexact=self.numero_factura.strip(),
        ).exclude(estado='anulada')
        if self.pk:
            queryset = queryset.exclude(pk=self.pk)
        if self.proveedor_rtn:
            queryset = queryset.filter(proveedor_rtn__iexact=self.proveedor_rtn.strip())
        elif self.proveedor_nombre:
            queryset = queryset.filter(proveedor_nombre__iexact=self.proveedor_nombre.strip())
        return queryset.order_by('periodo_anio', 'periodo_mes', 'id').first()

    @property
    def impuesto_total(self):
        return (self.isv_15 or Decimal('0.00')) + (self.isv_18 or Decimal('0.00'))

    def __str__(self):
        return f"{self.numero_factura} - {self.proveedor_nombre}"


class LineaCompraInventario(models.Model):
    compra = models.ForeignKey(
        CompraInventario,
        on_delete=models.CASCADE,
        related_name='lineas'
    )
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT)
    cantidad = models.DecimalField(max_digits=12, decimal_places=2)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=4)
    descuento_porcentaje = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    descuento_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.ForeignKey(TipoImpuesto, on_delete=models.PROTECT, null=True, blank=True)
    impuesto_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    costo_contable_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, editable=False)
    isv_recuperable_capturado = models.BooleanField(null=True, blank=True, editable=False)
    comentario = models.CharField(max_length=150, blank=True, null=True)

    def clean(self):
        super().clean()
        if self.compra_id and self.producto_id and self.producto.empresa_id != self.compra.empresa_id:
            raise ValidationError({'producto': 'El producto debe pertenecer a la misma empresa de la compra.'})
        if self.cantidad is not None and self.cantidad <= 0:
            raise ValidationError({'cantidad': 'La cantidad comprada debe ser mayor que cero.'})
        if self.costo_unitario is not None and self.costo_unitario < 0:
            raise ValidationError({'costo_unitario': 'El costo de compra no puede ser negativo.'})
        if self.descuento_porcentaje is not None and not 0 <= self.descuento_porcentaje <= 100:
            raise ValidationError({'descuento_porcentaje': 'El descuento debe estar entre 0 y 100.'})
        if self.pk:
            anterior = type(self).objects.filter(pk=self.pk).first()
            if anterior and anterior.costo_contable_total is not None and any(
                getattr(self, campo) != getattr(anterior, campo)
                for campo in ('compra_id', 'producto_id', 'cantidad', 'costo_unitario', 'descuento_porcentaje', 'impuesto_id')
            ):
                raise ValidationError('No se puede cambiar una línea de compra ya valorada; registre una devolución o un ajuste.')

    def calcular_totales(self):
        cantidad = Decimal(self.cantidad or 0)
        costo = Decimal(self.costo_unitario or 0)
        descuento = Decimal(self.descuento_porcentaje or 0)
        subtotal_base = cantidad * costo
        self.descuento_monto = (subtotal_base * (descuento / Decimal("100"))).quantize(DOS_DECIMALES)
        self.subtotal = (subtotal_base - self.descuento_monto).quantize(DOS_DECIMALES)
        porcentaje = Decimal(self.impuesto.porcentaje or 0) if self.impuesto_id else Decimal("0.00")
        self.impuesto_monto = (self.subtotal * (porcentaje / Decimal("100"))).quantize(DOS_DECIMALES)

    def save(self, *args, **kwargs):
        self.full_clean()
        campos = set(kwargs.get('update_fields') or [])
        economicos = {'cantidad', 'costo_unitario', 'descuento_porcentaje', 'impuesto', 'impuesto_id'}
        valorada = bool(self.pk and type(self).objects.filter(pk=self.pk, costo_contable_total__isnull=False).exists())
        if not valorada and (not kwargs.get('update_fields') or campos & economicos):
            self.calcular_totales()
            if kwargs.get('update_fields'):
                kwargs['update_fields'] = campos | {'descuento_monto', 'subtotal', 'impuesto_monto'}
        super().save(*args, **kwargs)

    @property
    def total_linea(self):
        subtotal = Decimal(self.subtotal or 0)
        impuesto = Decimal(self.impuesto_monto or 0)
        return (subtotal + impuesto).quantize(DOS_DECIMALES)

    def __str__(self):
        return f"{self.producto.nombre} - {self.cantidad}"


class PagoCompra(models.Model):
    METODOS = (
        ('efectivo', 'Efectivo'),
        ('tarjeta', 'Tarjeta'),
        ('transferencia', 'Transferencia'),
        ('cheque', 'Cheque'),
    )

    compra = models.ForeignKey(
        CompraInventario,
        on_delete=models.CASCADE,
        related_name='pagos_compra'
    )
    fecha = models.DateField(default=timezone.now)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    metodo = models.CharField(max_length=20, choices=METODOS, default='efectivo')
    referencia = models.CharField(max_length=100, blank=True, null=True)
    cuenta_financiera = models.ForeignKey(
        'contabilidad.CuentaFinanciera',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='pagos_compras',
    )
    observacion = models.TextField(blank=True, null=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def clean(self):
        super().clean()
        if self.monto is None:
            return

        if self.monto <= 0:
            raise ValidationError({'monto': 'El pago debe ser mayor que cero.'})

        if self.compra.estado != 'aplicada':
            raise ValidationError('Solo se pueden registrar pagos en compras aplicadas.')

        total_pagado = self.compra.pagos_compra.exclude(pk=self.pk).aggregate(
            total=models.Sum('monto')
        )['total'] or Decimal('0.00')
        saldo_disponible = self.compra.total_documento - total_pagado

        if self.monto > saldo_disponible:
            raise ValidationError({'monto': 'El pago no puede ser mayor que el saldo pendiente de la compra.'})
        if self.cuenta_financiera_id and self.cuenta_financiera.empresa_id != self.compra.empresa_id:
            raise ValidationError({'cuenta_financiera': 'La cuenta financiera debe pertenecer a la misma empresa de la compra.'})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        ComprobanteEgresoCompra.objects.get_or_create(
            pago=self,
            defaults={
                'empresa': self.compra.empresa,
                'compra': self.compra,
                'proveedor': self.compra.proveedor,
                'proveedor_nombre': self.compra.proveedor_nombre,
                'fecha': self.fecha,
                'monto': self.monto,
                'metodo': self.metodo,
                'referencia': self.referencia,
                'observacion': self.observacion,
            }
        )

    def __str__(self):
        return f"Pago {self.monto} - {self.compra.numero_compra}"


class ComprobanteEgresoCompra(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    compra = models.ForeignKey(CompraInventario, on_delete=models.PROTECT, related_name='comprobantes_egreso')
    proveedor = models.ForeignKey(Proveedor, on_delete=models.PROTECT, null=True, blank=True)
    pago = models.OneToOneField(PagoCompra, on_delete=models.CASCADE, related_name='comprobante')

    numero_comprobante = models.CharField(max_length=20, blank=True, null=True, unique=True)
    proveedor_nombre = models.CharField(max_length=200)
    fecha = models.DateField(default=timezone.now)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    metodo = models.CharField(max_length=20, choices=PagoCompra.METODOS, default='efectivo')
    referencia = models.CharField(max_length=100, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_creacion', '-id']

    def save(self, *args, **kwargs):
        if not self.numero_comprobante:
            ultimo = ComprobanteEgresoCompra.objects.order_by('-id').first()
            siguiente = 1 if not ultimo else ultimo.id + 1
            while True:
                numero = f"EGR-{str(siguiente).zfill(8)}"
                if not ComprobanteEgresoCompra.objects.filter(numero_comprobante=numero).exists():
                    self.numero_comprobante = numero
                    break
                siguiente += 1
        super().save(*args, **kwargs)

    def __str__(self):
        return self.numero_comprobante or f"Egreso {self.pk}"


# ==========================
# FACTURA
# ==========================

class Factura(models.Model):
    NUMERO_FACTURA_REGEX = re.compile(r"^(?P<establecimiento>\d{3})-(?P<punto>\d{3})-(?P<tipo>\d{2})-(?P<correlativo>\d{8})$")

    ESTADOS = (
        ('borrador', 'Borrador'),
        ('emitida', 'Emitida'),
        ('anulada', 'Anulada'),
    )

    ESTADO_PAGO = (
        ('pendiente', 'Pendiente'),
        ('parcial', 'Parcial'),
        ('pagado', 'Pagado'),
    )

    MONEDAS = (
        ('HNL', 'Lempiras'),
        ('USD', 'Dólares'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT)

    vendedor = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='facturas_vendidas'
    )

    moneda = models.CharField(max_length=3, choices=MONEDAS, default='HNL')
    tipo_cambio = models.DecimalField(max_digits=10, decimal_places=4, default=1)

    fecha_emision = models.DateField(default=timezone.now)
    fecha_vencimiento = models.DateField(blank=True, null=True)

    # 🔥 CAMPOS FISCALES (CORREGIDOS)
    orden_compra_exenta = models.CharField(max_length=100, blank=True, null=True)
    registro_exonerado = models.CharField(max_length=100, blank=True, null=True)
    registro_sag = models.CharField(max_length=100, blank=True, null=True)

    cai = models.ForeignKey(CAI, on_delete=models.PROTECT, null=True, blank=True)
    numero_factura = models.CharField(max_length=20, blank=True, null=True)
    cai_numero = models.CharField(max_length=50, blank=True, null=True)
    cai_establecimiento = models.CharField(max_length=3, blank=True, null=True)
    cai_punto_emision = models.CharField(max_length=3, blank=True, null=True)
    cai_tipo_documento = models.CharField(max_length=2, blank=True, null=True)
    cai_rango_inicial = models.IntegerField(blank=True, null=True)
    cai_rango_final = models.IntegerField(blank=True, null=True)
    cai_fecha_limite = models.DateField(blank=True, null=True)

    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_lempiras = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    estado = models.CharField(max_length=10, choices=ESTADOS, default='borrador')
    estado_pago = models.CharField(max_length=10, choices=ESTADO_PAGO, default='pendiente')
    cotizacion_origen = models.ForeignKey(
        'Cotizacion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='facturas_generadas',
    )

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        self._validar_numero_factura_manual()
        if self.cliente_id and self.empresa_id and self.cliente.empresa_id != self.empresa_id:
            raise ValidationError({'cliente': 'El cliente debe pertenecer a la misma empresa de la factura.'})
        from contabilidad.moneda import validar_moneda_tipo_cambio
        self.moneda, self.tipo_cambio = validar_moneda_tipo_cambio(self.moneda, self.tipo_cambio)
        self.tipo_cambio = self.tipo_cambio.quantize(Decimal('0.0001'))
        if self.pk:
            from contabilidad.models import RegularizacionMonedaFactura
            if RegularizacionMonedaFactura.objects.filter(factura_id=self.pk).exists():
                campos = ['empresa_id', 'cliente_id', 'moneda', 'tipo_cambio', 'subtotal', 'impuesto', 'total', 'fecha_emision', 'estado']
                anterior = type(self).objects.filter(pk=self.pk).values(*campos).first()
                if anterior and any(anterior[campo] != getattr(self, campo) for campo in campos):
                    raise ValidationError('La factura tiene una regularización monetaria documentada. Conserve el documento original y registre un ajuste nuevo.')

    def save(self, *args, **kwargs):
        if self.pk and set(kwargs.get('update_fields') or ()) == {'estado_pago'}:
            return super().save(*args, **kwargs)
        self.full_clean()

        is_new = self.pk is None
        debe_generar_cai = False
        debe_aplicar_numero_manual = False
        original = None
        config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(self.empresa) if self.empresa_id else None

        if is_new and self.estado == 'emitida' and not self.numero_factura:
            debe_generar_cai = True
        elif is_new and self.estado == 'emitida' and self.numero_factura and config_avanzada and config_avanzada.permite_gestion_fiscal_historica:
            debe_aplicar_numero_manual = True

        if not is_new:
            original = Factura.objects.get(pk=self.pk)
            if original.estado == 'borrador' and self.estado == 'emitida' and not self.numero_factura:
                debe_generar_cai = True
            elif (
                self.estado == 'emitida'
                and self.numero_factura
                and config_avanzada
                and config_avanzada.permite_gestion_fiscal_historica
                and (
                    original.estado != self.estado
                    or original.numero_factura != self.numero_factura
                    or original.fecha_emision != self.fecha_emision
                )
            ):
                debe_aplicar_numero_manual = True

        if debe_generar_cai:
            with transaction.atomic():
                self._generar_cai()
                if kwargs.get('update_fields'):
                    kwargs = kwargs.copy()
                    kwargs['update_fields'] = set(kwargs['update_fields']) | {
                        'cai_numero',
                        'cai_establecimiento',
                        'cai_punto_emision',
                        'cai_tipo_documento',
                        'cai_rango_inicial',
                        'cai_rango_final',
                        'cai_fecha_limite',
                        'cai',
                        'numero_factura',
                    }
                super().save(*args, **kwargs)
        elif debe_aplicar_numero_manual:
            with transaction.atomic():
                self._aplicar_numero_factura_manual()
                if kwargs.get('update_fields'):
                    kwargs = kwargs.copy()
                    kwargs['update_fields'] = set(kwargs['update_fields']) | {
                        'cai_numero',
                        'cai_establecimiento',
                        'cai_punto_emision',
                        'cai_tipo_documento',
                        'cai_rango_inicial',
                        'cai_rango_final',
                        'cai_fecha_limite',
                        'cai',
                        'numero_factura',
                    }
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)

    def _obtener_fecha_referencia_cai(self):
        config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(self.empresa)
        fecha_referencia = self.fecha_emision or timezone.now().date()
        if not config_avanzada.permite_cai_historico:
            fecha_referencia = timezone.now().date()
        return fecha_referencia

    def _obtener_queryset_cai_factura(self, usar_bloqueo=False, fecha_referencia=None):
        queryset = CAI.objects
        if usar_bloqueo:
            queryset = queryset.select_for_update()
        fecha_referencia = fecha_referencia or self._obtener_fecha_referencia_cai()
        return queryset.filter(
            empresa=self.empresa,
            uso_documento='factura',
            activo=True,
            fecha_activacion__lte=fecha_referencia,
            fecha_limite__gte=fecha_referencia,
        ).order_by('fecha_activacion', 'fecha_limite', 'fecha_creacion')

    def _descomponer_numero_factura(self):
        numero = (self.numero_factura or '').strip()
        coincidencia = self.NUMERO_FACTURA_REGEX.match(numero)
        if not coincidencia:
            raise ValidationError(
                "El numero manual debe tener el formato 000-000-00-00000000."
            )
        datos = coincidencia.groupdict()
        datos["correlativo"] = int(datos["correlativo"])
        return datos

    def _obtener_cai_para_numero_manual(self, usar_bloqueo=False):
        datos = self._descomponer_numero_factura()
        fecha_referencia = self.fecha_emision or timezone.now().date()
        cai = self._obtener_queryset_cai_factura(
            usar_bloqueo=usar_bloqueo,
            fecha_referencia=fecha_referencia,
        ).filter(
            establecimiento=datos["establecimiento"],
            punto_emision=datos["punto"],
            tipo_documento=datos["tipo"],
            rango_inicial__lte=datos["correlativo"],
            rango_final__gte=datos["correlativo"],
        ).first()
        return cai, datos["correlativo"]

    def _validar_numero_factura_manual(self):
        if not self.numero_factura or not self.empresa_id:
            return

        factura_duplicada = Factura.objects.filter(
            empresa=self.empresa,
            numero_factura__iexact=self.numero_factura.strip(),
        )
        if self.pk:
            factura_duplicada = factura_duplicada.exclude(pk=self.pk)
        if factura_duplicada.exists():
            raise ValidationError(
                {"numero_factura": "Ya existe una factura con este numero en esta empresa."}
            )

        cai, correlativo = self._obtener_cai_para_numero_manual()
        if not cai:
            raise ValidationError(
                {"numero_factura": "No existe un CAI que cubra este numero para la fecha de la factura."}
            )

        if correlativo > cai.rango_final:
            raise ValidationError(
                {"numero_factura": "El correlativo manual excede el rango final del CAI seleccionado."}
            )

    def _generar_cai(self):
        fecha_referencia = self._obtener_fecha_referencia_cai()

        cai = self._obtener_queryset_cai_factura(
            usar_bloqueo=True,
            fecha_referencia=fecha_referencia,
        ).filter(
            correlativo_actual__lt=F('rango_final')
        ).first()

        if not cai:
            raise ValueError("No existe un CAI disponible para la fecha seleccionada.")

        siguiente = cai.correlativo_actual + 1
        correlativos_usados = set()
        facturas_con_numero = Factura.objects.filter(
            empresa=self.empresa,
            cai=cai,
        ).exclude(numero_factura__isnull=True).exclude(numero_factura__exact="")
        if self.pk:
            facturas_con_numero = facturas_con_numero.exclude(pk=self.pk)

        for numero in facturas_con_numero.values_list("numero_factura", flat=True):
            coincidencia = self.NUMERO_FACTURA_REGEX.match((numero or "").strip())
            if coincidencia:
                correlativos_usados.add(int(coincidencia.group("correlativo")))

        while siguiente in correlativos_usados and siguiente <= cai.rango_final:
            siguiente += 1

        if siguiente > cai.rango_final:
            raise ValueError("No existe un correlativo libre dentro del rango del CAI seleccionado.")

        self.numero_factura = (
            f"{cai.establecimiento}-"
            f"{cai.punto_emision}-"
            f"{cai.tipo_documento}-"
            f"{str(siguiente).zfill(8)}"
        )

        self.cai = cai
        self._guardar_snapshot_cai(cai)
        cai.correlativo_actual = siguiente
        cai.save(update_fields=['correlativo_actual'])

    def _aplicar_numero_factura_manual(self):
        cai, _correlativo = self._obtener_cai_para_numero_manual(usar_bloqueo=True)
        if not cai:
            raise ValueError("No existe un CAI que cubra este numero para la fecha de la factura.")

        self.numero_factura = self.numero_factura.strip()
        self.cai = cai
        self._guardar_snapshot_cai(cai)

    def _guardar_snapshot_cai(self, cai):
        self.cai_numero = cai.numero_cai
        self.cai_establecimiento = cai.establecimiento
        self.cai_punto_emision = cai.punto_emision
        self.cai_tipo_documento = cai.tipo_documento
        self.cai_rango_inicial = cai.rango_inicial
        self.cai_rango_final = cai.rango_final
        self.cai_fecha_limite = cai.fecha_limite

    def emitir(self):
        with transaction.atomic():
            factura = Factura.objects.select_for_update().get(pk=self.pk)
            factura.estado = 'emitida'
            factura.save(update_fields=['estado', 'numero_factura', 'cai'])
            self.estado = factura.estado
            self.numero_factura = factura.numero_factura
            self.cai = factura.cai

    def calcular_totales(self):

        subtotal_general = 0
        impuesto_general = 0

        for linea in self.lineas.all():
            subtotal_general += linea.subtotal
            impuesto_general += linea.impuesto_monto

        self.subtotal = subtotal_general
        self.impuesto = impuesto_general
        self.total = subtotal_general + impuesto_general

        from contabilidad.moneda import convertir_a_lempiras
        self.total_lempiras = convertir_a_lempiras(self.total, self.moneda, self.tipo_cambio)

    def actualizar_estado_pago(self):

        total_pagado = self.total_pagado
        total_documento = self.total_documento_ajustado

        if total_documento <= 0:
            self.estado_pago = 'pagado'
        elif total_pagado <= 0:
            self.estado_pago = 'pendiente'
        elif total_pagado < total_documento:
            self.estado_pago = 'parcial'
        else:
            self.estado_pago = 'pagado'

        self.save(update_fields=['estado_pago'])

    @property
    def total_pagado(self):
        return sum((p.total_aplicado for p in self.pagos_facturacion.filter(anulado=False)), Decimal('0.00'))

    @property
    def subtotal_pagado(self):
        return sum((Decimal(p.subtotal_aplicado or 0) for p in self.pagos_facturacion.filter(anulado=False)), Decimal('0.00'))

    @property
    def impuesto_pagado(self):
        return sum((Decimal(p.impuesto_aplicado or 0) for p in self.pagos_facturacion.filter(anulado=False)), Decimal('0.00'))

    @property
    def tiene_pagos_registrados(self):
        # Incluso un cobro anulado conserva recibos y respaldo contable.
        return self.pagos_facturacion.exists()

    @property
    def saldo_pendiente(self):
        if self.estado == 'anulada':
            return Decimal('0.00')
        saldo = self.total_documento_ajustado - self.total_pagado
        return saldo if saldo > 0 else Decimal('0.00')

    @property
    def total_notas_credito(self):
        return sum(
            (n.total for n in self.notas_credito.filter(estado='emitida')),
            Decimal('0.00')
        )

    @property
    def total_documento_ajustado(self):
        if self.estado == 'anulada':
            return Decimal('0.00')
        ajustado = self.total - self.total_notas_credito
        return ajustado if ajustado > 0 else Decimal('0.00')

    @property
    def subtotal_documento_ajustado(self):
        if self.estado == 'anulada':
            return Decimal('0.00')
        subtotal_creditos = sum(
            (Decimal(n.subtotal or 0) for n in self.notas_credito.filter(estado='emitida')),
            Decimal('0.00')
        )
        ajustado = Decimal(self.subtotal or 0) - subtotal_creditos
        return ajustado if ajustado > 0 else Decimal('0.00')

    @property
    def impuesto_documento_ajustado(self):
        if self.estado == 'anulada':
            return Decimal('0.00')
        impuesto_creditos = sum(
            (Decimal(n.impuesto or 0) for n in self.notas_credito.filter(estado='emitida')),
            Decimal('0.00')
        )
        ajustado = Decimal(self.impuesto or 0) - impuesto_creditos
        return ajustado if ajustado > 0 else Decimal('0.00')

    @property
    def subtotal_pendiente_cobro(self):
        pendiente = self.subtotal_documento_ajustado - self.subtotal_pagado
        return pendiente if pendiente > 0 else Decimal('0.00')

    @property
    def impuesto_pendiente_cobro(self):
        pendiente = self.impuesto_documento_ajustado - self.impuesto_pagado
        return pendiente if pendiente > 0 else Decimal('0.00')

    @property
    def tiene_notas_credito_activas(self):
        return self.notas_credito.exclude(estado='anulada').exists()

    @property
    def puede_editar_emitida(self):
        if self.estado != 'emitida':
            return True
        return not self.tiene_pagos_registrados and not self.tiene_notas_credito_activas

    @property
    def motivo_bloqueo_edicion(self):
        if self.estado != 'emitida':
            return ""
        if self.tiene_pagos_registrados:
            return "La factura ya tiene pagos registrados."
        if self.tiene_notas_credito_activas:
            return "La factura ya tiene notas de crédito relacionadas."
        return ""

    def resumen_fiscal(self):

        resumen = {
            "base_15": Decimal('0.00'),
            "base_18": Decimal('0.00'),
            "base_exento": Decimal('0.00'),
            "base_exonerado": Decimal('0.00'),
            "isv_15": Decimal('0.00'),
            "isv_18": Decimal('0.00'),
            "descuento_total": Decimal('0.00'),  # 🔥 NUEVO
        }

        if self.estado == 'anulada':
            return resumen

        for linea in self.lineas.all():

            resumen["descuento_total"] += linea.descuento_monto  # 🔥

            nombre = linea.impuesto.nombre.lower()
            porcentaje = float(linea.impuesto.porcentaje)

            if porcentaje == 15:
                resumen["base_15"] += linea.subtotal
                resumen["isv_15"] += linea.impuesto_monto

            elif porcentaje == 18:
                resumen["base_18"] += linea.subtotal
                resumen["isv_18"] += linea.impuesto_monto

            elif porcentaje == 0:
                if "exoner" in nombre:
                    resumen["base_exonerado"] += linea.subtotal
                else:
                    resumen["base_exento"] += linea.subtotal

        return resumen

    def total_en_letras(self):
        return _monto_en_letras_con_centavos(self.total_documento_ajustado, self.moneda)

    def __str__(self):
        return self.numero_factura or "Factura sin número"


    @property
    def cai_numero_historico(self):
        return self.cai_numero or (self.cai.numero_cai if self.cai else None)

    @property
    def cai_establecimiento_historico(self):
        return self.cai_establecimiento or (self.cai.establecimiento if self.cai else None)

    @property
    def cai_punto_emision_historico(self):
        return self.cai_punto_emision or (self.cai.punto_emision if self.cai else None)

    @property
    def cai_tipo_documento_historico(self):
        return self.cai_tipo_documento or (self.cai.tipo_documento if self.cai else None)

    @property
    def cai_rango_inicial_historico(self):
        return self.cai_rango_inicial if self.cai_rango_inicial is not None else (self.cai.rango_inicial if self.cai else None)

    @property
    def cai_rango_final_historico(self):
        return self.cai_rango_final if self.cai_rango_final is not None else (self.cai.rango_final if self.cai else None)

    @property
    def cai_fecha_limite_historico(self):
        return self.cai_fecha_limite or (self.cai.fecha_limite if self.cai else None)


# ==========================
# NOTA DE CREDITO
# ==========================

class NotaCredito(models.Model):

    ESTADOS = (
        ('borrador', 'Borrador'),
        ('emitida', 'Emitida'),
        ('anulada', 'Anulada'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    factura_origen = models.ForeignKey(
        Factura,
        on_delete=models.PROTECT,
        related_name='notas_credito'
    )
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT)
    vendedor = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notas_credito_emitidas'
    )

    moneda = models.CharField(max_length=3, choices=Factura.MONEDAS, default='HNL')
    tipo_cambio = models.DecimalField(max_digits=10, decimal_places=4, default=1)

    fecha_emision = models.DateField(default=timezone.now)
    motivo = models.TextField(blank=True, null=True)

    cai = models.ForeignKey(CAI, on_delete=models.PROTECT, null=True, blank=True)
    numero_nota = models.CharField(max_length=20, blank=True, null=True)
    cai_numero = models.CharField(max_length=50, blank=True, null=True)
    cai_establecimiento = models.CharField(max_length=3, blank=True, null=True)
    cai_punto_emision = models.CharField(max_length=3, blank=True, null=True)
    cai_tipo_documento = models.CharField(max_length=2, blank=True, null=True)
    cai_rango_inicial = models.IntegerField(blank=True, null=True)
    cai_rango_final = models.IntegerField(blank=True, null=True)
    cai_fecha_limite = models.DateField(blank=True, null=True)

    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_lempiras = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    estado = models.CharField(max_length=10, choices=ESTADOS, default='borrador')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.pk:
            from contabilidad.models import AsientoContable, RegularizacionMonedaFactura
            revision = RegularizacionMonedaFactura.objects.filter(factura_id=self.factura_origen_id).first()
            if revision and AsientoContable.objects.filter(
                empresa_id=revision.empresa_id, documento_tipo='nota_credito', documento_id=self.pk,
                fecha_creacion__lte=revision.fecha_creacion, estado='contabilizado',
            ).exists():
                raise ValidationError('Esta nota de crédito pertenece a una regularización monetaria documentada. Conserve el original y registre un ajuste nuevo.')
        if self.cliente_id and self.empresa_id and self.cliente.empresa_id != self.empresa_id:
            raise ValidationError({'cliente': 'El cliente debe pertenecer a la misma empresa de la nota de crédito.'})
        if self.cliente_id and self.factura_origen_id and self.cliente_id != self.factura_origen.cliente_id:
            raise ValidationError({'cliente': 'El cliente debe ser el mismo de la factura original.'})
        from contabilidad.moneda import validar_moneda_tipo_cambio
        if self.factura_origen_id:
            self.moneda = self.factura_origen.moneda
            self.tipo_cambio = self.factura_origen.tipo_cambio
        self.moneda, self.tipo_cambio = validar_moneda_tipo_cambio(self.moneda, self.tipo_cambio)
        self.tipo_cambio = self.tipo_cambio.quantize(Decimal('0.0001'))
        if self.estado == 'emitida' and self.pk:
            from .costos_inventario import validar_devoluciones_nota
            validar_devoluciones_nota(self)

        if self.factura_origen_id and self.empresa_id and self.factura_origen.empresa_id != self.empresa_id:
            raise ValidationError("La factura origen no pertenece a la empresa seleccionada.")

        if self.estado == 'emitida' and self.factura_origen_id:
            if self.factura_origen.estado != 'emitida':
                raise ValidationError("Solo se pueden emitir notas de credito sobre facturas emitidas.")

            total_otras_notas = self.factura_origen.notas_credito.filter(
                estado='emitida'
            ).exclude(pk=self.pk).aggregate(
                total=models.Sum('total')
            )['total'] or Decimal('0.00')

            disponible = self.factura_origen.total - total_otras_notas

            if self.total <= 0:
                raise ValidationError("La nota de credito emitida debe tener un total mayor que cero.")

            if self.total > disponible:
                raise ValidationError("La nota de credito no puede exceder el saldo disponible de la factura.")

    def save(self, *args, **kwargs):

        self.full_clean()

        is_new = self.pk is None
        debe_generar_cai = False

        if is_new and self.estado == 'emitida':
            debe_generar_cai = True

        if not is_new:
            original = NotaCredito.objects.get(pk=self.pk)
            if original.estado == 'borrador' and self.estado == 'emitida' and not self.numero_nota:
                debe_generar_cai = True

        if debe_generar_cai:
            with transaction.atomic():
                self._generar_cai()
                if kwargs.get('update_fields'):
                    kwargs = kwargs.copy()
                    kwargs['update_fields'] = set(kwargs['update_fields']) | {
                        'cai_numero',
                        'cai_establecimiento',
                        'cai_punto_emision',
                        'cai_tipo_documento',
                        'cai_rango_inicial',
                        'cai_rango_final',
                        'cai_fecha_limite',
                        'cai',
                        'numero_nota',
                    }
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)

    def _generar_cai(self):
        config_avanzada = ConfiguracionAvanzadaEmpresa.para_empresa(self.empresa)
        fecha_referencia = self.fecha_emision or timezone.now().date()
        if not config_avanzada.permite_cai_historico:
            fecha_referencia = timezone.now().date()

        cai = CAI.objects.select_for_update().filter(
            empresa=self.empresa,
            uso_documento='nota_credito',
            activo=True,
            fecha_activacion__lte=fecha_referencia,
            fecha_limite__gte=fecha_referencia,
            correlativo_actual__lt=F('rango_final')
        ).order_by('fecha_activacion', 'fecha_limite', 'fecha_creacion').first()

        if not cai:
            raise ValueError("No existe un CAI disponible para la fecha seleccionada en la nota de credito.")

        siguiente = cai.correlativo_actual + 1

        self.numero_nota = (
            f"{cai.establecimiento}-"
            f"{cai.punto_emision}-"
            f"{cai.tipo_documento}-"
            f"{str(siguiente).zfill(8)}"
        )

        self.cai = cai
        self._guardar_snapshot_cai(cai)
        cai.correlativo_actual = siguiente
        cai.save(update_fields=['correlativo_actual'])

    def _guardar_snapshot_cai(self, cai):
        self.cai_numero = cai.numero_cai
        self.cai_establecimiento = cai.establecimiento
        self.cai_punto_emision = cai.punto_emision
        self.cai_tipo_documento = cai.tipo_documento
        self.cai_rango_inicial = cai.rango_inicial
        self.cai_rango_final = cai.rango_final
        self.cai_fecha_limite = cai.fecha_limite

    def calcular_totales(self):

        subtotal_general = Decimal('0.00')
        impuesto_general = Decimal('0.00')

        for linea in self.lineas.all():
            subtotal_general += linea.subtotal
            impuesto_general += linea.impuesto_monto

        self.subtotal = subtotal_general
        self.impuesto = impuesto_general
        self.total = subtotal_general + impuesto_general

        from contabilidad.moneda import convertir_a_lempiras
        self.total_lempiras = convertir_a_lempiras(self.total, self.moneda, self.tipo_cambio)

    def resumen_fiscal(self):
        resumen = {
            "base_15": 0,
            "base_18": 0,
            "base_exento": 0,
            "base_exonerado": 0,
            "isv_15": 0,
            "isv_18": 0,
            "descuento_total": 0,
        }

        for linea in self.lineas.all():
            resumen["descuento_total"] += linea.descuento_monto

            nombre = linea.impuesto.nombre.lower()
            porcentaje = float(linea.impuesto.porcentaje)

            if porcentaje == 15:
                resumen["base_15"] += linea.subtotal
                resumen["isv_15"] += linea.impuesto_monto
            elif porcentaje == 18:
                resumen["base_18"] += linea.subtotal
                resumen["isv_18"] += linea.impuesto_monto
            elif porcentaje == 0:
                if "exoner" in nombre:
                    resumen["base_exonerado"] += linea.subtotal
                else:
                    resumen["base_exento"] += linea.subtotal

        return resumen

    def total_en_letras(self):
        return _monto_en_letras_con_centavos(self.total, self.moneda)

    @property
    def cai_numero_historico(self):
        return self.cai_numero or (self.cai.numero_cai if self.cai else None)

    @property
    def cai_establecimiento_historico(self):
        return self.cai_establecimiento or (self.cai.establecimiento if self.cai else None)

    @property
    def cai_punto_emision_historico(self):
        return self.cai_punto_emision or (self.cai.punto_emision if self.cai else None)

    @property
    def cai_tipo_documento_historico(self):
        return self.cai_tipo_documento or (self.cai.tipo_documento if self.cai else None)

    @property
    def cai_rango_inicial_historico(self):
        return self.cai_rango_inicial if self.cai_rango_inicial is not None else (self.cai.rango_inicial if self.cai else None)

    @property
    def cai_rango_final_historico(self):
        return self.cai_rango_final if self.cai_rango_final is not None else (self.cai.rango_final if self.cai else None)

    @property
    def cai_fecha_limite_historico(self):
        return self.cai_fecha_limite or (self.cai.fecha_limite if self.cai else None)

    def __str__(self):
        return self.numero_nota or f"NC borrador {self.id}"


# ==========================
# LINEA FACTURA
# ==========================

class CorreccionNumeroFactura(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="correcciones_numero_factura",
    )
    factura = models.ForeignKey(
        Factura,
        on_delete=models.PROTECT,
        related_name="correcciones_numero",
    )
    numero_anterior = models.CharField(max_length=20)
    numero_nuevo = models.CharField(max_length=20)
    cai_anterior = models.CharField(max_length=50, blank=True, null=True)
    cai_nuevo = models.CharField(max_length=50, blank=True, null=True)
    motivo = models.TextField()
    realizado_por = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="correcciones_numero_factura",
    )
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "Correccion de numero de factura"
        verbose_name_plural = "Correcciones de numero de factura"

    def __str__(self):
        return f"{self.numero_anterior} -> {self.numero_nuevo}"


class LineaFactura(models.Model):

    factura = models.ForeignKey(
        Factura,
        on_delete=models.CASCADE,
        related_name="lineas"
    )

    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, null=True, blank=True)
    descripcion_manual = models.CharField(max_length=255, blank=True, null=True)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=2)
    precio_incluye_impuesto = models.BooleanField(default=False)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    costo_contable_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, editable=False)

    comentario = models.TextField(blank=True, null=True)

    # 🔥 NUEVO DESCUENTO
    descuento_porcentaje = models.DecimalField(max_digits=5, decimal_places=2, default=0, blank=True, null=True)
    descuento_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.ForeignKey(TipoImpuesto, on_delete=models.PROTECT)
    impuesto_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def clean(self):
        super().clean()
        if self.producto_id and self.factura_id and self.producto.empresa_id != self.factura.empresa_id:
            raise ValidationError({'producto': 'El producto debe pertenecer a la misma empresa de la factura.'})
        if self.descripcion_manual:
            self.descripcion_manual = self.descripcion_manual.strip()
        if not self.producto and not self.descripcion_manual:
            raise ValidationError({
                "producto": "Selecciona un producto o escribe una descripcion manual para la linea."
            })

    def save(self, *args, **kwargs):
        self.full_clean()

        if self._state.adding and self.producto_id and not self.costo_unitario:
            self.costo_unitario = self.producto.costo_promedio or Decimal('0')

        self.calcular_importes()
        super().save(*args, **kwargs)

    def calcular_importes(self):
        """Calcula los importes de la línea sin validarla ni persistirla."""
        subtotal_base = (self.cantidad * self.precio_unitario).quantize(DOS_DECIMALES)
        descuento = self.descuento_porcentaje or Decimal('0')
        if self.precio_incluye_impuesto and self.impuesto.porcentaje:
            divisor = Decimal('1') + (self.impuesto.porcentaje / Decimal('100'))
            total_final = (
                subtotal_base - (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            ).quantize(DOS_DECIMALES)
            subtotal_sin_descuento = (subtotal_base / divisor).quantize(DOS_DECIMALES)
            self.subtotal = (total_final / divisor).quantize(DOS_DECIMALES)
            self.descuento_monto = (subtotal_sin_descuento - self.subtotal).quantize(DOS_DECIMALES)
            self.impuesto_monto = (total_final - self.subtotal).quantize(DOS_DECIMALES)
        else:
            self.descuento_monto = (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            self.subtotal = (subtotal_base - self.descuento_monto).quantize(DOS_DECIMALES)
            self.impuesto_monto = (self.subtotal * (self.impuesto.porcentaje / Decimal('100'))).quantize(DOS_DECIMALES)

    @property
    def total_linea(self):
        return ((self.subtotal or Decimal('0.00')) + (self.impuesto_monto or Decimal('0.00'))).quantize(DOS_DECIMALES)

    @property
    def descripcion_visual(self):
        if self.producto_id and self.producto:
            return self.producto.nombre
        return self.descripcion_manual or "Linea sin descripcion"

    def __str__(self):
        return self.descripcion_visual


class Cotizacion(models.Model):
    ESTADOS = (
        ('borrador', 'Borrador'),
        ('enviada', 'Enviada'),
        ('aprobada', 'Aprobada'),
        ('rechazada', 'Rechazada'),
        ('convertida', 'Convertida a factura'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='cotizaciones')
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='cotizaciones')
    vendedor = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cotizaciones_vendidas',
    )
    numero = models.CharField(max_length=30, blank=True, null=True)
    fecha = models.DateField(default=timezone.now)
    fecha_vencimiento = models.DateField(blank=True, null=True)
    moneda = models.CharField(max_length=3, choices=Factura.MONEDAS, default='HNL')
    tipo_cambio = models.DecimalField(max_digits=10, decimal_places=4, default=1)
    asunto = models.CharField(max_length=180, blank=True, null=True)
    condiciones = models.TextField(blank=True, null=True)
    notas = models.TextField(blank=True, null=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_lempiras = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    estado = models.CharField(max_length=12, choices=ESTADOS, default='borrador')
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha', '-fecha_creacion']
        unique_together = [('empresa', 'numero')]
        verbose_name = 'Cotizacion'
        verbose_name_plural = 'Cotizaciones'

    def save(self, *args, **kwargs):
        if not self.numero and self.empresa_id:
            self.numero = self._generar_numero()
        super().save(*args, **kwargs)

    def _generar_numero(self):
        anio = (self.fecha or timezone.localdate()).year
        prefijo = f"COT-{anio}-"
        existentes = Cotizacion.objects.filter(
            empresa=self.empresa,
            numero__startswith=prefijo,
        ).values_list('numero', flat=True)
        mayor = 0
        for numero in existentes:
            try:
                mayor = max(mayor, int(str(numero).replace(prefijo, "")))
            except (TypeError, ValueError):
                continue
        return f"{prefijo}{mayor + 1:05d}"

    def calcular_totales(self):
        subtotal_general = Decimal('0.00')
        impuesto_general = Decimal('0.00')
        for linea in self.lineas.all():
            subtotal_general += linea.subtotal
            impuesto_general += linea.impuesto_monto
        self.subtotal = subtotal_general.quantize(DOS_DECIMALES)
        self.impuesto = impuesto_general.quantize(DOS_DECIMALES)
        self.total = (self.subtotal + self.impuesto).quantize(DOS_DECIMALES)
        from contabilidad.moneda import convertir_a_lempiras
        self.total_lempiras = convertir_a_lempiras(self.total, self.moneda, self.tipo_cambio)

    @property
    def factura_generada(self):
        return self.facturas_generadas.first()

    def total_en_letras(self):
        return _monto_en_letras_con_centavos(self.total, self.moneda)

    def __str__(self):
        return self.numero or f"Cotizacion {self.id or 'nueva'}"


class LineaCotizacion(models.Model):
    cotizacion = models.ForeignKey(
        Cotizacion,
        on_delete=models.CASCADE,
        related_name='lineas',
    )
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, null=True, blank=True)
    descripcion_manual = models.CharField(max_length=255, blank=True, null=True)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=2)
    precio_incluye_impuesto = models.BooleanField(default=False)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    comentario = models.TextField(blank=True, null=True)
    descuento_porcentaje = models.DecimalField(max_digits=5, decimal_places=2, default=0, blank=True, null=True)
    descuento_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.ForeignKey(TipoImpuesto, on_delete=models.PROTECT)
    impuesto_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def clean(self):
        super().clean()
        if self.descripcion_manual:
            self.descripcion_manual = self.descripcion_manual.strip()
        if not self.producto and not self.descripcion_manual:
            raise ValidationError({
                "producto": "Selecciona un producto o escribe una descripcion manual para la linea."
            })

    def save(self, *args, **kwargs):
        self.full_clean()
        if self._state.adding and self.producto_id and not self.costo_unitario:
            self.costo_unitario = self.producto.costo_promedio or Decimal('0')

        subtotal_base = (self.cantidad * self.precio_unitario).quantize(DOS_DECIMALES)
        descuento = self.descuento_porcentaje or Decimal('0')
        if self.precio_incluye_impuesto and self.impuesto.porcentaje:
            divisor = Decimal('1') + (self.impuesto.porcentaje / Decimal('100'))
            total_final = (
                subtotal_base - (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            ).quantize(DOS_DECIMALES)
            subtotal_sin_descuento = (subtotal_base / divisor).quantize(DOS_DECIMALES)
            self.subtotal = (total_final / divisor).quantize(DOS_DECIMALES)
            self.descuento_monto = (subtotal_sin_descuento - self.subtotal).quantize(DOS_DECIMALES)
            self.impuesto_monto = (total_final - self.subtotal).quantize(DOS_DECIMALES)
        else:
            self.descuento_monto = (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            self.subtotal = (subtotal_base - self.descuento_monto).quantize(DOS_DECIMALES)
            self.impuesto_monto = (self.subtotal * (self.impuesto.porcentaje / Decimal('100'))).quantize(DOS_DECIMALES)

        super().save(*args, **kwargs)

    @property
    def total_linea(self):
        return ((self.subtotal or Decimal('0.00')) + (self.impuesto_monto or Decimal('0.00'))).quantize(DOS_DECIMALES)

    @property
    def descripcion_visual(self):
        if self.producto_id and self.producto:
            return self.producto.nombre
        return self.descripcion_manual or "Linea sin descripcion"

    def __str__(self):
        return self.descripcion_visual


class LineaNotaCredito(models.Model):

    nota_credito = models.ForeignKey(
        NotaCredito,
        on_delete=models.CASCADE,
        related_name="lineas"
    )

    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, null=True, blank=True)
    linea_factura_origen = models.ForeignKey(
        LineaFactura,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='devoluciones_nota_credito',
        verbose_name='Línea original de la factura',
    )
    descripcion_manual = models.CharField(max_length=255, blank=True, null=True)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2)
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=2)
    precio_incluye_impuesto = models.BooleanField(default=False)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    costo_contable_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, editable=False)
    comentario = models.TextField(blank=True, null=True)
    descuento_porcentaje = models.DecimalField(max_digits=5, decimal_places=2, default=0, blank=True, null=True)
    descuento_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto = models.ForeignKey(TipoImpuesto, on_delete=models.PROTECT)
    impuesto_monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def clean(self):
        super().clean()
        if self.descripcion_manual:
            self.descripcion_manual = self.descripcion_manual.strip()
        if not self.producto and not self.descripcion_manual:
            raise ValidationError({
                "producto": "Selecciona un producto o escribe una descripcion manual para la linea."
            })
        if self.nota_credito_id and self.producto_id and self.producto.empresa_id != self.nota_credito.empresa_id:
            raise ValidationError({'producto': 'El producto devuelto debe pertenecer a la misma empresa de la nota de crédito.'})
        if self.nota_credito_id:
            from .costos_inventario import validar_cantidad_devolucion
            validar_cantidad_devolucion(self)

    def save(self, *args, **kwargs):
        from contabilidad.models import bloquear_empresas_contables

        with transaction.atomic():
            if self.nota_credito_id:
                bloquear_empresas_contables([self.nota_credito.empresa_id])
            self.full_clean()
            if self.linea_factura_origen_id:
                self.costo_unitario = self.linea_factura_origen.costo_unitario
                if kwargs.get('update_fields'):
                    kwargs['update_fields'] = set(kwargs['update_fields']) | {'linea_factura_origen', 'costo_unitario'}
            self._guardar_importes(*args, **kwargs)

    def _guardar_importes(self, *args, **kwargs):

        subtotal_base = (self.cantidad * self.precio_unitario).quantize(DOS_DECIMALES)
        descuento = self.descuento_porcentaje or Decimal('0')
        if self.precio_incluye_impuesto and self.impuesto.porcentaje:
            divisor = Decimal('1') + (self.impuesto.porcentaje / Decimal('100'))
            total_final = (
                subtotal_base - (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            ).quantize(DOS_DECIMALES)
            subtotal_sin_descuento = (subtotal_base / divisor).quantize(DOS_DECIMALES)
            self.subtotal = (total_final / divisor).quantize(DOS_DECIMALES)
            self.descuento_monto = (subtotal_sin_descuento - self.subtotal).quantize(DOS_DECIMALES)
            self.impuesto_monto = (total_final - self.subtotal).quantize(DOS_DECIMALES)
        else:
            self.descuento_monto = (subtotal_base * (descuento / Decimal('100'))).quantize(DOS_DECIMALES)
            self.subtotal = (subtotal_base - self.descuento_monto).quantize(DOS_DECIMALES)
            self.impuesto_monto = (self.subtotal * (self.impuesto.porcentaje / Decimal('100'))).quantize(DOS_DECIMALES)

        super().save(*args, **kwargs)

    @property
    def total_linea(self):
        return ((self.subtotal or Decimal('0.00')) + (self.impuesto_monto or Decimal('0.00'))).quantize(DOS_DECIMALES)

    @property
    def descripcion_visual(self):
        if self.producto_id and self.producto:
            return self.producto.nombre
        return self.descripcion_manual or "Linea sin descripcion"

    def __str__(self):
        return self.descripcion_visual


# ==========================
# PAGOS DE FACTURA
# ==========================

class PagoFactura(models.Model):

    METODOS = (
        ('efectivo', 'Efectivo'),
        ('transferencia', 'Transferencia'),
        ('tarjeta', 'Tarjeta'),
    )

    factura = models.ForeignKey(
        Factura,
        on_delete=models.CASCADE,
        related_name='pagos_facturacion'
    )

    fecha = models.DateField(default=timezone.now)
    tipo_cambio = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True, default=None)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    retencion_isr = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    retencion_isv = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    proveedor_comision = models.ForeignKey(
        Proveedor,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='comisiones_pagos_factura',
    )
    porcentaje_comision = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    monto_comision = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    comision_retenida_cliente = models.BooleanField(default=False)
    subtotal_aplicado = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    impuesto_aplicado = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    metodo = models.CharField(
        max_length=20,
        choices=METODOS,
        default='efectivo'
    )

    referencia = models.CharField(max_length=100, blank=True, null=True)
    cuenta_financiera = models.ForeignKey(
        'contabilidad.CuentaFinanciera',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='pagos_facturas',
    )
    separar_isv = models.BooleanField(default=False)
    cuenta_financiera_impuesto = models.ForeignKey(
        'contabilidad.CuentaFinanciera',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='pagos_facturas_impuesto',
    )
    cajero = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pagos_facturas_registrados',
    )

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    anulado = models.BooleanField(default=False, db_index=True)
    fecha_anulacion = models.DateField(null=True, blank=True)
    anulado_el = models.DateTimeField(null=True, blank=True)
    anulado_por = models.ForeignKey(
        Usuario, on_delete=models.PROTECT, null=True, blank=True,
        related_name='cobros_anulados',
    )
    motivo_anulacion = models.TextField(blank=True, default='')

    @property
    def total_retenciones(self):
        return (Decimal(self.retencion_isr or 0) + Decimal(self.retencion_isv or 0)).quantize(DOS_DECIMALES)

    @property
    def total_aplicado(self):
        return (Decimal(self.monto or 0) + self.total_retenciones + self.comision_compensada).quantize(DOS_DECIMALES)

    @property
    def comision_compensada(self):
        return Decimal(self.monto_comision or 0).quantize(DOS_DECIMALES) if self.comision_retenida_cliente else Decimal('0.00')

    @property
    def comision_impuesto_compensado(self):
        if self.total_aplicado <= 0:
            return Decimal('0.00')
        return (self.comision_compensada * Decimal(self.impuesto_aplicado or 0) / self.total_aplicado).quantize(
            DOS_DECIMALES, rounding=ROUND_HALF_UP,
        )

    @property
    def total_comision_pagada(self):
        if not self.pk or self.anulado:
            return Decimal('0.00')
        total = self.pagos_comision_proveedor.aggregate(total=models.Sum('monto'))['total'] or Decimal('0.00')
        return Decimal(total).quantize(DOS_DECIMALES)

    @property
    def saldo_comision_pendiente(self):
        if self.anulado:
            return Decimal('0.00')
        saldo = (Decimal(self.monto_comision or 0) - self.total_comision_pagada).quantize(DOS_DECIMALES)
        return saldo if saldo > 0 else Decimal('0.00')

    @property
    def subtotal_recibido(self):
        subtotal = (Decimal(self.subtotal_aplicado or 0) - Decimal(self.retencion_isr or 0)
                    - self.comision_compensada + self.comision_impuesto_compensado).quantize(DOS_DECIMALES)
        return subtotal if subtotal > 0 else Decimal('0.00')

    @property
    def impuesto_recibido(self):
        impuesto = (Decimal(self.impuesto_aplicado or 0) - Decimal(self.retencion_isv or 0)
                    - self.comision_impuesto_compensado).quantize(DOS_DECIMALES)
        return impuesto if impuesto > 0 else Decimal('0.00')

    def recalcular_componentes_pago(self):
        total_aplicado = self.total_aplicado
        pagos_previos = self.factura.pagos_facturacion.filter(anulado=False).exclude(pk=self.pk)
        subtotal_pagado = sum((Decimal(p.subtotal_aplicado or 0) for p in pagos_previos), Decimal('0.00'))
        impuesto_pagado = sum((Decimal(p.impuesto_aplicado or 0) for p in pagos_previos), Decimal('0.00'))
        subtotal_pendiente = self.factura.subtotal_documento_ajustado - subtotal_pagado
        impuesto_pendiente = self.factura.impuesto_documento_ajustado - impuesto_pagado
        subtotal_pendiente = subtotal_pendiente if subtotal_pendiente > 0 else Decimal('0.00')
        impuesto_pendiente = impuesto_pendiente if impuesto_pendiente > 0 else Decimal('0.00')
        total_pendiente = (subtotal_pendiente + impuesto_pendiente).quantize(DOS_DECIMALES)

        if total_aplicado <= 0 or total_pendiente <= 0:
            self.subtotal_aplicado = Decimal('0.00')
            self.impuesto_aplicado = Decimal('0.00')
            return

        if subtotal_pendiente <= 0:
            subtotal_aplicado = Decimal('0.00')
            impuesto_aplicado = total_aplicado
        elif impuesto_pendiente <= 0:
            subtotal_aplicado = total_aplicado
            impuesto_aplicado = Decimal('0.00')
        else:
            proporcion_impuesto = impuesto_pendiente / total_pendiente
            impuesto_aplicado = (total_aplicado * proporcion_impuesto).quantize(DOS_DECIMALES)
            impuesto_aplicado = min(impuesto_aplicado, impuesto_pendiente)
            subtotal_aplicado = (total_aplicado - impuesto_aplicado).quantize(DOS_DECIMALES)

            if subtotal_aplicado > subtotal_pendiente:
                excedente = subtotal_aplicado - subtotal_pendiente
                subtotal_aplicado = subtotal_pendiente
                impuesto_aplicado = (impuesto_aplicado + excedente).quantize(DOS_DECIMALES)

            if impuesto_aplicado > impuesto_pendiente:
                excedente = impuesto_aplicado - impuesto_pendiente
                impuesto_aplicado = impuesto_pendiente
                subtotal_aplicado = (subtotal_aplicado + excedente).quantize(DOS_DECIMALES)

        self.subtotal_aplicado = subtotal_aplicado
        self.impuesto_aplicado = impuesto_aplicado

    def clean(self):
        super().clean()
        if self.anulado or (self.pk and type(self).objects.filter(pk=self.pk, anulado=True).exists()):
            raise ValidationError('El pago anulado conserva su historial y no permite modificaciones. Registra un nuevo pago para corregirlo.')
        if self.fecha_anulacion or self.anulado_el or self.anulado_por_id or self.motivo_anulacion:
            raise ValidationError('Usa la opción Anular pago de la factura para registrar su anulación y reversión contable.')
        if self.pk:
            from contabilidad.models import AsientoContable, RegularizacionMonedaFactura
            revision = RegularizacionMonedaFactura.objects.filter(factura_id=self.factura_id).first()
            if revision and AsientoContable.objects.filter(
                empresa_id=revision.empresa_id, documento_tipo='pago_factura', documento_id=self.pk,
                fecha_creacion__lte=revision.fecha_creacion, estado='contabilizado',
            ).exists():
                raise ValidationError('Este cobro pertenece a una regularización monetaria documentada. Conserve el original y registre un ajuste nuevo.')
        from contabilidad.moneda import validar_moneda_tipo_cambio
        if self.factura_id:
            tasa = self.tipo_cambio if self.tipo_cambio is not None else self.factura.tipo_cambio
            _moneda, self.tipo_cambio = validar_moneda_tipo_cambio(self.factura.moneda, tasa)
        if self.pk and self.pagos_comision_proveedor.exists():
            anterior = type(self).objects.select_related('factura').get(pk=self.pk)
            _moneda, tasa_anterior = validar_moneda_tipo_cambio(
                anterior.factura.moneda, anterior.tipo_cambio or anterior.factura.tipo_cambio,
            )
            if (self.factura_id != anterior.factura_id
                    or self.proveedor_comision_id != anterior.proveedor_comision_id
                    or self.tipo_cambio != tasa_anterior):
                raise ValidationError(
                    'Este cobro tiene pagos de comisión registrados. Conserve la factura, el proveedor y el tipo de cambio para no alterar la obligación ya pagada.'
                )
        if self.monto is None:
            return

        self.retencion_isr = Decimal(self.retencion_isr or 0).quantize(DOS_DECIMALES)
        self.retencion_isv = Decimal(self.retencion_isv or 0).quantize(DOS_DECIMALES)
        self.porcentaje_comision = Decimal(self.porcentaje_comision or 0).quantize(DOS_DECIMALES)
        self.monto_comision = Decimal(self.monto_comision or 0).quantize(DOS_DECIMALES)

        if self.monto < 0:
            raise ValidationError({'monto': 'El monto recibido no puede ser negativo.'})
        if self.retencion_isr < 0:
            raise ValidationError({'retencion_isr': 'La retencion ISR no puede ser negativa.'})
        if self.retencion_isv < 0:
            raise ValidationError({'retencion_isv': 'La retencion ISV no puede ser negativa.'})
        if self.porcentaje_comision < 0 or self.porcentaje_comision > 100:
            raise ValidationError({'porcentaje_comision': 'El porcentaje de comision debe estar entre 0 y 100.'})
        if self.monto_comision < 0:
            raise ValidationError({'monto_comision': 'El monto de comision no puede ser negativo.'})
        if self.monto_comision > 0 and not self.proveedor_comision_id:
            raise ValidationError({'proveedor_comision': 'Selecciona el proveedor al que corresponde la comision.'})
        if self.proveedor_comision_id and self.proveedor_comision.empresa_id != self.factura.empresa_id:
            raise ValidationError({'proveedor_comision': 'El proveedor de la comision debe pertenecer a la misma empresa de la factura.'})
        pagos_externos = self.pagos_comision_proveedor.exclude(metodo='compensacion') if self.pk else None
        if self.comision_retenida_cliente:
            if self.factura.empresa.slug != 'digital_planning':
                raise ValidationError({'comision_retenida_cliente': 'La compensación de comisión está disponible solo para Digital Planning.'})
            if self.monto_comision <= 0 or self.porcentaje_comision <= 0 or not self.proveedor_comision_id:
                raise ValidationError({'comision_retenida_cliente': 'Selecciona el proveedor y un porcentaje de comisión mayor que cero para compensarla.'})
            esperado = (Decimal(self.factura.total or 0) * self.porcentaje_comision / Decimal('100')).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
            if self.monto_comision != esperado:
                raise ValidationError({'monto_comision': 'La comisión retenida debe coincidir con el porcentaje sobre el total de la factura.'})
            if not self.proveedor_comision.activo or self.proveedor_comision.cliente_contable_id:
                raise ValidationError({'proveedor_comision': 'Selecciona un proveedor activo disponible para la comisión.'})
            if pagos_externos is not None and pagos_externos.exists():
                raise ValidationError('Esta comisión ya tiene pagos registrados. Revierte esos pagos antes de compensarla con el cliente.')
        pagado_externo = (pagos_externos.aggregate(total=models.Sum('monto'))['total'] or Decimal('0.00')) if pagos_externos is not None else Decimal('0.00')
        if self.monto_comision < pagado_externo:
            raise ValidationError({
                'monto_comision': 'La comision no puede ser menor que los pagos ya registrados al proveedor.'
            })
        if self.total_aplicado <= 0:
            raise ValidationError('Debes registrar un monto recibido o una retencion mayor que cero.')

        total_pagado = sum((p.total_aplicado for p in self.factura.pagos_facturacion.filter(anulado=False).exclude(pk=self.pk)), Decimal('0.00'))

        saldo_disponible = self.factura.total_documento_ajustado - total_pagado
        if self.total_aplicado > saldo_disponible:
            raise ValidationError({'monto': 'El pago aplicado no puede ser mayor que el saldo pendiente.'})
        self.recalcular_componentes_pago()
        if self.cuenta_financiera_id and self.cuenta_financiera.empresa_id != self.factura.empresa_id:
            raise ValidationError({'cuenta_financiera': 'La cuenta financiera debe pertenecer a la misma empresa de la factura.'})
        if self.cuenta_financiera_impuesto_id and self.cuenta_financiera_impuesto.empresa_id != self.factura.empresa_id:
            raise ValidationError({'cuenta_financiera_impuesto': 'La cuenta financiera del ISV debe pertenecer a la misma empresa de la factura.'})
        if self.retencion_isr > self.subtotal_aplicado:
            raise ValidationError({'retencion_isr': 'La retencion ISR no puede exceder la base aplicada del pago.'})
        if self.retencion_isv > self.impuesto_aplicado:
            raise ValidationError({'retencion_isv': 'La retencion ISV no puede exceder el ISV aplicado del pago.'})
        if self.comision_retenida_cliente and (
            self.retencion_isr + self.comision_compensada - self.comision_impuesto_compensado > self.subtotal_aplicado
            or self.retencion_isv + self.comision_impuesto_compensado > self.impuesto_aplicado
        ):
            raise ValidationError('La comisión compensada y las retenciones exceden los componentes disponibles del cobro.')

    @transaction.atomic
    def save(self, *args, **kwargs):
        type(self.factura.empresa).objects.select_for_update().get(pk=self.factura.empresa_id)
        self.factura = Factura.objects.select_related('empresa').get(pk=self.factura_id)
        self.full_clean()
        if kwargs.get('update_fields'):
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'tipo_cambio', 'subtotal_aplicado', 'impuesto_aplicado'}
            if self.pk:
                anterior = type(self).objects.get(pk=self.pk)
                campos = ('comision_retenida_cliente', 'monto_comision', 'porcentaje_comision', 'proveedor_comision',
                          'monto', 'fecha', 'referencia', 'metodo', 'cajero')
                for nombre in campos:
                    campo = self._meta.get_field(nombre)
                    if (nombre not in kwargs['update_fields'] and campo.attname not in kwargs['update_fields']
                            and getattr(anterior, campo.attname) != getattr(self, campo.attname)):
                        raise ValidationError('Guarda todos los campos modificados del cobro para sincronizar su recibo y compensación.')
        super().save(*args, **kwargs)
        recibo, _creado = ReciboPago.objects.get_or_create(
            pago=self,
            defaults={
                'empresa': self.factura.empresa,
                'factura': self.factura,
                'cliente': self.factura.cliente,
                'fecha': self.fecha,
                'monto': self.monto,
                'metodo': self.metodo,
                'referencia': self.referencia,
                'concepto': f"Pago aplicado a factura {self.factura.numero_factura or self.factura.id}",
            }
        )
        cambios_recibo = []
        for campo, valor in {
            'empresa': self.factura.empresa,
            'factura': self.factura,
            'cliente': self.factura.cliente,
            'fecha': self.fecha,
            'monto': self.monto,
            'metodo': self.metodo,
            'referencia': self.referencia,
        }.items():
            if getattr(recibo, campo) != valor:
                setattr(recibo, campo, valor)
                cambios_recibo.append(campo)
        if cambios_recibo:
            recibo.save(update_fields=cambios_recibo)
        self._sincronizar_compensacion_cliente()
        self.factura.actualizar_estado_pago()

    def _sincronizar_compensacion_cliente(self):
        compensaciones = self.pagos_comision_proveedor.filter(metodo='compensacion')
        if not self.comision_retenida_cliente:
            compensaciones.delete()
            return
        datos = {
            'fecha': self.fecha, 'tipo_cambio': self.tipo_cambio,
            'monto': self.monto_comision, 'cuenta_financiera': None,
            'referencia': self.referencia, 'registrado_por': self.cajero,
            'observacion': f'Comisión retenida por el cliente y liquidada por compensación en factura {self.factura.numero_factura or self.factura_id}.',
        }
        compensacion, creada = PagoComisionProveedor.objects.get_or_create(
            comision_origen=self, metodo='compensacion', defaults=datos,
        )
        if not creada:
            compensacion.comision_origen = self
            cambios = []
            for campo, valor in datos.items():
                if getattr(compensacion, campo) != valor:
                    setattr(compensacion, campo, valor)
                    cambios.append(campo)
            if cambios:
                compensacion.save(update_fields=cambios)

    def __str__(self):
        return f"Pago {self.monto} - Factura {self.factura.numero_factura}"


class PagoComisionProveedor(models.Model):
    METODOS = (
        ('efectivo', 'Efectivo'),
        ('tarjeta', 'Tarjeta'),
        ('transferencia', 'Transferencia'),
        ('cheque', 'Cheque'),
        ('compensacion', 'Compensación con cliente'),
    )

    comision_origen = models.ForeignKey(
        PagoFactura,
        on_delete=models.CASCADE,
        related_name='pagos_comision_proveedor',
    )
    fecha = models.DateField(default=timezone.now)
    tipo_cambio = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True, default=None)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    metodo = models.CharField(max_length=20, choices=METODOS, default='transferencia')
    cuenta_financiera = models.ForeignKey(
        'contabilidad.CuentaFinanciera',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='pagos_comisiones_proveedores',
    )
    referencia = models.CharField(max_length=100, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    registrado_por = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pagos_comisiones_proveedores_registrados',
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        constraints = [
            models.UniqueConstraint(fields=['comision_origen'], condition=models.Q(metodo='compensacion'), name='comision_compensacion_unica'),
            models.CheckConstraint(condition=(models.Q(metodo='compensacion', cuenta_financiera__isnull=True)
                                              | (~models.Q(metodo='compensacion') & models.Q(cuenta_financiera__isnull=False))),
                                   name='comision_cuenta_segun_metodo'),
        ]

    @property
    def proveedor(self):
        return self.comision_origen.proveedor_comision

    @property
    def empresa(self):
        return self.comision_origen.factura.empresa

    def clean(self):
        super().clean()
        if self.comision_origen_id and self.comision_origen.anulado:
            raise ValidationError('El cobro que generó esta comisión está anulado. No permite registrar ni modificar pagos de comisión.')
        from contabilidad.moneda import validar_moneda_tipo_cambio
        if self.comision_origen_id:
            origen = self.comision_origen
            tasa = self.tipo_cambio if self.tipo_cambio is not None else (origen.tipo_cambio or origen.factura.tipo_cambio)
            _moneda, self.tipo_cambio = validar_moneda_tipo_cambio(origen.factura.moneda, tasa)
        self.monto = Decimal(self.monto or 0).quantize(DOS_DECIMALES)
        if self.monto <= 0:
            raise ValidationError({'monto': 'El pago debe ser mayor que cero.'})
        if self.pk and type(self).objects.filter(pk=self.pk, metodo='compensacion').exists() and self.metodo != 'compensacion':
            raise ValidationError('La compensación automática se modifica desde el cobro de la factura.')
        if self.metodo == 'compensacion':
            origen = self.comision_origen
            if (origen.factura.empresa.slug != 'digital_planning' or not origen.comision_retenida_cliente
                    or self.cuenta_financiera_id or self.monto != origen.monto_comision
                    or self.fecha != origen.fecha or self.tipo_cambio != origen.tipo_cambio):
                raise ValidationError('La compensación debe coincidir con la comisión retenida, fecha y tipo de cambio del cobro de Digital Planning.')
        elif not self.cuenta_financiera_id:
            raise ValidationError({'cuenta_financiera': 'Selecciona una cuenta financiera para pagar la comisión.'})
        elif self.comision_origen.comision_retenida_cliente:
            raise ValidationError('Esta comisión ya se liquida automáticamente por compensación con el cliente.')
        if Decimal(self.comision_origen.monto_comision or 0) <= 0:
            raise ValidationError('La comision seleccionada no tiene un saldo valido por pagar.')
        total_pagado = self.comision_origen.pagos_comision_proveedor.exclude(pk=self.pk).aggregate(
            total=models.Sum('monto')
        )['total'] or Decimal('0.00')
        saldo = Decimal(self.comision_origen.monto_comision or 0) - Decimal(total_pagado)
        if self.monto > saldo:
            raise ValidationError({'monto': 'El pago no puede superar el saldo pendiente de la comision.'})
        if self.cuenta_financiera_id and self.cuenta_financiera.empresa_id != self.empresa.id:
            raise ValidationError({'cuenta_financiera': 'La cuenta financiera debe pertenecer a la empresa de la comision.'})

    @transaction.atomic
    def save(self, *args, **kwargs):
        type(self.empresa).objects.select_for_update().get(pk=self.empresa.pk)
        self.comision_origen = PagoFactura.objects.select_related('factura__empresa', 'proveedor_comision').get(pk=self.comision_origen_id)
        self.full_clean()
        if kwargs.get('update_fields'):
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'tipo_cambio'}
        super().save(*args, **kwargs)

    def __str__(self):
        proveedor = self.proveedor.nombre if self.comision_origen.proveedor_comision_id else 'Proveedor'
        return f"Pago de comision {self.monto} - {proveedor}"


class CierreCaja(models.Model):
    TURNOS = (
        ('general', 'General'),
        ('manana', 'Manana'),
        ('tarde', 'Tarde'),
        ('noche', 'Noche'),
    )
    ESTADOS = (
        ('cerrado', 'Cerrado'),
        ('revisado', 'Revisado'),
        ('anulado', 'Anulado'),
    )

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='cierres_caja')
    cajero = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='cierres_caja')
    fecha = models.DateField(default=timezone.now)
    turno = models.CharField(max_length=20, choices=TURNOS, default='general')
    efectivo_sistema = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tarjeta_sistema = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    transferencia_sistema = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    efectivo_reportado = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tarjeta_reportado = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    transferencia_reportado = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    observacion = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default='cerrado')
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-creado_en']
        unique_together = ('empresa', 'cajero', 'fecha', 'turno')

    @property
    def total_sistema(self):
        return self.efectivo_sistema + self.tarjeta_sistema + self.transferencia_sistema

    @property
    def total_reportado(self):
        return self.efectivo_reportado + self.tarjeta_reportado + self.transferencia_reportado

    @property
    def diferencia(self):
        return self.total_reportado - self.total_sistema

    def __str__(self):
        return f"Cierre {self.fecha} - {self.cajero}"


class ReciboPago(models.Model):

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    factura = models.ForeignKey(Factura, on_delete=models.PROTECT, related_name='recibos_pago')
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT)
    pago = models.OneToOneField(PagoFactura, on_delete=models.CASCADE, related_name='recibo')

    numero_recibo = models.CharField(max_length=20, blank=True, null=True, unique=True)
    fecha = models.DateField(default=timezone.now)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    metodo = models.CharField(max_length=20, choices=PagoFactura.METODOS, default='efectivo')
    referencia = models.CharField(max_length=100, blank=True, null=True)
    concepto = models.TextField(blank=True, null=True)

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def _siguiente_numero_global():
        ultimo_numero = (
            ReciboPago.objects.exclude(numero_recibo__isnull=True)
            .exclude(numero_recibo__exact="")
            .order_by("-numero_recibo")
            .values_list("numero_recibo", flat=True)
            .first()
        )
        if not ultimo_numero:
            return "REC-00000001"
        try:
            consecutivo = int(str(ultimo_numero).split("-")[-1])
        except (TypeError, ValueError):
            consecutivo = 0
        return f"REC-{str(consecutivo + 1).zfill(8)}"

    @transaction.atomic
    def save(self, *args, **kwargs):
        type(self.empresa).objects.select_for_update().get(pk=self.empresa_id)
        if self.pago_id and PagoFactura.objects.filter(pk=self.pago_id, anulado=True).exists():
            raise ValidationError('El recibo pertenece a un pago anulado y conserva sus datos originales.')
        if not self.numero_recibo:
            self.numero_recibo = self._siguiente_numero_global()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.numero_recibo or f"Recibo {self.pk}"
