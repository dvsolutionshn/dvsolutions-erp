# Detalle de factura e historial resumido

El servicio web ejecuta una release independiente del checkout Git. Este
actualizador copia la release activa y aplica exclusivamente el enlace web del
historial, su módulo de lectura, la plantilla y el CSS del detalle de factura.
Los parches de otros módulos permanecen en la copia.

Ejecutar como root después de actualizar `/var/www/dvsolutions-erp`:

```bash
python deploy/deploy_invoice_detail_release.py --ref HEAD
```

Para reproducir una publicación específica, reemplazar `HEAD` por el SHA del
commit aprobado. El actualizador verifica el contenido contra los hashes
revisados, comprueba Django y el origen de los archivos, publica únicamente el
CSS necesario y activa la copia mediante el mecanismo de despliegue existente.
La salida final debe indicar `DEPLOY_OK` o `ALREADY_ACTIVE`.

Los respaldos quedan en `/var/backups/dvsolutions-erp/factura-detalle-*`.
Una comprobación fallida posterior a la activación restaura la versión anterior.
Un código activo desconocido detiene la operación para conservar sus cambios.

No requiere migraciones propias. Si se ejecuta el bloque habitual de mantenimiento
con `migrate`, `collectstatic` y `check`, hacerlo **desde el WorkingDirectory activo**
después del actualizador, para conservar los estáticos de los otros módulos:

```bash
cd "$(systemctl show dvsolutions --property=WorkingDirectory --value)"
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
```

Las pruebas locales cubren el historial, permisos, separación por empresa y el
ensamblado del despliegue. No sustituyen la comprobación del servicio real que
realiza el actualizador en el servidor.
