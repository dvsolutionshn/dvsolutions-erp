# Cliente clínico nativo — primera base visual

Proyecto Flutter separado para iOS y Android. No contiene una WebView ni abre
la PWA para sustituir pantallas. **No es todavía la aplicación clínica completa
ni una versión apta para uso con pacientes.**

## Estado real

- Implementado: entrada segura sin credenciales, navegación nativa de muestra,
  selector de las cuatro empresas, Inicio, directorio ficticio de pacientes y
  agenda diaria con selección de fecha local y detalle de ejemplo sólo lectura.
- Se conserva la paleta y el orden de accesos de la PWA como referencia. No se ha
  certificado paridad visual exacta: faltan pantallas, variantes, tipografía,
  logos y revisión comparativa con la doctora.
- Los demás módulos muestran su estado pendiente. No emiten facturas, generan
  enlaces, comparten documentos, guardan citas ni alteran existencias.
- Todos los datos son sintéticos y están en memoria. No hay inicio de sesión,
  peticiones al servidor, tokens, almacenamiento de pacientes ni telemetría.
- La PWA, la web, Django, Onix, permisos y producción no se modifican.

Empresas de referencia: `hospital_mia`, `medical_spa`, `luque_aestetic` y
`serviciosmedicos`. Su selector offline no equivale a una autorización. En la
conexión futura, el servidor deberá resolver pertenencia y permisos por acción.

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

El destino iOS requiere macOS y Xcode. No se ha compilado ni firmado un IPA en
este entorno Windows, ni probado esta base en un iPhone físico. Los identificadores
de paquete, iconos de launcher y firma son de desarrollo, no de publicación.
Android no configura una firma release; no distribuir un build de prueba como
si fuera la aplicación de producción. El launcher se identifica como preview.

## Contratos y alcance pendiente

- [Inventario de paridad](docs/parity_inventory.json): familias y subflujos
  identificados en el código de la PWA; todos siguen `pending_native`. Una
  familia agrupa recorridos, no representa una pantalla nativa terminada.
- [Propuesta de API](docs/api_contract.json): siete contratos iniciales propuestos,
  **ninguna ruta registrada o habilitada**. No llamar esas URLs como si existieran.
- [Validación de esta base](docs/validation_report.json): 34 pruebas locales y
  dos pruebas de renderizado aprobadas, con 32 capturas sintéticas generadas.
  No equivalen a pruebas en teléfonos ni a todas las pantallas terminadas.

`preview_navigation.dart` contiene únicamente una referencia offline del menú.
Una prueba compara sus 33 entradas con el inventario para detectar omisiones;
no se usa para resolver autorizaciones. La herramienta
`tool/capture_preview.dart` genera capturas con fuentes del SDK para revisión
local; necesita `FLUTTER_ROOT` y `CLINICA_QA_DIR` definidos. Sus PNG no se publican
ni se incluyen en el binario.

La primera conexión real necesita adaptadores Django sobre las funciones actuales,
sin duplicar reglas clínicas, fiscales o de inventario en Dart. Antes de habilitar
el acceso se debe revisar la política `device_access` del release productivo,
que no está publicada íntegramente en el commit fuente de este inventario. Una
API nueva no hereda automáticamente las restricciones de las páginas HTML.
No reutilizar el piloto ni el login de Onix como acceso clínico.

También quedan pendientes autenticación/revocación, almacenamiento seguro y
políticas de respaldo iOS/Android, manejo de archivos protegidos, concurrencia,
auditoría, recuperación sin repetir escrituras y pruebas por rol en ambas
plataformas. No habilitar login ni transportar datos clínicos antes de cubrirlos.

El orden de migración es acceso/empresa, pacientes y agenda; clínica y documentos
existentes; productos/inventario y operación; configuración autorizada. Se
conservan los límites actuales: no crear cuentas, editar roles globales, ampliar
contabilidad ni incorporar el borrado de nota clínica excluido por el usuario.

## Despliegue

Este bloque sólo añade `mobile/clinica_mobile`. **No requiere comandos en el
servidor, migraciones ni reinicios.** No reemplazar la PWA actual con esta vista
previa. Firma iOS, TestFlight y una eventual publicación son etapas posteriores;
no hay una app publicada en App Store ni se adquirió una membresía.
