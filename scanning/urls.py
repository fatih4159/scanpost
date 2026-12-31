from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("scans/auswahl/", views.process_drafts, name="process_drafts"),
    path("", views.dashboard, name="dashboard"),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="scanning/login.html", redirect_authenticated_user=True),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("schnellscan/", views.quick_scan, name="quick_scan"),
    path("scans/", views.jobs_page, name="jobs"),
    path("scans/<int:pk>/", views.job_detail, name="job_detail"),
    path("scans/<int:pk>/status/", views.job_status, name="job_status"),
    path("scans/<int:pk>/datei/<int:index>/", views.job_file, name="job_file"),
    path("scans/<int:pk>/erneut/", views.job_resend, name="job_resend"),
    path("scans/<int:pk>/freigeben/", views.job_approve, name="job_approve"),
    path("scans/<int:pk>/verwerfen/", views.job_discard, name="job_discard"),
    path("scans/<int:pk>/weitere-seite/", views.job_append_scan, name="job_append_scan"),
    path("scans/<int:pk>/zusammenfuehren/", views.job_merge, name="job_merge"),
    path("regeln/", views.rules_list, name="rules"),
    path("regeln/neu/", views.rule_create, name="rule_create"),
    path("regeln/<int:pk>/", views.rule_edit, name="rule_edit"),
    path("regeln/<int:pk>/loeschen/", views.rule_delete, name="rule_delete"),
    path("regeln/<int:pk>/scannen/", views.rule_scan, name="rule_scan"),
    path("gmail/", views.mail_settings, name="mail_settings"),
    path("gmail/testmail/", views.mail_test_send, name="mail_test_send"),
    path("scanner/", views.scanner_page, name="scanner"),
    path("scanner/testscan/", views.scanner_test_scan, name="scanner_test_scan"),
    path("scanner/vorschau/", views.scanner_preview, name="scanner_preview"),
    path("healthz/", views.healthz, name="healthz"),
]
