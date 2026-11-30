from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("rrhh", "0005_editores_y_auditoria_planilla")]

    operations = [
        migrations.AddField(
            model_name="detalleplanilla",
            name="comision_manual",
            field=models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False),
        ),
    ]
