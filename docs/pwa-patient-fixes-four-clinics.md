# Correcciones de pacientes de la app clínica

Alcance exclusivo: `hospital_mia`, `medical_spa`, `luque_aestetic` y
`serviciosmedicos`. La versión PC, formularios y permisos existentes y las
operaciones/reglas de facturación permanecen sin cambios.

## Correcciones

- El selector de paciente en Citas descarta respuestas anteriores a la búsqueda
  actual. Invalida lecturas al seleccionar, limpiar, cerrar o suspender la página;
  usa cancelación cuando está disponible y conserva comprobaciones de vigencia
  cuando no lo está. La lista no se reemplaza durante el toque de una opción.
- El panel Pacientes consulta todo el directorio autorizado, por páginas de 40,
  y no sólo los primeros 320 registros. Conserva las tarjetas y los siete filtros
  actuales, favoritos, identidad de empresa, restricciones y enlace con la agenda
  central. «Mostrar más» conserva la presentación de 16 tarjetas por interacción.
- «Nuevo paciente» conserva `app=1` en las cuatro clínicas y utiliza la vista
  móvil y guardado originales. No cambia la ruta ni el formulario web por defecto.

La búsqueda completa también se mantiene disponible al recibir un formulario de
cita inválido. En ese caso se habilita únicamente la lectura del directorio: no
se cambia la inicialización original, el paciente seleccionado, los valores
escritos, el carrito o el filtro estático de facturas.

## Datos y permisos

El modo paginado es optativo sobre la misma ruta protegida de la app:
`?pwa_panel=patients&directory=1&page=1&page_size=40&patient_filter=todos`.
Las búsquedas viajan en el header privado existente `X-Clinica-Panel-Query`;
los favoritos usan IDs técnicos acotados en `X-Clinica-Patient-Favorites`.
No se agregan nombres, teléfonos o términos clínicos a las URLs nuevas.

Se reutiliza la proyección original de tarjetas. El filtro recorre únicamente los
cinco campos generales ya mostrados y no permite buscar por notas clínicas o
motivos privados de restricción. Los roles limitados o de sólo tarjetas conservan
su directorio protegido; el modo nuevo no les entrega DTO ni conteos adicionales.

Se conservan las prioridades originales del espejo de agenda (perfil compartido,
identidad y nombre no ambiguo) y la regla original de alerta. El modo nuevo usa
metadatos globales coherentes para sus filtros, pero sólo hidrata los objetos
ricos de una página. El protocolo sin `directory=1` mantiene el payload original
de hasta 320 pacientes para los clientes que ya estuvieran abiertos.

No se modifican los lectores de contactos, productos, inventario ni facturas,
los métodos de guardado, las asignaciones de usuarios o roles ni los modelos.

## Verificación y despliegue

Las pruebas usan datos sintéticos, transportes externos bloqueados y bases
desechables. La revisión de navegador utiliza una copia del código realmente
activo, sin entorno, datos o sesiones de producción; no sustituye un iPhone físico.

Resultados finales: 46 comprobaciones backend distintas (12 semánticas/consistencia,
8 independientes de política y 26 regresiones anteriores), 28 pruebas JS nuevas,
44 JS anteriores y 11 del actualizador aprobadas. WebKit y Chromium aprobaron
24 vectores de las tres correcciones entre las cuatro empresas y ocho controles
de formulario inválido, sin excepciones de página ni transportes externos.
La selección se contrastó con las respuestas reales de búsqueda parcial de
múltiples campos, sin cambiar su orden o reglas; en cada caso A y B eran distintos.

La revisión comprobó los 550 pacientes del conjunto sintético, incluidos los que
quedaban fuera de los primeros 320. Se conservaron favoritos y restricciones;
«Mostrar más» recorrió los 550 en Servicios Médicos en ambos motores. Los datos
escritos y el filtro/carrito original de facturas se mantuvieron en los casos
normales y de formulario inválido. Los controles de concurrencia nuevos sólo
mantienen un snapshot de IDs para conteos/páginas y omiten filas desaparecidas;
no bloquean, reparan ni modifican registros.

El parche de prueba sólo cambió cuatro archivos de la copia activa; los otros
1.531 conservaron su hash. Todas las vistas PC y el bloque de operaciones de
facturación de la plantilla móvil permanecieron iguales a la base revisada.

El actualizador `deploy/deploy_pwa_patient_fixes_release.py --commit <SHA>`
valida primero el parche exacto sobre la versión que ejecuta el servicio, no
reemplaza el checkout activo. `--dry-run` no copia ni reinicia. El despliegue real
clona esa versión, modifica sólo los cuatro archivos revisados, verifica Django
y la preservación del resto del código, guarda respaldo y activa con rollback.

No requiere migraciones, `collectstatic`, reiniciar Nginx, borrar sesiones o
borradores, enviar mensajes ni cambiar cuentas, permisos o secretos. El socket
de control del proceso anterior no se copia ni borra. No se modifica ni intenta
reparar el conflicto previo de migraciones ajeno a estas correcciones.
