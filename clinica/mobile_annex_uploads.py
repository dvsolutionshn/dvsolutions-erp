"""Bounded document batches on the existing four-clinic APP upload forms.

Each attachment is validated by a fresh, unchanged canonical form. Only the
request-local display widget and aggregate APP policy are extended here.
"""
from contextlib import nullcontext

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS
from django.db import transaction
from django.http import Http404
from django.utils.datastructures import MultiValueDict

from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
from .forms import DocumentoClinicoPacienteForm, ExamenPacienteForm, PlanConsentimientoPDFForm
from .mobile_annexes import es_anexos_app


MAX_FILES_BYTES = 200 * 1024 * 1024
_FORM_CLASSES = (DocumentoClinicoPacienteForm, ExamenPacienteForm, PlanConsentimientoPDFForm)


@login_required
def subir_anexo_app(request, empresa_slug, paciente_id, clase, categoria=None):
    """APP transport alias; all authorization and saves stay in original views.

    Require the APP query marker without reading a potentially large POST body
    before the original authentication, tenant and clinical permission checks.
    The separate paths let the proxy retain the original PC body limit.
    """
    if empresa_slug not in EMPRESAS_CLINICAS_CON_ROLES or request.GET.get("app") != "1":
        raise Http404("La carga móvil no está disponible.")
    if clase == "documento":
        if categoria not in DocumentoClinicoPacienteForm.LABELS_POR_CATEGORIA:
            raise Http404("La categoría de documento no está disponible.")
    elif clase not in {"examen", "consentimiento"} or categoria is not None:
        raise Http404("El tipo de anexo no está disponible.")
    from . import views
    if clase == "documento":
        return views.subir_documento_clinico_paciente(request, empresa_slug, paciente_id, categoria)
    view = views.subir_examen_paciente if clase == "examen" else views.subir_consentimiento_paciente
    return view(request, empresa_slug, paciente_id)


class _MultipleAnnexInput(forms.ClearableFileInput):
    allow_multiple_selected = True


def _configurar_widget(form, max_files):
    field = form.fields["archivo"]
    widget = _MultipleAnnexInput(attrs=dict(field.widget.attrs))
    widget.is_required = field.widget.is_required
    widget.attrs.update({"multiple": True, "data-mobile-annex-max-bytes": str(MAX_FILES_BYTES)})
    if max_files is not None:
        widget.attrs["data-mobile-annex-max-files"] = str(max_files)
    else:
        widget.attrs.pop("data-mobile-annex-max-files", None)
    field.widget = widget
    original_help = field.help_text or ("Máximo 15 MB por PDF firmado." if isinstance(form, PlanConsentimientoPDFForm) else "")
    field.help_text = (original_help + " Seleccione uno o varios archivos compatibles. Máximo 200 MB en total por envío.").strip()
    form.mobile_annex_upload_max_bytes = MAX_FILES_BYTES
    form.mobile_annex_upload_max_files = max_files
    form._mobile_annex_upload_batch = True


def preparar_lote(request, empresa_app, form_class, **form_kwargs):
    """Return the display form and canonical per-file forms, without saving.

Call only after the view's existing authorization and patient lookup. Outside
the three document forms in the four-clinic APP, construction stays unchanged.
The multiple widget is installed after canonical validation, so a FileField
never receives a list in place of its original single-file value.
"""
    def construir(files):
        return form_class(request.POST or None, files or None, **form_kwargs)

    if (form_class not in _FORM_CLASSES or empresa_app.slug not in EMPRESAS_CLINICAS_CON_ROLES
            or not es_anexos_app(request, empresa_app)):
        form = construir(request.FILES)
        return form, [form]

    max_files = getattr(settings, "DATA_UPLOAD_MAX_NUMBER_FILES", None)
    if not isinstance(max_files, int) or isinstance(max_files, bool) or max_files < 0:
        max_files = None
    key = "archivo"
    uploads = request.FILES.getlist(key)
    lote = [construir(MultiValueDict({key: [upload]})) for upload in uploads]
    form = lote[0] if lote else construir(request.FILES)
    if not lote:
        lote = [form]

    if request.method == "POST":
        # Evaluate every canonical form before any writes, even if an earlier
        # file is invalid. Numbered errors never silently drop an attachment.
        for index, candidate in enumerate(lote, 1):
            candidate.is_valid()
            if candidate is not form:
                for field_name, errors in candidate.errors.as_data().items():
                    target = None if field_name == NON_FIELD_ERRORS else field_name
                    for error in errors:
                        for message in error.messages:
                            form.add_error(target, forms.ValidationError(
                                "Archivo %(number)s: %(message)s",
                                params={"number": index, "message": message},
                            ))
        occurrences = [(name, upload) for name, values in request.FILES.lists() for upload in values]
        if any(name != key for name, _ in occurrences):
            form.add_error("archivo", "El envío contiene un campo de archivo no permitido; no se guardó ningún adjunto.")
        if max_files is not None and len(occurrences) > max_files:
            form.add_error("archivo", forms.ValidationError(
                "El envío supera el máximo de %(limit)s archivos permitido por el sistema.",
                params={"limit": max_files},
            ))
        total = 0
        for _, upload in occurrences:
            size = getattr(upload, "size", None)
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                form.add_error("archivo", "No se pudo comprobar el tamaño de uno de los archivos. Vuelva a seleccionarlo.")
                break
            total += size
        if total > MAX_FILES_BYTES:
            form.add_error("archivo", "Los archivos superan 200 MB en total por envío. Seleccione menos archivos o archivos más pequeños.")

    _configurar_widget(form, max_files)
    return form, lote


def guardar_lote(formularios, guardar):
    """Run the view's canonical save callback, atomically for APP batches only."""
    batch = bool(formularios and getattr(formularios[0], "_mobile_annex_upload_batch", False))
    if batch and not all(form.is_valid() for form in formularios):
        raise ValueError("No se puede guardar un lote de anexos inválido.")
    with transaction.atomic() if batch else nullcontext():
        return [guardar(form) for form in formularios]
