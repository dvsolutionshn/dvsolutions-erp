from django.core.management.base import BaseCommand

from clinica.recordatorios_tratamiento import procesar_recordatorios_tratamiento


class Command(BaseCommand):
    help = "Procesa los recordatorios de tratamiento por WhatsApp de Hospital Mía."

    def handle(self, *args, **options):
        resultado = procesar_recordatorios_tratamiento()
        self.stdout.write(
            f"Enviados: {resultado['enviado']} · Errores: {resultado['error']} · "
            f"Sin confirmación: {resultado['incierto']} · Omitidos: {resultado['omitido']}"
        )
