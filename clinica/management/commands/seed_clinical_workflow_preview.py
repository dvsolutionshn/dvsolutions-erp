"""Datos sintéticos exclusivamente para la base SQLite de revisión local."""

from datetime import date

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse

from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario, UsuarioEmpresaPermiso
from clinica.models import HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud


class Command(BaseCommand):
    help = "Prepara la revisión local de confirmaciones y borradores, sin datos reales."

    @transaction.atomic
    def handle(self, *args, **options):
        db = settings.DATABASES['default']
        if not getattr(settings, 'CLINICAL_WORKFLOW_PREVIEW', False) or db['ENGINE'] != 'django.db.backends.sqlite3' or str(db['NAME']).replace('\\', '/').rsplit('/', 1)[-1] != 'clinical_workflow_preview.sqlite3':
            raise CommandError('Este comando sólo puede usarse en la base de vista previa local.')
        role_values = {field.name: True for field in RolSistema._meta.fields if field.name.startswith('puede_')}
        role_values.update(nombre='Doctora de demostración local', es_rol_clinico=True,
                           usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                           usa_permisos_acciones_v3=True)
        role, _ = RolSistema.objects.update_or_create(codigo='demo-clinical-workflow', defaults=role_values)
        doctor, created = Usuario.objects.get_or_create(username='doctora.demo', defaults={
            'email': 'doctora.demo@example.invalid', 'first_name': 'Doctora', 'last_name': 'Demostración',
            'rol_sistema': role, 'is_active': True,
        })
        if created:
            doctor.set_password('RevisionLocal8796!')
            doctor.save(update_fields=['password'])
        companies = ['hospital_mia', 'medical_spa', 'luque_aestetic', 'serviciosmedicos']
        for index, slug in enumerate(companies, 1):
            empresa, _ = Empresa.objects.get_or_create(slug=slug, defaults={
                'nombre': f'DEMO LOCAL · {slug.replace("_", " ").title()}',
                'rtn': f'DEMOLOCAL{index:04}', 'tipo_solucion': 'clinica', 'activa': True, 'estado_licencia': 'activa',
            })
            doctor.empresas_acceso.add(empresa)
            if doctor.empresa_id is None:
                doctor.empresa = empresa
                doctor.save(update_fields=['empresa'])
            UsuarioEmpresaPermiso.objects.update_or_create(usuario=doctor, empresa=empresa, defaults={'rol_sistema': role, 'activo': True})
            for codigo in ['clinica_medica', 'agenda_citas']:
                modulo, _ = Modulo.objects.get_or_create(codigo=codigo, defaults={'nombre': codigo})
                EmpresaModulo.objects.get_or_create(empresa=empresa, modulo=modulo, defaults={'activo': True})
            profesional, _ = ProfesionalSalud.objects.get_or_create(empresa=empresa, usuario=doctor, defaults={'nombre': 'Doctora Demostración', 'especialidad': 'Demostración clínica'})
            paciente, _ = Paciente.objects.get_or_create(empresa=empresa, expediente_codigo='DEMO-F-001', defaults={
                'nombre': 'PACIENTE FEMENINA DE PRUEBA LOCAL', 'identidad': f'00000000000{index:02}',
                'sexo': 'femenino', 'fecha_nacimiento': date(1990, 1, 1),
            })
            HistoriaClinicaEspecialidad.objects.get_or_create(empresa=empresa, paciente=paciente, tipo='medicina_estetica', observaciones='Nota sintética de referencia para la revisión local.', defaults={
                'profesional': profesional, 'creado_por': doctor, 'actualizado_por': doctor, 'estado': 'borrador',
            })
            path = reverse('clinica_crear_historia_especialidad', args=[slug, paciente.pk, 'medicina_estetica'])
            self.stdout.write(f'{slug}: http://127.0.0.1:8796{path}')
        self.stdout.write(self.style.SUCCESS('Vista previa preparada. Usuario: doctora.demo'))
