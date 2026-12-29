from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from calendar import monthrange
from datetime import date
import uuid


PERMISOS_CLINICOS_GRANULARES = {
    "puede_ver_calendario", "puede_crear_citas", "puede_editar_citas", "puede_eliminar_citas",
    "puede_ver_pacientes", "puede_ver_datos_generales_paciente", "puede_crear_pacientes",
    "puede_buscar_pacientes_por_identidad",
    "puede_generar_enlace_paciente_nuevo", "puede_enviar_enlace_historia_clinica",
    "puede_editar_pacientes", "puede_eliminar_pacientes", "puede_crear_recordatorios_paciente",
    "puede_restringir_citas_paciente", "puede_habilitar_citas_paciente",
    "puede_ver_motivo_restriccion_paciente",
    "puede_ver_historia_clinica", "puede_crear_historia_clinica", "puede_editar_historia_clinica",
    "puede_ver_anexos_clinicos", "puede_subir_anexos_clinicos", "puede_eliminar_anexos_clinicos",
    "puede_descargar_anexos_clinicos",
    "puede_ver_recetas", "puede_crear_recetas", "puede_enviar_recetas",
    "puede_ver_gastos_adicionales", "puede_crear_gastos_adicionales", "puede_editar_gastos_adicionales",
    "puede_enviar_gastos_adicionales", "puede_convertir_gastos_adicionales_factura",
    "puede_ver_planes_tratamiento", "puede_editar_planes_tratamiento", "puede_escribir_enfermeria",
    "puede_ver_terapias", "puede_escribir_terapias", "puede_ver_camara_hiperbarica",
    "puede_escribir_camara_hiperbarica", "puede_ver_postquirurgicas", "puede_escribir_postquirurgicas",
    "puede_ver_manuales_pdf", "puede_enviar_manuales_pdf", "puede_administrar_manuales_pdf",
    "puede_editar_pagos_clientes", "puede_anular_pagos_clientes", "puede_correccion_fiscal_facturas",
    "puede_imprimir_facturas", "puede_enviar_facturas", "puede_ver_reporte_ventas_producto",
    "puede_ver_kardex", "puede_crear_lotes", "puede_ver_bodegas", "puede_registrar_salidas_inventario",
    "puede_crear_bloqueos_agenda", "puede_editar_bloqueos_agenda", "puede_eliminar_bloqueos_agenda",
    "puede_marcar_citas_pagadas", "puede_marcar_citas_cortesia",
    "puede_ver_antecedentes_clinicos", "puede_editar_antecedentes_clinicos",
    "puede_ver_examen_fisico", "puede_editar_examen_fisico",
    "puede_ver_diagnosticos", "puede_editar_diagnosticos",
    "puede_ver_evaluacion_integral", "puede_editar_evaluacion_integral",
    "puede_ver_capilar", "puede_editar_capilar",
    "puede_registrar_medicina_estetica_limitada", "puede_registrar_capilar_limitado",
    "puede_ver_tricopigmentacion", "puede_editar_tricopigmentacion",
    "puede_ver_cirugia_clinica", "puede_editar_cirugia_clinica",
    "puede_ver_medicina_estetica", "puede_editar_medicina_estetica",
    "puede_ver_enfermeria",
}


class PlanComercial(models.Model):
    nombre = models.CharField(max_length=120)
    codigo = models.SlugField(unique=True)
    descripcion = models.TextField(blank=True, null=True)
    precio_mensual = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nombre"]
        verbose_name = "Plan comercial"
        verbose_name_plural = "Planes comerciales"

    def __str__(self):
        return self.nombre


class RolSistema(models.Model):
    nombre = models.CharField(max_length=120)
    codigo = models.SlugField(unique=True)
    descripcion = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    es_rol_clinico = models.BooleanField(default=False)
    usa_permisos_clinicos_granulares = models.BooleanField(default=False)
    usa_permisos_clinicos_v2 = models.BooleanField(default=False)
    usa_permisos_acciones_v3 = models.BooleanField(default=False)
    solo_lectura_facturacion = models.BooleanField(default=False)
    solo_lectura_inventario = models.BooleanField(default=False)
    solo_lectura_contabilidad = models.BooleanField(default=False)
    solo_lectura_rrhh = models.BooleanField(default=False)
    solo_lectura_crm = models.BooleanField(default=False)
    solo_lectura_agenda = models.BooleanField(default=False)
    solo_lectura_clinica = models.BooleanField(default=False)
    solo_lectura_tecnicentro = models.BooleanField(default=False)
    puede_punto_venta = models.BooleanField(default=False)
    puede_configuracion_facturacion = models.BooleanField(default=False)
    puede_cierres_caja = models.BooleanField(default=False)
    puede_operar_cierres_caja = models.BooleanField(default=False)
    puede_facturas = models.BooleanField(default=False)
    puede_crear_cotizaciones = models.BooleanField(default=False)
    puede_editar_cotizaciones = models.BooleanField(default=False)
    puede_aprobar_cotizaciones = models.BooleanField(default=False)
    puede_convertir_cotizaciones = models.BooleanField(default=False)
    puede_ver_facturas = models.BooleanField(default=False)
    puede_clientes = models.BooleanField(default=False)
    puede_productos = models.BooleanField(default=False)
    puede_proveedores = models.BooleanField(default=False)
    puede_inventario = models.BooleanField(default=False)
    puede_compras = models.BooleanField(default=False)
    puede_cai = models.BooleanField(default=False)
    puede_impuestos = models.BooleanField(default=False)
    puede_notas_credito = models.BooleanField(default=False)
    puede_recibos = models.BooleanField(default=False)
    puede_egresos = models.BooleanField(default=False)
    puede_reportes = models.BooleanField(default=False)
    puede_cxc = models.BooleanField(default=False)
    puede_cxp = models.BooleanField(default=False)
    puede_contabilidad = models.BooleanField(default=False)
    puede_crear_facturas = models.BooleanField(default=False)
    puede_editar_facturas = models.BooleanField(default=False)
    puede_cambiar_fecha_factura = models.BooleanField(default=False)
    puede_anular_facturas = models.BooleanField(default=False)
    puede_eliminar_borradores = models.BooleanField(default=False)
    puede_eliminar_facturas = models.BooleanField(default=False)
    puede_registrar_pagos_clientes = models.BooleanField(default=False)
    puede_editar_pagos_clientes = models.BooleanField(default=False)
    puede_anular_pagos_clientes = models.BooleanField(default=False)
    puede_correccion_fiscal_facturas = models.BooleanField(default=False)
    puede_imprimir_facturas = models.BooleanField(default=False)
    puede_enviar_facturas = models.BooleanField(default=False)
    puede_ver_reporte_ventas_producto = models.BooleanField(default=False)
    puede_crear_clientes = models.BooleanField(default=False)
    puede_editar_clientes = models.BooleanField(default=False)
    puede_eliminar_clientes = models.BooleanField(default=False)
    puede_crear_productos = models.BooleanField(default=False)
    puede_editar_productos = models.BooleanField(default=False)
    puede_eliminar_productos = models.BooleanField(default=False)
    puede_crear_proveedores = models.BooleanField(default=False)
    puede_editar_proveedores = models.BooleanField(default=False)
    puede_ajustar_inventario = models.BooleanField(default=False)
    puede_ver_kardex = models.BooleanField(default=False)
    puede_crear_lotes = models.BooleanField(default=False)
    puede_ver_bodegas = models.BooleanField(default=False)
    puede_registrar_salidas_inventario = models.BooleanField(default=False)
    puede_crear_compras = models.BooleanField(default=False)
    puede_editar_compras = models.BooleanField(default=False)
    puede_aplicar_compras = models.BooleanField(default=False)
    puede_anular_compras = models.BooleanField(default=False)
    puede_registrar_pagos_proveedores = models.BooleanField(default=False)
    puede_revertir_pagos_proveedores = models.BooleanField(default=False)
    puede_eliminar_compras_anuladas = models.BooleanField(default=False)
    puede_importar_libro_compras = models.BooleanField(default=False)
    puede_crear_registros_libro_compras = models.BooleanField(default=False)
    puede_anular_registros_libro_compras = models.BooleanField(default=False)
    puede_crear_entradas_inventario = models.BooleanField(default=False)
    puede_crear_notas_credito = models.BooleanField(default=False)
    puede_editar_notas_credito = models.BooleanField(default=False)
    puede_anular_notas_credito = models.BooleanField(default=False)
    puede_exportar_reportes = models.BooleanField(default=False)
    puede_editar_recibos = models.BooleanField(default=False)
    puede_catalogo_cuentas = models.BooleanField(default=False)
    puede_crear_asientos = models.BooleanField(default=False)
    puede_contabilizar_asientos = models.BooleanField(default=False)
    puede_reportes_contables = models.BooleanField(default=False)
    puede_configurar_contabilidad = models.BooleanField(default=False)
    puede_crear_periodos_contables = models.BooleanField(default=False)
    puede_editar_periodos_contables = models.BooleanField(default=False)
    puede_cerrar_periodos_contables = models.BooleanField(default=False)
    puede_reabrir_periodos_contables = models.BooleanField(default=False)
    puede_administrar_clasificaciones_contables = models.BooleanField(default=False)
    puede_ver_bancos_contables = models.BooleanField(default=False)
    puede_administrar_cuentas_financieras = models.BooleanField(default=False)
    puede_importar_movimientos_bancarios = models.BooleanField(default=False)
    puede_administrar_reglas_bancarias = models.BooleanField(default=False)
    puede_clasificar_movimientos_bancarios = models.BooleanField(default=False)
    puede_enlazar_movimientos_bancarios = models.BooleanField(default=False)
    puede_conciliar_movimientos_bancarios = models.BooleanField(default=False)
    puede_crear_cuentas_contables = models.BooleanField(default=False)
    puede_editar_cuentas_contables = models.BooleanField(default=False)
    puede_importar_catalogo_cuentas = models.BooleanField(default=False)
    puede_editar_asientos = models.BooleanField(default=False)
    puede_duplicar_asientos = models.BooleanField(default=False)
    puede_reversar_asientos = models.BooleanField(default=False)
    puede_regresar_asientos_borrador = models.BooleanField(default=False)
    puede_regularizar_asientos = models.BooleanField(default=False)
    puede_exportar_reportes_contables = models.BooleanField(default=False)
    puede_rrhh = models.BooleanField(default=False)
    puede_empleados = models.BooleanField(default=False)
    puede_planillas = models.BooleanField(default=False)
    puede_vacaciones = models.BooleanField(default=False)
    puede_configuracion_rrhh = models.BooleanField(default=False)
    puede_crear_empleados = models.BooleanField(default=False)
    puede_editar_empleados = models.BooleanField(default=False)
    puede_eliminar_empleados = models.BooleanField(default=False)
    puede_crear_planillas = models.BooleanField(default=False)
    puede_editar_planillas = models.BooleanField(default=False)
    puede_eliminar_planillas = models.BooleanField(default=False)
    puede_generar_planillas = models.BooleanField(default=False)
    puede_cerrar_planillas = models.BooleanField(default=False)
    puede_reabrir_planillas = models.BooleanField(default=False)
    puede_pagar_planillas = models.BooleanField(default=False)
    puede_configurar_editores_planilla = models.BooleanField(default=False)
    puede_gestionar_movimientos_planilla = models.BooleanField(default=False)
    puede_gestionar_vacaciones = models.BooleanField(default=False)
    puede_enviar_vouchers_planilla = models.BooleanField(default=False)
    puede_crm = models.BooleanField(default=False)
    puede_campanias = models.BooleanField(default=False)
    puede_citas = models.BooleanField(default=False)
    puede_configuracion_crm = models.BooleanField(default=False)
    puede_administrar_plantillas_crm = models.BooleanField(default=False)
    puede_crear_campanias = models.BooleanField(default=False)
    puede_preparar_campanias = models.BooleanField(default=False)
    puede_enviar_pruebas_campanias = models.BooleanField(default=False)
    puede_enviar_campanias = models.BooleanField(default=False)
    puede_conectar_whatsapp_crm = models.BooleanField(default=False)
    puede_probar_whatsapp_crm = models.BooleanField(default=False)
    puede_clinica = models.BooleanField(default=False)
    puede_pacientes = models.BooleanField(default=False)
    puede_expediente_clinico = models.BooleanField(default=False)
    puede_tratamientos_clinicos = models.BooleanField(default=False)
    puede_configuracion_clinica = models.BooleanField(default=False)
    puede_crear_profesionales_clinicos = models.BooleanField(default=False)
    puede_editar_profesionales_clinicos = models.BooleanField(default=False)
    puede_crear_servicios_clinicos = models.BooleanField(default=False)
    puede_editar_servicios_clinicos = models.BooleanField(default=False)
    puede_eliminar_servicios_clinicos = models.BooleanField(default=False)
    puede_ver_calendario = models.BooleanField(default=False)
    puede_crear_citas = models.BooleanField(default=False)
    puede_editar_citas = models.BooleanField(default=False)
    puede_eliminar_citas = models.BooleanField(default=False)
    puede_reagendar_citas = models.BooleanField(default=False)
    puede_cambiar_estado_citas = models.BooleanField(default=False)
    puede_cancelar_citas = models.BooleanField(default=False)
    puede_crear_bloqueos_agenda = models.BooleanField(default=False)
    puede_editar_bloqueos_agenda = models.BooleanField(default=False)
    puede_eliminar_bloqueos_agenda = models.BooleanField(default=False)
    puede_marcar_citas_pagadas = models.BooleanField(default=False)
    puede_marcar_citas_cortesia = models.BooleanField(default=False)
    puede_ver_pacientes = models.BooleanField(default=False)
    solo_tarjetas_pacientes = models.BooleanField(default=False, db_default=False)
    puede_buscar_pacientes_por_identidad = models.BooleanField(default=False, db_default=False)
    puede_ver_datos_generales_paciente = models.BooleanField(default=False)
    puede_crear_pacientes = models.BooleanField(default=False)
    puede_generar_enlace_paciente_nuevo = models.BooleanField(default=False, db_default=False)
    puede_editar_pacientes = models.BooleanField(default=False)
    puede_eliminar_pacientes = models.BooleanField(default=False)
    puede_crear_recordatorios_paciente = models.BooleanField(default=False)
    puede_restringir_citas_paciente = models.BooleanField("Puede marcar paciente como No Agendar", default=False)
    puede_habilitar_citas_paciente = models.BooleanField("Puede quitar restricción de citas", default=False)
    puede_ver_motivo_restriccion_paciente = models.BooleanField("Puede ver motivo de restricción", default=False)
    puede_ver_historia_clinica = models.BooleanField(default=False)
    puede_crear_historia_clinica = models.BooleanField(default=False)
    puede_editar_historia_clinica = models.BooleanField(default=False)
    puede_enviar_enlace_historia_clinica = models.BooleanField(default=False, db_default=False)
    puede_ver_anexos_clinicos = models.BooleanField(default=False)
    puede_subir_anexos_clinicos = models.BooleanField(default=False)
    puede_eliminar_anexos_clinicos = models.BooleanField(default=False)
    puede_descargar_anexos_clinicos = models.BooleanField(default=False)
    puede_ver_antecedentes_clinicos = models.BooleanField(default=False)
    puede_editar_antecedentes_clinicos = models.BooleanField(default=False)
    puede_ver_examen_fisico = models.BooleanField(default=False)
    puede_editar_examen_fisico = models.BooleanField(default=False)
    puede_ver_diagnosticos = models.BooleanField(default=False)
    puede_editar_diagnosticos = models.BooleanField(default=False)
    puede_ver_evaluacion_integral = models.BooleanField(default=False)
    puede_editar_evaluacion_integral = models.BooleanField(default=False)
    puede_crear_evaluacion_integral = models.BooleanField(default=False)
    puede_ver_capilar = models.BooleanField(default=False)
    puede_editar_capilar = models.BooleanField(default=False)
    puede_crear_capilar = models.BooleanField(default=False)
    puede_ver_tricopigmentacion = models.BooleanField(default=False)
    puede_editar_tricopigmentacion = models.BooleanField(default=False)
    puede_crear_tricopigmentacion = models.BooleanField(default=False)
    puede_ver_cirugia_clinica = models.BooleanField(default=False)
    puede_editar_cirugia_clinica = models.BooleanField(default=False)
    puede_crear_cirugia_clinica = models.BooleanField(default=False)
    puede_ver_medicina_estetica = models.BooleanField(default=False)
    puede_editar_medicina_estetica = models.BooleanField(default=False)
    puede_crear_medicina_estetica = models.BooleanField(default=False)
    puede_registrar_medicina_estetica_limitada = models.BooleanField(default=False, db_default=False)
    puede_registrar_capilar_limitado = models.BooleanField(default=False, db_default=False)
    puede_ver_enfermeria = models.BooleanField(default=False)
    puede_ver_recetas = models.BooleanField(default=False)
    puede_crear_recetas = models.BooleanField(default=False)
    puede_enviar_recetas = models.BooleanField(default=False)
    puede_ver_gastos_adicionales = models.BooleanField(default=False)
    puede_crear_gastos_adicionales = models.BooleanField(default=False)
    puede_editar_gastos_adicionales = models.BooleanField(default=False)
    puede_enviar_gastos_adicionales = models.BooleanField(default=False)
    puede_convertir_gastos_adicionales_factura = models.BooleanField(default=False)
    puede_ver_planes_tratamiento = models.BooleanField(default=False)
    puede_editar_planes_tratamiento = models.BooleanField(default=False)
    puede_crear_planes_tratamiento = models.BooleanField(default=False)
    puede_eliminar_planes_tratamiento = models.BooleanField(default=False)
    puede_escribir_enfermeria = models.BooleanField(default=False)
    puede_ver_terapias = models.BooleanField(default=False)
    puede_escribir_terapias = models.BooleanField(default=False)
    puede_ver_camara_hiperbarica = models.BooleanField(default=False)
    puede_escribir_camara_hiperbarica = models.BooleanField(default=False)
    puede_ver_postquirurgicas = models.BooleanField(default=False)
    puede_escribir_postquirurgicas = models.BooleanField(default=False)
    puede_ver_manuales_pdf = models.BooleanField(default=False)
    puede_enviar_manuales_pdf = models.BooleanField(default=False)
    puede_administrar_manuales_pdf = models.BooleanField(default=False)
    puede_transferir_inventario = models.BooleanField(default=False)
    puede_tecnicentro = models.BooleanField(default=False)
    puede_recepcion_taller = models.BooleanField(default=False)
    puede_diagnostico_taller = models.BooleanField(default=False)
    puede_operacion_taller = models.BooleanField(default=False)
    puede_configuracion_taller = models.BooleanField(default=False)
    puede_crear_recepciones_taller = models.BooleanField(default=False)
    puede_crear_citas_taller = models.BooleanField(default=False)
    puede_cambiar_estado_citas_taller = models.BooleanField(default=False)
    puede_registrar_inspecciones_taller = models.BooleanField(default=False)
    puede_cambiar_estado_ordenes_taller = models.BooleanField(default=False)
    puede_asignar_ordenes_taller = models.BooleanField(default=False)
    puede_editar_diagnosticos_taller = models.BooleanField(default=False)
    puede_agregar_evidencias_taller = models.BooleanField(default=False)
    puede_editar_configuracion_taller = models.BooleanField(default=False)
    puede_crear_bahias_taller = models.BooleanField(default=False)

    class Meta:
        ordering = ["nombre"]
        verbose_name = "Rol del sistema"
        verbose_name_plural = "Roles del sistema"

    def __str__(self):
        return self.nombre

    @property
    def tiene_algun_acceso_facturacion(self):
        if self.solo_lectura_facturacion or self.solo_lectura_inventario:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["facturacion"] | PERMISOS_MODULO["inventario"]):
            return True
        return any(
            getattr(self, permiso)
            for permiso in [
                "puede_punto_venta",
                "puede_configuracion_facturacion",
                "puede_cierres_caja",
                "puede_facturas",
                "puede_ver_facturas",
                "puede_clientes",
                "puede_productos",
                "puede_proveedores",
                "puede_inventario",
                "puede_compras",
                "puede_cai",
                "puede_impuestos",
                "puede_notas_credito",
                "puede_recibos",
                "puede_egresos",
                "puede_reportes",
                "puede_cxc",
                "puede_cxp",
                "puede_crear_facturas",
                "puede_editar_facturas",
                "puede_cambiar_fecha_factura",
                "puede_anular_facturas",
                "puede_registrar_pagos_clientes",
                "puede_editar_pagos_clientes",
                "puede_anular_pagos_clientes",
                "puede_correccion_fiscal_facturas",
                "puede_imprimir_facturas",
                "puede_enviar_facturas",
                "puede_ver_reporte_ventas_producto",
                "puede_ver_kardex",
                "puede_crear_lotes",
                "puede_ver_bodegas",
                "puede_registrar_salidas_inventario",
                "puede_crear_clientes",
                "puede_crear_productos",
                "puede_eliminar_productos",
            ]
        )

    @property
    def tiene_algun_acceso_contabilidad(self):
        if self.solo_lectura_contabilidad:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["contabilidad"]):
            return True
        return any(
            getattr(self, permiso)
            for permiso in [
                "puede_contabilidad",
                "puede_catalogo_cuentas",
                "puede_crear_asientos",
                "puede_contabilizar_asientos",
                "puede_reportes_contables",
            ]
        )

    @property
    def tiene_algun_acceso_rrhh(self):
        if self.solo_lectura_rrhh:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["rrhh"]):
            return True
        return any(
            getattr(self, permiso)
            for permiso in [
                "puede_rrhh",
                "puede_empleados",
                "puede_planillas",
                "puede_vacaciones",
                "puede_configuracion_rrhh",
            ]
        )

    @property
    def tiene_algun_acceso_crm(self):
        if self.solo_lectura_crm or self.solo_lectura_agenda:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["crm"] | PERMISOS_MODULO["agenda"]):
            return True
        return any(
            getattr(self, permiso)
            for permiso in [
                "puede_crm",
                "puede_campanias",
                "puede_citas",
                "puede_configuracion_crm",
            ]
        )

    @property
    def tiene_algun_acceso_clinica(self):
        if self.solo_lectura_clinica:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["clinica"]):
            return True
        permisos = [
                "puede_clinica",
                "puede_pacientes",
                "puede_expediente_clinico",
                "puede_tratamientos_clinicos",
                "puede_configuracion_clinica",
                "puede_ver_gastos_adicionales",
                "puede_crear_gastos_adicionales",
                "puede_editar_gastos_adicionales",
                "puede_enviar_gastos_adicionales",
                "puede_convertir_gastos_adicionales_factura",
        ]
        if self.usa_permisos_clinicos_granulares:
            permisos.extend([
                field.name for field in self._meta.fields
                if field.name.startswith("puede_") and field.name in PERMISOS_CLINICOS_GRANULARES
            ])
        return any(getattr(self, permiso, False) for permiso in permisos)

    @property
    def tiene_algun_acceso_tecnicentro(self):
        if self.solo_lectura_tecnicentro:
            return True
        from .read_only_permissions import PERMISOS_MODULO
        if any(getattr(self, permiso, False) for permiso in PERMISOS_MODULO["tecnicentro"]):
            return True
        return any(
            getattr(self, permiso)
            for permiso in [
                "puede_tecnicentro",
                "puede_recepcion_taller",
                "puede_diagnostico_taller",
                "puede_operacion_taller",
                "puede_configuracion_taller",
            ]
        )


class Empresa(models.Model):
    TIPO_SOLUCION_CHOICES = [
        ("erp", "ERP Empresarial"),
        ("clinica", "Clinica y Centro Medico"),
        ("tecnicentro", "Tecnicentro Vehicular"),
    ]
    ESTADO_LICENCIA_CHOICES = [
        ("prueba", "Prueba"),
        ("activa", "Activa"),
        ("suspendida", "Suspendida"),
        ("vencida", "Vencida"),
    ]

    nombre = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    tipo_solucion = models.CharField(max_length=20, choices=TIPO_SOLUCION_CHOICES, default="erp", db_index=True)

    rtn = models.CharField(max_length=20, unique=True)

    logo = models.ImageField(upload_to='logos/', blank=True, null=True)

    # =========================
    # DATOS EMPRESARIALES
    # =========================

    direccion = models.TextField(blank=True, null=True)
    ciudad = models.CharField(max_length=100, blank=True, null=True)
    departamento = models.CharField(max_length=100, blank=True, null=True)
    pais = models.CharField(max_length=100, default="Honduras")

    telefono = models.CharField(max_length=30, blank=True, null=True)
    correo = models.EmailField(blank=True, null=True)
    sitio_web = models.CharField(max_length=200, blank=True, null=True)

    slogan = models.CharField(max_length=200, blank=True, null=True)

    # =========================
    # CONFIGURACIONES
    # =========================

    condiciones_pago = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        default="Pago inmediato"
    )
    plan_comercial = models.ForeignKey(
        PlanComercial,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="empresas",
    )
    estado_licencia = models.CharField(
        max_length=20,
        choices=ESTADO_LICENCIA_CHOICES,
        default="prueba",
    )
    fecha_inicio_plan = models.DateField(blank=True, null=True)
    fecha_vencimiento_plan = models.DateField(blank=True, null=True)
    observaciones_comerciales = models.TextField(blank=True, null=True)

    activa = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        verbose_name = "Empresa"
        verbose_name_plural = "Empresas"

    def __str__(self):
        return f"{self.nombre} ({self.rtn})"

    def save(self, *args, **kwargs):
        es_nueva = self.pk is None
        if es_nueva and not self.fecha_inicio_plan:
            self.fecha_inicio_plan = timezone.localdate()
        if es_nueva and not self.fecha_vencimiento_plan:
            self.fecha_vencimiento_plan = self.fecha_inicio_plan + timezone.timedelta(days=7)
        super().save(*args, **kwargs)

    def modulos_habilitados(self):
        plan_qs = Modulo.objects.filter(
            planmodulo__plan=self.plan_comercial,
            planmodulo__activo=True,
        ) if self.plan_comercial_id else Modulo.objects.none()
        manual_qs = Modulo.objects.filter(
            empresamodulo__empresa=self,
            empresamodulo__activo=True,
        )
        return (plan_qs | manual_qs).distinct().order_by("nombre")

    def tiene_modulo_activo(self, codigo):
        return self.modulos_habilitados().filter(codigo=codigo).exists()

    @property
    def estado_licencia_actual(self):
        if (
            self.estado_licencia in {"prueba", "activa"}
            and self.fecha_vencimiento_plan
            and self.fecha_vencimiento_plan < timezone.localdate()
        ):
            return "vencida"
        return self.estado_licencia

    @property
    def licencia_operativa(self):
        return self.activa and self.estado_licencia_actual in {"prueba", "activa"}

    def marcar_prueba(self):
        hoy = timezone.localdate()
        self.estado_licencia = "prueba"
        self.fecha_inicio_plan = hoy
        self.fecha_vencimiento_plan = hoy + timezone.timedelta(days=7)

    def suspender_licencia(self):
        self.estado_licencia = "suspendida"
        self.save(update_fields=["estado_licencia"])

    def activar_licencia_manual(self):
        hoy = timezone.localdate()
        if self.fecha_vencimiento_plan and self.fecha_vencimiento_plan >= hoy:
            self.estado_licencia = "activa"
            self.activa = True
            self.save(update_fields=["estado_licencia", "activa"])
            return True
        return False

    def aplicar_pago_licencia(self, pago):
        hoy = pago.fecha_pago or timezone.localdate()
        base = self.fecha_vencimiento_plan if self.fecha_vencimiento_plan and self.fecha_vencimiento_plan >= hoy else hoy
        self.fecha_inicio_plan = hoy if not self.fecha_inicio_plan else self.fecha_inicio_plan
        self.fecha_vencimiento_plan = sumar_meses(base, pago.cantidad_meses)
        self.estado_licencia = "activa"
        self.activa = True
        self.save(update_fields=[
            "fecha_inicio_plan",
            "fecha_vencimiento_plan",
            "estado_licencia",
            "activa",
        ])


class ConfiguracionPowerBIEmpresa(models.Model):
    empresa = models.OneToOneField(
        Empresa,
        on_delete=models.CASCADE,
        related_name="configuracion_power_bi",
    )
    activo = models.BooleanField(default=False)
    mostrar_en_reportes = models.BooleanField(default=True)
    titulo_panel = models.CharField(max_length=160, default="Dashboard ejecutivo")
    descripcion_panel = models.TextField(blank=True, null=True)
    url_embed = models.URLField(blank=True, null=True)
    alto_iframe = models.PositiveIntegerField(default=760)
    usa_token_seguro = models.BooleanField(default=False)
    workspace_id = models.CharField(max_length=160, blank=True, null=True)
    report_id = models.CharField(max_length=160, blank=True, null=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["empresa__nombre"]
        verbose_name = "Configuracion Power BI por empresa"
        verbose_name_plural = "Configuraciones Power BI por empresa"

    def __str__(self):
        return f"Power BI - {self.empresa.nombre}"

    def clean(self):
        if self.alto_iframe and (self.alto_iframe < 420 or self.alto_iframe > 1800):
            raise ValidationError({
                "alto_iframe": "El alto del panel debe mantenerse entre 420 y 1800 pixeles."
            })
        if self.activo and not self.url_embed:
            raise ValidationError({
                "url_embed": "Debes indicar una URL embed para activar el dashboard de Power BI."
            })


class Usuario(AbstractUser):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, null=True, blank=True)
    empresas_acceso = models.ManyToManyField(
        Empresa,
        blank=True,
        related_name="usuarios_con_acceso",
        help_text="Empresas adicionales a las que este usuario puede ingresar con la misma cuenta.",
    )
    es_administrador_empresa = models.BooleanField(default=False)
    modo_clinico_simple = models.BooleanField(
        default=False,
        help_text="Muestra una experiencia simplificada para doctores: solo Clinica y Facturacion.",
    )
    puede_administrar_usuarios_clinicos = models.BooleanField(
        default=False,
        help_text=(
            "Permite revisar y asignar roles a los usuarios de las empresas clínicas autorizadas, "
            "sin exponer el control maestro del ERP."
        ),
    )
    retirado_control = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Oculta al usuario del control operativo sin eliminar su identidad ni el historial "
            "asociado a cierres de caja y otras operaciones."
        ),
    )
    fecha_retiro_control = models.DateTimeField(null=True, blank=True)
    motivo_retiro_control = models.CharField(max_length=500, blank=True)
    rol_sistema = models.ForeignKey(
        RolSistema,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="usuarios",
    )

    def __str__(self):
        return f"{self.username} - {self.empresa.nombre if self.empresa else 'Sin empresa'}"

    def puede_acceder_empresa(self, empresa):
        if self.is_superuser:
            return True
        if not empresa:
            return False
        empresa_id = getattr(empresa, "id", empresa)
        if self.empresa_id == empresa_id:
            return True
        if not self.pk:
            return False
        return self.empresas_acceso.filter(id=empresa_id).exists()

    def empresas_operativas(self):
        if self.is_superuser:
            return Empresa.objects.filter(activa=True).order_by("nombre")
        empresas_ids = set()
        if self.empresa_id:
            empresas_ids.add(self.empresa_id)
        if self.pk:
            empresas_ids.update(
                self.empresas_acceso.values_list("id", flat=True)
            )
        return Empresa.objects.filter(
            id__in=empresas_ids,
            activa=True,
        ).order_by("nombre")

    def rol_para_empresa(self, empresa=None):
        if not empresa or not self.pk:
            return self.rol_sistema
        empresa_id = getattr(empresa, "id", empresa)
        from .permission_snapshot import role_snapshot_cache

        snapshot = role_snapshot_cache(self, empresa_id)
        if snapshot is None:
            return self._resolver_rol_para_empresa(empresa_id)
        cache, key = snapshot
        if key not in cache:
            cache[key] = self._resolver_rol_para_empresa(empresa_id)
        return cache[key]

    def _resolver_rol_para_empresa(self, empresa_id):
        permiso_empresa = (
            self.permisos_por_empresa
            .filter(empresa_id=empresa_id, activo=True)
            .select_related("rol_sistema", "empresa")
            .first()
        )
        if permiso_empresa:
            if permiso_empresa.permisos_personalizados is not None:
                from .user_permissions import rol_desde_permisos_personalizados

                return rol_desde_permisos_personalizados(
                    permiso_empresa.empresa, permiso_empresa.permisos_personalizados,
                )
            return permiso_empresa.rol_sistema
        return self.rol_sistema

    def tiene_permiso_erp(self, permiso, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        from .read_only_permissions import permiso_solo_lectura

        override_solo_lectura = permiso_solo_lectura(rol, permiso)
        if override_solo_lectura is not None:
            return override_solo_lectura
        if permiso == "puede_ver_manuales_pdf" and rol and rol.activo and rol.puede_administrar_manuales_pdf:
            return True
        return bool(
            rol
            and rol.activo
            and getattr(rol, permiso, False)
        )

    def tiene_alguna_permision_facturacion_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_facturacion)

    @property
    def tiene_alguna_permision_facturacion(self):
        return self.tiene_alguna_permision_facturacion_empresa()

    def tiene_alguna_permision_contabilidad_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_contabilidad)

    @property
    def tiene_alguna_permision_contabilidad(self):
        return self.tiene_alguna_permision_contabilidad_empresa()

    def tiene_alguna_permision_rrhh_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_rrhh)

    @property
    def tiene_alguna_permision_rrhh(self):
        return self.tiene_alguna_permision_rrhh_empresa()

    def tiene_alguna_permision_crm_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_crm)

    @property
    def tiene_alguna_permision_crm(self):
        return self.tiene_alguna_permision_crm_empresa()

    def tiene_alguna_permision_clinica_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_clinica)

    @property
    def tiene_alguna_permision_clinica(self):
        return self.tiene_alguna_permision_clinica_empresa()

    def tiene_alguna_permision_tecnicentro_empresa(self, empresa=None):
        if self.is_superuser or self.es_administrador_empresa:
            return True
        rol = self.rol_para_empresa(empresa)
        return bool(rol and rol.activo and rol.tiene_algun_acceso_tecnicentro)

    @property
    def tiene_alguna_permision_tecnicentro(self):
        return self.tiene_alguna_permision_tecnicentro_empresa()


class UsuarioEmpresaPermiso(models.Model):
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name="permisos_por_empresa")
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="permisos_usuarios")
    rol_sistema = models.ForeignKey(RolSistema, on_delete=models.PROTECT, related_name="permisos_empresa_usuario", null=True, blank=True)
    permisos_personalizados = models.JSONField(null=True, blank=True, default=None)
    activo = models.BooleanField(default=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("usuario", "empresa")
        ordering = ["empresa__nombre"]
        verbose_name = "Permiso de usuario por empresa"
        verbose_name_plural = "Permisos de usuarios por empresa"

    def __str__(self):
        rol = "Permisos personalizados" if self.permisos_personalizados is not None else (
            self.rol_sistema.nombre if self.rol_sistema else "Sin rol"
        )
        return f"{self.usuario.email or self.usuario.username} - {self.empresa.nombre}: {rol}"


class RegistroAuditoria(models.Model):
    ACCION_CREAR = "crear"
    ACCION_MODIFICAR = "modificar"
    ACCION_ELIMINAR = "eliminar"
    ACCION_RELACION = "relacion"
    ACCION_CHOICES = [
        (ACCION_CREAR, "Creacion"),
        (ACCION_MODIFICAR, "Modificacion"),
        (ACCION_ELIMINAR, "Eliminacion"),
        (ACCION_RELACION, "Cambio de relacion"),
    ]

    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="registros_auditoria",
    )
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="acciones_auditoria",
    )
    accion = models.CharField(max_length=20, choices=ACCION_CHOICES)
    modulo = models.CharField(max_length=40, db_index=True)
    app_label = models.CharField(max_length=80)
    modelo = models.CharField(max_length=100)
    objeto_id = models.CharField(max_length=100, db_index=True)
    objeto_representacion = models.CharField(max_length=300)
    cambios = models.JSONField(default=dict, blank=True)
    motivo = models.CharField(max_length=500, blank=True)
    ruta = models.CharField(max_length=500, blank=True)
    metodo_http = models.CharField(max_length=10, blank=True)
    direccion_ip = models.GenericIPAddressField(blank=True, null=True)
    agente_usuario = models.CharField(max_length=500, blank=True)
    identificador_solicitud = models.UUIDField(default=uuid.uuid4, db_index=True)
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        indexes = [
            models.Index(fields=["empresa", "-fecha"]),
            models.Index(fields=["empresa", "app_label", "modelo", "objeto_id"]),
            models.Index(fields=["usuario", "-fecha"]),
        ]
        verbose_name = "Registro de auditoria"
        verbose_name_plural = "Registros de auditoria"

    def __str__(self):
        return f"{self.get_accion_display()} - {self.objeto_representacion}"


class ConfiguracionOnix(models.Model):
    empresa = models.OneToOneField(
        Empresa,
        on_delete=models.CASCADE,
        related_name="configuracion_onix",
    )
    activo = models.BooleanField(default=True)
    modelo = models.CharField(max_length=80, default="gpt-5.6-luna")
    instrucciones_empresa = models.TextField(
        blank=True,
        help_text="Preferencias operativas aprobadas que Onix debe aplicar solo a esta empresa.",
    )
    herramientas_consulta_activas = models.BooleanField(default=True)
    herramientas_accion_activas = models.BooleanField(
        default=False,
        help_text="Permite que Onix prepare acciones que requieren confirmacion explicita del usuario.",
    )
    limite_tokens_mensual = models.PositiveBigIntegerField(
        default=500000,
        help_text="Cero significa sin limite interno de tokens.",
    )
    voz_activa = models.BooleanField(
        default=False,
        help_text="Reservado para la segunda fase de Onix por voz.",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuracion de Onix"
        verbose_name_plural = "Configuraciones de Onix"

    def __str__(self):
        return f"Onix - {self.empresa.nombre}"


class ConversacionOnix(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="conversaciones_onix",
    )
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.CASCADE,
        related_name="conversaciones_onix",
    )
    titulo = models.CharField(max_length=160, default="Conversacion con Onix")
    activa = models.BooleanField(default=True, db_index=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["-fecha_actualizacion", "-id"]
        indexes = [
            models.Index(fields=["empresa", "usuario", "activa"]),
        ]
        verbose_name = "Conversacion de Onix"
        verbose_name_plural = "Conversaciones de Onix"

    def __str__(self):
        return f"{self.empresa.nombre} - {self.usuario.username} - {self.titulo}"


class MensajeOnix(models.Model):
    ROL_USUARIO = "usuario"
    ROL_ASISTENTE = "asistente"
    ROLES = (
        (ROL_USUARIO, "Usuario"),
        (ROL_ASISTENTE, "Onix"),
    )

    conversacion = models.ForeignKey(
        ConversacionOnix,
        on_delete=models.CASCADE,
        related_name="mensajes",
    )
    rol = models.CharField(max_length=12, choices=ROLES)
    contenido = models.TextField()
    pagina = models.CharField(max_length=500, blank=True)
    metadatos = models.JSONField(default=dict, blank=True)
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["fecha", "id"]
        indexes = [
            models.Index(fields=["conversacion", "fecha"]),
        ]
        verbose_name = "Mensaje de Onix"
        verbose_name_plural = "Mensajes de Onix"

    def __str__(self):
        return f"{self.get_rol_display()}: {self.contenido[:80]}"


class ConsumoOnix(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="consumos_onix",
    )
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consumos_onix",
    )
    conversacion = models.ForeignKey(
        ConversacionOnix,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consumos",
    )
    modelo = models.CharField(max_length=80)
    respuesta_id = models.CharField(max_length=120, blank=True)
    tokens_entrada = models.PositiveBigIntegerField(default=0)
    tokens_entrada_cache = models.PositiveBigIntegerField(default=0)
    tokens_salida = models.PositiveBigIntegerField(default=0)
    tokens_total = models.PositiveBigIntegerField(default=0)
    costo_estimado_usd = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    llamadas_herramientas = models.PositiveIntegerField(default=0)
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        indexes = [
            models.Index(fields=["empresa", "fecha"]),
        ]
        verbose_name = "Consumo de Onix"
        verbose_name_plural = "Consumos de Onix"

    def __str__(self):
        return f"{self.empresa.nombre} - {self.tokens_total} tokens - ${self.costo_estimado_usd}"


class AccionOnix(models.Model):
    TIPO_CREAR_CLIENTE = "crear_cliente"
    TIPO_CREAR_PRODUCTO = "crear_producto"
    TIPO_CREAR_BORRADOR_FACTURA = "crear_borrador_factura"
    TIPO_EMITIR_FACTURA = "emitir_factura"
    TIPOS = (
        (TIPO_CREAR_CLIENTE, "Crear cliente"),
        (TIPO_CREAR_PRODUCTO, "Crear producto o servicio"),
        (TIPO_CREAR_BORRADOR_FACTURA, "Crear borrador de factura"),
        (TIPO_EMITIR_FACTURA, "Validar y emitir factura"),
    )

    ESTADO_PENDIENTE = "pendiente"
    ESTADO_EJECUTADA = "ejecutada"
    ESTADO_CANCELADA = "cancelada"
    ESTADO_EXPIRADA = "expirada"
    ESTADO_ERROR = "error"
    ESTADOS = (
        (ESTADO_PENDIENTE, "Pendiente de confirmacion"),
        (ESTADO_EJECUTADA, "Ejecutada"),
        (ESTADO_CANCELADA, "Cancelada"),
        (ESTADO_EXPIRADA, "Expirada"),
        (ESTADO_ERROR, "Error"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="acciones_onix",
    )
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="acciones_onix",
    )
    conversacion = models.ForeignKey(
        ConversacionOnix,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="acciones",
    )
    tipo = models.CharField(max_length=50, choices=TIPOS)
    estado = models.CharField(max_length=20, choices=ESTADOS, default=ESTADO_PENDIENTE, db_index=True)
    datos = models.JSONField(default=dict)
    vista_previa = models.JSONField(default=dict)
    resultado = models.JSONField(default=dict, blank=True)
    detalle_error = models.TextField(blank=True)
    expira_en = models.DateTimeField(db_index=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True, db_index=True)
    fecha_confirmacion = models.DateTimeField(null=True, blank=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-fecha_creacion"]
        indexes = [
            models.Index(
                fields=["empresa", "usuario", "estado"],
                name="core_accion_empresa_c8268d_idx",
            ),
        ]
        verbose_name = "Accion de Onix"
        verbose_name_plural = "Acciones de Onix"

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.empresa.nombre} - {self.get_estado_display()}"


class Modulo(models.Model):
    nombre = models.CharField(max_length=100)
    codigo = models.CharField(max_length=50, unique=True)
    es_comercial = models.BooleanField(default=True)

    def __str__(self):
        return self.nombre


class EmpresaModulo(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    modulo = models.ForeignKey(Modulo, on_delete=models.CASCADE)
    activo = models.BooleanField(default=True)

    class Meta:
        unique_together = ('empresa', 'modulo')

    def __str__(self):
        return f"{self.empresa.nombre} - {self.modulo.nombre}"    


class ConfiguracionAvanzadaEmpresa(models.Model):
    empresa = models.OneToOneField(
        Empresa,
        on_delete=models.CASCADE,
        related_name="configuracion_avanzada",
    )
    usa_cierre_caja = models.BooleanField(default=False)
    usa_pagos_mixtos = models.BooleanField(default=False)
    usa_reporte_bancos = models.BooleanField(default=False)
    usa_inventario_farmaceutico = models.BooleanField(default=False)
    usa_control_lotes_fefo = models.BooleanField(
        default=False,
        help_text="Muestra el control de lotes, vencimientos y salida por FEFO en Inventario.",
    )
    manuales_pdf_habilitados = models.BooleanField(
        default=False,
        help_text="Muestra la biblioteca operativa de Manuales PDF en el sistema clínico.",
    )
    usa_bodegas_internas = models.BooleanField(default=False)
    ventas_solo_desde_vitrina = models.BooleanField(default=False)
    permite_cai_historico = models.BooleanField(default=False)
    permite_plantilla_factura_independiente = models.BooleanField(default=False)
    modulos_adicionales_visibles_clinica = models.ManyToManyField(
        Modulo,
        blank=True,
        related_name="configuraciones_clinicas_visibles",
        help_text=(
            "Modulos ERP que tambien deben aparecer en la navegacion limpia de una "
            "empresa con perfil clinico. No activa ni desactiva modulos."
        ),
    )
    bodega_venta_predeterminada = models.CharField(max_length=80, default="Vitrina")
    notas = models.TextField(blank=True, null=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuracion avanzada por empresa"
        verbose_name_plural = "Configuraciones avanzadas por empresa"

    def __str__(self):
        return f"Funciones avanzadas - {self.empresa.nombre}"

    @staticmethod
    def es_empresa_historica_especial(empresa):
        slug_normalizado = (empresa.slug or "").lower().replace("_", "-").strip()
        nombre_normalizado = (empresa.nombre or "").lower().replace("_", "-").strip()
        return (
            slug_normalizado.startswith("amkt")
            or nombre_normalizado.startswith("amkt")
            or "integrated-sales-and-services" in slug_normalizado
            or "integrated sales and services" in nombre_normalizado
            or "digital-planning" in slug_normalizado
            or "diggital-planning" in slug_normalizado
            or "digital planning" in nombre_normalizado
            or "diggital planning" in nombre_normalizado
        )

    @property
    def permite_gestion_fiscal_historica(self):
        return bool(self.permite_cai_historico)

    @classmethod
    def para_empresa(cls, empresa):
        config, _ = cls.objects.get_or_create(empresa=empresa)
        return config


class SolicitudComercial(models.Model):
    SERVICIO_CHOICES = [
        ("erp", "ERP empresarial"),
        ("web", "Sitio web corporativo"),
        ("app", "Aplicacion movil"),
        ("software", "Software a medida"),
        ("integracion", "Integracion y automatizacion"),
        ("branding", "Diseno digital y branding"),
        ("otro", "Otro proyecto"),
    ]
    ESTADO_CHOICES = [
        ("nueva", "Nueva"),
        ("contactado", "Contactado"),
        ("demo", "Demo programada"),
        ("propuesta", "Propuesta enviada"),
        ("cerrada", "Cerrada"),
    ]

    nombre_contacto = models.CharField(max_length=160)
    empresa_interesada = models.CharField(max_length=180, blank=True, null=True)
    rtn_empresa = models.CharField(max_length=20, blank=True, null=True)
    correo = models.EmailField()
    telefono = models.CharField(max_length=30, blank=True, null=True)
    servicio_interes = models.CharField(max_length=20, choices=SERVICIO_CHOICES, default="software")
    mensaje = models.TextField()
    solicita_prueba = models.BooleanField(default=False)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="nueva")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_creacion"]
        verbose_name = "Solicitud comercial"
        verbose_name_plural = "Solicitudes comerciales"

    def __str__(self):
        empresa = f" - {self.empresa_interesada}" if self.empresa_interesada else ""
        return f"{self.nombre_contacto}{empresa}"


class PlanModulo(models.Model):
    plan = models.ForeignKey(PlanComercial, on_delete=models.CASCADE)
    modulo = models.ForeignKey(Modulo, on_delete=models.CASCADE)
    activo = models.BooleanField(default=True)

    class Meta:
        unique_together = ("plan", "modulo")
        verbose_name = "Modulo por plan"
        verbose_name_plural = "Modulos por plan"

    def __str__(self):
        return f"{self.plan.nombre} - {self.modulo.nombre}"


def sumar_meses(fecha_base, meses):
    if not fecha_base:
        fecha_base = timezone.localdate()
    month_index = fecha_base.month - 1 + meses
    year = fecha_base.year + month_index // 12
    month = month_index % 12 + 1
    day = min(fecha_base.day, monthrange(year, month)[1])
    return date(year, month, day)


class PagoLicenciaEmpresa(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="pagos_licencia")
    plan_comercial = models.ForeignKey(
        PlanComercial,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pagos_licencia",
    )
    fecha_pago = models.DateField(default=timezone.localdate)
    cantidad_meses = models.PositiveIntegerField(default=1)
    monto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    metodo = models.CharField(
        max_length=30,
        choices=[
            ("efectivo", "Efectivo"),
            ("transferencia", "Transferencia"),
            ("deposito", "Deposito"),
            ("tarjeta", "Tarjeta"),
        ],
        default="transferencia",
    )
    referencia = models.CharField(max_length=120, blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha_pago", "-id"]
        verbose_name = "Pago de licencia"
        verbose_name_plural = "Pagos de licencia"

    def __str__(self):
        return f"{self.empresa.nombre} - {self.cantidad_meses} mes(es)"


class RespaldoEmpresa(models.Model):
    ESTADO_CHOICES = [
        ("generando", "Generando"),
        ("exitoso", "Exitoso"),
        ("fallido", "Fallido"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="respaldos")
    generado_por = models.ForeignKey(
        "core.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="respaldos_generados",
    )
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="generando")
    nombre_archivo = models.CharField(max_length=255, blank=True)
    registros_incluidos = models.PositiveBigIntegerField(default=0)
    archivos_incluidos = models.PositiveIntegerField(default=0)
    tamano_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    detalle_error = models.TextField(blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_finalizacion = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        verbose_name = "Respaldo de empresa"
        verbose_name_plural = "Respaldos de empresas"

    def __str__(self):
        return f"{self.empresa.nombre} - {self.fecha_creacion:%d/%m/%Y %H:%M}"


class TokenRespaldoEmpresa(models.Model):
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.CASCADE,
        related_name="tokens_respaldo",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    token_preview = models.CharField(max_length=24)
    creado_por = models.ForeignKey(
        "core.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tokens_respaldo_creados",
    )
    usado_por = models.ForeignKey(
        "core.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tokens_respaldo_usados",
    )
    referencia_pago = models.CharField(max_length=160, blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_expiracion = models.DateTimeField()
    fecha_uso = models.DateTimeField(blank=True, null=True)
    revocado = models.BooleanField(default=False)
    fecha_revocacion = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        verbose_name = "Token de respaldo empresarial"
        verbose_name_plural = "Tokens de respaldo empresarial"

    @property
    def vigente(self):
        return not self.revocado and self.fecha_uso is None and self.fecha_expiracion > timezone.now()

    @property
    def estado_display(self):
        if self.revocado:
            return "Revocado"
        if self.fecha_uso:
            return "Utilizado"
        if self.fecha_expiracion <= timezone.now():
            return "Vencido"
        return "Disponible"

    def __str__(self):
        return f"{self.empresa.nombre} - {self.token_preview}"


class TokenAccesoUsuario(models.Model):
    TIPO_INVITACION = "invitacion"
    TIPO_RECUPERACION = "recuperacion"
    TIPO_CHOICES = [
        (TIPO_INVITACION, "Invitacion"),
        (TIPO_RECUPERACION, "Recuperacion"),
    ]
    ENVIO_DESCONOCIDO = "desconocido"
    ENVIO_PENDIENTE = "pendiente"
    ENVIO_ENVIADO = "enviado"
    ENVIO_ERROR = "error"
    ESTADO_ENVIO_CHOICES = [
        (ENVIO_DESCONOCIDO, "Envio sin confirmar"),
        (ENVIO_PENDIENTE, "Sin enviar"),
        (ENVIO_ENVIADO, "Enviado al servidor de correo"),
        (ENVIO_ERROR, "Error de envio"),
    ]

    usuario = models.ForeignKey(
        "core.Usuario",
        on_delete=models.CASCADE,
        related_name="tokens_acceso",
    )
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    token_preview = models.CharField(max_length=20)
    estado_usuario_hash = models.CharField(max_length=64, blank=True, default="")
    estado_envio = models.CharField(
        max_length=20, choices=ESTADO_ENVIO_CHOICES, default=ENVIO_DESCONOCIDO,
    )
    fecha_intento_envio = models.DateTimeField(blank=True, null=True)
    fecha_envio = models.DateTimeField(blank=True, null=True)
    creado_por = models.ForeignKey(
        "core.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tokens_acceso_creados",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_expiracion = models.DateTimeField()
    fecha_uso = models.DateTimeField(blank=True, null=True)
    revocado = models.BooleanField(default=False)
    fecha_revocacion = models.DateTimeField(blank=True, null=True)
    ip_solicitud = models.GenericIPAddressField(blank=True, null=True)

    class Meta:
        ordering = ["-fecha_creacion", "-id"]
        verbose_name = "Token de acceso de usuario"
        verbose_name_plural = "Tokens de acceso de usuarios"

    @property
    def vigente(self):
        return not self.revocado and self.fecha_uso is None and self.fecha_expiracion > timezone.now()

    @property
    def estado_display(self):
        if self.estado_envio == self.ENVIO_ERROR:
            return "Error de envio"
        if self.revocado:
            return "Revocado"
        if self.fecha_uso:
            return "Utilizado"
        if self.fecha_expiracion <= timezone.now():
            return "Vencido"
        if self.estado_envio == self.ENVIO_PENDIENTE:
            return "Sin enviar"
        if self.estado_envio == self.ENVIO_DESCONOCIDO:
            return "Envio sin confirmar"
        return "Pendiente"

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.usuario.email or self.usuario.username}"
    
# ============================================
# PAGOS - CUENTAS POR COBRAR
# ============================================

class Pago(models.Model):

    factura = models.ForeignKey(
        'facturacion.Factura',
        on_delete=models.CASCADE,
        related_name='pagos_factura'
    )

    fecha_pago = models.DateField()

    monto = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    metodo = models.CharField(
        max_length=50,
        choices=[
            ('efectivo', 'Efectivo'),
            ('transferencia', 'Transferencia'),
            ('cheque', 'Cheque'),
            ('tarjeta', 'Tarjeta'),
        ]
    )

    referencia = models.CharField(
        max_length=100,
        blank=True,
        null=True
    )

    creado = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Pago {self.factura.numero_factura} - {self.monto}"
