# API clínica nativa: acceso, consulta y edición autorizada

Adaptador nuevo sobre Django y las funciones existentes de clínica/agenda. No
duplica modelos ni introduce reglas fiscales, cuentas o permisos. Las rutas web,
PWA y Onix conservan sus implementaciones. El registro de URL y la bandera son
aditivos; `CLINICA_NATIVE_API_ENABLED` permanece desactivada por defecto.

Contrato implementado: [api_v1_contract.json](../mobile/clinica_mobile/docs/api_v1_contract.json).
Incluye login/logout exclusivos del cliente nativo, bootstrap, pacientes, citas,
expediente, recetas y documentos clínicos.
Crear/editar pacientes y citas exige además `CLINICA_NATIVE_WRITES_ENABLED`,
también desactivada por defecto. Publicar código no activa ninguna escritura.

## Expediente clínico y notas

El hub del paciente separa su ficha administrativa, la historia general de sólo
consulta y las notas fechadas por área. Un permiso de crear puede abrir un hub
vacío para registrar, pero nunca concede historial, conteos o respuestas generales.
Se conservan los límites de tarjetas, roles limitados, área, sección, licencia y
empresa; las notas clínicas no se espejan entre empresas.

El lector usa las proyecciones y etiquetas originales: no devuelve JSON clínico
bruto, archivos, tokens ni notas privadas del doctor. La historia general es la
última preconsulta general completada autorizada; un alta administrativa pendiente
no se presenta como una historia médica respondida.

Las notas usan `HistoriaClinicaEspecialidadForm` y una extracción mínima del
guardado original en `_guardar_historia_formulario`, compartida con sus dos vistas
web existentes. No se cambian sus formularios, validadores, redirects ni pantallas.
Las respuestas base permanecen versionadas y separadas del texto de cada atención.
El editor sólo habilita su modificación con el checkbox y permiso originales.

El recibo nativo vincula paciente, namespace y tipo antes del replay; mantiene
compatibilidad con los recibos previos de pacientes/citas. Una nota de enfermería
finalizada queda bloqueada por el modelo y pide confirmación explícita en la app.
Su recibo exacto puede confirmar un guardado perdido con la autorización vigente,
sin permitir otra edición. No existe ruta ni acción para borrar notas o firmarlas.

Los nueve tipos pueden consultarse según los permisos actuales. Crear corresponde
a los siete tipos de nota genérica existentes; cámara y postquirúrgico son sólo
seguimiento médico, no creación de programas o sesiones. La captura especializada
de evaluación/tricopigmentación y la edición de la anamnésica general siguen fuera
de este bloque; sus textos genéricos existentes no se convierten en un editor JSON.

## Formularios y guardado

Las recetas nativas consultan el historial y registran recetas nuevas con el
formulario, parser de medicamentos, catálogo compartido y guardado originales.
Las plantillas se aplican expresamente sin reemplazar lo ya escrito. PDF y
compartición usan el permiso original de enviar recetas; el PDF conserva el
generador/template actual. No se añade edición de recetas históricas ni envíos
automáticos por WhatsApp/correo.

Los anexos son altas adicionales: exámenes, evolución foto/video, consentimientos
y seis categorías documentales, incluida incapacidad. No reemplazan ni borran
archivos anteriores. Un usuario de sólo subida obtiene un catálogo de formularios
sin consultar registros previos. Apertura de anexos exige también el permiso
canónico de descarga; ver manuales no concede compartirlos. Los medios nunca
se publican como URLs ni se abren mediante cookies del navegador.

El transporte nativo limita cada archivo a30MiB (imagen10MiB, consentimiento15MiB)
y el multipart a32MiB. Los formularios originales validan además sus tipos/tamaños.
Lectura hasta32MiB: los archivos existentes mayores se conservan íntegros. Las
huellas de binarios participan sólo en el HMAC del recibo; no se guardan en sesión
binarios ni hashes clínicos sin clave. Las cargas sólo escriben nombres UUID
nuevos en FileSystemStorage sin overwrite; un fallo revierte el registro y limpia
únicamente archivos nuevos confirmados sin referencias. Otros storages bloquean
la subida, no se sustituyen por un backend permisivo.

Abrir/compartir usa un puente nativo de bytes, nunca URL/bearer, con copias
temporales privadas, no respaldables y de nombre aleatorio. La compartición
explícita conserva una ventana acotada para que el receptor lea; no se interpreta
el cierre del selector como entrega al paciente. Se limpia al vencer y en el
próximo inicio si el proceso fue terminado; logout/revocación limpian sin esa
excepción. Word admite compartir, no un visor interno. Firma/compilación iOS y
la interoperabilidad real con apps receptoras siguen requiriendo prueba física.

Los esquemas nativos leen los mismos formularios Django: paciente corto (23
campos visibles y cuatro secciones) y `CitaClienteForm`. No se crea un catálogo
de validaciones en Dart. Los helpers actuales conservan numeración, sincronización
de pacientes/clientes entre las cuatro clínicas, sincronización de citas y auditoría.
Los campos clínicos/históricos fuera del formulario corto no se exponen al editor.
Fotos de perfil y edición de series quedan pendientes; no se borran al editar.

Dos hooks internos opcionales en CRM mantienen los valores predeterminados de
la web: la app omite la inicialización de catálogos al preparar el formulario y
difiere las notificaciones originales hasta después del commit. No se modificaron
templates web ni lógica fiscal. Los avisos flash del guardado nativo usan un
almacenamiento efímero separado, no cookies ni mensajes privados del proveedor.

Cada formulario recibe una revisión HMAC y un grant específico de la sesión,
empresa y acción. El guardado y su recibo comparten transacción con el bloqueo de
la fila `Session`. Hasta 16 intentos de 15 minutos, sin cuerpo clínico almacenado:
repetir explícitamente la misma clave y el mismo contenido devuelve el ID ya
guardado después de revalidar la autorización. Una respuesta perdida no se debe
reintentar creando una nueva intención. No hay reenvíos POST automáticos.

Los cambios concurrentes detectados devuelven 409; los errores originales de
validación, 422 por campo. Los bloqueos nativos no equivalen a certificar todas
las carreras con escrituras web ni sustituyen pruebas de concurrencia PostgreSQL.

## Seguridad y dependencias

- No se acepta autenticación ambiental por cookies ni peticiones de navegador.
  La exención CSRF es sólo para este transporte bearer, sin CORS.
- Se usa el backend Django configurado y la tabla `Session` existente con
  audiencia clínica, empresa y expiración de ocho horas. No contiene claves
  `_auth_user_*`: el token no autentica en la web ni en Onix.
- Cada lectura revalida la cuenta, contraseña, empresa, licencia, permisos y
  autorización del equipo. La agenda compartida comprueba también su propietario.
- El adaptador **requiere** las reglas de equipo revisadas de la instalación.
  Hash/signatura/esquema desconocidos devuelven `503`, nunca un permiso implícito.
  Las dos fuentes aprobadas coinciden con las del release activo verificado en
  lectura el 10/12/2026; no se activó la API ni se consultaron cuentas reales.
- El Git baseline no contiene esas fuentes/modelos no publicados. No publicarlas
  mezclando trabajo ajeno, ni sustituirlas por mocks para activar producción.
  Las pruebas de mocks verifican fallos y el contrato; la suite de integración
  explícita requiere un overlay QA aislado con la política real revisada.

## Pruebas locales, sin conexiones externas

Desde la raíz del checkout con sus dependencias Python instaladas:

```sh
python -m django test clinica_native_api --settings=config.settings_native_api_test --noinput
python -m django check --settings=config.settings_native_api_test
```

Esta configuración usa SQLite **en memoria**, correo en memoria y un runner que
bloquea sockets salientes. No cargar el archivo de entorno del servidor para estas
pruebas. `device_integration_cases`, `write_integration_cases` y
`history_integration_cases`, `document_integration_cases`, `workflow_integration_cases`
y `control_integration_cases` y `linked_control_integration_cases` no se descubren automáticamente: sólo se ejecutan
en un checkout QA que incorpore los cuatro modelos de seguridad y los helpers
aprobados, con una base sintética. No ejecutar esa suite en la base productiva.

No hay migraciones nuevas de esta API. No es necesario ni correcto migrar la base
para suplir una política de seguridad ausente.

## Tratamientos y controles directos nativos

Para las cuatro clínicas, el transporte adapta `TratamientoPacienteForm`, la
bitácora aditiva `PlanTratamientoPacienteForm` y los formularios originales de
programa/sesión de cámara hiperbárica y terapias postquirúrgicas. Terapias reutiliza
las rutas y formularios de notas del área `terapias`. No duplica modelos ni lógica
médica. Los helpers compartidos extraen sólo los guardados originales; las vistas,
formularios, campos, redirecciones y validaciones web conservan su comportamiento.

Crear tratamiento no concede ficha/historia del paciente; su selector proviene
del formulario original. Planes y controles no conceden un directorio adicional.
La consulta de planes mantiene la proyección compartida ya autorizada, sin HEA ni
notas privadas. Los identificadores manual/especialidad son espacios separados.

Los controles directos conservan fases, cupos y sesiones, borrador/finalización,
campos de firma existentes y bloqueo final. Guardar programa y sesión es una sola
operación original atómica; habilitar un cupo postquirúrgico es otra confirmación
explícita, no crea una atención ni altera cobros. GET no inicializa programas.
Revisiones y recibos se vinculan a paciente/tipo/programa/sesión/fase/número para
no confundir historiales ni repetir un guardado con la misma intención.

Las sesiones ligadas no se editan con el guardado de controles directos. El
descriptor autorizado permite abrir su editor nativo separado, descrito abajo.
No se cambia facturación, permisos, cuentas, inventario ni datos reales.

## Sesiones vinculadas a citas

La interfaz nativa se ofrece desde las cuatro empresas sobre el origen clínico
original de Hospital Mía, igual que el enlace de la agenda web. Conserva filtros
de espejo, acceso/equipo de ambas empresas y permisos clínicos de Hospital; no
convierte permisos de una clínica en derechos sobre otra. Los controles propios
históricos de las otras clínicas siguen en consulta, sin adquirir un gate nuevo
de Hospital ni trasladarse entre pacientes/empresas.

`linked_controls` edita sesiones existentes, con los ModelForms y guardado
atómico CRM originales. Fase/número impuestos por cita no son asignables. No
inicializa ni crea sesiones/programas en GET, no altera citas/pagos y no envía
avisos. Las sesiones finalizadas conservan su bloqueo.

Si el intento original de finalizar permite guardar borrador, la respuesta es
HTTP200 `outcome=draft_saved`, nunca finalización ni error422 después de un commit.
El recibo guarda sólo ID/enum, no los errores clínicos. La app conserva la pantalla
como borrador confirmado y Corregir obtiene explícitamente un formulario nuevo;
no reenvía el POST. Un422 normal sigue significando que no hubo guardado.

## Calendario y acciones de agenda nativos

Las seis vistas (`day`, `week`, `month`, `agenda`, `upcoming`, `year`) usan los
rangos civiles originales. Sin `view` se conserva la API antigua del día. Cada
vista entrega una sola página y resúmenes de hasta61 días o12 meses; no descarga
todos los pacientes del año. Servicios Médicos sigue aplicando el predicado
original del profesional antes de contar/paginar, mediante streaming acotado.
Las búsquedas por nombre conservan su alcance global, anteriores/futuras, aunque
esté seleccionada una vista mensual/anual. GET no inicializa catálogos.

Las acciones dedicadas `reschedule`, `state`, `cancel`, `marks` usan los permisos
existentes por acción, sin exigir el editor general a quien sólo puede reagendar
o marcar pago/cortesía. Reagendar reutiliza ambos horarios y sus validadores.
Estado/cancelación conservan confirmación, motivo y nota original. Las marcas
actualizan únicamente los campos autorizados y su sincronización clínica: no
ejecutan facturación ni el guardado general que recalcula otros campos.

Los guardados originales de CRM se comparten mediante helpers con defaults web
intactos. Sólo la llamada nativa difiere sus avisos originales hasta el commit;
rollback/recibo repetido no envían de nuevo. No se certifica entrega al paciente.
Disponibilidad/bloqueos, series y fotos de citas tienen sus adaptadores separados.

### Completar el formulario y el primer control con cita

`appointment_writes` presenta metadatos tipados de los detalles originales,
progreso y selección de tratamientos; los valores se vinculan a `CitaClienteForm`
y a su parser original, nunca a una nueva regla de capacidad, agenda o clínica.
Los GET no inicializan catálogos. Se conservan los límites originales del
constructor Hospital y la agenda espejo. Las notificaciones que el guardado
original fuerza activas se explican como campos informativos, no como un opt-out.

`appointment_auxiliaries` adapta las altas rápidas originales de paciente y
tratamiento con ámbito exacto `{kind,appointment_id,source_company_slug}`,
vinculado a la empresa/sesión, permisos y revisión del formulario padre. Sus
helpers, validación de nombre y lectura de progreso son compartidos con las
vistas originales, cuyas pantallas y comportamiento se mantienen. El cliente
renueva y compara el esquema antes de recuperar su borrador; nunca autoenvía.
La creación múltiple guarda sólo los IDs técnicos exactos del resultado en el
comprobante, no datos clínicos ni una consulta de grupo reconstruida al repetir.

`GET agenda/<appointment_id>/controls/<kind>/` añade consulta del control cerrado
o pendiente; `GET .../form/` prepara el primer registro y POST lo guarda mediante
el mismo contexto, formularios y helper original. Crear usa un ámbito distinto
de editar: programa y sesión son siempre null en el ámbito y se resuelven en el
servidor. El resultado identifica la nueva sesión, no la cita del recurso.
La auditoría técnica obligatoria del primer registro y el comprobante se guardan
en la misma transacción; errores revierten todo. Los errores clínicos sólo se
devuelven en la respuesta, nunca se persisten en el comprobante.

`GET agenda/controls/<kind>/` es la lista por tipo/día con paginación acotada,
sin formularios ni cuerpos clínicos fuera de página. Mantiene autorización por
área y origen, no inventa el requisito de agenda general para el acceso clínico
de Hospital. Leer no exige el flag de escritura. Los estados finalizados, permisos
de sólo lectura y filtros de origen/empresa siguen bloqueando modificaciones.
Las capacidades de altas rápidas del bootstrap no ejecutan la puerta del origen:
una denegación de Hospital no invalida la sesión ni los pacientes propios de otra
clínica. Preparar o guardar sigue comprobando esa puerta obligatoriamente.
Los bloqueos de empresa de Citas/controles usan `no_key=True` para no oponerse al
`KEY SHARE` de claves foráneas de guardados clínicos concurrentes que ya tienen
el paciente bloqueado. Las pruebas SQLite verifican la intención y rollback;
no certifican todos los intercalados de PostgreSQL ni escritores web antiguos.
No se añade borrado físico de citas por elección expresa del usuario; Cancelar
continúa usando su operación original. No cambian web ni facturación.

## Enlace de registro de paciente nuevo

`patients/registration-link/form/` obtiene el intento autorizado y
`POST patients/registration-link/` acepta únicamente `fields:{}`, revisión y clave.
Usa el generador original y la invitación de siete días; no crea el expediente
ni envía mensajes. Conserva las restricciones actuales de empresa, recepción,
tarjetas, clínica de consulta y permisos de generar/crear pacientes.

La URL usa sólo el origen HTTPS canónico configurado por el servidor y la ruta
pública original. No recibe URL, paciente, empresa o vigencia del cliente. El
token sólo aparece en la primera respuesta: la sesión/recibo guarda ID y digest,
nunca el enlace. Un recibo repetido confirma la creación con `url:null`, sin
recuperar el secreto ni generar otro. La app ofrece copiarlo explícitamente;
no abre la web ni envía WhatsApp. El portapapeles es externo a la app.

No se promete consumo de un solo uso: el formulario público original sigue
intacto. Preconsultas y control global de invitaciones no se agregan en este bloque.

## Productos e inventario de las cuatro clínicas

El bloque nativo abarca `hospital_mia`, `medical_spa`, `luque_aestetic` y
`serviciosmedicos`, sobre los mismos modelos y permisos de la instalación. No
añade derechos entre empresas ni requiere acceso a la agenda de Hospital para
consultar las existencias propias de una clínica satélite.

Las capacidades `products_read`, `inventory_read` e `inventory_history_read` se
comprueban por separado. El catálogo permite consultar productos/servicios,
incluidos los inactivos autorizados, precio y perfil farmacéutico; no consulta
existencias ni expone costes. El modo stock no concede catálogo ni precios.
Kardex conserva la intersección original: inventario y, en roles granulares
v2/v3, el permiso de ver Kardex. Los permisos de crear/editar producto, crear
lote, ajustar y transferir son independientes; un formulario autorizado no
concede un directorio de productos ni consulta general de inventario.

Las lecturas validan las relaciones de empresa antes de filtrar, agregar o contar.
Cada página tiene hasta 50 elementos. El detalle separa el saldo general registrado,
los totales por bodega y las filas lote/bodega ordenadas por vencimiento FEFO. Los
totales por bodega agrupan **todos** los lotes activos propios en bodegas activas
antes de paginar bodegas; nunca se calculan sumando la página visible de lotes.
Se conservan cantidades cero/negativas registradas y saldos históricos diferentes,
sin reparar ni afirmar una reconciliación. Las alertas usan los criterios actuales:
lote vencido antes de hoy y próximo a vencer entre hoy y 60 días, considerando el
saldo positivo del lote después de agrupar sus bodegas. Stock mínimo/sin stock
siguen usando el saldo general original.

El historial conserva tipos, fechas, autoría/auditoría histórica, deduplicación
de regalías y orden del Kardex original. La mezcla y sus conteos se hacen en SQL;
sólo se hidratan los movimientos de la página. Los resúmenes cuentan registros,
no unidades. No devuelve documentos contables, enlaces fiscales ni costes.

Crear/editar producto reutiliza `ProductoForm` y el guardado original, incluyendo
sus campos dinámicos, distribución de existencias y perfil. Los campos decimales
de estos esquemas conservan su tipo decimal, sin redondearlos a enteros. La
preparación nativa omite inicializadores; una configuración insuficiente se
informa sin crear/renombrar bodegas. No incorpora carga o borrado de fotos: la
foto existente se conserva. El constructor web mantiene su valor predeterminado.

Registrar lote usa el formulario **web canónico de lote nuevo** y sus validadores:
exige el vencimiento/identidad aplicables y rechaza el duplicado; no reutiliza el
antiguo alta-o-incremento móvil. Las cuatro clínicas mantienen FEFO: no se habilita
una entrada sin lote. El ajuste ofrecido es negativo, con descuento FEFO y mínimo
opcional; omitir el mínimo lo conserva. La transferencia reutiliza el guardado
pareado original entre dos bodegas propias, mantiene el saldo global y la auditoría.
El ID del recibo de stock corresponde al lote/movimiento, no al producto.

Los movimientos piden confirmación explícita. Revisión, ámbito de producto/acción,
recibo y transacción evitan duplicar el intento exacto; un fallo de guardado o
recibo revierte también existencias y auditoría de negocio. No hay reenvíos POST
automáticos, borrado de productos ni administración global de bodegas en este bloque.

Límites conocidos: entre lotes con la misma fecha, el desempate nativo usa colación
SQL y PK estables; puede diferir del `casefold` Python de la PWA para mayúsculas o
Unicode, sin cambiar la prioridad por vencimiento. La búsqueda de stock conserva
el substring/NFD original mediante un iterador de memoria acotada; revisar cursores
de servidor y compatibilidad del pool PostgreSQL antes de activarla. No se certifica
concurrencia con todas las escrituras web ni una prueba física de iOS.

Las pruebas locales usan datos sintéticos y política revisada en un overlay QA
aislado; `inventory_integration_cases` es una suite explícita, no para producción.
Esta publicación no cambia facturación ni sus operaciones, no despliega y no
activa `CLINICA_NATIVE_API_ENABLED`/`CLINICA_NATIVE_WRITES_ENABLED`, ambas false por
defecto. Tampoco completa los demás módulos pendientes de la app.

## Espacios nativos de operación, configuración y clínica

`workspace/` es un registro cerrado de adaptadores, no un visor web ni un CRUD
genérico de modelos. Sus descriptores y capacidades separan consultar, crear,
editar y configurar; un permiso de acción no concede el directorio. El scope del
recibo liga familia, función, acción, registro y paciente con la empresa/sesión.

Operación incorpora proveedores y registro de compras con los Forms/formset y
guardados originales. La compra nueva conserva cabecera y líneas al abrir el
alta auxiliar autorizada de proveedor/producto. Tras el alta obtiene un grant
nuevo sólo si el esquema sigue idéntico, sin descartar valores ni reenviar POST.
Los recibos se consultan/abren/comparten como PDF original: no se registran pagos
ni se incorpora edición de recibos. Si el proceso original guarda una compra
pero reporta un problema administrativo, el resultado y su replay conservan un
enum de revisión pendiente, nunca un éxito incondicional ni texto financiero
persistido en el recibo nativo.

Configuración adapta profesionales, servicios, catálogo de agenda, usuarios y
permisos por empresa, roles clínicos explicados de consulta, empresa, avanzado y
comunicación. Crear cuentas/editar roles globales sigue fuera. Empresa mantiene
su puerta exclusiva de superadministrador y sólo permite identidad/contacto:
fiscales, licencia y módulos se conservan sin ejecutar la activación de perfil.
Avanzado conserva los permisos originales de Django; no expone credenciales.

Clínica agrega captura especializada de evaluación/tricopigmentación, antecedentes
con antes/después, completar historia general, restricciones auditadas de nuevas
citas y bloqueos de disponibilidad con las mismas guardas y confirmaciones.
Completar una historia preserva respuestas no ofrecidas y no consume un enlace
público que sigue pendiente. Las citas futuras no se cancelan automáticamente.
Disponibilidad conserva su origen autorizado; no crea derechos sobre otra empresa.

Gastos Adicionales reutiliza su documento interno, líneas, auditoría y PDF, sin
conversión fiscal. Una configuración necesaria ausente se informa sin inicializar
o reparar Facturación. Los archivos y datos históricos permanecen intactos.

Los módulos adicionales aún separados se detallan en el estado nativo actual,
no en los marcadores históricos `pending_native` del inventario inicial. Este
bloque no instala una app, activa la API ni certifica un teléfono físico.

## Enlaces, series y documentos administrativos

Los workspaces cerrados también adaptan enlaces de preconsulta, series originales
de citas, plantillas de recetas y administración de manuales PDF. Los enlaces se
copian explícitamente y su dirección sólo existe en la primera respuesta; el
comprobante no guarda tokens ni URL. Recepción conserva su filtro original por
autor. Las series registran IDs exactos y vuelven a validar el origen y el espejo
de Servicios Médicos al confirmar el comprobante. No se reintentan envíos solos.

Los archivos de manuales mantienen los límites y validadores originales y el
transporte multipart cerrado. Una edición sin archivo conserva el PDF; reemplazarlo
genera otra ubicación segura y nunca elimina el archivo anterior. Se comparten
los primitivos existentes de almacenamiento, sin exponer rutas de disco o URLs.
Las fotos se adaptan por registro, sin un catálogo paralelo ni habilitación
implícita de archivos: permisos independientes de consulta/carga, perfil/producto
reemplazados sin borrar archivos y cirugía por adición original. Los metadatos
no abren imágenes; el visor privado valida formato y referencias. Los alias que
los guardados originales añaden a Evolución mantienen su permiso clínico original,
su fila histórica y comprobaciones de todas las referencias conocidas. Sólo esas
dos rutas de lectura de imagen aceptan los prefijos originales de perfil/cirugía;
no cambia ningún prefijo de escritura ni se permiten archivos de otra ficha.
No hay nuevas migraciones ni privilegios.

## Facturación rápida nativa sobre el POS original

`operations/invoices` permite consulta por cliente, detalle, PDF y creación rápida;
`operations/invoice_products` es un alta auxiliar independiente, sólo `create`.
Ambos usan el contexto exacto de empresa, formularios nativos acotados y los
comprobantes de sesión existentes. Los permisos de consulta, POS, producto e
impresión siguen separados; no se concede ningún privilegio nuevo.

La extracción compartida de `_guardar_venta_pos` y
`_guardar_producto_rapido_pos` mantiene el guardado original para web y nativo.
CAI, numeración, inventario, asientos, pago y recibo se procesan por las mismas
funciones originales dentro de la transacción con el comprobante nativo.
Los `GET` no inicializan configuración, clientes, bodegas ni cuentas. El vínculo
paciente/cliente sólo se sincroniza al confirmar el `POST`, dentro de esa misma
transacción. La configuración fiscal debe existir y ser coherente; no se repara.

## Acciones nativas de facturas y envío explícito

Las rutas cerradas `invoices/<id>/actions/<action>/` añaden formularios,
opciones y guardado para editar, cambiar fecha, corregir número fiscal, anular,
eliminar borrador/histórico y registrar/corregir/anular cobros. Reutilizan los
formularios, parsers y bloques de guardado originales extraídos a helpers que
también usan las vistas existentes. No cambia el HTML, los permisos, CAI,
correlativos, inventario, contabilidad, auditoría ni reglas fiscales de la web.

Cada acción valida de nuevo empresa, relaciones, configuración ya existente,
licencia, sólo lectura y autorización original de ruta/acción. El permiso POS
no es requisito general ni concede editar, eliminar o enviar. La fecha tiene
su permiso separado. Las líneas de edición conservan sus IDs originales y las
omisiones se traducen al borrado original del formset; no se aceptan IDs ajenos.
La descripción manual oculta se conserva sin hacerla editable por el cliente.

El ámbito exacto es `{invoice_id,action,payment_id}`; el pago sólo corresponde
a su factura y empresa. Las escrituras transaccionales comparten revisión,
hash de intención, bloqueo de sesión y comprobante. Un replay exacto reautoriza
al actor sin volver a ejecutar una anulación/eliminación ya confirmada, y no
depende del estado mutable que esa misma acción cambió. Una intención distinta
o un permiso revocado se rechaza. El resultado siempre identifica la factura.
Los recibos se sirven como PDF protegido sin reenviar HTML ni redirecciones.
El antiguo ticket se presenta como comprobante PDF, no impresión automática.

La acción `send` usa un protocolo separado del motor transaccional: muestra el
destinatario, exige confirmación y reutiliza la generación PDF y transporte
Cloud WhatsApp originales. Una transacción durable confirma primero una marca
`unknown`, libera sus bloqueos y sólo entonces realiza la llamada externa.
Se mantienen los permisos originales general/POS, incluidos roles sólo envío;
no se añade un requisito de listado o impresión. Un `sent` no prueba entrega.

Se conservan hasta 512 marcas técnicas por sesión, separadas del límite de 16
formularios transaccionales. Las marcas `sent/unknown` no se expulsan ni rearman:
un historial lleno falla cerrado. El replay nunca reenvía. No se garantiza
exactly-once entre sesiones, dispositivos o la web; un resultado desconocido
requiere revisión operativa, no un nuevo intento automático. No se guardan PDF,
teléfono ni respuestas del proveedor en los comprobantes. Todas las pruebas de
transporte son simuladas y no se han enviado mensajes reales.

## Envíos clínicos nativos: recetas, manuales, preconsultas y gastos

El protocolo separado `delivery/` adapta únicamente los envíos originales de
las cuatro clínicas. Recetas y manuales permiten correo y WhatsApp Cloud; manuales
también conserva preparar un mensaje con enlaces firmados para copiar expresamente.
Preparar no se presenta como enviar. Las recetas incluyen sus manuales vinculados.
No se cambian plantillas, permisos, reglas de facturación ni interfaces web.
Los helpers compartidos conservan sus defaults originales; la comprobación de
aceptación de correo y el error genérico del historial son específicos del cliente
nativo. El historial de manuales requiere su permiso original independiente.

Cada envío muestra paciente, canal, documentos y destinatario autorizado, con
confirmación explícita. Un permiso de enviar no concede un directorio ni acceso
a datos de contacto restringidos. Gastos conserva la edición original del correo
o teléfono destinatario; exige una vista previa nueva antes de confirmar y
rechaza un destinatario modificado después. Una preconsulta sólo envía el enlace
existente recién generado, en RAM: no regenera ni revoca invitaciones, no recupera
su token desde el historial ni incrementa intentos de llenar el formulario.

Antes del transporte se confirma una marca técnica durable `unknown` y se
liberan los bloqueos; autorización, datos y destino se comprueban nuevamente.
No hay reintentos automáticos ni rearme después de `sent/partial/unknown/prepared`.
Los recibos guardan sólo IDs, HMAC, estados y tiempos, no nombres, destinatarios,
PDFs, enlaces ni respuestas del proveedor. El texto preparado sólo se devuelve
una vez en RAM; consulta de estado y replay no lo reconstruyen. La protección es
acotada a 512 marcas por sesión, no una garantía permanente entre dispositivos,
sesiones o envíos web. Aceptación del proveedor no demuestra entrega o lectura.

Compartir PDF por el sistema operativo y copiar enlaces siguen siendo acciones
separadas. No se enviaron mensajes reales ni se activó o desplegó producción.

## Revisión de activación

Este commit no despliega el servicio. Deben revisarse el release realmente activo,
su configuración y un rollback, sin reemplazar cambios ajenos por un checkout de
GitHub. Verificar además HTTPS/proxy y rate limiting perimetral; `X-Forwarded-For`
arbitrario no se usa como identidad de acceso.

Las búsquedas `GET ...?q=` pueden incluir nombres de pacientes. Antes de activar,
la ubicación de esta API en Nginx/proxy/APM debe omitir o redactar argumentos,
cuerpos, credenciales y tokens. No usar el log combinado estándar con `$request`
completo para búsquedas clínicas. Si se desactiva el access log de esta ubicación,
conservar métricas agregadas de estado/latencia y la auditoría autorizada del ERP.
También redactar el segmento token de las rutas públicas originales de registro
(`/formularios/clinica/nuevo/<token>/` y `/formularios/clinica/<token>/`), incluyendo proxy/APM, antes de distribuir
enlaces reales. Esta revisión local no certifica la configuración de logs del servidor.
No reemplazar el upstream ni el bloque Nginx general copiando un ejemplo.

Publicar código no firma ni instala un IPA: el cliente necesita compilación iOS
en Mac/Xcode y pruebas físicas. No se han hecho compras ni publicación en tienda.
