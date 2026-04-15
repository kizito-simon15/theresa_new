# headteacher/urls.py
from django.urls import path
from . import views as v
from . import results as r  # wrappers that reuse teacher views

# Make URL names resolvable as 'headteacher:<name>'
app_name = "headteacher"

urlpatterns = [
    # Dashboard
    path("", v.DashboardView.as_view(), name="headteacher_dashboard"),

    # Students
    path("students/", v.StudentListView.as_view(), name="headteacher_student_list"),
    path("students/add/", v.StudentCreateView.as_view(), name="headteacher_student_add"),
    path("students/<int:pk>/", v.StudentDetailView.as_view(), name="headteacher_student_detail"),
    path("students/<int:pk>/edit/", v.StudentUpdateView.as_view(), name="headteacher_student_edit"),
    path("students/<int:pk>/delete/", v.StudentDeleteView.as_view(), name="headteacher_student_delete"),
    path("students/assign-term/", v.AssignStudentsToTermView.as_view(), name="headteacher_assign_term"),
    path("students/<int:pk>/historical-terms/", v.HeadTeacherHistoricalTermAssignmentsView.as_view(),
         name="headteacher_historical_term_assignments"),

    # Staff
    path("staff/", v.StaffListView.as_view(), name="headteacher_staff_list"),
    path("staff/add/", v.StaffCreateView.as_view(), name="headteacher_staff_add"),
    path("staff/<int:pk>/", v.StaffDetailView.as_view(), name="headteacher_staff_detail"),
    path("staff/<int:pk>/edit/", v.StaffUpdateView.as_view(), name="headteacher_staff_edit"),
    path("staff/<int:pk>/delete/", v.StaffDeleteView.as_view(), name="headteacher_staff_delete"),

    # SMS
    path("sms/send/", v.SendSMSView.as_view(), name="headteacher_sms_send"),
    path("sms/history/", v.SMSHistoryView.as_view(), name="headteacher_sms_history"),
    path("sms/balance/", v.SMSBalanceView.as_view(), name="headteacher_sms_balance"),
    path("sms/bulk-delete/", v.SMSBulkDeleteView.as_view(), name="headteacher_sms_bulk_delete"),

    # Events (if event app is present)
    path("events/", v.EventListView.as_view(), name="headteacher_event_list"),
    path("events/add/", v.EventCreateView.as_view(), name="headteacher_event_add"),
    path("events/<int:pk>/", v.EventDetailView.as_view(), name="headteacher_event_detail"),
    path("events/<int:pk>/edit/", v.EventUpdateView.as_view(), name="headteacher_event_edit"),
    path("events/<int:pk>/delete/", v.EventDeleteView.as_view(), name="headteacher_event_delete"),

    # Assignments & Results (reusing teacher logic)
    path("assignments/", r.HTAssignmentsView.as_view(), name="headteacher_assignments"),
    path("results/windows/", r.HTWindowsView.as_view(), name="headteacher_results_windows"),
    path("results/windows/<int:pk>/", r.HTWindowDetailView.as_view(), name="headteacher_results_window_detail"),
    path("results/entry/select/", r.HTEntrySelectView.as_view(), name="headteacher_results_entry_select"),
    path("results/entry/grid/<int:window_id>/<int:class_id>/<int:subject_id>/",
         r.HTEntryGridView.as_view(), name="headteacher_results_entry_grid"),
    path("results/entry/subjects/", r.HTEntrySubjectsAPIView.as_view(),
         name="headteacher_results_entry_subjects_api"),
    path("results/rejected/", r.HTRejectedListView.as_view(), name="headteacher_results_rejected_list"),
    path("results/class/<int:window_id>/<int:class_id>/", r.HTClassResultsView.as_view(),
         name="headteacher_results_class"),
    path("results/combined/<int:scheme_id>/<int:class_id>/", r.HTCombinedClassResultsView.as_view(),
         name="headteacher_results_combined_class"),
    path("results/index/", r.HTResultsIndexView.as_view(), name="headteacher_results_index"),
    path("results/combined/index/", r.HTCombinedResultsIndexView.as_view(),
         name="headteacher_results_combined_index"),
]
