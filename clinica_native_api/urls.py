from django.urls import path

from . import views


app_name = "clinica_native_api"
urlpatterns = [
    path("auth/login/", views.login, name="login"),
    path("auth/logout/", views.logout, name="logout"),
    path("bootstrap/", views.bootstrap, name="bootstrap"),
    path("patients/", views.patients, name="patients"),
    path("patients/<int:patient_id>/", views.patient, name="patient"),
    path("agenda/", views.agenda, name="agenda"),
    path("agenda/<int:appointment_id>/", views.appointment, name="appointment"),
]
