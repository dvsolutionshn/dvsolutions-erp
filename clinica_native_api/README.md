# API clínica nativa: acceso y consulta

Adaptador nuevo sobre Django y las funciones existentes de clínica/agenda. No
duplica modelos ni introduce reglas fiscales, cuentas o permisos. Las rutas web,
PWA y Onix conservan sus implementaciones. El registro de URL y la bandera son
aditivos; `CLINICA_NATIVE_API_ENABLED` permanece desactivada por defecto.

Contrato implementado: [api_v1_contract.json](../mobile/clinica_mobile/docs/api_v1_contract.json).
Incluye login/logout exclusivos del cliente nativo, bootstrap, pacientes y citas
de sólo lectura. Crear/editar pacientes o citas todavía no forma parte del bloque.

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
pruebas. `device_integration_cases` no se descubre automáticamente: sólo se ejecuta
en un checkout QA que incorpore los cuatro modelos de seguridad y los helpers
aprobados, con una base sintética. No ejecutar esa suite en la base productiva.

No hay migraciones nuevas de esta API. No es necesario ni correcto migrar la base
para suplir una política de seguridad ausente.

## Antes de activar una conexión real

Este commit no despliega el servicio. Deben revisarse el release realmente activo,
su configuración y un rollback, sin reemplazar cambios ajenos por un checkout de
GitHub. Verificar además HTTPS/proxy y rate limiting perimetral; `X-Forwarded-For`
arbitrario no se usa como identidad de acceso.

Las búsquedas `GET ...?q=` pueden incluir nombres de pacientes. Antes de activar,
la ubicación de esta API en Nginx/proxy/APM debe omitir o redactar argumentos,
cuerpos, credenciales y tokens. No usar el log combinado estándar con `$request`
completo para búsquedas clínicas. Si se desactiva el access log de esta ubicación,
conservar métricas agregadas de estado/latencia y la auditoría autorizada del ERP.
No reemplazar el upstream ni el bloque Nginx general copiando un ejemplo.

Publicar código no firma ni instala un IPA: el cliente necesita compilación iOS
en Mac/Xcode y pruebas físicas. No se han hecho compras ni publicación en tienda.
