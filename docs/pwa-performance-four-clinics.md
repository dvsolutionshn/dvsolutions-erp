# Carga diferida de la PWA clínica

Alcance: `hospital_mia`, `medical_spa`, `luque_aestetic` y `serviciosmedicos`.
Conserva las tarjetas, formularios, navegación, permisos y operaciones actuales.
No modifica modelos, migraciones, rutas, reglas fiscales ni la versión PC.

## Cambios

- Inicio y los cambios de fecha dejan de serializar los directorios de pacientes,
  productos, existencias/lotes y todas las facturas ocultas en otros paneles.
- Cada panel consulta sus datos cuando se abre, por la misma ruta de la app,
  después de los controles originales de empresa, origen y acceso.
- La consulta de productos une la existencia en SQL: el caso sintético de
  0/25/180 productos controlados pasa de 1/26/181 SELECT a 1/1/1 SELECT.
- Ver facturas conserva las mismas tarjetas, PDF y detalle. Consulta 25 filas
  por página y permite recorrer todos los documentos autorizados. El buscador
  mantiene coincidencia por nombre, acentos y todos los términos; no se limita
  a los primeros documentos cargados.
- Las búsquedas nuevas no ponen nombres en la URL. Las respuestas son privadas,
  sin caché, y no agregan almacenamiento persistente de datos clínicos.
- La carga conserva campos escritos, paciente seleccionado, productos locales y
  cantidades/precios del borrador. Controla respuestas tardías, cambio de empresa,
  suspensión, reanudación y fallos de conexión, sin repetir formularios.

## Verificación reproducible

Usar exclusivamente el entorno aislado `config.settings_native_api_test`, que
emplea SQLite en memoria y bloquea transportes externos. Las pruebas nuevas son
`crm.test_mobile_pwa_panels`, `crm.test_mobile_pwa_panels_policy` y
`node crm/test_mobile_pwa_panels.js`. El mantenimiento de arranque, fechas,
reagendado, permisos y formularios PC requiere además las regresiones existentes.

El código de producción incorpora ajustes posteriores al checkout público. El
overlay aplica contextos exactos sobre esos archivos activos y rechaza cambios
desconocidos/ambiguos. No reemplaza archivos completos desde una rama antigua.

La revisión de navegador usó la plantilla activa y sus cuatro parciales actuales,
incluidos WhatsApp y tipo de paciente, sobre datos sintéticos: WebKit y Chromium,
16 casos y 112 comprobaciones responsive en total, sin errores JavaScript,
transportes externos ni operaciones distintas de GET. Conservó los borradores y
comprobó búsquedas más allá de la primera página y reanudación de pantalla.

Con un conjunto equivalente de 332 contactos, 180 productos rápidos, 181–182
productos de inventario y 67 facturas por clínica, el HTML inicial bajó de
1.11–1.15 MB a 0.26–0.28 MB (75.14–76.75%). Es tamaño sintético sin comprimir,
no una medición de latencia del servidor ni del iPhone físico.

La primera revisión amplia ejecutó 394 casos y reportó 17 fallos y cuatro errores.
Ocho métodos todavía esperaban DTO completos en el HTML o comparaban `Decimal`
con su representación JSON: se adaptaron sin cambiar sus datos/permisos esperados
y aprobaron dentro de las 51 regresiones finales. Los seis métodos restantes
(12 fallos, incluidos ocho subcasos, y un error) se reprodujeron con las mismas
firmas en el checkout limpio del commit base: cinco de terapias y uno de los
inicializadores originales de agenda. No se los presenta como aprobados.

La revisión adicional de virtuales/sólo consulta tuvo 26 aprobados y un error del
ensayo antiguo del plan de migraciones; ese error también se reprodujo sin el
parche. No se modifican guardados, modelos ni migraciones para ocultar resultados;
este despliegue no migra la base. No quedó una regresión nueva sin clasificar.

Pasadas finales específicas: 15 pruebas de lectores, 11 de política y aislamiento,
29 de seguridad del despliegue, 51 regresiones móviles y 44 pruebas VM del nuevo
coordinador, más 12 VM del buscador original. Estos bloques se informan por
separado; no se suman ejecuciones repetidas como pruebas distintas.

## Despliegue

`deploy/deploy_pwa_performance_release.py --commit <SHA completo> --dry-run`
valida el parche sin copiar ni reiniciar. El mismo comando sin `--dry-run`:

1. Comprueba servicio, rutas PC/app y versión realmente ejecutada.
2. Copia esa versión y aplica solamente seis archivos PWA revisados.
3. Verifica Django, origen de templates y preservación del resto del código.
4. Guarda respaldo y manifiesto bajo `/var/backups/dvsolutions-erp/`.
5. Activa la copia y restaura el servicio anterior si falla su comprobación.

La copia excluye únicamente `gunicorn.ctl` en la raíz cuando realmente es un
socket UNIX del proceso activo. No lo borra ni lo comparte con la nueva versión;
Gunicorn crea su propio control al arrancar. Los archivos normales con ese nombre
y los enlaces compartidos originales se conservan, y otros archivos especiales
no se omiten silenciosamente. El primer intento se detuvo antes de activar por
ese socket; la versión anterior y su proceso se mantuvieron funcionando.

No ejecuta migraciones, `collectstatic`, limpieza de sesiones, cambios de cuentas,
envíos, reinicio de Nginx ni cambios en los temporizadores CRM. Requiere Linux,
root y el commit publicado disponible en el repositorio del servidor. Los helpers
del despliegue deben ejecutarse desde ese mismo commit revisado, sin sobrescribir
el checkout activo ni cambios ajenos.

La revisión automatizada con WebKit no equivale a probar el iPhone físico de los
doctores; esa aceptación sigue siendo necesaria después de actualizar la PWA.
