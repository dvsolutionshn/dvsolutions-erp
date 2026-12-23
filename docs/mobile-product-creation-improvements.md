# Productos: mejoras de presentación móvil para las cuatro clínicas

Alcance: Hospital Mía, Medical Spa, Luque Aestetic y Servicios Médicos,
exclusivamente en los formularios de producto con `app=1`. No se cambian
formularios compartidos, modelos, guardados, permisos, reglas fiscales ni PC.

## Qué cambia

- Al elegir Servicio se oculta Unidad de medida. Su valor obligatorio se
  conserva y se envía al formulario original; cambiar de tipo no borra datos.
  Un error de unidad deja el campo visible para poder corregirlo.
- Código de barras incorpora **Leer con cámara**. Sólo se solicita vídeo al
  tocar el botón. El decodificador local se carga entonces, no al abrir la
  ficha. La lectura no envía imágenes ni guarda productos; pide confirmación
  antes de reemplazar un código existente y conserva los ceros iniciales.
  Cuando las mismas barras admiten UPC-A de 12 dígitos o EAN-13 de 13 con cero
  inicial, se conserva la variante que ya tenga la ficha o se ofrecen ambas
  para elegir el número impreso; nunca se adivina una variante nueva.
- Cerrar, cambiar de página, ocultar la app, un error o el tiempo de espera
  liberan las pistas de cámara. La escritura manual siempre sigue disponible.
- Se explican las secciones opcionales y se diferencia el total por bodega
  del ingreso de mercancía por lote.
- Al editar, un usuario con el permiso actual de inventario puede consultar
  lotes activos de bodegas activas, incluyendo cantidades cero, ordenados por
  vencimiento con fechas ausentes al final. La ficha muestra hasta 20 filas.
  Los accesos a inventario e ingreso por lote usan las pantallas originales.

## Fechas, alertas y perfil farmacéutico

`fecha_referencia`, `fecha_alerta` y `nota_fecha` describen una revisión,
garantía u otro recordatorio general del artículo. El panel CRM consulta
la fecha de alerta con la anticipación configurada allí. No representan
el vencimiento de un lote ni programan mensajes automáticos.

El perfil farmacéutico es la ficha opcional de categoría, principio activo,
presentación, concentración, laboratorio, registro sanitario y condiciones
de receta, refrigeración o producto controlado. Su presencia sigue dependiendo
de la configuración original de cada empresa.

**Limitación preexistente aclarada:** `alerta_vencimiento_dias` se guarda en
el perfil, pero el indicador `LoteInventario.por_vencer` usa actualmente
60 días fijos. Esta mejora no cambia esa regla ni activa notificaciones.

## Existencias y lotes

Un producto nuevo no tiene lotes existentes hasta guardarse. Si el formulario
original permite existencias iniciales, sus campos registran el primer lote
y la distribución inicial. Para un producto existente, la consulta no es un
selector que reemplace cantidades: **Agregar existencia por lote** utiliza
el ingreso de inventario autorizado, con las opciones y validaciones de la
empresa. Al salir de una ficha con cambios se mantiene la confirmación de
trabajo sin guardar que ya existía.

Se respeta el formulario realmente activo, incluido el corte de inventario
de Medical Spa que puede impedir editar existencias desde la ficha comercial.
No se agrega un guardado paralelo, ni se crean lotes o movimientos al consultar.

## Verificación y límites

Pruebas reproducibles sobre datos sintéticos, sin transportes reales:

```powershell
node facturacion/test_mobile_product_form.js
node facturacion/test_mobile_product_scanner.js
& 'E:/dvsolutions/venv/Scripts/python.exe' -m django test facturacion.test_mobile_product_creation_improvements facturacion.test_mobile_product_management --settings=config.settings_native_api_test --noinput
```

El decodificador y sus licencias/procedencia están documentados en
`facturacion/static/facturacion/vendor/README-product-scanner.md`.
Resultado local: 64 pruebas Django (17 nuevas y 47 del formulario original),
8 comprobaciones del cambio de tipo y 45 del lector, incluida decodificación
real con los ocho formatos habilitados y confirmación UPC/EAN. La revisión sobre una copia del código activo,
con datos sintéticos en memoria, pasó 24 combinaciones de cuatro empresas,
dos motores (WebKit y Chromium) y tres anchos (320, 390 y 430 píxeles):
96 comprobaciones sin errores de página, peticiones externas ni formularios
enviados desde el navegador.
Las pruebas de navegador no equivalen a una cámara o iPhone físicos: quedan
pendientes el enfoque, la iluminación y el permiso de cámara del teléfono.
El despliegue autorizado debe copiar la versión activa, conservar los demás
archivos y publicar únicamente los recursos móviles del producto en una ruta
estática inmutable por commit. No se requieren migraciones, cambios de permisos
ni reemplazar el código de facturación o de la versión PC.

## Publicación acotada

Se publica en la rama `codex/mobile-product-creation-improvements`, sin mezclar
las ramas divergentes de facturación o de la app nativa con `main`.
El actualizador `deploy/deploy_mobile_product_creation_release.py --commit SHA`
requiere el commit revisado completo. `--dry-run` verifica el overlay y los
recursos sin copiarlos ni reiniciar. La ejecución real respalda la versión
activa y conserva sus modelos, formularios, vistas, medios, entorno y controles.
Los recursos nuevos se verifican por HTTPS antes de activar el servicio.
