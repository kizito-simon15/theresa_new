# secretary/urls.py
from __future__ import annotations
from django.urls import path
from .views import (
    SecretaryDashboardView,
    StudentListView, StudentDetailView,
    SecretarySendSMSView, SecretarySMSHistoryView, SecretarySMSBalanceView, SecretarySMSBulkDeleteView,
)

app_name = "secretary"

urlpatterns = [
    # keep this exact name to support role-based redirects if you wire them
    path("", SecretaryDashboardView.as_view(), name="secretary_dashboard"),
    path("dashboard/", SecretaryDashboardView.as_view(), name="dashboard"),

    # Students (read-only)
    path("students/",              StudentListView.as_view(),   name="secretary_student_list"),
    path("students/<int:pk>/",     StudentDetailView.as_view(), name="secretary_student_detail"),

    # SMS
    path("sms/send/",        SecretarySendSMSView.as_view(),     name="secretary_sms_send"),
    path("sms/history/",     SecretarySMSHistoryView.as_view(),  name="secretary_sms_history"),
    path("sms/balance/",     SecretarySMSBalanceView.as_view(),  name="secretary_sms_balance"),
    path("sms/bulk-delete/", SecretarySMSBulkDeleteView.as_view(), name="secretary_sms_bulk_delete"),
]
