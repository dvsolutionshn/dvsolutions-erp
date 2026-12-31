# Carga móvil: guardado de cirugía y lotes documentales

Alcance: `hospital_mia`, `medical_spa`, `luque_aestetic` y `serviciosmedicos`,
exclusivamente en las pantallas de la app. Sin migraciones ni cambios en
facturación, permisos, modelos o formularios compartidos de PC.

## Cirugía: bloqueo corregido y máximo de 500 MB

Se mantiene la selección múltiple del formulario de Citas. El máximo agregado
de todos los archivos es 500 MiB (524288000 bytes), mostrado como MB en la app.
La guarda usa el evento de envío anterior y comprueba su cancelación después
del despacho, en una tarea, no en una microtarea.

El fallo anterior se reprodujo con un botón nativo, el preflight privado real
y un archivo de un byte: una microtarea podía ejecutarse antes de que la
revisión de citas cancelara el primer submit. El guardado posterior se confundía
con un doble toque y quedaba bloqueado. Los tests anteriores basados únicamente
en `dispatchEvent()` no reproducían ese orden de ejecución.

Ahora una revisión o validación cancelada permite su guardado posterior; un
envío real sigue protegido contra duplicados. Un callback antiguo no puede
desbloquear un envío nuevo. No se cambia el preflight compartido, ni se añaden
reintentos automáticos, compresión o previsualización de los archivos.

El proxy de las cuatro rutas exactas `/EMPRESA/dashboard/citas/app/` pasa de
201M a 501M: 500 MiB de archivos más envoltorio multipart. PC y las empresas
fuera del alcance conservan 25M. No se elevan los umbrales de carga en RAM de
Django. Un límite de 500 MB no garantiza rapidez ni estabilidad de un teléfono
concreto: la prueba física en iPhone sigue siendo necesaria.

## Anexos documentales: múltiples archivos y máximo total de 2 MB

Documentos, exámenes y consentimientos PDF admiten varios archivos en una
selección. El límite conjunto es 2 MiB (2097152 bytes) por envío, no por archivo.
Se conserva el máximo de cantidad ya configurado en Django.

Cada archivo se valida con una instancia del formulario original y los mismos
metadatos del registro. Todos deben validar antes de guardar cualquiera. Se
crea un registro por archivo reutilizando el bloque de guardado original,
incluidos empresa, paciente, autor y auditoría. El lote es transaccional para
las filas de base de datos; no promete revertir archivos físicos si falla el
almacenamiento.

No se alteran los formatos originales: documentos pueden admitir Word, imágenes
y PDF; exámenes conservan sus PDF/imágenes permitidos y los consentimientos
siguen siendo PDF. Evolución foto/video, incapacidades y recetas generadas no
adoptan este flujo. Los archivos o registros anteriores no se modifican.

La interfaz muestra cantidad, peso y nombres como texto. El exceso de tamaño
se bloquea antes de enviar, conservando campos y selección. No lee los bytes ni
almacena medios en el navegador. Los formularios PC continúan siendo de un
archivo con sus validaciones anteriores.

## Publicación y comprobaciones

La publicación añade dos JS con URLs inmutables nuevas por commit. Copia la
versión privada realmente activa y sólo modifica ocho archivos de ejecución;
no reemplaza la versión reciente de la cuadrícula de cirugía ni otros ajustes.
Se verifican código, proceso, rutas y cambios concurrentes, con respaldo y
restauración independiente de la app y Nginx.

Las sondas del proxy usan encabezados fijos `Expect: 100-continue`, cero cuerpo
y ninguna sesión o dato clínico. No son subidas reales de 500 MB. Las pruebas
de navegador usan toque nativo, scripts originales, archivos diminutos y red
interceptada; los tamaños grandes se simulan sólo para comprobar las fronteras.
Los tests de Anexos sí ejercitan cuerpos sintéticos de 2 MiB, guardado múltiple,
auditoría, rechazo completo, permisos y nombres repetidos.

Resultados: 82 pruebas Django sobre la fuente privada fresca, 37 pruebas JS de
cirugía, 21 de Anexos y 71 pruebas puras del actualizador aprobadas. Hubo 34
casos de navegador con toque nativo para cirugía y 80 comprobaciones en 16
casos de Anexos. Para los tests heredados que leen `FieldFile.path`, sólo el
runner sintético usó almacenamiento de archivos dentro de un directorio
temporal; los settings productivos no se modificaron.

```bash
python3 -m unittest deploy.test_mobile_upload_completion_release deploy.test_mobile_surgery_uploads_release --quiet
python3 deploy/deploy_mobile_upload_completion_release.py --commit SHA_COMPLETO_REVISADO --dry-run
python3 deploy/deploy_mobile_upload_completion_release.py --commit SHA_COMPLETO_REVISADO
```

Rama de publicación: `codex/mobile-upload-submit-500mb-annexes-2mb`. No usar un
`git pull main` para sustituir íntegramente el código privado activo.
