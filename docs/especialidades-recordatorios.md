# Recordatorios desde las especialidades

Debajo del campo editable «Diagnóstico» aparece «Abrir recordatorios». El botón
abre una ventana compacta para consultar y programar recordatorios de calendario del paciente
actual. Funciona en web y app para las ocho especialidades con seguimiento
médico; Enfermería mantiene su formulario actual.

La ventana usa un formulario independiente. Programar o cerrar un recordatorio
no envía la atención clínica, no navega a otra página y conserva los textos de
Historia, Diagnóstico y Plan que estén sin guardar. No se copia información
clínica privada al recordatorio.

## Programación existente

La ventana muestra las mismas 24 casillas del panel «Recordatorios de tratamiento
al calendario»: Botox, Fillers, Alopecia y los demás tratamientos, con sus plazos
originales. Cada selección prepara una fila editable con tratamiento, fecha,
hora, AM/PM, profesional opcional y nota opcional. Se pueden agregar o quitar
filas antes de enviarlas. Los plazos sugieren una sola fecha; no crean recurrencias.

Las cuatro empresas, incluyendo Hospital Mía, reutilizan el motor de calendario
de `treatment_reminders.py`. Este acceso no usa la cola independiente de WhatsApp
ni exige servicio, contacto de WhatsApp o fecha recomendada. Las integraciones
anteriores de WhatsApp y cirugía se mantienen intactas.

El profesional seleccionado corresponde a la próxima cita; no cambia el autor
del formulario clínico. La programación conserva al usuario autenticado y las
validaciones existentes, incluido NO AGENDAR. Se validan todas las filas antes
de iniciar el guardado. Cada fila conserva la validación y los bloqueos del
modelo; si el estado cambia mientras se guarda, se confirman las filas creadas y
solo se ofrecen las pendientes. No se prolonga el bloqueo del paciente durante
la sincronización, que conserva sus propios bloqueos de agenda.
Los recordatorios existentes y el
historial clínico permanecen intactos.

## Acceso y errores

Se requieren los permisos actuales de recordatorios y de escritura de la
especialidad, dentro de la empresa actual. Los perfiles de solo lectura o con
expediente limitado no reciben este acceso. GET y HEAD no crean datos.

La programación usa CSRF y valida paciente, empresa y opciones también en el
servidor. Si una respuesta de guardado queda incierta, la ventana pide actualizar
y revisar la lista antes de volver a programar; no reintenta automáticamente.

## Verificación

Pruebas: `clinica.test_specialty_reminders` y
`node clinica/tests_js/test_specialty_reminders.js`. Incluyen las cuatro
empresas, las ocho especialidades, web/app, permisos, aislamiento, CSRF,
restricciones, fallos de presentación y conservación de borradores clínicos.
La revisión visual usa datos sintéticos y no envía mensajes.

No hay modelos ni migraciones nuevas. La publicación incluye los dos estáticos
`clinica/specialty_reminders.css` y `clinica/specialty_reminders.js` y preserva
las integraciones instaladas en producción.
