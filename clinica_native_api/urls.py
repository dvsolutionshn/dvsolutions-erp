from django.urls import path

from . import views


app_name = "clinica_native_api"
urlpatterns = [
    path("auth/login/", views.login, name="login"),
    path("auth/logout/", views.logout, name="logout"),
    path("bootstrap/", views.bootstrap, name="bootstrap"),
    path("patients/<int:patient_id>/recipes/", views.patient_recipes, name="recipes"),
    path("patients/<int:patient_id>/recipes/form/", views.recipe_form, name="recipe_form"),
    path("patients/<int:patient_id>/recipes/options/", views.recipe_options, name="recipe_options"),
    path("patients/<int:patient_id>/recipes/templates/<int:template_id>/", views.recipe_template, name="recipe_template"),
    path("patients/<int:patient_id>/recipes/<int:recipe_id>/", views.recipe_detail, name="recipe_detail"),
    path("patients/<int:patient_id>/recipes/<int:recipe_id>/pdf/", views.recipe_pdf, name="recipe_pdf"),
    path("patients/<int:patient_id>/documents/", views.patient_documents, name="documents"),
    path("patients/<int:patient_id>/documents/catalog/", views.document_creation_catalog, name="document_creation_catalog"),
    path("patients/<int:patient_id>/documents/<slug:kind>/form/", views.document_form, name="document_form"),
    path("patients/<int:patient_id>/documents/<slug:kind>/", views.document_create, name="document_create"),
    path("patients/<int:patient_id>/documents/<slug:kind>/<int:document_id>/", views.document_detail, name="document_detail"),
    path("patients/<int:patient_id>/documents/<slug:kind>/<int:document_id>/file/", views.document_file, name="document_file"),
    path("manuals/", views.clinical_manuals, name="manuals"),
    path("manuals/<int:manual_id>/", views.clinical_manual, name="manual"),
    path("manuals/<int:manual_id>/file/", views.clinical_manual_file, name="manual_file"),
    path("patients/<int:patient_id>/record/", views.clinical_record, name="clinical_record"),
    path("patients/<int:patient_id>/record/general/", views.clinical_general, name="clinical_general"),
    path("patients/<int:patient_id>/notes/", views.clinical_notes, name="clinical_notes"),
    path("patients/<int:patient_id>/notes/specialty/<slug:note_type>/form/", views.clinical_note_form, name="clinical_note_create_form"),
    path("patients/<int:patient_id>/notes/specialty/<slug:note_type>/<int:note_id>/form/", views.clinical_note_form, name="clinical_note_edit_form"),
    path("patients/<int:patient_id>/notes/specialty/<slug:note_type>/", views.clinical_note_create, name="clinical_note_create"),
    path("patients/<int:patient_id>/notes/specialty/<slug:note_type>/<int:note_id>/", views.clinical_note_detail, name="clinical_note_detail"),
    path("patients/form/", views.patient_form, name="patient_create_form"),
    path("patients/<int:patient_id>/form/", views.patient_form, name="patient_edit_form"),
    path("patients/", views.patients, name="patients"),
    path("patients/<int:patient_id>/", views.patient, name="patient"),
    path("agenda/", views.agenda, name="agenda"),
    path("agenda/form/options/", views.appointment_options, name="appointment_options"),
    path("agenda/form/", views.appointment_form, name="appointment_create_form"),
    path("agenda/<int:appointment_id>/form/", views.appointment_form, name="appointment_edit_form"),
    path("agenda/<int:appointment_id>/", views.appointment, name="appointment"),
]
