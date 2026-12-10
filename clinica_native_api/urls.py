from django.urls import path

from . import views


app_name = "clinica_native_api"
urlpatterns = [
    path("auth/login/", views.login, name="login"),
    path("auth/logout/", views.logout, name="logout"),
    path("bootstrap/", views.bootstrap, name="bootstrap"),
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
