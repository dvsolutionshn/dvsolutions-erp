from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import translation
from django.urls import resolve, Resolver404

from core.access import (
    gastos_adicionales_habilitados,
    interfaz_clinica_activa,
    permiso_contabilidad_accion,
    permiso_contabilidad_desde_ruta,
    permiso_clinica_desde_ruta,
    permiso_facturacion_accion,
    permiso_facturacion_desde_ruta,
    permiso_crm_desde_ruta,
    permiso_crm_accion,
    permiso_rrhh_desde_ruta,
    permiso_rrhh_accion,
    permiso_tecnicentro_desde_ruta,
    permiso_tecnicentro_accion,
)
from core.models import Empresa
from core.read_only_permissions import evaluar_ruta_solo_lectura, modulo_facturacion_desde_ruta
from core.clinical_permissions import (
    PERMISOS_ACCESO_HISTORIAL,
    historial_paciente_limitado,
    pacientes_solo_tarjetas,
    permiso_facturacion_clinico_granular,
    permisos_gastos_adicionales_desde_ruta,
    permiso_agenda_granular,
    permiso_clinica_granular,
    permiso_enlace_paciente_desde_ruta,
    rol_acciones_v3,
    rol_clinico_granular,
    rol_clinico_v2,
    rol_clinico_v3,
)
from core.audit_context import reset_audit_request, set_audit_request


def _usuario_puede_acceder_empresa(usuario, empresa):
    return bool(usuario.is_superuser or usuario.puede_acceder_empresa(empresa))


def _bloqueo_solo_lectura(request, empresa, modulo, suffix):
    estado = evaluar_ruta_solo_lectura(request, empresa, modulo, suffix)
    if estado is False:
        messages.error(request, "Tu rol tiene acceso de sólo lectura y no puede ejecutar esta acción.")
        return redirect("dashboard", slug=empresa.slug)
    return estado


class AuditoriaRequestMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = set_audit_request(request)
        try:
            return self.get_response(request)
        finally:
            reset_audit_request(token)


class EmpresaAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info or ""
        parts = [part for part in path.split("/") if part]

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "facturacion":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not empresa.tiene_modulo_activo("facturacion"):
                    messages.error(request, "El modulo de facturacion no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                solo_lectura = _bloqueo_solo_lectura(
                    request, empresa, modulo_facturacion_desde_ruta(suffix), suffix
                )
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    with translation.override("es-ni"):
                        request.LANGUAGE_CODE = "es-ni"
                        return self.get_response(request)

                # Only the inline app creators: their own guards require both
                # creating purchases and creating the selected catalogue item.
                # A legacy role need not gain purchase-reading rights to use
                # those existing write permissions. Unflagged web is unchanged.
                if suffix in {
                    "inventario/compras/proveedores/crear-rapido",
                    "inventario/compras/productos/crear-rapido",
                }:
                    from facturacion.mobile_purchases import es_alta_rapida_compra_app

                    if es_alta_rapida_compra_app(request, empresa):
                        with translation.override("es-ni"):
                            request.LANGUAGE_CODE = "es-ni"
                            return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    permiso = permiso_facturacion_desde_ruta(suffix)
                    rol_granular = rol_clinico_granular(request.user, empresa)
                    rol_v3 = rol_acciones_v3(request.user, empresa)
                    permiso_accion = (
                        permiso_facturacion_clinico_granular(suffix, request.method, v3=True)
                        if rol_v3
                        else
                        permiso_facturacion_clinico_granular(
                            suffix, request.method, v3=False
                        )
                        if rol_granular and rol_granular.usa_permisos_clinicos_v2
                        else permiso_facturacion_accion(suffix)
                    )
                    if rol_v3 and request.method not in {"GET", "HEAD", "OPTIONS"} and not permiso_accion:
                        permiso_accion = "__denegar__"
                    if permiso_accion == "puede_transferir_inventario" and not rol_v3 and not rol_granular:
                        permiso_accion = "puede_inventario"
                    if permiso and not permiso_accion and not request.user.tiene_permiso_erp(permiso, empresa):
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta seccion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if permiso_accion == "__denegar__" or (permiso_accion and not request.user.tiene_permiso_erp(permiso_accion, empresa)):
                        messages.error(request, "Tu rol no tiene permiso para ejecutar esta accion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_facturacion_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso operativo al modulo de facturacion.")
                        return redirect("dashboard", slug=empresa.slug)

                with translation.override("es-ni"):
                    request.LANGUAGE_CODE = "es-ni"
                    return self.get_response(request)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "contabilidad":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not empresa.tiene_modulo_activo("contabilidad"):
                    messages.error(request, "El modulo de contabilidad no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                solo_lectura = _bloqueo_solo_lectura(request, empresa, "contabilidad", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    with translation.override("es-ni"):
                        request.LANGUAGE_CODE = "es-ni"
                        return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    permiso = permiso_contabilidad_desde_ruta(suffix)
                    usa_v3 = bool(rol_acciones_v3(request.user, empresa))
                    permiso_accion = permiso_contabilidad_accion(suffix, request.method, v3=True) if usa_v3 else None
                    if usa_v3 and request.method not in {"GET", "HEAD", "OPTIONS"} and not permiso_accion:
                        permiso_accion = "__denegar__"
                    if permiso and not request.user.tiene_permiso_erp(permiso, empresa):
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta seccion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if permiso_accion == "__denegar__" or (permiso_accion and not request.user.tiene_permiso_erp(permiso_accion, empresa)):
                        messages.error(request, "Tu rol no tiene permiso para ejecutar esta accion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_contabilidad_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso operativo al modulo de contabilidad.")
                        return redirect("dashboard", slug=empresa.slug)

                # Español y formato numérico centroamericano: 1,234.56.
                with translation.override("es-ni"):
                    request.LANGUAGE_CODE = "es-ni"
                    return self.get_response(request)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "rrhh":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not empresa.tiene_modulo_activo("rrhh"):
                    messages.error(request, "El modulo de recursos humanos no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                solo_lectura = _bloqueo_solo_lectura(request, empresa, "rrhh", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    permiso = permiso_rrhh_desde_ruta(suffix)
                    usa_v3 = bool(rol_acciones_v3(request.user, empresa))
                    permiso_accion = permiso_rrhh_accion(suffix, request.method) if usa_v3 else None
                    if usa_v3 and request.method not in {"GET", "HEAD", "OPTIONS"} and not permiso_accion:
                        permiso_accion = "__denegar__"
                    if permiso and not request.user.tiene_permiso_erp(permiso, empresa):
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta seccion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if permiso_accion == "__denegar__" or (permiso_accion and not request.user.tiene_permiso_erp(permiso_accion, empresa)):
                        messages.error(request, "Tu rol no tiene permiso para ejecutar esta acción de Recursos Humanos.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_rrhh_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso operativo al modulo de recursos humanos.")
                        return redirect("dashboard", slug=empresa.slug)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "crm":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not empresa.tiene_modulo_activo("crm_marketing"):
                    messages.error(request, "El modulo CRM, Marketing y Agenda no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                solo_lectura = _bloqueo_solo_lectura(request, empresa, "crm", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    permiso = permiso_crm_desde_ruta(suffix)
                    usa_v3 = bool(rol_acciones_v3(request.user, empresa))
                    permiso_accion = permiso_crm_accion(suffix, request.method, request.POST) if usa_v3 else None
                    if usa_v3 and request.method not in {"GET", "HEAD", "OPTIONS"} and not permiso_accion:
                        permiso_accion = "__denegar__"
                    if permiso and not request.user.tiene_permiso_erp(permiso, empresa):
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta seccion.")
                        return redirect("dashboard", slug=empresa.slug)
                    if permiso_accion == "__denegar__" or (permiso_accion and not request.user.tiene_permiso_erp(permiso_accion, empresa)):
                        messages.error(request, "Tu rol no tiene permiso para ejecutar esta acción de CRM.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_crm_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso operativo al modulo CRM.")
                        return redirect("dashboard", slug=empresa.slug)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "citas":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                # Sólo el catálogo móvil para regresar a Usuarios. Las rutas
                # administrativas originales no exigen agenda ni licencia;
                # esta excepción no autoriza el inicio ni sus operaciones.
                if request.method == "GET" and "/".join(parts[3:]) in {"app/modules.json", "app/modulos"}:
                    from core.mobile_users import usuarios_disponibles_app

                    if usuarios_disponibles_app(request, empresa):
                        return self.get_response(request)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                rutas_auxiliares_app = {
                    "pacientes/buscar",
                    "clientes/buscar",
                    "pacientes/crear-rapido",
                }
                es_app_clinica_global = bool(
                    interfaz_clinica_activa(empresa)
                    and (
                        suffix == "app"
                        or suffix.startswith("app/")
                        or suffix in rutas_auxiliares_app
                    )
                )
                es_gestion_disponibilidad_medica = bool(
                    interfaz_clinica_activa(empresa)
                    and suffix.startswith("disponibilidad/")
                )

                if not empresa.tiene_modulo_activo("agenda_citas") and not es_app_clinica_global and not es_gestion_disponibilidad_medica:
                    messages.error(request, "El modulo de citas no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                solo_lectura = _bloqueo_solo_lectura(request, empresa, "agenda", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    rol_granular = rol_clinico_granular(request.user, empresa)
                    rol_v3 = rol_acciones_v3(request.user, empresa)
                    if rol_v3:
                        permiso = permiso_agenda_granular(
                            suffix, request.method, request.POST, v3=True,
                        )
                        if permiso == "__denegar__" or (
                            permiso and not request.user.tiene_permiso_erp(permiso, empresa)
                        ):
                            messages.error(request, "Tu rol no tiene permiso para ejecutar esta acción de agenda.")
                            return redirect("dashboard", slug=empresa.slug)
                        return self.get_response(request)
                    if rol_granular:
                        if rol_clinico_v2(request.user, empresa):
                            permiso = permiso_agenda_granular(
                                suffix, request.method, request.POST,
                                v3=bool(rol_clinico_v3(request.user, empresa)),
                            )
                        elif suffix.startswith("disponibilidad/"):
                            permiso = "puede_editar_citas"
                        else:
                            permiso = permiso_agenda_granular(
                                suffix, request.method, request.POST,
                                v3=bool(rol_clinico_v3(request.user, empresa)),
                            )
                        if permiso == "__denegar__" or (
                            permiso and not request.user.tiene_permiso_erp(permiso, empresa)
                        ):
                            messages.error(request, "Tu rol no tiene permiso para ejecutar esta acción de agenda.")
                            return redirect("dashboard", slug=empresa.slug)
                        return self.get_response(request)
                    # Sólo metadatos del catálogo móvil. Crear/editar proveedores
                    # ya tienen permisos de acción independientes; no conceden
                    # calendario, inicio clínico ni consultas financieras.
                    if request.method == "GET" and suffix in {"app/modules.json", "app/modulos"}:
                        from facturacion.mobile_suppliers import proveedores_disponibles_app

                        if any(proveedores_disponibles_app(request, empresa).values()):
                            return self.get_response(request)
                    tiene_permiso_app = bool(
                        (es_app_clinica_global or es_gestion_disponibilidad_medica)
                        and (
                            request.user.tiene_permiso_erp("puede_citas", empresa)
                            or request.user.tiene_alguna_permision_facturacion_empresa(empresa)
                            or request.user.tiene_alguna_permision_clinica_empresa(empresa)
                        )
                    )
                    if not tiene_permiso_app and not request.user.tiene_permiso_erp("puede_citas", empresa):
                        messages.error(request, "Tu rol no tiene permiso para entrar a citas.")
                        return redirect("dashboard", slug=empresa.slug)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "clinica":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)

                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia comercial de esta empresa esta suspendida o vencida. Contactate con el administrador de DV Solutions para revisar la activacion del servicio.")
                    return redirect("empresa_login", slug=empresa.slug)

                suffix = "/".join(parts[3:])
                if parts[3:4] in (["pacientes"], ["expediente"], ["tratamientos"], ["gastos-adicionales"]):
                    if pacientes_solo_tarjetas(request.user, empresa) and (
                        suffix not in {"pacientes", "pacientes/sugerencias"} or request.method not in {"GET", "HEAD"}
                    ):
                        permiso_enlace = permiso_enlace_paciente_desde_ruta(suffix, request.method)
                        if not permiso_enlace or not request.user.tiene_permiso_erp(permiso_enlace, empresa):
                            respuesta = render(request, "clinica/acceso_paciente_denegado.html", status=403)
                            respuesta["Cache-Control"] = "private, no-store"
                            return respuesta
                if parts[3:4] == ["gastos-adicionales"]:
                    if not gastos_adicionales_habilitados(empresa):
                        messages.error(request, "Gastos Adicionales no está habilitado para esta empresa.")
                        return redirect("dashboard", slug=empresa.slug)
                    solo_lectura = _bloqueo_solo_lectura(request, empresa, "clinica", suffix)
                    if solo_lectura is not None:
                        if solo_lectura is not True:
                            return solo_lectura
                        return self.get_response(request)
                    permisos = permisos_gastos_adicionales_desde_ruta(suffix, request.method)
                    if not permisos or not any(
                        request.user.tiene_permiso_erp(permiso, empresa) for permiso in permisos
                    ):
                        messages.error(request, "Tu usuario no tiene acceso a esta acción de Gastos Adicionales.")
                        return redirect("dashboard", slug=empresa.slug)
                    return self.get_response(request)

                if not empresa.tiene_modulo_activo("clinica_medica"):
                    messages.error(request, "El modulo clinico no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)

                # El endpoint valida el contexto firmado y los permisos actuales
                # del formulario. La resolución ocurre antes de la vista.
                try:
                    workflow_route = resolve(request.path_info).view_name
                except Resolver404:
                    workflow_route = None
                if workflow_route in {"clinica_workflow_draft", "clinica_workflow_success"}:
                    return self.get_response(request)

                solo_lectura = _bloqueo_solo_lectura(request, empresa, "clinica", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    return self.get_response(request)

                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    rol_granular = rol_clinico_granular(request.user, empresa)
                    if suffix == "enlaces-historia" and request.method in {"GET", "HEAD"}:
                        from clinica.preconsulta_control import puede_controlar_preconsultas

                        if puede_controlar_preconsultas(request.user, empresa):
                            return self.get_response(request)
                    permiso_enlace = permiso_enlace_paciente_desde_ruta(suffix, request.method) if rol_granular else None
                    if permiso_enlace and request.user.tiene_permiso_erp(permiso_enlace, empresa):
                        return self.get_response(request)
                    permiso = (
                        permiso_clinica_granular(
                            suffix, request.method,
                            v2=bool(rol_clinico_v2(request.user, empresa)),
                            v3=bool(rol_clinico_v3(request.user, empresa)),
                            historial_limitado=historial_paciente_limitado(request.user, empresa),
                        )
                        if rol_granular
                        else permiso_clinica_desde_ruta(suffix, request.method)
                    )
                    if permiso == "__denegar__":
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta sección clínica.")
                        return redirect("dashboard", slug=empresa.slug)
                    if (
                        rol_clinico_v2(request.user, empresa)
                        and permiso in {"puede_ver_historia_clinica", "puede_editar_historia_clinica"}
                        and any(request.user.tiene_permiso_erp(nombre, empresa) for nombre in PERMISOS_ACCESO_HISTORIAL)
                    ):
                        permiso = None
                    acceso_administracion_manuales = bool(
                        suffix.strip("/") == "configuracion"
                        and request.user.tiene_permiso_erp("puede_administrar_manuales_pdf", empresa)
                    )
                    permisos_accion = permiso if isinstance(permiso, (tuple, list)) else (permiso,)
                    if permiso and not any(request.user.tiene_permiso_erp(accion, empresa) for accion in permisos_accion) and not acceso_administracion_manuales:
                        messages.error(request, "Tu rol no tiene permiso para entrar a esta seccion clinica.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_clinica_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso operativo al modulo clinico.")
                        return redirect("dashboard", slug=empresa.slug)

        if len(parts) >= 3 and parts[1] == "dashboard" and parts[2] == "tecnicentro":
            empresa_slug = parts[0]
            empresa = Empresa.objects.filter(slug=empresa_slug, activa=True).first()
            if empresa and not request.user.is_authenticated:
                return redirect("tecnicentro_login", empresa_slug=empresa.slug)
            if empresa and request.user.is_authenticated:
                if not _usuario_puede_acceder_empresa(request.user, empresa):
                    messages.error(request, "Tu usuario no pertenece a esta empresa.")
                    return redirect("empresa_login", slug=empresa.slug)
                if not request.user.is_superuser and not empresa.licencia_operativa:
                    messages.error(request, "La licencia de esta empresa no esta operativa.")
                    return redirect("empresa_login", slug=empresa.slug)
                if not empresa.tiene_modulo_activo("tecnicentro"):
                    messages.error(request, "El modulo Tecnicentro no esta habilitado para esta empresa.")
                    return redirect("dashboard", slug=empresa.slug)
                suffix = "/".join(parts[3:])
                solo_lectura = _bloqueo_solo_lectura(request, empresa, "tecnicentro", suffix)
                if solo_lectura is not None:
                    if solo_lectura is not True:
                        return solo_lectura
                    return self.get_response(request)
                if not request.user.is_superuser and not request.user.es_administrador_empresa:
                    permiso = permiso_tecnicentro_desde_ruta(suffix)
                    usa_v3 = bool(rol_acciones_v3(request.user, empresa))
                    permiso_accion = permiso_tecnicentro_accion(suffix, request.method, request.POST) if usa_v3 else None
                    if usa_v3 and request.method not in {"GET", "HEAD", "OPTIONS"} and not permiso_accion:
                        permiso_accion = "__denegar__"
                    if permiso and not request.user.tiene_permiso_erp(permiso, empresa):
                        messages.error(request, "Tu rol no tiene permiso para esta operacion del taller.")
                        return redirect("dashboard", slug=empresa.slug)
                    if permiso_accion == "__denegar__" or (permiso_accion and not request.user.tiene_permiso_erp(permiso_accion, empresa)):
                        messages.error(request, "Tu rol no tiene permiso para ejecutar esta acción del taller.")
                        return redirect("dashboard", slug=empresa.slug)
                    if not suffix and not request.user.tiene_alguna_permision_tecnicentro_empresa(empresa):
                        messages.error(request, "Tu rol no tiene acceso al modulo Tecnicentro.")
                        return redirect("dashboard", slug=empresa.slug)

        return self.get_response(request)
