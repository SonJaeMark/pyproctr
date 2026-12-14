from django.urls import path

from . import views

app_name = "student"

urlpatterns = [
    path("health/", views.health_check, name="health"),
    path("health", views.health_check),
    path("", views.login_page, name="login_page"),
    path("login/", views.login_page, name="login_page_alt"),
    path("landing/", views.landing_page, name="landing_page"),
    path("settings/", views.settings_page, name="settings"),
    path(
        "settings/change-password/",
        views.change_password_page,
        name="change_password",
    ),
    path("exams/<str:exam_id>/", views.exam_detail, name="exam_detail"),
    path("exams/<str:exam_id>/start/", views.start_exam, name="start_exam"),
    path("sessions/<str:attempt_id>/", views.exam_session, name="exam_session"),
    path("sessions/<str:attempt_id>/submit/", views.submit_exam, name="submit_exam"),
    path(
        "sessions/<str:attempt_id>/submitted/",
        views.exam_submitted,
        name="exam_submitted",
    ),
    path("logout/", views.logout_view, name="logout"),
    path("results/", views.results_page, name="results"),
    path("results/<str:attempt_id>/", views.result_detail, name="result_detail"),
]