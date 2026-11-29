# Mantenimiento de Citas de la app (cuatro clínicas)

Alcance: `hospital_mia`, `medical_spa`, `luque_aestetic`, `serviciosmedicos`.
No cambia el calendario web, modelos, permisos, operaciones de facturación ni datos.

## Qué corrige

- Un gesto cancelado podía dejar coordenadas pendientes y hacer que un toque
  posterior en un control navegara a otra fecha. Un único controlador acotado a
  Agenda activa limpia el gesto al cancelar, cambiar de pantalla, usar varios
  dedos o desplazarse verticalmente; conserva las fechas y enlaces existentes.
- Los detalles de citas ocultos descargaban fotos y metadatos de vídeos al entrar.
  Ahora cargan sólo al abrir su detalle y liberan el vídeo al cerrar. Los avatares
  de pacientes se cargan al mostrar su panel. Las vistas de semana, mes y año no
  generan paneles de acciones que no tienen un acceso desde esas vistas.

Son fallos de software reproducidos con datos sintéticos. WebKit de escritorio
no sustituye una verificación física del iPhone afectado ni prueba que toda
lentitud tenga esta misma causa. No se borra la sesión ni el trabajo guardado.

## Actualizar producción

Ejecutar por SSH **en Linux, no en PowerShell local**:

```bash
cd /var/www/dvsolutions-erp
git status --short
git pull --ff-only origin main
.venv/bin/python deploy/deploy_app_calendar_release.py
```

No continuar si hay cambios locales que se solapen o si `pull` no es avance
rápido. El script prepara una copia de la **release que realmente ejecuta
systemd**; no activa directamente el checkout de origen ni sustituye todo el
sistema. Por eso `git pull` seguido de un reinicio genérico no es equivalente.

El actualizador comprueba cuatro templates fijados a un commit y hashes, conserva
los archivos de la release activa y los enlaces compartidos, compila los templates
y ejecuta `manage.py check` sin peticiones de negocio autenticadas. No ejecuta
migraciones, `collectstatic`, borrado de caché/sesiones, envíos ni escrituras de
permisos. Aborta ante templates desconocidos o modificaciones concurrentes.

Guarda respaldo y manifiesto bajo `/var/backups/dvsolutions-erp/` (la ruta exacta
se informa en el resultado), crea un override nuevo del servicio y comprueba el
directorio efectivo y el proceso, salud HTTP anónima, rutas de app/web, webhook y
estado del temporizador CRM. Si falla la activación retira su propio override y
restaura el servicio anterior. No elimina overrides ajenos. La salud HTTP anónima
no acredita por sí sola las pantallas autenticadas del teléfono.

Resultado esperado: `DEPLOY_OK` o `ALREADY_ACTIVE`. Ante `DEPLOY_STOPPED`, revisar
la causa sin forzar archivos ni volver a ejecutar scripts de releases anteriores.
No hay que reiniciar Nginx para este cambio.

## Comprobar en el teléfono

Después de guardar cualquier formulario abierto, cerrar y volver a abrir la app.
En Citas, probar abrir una fecha anterior, buscar una persona, desplazarse
verticalmente, cancelar un deslizamiento y tocar Buscar o una fecha; no debe
cambiar a una fecha distinta por sí sola. Probar un swipe horizontal normal y
abrir/cerrar un detalle con foto/vídeo. Los colores, Virtual y Pagada deben
permanecer como estaban. Si persiste un bloqueo, registrar dispositivo/iOS,
empresa, vista, acción y hora sin mostrar información clínica.
