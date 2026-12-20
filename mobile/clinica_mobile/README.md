# Cliente clínico nativo — pacientes, agenda, expediente y documentos

Proyecto Flutter separado para iOS y Android. No contiene una WebView ni abre
la PWA para sustituir pantallas. **No es todavía la aplicación clínica completa
ni una versión apta para uso con pacientes.**

## Estado real

- Implementado: modo offline explícito y modo conectado controlado, login,
  selección de empresa, permisos actuales, Inicio, pacientes y agenda con búsqueda,
  paginación, detalles y fechas locales. El bloque nuevo añade crear/editar pacientes
  y citas mediante los mismos formularios y guardados Django, sujeto a permiso.
  También expediente por área, historia general de consulta y notas clínicas
  con registro/edición autorizados, sin borrado ni nueva operación de firma.
  También recetas nuevas con medicamentos/plantillas originales, consulta de
  recetas/PDF, anexos clínicos con altas de archivos y manuales autorizados.
  La agenda ya conecta Día, Semana, Mes, Agenda, Próximas y Año, con resúmenes
  acotados y páginas; búsqueda por nombre en fechas anteriores/futuras. Incluye
  Reagendar (inicio y fin), Estado, Cancelar y Pagada/Cortesía bajo permisos
  independientes, sin convertir esas marcas en operaciones de facturación.
  Pacientes incorpora generar/copiar el enlace original de registro, sólo con
  su permiso actual y sin envíos automáticos ni datos del paciente en la app.
- Se conserva la paleta y el orden de accesos de la PWA como referencia. No se ha
  certificado paridad visual exacta: faltan pantallas, variantes, tipografía,
  logos y revisión comparativa con la doctora.
- Operación y Configuración conectan sus adaptadores autorizados. Facturación
  rápida, consulta y acciones de factura se detallan abajo. Los flujos parciales
  siguen inventariados en `docs/native_status.json`; no se declaran terminados
  todos los módulos del ERP. Compartir documentos y enviar por WhatsApp son
  acciones explícitas diferentes, nunca envíos automáticos.
- El modo offline usa exclusivamente datos ficticios. El modo conectado nunca
  los usa como sustituto de una respuesta real o de un error del servidor.
- El acceso real exige dos flags de build y la activación revisada de la API.
  Ambos están desactivados por defecto; publicar la rama no activa producción.
  Crear/editar necesita además `CLINICA_NATIVE_WRITES_ENABLED` en Django (false
  por defecto); los botones dependen de las capacidades actuales del servidor.
- La API Django nueva es aditiva. La PWA, web, Onix y operaciones de facturación
  conservan sus interfaces y operaciones. Dos hooks internos opcionales de CRM
  mantienen sus defaults web; no se crearon modelos, migraciones, cuentas o permisos.
  Para notas se comparte la orquestación original de guardado mediante un helper
  extraído, sin cambiar las pantallas, campos o validadores de la web.
  Recetas comparte igualmente el bloque original de guardado, sin nueva lógica
  de medicamentos o stock. Los anexos se agregan: nunca reemplazan el historial.

Empresas de referencia: `hospital_mia`, `medical_spa`, `luque_aestetic` y
`serviciosmedicos`. El selector offline no equivale a una autorización. En modo
conectado el servidor resuelve pertenencia, licencia, permisos y equipo en cada
consulta. Cambiar empresa pide un login nuevo; no se retargetea el token.

## Ejecutar la vista previa

Desde esta carpeta, con Flutter y el SDK de la plataforma configurados:

```sh
flutter pub get
flutter run
```

La entrada normal avisa que no está conectada y permite entrar expresamente a
la vista previa. Para abrir directamente los ejemplos durante desarrollo:

```sh
flutter run --dart-define=CLINICA_PREVIEW=true
flutter analyze
flutter test
```

Para un entorno HTTPS aprobado que tenga la API instalada y activada (el host
siguiente es sólo un ejemplo reservado, no el servidor real):

```sh
flutter run --dart-define=CLINICA_LIVE_ENABLED=true --dart-define=CLINICA_API_ORIGIN=https://clinica.example
```

No modificar el código para saltar la autorización de equipos. Si se solicita,
se usa un código preemitido por el administrador mediante el servicio existente.
La app no copia cookies de Safari ni aprueba equipos automáticamente. Contraseñas
pendientes se resuelven mediante el flujo existente, no desde este bloque.

El token clínico dura ocho horas y queda sólo en RAM. Sólo la credencial de equipo
se guarda protegida por plataforma, separada por origen, identificador de login
normalizado y empresa. No se almacenan contraseñas, pacientes, búsquedas ni PDFs.
Los alias correo/username no se enlazan automáticamente; usar el mismo identificador
o el proceso autorizado de código. Logout/expiración invalidan el ámbito; al pasar
a segundo plano se ocultan datos y se comprueba el acceso antes de volver a mostrarlos.

El destino iOS requiere macOS y Xcode. No se ha compilado ni firmado un IPA en
este entorno Windows, ni probado esta base en un iPhone físico. Los identificadores
de paquete, iconos de launcher y firma son de desarrollo, no de publicación.
Android no configura una firma release; no distribuir un build de prueba como
si fuera la aplicación de producción. El launcher se identifica como preview.
Se compiló un APK Android de depuración con la conexión desactivada; no se instaló
en un teléfono ni se distribuyó como sustituto de la app actual.

## Contratos y alcance pendiente

- [Estado nativo por bloques](docs/native_status.json): separa lo implementado,
  lo parcial y lo todavía pendiente. El catálogo conectado usa capacidades y
  descriptores actuales del servidor, no los marcadores de la referencia offline.

- [Inventario de paridad](docs/parity_inventory.json): familias y subflujos
  identificados en el código de la PWA. Sus marcadores `pending_native` conservan
  el estado de la auditoría inicial; no describen la disponibilidad actual del
  cliente. Una familia agrupa recorridos y no certifica una pantalla terminada.
- [Propuesta de API](docs/api_contract.json): siete contratos iniciales propuestos,
  conservada como documento histórico, no como contrato runtime actual.
- [Contrato implementado](docs/api_v1_contract.json): acceso/consulta y formularios
  nativos de pacientes, citas, expediente y notas. Incluye revisión y reintentos explícitos
  protegidos; las escrituras tienen su propia bandera desactivada por defecto.
- [Validación histórica offline](docs/validation_report.json): 34 pruebas locales y
  dos pruebas de renderizado aprobadas, con 32 capturas sintéticas generadas.
  No equivalen a pruebas en teléfonos ni a todas las pantallas terminadas.
- [Validación de acceso y consulta](docs/validation_connection_report.json):
  76 pruebas Flutter, 69 de la API, regresiones y una suite aislada de la política
  real de equipos; detalla el APK de prueba y las limitaciones de iOS y despliegue.
- [Validación de crear/editar](docs/validation_writes_report.json): pruebas de
  pacientes/citas, reintentos y formularios nativos. Incluye una prueba antigua
  del actualizador que también falla en el commit base y no se ocultó.
- [Validación de expediente y notas](docs/validation_records_report.json):
  permisos por área, formularios originales, bloqueo de enfermería y aislamiento
  de las cuatro empresas; detalla las pruebas sintéticas y los límites de iOS.
  Las pruebas nativas pasan; la batería ampliada conserva ocho fallos de pruebas
  clínicas anteriores, reproducidos también en el commit base y documentados sin
  alterar sus expectativas ni presentarlos como aprobados.
- [Validación de recetas y documentos](docs/validation_documents_report.json):
  permisos de lectura/registro/descarga, archivos originales, PDF y copias
  temporales, reintentos y límites de plataforma. No es una activación productiva.

`preview_navigation.dart` contiene únicamente una referencia offline del menú.
Una prueba compara sus 33 entradas con el inventario para detectar omisiones;
no se usa para resolver autorizaciones. La herramienta
`tool/capture_preview.dart` genera capturas con fuentes del SDK para revisión
local; necesita `FLUTTER_ROOT` y `CLINICA_QA_DIR` definidos. Sus PNG no se publican
ni se incluyen en el binario.

Los adaptadores Django reutilizan los modelos, permisos y helpers actuales, sin
duplicar reglas clínicas, fiscales o de inventario en Dart. Las dos fuentes de
`device_access` aprobadas se contrastaron con el servidor activo sólo mediante
lectura de hashes el 10/12/2026. No se consultaron cuentas ni datos clínicos y no
se desplegó ni activó la API. Dependencias ausentes o distintas bloquean con `503`.
El Git baseline no contiene esa política no publicada: no copiar trabajo ajeno ni
sustituirla por un mock para habilitar una instalación. Ver el [README API](../../clinica_native_api/README.md).

La autenticación, revocación y almacenamiento protegido están implementados y
probados con datos sintéticos. Faltan la validación física de Keychain/almacenamiento,
la compilación iOS y las pruebas reales autorizadas. Archivos protegidos, otros
flujos clínicos y demás módulos siguen pendientes. Las fotos de perfil y edición
de series no forman parte de estos formularios; se conservan los datos existentes.
No habilitar una distribución real sin
revisar el logging del proxy: las búsquedas GET no deben registrar nombres de pacientes.

Privacidad nativa: iOS añade una cobertura opaca «Clínica» al pasar a segundo plano.
Android 33+ excluye capturas de Recientes; Android 24–32 usa `FLAG_SECURE`, que también
restringe capturas, grabación y pantallas no seguras en primer plano. Las firmas se
verificaron contra los SDK locales, pero no se afirma una prueba física de estas protecciones.

El orden de migración es acceso/empresa, pacientes y agenda; clínica y documentos
existentes; productos/inventario y operación; configuración autorizada. Se
conservan los límites actuales: no crear cuentas, editar roles globales, ampliar
contabilidad ni incorporar el borrado de nota clínica excluido por el usuario.

Documentos: los formularios originales siguen siendo la autoridad. La app acepta
hasta30MiB por archivo (10MiB imagen,15MiB consentimiento), con límites explícitos
y lectura hasta32MiB; no recorta ni modifica archivos grandes existentes. Copias
privadas para visor/compartición se purgan por plazo y en el próximo inicio si el
OS terminó el proceso. Sólo la exportación que el usuario inició tiene una breve
ventana de lectura del receptor; no se afirma entrega ni se controla la copia del
destinatario. La selección/visor mantiene el borrador en RAM por una lease acotada
de2min, con cobertura de privacidad y nueva autorización al regresar. Fuera de esa
acción, segundo plano continúa descartando el trabajo sensible. Logout/cambio de
empresa o autorización invalidada cancelan la lease y limpian las copias propias.
Word se puede compartir con permiso, pero no tiene visor interno. La incapacidad
sin adjunto conserva sus campos; su impresión generada queda fuera de este bloque.

## Tratamientos, terapias y controles

Los cuatro perfiles de empresa comparten los mismos componentes nativos existentes.
Se añaden tratamientos (consulta/detalle/registro), planes clínicos aditivos,
terapias mediante sus notas originales, y los programas/tableros/sesiones directos
de cámara hiperbárica y terapias postquirúrgicas. Los formularios muestran los
campos y validaciones originales, con confirmación al finalizar/bloquear o al
habilitar un cupo. No se reescriben historiales ni se incorpora borrado.

Los accesos de «Más funciones» y del paciente dependen de las autorizaciones
actuales por empresa y por tipo de control. Un permiso de registro sin lectura
abre sólo su formulario, sin consultar atenciones previas. El permiso de un
control no habilita el otro ni concede un directorio de pacientes.

Las sesiones vinculadas conservan un circuito separado: su descriptor autorizado
abre su consulta, primer registro o «Editar sesión de la cita» con los formularios originales y el origen Hospital
Mía visible. Las cuatro empresas reutilizan la agenda central según los permisos
existentes; los controles propios históricos de una clínica satélite no se mueven
ni se hacen editables. No se abre una página web como sustituto.

Finalizar pide confirmación. Si faltan datos y el guardado original permite un
borrador, la app muestra «Borrador guardado; no se pudo finalizar», sin cerrar como
finalizada ni reenviar el POST. Corregir obtiene un formulario nuevo del borrador
real guardado. Revocar la fuente o cambiar empresa/sesión invalida el editor y los
resultados en vuelo, igual que el resto de datos sensibles.

Se mantiene el tema, tarjetas, navegación y controlador de formularios; esto no
certifica una copia pixel a pixel de la PWA ni una prueba física en iPhone. La
compilación y firma iOS siguen pendientes del paso de Mac/Xcode.

## Agenda nativa

Las seis vistas conservan los chips, tarjetas, colores y selección de fecha de
la interfaz actual. Mes muestra conteos por día y Año por mes; ambos abren el
nivel siguiente al tocarlo. Cada vista recibe sólo una página, nunca el año entero
de pacientes. La búsqueda por nombre conserva el alcance global que ya tenía.

Las acciones del detalle dependen del descriptor y del permiso exacto del servidor,
sin exigir el editor general a recepción que sólo puede reagendar o marcar pago.
La fuente se toma del detalle autorizado, no se inventa desde la empresa activa.
Cancelar conserva historial y pide confirmación; no incorpora borrado físico.

Al revocarse el acceso a la agenda central se descartan datos y texto de búsqueda
del origen, conservando fecha/vista y el acceso propio autorizado a pacientes.
No se reenvían guardados automáticamente. Disponibilidad/bloqueos, series y fotos
de citas tienen adaptadores separados; su permiso no se deduce de consultar agenda.

### Citas y controles vinculados: cierre funcional

El formulario reutiliza los detalles originales de atención: fases, sesiones,
tratamientos y horarios por atención. Las opciones y el progreso provienen del
servidor; Flutter no calcula un catálogo clínico paralelo. El constructor avanzado
y el alta rápida de tratamientos conservan la restricción original de Hospital
Mía; una agenda espejo no recibe derechos nuevos por usar los mismos componentes.

«Crear paciente sin salir» y «Agregar tratamiento» mantienen el borrador. Después
de un alta confirmada, una renovación explícita verifica el mismo formulario,
empresa de origen y permisos antes de conservar los valores. Si algo cambió o
el alta quedó sin confirmar, el borrador no se envía ni se repite automáticamente.
Las series reutilizan las validaciones originales de una atención y su guardado.
Cuando se crean varias citas, la confirmación conserva los IDs exactos guardados,
no reconstruye el grupo con una búsqueda posterior.

El proceso original activa determinados avisos y recordatorios al guardar. Esos
campos se muestran informativos, activos y no editables para no prometer una
desactivación que el backend original no aplica. No cambia ninguna regla de envío
ni se realizan avisos reales en las pruebas.

Desde una cita se puede iniciar el primer control de cámara/postquirúrgico,
consultar el existente aunque esté finalizado o editar un borrador autorizado.
Los accesos «Cámara desde citas» y «Postquirúrgicas desde citas» usan su lista
diaria protegida, sin exigir consulta de agenda general a un rol sólo clínico.
Una sesión finalizada nunca se reabre. Corregir un primer registro guardado como
borrador abre su editor existente, no otro formulario de alta.

Se conserva el vínculo original con Hospital, el paciente y la cita; no se crean
programas/sesiones con GET. El primer guardado y su comprobante comparten una
transacción y auditoría técnica obligatoria. Un replay exacto sólo confirma el
resultado anterior después de volver a autorizar, sin crear otra sesión.
Por decisión del usuario, Citas conserva «Cancelar» y no incorpora borrado físico.

## Enlace de registro en Pacientes

«Generar y copiar enlace» reutiliza la invitación original de siete días. El toque
autoriza la generación y la copia al portapapeles; no envía mensajes, no abre una
WebView y no crea el expediente hasta que el paciente complete el formulario público.
Los usuarios autorizados a generar pero no a listar pacientes reciben sólo una
tarjeta de registro, sin búsquedas, fichas, contadores o consulta al directorio.

La dirección se valida contra el origen HTTPS del servidor y queda sólo en RAM;
en pantalla se muestra enmascarada. Cerrar, suspender o cambiar autorización/empresa
la descarta. La copia explícita pertenece al portapapeles del SO y puede permanecer
fuera de la app; no se limpia el portapapeles automáticamente.

Si se pierde la respuesta, «Verificar el mismo intento» usa el mismo recibo: puede
confirmar que se generó, pero no recuperar la URL ni generar otra por sí solo.
«Generar otro» requiere confirmación y no revoca el enlace previo. El formulario
público conserva su comportamiento original: no se promete consumo de un solo uso.
Preconsultas y control global de invitaciones siguen siendo recorridos separados.

## Productos e inventario

Las cuatro empresas comparten las mismas pantallas/componentes nativos de
catálogo, existencias, producto, bodegas, lotes e historial. Los botones y datos
dependen de las capacidades actuales del servidor; esto no certifica paridad
pixel a pixel con la PWA ni que toda la app esté terminada.

Catálogo, inventario e historial tienen permisos de lectura distintos. El catálogo
muestra el precio autorizado y el perfil, sin saldos/costes; stock no concede
precios ni catálogo. El historial no se habilita por inferencia desde una tarjeta.
Sus filtros y conteos son del servidor; los conteos representan movimientos,
no unidades ni cálculos contables. No se abre la web para sustituir estas pantallas.

La búsqueda de existencias conserva la normalización NFD y el substring originales.
Los chips Todos/Bajo/Sin stock/Próximos a vencer y sus alertas usan las reglas del
servidor, incluido el intervalo original de 0 a 60 días. Las páginas contienen hasta
50 elementos. «Bodegas» muestra totales calculados sobre todos los lotes activos
antes de paginar, no sobre los lotes visibles. «Lotes» muestra cada cantidad y
bodega con prioridad FEFO por fecha. La interfaz no suma páginas ni reemplaza el
saldo general por esos totales; conserva ceros/negativos o diferencias históricas
sin presentarlas como una reparación.

Crear/editar producto muestra los campos de `ProductoForm` y los validadores
originales, con decimales sin conversión a enteros. Conserva la foto existente;
seleccionar/reemplazar fotos no forma parte de este bloque. La configuración
ausente se informa: abrir un formulario no prepara ni renombra bodegas.

Las acciones autorizadas separan «Registrar lote nuevo», ajuste y transferencia.
Lote nuevo utiliza el formulario web canónico, no el antiguo alta-o-incremento:
un número duplicado no incrementa silenciosamente un lote existente. Las cuatro
clínicas mantienen FEFO y no ofrecen entradas sin lote. Ajustar permite el ajuste
negativo original y el mínimo opcional; omitir el mínimo lo conserva. Transferir
registra la pareja original de movimientos entre bodegas propias sin alterar el
saldo global. Se mantienen auditoría y permisos originales, sin crear derechos.

Los movimientos requieren confirmación. Un resultado incierto sólo permite
verificar expresamente el mismo intento, con su recibo y revisión; no se envían
POST automáticos. Repetir el recibo no duplica existencias y un fallo revierte el
guardado/recibo juntos. El resultado de stock identifica un lote o movimiento,
no necesariamente el producto. Cambiar empresa o revocar acceso invalida los
datos/formularios en vuelo. No se incorpora borrado ni administración de bodegas.

Límites conocidos: el desempate entre lotes de igual vencimiento usa colación SQL
y PK, que puede diferir de `casefold` en la PWA para Unicode/mayúsculas. La búsqueda
exacta usa streaming y requiere revisar cursores/pool PostgreSQL antes de una
activación real. Las pruebas son sintéticas; no equivalen a pruebas físicas en
iPhone/Android ni certifican todas las carreras con operaciones web simultáneas.

No se modifican facturas, cobros ni pantallas web. La API y escrituras continúan
apagadas por defecto, y los flags live del cliente siguen siendo una activación
separada. Este bloque no despliega el servidor, no distribuye una aplicación de
producción ni compila/firma iOS; Mac/Xcode y validación física siguen pendientes.

## Operación, configuración y opciones clínicas — bloque 1

El espacio nativo reutiliza el catálogo autorizado del servidor y las mismas
tarjetas, colores y formularios para las cuatro empresas. No abre la web. Cada
formulario queda ligado a familia, función, acción, registro y paciente; un
botón visible no sustituye la autorización del backend.

Proveedores permite consulta y altas/ediciones autorizadas. Compras conserva la
cabecera y todas las líneas al abrir un alta auxiliar de proveedor o producto.
Después de un alta confirmada se renueva la revisión de la compra **nueva** sin
reemplazar el borrador: si los campos o permisos cambiaron, se bloquea el envío
y se exige revisar/recargar expresamente. No se repiten POST automáticamente.
Aplicar una compra requiere confirmación y conserva los efectos originales.
Si el documento quedó guardado pero requiere revisión administrativa, se muestra
ese resultado sin presentarlo como finalización completa ni repetir el guardado.
Su aviso no sensible queda sólo en RAM y no reemplaza un aviso de resultado
incierto. Recibos incorpora consulta, detalle y PDF original; su editor documental
no forma parte de este bloque.

Configuración conecta profesionales, servicios, catálogo de agenda, usuarios,
roles explicados de consulta y las opciones autorizadas de empresa, avanzadas y
comunicación. Las dos acciones de usuario separan asignar un rol existente y
editar permisos locales; no crean cuentas ni alteran roles compartidos. Un
guardado confirmado de usuarios vuelve a autorizar la sesión y descarta las
vistas anteriores. Empresa mantiene su guarda de superadministrador: identidad y
contacto autorizados no convierten licencia, módulos ni datos fiscales en campos
editables. No se muestran credenciales ni se realizan envíos de prueba.

«Más opciones clínicas» mantiene el paciente seleccionado para antecedentes,
captura especializada de evaluación/tricopigmentación, historia general y
restricciones de agenda. «No agendar» y «Habilitar citas» son acciones distintas,
con motivos y confirmaciones originales. Disponibilidad/bloqueos se abre desde
Agenda sin volver a hoy ni cambiar de vista. Sólo disponibilidad y series dependen
del origen central; las secciones propias de la empresa no se limpian por una
denegación exclusiva de ese origen. Gastos Adicionales conserva su función
documental original, con líneas y PDF; no añade conversión a facturas.

Preconsultas y series ya tienen adaptadores nativos: enlaces por paciente y
seguimiento según autor/permiso original, copia explícita de una dirección
efímera y series originales con comprobante exacto y confirmación de cantidad.
Plantillas de recetas y manuales PDF también reutilizan los formularios,
medicamentos y guardados originales. No adjuntar otro PDF conserva el existente;
su sustitución utiliza un archivo nuevo, sin borrar el anterior.

Las fichas de paciente, producto y cirugía autorizada incorporan sus fotos sin
otro catálogo paralelo. Perfil/producto sólo reemplazan su foto; cirugía añade
una imagen y conserva las anteriores. Se mantienen los archivos previos, el
historial de Evolución y los permisos originales. La galería muestra metadatos
paginados, no carga todas las imágenes: el visor privado se abre explícitamente.
JPG/PNG/WebP se validan sin reescribir bytes; cámara, HEIC y otros formatos no
adquieren soporte por esta adaptación. Los archivos históricos de otro formato
se conservan y se advierten en la galería.

### Facturación rápida: conservar la app anterior

El cliente conectado incorpora los tres pasos originales: paciente/cliente,
productos o servicios y pago. Conserva fecha, método, caja/banco, referencia y
notas por concepto, con confirmación explícita antes de emitir. Crear un producto
desde la factura conserva el borrador. Cambiar de pestaña también lo conserva en
RAM, sin cargar ese formulario antes de abrirlo y sin persistir datos clínicos.
Los cambios de empresa, cierre de sesión y suspensión mantienen la privacidad.

El servidor reutiliza los guardados POS y de producto rápido originales mediante
una extracción compartida, sin duplicar CAI, correlativos, impuestos, inventario,
cobros o contabilidad. Buscar no crea clientes ni configura cuentas: seleccionar
un paciente sincroniza su cliente mediante la función original sólo dentro del
guardado confirmado. Una configuración incompleta o incoherente no se repara
desde la app. Revisión y comprobante transaccional impiden reenvíos automáticos;
un resultado desconocido queda bloqueado para revisión.

`Ver Facturas` muestra número resumido, cliente, monto, fecha y estado, búsqueda
por cliente, detalle y PDF original con sus permisos independientes. El menú
«Más acciones» conecta edición, cambio de fecha, corrección fiscal histórica,
anulación y eliminación exclusivamente cuando las reglas originales lo permiten.
Se conservan productos, cantidades, precios, descuentos, impuestos y notas;
eliminar exige motivo y escribir `ELIMINAR`. No cambia ninguna regla fiscal.

Los cobros de la factura permiten registrar, corregir y anular mediante los
formularios y guardados originales, además de abrir el recibo PDF protegido.
«Cobros» en Más funciones sólo abre las facturas cuando ya existe permiso de
consulta y alguna acción de cobro. El comprobante de impresión se adapta como
PDF original; no promete impresión automática ni reproduce la envoltura HTML.

«Enviar por WhatsApp» es distinto de «Compartir PDF»: reutiliza la Cloud API
original y pide confirmar el destinatario antes de enviar. También está en el
resultado de Facturación rápida para usuarios que pueden enviar pero no listar
o imprimir. La autorización se comprueba de nuevo en el servidor; el botón no
concede consulta, impresión ni envío. No se muestran credenciales.

Un envío `sent` significa aceptación por el proveedor, no entrega al paciente.
Si el resultado queda desconocido, no se reenvía ni se habilita otro intento
automáticamente: se debe verificar manualmente antes de continuar. El servidor
confirma una marca técnica antes de llamar al proveedor y nunca la rearma en
esa sesión. El límite separado de 512 marcas por sesión no es un permiso ni
una garantía entre sesiones, dispositivos o la web; al llenarse falla cerrado.
Las pruebas sólo utilizan transporte simulado, sin enviar mensajes reales.

Los flags siguen apagados. Publicar este código no reemplaza la app instalada,
no despliega producción ni compila/firma iOS o certifica un teléfono físico.

## Envíos clínicos originales

Recetas y manuales ahora incorporan envío explícito por correo o WhatsApp de la
empresa activa, conservando sus permisos y documentos originales. Manuales añade
la preparación original de enlaces firmados para copiar: «Preparado» no significa
«Enviado». Su historial compacto es sólo consulta y tiene permiso independiente.
Los botones no conceden acceso a directorios, PDFs o contactos restringidos.

Preconsultas ofrece enviar por WhatsApp el enlace recién generado en esa pantalla,
sin generar otro ni revocar invitaciones. El enlace sólo vive en RAM y se descarta
al suspender/cerrar la sesión; el listado histórico no recupera tokens. Gastos
Adicionales conserva correo y WhatsApp con el destino editable original: primero
se revisa el destino, luego se confirma. Modificarlo exige revisar nuevamente.

Cada pantalla presenta canal, documentos y destinatario antes del envío. Los
resultados parciales o desconocidos requieren revisión manual: no se repite el
POST ni se habilita automáticamente un nuevo intento. La sesión mantiene sólo
un comprobante técnico sin datos clínicos. Un resultado aceptado por el proveedor
no certifica entrega al paciente. Compartir PDF y copiar siguen separados del
envío de la empresa. No cambia la interfaz web, facturación ni permisos.

Este bloque sólo publica código probado con datos sintéticos y transportes
simulados; no envía mensajes reales ni instala una app. Mac/Xcode, firma iOS,
activación controlada y prueba física siguen siendo etapas pendientes.

## Despliegue

Este bloque añade el cliente y `clinica_native_api`, más el registro aditivo de
URL/flag. No hay migraciones nuevas. Para una conexión real se necesita un despliegue
revisado que preserve el release activo y configure HTTPS/logging/activación;
un `git pull` en otro checkout no actualiza necesariamente el servicio. No se ejecutó
ese despliegue en este bloque ni se reemplazó la app actual. Firma iOS, TestFlight y
una eventual publicación son etapas posteriores; no hay una app publicada en App Store
ni se adquirió una membresía.
