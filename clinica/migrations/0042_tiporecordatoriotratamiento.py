import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("clinica", "0041_paciente_documento_residente"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TipoRecordatorioTratamiento",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nombre", models.CharField(max_length=180)),
                ("clave_normalizada", models.CharField(editable=False, max_length=180)),
                ("meses", models.PositiveSmallIntegerField()),
                ("dias", models.PositiveSmallIntegerField(default=0)),
                ("activo", models.BooleanField(default=True)),
                ("fecha_creacion", models.DateTimeField(auto_now_add=True)),
                ("empresa", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="tipos_recordatorio_tratamiento", to="core.empresa",
                )),
                ("creado_por", models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name="tipos_recordatorio_tratamiento_creados", to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                "ordering": ["nombre", "pk"],
                "verbose_name": "Tipo de recordatorio de tratamiento",
                "verbose_name_plural": "Tipos de recordatorio de tratamiento",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("empresa", "clave_normalizada"), name="clinica_tipo_rec_nombre_unico",
                    ),
                    models.CheckConstraint(
                        condition=(models.Q(meses__gte=1, meses__lte=11, dias__in=(0, 15)) | models.Q(meses=12, dias=0)),
                        name="clinica_tipo_rec_plazo_valido",
                    ),
                ],
            },
        ),
    ]
