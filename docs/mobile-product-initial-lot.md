# Producto y primer lote en una sola pantalla de la app

Alcance: Hospital Mía, Medical Spa, Luque Aestetic y Servicios Médicos.
La versión PC, la edición de productos y las operaciones de facturación no
adoptan este flujo. Se conservan la cámara y la lectura UPC/EAN ya publicadas.

## Uso

En **Productos → Nuevo producto**, un usuario autorizado puede marcar
**Registrar producto con su primer lote**. Completa el producto y, allí mismo,
el número de lote, vencimiento (o vencimiento rápido), bodega y cantidad inicial.
Proveedor, observación y costo unitario aparecen según el formulario y la
configuración actuales. Se usa el número impreso en la mercancía: no se inventa
un lote de fabricación a partir del código de barras.

Al confirmar se registran el producto, su lote y las existencias mediante los
servicios originales. El mensaje de éxito confirma las tres cosas. Si falla la
validación o el movimiento, no queda un producto creado parcialmente en la base
de datos. La interfaz conserva los valores para corregir.

La opción está desmarcada inicialmente. No obliga a registrar stock para preparar
sólo el catálogo, ni cambia la distribución inicial anterior cuando no se usa.
Los servicios no admiten primer lote. Cambiar de modo conserva el borrador mientras
siga abierta la pantalla, pero no envía los campos del modo desactivado.

Sin JavaScript, los campos siguen visibles. Si se rellenan datos de lote sin
marcar la opción, el servidor pide marcarla o limpiar esos datos: no los descarta
silenciosamente guardando únicamente el producto.

## Guardas y reutilización

- `ProductoForm` original para el catálogo y perfil.
- `RegistrarLoteInventarioForm` original sin selector de producto: la identidad
  del producto nuevo la proporciona el servidor, nunca el navegador.
- `_crear_lote_con_movimiento_inicial` original para lote, bodega, existencias
  y ambos kardex. No se ejecuta además la distribución anterior.
- Se mantienen crear producto, inventario, sólo lectura y el permiso original
  de crear lotes para roles granulares. No se conceden derechos ni se cambian
  roles, cuentas o empresas.
- En Medical Spa se bloquea la empresa antes de construir y validar; se verifica
  la etapa vigente contra el campo original. Un corte posterior a abrir la
  pantalla obliga a recargar antes de registrar.
- Ambos formularios se validan antes de guardar producto o foto. La transacción
  protege las filas; no garantiza la reversión de archivos del almacenamiento.
- Continúan la confirmación y protección de doble toque existentes. No se promete
  idempotencia HTTP nueva para reintentos de productos sin SKU.

## Código activo y publicación

El checkout público contiene un helper de guardado. La versión privada activa
mantiene ese guardado dentro de `crear_producto`. El parche admite ambas
estructuras y conserva el resto del código activo; no sustituye el módulo de
vistas completo con la copia pública.

Se mantienen los cuatro recursos versionados anteriores. Sólo los dos recursos
nuevos usan un prefijo estático inmutable propio. No se necesitan migraciones,
`collectstatic` global, modificaciones de secretos ni pruebas sobre stock real.

## Verificación

Datos sintéticos, SQLite en memoria y transportes bloqueados. La copia del código
activo permite verificar las etapas de Medical Spa; las pruebas omitidas por
ausencia de ese modelo en el checkout público no certifican el corte real.

```powershell
node facturacion/test_mobile_product_initial_lot.js
node facturacion/test_mobile_product_form.js
node facturacion/test_mobile_product_scanner.js
& 'E:/dvsolutions/venv/Scripts/python.exe' -m django test facturacion.test_mobile_product_initial_lot facturacion.test_mobile_product_management facturacion.test_mobile_product_creation_improvements --settings=config.settings_native_api_test --noinput
```

WebKit y Chromium no sustituyen una prueba en teléfono físico. No se crean lotes
ni movimientos reales durante la validación.

Resultado local: 86 pruebas Django aprobadas, con dos casos de etapas omitidos
únicamente en el checkout sin ese modelo. Las 22 pruebas del flujo se ejecutaron
también sobre la copia del código activo: todas aprobadas, incluyendo esas
etapas. Se aprobaron 15 comprobaciones JS nuevas y 136 verificaciones visuales
en 24 combinaciones de empresa, motor y ancho. Los transportes del navegador
permanecieron limitados a lecturas locales.

La publicación se mantiene separada en `codex/mobile-product-initial-lot`.
El actualizador exige el commit revisado completo; `--dry-run` no publica
recursos ni reinicia. El despliegue real usa respaldo, verificación HTTPS
previa y restauración de la versión anterior ante un fallo de activación.
