from __future__ import annotations

from django.http import Http404
from django.shortcuts import redirect
from django.urls import path

from . import views
from . import views_master as mg
from . import views_parent_engagement as pe
from .student_views import (
    AcademicStudentListView,
    AcademicStudentDetailView,
    AcademicStudentCreateView,
    AcademicStudentUpdateView,
    AcademicStudentDeleteView,
    AcademicAssignStudentsToTermView,
    AcademicHistoricalTermAssignmentsView,
)


def _class_latest_published_redirect(request, class_id: int):
    """
    Redirect old '/academic/class/<class_id>/' links to the newest published
    window for that class.
    """
    from apps.result.models import ResultAggregate

    latest = (
        ResultAggregate.objects
        .filter(student__current_class_id=class_id)
        .order_by("-window_id", "-id")
        .first()
    )
    if not latest:
        raise Http404("No published results for this class.")

    return redirect(
        "academic:class-results",
        window_id=latest.window_id,
        class_id=class_id,
    )


app_name = "academic"

urlpatterns = [
    # =========================================================
    # Dashboard / home
    # =========================================================
    path("", views.AcademicHomeView.as_view(), name="dashboard"),
    path("home/", views.AcademicHomeView.as_view(), name="home"),

    # =========================================================
    # Parent engagement (forums, announcements, parent discussion)
    # =========================================================
    path(
        "parent-engagement/",
        pe.parent_engagement_dashboard,
        name="parent-engagement-dashboard",
    ),

    # Forums
    path(
        "parent-engagement/forums/",
        pe.forum_list,
        name="parent-engagement-forums",
    ),
    path(
        "parent-engagement/forums/create/",
        pe.forum_create,
        name="parent-engagement-forum-create",
    ),
    path(
        "parent-engagement/forums/<int:forum_id>/",
        pe.forum_detail,
        name="parent-engagement-forum-detail",
    ),
    path(
        "parent-engagement/forums/<int:forum_id>/edit/",
        pe.forum_update,
        name="parent-engagement-forum-update",
    ),

    # Topic moderation
    path(
        "parent-engagement/topics/<int:topic_id>/",
        pe.forum_topic_detail,
        name="parent-engagement-topic-detail",
    ),
    path(
        "parent-engagement/topics/<int:topic_id>/moderate/",
        pe.forum_topic_moderate,
        name="parent-engagement-topic-moderate",
    ),

    # Reply moderation
    path(
        "parent-engagement/replies/<int:reply_id>/moderate/",
        pe.forum_reply_moderate,
        name="parent-engagement-reply-moderate",
    ),

    # Announcements
    path(
        "parent-engagement/announcements/",
        pe.announcement_list,
        name="parent-engagement-announcements",
    ),
    path(
        "parent-engagement/announcements/create/",
        pe.announcement_create,
        name="parent-engagement-announcement-create",
    ),
    path(
        "parent-engagement/announcements/<int:announcement_id>/",
        pe.announcement_detail,
        name="parent-engagement-announcement-detail",
    ),
    path(
        "parent-engagement/announcements/<int:announcement_id>/sync-recipients/",
        pe.announcement_sync_recipients,
        name="parent-engagement-announcement-sync",
    ),

    # =========================================================
    # Class teacher assignments + reports
    # =========================================================
    path(
        "class-teacher/assignments/",
        views.AcademicClassTeacherAssignmentListView.as_view(),
        name="class-teacher-assign-list",
    ),
    path(
        "class-teacher/assignments/create/",
        views.AcademicClassTeacherAssignmentCreateView.as_view(),
        name="class-teacher-assign-create",
    ),
    path(
        "class-teacher/assignments/<int:pk>/edit/",
        views.AcademicClassTeacherAssignmentUpdateView.as_view(),
        name="class-teacher-assign-update",
    ),
    path(
        "class-teacher/assignments/<int:pk>/update/",
        views.AcademicClassTeacherAssignmentUpdateView.as_view(),
        name="class-teacher-assign-edit",
    ),
    path(
        "class-teacher/assignments/<int:pk>/delete/",
        views.AcademicClassTeacherAssignmentDeleteView.as_view(),
        name="class-teacher-assign-delete",
    ),

    path(
        "class-teacher/reports/",
        views.AcademicClassTeacherReportOverviewView.as_view(),
        name="class-teacher-report-overview",
    ),
    path(
        "class-teacher/reports/<int:class_id>/",
        views.AcademicClassTeacherReportClassView.as_view(),
        name="class-teacher-report-class",
    ),
    path(
        "class-teacher/reports/<int:class_id>/<int:student_id>/",
        views.AcademicClassTeacherReportDetailView.as_view(),
        name="class-teacher-report-detail",
    ),
    
    path(
    "parent-engagement/announcements/<int:announcement_id>/sync-recipients/",
    pe.announcement_sync_recipients,
    name="parent-engagement-announcement-sync-recipients",
),

    # =========================================================
    # Published results
    # =========================================================
    path("results/", views.AcademicResultsIndexView.as_view(), name="results-index"),
    path(
        "results/window/<int:window_id>/class/<int:class_id>/",
        views.AcademicClassResultsView.as_view(),
        name="class-results",
    ),
    path(
        "results/student/<int:window_id>/<int:student_id>/",
        views.AcademicStudentResultDetailView.as_view(),
        name="student-result-detail",
    ),
    path(
        "class/<int:class_id>/",
        _class_latest_published_redirect,
        name="class-results-legacy",
    ),

    # =========================================================
    # Combined results
    # =========================================================
    path("combined/", views.AcademicCombinedResultsIndexView.as_view(), name="combined-index"),
    path(
        "combined/<int:scheme_id>/class/<int:class_id>/",
        views.AcademicCombinedClassResultsView.as_view(),
        name="combined-class",
    ),

    # =========================================================
    # Approvals / moderation
    # =========================================================
    path(
        "approve/window/<int:pk>/",
        views.AcademicApproveWindowEntriesView.as_view(),
        name="approve-window",
    ),
    path(
        "results/approve/window/<int:pk>/",
        views.AcademicApproveWindowEntriesView.as_view(),
        name="results-approve-window",
    ),
    path(
        "approve/class/<int:window_id>/<int:class_id>/",
        views.AcademicApproveClassEntriesView.as_view(),
        name="approve-class",
    ),
    path(
        "results/approve/window/<int:window_id>/class/<int:class_id>/",
        views.AcademicApproveClassEntriesView.as_view(),
        name="results-approve-class",
    ),

    path(
        "moderation/",
        views.AcademicModerationQueueView.as_view(),
        name="moderation-queue",
    ),
    path(
        "moderation/action/<int:pk>/",
        views.AcademicModerationActionView.as_view(),
        name="moderation-action",
    ),
    path(
        "moderation/approve-window/",
        views.AcademicModerationApproveWindowView.as_view(),
        name="moderation-approve-window",
    ),
    path(
        "moderation/approve-selected/",
        views.AcademicModerationApproveSelectedView.as_view(),
        name="moderation-approve-selected",
    ),
    path(
        "moderation/rejected/",
        views.AcademicModerationRejectedView.as_view(),
        name="moderation-rejected",
    ),

    # =========================================================
    # Exam windows
    # =========================================================
    path("windows/", views.AcademicExamWindowListView.as_view(), name="window-list"),
    path("windows/create/", views.AcademicExamWindowCreateView.as_view(), name="window-create"),
    path("windows/<int:pk>/", views.AcademicExamWindowDetailView.as_view(), name="window-detail"),
    path("windows/<int:pk>/edit/", views.AcademicExamWindowUpdateView.as_view(), name="window-edit"),
    path("windows/<int:pk>/status/", views.AcademicExamWindowStatusView.as_view(), name="window-status"),
    path("windows/toggle/", views.AcademicExamWindowToggleView.as_view(), name="window-toggle"),
    path("windows/<int:pk>/clone/", views.AcademicExamWindowCloneView.as_view(), name="window-clone"),
    path("windows/<int:pk>/delete/", views.AcademicExamWindowDeleteView.as_view(), name="window-delete"),

    # =========================================================
    # Weighting
    # =========================================================
    path("weighting/", views.AcademicWeightingSchemeListView.as_view(), name="weighting-list"),
    path("weighting/create/", views.AcademicWeightingSchemeCreateView.as_view(), name="weighting-create"),
    path("weighting/<int:pk>/edit/", views.AcademicWeightingSchemeUpdateView.as_view(), name="weighting-edit"),
    path("weighting/<int:pk>/delete/", views.AcademicWeightingSchemeDeleteView.as_view(), name="weighting-delete"),

    # =========================================================
    # Teaching assignments
    # =========================================================
    path("assignments/", views.AcademicTeachingAssignmentListView.as_view(), name="assign-list"),
    path("assignments/create/", views.AcademicTeachingAssignmentCreateView.as_view(), name="assign-create"),
    path("assignments/bulk/", views.AcademicTeachingAssignmentBulkView.as_view(), name="assign-bulk"),
    path("assignments/<int:pk>/delete/", views.AcademicTeachingAssignmentDeleteView.as_view(), name="assign-delete"),

    # =========================================================
    # Entry
    # =========================================================
    path("entry/select/", views.AcademicMarkEntrySelectView.as_view(), name="entry-select"),
    path("entry/", views.AcademicMarkEntrySelectView.as_view(), name="entry-select-shortcut"),
    path(
        "entry/grid/<int:window_id>/<int:class_id>/<int:subject_id>/",
        views.AcademicMarkEntryGridView.as_view(),
        name="entry-grid",
    ),

    # =========================================================
    # Cross-window schemes
    # =========================================================
    path("combined/schemes/", views.AcademicCrossWindowSchemeListView.as_view(), name="combine-list"),
    path("combined/schemes/create/", views.AcademicCrossWindowSchemeCreateView.as_view(), name="combine-create"),
    path("combined/schemes/<int:pk>/edit/", views.AcademicCrossWindowSchemeUpdateView.as_view(), name="combine-edit"),
    path("combined/schemes/<int:pk>/delete/", views.AcademicCrossWindowSchemeDeleteView.as_view(), name="combine-delete"),

    # =========================================================
    # AJAX
    # =========================================================
    path(
        "ajax/subjects-for-class/",
        views.AcademicSubjectsForClassView.as_view(),
        name="subjects-for-class",
    ),

    # =========================================================
    # Management
    # =========================================================
    path("manage/", mg.ManagementHomeView.as_view(), name="manage-home"),
    path("manage/current/", mg.AcadCurrentContextView.as_view(), name="acad-current"),

    # Sessions
    path("manage/sessions/", mg.AcadSessionList.as_view(), name="acad-sessions"),
    path("manage/sessions/create/", mg.AcadSessionCreate.as_view(), name="acad-session-create"),
    path("manage/sessions/<int:pk>/edit/", mg.AcadSessionUpdate.as_view(), name="acad-session-update"),
    path("manage/sessions/<int:pk>/delete/", mg.AcadSessionDelete.as_view(), name="acad-session-delete"),

    # Terms
    path("manage/terms/", mg.AcadTermList.as_view(), name="acad-terms"),
    path("manage/terms/create/", mg.AcadTermCreate.as_view(), name="acad-term-create"),
    path("manage/terms/<int:pk>/edit/", mg.AcadTermUpdate.as_view(), name="acad-term-update"),
    path("manage/terms/<int:pk>/delete/", mg.AcadTermDelete.as_view(), name="acad-term-delete"),

    # Exams
    path("manage/exams/", mg.AcadExamList.as_view(), name="acad-exams"),
    path("manage/exams/create/", mg.AcadExamCreate.as_view(), name="acad-exam-create"),
    path("manage/exams/<int:pk>/edit/", mg.AcadExamUpdate.as_view(), name="acad-exam-update"),
    path("manage/exams/<int:pk>/delete/", mg.AcadExamDelete.as_view(), name="acad-exam-delete"),

    # Classes
    path("manage/classes/", mg.AcadClassList.as_view(), name="acad-classes"),
    path("manage/classes/create/", mg.AcadClassCreate.as_view(), name="acad-class-create"),
    path("manage/classes/<int:pk>/edit/", mg.AcadClassUpdate.as_view(), name="acad-class-update"),
    path("manage/classes/<int:pk>/delete/", mg.AcadClassDelete.as_view(), name="acad-class-delete"),

    # Subjects
    path("manage/subjects/", mg.AcadSubjectList.as_view(), name="acad-subjects"),
    path("manage/subjects/create/", mg.AcadSubjectCreate.as_view(), name="acad-subject-create"),
    path("manage/subjects/<int:pk>/edit/", mg.AcadSubjectUpdate.as_view(), name="acad-subject-update"),
    path("manage/subjects/<int:pk>/delete/", mg.AcadSubjectDelete.as_view(), name="acad-subject-delete"),

    # =========================================================
    # Students
    # =========================================================
    path("students/", AcademicStudentListView.as_view(), name="student-list"),
    path("students/create/", AcademicStudentCreateView.as_view(), name="student-create"),
    path("students/<int:pk>/", AcademicStudentDetailView.as_view(), name="student-detail"),
    path("students/<int:pk>/update/", AcademicStudentUpdateView.as_view(), name="student-update"),
    path("students/<int:pk>/delete/", AcademicStudentDeleteView.as_view(), name="student-delete"),
    path("students/assign-term/", AcademicAssignStudentsToTermView.as_view(), name="student-assign-term"),
    path(
        "students/<int:pk>/historical-terms/",
        AcademicHistoricalTermAssignmentsView.as_view(),
        name="student-historical-terms",
    ),
]

# Installments only if the optional classes exist
if hasattr(mg, "AcadInstallmentList"):
    urlpatterns += [
        path("manage/installments/", mg.AcadInstallmentList.as_view(), name="acad-installs"),
        path("manage/installments/create/", mg.AcadInstallmentCreate.as_view(), name="acad-install-create"),
        path("manage/installments/<int:pk>/edit/", mg.AcadInstallmentUpdate.as_view(), name="acad-install-update"),
        path("manage/installments/<int:pk>/delete/", mg.AcadInstallmentDelete.as_view(), name="acad-install-delete"),
    ]