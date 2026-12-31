# Anexos documentales de la app: 200 MB por envío

Alcance: `hospital_mia`, `medical_spa`, `luque_aestetic` y `serviciosmedicos`. La interfaz conserva la selección múltiple y el mismo guardado, auditoría y permisos de los formularios existentes. Cirugía continúa en 500 MiB.

El máximo agregado del lote es **200 MiB (209.715.200 bytes)**, mostrado como 200 MB en la app. Es el total de todos los documentos seleccionados, no una ampliación de cada validador individual:

- Exámenes y documentos clínicos: hasta 50 MiB por archivo, según sus formularios originales.
- Consentimientos PDF firmados: hasta 15 MiB por archivo, según su formulario original.
- Incapacidades estructuradas, evolución, recetas generadas y otros formularios no cambian.

La ayuda conserva los límites individuales originales y añade el total del lote. Ejemplos válidos de frontera: cinco documentos de 40 MiB o veinte consentimientos PDF de 10 MiB. Si el total excede el límite por un byte, no se guarda ningún registro.

## Transporte móvil separado

Los formularios móviles documentales envían a aliases con `subir/app/?app=1`, debajo de `/<empresa>/dashboard/clinica/pacientes/<id>/`. El alias exige autenticación, una de las cuatro empresas, el marcador de app en la consulta y un tipo/categoría documental admitido; delega a la vista original, que vuelve a comprobar empresa, paciente y permisos.

No se duplican modelos, formularios ni guardados. Las rutas web originales siguen existiendo y conservan su configuración. El proxy sólo admite un envoltorio multipart de 201 MiB en los aliases documentales móviles autorizados; el MiB adicional es para campos y separadores. Django y JavaScript limitan los archivos a 200 MiB. El límite web original de 25 MiB y el bloque de cirugía de 501 MiB permanecen intactos.

El actualizador prepara una copia del release activo y adapta únicamente seis archivos móviles revisados. Las rutas y el módulo de anexos se actualizan mediante cambios acotados, para conservar código privado ajeno. Un conflicto detiene el proceso. Se versiona el recurso JavaScript, se conserva respaldo y se comprueba restauración del proceso y del proxy si falla la activación. No hay migraciones ni guardados clínicos reales durante el despliegue.

## Publicación

Usar el SHA completo del commit revisado, ya disponible en el repositorio del servidor:

```bash
.venv/bin/python deploy/deploy_mobile_annex_200mb_release.py --commit <SHA_COMPLETO> --dry-run
.venv/bin/python deploy/deploy_mobile_annex_200mb_release.py --commit <SHA_COMPLETO>
```

No ejecutar `git reset`, forzar ramas ni sustituir el árbol activo por el checkout web. El script copia la versión activa y verifica que todo el código fuera del plan permanezca igual. El ensayo `--dry-run` no activa una copia ni modifica Nginx.

## Verificación

Las pruebas cubren selección múltiple, 200 MiB exactos y exceso de un byte, límites por archivo, validadores originales, aliases, guardado/auditoría, permisos, paciente ajeno, rutas web sin cambios y cirugía todavía en 500 MiB. La prueba de guardado multipart usa 200 MiB de bytes reales en almacenamiento temporal aislado y compara las huellas de los cinco archivos guardados. Su directorio temporal se elimina al terminar.

Las pruebas de frontera y permisos usan exclusivamente cuentas y pacientes sintéticos. Las sondas del proxy sólo envían encabezados con `Expect: 100-continue`; no son cargas reales de archivos. La revisión visual de Chromium/WebKit no sustituye un iPhone físico.
