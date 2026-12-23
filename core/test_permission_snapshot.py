from contextlib import contextmanager, nullcontext
from contextvars import copy_context

from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.utils.functional import SimpleLazyObject

from core.audit_context import audit_scope, get_audit_context, reset_audit_request, set_audit_request
from core.middleware import AuditoriaRequestMiddleware
from core.models import Empresa, RolSistema, Usuario, UsuarioEmpresaPermiso


class PermissionSnapshotTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa_a = Empresa.objects.create(
            nombre="Hospital MIA snapshot", slug="hospital_mia", rtn="SNAPSHOT-A",
        )
        cls.empresa_b = Empresa.objects.create(
            nombre="Medical Spa snapshot", slug="medical_spa", rtn="SNAPSHOT-B",
        )
        cls.global_role = RolSistema.objects.create(
            nombre="Sin acceso global", codigo="snapshot-global", activo=True,
        )
        cls.nurse_role = RolSistema.objects.create(
            nombre="Enfermería snapshot", codigo="snapshot-nurse", activo=True,
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_crear_recordatorios_paciente=True,
        )
        cls.other_role = RolSistema.objects.create(
            nombre="Bodega snapshot", codigo="snapshot-warehouse", activo=True,
            es_rol_clinico=True, puede_inventario=True,
        )
        cls.user = Usuario.objects.create_user(
            username="snapshot-nurse", empresa=cls.empresa_a, rol_sistema=cls.global_role,
        )
        cls.other_user = Usuario.objects.create_user(
            username="snapshot-other", empresa=cls.empresa_a, rol_sistema=cls.global_role,
        )
        cls.assignment = UsuarioEmpresaPermiso.objects.create(
            usuario=cls.user, empresa=cls.empresa_a, rol_sistema=cls.nurse_role,
        )
        UsuarioEmpresaPermiso.objects.create(
            usuario=cls.user, empresa=cls.empresa_b, rol_sistema=cls.other_role,
        )
        UsuarioEmpresaPermiso.objects.create(
            usuario=cls.other_user, empresa=cls.empresa_a, rol_sistema=cls.other_role,
        )

    def request(self, method="GET", user=None):
        request = RequestFactory().generic(method, "/hospital_mia/dashboard/clinica/pacientes/")
        request.user = self.user if user is None else user
        return request

    @contextmanager
    def request_scope(self, request):
        token = set_audit_request(request)
        try:
            yield
        finally:
            reset_audit_request(token)

    def test_many_permission_checks_make_one_role_query_for_get_and_head(self):
        for method in ("GET", "HEAD"):
            with self.subTest(method=method), self.request_scope(self.request(method)), self.assertNumQueries(1):
                for _ in range(40):
                    self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                    self.assertTrue(self.user.tiene_permiso_erp("puede_crear_recordatorios_paciente", self.empresa_a))
                    self.assertFalse(self.user.tiene_permiso_erp("puede_ver_datos_generales_paciente", self.empresa_a))
                    self.assertTrue(self.user.tiene_alguna_permision_clinica_empresa(self.empresa_a))

    def test_companies_are_isolated_and_company_object_and_id_share_snapshot(self):
        with self.request_scope(self.request()), self.assertNumQueries(2):
            for _ in range(3):
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a.pk))
                self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_b))
                self.assertTrue(self.user.tiene_permiso_erp("puede_inventario", self.empresa_b.pk))

    def test_other_users_are_never_read_from_or_added_to_the_actor_snapshot(self):
        with self.request_scope(self.request()), self.assertNumQueries(3):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            for _ in range(2):
                self.assertFalse(self.other_user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_fresh_user_instance_with_the_same_pk_does_not_use_actor_snapshot(self):
        fresh_user = Usuario.objects.get(pk=self.user.pk)
        with self.request_scope(self.request()):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
            with self.assertNumQueries(2):
                for _ in range(2):
                    self.assertFalse(fresh_user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_lazy_authenticated_actor_uses_snapshot(self):
        request = self.request(user=SimpleLazyObject(lambda: self.user))
        with self.request_scope(request), self.assertNumQueries(1):
            for _ in range(3):
                self.assertTrue(request.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_replacing_actor_instance_in_one_request_discards_its_snapshot(self):
        request = self.request()
        with self.request_scope(request):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
            request.user = Usuario.objects.get(pk=self.user.pk)
            with self.assertNumQueries(1):
                for _ in range(2):
                    self.assertFalse(request.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_explicit_no_role_remains_deny_even_with_permissive_global_role(self):
        self.user.rol_sistema = self.nurse_role
        UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(rol_sistema=None)
        with self.request_scope(self.request()), self.assertNumQueries(1):
            for _ in range(3):
                self.assertIsNone(self.user.rol_para_empresa(self.empresa_a))
                self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_empty_personal_permissions_do_not_fall_back_to_shared_or_global_role(self):
        self.user.rol_sistema = self.nurse_role
        UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(permisos_personalizados={})
        with self.request_scope(self.request()), self.assertNumQueries(1):
            for _ in range(3):
                self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                self.assertFalse(self.user.tiene_permiso_erp("puede_crear_recordatorios_paciente", self.empresa_a))

    def test_personal_permissions_keep_only_the_assigned_flags(self):
        UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(
            permisos_personalizados={"puede_ver_pacientes": True},
        )
        with self.request_scope(self.request()), self.assertNumQueries(1):
            for _ in range(3):
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                self.assertFalse(self.user.tiene_permiso_erp("puede_crear_recordatorios_paciente", self.empresa_a))

    def test_inactive_or_missing_assignment_preserves_global_fallback(self):
        self.user.rol_sistema = self.nurse_role
        UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(activo=False)
        for delete_assignment in (False, True):
            if delete_assignment:
                UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).delete()
            with self.subTest(missing=delete_assignment), self.request_scope(self.request()), self.assertNumQueries(1):
                for _ in range(2):
                    self.assertEqual(self.user.rol_para_empresa(self.empresa_a), self.nurse_role)
                    self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_revoked_assignment_is_seen_on_next_get_even_with_reused_request_object(self):
        decisions = []

        def response(request):
            decisions.append(request.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            return HttpResponse()

        middleware = AuditoriaRequestMiddleware(response)
        request = self.request()
        with self.assertNumQueries(1):
            middleware(request)
        UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(activo=False)
        with self.assertNumQueries(1):
            middleware(request)
        self.assertEqual(decisions, [True, False])

    def test_deactivated_role_and_removed_permission_are_seen_by_next_get(self):
        for update in ({"activo": False}, {"puede_ver_pacientes": False}):
            RolSistema.objects.filter(pk=self.nurse_role.pk).update(activo=True, puede_ver_pacientes=True)
            with self.subTest(update=update):
                with self.request_scope(self.request()):
                    self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                RolSistema.objects.filter(pk=self.nurse_role.pk).update(**update)
                with self.request_scope(self.request()), self.assertNumQueries(1):
                    for _ in range(2):
                        self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_post_put_patch_delete_and_options_always_read_role_updates_fresh(self):
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=True)
            with self.subTest(method=method), self.request_scope(self.request(method)):
                with self.assertNumQueries(1):
                    self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
                with self.assertNumQueries(2):
                    for _ in range(2):
                        self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_post_reads_assignment_changes_without_invalidation(self):
        with self.request_scope(self.request("POST")):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            UsuarioEmpresaPermiso.objects.filter(pk=self.assignment.pk).update(rol_sistema=self.other_role)
            self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            self.assertTrue(self.user.tiene_permiso_erp("puede_inventario", self.empresa_a))

    def test_outside_http_and_audit_scope_without_request_are_always_fresh(self):
        for plain_audit_scope in (False, True):
            RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=True)
            with self.subTest(audit_scope=plain_audit_scope):
                # audit_scope is also used by jobs and management commands.
                with audit_scope(user=self.user) if plain_audit_scope else nullcontext():
                    with self.assertNumQueries(2):
                        for _ in range(2):
                            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                    RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
                    self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_middleware_exception_clears_context_and_does_not_leave_user_cached(self):
        copied_contexts = []

        def fail(request):
            self.assertTrue(request.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            copied_contexts.append(copy_context())
            raise RuntimeError("test interrupted response")

        with self.assertRaisesMessage(RuntimeError, "test interrupted response"):
            AuditoriaRequestMiddleware(fail)(self.request())
        self.assertIsNone(get_audit_context().get("request"))
        RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
        with self.assertNumQueries(2):
            for _ in range(2):
                self.assertFalse(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
        with self.assertNumQueries(1):
            self.assertFalse(copied_contexts[0].run(
                self.user.tiene_permiso_erp, "puede_ver_pacientes", self.empresa_a,
            ))

    def test_copied_context_cannot_reuse_snapshot_after_response_finished(self):
        with self.request_scope(self.request()):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            copied_context = copy_context()
        RolSistema.objects.filter(pk=self.nurse_role.pk).update(puede_ver_pacientes=False)
        with self.assertNumQueries(2):
            for _ in range(2):
                self.assertFalse(copied_context.run(
                    self.user.tiene_permiso_erp, "puede_ver_pacientes", self.empresa_a,
                ))

    def test_nested_audit_scope_reuses_active_request_snapshot(self):
        with self.request_scope(self.request()), self.assertNumQueries(1):
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            with audit_scope(user=self.user, reason="nested permission read"):
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
            self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))

    def test_read_only_override_remains_restrictive(self):
        RolSistema.objects.filter(pk=self.nurse_role.pk).update(solo_lectura_clinica=True)
        with self.request_scope(self.request()), self.assertNumQueries(1):
            for _ in range(3):
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_pacientes", self.empresa_a))
                self.assertFalse(self.user.tiene_permiso_erp("puede_crear_recordatorios_paciente", self.empresa_a))

    def test_administrator_shortcuts_still_make_no_role_queries(self):
        for attribute in ("is_superuser", "es_administrador_empresa"):
            setattr(self.user, attribute, True)
            with self.subTest(attribute=attribute), self.request_scope(self.request()), self.assertNumQueries(0):
                self.assertTrue(self.user.tiene_permiso_erp("puede_ver_datos_generales_paciente", self.empresa_a))
                self.assertTrue(self.user.tiene_alguna_permision_clinica_empresa(self.empresa_a))
            setattr(self.user, attribute, False)
