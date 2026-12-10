from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("crm", "0027_citacliente_virtual")]

    operations = [
        migrations.AddField(
            model_name="citacliente",
            name="tipo_paciente",
            field=models.CharField(
                "Tipo de paciente",
                max_length=11,
                choices=[("nuevo", "Paciente nuevo"), ("recurrente", "Paciente recurrente")],
                blank=True,
                default="",
                db_default="",
            ),
        ),
    ]
