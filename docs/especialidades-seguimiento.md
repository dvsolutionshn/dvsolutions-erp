# Respuestas reutilizables y seguimiento de especialidades

Los cuestionarios de Capilar, Cirugía Plástica y Medicina Estética reutilizan las
respuestas de la misma empresa, paciente y especialidad. Enfermería conserva su
bitácora y su bloqueo de notas finalizadas.

## Uso

- Completar las preguntas en la primera atención que tenga respuestas.
- En atenciones posteriores se muestra «Ver respuestas guardadas» y, con permiso
  de edición, «Editar respuestas guardadas».
- Escribir cada atención en tres campos: «Historia de la enfermedad actual»,
  «Diagnóstico» y «Plan y tratamiento». Los textos anteriores no se copian como una nueva nota.
- Las atenciones se leen juntas con fecha, hora y autor en web y app. Los textos
  combinados históricos se conservan sin intentar dividirlos automáticamente.
- En Capilar, los tres cuadros quedan juntos después de la clasificación de alopecia,
  que continúa registrándose por evaluación.
- Evaluación Integral y Tricopigmentación conservan sus datos clínicos y técnicos
  e incorporan los mismos tres textos. Cámara y Postquirúrgicas muestran el
  seguimiento médico junto a sus controles, sin modificar programas ni sesiones.
- Terapias muestra los tres textos al profesional clínico; el personal con
  expediente limitado conserva su bitácora operativa y no accede a la historia privada.

## Plan compartido con enfermería

El cuadro «Plan y tratamiento» guarda en `HistoriaClinicaEspecialidad.plan_tratamiento`. El
apartado existente «Plan y tratamiento» consulta ese mismo contenido junto con
los planes manuales, sin crear registros duplicados. Su lectura sigue requiriendo
el permiso de planes y queda limitada a paciente y empresa actuales. La proyección
solo consulta el plan y su autoría; no carga historia privada, diagnóstico ni el JSON clínico.

El diagnóstico usa la columna existente `HistoriaClinicaEspecialidad.diagnostico`,
es opcional y se conserva por atención. No se copia al plan compartido. Las pantallas
antiguas que omitan ese campo al editar conservan el diagnóstico guardado; el nuevo
formulario permite borrarlo expresamente enviando su valor vacío.

Los nuevos planes separados se identifican internamente mediante
`_plan_compartido`. Los textos históricos que mezclaban historia y plan no se
publican automáticamente: el profesional debe revisar y actualizar el plan para
compartirlo. Cambiar únicamente antecedentes, fecha o historia no publica ese
texto anterior. Los borradores de autoguardado tampoco generan un plan visible.

## Conservación y seguridad

Se reutiliza `HistoriaClinicaEspecialidad.datos_especialidad`: cada atención nueva
conserva una instantánea de las respuestas vigentes. El marcador interno
`_respuestas_base` identifica la versión y su modificación. Las preguntas retiradas
permanecen en el JSON aunque ya no se ofrezcan entre las opciones actuales.

La base se elige por la fecha de captura de respuestas, no por la fecha editable
de atención. Las notas abreviadas o sin respuestas no sustituyen el cuestionario.
Una eliminación explícita de todas las selecciones conserva una versión vacía.

La edición requiere el permiso clínico existente y una versión firmada para ese
paciente, empresa y especialidad. Los envíos se serializan bloqueando al paciente.
Una ventana o un borrador desactualizado no puede sobrescribir las respuestas de
otra atención. Los borradores conservan también su versión original y respetan
los permisos actuales para recuperar respuestas anteriores. La auditoría de
historias clínicas existente registra las modificaciones y su usuario.

## Validación y publicación

Pruebas específicas: `clinica.test_especialidad_seguimiento` y
`clinica/tests_js/specialty_baseline.test.cjs`. Regresiones relacionadas: autoría,
visualización de autores, clasificación capilar y borradores clínicos.

Este cambio no agrega modelos ni migraciones. Al publicarlo deben viajar también
los nuevos includes y los estáticos `clinica/specialty_baseline.css` y
`clinica/specialty_baseline.js`, además de los archivos Python y plantillas
modificados.
