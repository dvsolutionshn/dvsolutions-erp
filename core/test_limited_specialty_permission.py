from types import SimpleNamespace

from django.test import SimpleTestCase

from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES, PERMISOS_ACCESO_HISTORIAL,
    PERMISOS_CLINICOS, PERMISOS_EDICION_HISTORIAS, PERMISOS_ERP,
    PERMISOS_CAPTURA_ESPECIALIDADES,
    TIPOS_CAPTURA_ESPECIALIDADES, permiso_clinica_granular,
    puede_abrir_expediente_limitado,
)
from core.models import RolSistema
from core.read_only_permissions import permiso_solo_lectura
from core.user_permissions import catalogo_permisos_empresa, rol_desde_permisos_personalizados


class LimitedSpecialtyPermissionTests(SimpleTestCase):
    def test_permission_is_opt_in_and_only_in_clinical_catalog(self):
        self.assertEqual(TIPOS_CAPTURA_ESPECIALIDADES, ("medicina_estetica", "capilar"))
        self.assertEqual(len(set(PERMISOS_CAPTURA_ESPECIALIDADES.values())), 2)
        self.assertFalse(hasattr(RolSistema(), "puede_registrar_seguimiento_especialidades"))
        for permission in PERMISOS_CAPTURA_ESPECIALIDADES.values():
            self.assertFalse(getattr(RolSistema(), permission))
            self.assertEqual(sum(name == permission for _, group in PERMISOS_CLINICOS for name, _ in group), 1)
            self.assertNotIn(permission, {name for _, group in PERMISOS_ERP for name, _ in group})
        for slug in EMPRESAS_CLINICAS_CON_ROLES:
            self.assertIs(catalogo_permisos_empresa(SimpleNamespace(slug=slug)), PERMISOS_CLINICOS)

    def test_personal_permissions_grant_capture_without_read_or_generic_write(self):
        for slug in EMPRESAS_CLINICAS_CON_ROLES:
            company = SimpleNamespace(slug=slug)
            for granted in PERMISOS_CAPTURA_ESPECIALIDADES.values():
                role = rol_desde_permisos_personalizados(company, {granted: True})
                for permission in PERMISOS_CAPTURA_ESPECIALIDADES.values():
                    self.assertEqual(getattr(role, permission), permission == granted)
                for permission in (*PERMISOS_ACCESO_HISTORIAL, "puede_ver_datos_generales_paciente"):
                    self.assertFalse(getattr(role, permission), permission)
                self.assertFalse(getattr(rol_desde_permisos_personalizados(company, {}), granted))
        for permission in PERMISOS_CAPTURA_ESPECIALIDADES.values():
            self.assertNotIn(permission, PERMISOS_ACCESO_HISTORIAL)
            self.assertNotIn(permission, PERMISOS_EDICION_HISTORIAS)

    def test_read_only_clinic_access_overrides_capture_flag(self):
        role = RolSistema(solo_lectura_clinica=True, **{p: True for p in PERMISOS_CAPTURA_ESPECIALIDADES.values()})
        for permission in PERMISOS_CAPTURA_ESPECIALIDADES.values():
            self.assertIs(permiso_solo_lectura(role, permission), False)

    def test_capture_route_maps_only_supported_type_and_three_methods(self):
        for tipo in TIPOS_CAPTURA_ESPECIALIDADES:
            suffix = f"pacientes/7/especialidades/{tipo}/captura/"
            for method in ("GET", "HEAD", "POST"):
                for granular in (False, True):
                    self.assertEqual(permiso_clinica_granular(
                        suffix, method, v2=granular, v3=granular, historial_limitado=True,
                    ), PERMISOS_CAPTURA_ESPECIALIDADES[tipo])
            for method in ("PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
                self.assertEqual(permiso_clinica_granular(suffix, method), "__denegar__")

    def test_capture_permission_does_not_match_other_types_actions_or_history(self):
        for action in (
            "especialidades/capilar", "especialidades/capilar/captura/extra",
            "especialidades/capilar/editar", "especialidades/cirugia/captura",
            "especialidades/cirugia_plastica/captura", "especialidades/tricopigmentacion/captura",
            "especialidades/evaluacion_integral/captura",
            "especialidades/enfermeria/captura", "especialidades/terapias/captura",
            "especialidades/camara_hiperbarica/captura",
        ):
            self.assertEqual(permiso_clinica_granular(f"pacientes/7/{action}/"), "__denegar__")
        for action in ("historias", "historias/consolidado", "preconsulta/1"):
            self.assertEqual(permiso_clinica_granular(
                f"pacientes/7/{action}/", historial_limitado=True,
            ), "__denegar__")
        self.assertNotIn(permiso_clinica_granular("pacientes/7/historias/nueva/capilar/", v2=True, v3=True), PERMISOS_CAPTURA_ESPECIALIDADES.values())

    def test_directory_access_requires_patients_and_capture_remains_company_scoped(self):
        company = SimpleNamespace(slug="hospital_mia")
        other = SimpleNamespace(slug="medical_spa")
        role = RolSistema(activo=True, usa_permisos_clinicos_granulares=True)
        enabled = set()
        user = SimpleNamespace(
            is_authenticated=True, is_superuser=False, es_administrador_empresa=False,
            rol_para_empresa=lambda empresa: role,
            tiene_permiso_erp=lambda permission, empresa: empresa is company and permission in enabled,
        )
        for permission in PERMISOS_CAPTURA_ESPECIALIDADES.values():
            enabled.clear()
            enabled.update({"puede_ver_pacientes", permission})
            self.assertTrue(puede_abrir_expediente_limitado(user, company))
            self.assertFalse(puede_abrir_expediente_limitado(user, other))
            enabled.remove("puede_ver_pacientes")
            self.assertFalse(puede_abrir_expediente_limitado(user, company))
