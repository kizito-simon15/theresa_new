# apps/teachers/urls.py
from django.urls import path

from .views import (
    TeachersHomeView,
    TeacherDashboardView,
    MyAssignmentsView,
    TeacherWindowsView,
    TeacherWindowDetailView,
    TeacherMarkEntrySelectView,
    TeacherMarkEntryGridView,
    TeacherClassResultsView,
    TeacherCombinedClassResultsView,
    TeacherProfileView,
    EntrySubjectsAPIView,
    TeacherRejectedListView,
    TeachersResultsIndexView,
    TeacherCombinedResultsIndexView,
    TeacherSalaryApprovalListView,
    TeacherSalaryApprovalActionView,
    TeacherSalaryApprovalDetailView,
)

from .views_class_teacher import (
    ClassTeacherOverviewView,
    ClassTeacherStudentListView,
    ClassTeacherStudentInformationUpdateView,
    ClassTeacherTermDatesUpdateView,
    ClassTeacherFormStatusView,
    ClassTeacherReportPDFView,
)

app_name = "teachers"

urlpatterns = [
    path("", TeachersHomeView.as_view(), name="teacher_home"),
    path("home/", TeachersHomeView.as_view(), name="home"),
    path("dashboard/", TeacherDashboardView.as_view(), name="teacher_dashboard"),
    path("entry/rejected/", TeacherRejectedListView.as_view(), name="entry-rejected"),

    path("results/", TeachersResultsIndexView.as_view(), name="results_index"),
    path("combined/", TeacherCombinedResultsIndexView.as_view(), name="combined_index"),
    path("entry/subjects/", EntrySubjectsAPIView.as_view(), name="entry-subjects-api"),

    path("assignments/", MyAssignmentsView.as_view(), name="teacher_assignments"),
    path("windows/", TeacherWindowsView.as_view(), name="teacher_windows"),
    path("windows/<int:pk>/", TeacherWindowDetailView.as_view(), name="window-detail"),

    path(
        "results/class/<int:window_id>/<int:class_id>/",
        TeacherClassResultsView.as_view(),
        name="teacher_class_results",
    ),
    path(
        "windows/<int:window_id>/results/<int:class_id>/",
        TeacherClassResultsView.as_view(),
        name="window_class_results",
    ),
    path(
        "results/combined/<int:scheme_id>/<int:class_id>/",
        TeacherCombinedClassResultsView.as_view(),
        name="teacher_combined_class",
    ),

    path("entry/select/", TeacherMarkEntrySelectView.as_view(), name="entry-select"),
    path(
        "entry/grid/<int:window_id>/<int:class_id>/<int:subject_id>/",
        TeacherMarkEntryGridView.as_view(),
        name="entry-grid",
    ),
    path(
        "windows/<int:window_id>/enter/<int:class_id>/<int:subject_id>/",
        TeacherMarkEntryGridView.as_view(),
        name="window_entry_grid",
    ),

    path("profile/", TeacherProfileView.as_view(), name="teacher_profile"),

    # Class teacher
    path(
        "class-teacher/",
        ClassTeacherOverviewView.as_view(),
        name="class_teacher_overview",
    ),
    path(
        "class-teacher/dates/",
        ClassTeacherTermDatesUpdateView.as_view(),
        name="class_teacher_term_dates",
    ),
    path(
        "class-teacher/class/<int:class_id>/students/",
        ClassTeacherStudentListView.as_view(),
        name="class_teacher_students",
    ),
    path(
        "class-teacher/class/<int:class_id>/forms/",
        ClassTeacherFormStatusView.as_view(),
        name="class_teacher_form_status",
    ),
    path(
        "class-teacher/class/<int:class_id>/forms/pdf/",
        ClassTeacherReportPDFView.as_view(),
        name="class_teacher_report_pdf",
    ),
    path(
        "class-teacher/class/<int:class_id>/students/<int:student_id>/edit/",
        ClassTeacherStudentInformationUpdateView.as_view(),
        name="class_teacher_student_information_edit",
    ),

    path(
        "salary/approvals/",
        TeacherSalaryApprovalListView.as_view(),
        name="salary-approvals",
    ),
    path(
        "salary/approvals/",
        TeacherSalaryApprovalListView.as_view(),
        name="salary_approvals",
    ),
    path(
        "salary/approval/<int:pk>/",
        TeacherSalaryApprovalDetailView.as_view(),
        name="salary-approval-detail",
    ),
    path(
        "salary/approval/<int:pk>/",
        TeacherSalaryApprovalDetailView.as_view(),
        name="salary_approval_detail",
    ),
    path(
        "salary/approvals/<int:pk>/action/",
        TeacherSalaryApprovalActionView.as_view(),
        name="salary-approval-action",
    ),
    path(
        "salary/approvals/<int:pk>/action/",
        TeacherSalaryApprovalActionView.as_view(),
        name="salary_approval_action",
    ),
]
