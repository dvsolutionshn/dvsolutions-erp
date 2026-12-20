# Recordatorios desde las especialidades

Debajo del campo editable «Diagnóstico» aparece «Abrir recordatorios». El botón
abre una ventana compacta para consultar y programar recordatorios de calendario del paciente
actual. Funciona en web y app para las ocho especialidades con seguimiento
médico. Enfermería dispone del mismo programador cuando su rol tiene habilitada
la casilla de recordatorios.

La ventana usa un formulario independiente. Programar o cerrar un recordatorio
no envía la atención clínica, no navega a otra página y conserva los textos de
Historia, Diagnóstico y Plan que estén sin guardar. No se copia información
clínica privada al recordatorio.

## Programación existente

La ventana conserva las 24 casillas originales y permite «Crear tipo de
recordatorio». Se guardan el nombre y «Recomendar en», con opciones de 1 a 12
meses en pasos de medio mes. Medio mes significa 15 días adicionales. El plazo
queda fijo al crear el tipo y se reutiliza para otros pacientes de la empresa.

Al seleccionar un tipo, la fecha recomendada se calcula desde la fecha de atención
del formulario clínico, incluso cuando la atención todavía no se ha guardado.
Se suman primero los meses de calendario, ajustando el último día del mes, y
después los 15 días cuando corresponda. El plazo y la fecha resultante son de
solo lectura; se pueden ajustar hora, AM/PM, profesional opcional y nota.
Los plazos preparan una sola fecha; no crean recurrencias.

El catálogo se consulta sin crear registros por defecto. Los tipos nuevos son
exclusivos de su empresa y registran usuario y fecha de creación. El mismo nombre
y plazo no se duplica; un intento de reutilizar el nombre con otro plazo conserva
la regla original y muestra un error. Las citas anteriores conservan su nombre y
fecha, sin recalcularse ni enlazarse a un tipo editable.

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

En las especialidades médicas se requieren los permisos actuales de recordatorios
y de escritura de la especialidad, dentro de la empresa actual. Los perfiles de
solo lectura no pueden programar. GET y HEAD no crean datos.

### Enfermería y personal con acceso limitado

En **Configuración → Roles y Permisos → Pacientes**, la casilla
**Agendar recordatorios de tratamiento** permite abrir el programador. Se aplica
al rol de cada empresa; no se comprueba el nombre de la cuenta ni del rol.

Desde **Pacientes → Abrir expediente**, **Recordatorios de tratamiento** aparece
debajo de Enfermería. También está disponible dentro de los formularios editables
de Enfermería. El acceso recibe solamente nombre y foto del paciente, con una
fecha de atención para calcular las recomendaciones del catálogo de esa empresa.
Un mes y medio conserva el cálculo de un mes de calendario más 15 días.

El personal limitado puede programar y consultar los próximos recordatorios.
Sus rutas de edición o eliminación de seguimientos quedan bloqueadas; el acceso
antiguo de consulta conduce a la pantalla segura. La casilla no concede gestión
de citas, datos generales ni historia médica. La administración de tipos
compartidos conserva la autorización previa de las especialidades médicas;
la casilla de agendar no concede por sí sola esa administración.

La programación usa CSRF y valida paciente, empresa y opciones también en el
servidor. El servidor resuelve el tipo autorizado y calcula la fecha, rechazando
intentos de enviar otra fecha o plazo para ese tipo. Una fecha de atención vacía
o inválida impide programar y no se sustituye por el día actual. La creación del
tipo es un formulario separado y no crea citas ni envía la atención clínica.
Si una respuesta de guardado queda incierta, la ventana pide actualizar
y revisar la lista antes de volver a programar; no reintenta automáticamente.

## Verificación

Pruebas: `clinica.test_specialty_reminders`, `clinica.test_reminder_types` y
`node clinica/tests_js/test_specialty_reminders.js`. Incluyen las cuatro
empresas, las ocho especialidades, web/app, permisos, aislamiento, CSRF,
restricciones, fallos de presentación y conservación de borradores clínicos.
La revisión visual usa datos sintéticos y no envía mensajes.

La migración `0042_tiporecordatoriotratamiento` crea únicamente la tabla del
catálogo nuevo; no modifica pacientes ni citas. La publicación incluye el modelo,
el servicio de tipos, las plantillas y los dos estáticos. En producción se
conservan las migraciones privadas existentes mediante una unión sin operaciones,
y se aplica únicamente el plan revisado de esta tabla. Una reversión del código
conserva la tabla y sus tipos para evitar perder datos.
