# Nombre configurado del profesional en la app

Alcance: agenda móvil de `hospital_mia`, `medical_spa`, `luque_aestetic` y
`serviciosmedicos`. No se cambia el formulario compartido de la web.

## Causa y corrección

El limitador de profesionales de la fuente privada reconoce los alias de Luis
con S y Z, pero presenta una etiqueta fija con S. El nombre registrado no se
modifica: el problema estaba en la presentación del selector.

La app adapta únicamente esa etiqueta conocida para usar literalmente el nombre
configurado del profesional seleccionado. Conserva tildes, formato, ID, orden,
queryset, validaciones y permisos. La empresa de origen del formulario es la
autoridad para las agendas compartidas entre las cuatro clínicas.

No se fusionan profesionales, no se cambia la prioridad de selección del
limitador, ni se reescriben nombres históricos o cuentas. Candy y las etiquetas
consolidadas de enfermería mantienen su presentación anterior. No se añaden
consultas a la base de datos. Un formulario web nuevo conserva su comportamiento
original porque la adaptación se llama sólo desde `agenda_mobile`.

## Verificación

- 18 casos puros de presentación y cuatro casos con el formulario privado real:
  22 aprobados, sin omisiones sobre la copia de la fuente activa.
- Ocho casos del selector real renderizado, WebKit y Chromium, para las cuatro
  empresas: 56 comprobaciones aprobadas, sin peticiones externas ni escrituras.
- 13 pruebas del actualizador; el caso de enlaces simbólicos debe ejecutarse
  también en Linux. No son pruebas de toda la agenda ni de un iPhone físico.

## Publicación acotada

Rama: `codex/mobile-professional-configured-name`. El actualizador exige el SHA
completo revisado. Copia la versión realmente activa y cambia sólo
`crm/views.py` y el nuevo `crm/mobile_professional_names.py`; conserva el resto
del código privado y comprueba el mantenimiento y los recursos previos.

No ejecuta migraciones, `collectstatic`, cambios de permisos, modificación de
perfiles ni operaciones sobre citas. Usa respaldo y restauración de la versión
anterior si falla la activación. No sustituirlo con un `git pull main` sobre la
versión activa.

```bash
python3 -m unittest deploy.test_mobile_professional_names_release --quiet
python3 deploy/deploy_mobile_professional_names_release.py --commit SHA_COMPLETO_REVISADO --dry-run
python3 deploy/deploy_mobile_professional_names_release.py --commit SHA_COMPLETO_REVISADO
```

Tras actualizar, guardar cualquier trabajo abierto y volver a abrir la pantalla
de citas para recibir el selector nuevo. No es necesario borrar sesiones,
reinstalar la app ni editar al profesional.
