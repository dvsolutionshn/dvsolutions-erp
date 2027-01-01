# Anexos múltiples en la app de las cuatro clínicas

Alcance: `hospital_mia`, `medical_spa`, `luque_aestetic`, `serviciosmedicos`, sólo las vistas APP. No se modifican modelos, migraciones, formularios canónicos, permisos, facturación ni la presentación PC.

## Uso y límites

- Evolución mantiene dos selectores: fotos y videos. Ambos admiten varios archivos en el mismo envío y comparten un máximo de 200 MiB (209715200 bytes).
- Se conserva el máximo individual de 10 MiB por foto y 120 MiB por video, y los formatos originales. Cada archivo crea su propio registro de evolución con el tipo, título, descripción, fecha, paciente, empresa y autor del formulario.
- Exámenes, Documentos, Laboratorio, Radiología, Remisiones, Detalles de remisión y PDF de consentimiento mantienen su selección múltiple y el máximo conjunto de 200 MiB. Sus límites individuales de 50 MiB y 15 MiB para PDF de consentimiento no se amplían.
- El máximo de cantidad es el de Django, sumando ambos selectores. No se introduce otro máximo arbitrario.
- Por decisión del usuario, Incapacidades genera un solo certificado, con su adjunto opcional original. Los respaldos múltiples se cargan en Documentos del paciente; no se duplican certificados por archivo.
- Las fotos/videos de cirugía en Citas conservan su límite de 500 MiB y su flujo de preservación de selección; esta publicación no modifica esos archivos.

El control local de peso/cantidad conserva los datos y la selección al bloquear el envío. Limpiar un selector no vacía el otro. No se leen los contenidos de archivos con JavaScript, no se almacenan en el navegador y no hay reintentos automáticos.

Se validan todos los archivos con instancias nuevas del formulario original antes de guardar. Los registros y auditorías del lote se escriben en una transacción de base de datos. El almacenamiento de archivos no es transaccional. Un error del servidor que vuelva a mostrar este formulario de Anexos todavía exige reseleccionar los archivos, como advierte la pantalla; no es un borrador persistente ni una garantía frente al cierre del navegador.

## Verificación

Hay pruebas de múltiples imágenes/videos, validación Pillow, MIME y tamaños originales, total exacto/+1 byte, campos inesperados, cantidad combinada, autorización y paciente ajeno, reversión de registros/auditorías, modo PC e Incapacidades individual. Los tests de política que alteran `.size` no representan transporte real.

La revisión adicional aislada de esta entrega utilizó cuerpos multipart reales de 200 MiB en las cuatro empresas: dos JPEG de 1 MiB y dos MP4 silenciosos de 99 MiB por empresa. Se comprobaron contenido SHA-256, almacenamiento, autor y paciente; un envío real de 200 MiB+1 byte no creó registros ni auditorías. Las cargas y medios de ese entorno temporal se eliminaron. No se usaron pacientes reales ni transportes externos.

WebKit y Chromium se revisaron a 320/390 píxeles con los dos selectores y el control de envío compartido. Esa revisión usa archivos pequeños y tamaños declarados para sus casos de frontera; no sustituye un iPhone físico.

## Actualización del servidor

No ejecutar `git pull` ni sustituir la versión privada activa con el repositorio público. El actualizador copia la versión activa, aplica sólo siete recursos revisados y conserva los cambios ajenos (incluidos Citas y WhatsApp). Agrega una ruta de carga APP de Evolución con envoltura proxy de 201 MiB exclusivamente para las cuatro clínicas; PC sigue con su límite original. Versiona solamente el JS de Anexos, con respaldo y restauración si falla la activación.

En la terminal Linux del servidor, sustituir `SHA_VALIDADO` por el commit publicado de esta rama:

```sh
git -C /var/www/dvsolutions-erp fetch origin codex/mobile-annexes-all-multiple
git -C /var/www/dvsolutions-erp rev-parse FETCH_HEAD
annex_review=$(mktemp -d /var/tmp/mobile-annex-media-review-XXXXXX)
git -C /var/www/dvsolutions-erp archive --format=tar SHA_VALIDADO deploy | tar -x -C "$annex_review"
/var/www/dvsolutions-erp/.venv/bin/python "$annex_review/deploy/deploy_mobile_annex_media_release.py" --commit SHA_VALIDADO --dry-run
```

Sólo tras un ensayo satisfactorio:

```sh
/var/www/dvsolutions-erp/.venv/bin/python "$annex_review/deploy/deploy_mobile_annex_media_release.py" --commit SHA_VALIDADO
systemctl show dvsolutions.service --no-pager -p ActiveState -p WorkingDirectory -p MainPID -p NRestarts
```

No requiere migraciones ni cambios de cuentas o autorizaciones. Las sondas del proxy envían sólo cabeceras y cero bytes de archivos: verifican límites de transporte, no guardados clínicos. No se deben ejecutar pruebas de carga con pacientes reales en producción.
