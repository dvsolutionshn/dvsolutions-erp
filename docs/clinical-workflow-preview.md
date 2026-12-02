# Confirmación y borradores de formularios clínicos

Implementación para revisión local. No desplegar hasta obtener la confirmación del usuario después de revisarla en el navegador.

## Comportamiento

- El autoguardado conserva un borrador privado en el servidor, separado de las notas clínicas. No finaliza notas ni ejecuta acciones clínicas.
- Los borradores se separan por empresa, paciente, formulario, registro y autora. Al reabrir se recuperan el texto y las selecciones.
- El estado visible informa si hay cambios pendientes, guardado confirmado, pérdida de conexión o conflicto con otra ventana. Los archivos se adjuntan al guardar explícitamente.
- El guardado explícito reutiliza las vistas y formularios actuales. Sólo un guardado real confirmado genera la pantalla «Guardado exitoso», con el estado persistido y el botón OK.
- OK devuelve al destino autorizado y resalta el registro cuando ese destino permite consultarlo. Los fragmentos de URL no amplían los permisos de las pantallas móviles.
- Un reenvío de la misma solicitud no crea otra nota. Un autoguardado tardío no recrea el borrador consumido. Las notas de Enfermería y sesiones finalizadas conservan sus bloqueos.
- Los formularios públicos del paciente y sus borradores previos mantienen su comportamiento.

## Formularios incluidos

Especialidades (incluye Capilar, Medicina Estética, Cirugía Plástica, Enfermería y Terapias), evaluación integral, funciones orgánicas, examen físico, tricopigmentación, antecedentes adicionales, historia general interna, planes y tratamiento, cámara hiperbárica y terapias postquirúrgicas. Se cubren las presentaciones web y app existentes, incluidos controles desde Agenda de Hospital Mía.

## Iniciar una revisión aislada

Desde este checkout, usando el Python del entorno virtual del proyecto:

```powershell
& F:\dvsolutions\venv\Scripts\python.exe manage.py migrate --settings=config.settings_clinical_preview --noinput
& F:\dvsolutions\venv\Scripts\python.exe manage.py seed_clinical_workflow_preview --settings=config.settings_clinical_preview
& F:\dvsolutions\venv\Scripts\python.exe manage.py runserver 127.0.0.1:8796 --settings=config.settings_clinical_preview --noreload
```

Sólo iniciar un servidor en ese puerto. El comando de datos de demostración rechaza cualquier base distinta del SQLite local de vista previa. El correo es simulado y los datos son sintéticos. Las cookies tienen nombres propios y no alteran otras sesiones locales.

Acceso local: `doctora.demo@example.invalid`, contraseña de demostración `RevisionLocal8796!`. Las URLs de prueba se imprimen al preparar los datos.

## Revisión manual

1. Escribir texto y marcar varias opciones; esperar «Borrador guardado».
2. Recargar y comprobar el texto y las selecciones recuperados, sin una nueva nota clínica.
3. Guardar como Borrador, comprobar el aviso y pulsar OK para ver el registro resaltado.
4. Editar, finalizar y comprobar el estado mostrado en el aviso.
5. Abrir el mismo formulario en dos pestañas y comprobar que los conflictos requieren una elección explícita.
6. Repetir en la vista app y con notas de Enfermería finalizadas, que deben permanecer bloqueadas.

## Verificación automatizada

Las suites `clinica.test_clinical_workflow_backend` y `clinica.test_clinical_workflow_integration` verifican persistencia, recuperación, aislamiento, permisos actuales, CSRF, conflictos, versiones, guardados inválidos, reenvíos y recibos. Las pruebas JavaScript están en `clinica/tests_js/clinical_workflow.test.cjs`.

La migración 0040 añade las tablas de borradores y comprobantes; no modifica los datos de notas existentes. El borrador se excluye de la bitácora genérica para evitar copiar texto clínico en cada pulsación; las notas guardadas mantienen su auditoría original.
