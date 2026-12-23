# Publicar Crear y Editar factura

Después de actualizar el checkout `/var/www/dvsolutions-erp`, ejecutar como root
con el Python del entorno virtual:

```bash
python deploy/deploy_invoice_form_release.py --ref HEAD
```

Usar el SHA aprobado en lugar de `HEAD` para reproducir una publicación concreta.
El actualizador copia la release activa y cambia únicamente:

- `facturacion/templates/facturacion/crear_factura_premium.html`
- `facturacion/static/facturacion/factura_formulario.css`

La plantilla es compartida por Crear y Editar factura. El manifiesto fija los
hashes revisados del formulario y sus estilos; admite como origen la plantilla
anterior de `063ffb194a2a98db4277cef87d7aa2eb105d74c9` o la versión aprobada. Un
formulario activo desconocido o un CSS preexistente diferente detienen el proceso.

Conserva los demás archivos de la release activa, enlaces compartidos, datos,
entorno, configuración de empresas y temporizador CRM. Comprueba Django, el origen
de la plantilla y el CSS, las rutas de creación/edición y las rutas generales
existentes. Publica únicamente este archivo CSS, sin migraciones ni collectstatic
global. No envía formularios ni crea facturas.

Los respaldos y manifiestos quedan en
`/var/backups/dvsolutions-erp/factura-formulario-*`. Si falla una comprobación
posterior a la activación, el actualizador restaura la release anterior.

El resultado debe mostrar `DEPLOY_OK` o `ALREADY_ACTIVE`. Este despliegue no incluye
los cambios pendientes de la lista de facturas, su menú flotante ni su descarga.
