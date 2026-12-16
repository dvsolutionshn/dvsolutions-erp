import re
from datetime import datetime

from django import forms
from django.db.models import Sum
from decimal import Decimal
from core.phone_prefixes import PHONE_PREFIX_CHOICES, apply_phone_prefix, normalize_phone_prefix
from core.models import ConfiguracionAvanzadaEmpresa, ConfiguracionPowerBIEmpresa
from .models import CAI, BodegaInventario, CategoriaProductoFarmaceutico, Cliente, ConfiguracionFacturacionEmpresa, EMPRESAS_PRECIO_FINAL_CON_IMPUESTO, ExistenciaLoteBodega, Factura, LoteInventario, PagoComisionProveedor, PagoCompra, PagoFactura, PerfilFarmaceuticoProducto, Producto, PromocionPuntoVenta, Proveedor, ReciboPago, RegistroCompraFiscal, TipoImpuesto
from .lotes import LOT_DUPLICATE_MESSAGE, LOT_EXPIRY_REQUIRED_MESSAGE, parse_vencimiento_lote_rapido

DATE_INPUT_FORMATS_LATAM = ["%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"]
EMPRESAS_COSTO_REAL_INVENTARIO = {"hospital_mia", "medical_spa"}


def configurar_campo_fecha(field, placeholder="dd/mm/aaaa"):
    field.input_formats = DATE_INPUT_FORMATS_LATAM
    field.widget = forms.DateInput(
        format="%d/%m/%Y",
        attrs={
            "type": "text",
            "class": "js-date-picker",
            "placeholder": placeholder,
            "autocomplete": "off",
        },
    )
    return field


class PagoFacturaForm(forms.ModelForm):
    class Meta:
        model = PagoFactura
        fields = [
            'monto', 'tipo_cambio', 'retencion_isr', 'retencion_isv', 'metodo', 'referencia',
            'proveedor_comision', 'porcentaje_comision', 'monto_comision', 'comision_retenida_cliente',
        ]


class ReciboPagoForm(forms.ModelForm):
    class Meta:
        model = ReciboPago
        fields = ['fecha', 'referencia', 'concepto']
        widgets = {
            'fecha': forms.DateInput(attrs={'type': 'date'}),
            'concepto': forms.Textarea(attrs={'rows': 4}),
        }


class CorreccionNumeroFacturaForm(forms.Form):
    numero_factura = forms.RegexField(
        regex=Factura.NUMERO_FACTURA_REGEX,
        max_length=20,
        label="Nuevo numero de factura",
        error_messages={
            "invalid": "Usa el formato 000-000-00-00000000.",
        },
        widget=forms.TextInput(attrs={
            "placeholder": "000-000-00-00000000",
            "autocomplete": "off",
            "inputmode": "numeric",
        }),
    )
    motivo = forms.CharField(
        label="Motivo de la correccion",
        min_length=5,
        max_length=500,
        widget=forms.Textarea(attrs={
            "rows": 4,
            "placeholder": "Indica por que debe corregirse el numero fiscal.",
        }),
    )

    def clean_numero_factura(self):
        return self.cleaned_data["numero_factura"].strip()


class ConfiguracionFacturacionEmpresaForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        permite_plantilla_notas_extensas = kwargs.pop("permite_plantilla_notas_extensas", False)
        permite_plantilla_independiente = kwargs.pop("permite_plantilla_independiente", False)
        super().__init__(*args, **kwargs)
        empresa = self.instance.empresa if getattr(self.instance, "empresa_id", None) else None
        self.fields.pop("precios_incluyen_impuesto", None)
        if not empresa or empresa.slug not in {"hospital_mia", "medical_spa", "demo_1"}:
            self.fields["plantilla_factura_pdf"].choices = [
                choice
                for choice in self.fields["plantilla_factura_pdf"].choices
                if choice[0] != "termica_80mm"
            ]
        if not empresa or "amkt" not in f"{empresa.slug} {empresa.nombre}".lower():
            self.fields["plantilla_factura_pdf"].choices = [
                choice
                for choice in self.fields["plantilla_factura_pdf"].choices
                if choice[0] != "ejecutiva_amkt"
            ]
        if not permite_plantilla_notas_extensas:
            self.fields["plantilla_factura_pdf"].choices = [
                choice
                for choice in self.fields["plantilla_factura_pdf"].choices
                if choice[0] != "notas_extensas"
            ]
        if not permite_plantilla_independiente:
            self.fields["plantilla_factura_pdf"].choices = [
                choice
                for choice in self.fields["plantilla_factura_pdf"].choices
                if choice[0] != "independiente"
            ]

    class Meta:
        model = ConfiguracionFacturacionEmpresa
        fields = [
            'plantilla_factura_pdf',
            'nombre_comercial_documentos',
            'color_primario',
            'color_secundario',
            'logo_ancho_pdf',
            'logo_alto_pdf',
            'mostrar_vendedor',
            'mostrar_descuentos',
            'mostrar_notas_linea',
            'precios_incluyen_impuesto',
            'leyenda_factura',
            'pie_factura',
        ]
        widgets = {
            'color_primario': forms.TextInput(attrs={'type': 'color'}),
            'color_secundario': forms.TextInput(attrs={'type': 'color'}),
            'logo_ancho_pdf': forms.NumberInput(attrs={'min': 40, 'max': 260, 'step': 5}),
            'logo_alto_pdf': forms.NumberInput(attrs={'min': 30, 'max': 160, 'step': 5}),
            'pie_factura': forms.Textarea(attrs={'rows': 3}),
        }
        help_texts = {
            'plantilla_factura_pdf': 'Define que formato usara el boton PDF principal de esta empresa.',
            'nombre_comercial_documentos': 'Si lo indicas, se mostrara en documentos en lugar del nombre legal.',
            'color_primario': 'Color principal para barras, titulos y detalles del documento.',
            'color_secundario': 'Color secundario para degradados o acentos visuales.',
            'logo_ancho_pdf': 'Ajusta el ancho visual del logo en el PDF para acomodarlo al estilo de la empresa.',
            'logo_alto_pdf': 'Ajusta la altura maxima del logo para equilibrarlo mejor dentro del encabezado.',
            'leyenda_factura': 'Texto visible al pie de la factura, por ejemplo una frase comercial.',
            'pie_factura': 'Texto fiscal o comercial adicional para el pie del PDF.',
        }


class ConfiguracionPowerBIForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionPowerBIEmpresa
        fields = [
            "activo",
            "mostrar_en_reportes",
            "titulo_panel",
            "descripcion_panel",
            "url_embed",
            "alto_iframe",
            "usa_token_seguro",
            "workspace_id",
            "report_id",
        ]
        widgets = {
            "descripcion_panel": forms.Textarea(attrs={"rows": 3}),
            "alto_iframe": forms.NumberInput(attrs={"min": 420, "max": 1800, "step": 20}),
        }
        help_texts = {
            "activo": "Activa el panel embebido de Power BI para esta empresa.",
            "mostrar_en_reportes": "Si esta activo, el dashboard se muestra dentro del modulo de reportes.",
            "titulo_panel": "Titulo visible para el bloque BI dentro del ERP.",
            "descripcion_panel": "Texto breve para explicar al usuario que esta viendo en el dashboard.",
            "url_embed": "Pega aqui la URL embed compartida desde Power BI.",
            "alto_iframe": "Altura del panel embebido en pixeles.",
            "usa_token_seguro": "Reserva esta opcion para una futura integracion con token seguro.",
            "workspace_id": "Dato opcional para una integracion avanzada con Power BI.",
            "report_id": "Dato opcional para una integracion avanzada con Power BI.",
        }


class PagoCompraForm(forms.ModelForm):
    class Meta:
        model = PagoCompra
        fields = ['fecha', 'monto', 'metodo', 'cuenta_financiera', 'referencia', 'observacion']
        widgets = {
            'fecha': forms.DateInput(attrs={'type': 'date'}),
            'monto': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'}),
            'referencia': forms.TextInput(),
            'observacion': forms.Textarea(attrs={'rows': 3}),
        }
        error_messages = {
            'monto': {
                'max_decimal_places': 'Use solamente 2 decimales.',
                'invalid': 'Ingrese un monto valido.',
            },
            'cuenta_financiera': {
                'required': 'Seleccione la cuenta financiera de donde salio el pago.',
            },
        }
        help_texts = {
            'fecha': 'Fecha efectiva del pago registrado al proveedor.',
            'monto': 'No puede superar el saldo pendiente de la compra.',
            'metodo': 'Metodo de salida de fondos utilizado para cancelar la compra.',
            'cuenta_financiera': 'Banco, caja o tarjeta desde donde salio el pago.',
            'referencia': 'Numero de transferencia, cheque, lote bancario o referencia interna.',
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        self.fields['observacion'].required = False
        self.fields['fecha'].label = 'Fecha'
        self.fields['monto'].label = 'Monto'
        self.fields['metodo'].label = 'Metodo'
        self.fields['cuenta_financiera'].label = 'Cuenta financiera'
        self.fields['referencia'].label = 'Referencia'
        self.fields['observacion'].label = 'Observacion'
        if empresa:
            from contabilidad.models import CuentaFinanciera

            self.fields['cuenta_financiera'].queryset = CuentaFinanciera.objects.filter(
                empresa=empresa,
                activa=True,
            ).select_related('cuenta_contable').order_by('nombre')
        else:
            self.fields['cuenta_financiera'].queryset = self.fields['cuenta_financiera'].queryset.none()
        self.fields['cuenta_financiera'].required = True
        self.fields['cuenta_financiera'].empty_label = 'Seleccione banco, caja o tarjeta'


class PagoComisionProveedorForm(forms.ModelForm):
    class Meta:
        model = PagoComisionProveedor
        fields = ['fecha', 'monto', 'tipo_cambio', 'metodo', 'cuenta_financiera', 'referencia', 'observacion']
        widgets = {
            'fecha': forms.DateInput(attrs={'type': 'date'}),
            'monto': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'}),
            'observacion': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        self.fields['tipo_cambio'].label = 'Tipo de cambio del pago (HNL por USD)'
        self.fields['tipo_cambio'].help_text = 'Para una comisión en dólares, indique la tasa efectiva del pago. En lempiras se usa 1.'
        self.fields['metodo'].choices = [opcion for opcion in PagoComisionProveedor.METODOS if opcion[0] != 'compensacion']
        self.fields['tipo_cambio'].widget = forms.NumberInput(attrs={'step': '0.000001', 'min': '0.000001'})
        self.fields['cuenta_financiera'].required = True
        self.fields['cuenta_financiera'].empty_label = 'Seleccione banco, caja o tarjeta'
        if empresa:
            from contabilidad.models import CuentaFinanciera
            self.fields['cuenta_financiera'].queryset = CuentaFinanciera.objects.filter(
                empresa=empresa,
                activa=True,
            ).select_related('cuenta_contable').order_by('nombre')
        else:
            self.fields['cuenta_financiera'].queryset = self.fields['cuenta_financiera'].queryset.none()


class ClienteForm(forms.ModelForm):
    prefijo_telefono = forms.ChoiceField(
        required=False,
        choices=PHONE_PREFIX_CHOICES,
        initial="504",
        label="Prefijo telefono",
    )
    prefijo_whatsapp = forms.ChoiceField(
        required=False,
        choices=PHONE_PREFIX_CHOICES,
        initial="504",
        label="Prefijo WhatsApp",
    )

    class Meta:
        model = Cliente
        fields = [
            'nombre',
            'rtn',
            'correo',
            'prefijo_telefono',
            'telefono',
            'prefijo_whatsapp',
            'telefono_whatsapp',
            'fecha_nacimiento',
            'acepta_promociones',
            'canal_preferido',
            'direccion',
            'ciudad',
            'activo',
        ]
        widgets = {
            'fecha_nacimiento': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        self.fields['canal_preferido'].required = False
        self.fields['prefijo_telefono'].initial = normalize_phone_prefix(
            self.initial.get('prefijo_telefono') or self.data.get(self.add_prefix('prefijo_telefono')) or '504'
        )
        self.fields['prefijo_whatsapp'].initial = normalize_phone_prefix(
            self.initial.get('prefijo_whatsapp') or self.data.get(self.add_prefix('prefijo_whatsapp')) or '504'
        )
        if empresa and empresa.slug in {'hospital_mia', 'medical_spa'}:
            self.fields['correo'].required = False
            self.fields['correo'].label = 'Correo (opcional)'
        if empresa and empresa.slug in {'hospital_mia', 'medical_spa'} and self.instance._state.adding:
            self.fields['rtn'].required = True
            self.fields['telefono'].required = True
            self.fields['rtn'].error_messages['required'] = 'Este campo es obligatorio.'
            self.fields['telefono'].error_messages['required'] = 'Este campo es obligatorio.'

    def clean_canal_preferido(self):
        return self.cleaned_data.get('canal_preferido') or 'whatsapp'

    def clean(self):
        cleaned_data = super().clean()
        prefijo_telefono = normalize_phone_prefix(cleaned_data.get('prefijo_telefono'))
        prefijo_whatsapp = normalize_phone_prefix(cleaned_data.get('prefijo_whatsapp') or prefijo_telefono)
        cleaned_data['prefijo_telefono'] = prefijo_telefono
        cleaned_data['prefijo_whatsapp'] = prefijo_whatsapp
        cleaned_data['telefono'] = apply_phone_prefix(cleaned_data.get('telefono'), prefijo_telefono)
        if cleaned_data.get('telefono_whatsapp'):
            cleaned_data['telefono_whatsapp'] = apply_phone_prefix(cleaned_data.get('telefono_whatsapp'), prefijo_whatsapp)
        elif cleaned_data.get('telefono'):
            cleaned_data['telefono_whatsapp'] = cleaned_data.get('telefono')
        return cleaned_data


class ProductoForm(forms.ModelForm):
    lote_inicial = forms.CharField(required=False, label='Lote inicial')
    vencimiento_lote_inicial = forms.DateField(required=False, label='Vencimiento del lote')
    categoria_farmaceutica = forms.ModelChoiceField(
        queryset=CategoriaProductoFarmaceutico.objects.none(),
        required=False,
        label='Categoria farmaceutica',
    )
    principio_activo = forms.CharField(required=False, label='Principio activo')
    presentacion = forms.CharField(required=False, label='Presentacion')
    concentracion = forms.CharField(required=False, label='Concentracion')
    laboratorio = forms.CharField(required=False, label='Laboratorio / marca')
    registro_sanitario = forms.CharField(required=False, label='Registro sanitario')
    requiere_receta = forms.BooleanField(required=False, label='Requiere receta')
    requiere_refrigeracion = forms.BooleanField(required=False, label='Requiere refrigeracion')
    producto_controlado = forms.BooleanField(required=False, label='Producto controlado')
    alerta_vencimiento_dias = forms.IntegerField(required=False, min_value=1, label='Alerta vencimiento dias')

    class Meta:
        model = Producto
        fields = [
            'nombre',
            'codigo',
            'tipo_item',
            'unidad_medida',
            'precio',
            'costo_real_inventario',
            'fecha_referencia',
            'fecha_alerta',
            'nota_fecha',
            'foto',
            'impuesto_predeterminado',
            'controla_inventario',
            'categoria_farmaceutica',
            'principio_activo',
            'presentacion',
            'concentracion',
            'laboratorio',
            'registro_sanitario',
            'requiere_receta',
            'requiere_refrigeracion',
            'producto_controlado',
            'alerta_vencimiento_dias',
            'descripcion',
            'activo',
        ]
        help_texts = {
            'codigo': 'Escanea o escribe el codigo de barras. Tambien puede usarse como SKU interno y debe ser unico dentro de la empresa.',
            'tipo_item': 'Define si se trata de un articulo fisico o un servicio.',
            'unidad_medida': 'Unidad comercial principal para facturacion e inventario.',
            'precio': 'Precio base sugerido al seleccionar el producto en factura.',
            'costo_real_inventario': 'Costo real comercial para analisis de margen en inventario. No afecta el costo promedio contable.',
            'impuesto_predeterminado': 'Se aplicara automaticamente al cargar el producto en nuevas lineas.',
            'controla_inventario': 'Activalo solo si este item debe mover existencias cuando construyamos inventario.',
            'descripcion': 'Descripcion comercial o tecnica del item.',
            'fecha_referencia': 'Fecha especial del producto o servicio: vencimiento, garantia, revision o seguimiento.',
            'fecha_alerta': 'Fecha en que el CRM debe alertar sobre este producto.',
            'nota_fecha': 'Detalle de la fecha: vencimiento, garantia, control medico, revision, etc.',
            'foto': 'Imagen del producto para catalogo, punto de venta y reconocimiento rapido en el ERP.',
        }
        widgets = {
            'fecha_referencia': forms.DateInput(attrs={'type': 'date'}),
            'fecha_alerta': forms.DateInput(attrs={'type': 'date'}),
            'foto': forms.ClearableFileInput(attrs={'accept': 'image/*'}),
        }

    def __init__(self, *args, **kwargs):
        self.empresa = kwargs.pop('empresa', None)
        initialize_configuration = kwargs.pop('initialize_configuration', True)
        super().__init__(*args, **kwargs)
        self.lector_codigo_activo = bool(
            self.empresa
            and self.empresa.slug in {"demo_1", "hospital_mia", "medical_spa"}
        )
        self.fields['codigo'].label = 'Codigo de barras / SKU'
        self.fields['codigo'].widget.attrs.update({
            'placeholder': 'Escanea el codigo o escribelo manualmente',
            'autocomplete': 'off',
            'data-barcode-input': 'true',
            'spellcheck': 'false',
        })
        if self.lector_codigo_activo:
            self.fields['codigo'].widget.attrs['data-barcode-enabled'] = 'true'
        self.mostrar_perfil_farmaceutico = False
        self.mostrar_bodega_inicial = False
        self.bodega_stock_fields = []
        self.fields['impuesto_predeterminado'].queryset = TipoImpuesto.objects.filter(activo=True).order_by('porcentaje', 'nombre')
        if self.empresa:
            configuracion_avanzada = (
                ConfiguracionAvanzadaEmpresa.para_empresa(self.empresa)
                if initialize_configuration else
                ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).first()
                or ConfiguracionAvanzadaEmpresa(empresa=self.empresa)
            )
            if self.empresa.slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO:
                self.fields['precio'].label = 'Precio final (impuesto incluido)'
                self.fields['precio'].help_text = 'Escribe el total que pagara el cliente; el sistema separara automaticamente la base y el impuesto.'
            if self.empresa.slug in EMPRESAS_COSTO_REAL_INVENTARIO:
                self.fields['costo_real_inventario'].label = 'Costo real'
                self.fields['costo_real_inventario'].required = False
                self.fields['costo_real_inventario'].widget.attrs.update({
                    'min': '0',
                    'step': '0.0001',
                    'placeholder': '0.0000',
                })
            else:
                self.fields.pop('costo_real_inventario', None)
            self.mostrar_bodega_inicial = bool(configuracion_avanzada.usa_bodegas_internas)
            self.mostrar_perfil_farmaceutico = bool(
                self.empresa.tiene_modulo_activo("clinica_medica")
                and configuracion_avanzada.usa_inventario_farmaceutico
            )
            if self.mostrar_bodega_inicial:
                self._agregar_campos_stock_bodega()
        if self.empresa:
            self.fields['categoria_farmaceutica'].queryset = CategoriaProductoFarmaceutico.objects.filter(
                empresa=self.empresa,
                activa=True,
            ).order_by('nombre')
        if not self.mostrar_bodega_inicial:
            for field_name in [
                'lote_inicial',
                'vencimiento_lote_inicial',
            ]:
                self.fields.pop(field_name, None)
        if not self.mostrar_perfil_farmaceutico:
            for field_name in [
                'categoria_farmaceutica',
                'principio_activo',
                'presentacion',
                'concentracion',
                'laboratorio',
                'registro_sanitario',
                'requiere_receta',
                'requiere_refrigeracion',
                'producto_controlado',
                'alerta_vencimiento_dias',
            ]:
                self.fields.pop(field_name, None)
        if self.instance and self.instance.pk:
            perfil = getattr(self.instance, 'perfil_farmaceutico', None)
            if perfil and self.mostrar_perfil_farmaceutico:
                self.fields['categoria_farmaceutica'].initial = perfil.categoria
                self.fields['principio_activo'].initial = perfil.principio_activo
                self.fields['presentacion'].initial = perfil.presentacion
                self.fields['concentracion'].initial = perfil.concentracion
                self.fields['laboratorio'].initial = perfil.laboratorio
                self.fields['registro_sanitario'].initial = perfil.registro_sanitario
                self.fields['requiere_receta'].initial = perfil.requiere_receta
                self.fields['requiere_refrigeracion'].initial = perfil.requiere_refrigeracion
                self.fields['producto_controlado'].initial = perfil.producto_controlado
                self.fields['alerta_vencimiento_dias'].initial = perfil.alerta_vencimiento_dias

    def clean_costo_real_inventario(self):
        costo_real = self.cleaned_data.get('costo_real_inventario')
        if costo_real in (None, ''):
            return Decimal('0.0000')
        if costo_real < 0:
            raise forms.ValidationError('El costo real no puede ser negativo.')
        return costo_real

    def _agregar_campos_stock_bodega(self):
        bodegas = BodegaInventario.objects.filter(
            empresa=self.empresa,
            activa=True,
        ).order_by('tipo', 'nombre')
        existencias_por_bodega = {}
        if self.instance and self.instance.pk:
            existencias_por_bodega = {
                item['bodega']: item['total'] or Decimal('0.00')
                for item in ExistenciaLoteBodega.objects.filter(
                    empresa=self.empresa,
                    lote__producto=self.instance,
                ).values('bodega').annotate(total=Sum('cantidad'))
            }
        for bodega in bodegas:
            field_name = f'stock_bodega_{bodega.id}'
            self.fields[field_name] = forms.DecimalField(
                required=False,
                min_value=0,
                max_digits=12,
                decimal_places=2,
                label=bodega.nombre,
                initial=existencias_por_bodega.get(bodega.id, Decimal('0.00')),
            )
            self.bodega_stock_fields.append((bodega, field_name))

    def clean(self):
        cleaned_data = super().clean()
        if not self.mostrar_bodega_inicial:
            return cleaned_data
        controla_inventario = cleaned_data.get('controla_inventario')
        total_bodegas = sum(
            (cleaned_data.get(field_name) or Decimal('0.00'))
            for _, field_name in self.bodega_stock_fields
        )
        if total_bodegas > 0 and not controla_inventario:
            for _, field_name in self.bodega_stock_fields:
                if cleaned_data.get(field_name):
                    self.add_error(field_name, 'Activa Controla inventario para registrar existencias por bodega.')
        return cleaned_data

    def distribucion_bodegas(self):
        distribucion = []
        for bodega, field_name in self.bodega_stock_fields:
            distribucion.append({
                'bodega': bodega,
                'field_name': field_name,
                'field': self[field_name],
                'cantidad': self.cleaned_data.get(field_name) if hasattr(self, 'cleaned_data') else self.fields[field_name].initial,
            })
        return distribucion

    def save(self, commit=True):
        producto = super().save(commit=commit)
        if commit and self.empresa and self.mostrar_perfil_farmaceutico:
            self.guardar_perfil_farmaceutico(producto)
        return producto

    def guardar_perfil_farmaceutico(self, producto):
        categoria = self.cleaned_data.get('categoria_farmaceutica')
        return PerfilFarmaceuticoProducto.objects.update_or_create(
            empresa=self.empresa,
            producto=producto,
            defaults={
                'categoria': categoria,
                'principio_activo': self.cleaned_data.get('principio_activo') or '',
                'presentacion': self.cleaned_data.get('presentacion') or '',
                'concentracion': self.cleaned_data.get('concentracion') or '',
                'laboratorio': self.cleaned_data.get('laboratorio') or '',
                'registro_sanitario': self.cleaned_data.get('registro_sanitario') or '',
                'requiere_receta': self.cleaned_data.get('requiere_receta') or False,
                'requiere_refrigeracion': self.cleaned_data.get('requiere_refrigeracion') or False,
                'producto_controlado': self.cleaned_data.get('producto_controlado') or False,
                'alerta_vencimiento_dias': self.cleaned_data.get('alerta_vencimiento_dias') or 60,
            },
        )


class PromocionPuntoVentaForm(forms.ModelForm):
    class Meta:
        model = PromocionPuntoVenta
        fields = ['nombre', 'activa', 'cantidad_pagada', 'cantidad_gratis', 'fecha_inicio', 'fecha_fin']
        labels = {
            'nombre': 'Nombre de la promocion',
            'activa': 'Promocion activa',
            'cantidad_pagada': 'Productos pagados',
            'cantidad_gratis': 'Productos gratis',
            'fecha_inicio': 'Fecha inicial',
            'fecha_fin': 'Fecha final',
        }
        widgets = {
            'nombre': forms.TextInput(attrs={
                'class': 'pos-input',
                'placeholder': 'Ej. Promocion 3 + 1 gratis',
            }),
            'activa': forms.CheckboxInput(attrs={'class': 'pos-toggle-input'}),
            'cantidad_pagada': forms.NumberInput(attrs={'class': 'pos-input', 'min': '1'}),
            'cantidad_gratis': forms.NumberInput(attrs={'class': 'pos-input', 'min': '1'}),
            'fecha_inicio': forms.DateInput(attrs={'class': 'pos-input', 'type': 'date'}),
            'fecha_fin': forms.DateInput(attrs={'class': 'pos-input', 'type': 'date'}),
        }

    def clean_nombre(self):
        return (self.cleaned_data.get('nombre') or '').strip() or 'Promocion 3 + 1 gratis'


class EliminarProductoForm(forms.Form):
    motivo = forms.CharField(
        label='Motivo de eliminacion',
        min_length=8,
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Indica por que se elimina este producto del catalogo operativo.'}),
    )


class CategoriaProductoFarmaceuticoForm(forms.ModelForm):
    class Meta:
        model = CategoriaProductoFarmaceutico
        fields = [
            'nombre',
            'descripcion',
            'requiere_receta_default',
            'requiere_refrigeracion_default',
            'producto_controlado_default',
            'activa',
        ]
        widgets = {
            'descripcion': forms.Textarea(attrs={'rows': 3}),
        }


class CAIForm(forms.ModelForm):
    class Meta:
        model = CAI
        fields = [
            'numero_cai',
            'uso_documento',
            'establecimiento',
            'punto_emision',
            'tipo_documento',
            'rango_inicial',
            'rango_final',
            'correlativo_actual',
            'fecha_activacion',
            'fecha_limite',
            'activo',
        ]
        help_texts = {
            'uso_documento': 'Define si este CAI sera usado para facturas o exclusivamente para notas de credito.',
            'tipo_documento': 'Codigo fiscal del documento autorizado para este rango.',
            'fecha_activacion': 'Desde esta fecha el sistema puede usar este CAI en facturas o notas de credito.',
            'fecha_limite': 'Hasta esta fecha el sistema puede usar este CAI para generar documentos.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        configurar_campo_fecha(self.fields['fecha_activacion'])
        configurar_campo_fecha(self.fields['fecha_limite'])


class TipoImpuestoForm(forms.ModelForm):
    class Meta:
        model = TipoImpuesto
        fields = ['nombre', 'porcentaje', 'activo']


class ProveedorForm(forms.ModelForm):
    class Meta:
        model = Proveedor
        fields = ['nombre', 'rtn', 'contacto', 'telefono', 'correo', 'direccion', 'ciudad', 'condicion_pago', 'dias_credito', 'activo']
        help_texts = {
            'condicion_pago': 'Define si normalmente este proveedor se cancela al contado o con dias de credito.',
            'dias_credito': 'Dias sugeridos para calcular el vencimiento de nuevas compras a credito.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['dias_credito'].required = False
        self.fields['dias_credito'].initial = self.instance.dias_credito if self.instance.pk else 0


class ImportarLibroComprasForm(forms.Form):
    archivo = forms.FileField(
        help_text='Sube el archivo Excel del libro de compras. Se leera la hoja COMPRAS si existe.',
    )
    periodo_anio = forms.IntegerField(min_value=2000, max_value=2100)
    periodo_mes = forms.IntegerField(min_value=1, max_value=12)


class RegistroCompraFiscalForm(forms.ModelForm):
    class Meta:
        model = RegistroCompraFiscal
        fields = [
            'proveedor',
            'proveedor_nombre',
            'proveedor_rtn',
            'numero_factura',
            'cai',
            'fecha_documento',
            'periodo_anio',
            'periodo_mes',
            'subtotal',
            'base_15',
            'isv_15',
            'base_18',
            'isv_18',
            'exento',
            'exonerado',
            'total',
            'observacion',
        ]
        widgets = {
            'fecha_documento': forms.DateInput(attrs={'type': 'date'}),
            'observacion': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        if empresa:
            self.fields['proveedor'].queryset = Proveedor.objects.filter(cliente_contable__isnull=True, empresa=empresa, activo=True).order_by('nombre')
        self.fields['proveedor'].required = False
        self.fields['proveedor_nombre'].help_text = 'Nombre fiscal del proveedor como aparece en la factura.'
        self.fields['numero_factura'].required = True
        self.fields['numero_factura'].help_text = 'El sistema valida este numero contra meses anteriores para evitar duplicados.'
        self.fields['exento'].label = 'Subtotal exento'
        self.fields['base_15'].label = 'Subtotal 15%'
        self.fields['base_18'].label = 'Subtotal 18%'
        self.fields['isv_15'].label = 'ISV 15%'
        self.fields['isv_18'].label = 'ISV 18%'
        self.fields['total'].label = 'Total factura'
        for field_name in ['subtotal', 'base_15', 'base_18', 'isv_15', 'isv_18', 'exento', 'exonerado', 'total']:
            self.fields[field_name].widget.attrs.update({'step': '0.01', 'min': '0', 'class': f'js-compra-{field_name}'})
            self.fields[field_name].required = False
        for field_name in ['subtotal', 'isv_15', 'isv_18', 'total']:
            self.fields[field_name].widget.attrs['readonly'] = 'readonly'


class _LoteModelChoiceField(forms.ModelChoiceField):
    """Rechaza IDs malformados o fuera de rango antes de consultar la BD."""

    def to_python(self, value):
        if value not in self.empty_values and not isinstance(value, self.queryset.model):
            raw = str(value).strip()
            # Los modelos usan claves enteras. El límite protege también al
            # adaptador de SQLite contra enteros que no caben en 64 bits.
            if not re.fullmatch(r"[0-9]{1,19}", raw) or not 1 <= int(raw) <= 9223372036854775807:
                raise forms.ValidationError(self.error_messages["invalid_choice"], code="invalid_choice")
            value = raw
        return super().to_python(value)


class _ProveedorLoteChoiceField(_LoteModelChoiceField):
    def to_python(self, value):
        if isinstance(value, str):
            value = value.strip()
            if value.casefold() == "sin proveedor":
                value = None
        return super().to_python(value)


class _ProductoLoteChoiceField(_LoteModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.nombre} - {obj.codigo}" if obj.codigo else obj.nombre


class _FechaVencimientoLoteWidget(forms.DateInput):
    def format_value(self, value):
        # Un POST LATAM válido debe seguir visible en el input HTML de fecha
        # cuando otro campo impida guardar el formulario.
        if isinstance(value, str):
            value = value.strip()
            for formato in DATE_INPUT_FORMATS_LATAM:
                try:
                    value = datetime.strptime(value, formato).date().isoformat()
                    break
                except (ValueError, OverflowError):
                    continue
        return super().format_value(value)


class RegistrarLoteInventarioForm(forms.Form):
    producto = _ProductoLoteChoiceField(
        queryset=Producto.objects.none(),
        empty_label="Seleccione producto",
        error_messages={
            "required": "Selecciona el producto del lote.",
            "invalid_choice": "Selecciona un producto activo de la empresa actual con control de inventario.",
        },
    )
    numero_lote = forms.CharField(
        label="Número de lote", max_length=80,
        error_messages={
            "required": "Ingresa el número de lote.",
            "max_length": "El número de lote puede tener hasta 80 caracteres.",
        },
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: LOT-2026-001"}),
    )
    fecha_vencimiento = forms.DateField(
        label="Fecha de vencimiento", required=False,
        input_formats=DATE_INPUT_FORMATS_LATAM,
        error_messages={"invalid": "Ingresa una fecha de vencimiento válida (dd/mm/aaaa o aaaa-mm-dd)."},
        widget=_FechaVencimientoLoteWidget(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    fecha_vencimiento_rapida = forms.CharField(
        label="Vencimiento rápido", required=False, max_length=80,
        error_messages={"max_length": "El vencimiento rápido puede tener hasta 80 caracteres."},
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: ago-27 o dic-26"}),
    )
    bodega = _LoteModelChoiceField(
        label="Bodega inicial", queryset=BodegaInventario.objects.none(),
        empty_label="Seleccione bodega",
        error_messages={
            "required": "Selecciona la bodega inicial del lote.",
            "invalid_choice": "Selecciona una bodega activa de la empresa actual.",
        },
    )
    cantidad = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
        error_messages={
            "required": "Ingresa la cantidad inicial del lote.",
            "invalid": "Ingresa una cantidad numérica válida y finita.",
            "min_value": "La cantidad debe ser mayor que cero.",
            "max_digits": "La cantidad puede tener hasta 12 dígitos en total.",
            "max_decimal_places": "La cantidad puede tener hasta dos decimales.",
            "max_whole_digits": "La cantidad puede tener hasta 10 dígitos enteros.",
        },
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00"}),
    )
    proveedor = _ProveedorLoteChoiceField(
        queryset=Proveedor.objects.none(), required=False, empty_label="Sin proveedor",
        error_messages={"invalid_choice": "Selecciona un proveedor activo de la empresa actual o Sin proveedor."},
    )
    observacion = forms.CharField(
        label="Observación", required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: ingreso inicial, factura de compra, revision sanitaria."}),
    )

    def __init__(self, *args, empresa, **kwargs):
        super().__init__(*args, **kwargs)
        self.empresa = empresa
        self.fields["producto"].queryset = Producto.objects.filter(
            empresa=empresa, activo=True, controla_inventario=True, eliminado=False,
        ).order_by("nombre")
        self.fields["bodega"].queryset = BodegaInventario.objects.filter(
            empresa=empresa, activa=True,
        ).order_by("tipo", "nombre")
        self.fields["proveedor"].queryset = Proveedor.objects.filter(
            empresa=empresa, activo=True, cliente_contable__isnull=True,
        ).order_by("nombre")
        for nombre, campo in self.fields.items():
            campo.widget.attrs["id"] = nombre

    def clean(self):
        cleaned_data = super().clean()
        fecha = cleaned_data.get("fecha_vencimiento")
        rapido = cleaned_data.get("fecha_vencimiento_rapida")
        if rapido:
            try:
                fecha_rapida = parse_vencimiento_lote_rapido(rapido)
            except forms.ValidationError as exc:
                self.add_error("fecha_vencimiento_rapida", exc)
            else:
                if not fecha and "fecha_vencimiento" not in self.errors:
                    fecha = cleaned_data["fecha_vencimiento"] = fecha_rapida
        if not fecha and "fecha_vencimiento" not in self.errors and "fecha_vencimiento_rapida" not in self.errors:
            self.add_error("fecha_vencimiento", LOT_EXPIRY_REQUIRED_MESSAGE)

        producto = cleaned_data.get("producto")
        numero_lote = cleaned_data.get("numero_lote")
        if producto and numero_lote and LoteInventario.objects.filter(
            empresa=self.empresa, producto=producto, numero_lote=numero_lote,
        ).exists():
            self.add_error("numero_lote", LOT_DUPLICATE_MESSAGE)
        return cleaned_data


class AjusteInventarioForm(forms.Form):
    producto = forms.ModelChoiceField(queryset=Producto.objects.none())
    tipo_ajuste = forms.ChoiceField(
        choices=(
            ('ajuste_entrada', 'Ajuste Positivo'),
            ('ajuste_salida', 'Ajuste Negativo'),
        )
    )
    cantidad = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    observacion = forms.CharField(widget=forms.Textarea, required=False)
    stock_minimo = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        if empresa:
            self.fields['producto'].queryset = Producto.objects.filter(
                empresa=empresa,
                activo=True,
                controla_inventario=True
            ).order_by('nombre')
        self.fields['producto'].help_text = 'Solo se muestran productos fisicos con control de inventario activo.'
        self.fields['tipo_ajuste'].help_text = 'Usa ajuste positivo para sumar existencias y negativo para rebajarlas.'
        self.fields['stock_minimo'].help_text = 'Opcional. Si lo indicas, tambien se actualizara el minimo esperado del producto.'


class EntradaInventarioForm(forms.Form):
    producto = forms.ModelChoiceField(queryset=Producto.objects.none())
    bodega = forms.ModelChoiceField(queryset=BodegaInventario.objects.none())
    cantidad = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    referencia = forms.CharField(max_length=120)
    observacion = forms.CharField(widget=forms.Textarea, required=False)
    stock_minimo = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)

    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop('empresa', None)
        super().__init__(*args, **kwargs)
        if empresa:
            self.fields['producto'].queryset = Producto.objects.filter(
                empresa=empresa,
                activo=True,
                controla_inventario=True
            ).order_by('nombre')
            bodegas = BodegaInventario.objects.filter(
                empresa=empresa,
                activa=True,
            ).order_by('tipo', 'nombre')
            if bodegas.exists():
                self.fields['bodega'].queryset = bodegas
            else:
                self.fields.pop('bodega')
        self.fields['producto'].help_text = 'Selecciona el producto fisico al que deseas cargar existencias.'
        if 'bodega' in self.fields:
            self.fields['bodega'].label = 'Bodega de destino'
            self.fields['bodega'].help_text = 'Selecciona la bodega exacta donde quedaran disponibles estas unidades.'
        self.fields['cantidad'].help_text = 'Cantidad de unidades que ingresan al inventario.'
        self.fields['referencia'].help_text = 'Usa una referencia clara: compra, carga inicial, lote, traslado, etc.'
        self.fields['stock_minimo'].help_text = 'Opcional. Si lo indicas, actualiza tambien el stock minimo esperado.'
