# Toque nativo de días de la app clínica

Alcance: Hospital Mía, Medical Spa, Luque Aestetic y Servicios Médicos.
Se conserva la selección directa de la fila de días mediante su enlace nativo:
no se añade un paso de confirmación ni hay que pulsar «Ver fecha» al tocar esa
fila. El selector de fecha y sus botones existentes no se modifican.

## Ajuste acotado

El controlador anterior añadía `is-dragging` al tocar cualquier día, incluso sin
desplazamiento, transformando el enlace antes de su clic. Ahora no cambia clases
en un toque normal, cancelación o desplazamiento menor al umbral. El estado de
arrastre sólo se activa una vez al superar el umbral horizontal existente.
Se conservan URL, filtros, gesto horizontal, permisos y comportamiento nativo
de ratón/teclado. No se modifican web, facturación, backend ni modelos.

Es una corrección de interferencia verificable entre toque y arrastre. No
demuestra por sí sola la causa del caso reportado en el iPhone físico. La
reproducción anterior con WebKit/Chrome, incluso con service worker real,
conservó correctamente la fecha; la prueba en ese teléfono sigue siendo necesaria.
No borrar datos del navegador, sesiones, formularios ni citas para aplicar esto.

## Actualizar en el servidor Linux

```bash
cd /var/www/dvsolutions-erp
git status --short
git pull --ff-only origin main
.venv/bin/python deploy/deploy_app_day_tap_release.py
```

Detenerse si hay cambios solapados o falla el avance rápido; no forzar Git.
El actualizador hace una copia de la release que ejecuta realmente systemd,
reemplaza sólo el fragmento de gestos revisado y conserva código activo no
publicado. Comprueba hashes, Django/render, PID/directorio, salud HTTP y rutas
anónimas de las cuatro empresas y de la web; conserva webhook y temporizador.
Usa bloqueo compartido, respaldo y restauración sólo de su propio override.
No ejecuta migraciones, collectstatic, envíos ni cambios de permisos.

Resultados: `DEPLOY_OK`, `ALREADY_ACTIVE` o `DEPLOY_STOPPED`. No forzar ante un
template activo desconocido. El resultado informa la ruta exacta del respaldo
en `/var/backups/dvsolutions-erp/`. No hace falta reiniciar Nginx.

Tras guardar cualquier trabajo abierto, cerrar y volver a abrir la app. Tocar
un día distinto y comprobar fecha, día activo y citas; repetir con otro día y
volver atrás. Verificar también Android y el gesto horizontal. Si persiste en
el iPhone, registrar si ocurre desde el icono instalado o una pestaña Safari,
la fecha solicitada/mostrada y la hora, sin compartir datos de pacientes.
