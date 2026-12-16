# Publicar la lista de facturas

Después de actualizar el checkout `/var/www/dvsolutions-erp`, ejecutar como root
con el Python del entorno virtual:

```bash
python deploy/deploy_invoice_list_release.py --ref HEAD
```

Reemplazar `HEAD` por el SHA aprobado para reproducir una publicación concreta.
El actualizador prepara una copia de la release activa y modifica únicamente
`facturacion/templates/facturacion/facturas_premium.html` y
`facturacion/static/facturacion/facturas_lista.css`.

Conserva los parches existentes, enlaces compartidos, entorno y temporizador CRM.
Comprueba Django, el origen de la plantilla y CSS, el proceso activo y las rutas.
Los respaldos quedan en `/var/backups/dvsolutions-erp/facturas-lista-*`.
Una comprobación fallida posterior a la activación restaura la release anterior.
Si encuentra código activo desconocido, se detiene sin reemplazarlo.

El resultado debe mostrar `DEPLOY_OK` o `ALREADY_ACTIVE`. La lista no requiere
migraciones propias; el actualizador publica solo su CSS. Si además se ejecuta
el mantenimiento habitual con `migrate`, `collectstatic` y `check`, hacerlo desde
el `WorkingDirectory` activo después del actualizador, para conservar los
estáticos de los demás módulos.
