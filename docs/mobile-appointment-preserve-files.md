# Citas APP: corregir errores sin volver a seleccionar las fotos

Alcance exclusivo de las entradas móviles de `hospital_mia`, `medical_spa`, `luque_aestetic` y `serviciosmedicos`. No cambia el diseño de los campos, los permisos, las reglas de agenda, el guardado de citas, la auditoría ni facturación.

## Problema corregido

La revisión privada anterior comprobaba `form.is_valid()`, pero respondía solamente `aviso: null` cuando había un error. El cliente interpretaba esa respuesta como autorización para enviar el formulario. La respuesta HTML de validación sustituía el documento y el navegador vaciaba el selector de archivos.

La revisión móvil nueva utiliza el formulario canónico completo y devuelve errores por campo explícitos. Un dato omitido, horario inválido, sesión vencida, fallo de conexión o protocolo incompatible no permite continuar silenciosamente al envío de fotos. Se señalan los campos en el mismo documento y la selección permanece intacta.

## Conservación durante el envío final

El multipart final sigue siendo nativo del navegador: se dirige a un iframe oculto del mismo origen. El JavaScript no lee, comprime, copia ni convierte las fotos/videos a buffers o base64. La respuesta móvil opt-in es JSON correlacionado con un identificador del intento:

- `invalid`: muestra los errores sin sustituir el formulario. Conserva la selección y permite corregir y guardar de nuevo.
- `saved`: abre la redirección original de la misma agenda, después de que el guardado canónico haya terminado.
- Respuesta desconocida, incompleta, ajena al intento o insegura: conserva los archivos y bloquea reenvíos. Pide verificar la agenda y confirmación manual antes de habilitar otro intento. El identificador del intento no es un permiso ni una garantía de idempotencia.

No hay reintentos automáticos. Los cambios de campos, acción del formulario o metadatos de archivos invalidan una revisión anterior. La confirmación de citas del mismo día reutiliza el comprobante firmado del sistema existente.

Las fotos no se aparcan en registros clínicos temporales ni se guardan en localStorage, IndexedDB o cachés de páginas. **La conservación depende de mantener abierto el documento:** cerrar la app, recargar voluntariamente o que iOS termine el proceso sigue pudiendo perder la selección. No es un borrador permanente ni un guardado sin conexión.

## Backend y aislamiento

El encabezado `X-Validar-Cita-App: 1` activa una revisión sólo en las cuatro rutas APP exactas. Se aplican primero autenticación, permisos, selección de empresa/paciente y construcción del formulario original. La revisión envía únicamente controles de texto y metadatos acotados de archivos, nunca sus bytes. Se reutiliza la validación de tipo, tamaño y cantidad del campo original, incluido el total de cirugía de 500 MiB.

La revisión no inicializa catálogos ni copia pacientes. La compatibilidad del constructor privado separa el bloque de inicialización de sus querysets por empresa: conserva las opciones y los permisos al revisar, y mantiene el comportamiento anterior por defecto para web y guardados normales.

Los errores del POST real se responden sólo para un marcador móvil válido. El JSON permite iframe del mismo origen; no se abre el acceso desde otros sitios ni se cambia la política global de archivos privados. Los formularios web y clientes sin opt-in conservan sus respuestas originales. Si faltan APIs necesarias, la pantalla móvil avisa y bloquea el envío, en lugar de arriesgar la selección.

## Publicación y verificación

El overlay revisa ocho archivos y preserva los cambios privados fuera de las funciones, constructor e inclusiones expresamente adaptados. No sustituye `crm/views.py`, `crm/forms.py` o la agenda completos por una versión pública antigua. Conserva Nginx y los límites existentes de cirugía 500 MiB y anexos 200 MiB. Usa copia del release activo, recursos JS versionados, respaldo y el motor de restauración anterior; no requiere migraciones.

Comando del actualizador, desde una copia revisada que contenga sus módulos y el commit disponible en el repositorio del servidor:

```bash
.venv/bin/python deploy/deploy_mobile_appointment_preserve_release.py --commit <SHA_COMPLETO> --dry-run
.venv/bin/python deploy/deploy_mobile_appointment_preserve_release.py --commit <SHA_COMPLETO>
```

Las verificaciones incluyen reglas canónicas de detalle/fecha/horas, cero guardados en revisión, errores tardíos, CSRF y permisos, aislamiento por paciente/empresa, confirmación firmada del mismo día, conservación de FileList en WebKit/Chromium y bloqueo de duplicados. Las pruebas sintéticas de navegador y carga no sustituyen un iPhone físico.
