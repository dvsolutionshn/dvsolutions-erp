# Publicar la ventana de vista previa PDF

Después de actualizar el checkout `/var/www/dvsolutions-erp`, ejecutar como root
con el Python del entorno virtual:

```bash
python deploy/deploy_invoice_pdf_preview_release.py --ref HEAD
```

Usar el SHA aprobado en lugar de `HEAD` para reproducir una publicación concreta.
El actualizador copia la release activa y cambia únicamente:

- `facturacion/templates/facturacion/ver_factura_premium.html`
- `facturacion/static/facturacion/factura_visor.css`

El manifiesto fija los hashes revisados del visor y sus estilos; admite como
origen la plantilla anterior de `8ddc6dcffa0048df59552e1a958488223bb360ea` o la versión
aprobada. Una plantilla activa desconocida o un CSS preexistente diferente detienen
el proceso antes de modificar el servicio.

La mejora corresponde a la cabecera y al contenedor exterior del visor. Se
conservan los enlaces y permisos existentes, el JavaScript de apertura/cierre,
el modal de cobros y los PDF originales. El visor nativo del navegador mantiene
sus controles de zoom, impresión y miniaturas.

Conserva los demás archivos de la release activa, enlaces compartidos, datos,
entorno, configuración de empresas y temporizador CRM. Comprueba Django, el
origen de la plantilla y CSS y las rutas existentes. Publica únicamente este CSS;
no ejecuta migraciones ni collectstatic global. No crea documentos ni envía pagos.

Los respaldos quedan en `/var/backups/dvsolutions-erp/factura-visor-pdf-*`.
Si falla una comprobación posterior a la activación, el actualizador restaura
la release anterior. El resultado debe mostrar `DEPLOY_OK` o `ALREADY_ACTIVE`.

Esta publicación no incluye los cambios pendientes de la lista de facturas,
su menú flotante ni su descarga directa.
