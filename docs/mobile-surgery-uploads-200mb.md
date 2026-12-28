# Fotos y videos de cirugía: hasta 200 MB en la app

Alcance: Citas de la app de Hospital Mía, Medical Spa, Luque Aestetic y Servicios
Médicos. No cambia la agenda de PC, los permisos ni facturación.

## Comportamiento

En «Fotos o videos para la cirugía» se mantiene la selección múltiple. La app
muestra cantidad, peso total y nombres como texto, sin abrir o procesar el
contenido. Permite combinar fotos y videos hasta **200 MiB (209715200 bytes)**
entre todos los archivos del formulario; en la interfaz se presenta como MB.
No es un límite de 200 MB por archivo.

Si la selección supera el total o incluye un archivo incompatible, se detiene
el envío antes de los bloqueos originales del formulario. Quedan la selección
y el borrador en pantalla para corregir. También se anuncia el máximo de
archivos que Django ya tenga configurado; no se aumenta ni sustituye ese
límite. `None` conserva la ausencia de límite por cantidad.

El envío sigue siendo el POST multipart original. No se añaden compresión,
conversión de videos, AJAX, reintentos automáticos ni almacenamiento local de
medios. La indicación durante el envío es indeterminada, no un porcentaje
inventado. Los guardados, empresa de origen de las agendas compartidas y
vínculos clínicos se mantienen en sus funciones actuales.

El backend repite la comprobación con los tamaños declarados de todos los
archivos de `form.files`, conservando la limpieza múltiple original. Los tipos
admitidos usan exactamente los criterios del guardado original; un adjunto
incompatible ya no se omite silenciosamente. No se leen los archivos para
calcular el peso ni se elevan los umbrales de carga en memoria de Django.

## Nginx y aislamiento

La causa en producción era un límite de 25 MiB para toda la petición. El cambio
añade sólo estas rutas exactas:

```
/hospital_mia/dashboard/citas/app/
/medical_spa/dashboard/citas/app/
/luque_aestetic/dashboard/citas/app/
/serviciosmedicos/dashboard/citas/app/
```

El proxy permite 201 MiB allí: 200 MiB de archivos más hasta 1 MiB de envoltorio
multipart. La app y Django siguen limitando los archivos a 200 MiB. El límite
de 25 MiB de las rutas PC y de empresas ajenas permanece intacto. Se copian el
proxy y sus encabezados originales y se fija el buffering de la petición;
no se usa un límite ilimitado ni se modifica otro sitio de Nginx.

Referencias: [límite del cuerpo en Nginx](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size)
y [buffering de solicitudes](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_request_buffering).

## Pruebas y publicación

Las pruebas de frontera usan metadatos de archivos sintéticos, no buffers ni
subidas de 200 MiB. Cubren el valor exacto y un byte por encima, mezcla de
formatos, campos ajenos, formularios web sin el nuevo comportamiento,
conservación de selección, doble toque y validaciones originales. WebKit y
Chromium no sustituyen una prueba de selección/subida en un iPhone físico.

Resultado del bloque: 24 pruebas Django sobre la fuente privada, 30 pruebas JS
y 32 pruebas puras de actualización aprobadas. Hubo 112 comprobaciones de
navegador de tamaño/tipo y dos casos adicionales del contador configurado.
El bucle original de guardado recibió tres adjuntos sintéticos con los managers
simulados; no se crearon documentos reales.

La comparación adicional de 49 pruebas heredadas del checkout público produjo
los mismos 11 fallos y un error antes y después del parche: sus profesionales
sintéticos no coinciden con el limitador privado y el test de migraciones no
corresponde al esquema desechable creado sin migraciones. No se alteraron esas
restricciones ni se presenta esa batería como completamente aprobada.

El actualizador crea una copia de la versión privada activa y cambia cinco
archivos de ejecución, sin reemplazar módulos compartidos completos. El JS se
publica en un directorio inmutable nuevo por SHA; no se sustituyen recursos
anteriores. No hay migraciones ni `collectstatic` global.

Antes de activar se comprueban la fuente, configuración, proceso, rutas y
cambios concurrentes. Se respaldan archivos, sitio Nginx y versión anterior.
Ante un fallo se intentan por separado las restauraciones de proxy y app; se
informa si alguna necesita intervención. No se sobrescriben cambios de otro
operador.

Las sondas de producción envían únicamente encabezados `Expect: 100-continue`
con longitudes sintéticas y cierran la conexión sin mandar formulario ni
archivos. Verifican cuatro rutas móviles permitidas, cuatro límites superiores,
las cuatro rutas PC y una empresa fuera del alcance. No prueban un guardado
clínico real ni usan autenticación, pacientes o mensajes reales.
Después de la recarga gradual de Nginx se usa una ventana de reintentos de cinco
segundos para esas sondas, además de sus timeouts individuales de conexión y
lectura. Se exige una pasada completa correcta; no se reintentan formularios
ni se acepta un 413 persistente. No es un deadline global de toda la red.

```bash
python3 -m unittest deploy.test_mobile_surgery_uploads_release --quiet
python3 deploy/deploy_mobile_surgery_uploads_release.py --commit SHA_COMPLETO_REVISADO --dry-run
python3 deploy/deploy_mobile_surgery_uploads_release.py --commit SHA_COMPLETO_REVISADO
```

Publicar desde la rama `codex/mobile-surgery-uploads-200mb`. No sustituir el
actualizador acotado con `git pull main` sobre la versión activa.
