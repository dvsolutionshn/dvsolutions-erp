from django.urls import path

from . import views


app_name = "clinica_native_api"
urlpatterns = [
    path("auth/login/", views.login, name="login"),
    path("auth/logout/", views.logout, name="logout"),
    path("bootstrap/", views.bootstrap, name="bootstrap"),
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
