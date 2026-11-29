# Reagendar con inicio y finalización en la app

Para Hospital Mía, Medical Spa, Luque Aestetic y Servicios Médicos, exclusivamente
en los controles móviles ya autorizados. Las agendas espejo conservan sus
restricciones y siguen administrando sus citas desde la empresa propietaria.

El menú Reagendar muestra Inicio y Finalización, precargados con el horario
actual. La finalización debe ser posterior y del mismo día, como en las reglas
existentes de edición. Se reutilizan las validaciones originales de
disponibilidad, capacidad y cruces, sin inicializar ni modificar catálogos.
El cambio afecta únicamente al horario individual de la cita, no a la duración
global del servicio. Se conservan los permisos, Virtual/Pagada/Cortesía,
observaciones, sincronización clínica y los avisos existentes.

Un cliente anterior que sólo envía el inicio conserva su duración efectiva al
moverse de fecha. Un fin explícitamente vacío o inválido no guarda ni envía
avisos. La web y las empresas fuera del alcance conservan el contrato anterior.
No hay modelos, migraciones ni cambios de facturación.

## Servidor

Ejecutar por SSH dentro del servidor Linux, no en PowerShell local:

```bash
cd /var/www/dvsolutions-erp
git status --short
git pull --ff-only origin main
.venv/bin/python deploy/deploy_app_rescheduling_release.py
```

No forzar un pull con cambios solapados. El actualizador copia la release
realmente activa, fija por hash el bloque de reagendado y los archivos nuevos y
conserva todos los demás bloques del módulo de vistas. No activa directamente
el checkout ni ejecuta migraciones, collectstatic o envíos reales. Comprueba
Python/Django/templates, PID/directorio efectivo, rutas anónimas de app/web,
webhook y temporizador; usa bloqueo y restaura sólo su propio override si falla
la activación. Los resultados son DEPLOY_OK, ALREADY_ACTIVE o DEPLOY_STOPPED;
no ejecutar actualizadores anteriores contra una app más nueva.

El respaldo y manifiesto se informan en el resultado bajo
`/var/backups/dvsolutions-erp/`. No es necesario reiniciar Nginx ni borrar
sesiones. Tras guardar cualquier trabajo abierto, cerrar y volver a abrir la
app para recibir los campos nuevos. WebKit de escritorio no sustituye una
verificación física del iPhone.
