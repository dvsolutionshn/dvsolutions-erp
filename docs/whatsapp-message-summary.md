# Resumen de mensajes de WhatsApp

En CRM y en Configuración CRM, la opción **Resumen de WhatsApp** consulta los
mensajes enviados y entregados según Meta para el número conectado a la empresa.
También está disponible desde Configuración CRM en la app.

- Hoy: desde las 00:00 en Honduras.
- Esta semana: desde el lunes a las 00:00 en Honduras.
- Este mes: desde el primer día a las 00:00 en Honduras, con una tabla diaria.

Se consultan intervalos completos de media hora. Meta puede actualizar sus
estadísticas con demora. El panel muestra la hora de consulta y el último
intervalo con actividad informado. Al abrir o actualizar la pantalla se reutiliza
la consulta durante cinco minutos; no hay actualización automática de la página.

Los conteos son de mensajes, no de pacientes, intentos ni archivos subidos. No
equivalen a mensajes cobrados ni a una factura. Los estados recibidos por webhook
y los registros parciales anteriores del ERP no se suman a los de Meta.

La vista requiere acceso a la empresa, módulo CRM activo y permiso CRM o de
configuración CRM, además de los accesos del administrador. Una conexión compartida
por varias empresas queda pendiente de revisión para evitar mezclar estadísticas.
Un error de Meta muestra que el resumen no está disponible; no se transforma en cero.

Este cambio no envía mensajes, modifica credenciales, reescribe historial ni
requiere migraciones o cambios en las automatizaciones existentes.

Referencia: [Meta Messaging Analytics](https://developers.facebook.com/documentation/business-messaging/whatsapp/analytics).
