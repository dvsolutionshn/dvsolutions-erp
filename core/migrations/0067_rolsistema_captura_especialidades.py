from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0066_rolsistema_solo_tarjetas_pacientes")]

    operations = [
        migrations.AddField(
            model_name="rolsistema",
            name="puede_registrar_medicina_estetica_limitada",
            field=models.BooleanField(default=False, db_default=False),
        ),
        migrations.AddField(
            model_name="rolsistema",
            name="puede_registrar_capilar_limitado",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
