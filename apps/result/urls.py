from django.urls import path
from django.views.generic import RedirectView

from . import views as core_views
from .views_cards import (
    ResultCardsDashboardView,
    ResultCardTemplateListView,
    ResultCardTemplateCreateView,
    ResultCardTemplateUpdateView,
    ResultCardTemplateDeleteView,
    ToggleTemplateActiveView,
    ResultCardBatchListView,
    ResultCardBatchCreateView,
    ResultCardBatchUpdateView,
    ResultCardBatchDetailView,
    ResultCardBatchDeleteView,
    ResultCardBatchGenerateView,
    ResultCardDetailView,
    ResultCardTogglePrintedView,
    ResultCardBatchInfoStatusView,
    ResultCardPDFView,
    ResultCardBatchPDFView,
    ResultCardBatchDeleteForWindowView,
)

app_name = "result"

urlpatterns = [
    # =========================================================
    # Home / dashboard
    # =========================================================
    path("", core_views.ResultsHomeView.as_view(), name="home"),
    path("home/", core_views.ResultsHomeView.as_view(), name="results-home"),

    # =========================================================
    # Published results dashboards / reports
    # =========================================================
    path("results/", core_views.ResultsIndexView.as_view(), name="results-index"),
    path("combined/", core_views.CombinedResultsIndexView.as_view(), name="combined-index"),
    path(
        "class/<int:window_id>/<int:class_id>/",
        core_views.ClassResultsView.as_view(),
        name="class-results",
    ),
    path(
        "class/<int:window_id>/<int:class_id>/pdf/",
        core_views.ClassResultsPDFView.as_view(),
        name="class-results-pdf",
    ),
    path(
        "combine/class/<int:scheme_id>/<int:class_id>/",
        core_views.CombinedClassResultsView.as_view(),
        name="combine-class",
    ),
    path(
    "student/<int:window_id>/<int:student_id>/",
    core_views.StudentResultDetailView.as_view(),
    name="student-result-detail",
),

    # =========================================================
    # Bulk approvals
    # =========================================================
    path(
        "results/approve/window/<int:pk>/",
        core_views.ApproveWindowEntriesView.as_view(),
        name="results-approve-window",
    ),
    path(
        "results/approve/window/<int:window_id>/class/<int:class_id>/",
        core_views.ApproveClassEntriesView.as_view(),
        name="results-approve-class",
    ),

    # =========================================================
    # Moderation
    # =========================================================
    path(
        "moderation/queue/",
        core_views.ModerationQueueView.as_view(),
        name="moderation-queue",
    ),
    path(
        "moderation/rejected/",
        core_views.ModerationRejectedView.as_view(),
        name="moderation-rejected",
    ),
    path(
        "moderation/approve-selected/",
        core_views.ModerationApproveSelectedView.as_view(),
        name="moderation-approve-selected",
    ),
    path(
        "moderation/approve-window/",
        core_views.ModerationApproveWindowView.as_view(),
        name="moderation-approve-window",
    ),
    path(
        "moderation/<int:pk>/action/",
        core_views.ModerationActionView.as_view(),
        name="moderation-action",
    ),
    path(
        "moderation/",
        RedirectView.as_view(pattern_name="result:moderation-queue", permanent=False),
    ),

    # =========================================================
    # Exam windows
    # =========================================================
    path("windows/", core_views.ExamWindowListView.as_view(), name="window-list"),
    path("windows/create/", core_views.ExamWindowCreateView.as_view(), name="window-create"),
    path("windows/<int:pk>/", core_views.ExamWindowDetailView.as_view(), name="window-detail"),
    path("windows/<int:pk>/edit/", core_views.ExamWindowUpdateView.as_view(), name="window-edit"),
    path("windows/<int:pk>/status/", core_views.ExamWindowStatusView.as_view(), name="window-status"),
    path("windows/toggle/", core_views.ExamWindowToggleView.as_view(), name="window-toggle"),
    path("windows/<int:pk>/delete/", core_views.ExamWindowDeleteView.as_view(), name="window-delete"),

    # =========================================================
    # Cross-window scheme management
    # =========================================================
    path("combine/", core_views.CrossWindowSchemeListView.as_view(), name="combine-list"),
    path("combine/create/", core_views.CrossWindowSchemeCreateView.as_view(), name="combine-create"),
    path("combine/<int:pk>/edit/", core_views.CrossWindowSchemeUpdateView.as_view(), name="combine-edit"),
    path("combine/<int:pk>/delete/", core_views.CrossWindowSchemeDeleteView.as_view(), name="combine-delete"),

    # =========================================================
    # Weighting (within-window)
    # =========================================================
    path("weighting/", core_views.WeightingSchemeListView.as_view(), name="weighting-list"),
    path("weighting/create/", core_views.WeightingSchemeCreateView.as_view(), name="weighting-create"),
    path("weighting/<int:pk>/edit/", core_views.WeightingSchemeUpdateView.as_view(), name="weighting-edit"),
    path("weighting/<int:pk>/delete/", core_views.WeightingSchemeDeleteView.as_view(), name="weighting-delete"),

    # =========================================================
    # Teaching assignments
    # =========================================================
    path("assignments/", core_views.TeachingAssignmentListView.as_view(), name="assign-list"),
    path("assignments/create/", core_views.TeachingAssignmentCreateView.as_view(), name="assign-create"),
    path("assignments/bulk/", core_views.TeachingAssignmentBulkView.as_view(), name="assign-bulk"),
    path("assignments/<int:pk>/delete/", core_views.TeachingAssignmentDeleteView.as_view(), name="assign-delete"),

    # =========================================================
    # Mark entry
    # =========================================================
    path("entry/select/", core_views.MarkEntrySelectView.as_view(), name="entry-select"),
    path(
        "entry/grid/<int:window_id>/<int:class_id>/<int:subject_id>/",
        core_views.MarkEntryGridView.as_view(),
        name="entry-grid",
    ),

    # =========================================================
    # AJAX helpers
    # =========================================================
    path(
        "ajax/subjects-for-class/",
        core_views.SubjectsForClassView.as_view(),
        name="subjects-for-class",
    ),

    # =========================================================
    # Result cards dashboard
    # =========================================================
    path("cards/", ResultCardsDashboardView.as_view(), name="cards-dashboard"),

    # Templates
    path("cards/templates/", ResultCardTemplateListView.as_view(), name="card-template-list"),
    path("cards/templates/new/", ResultCardTemplateCreateView.as_view(), name="card-template-create"),
    path("cards/templates/<int:pk>/edit/", ResultCardTemplateUpdateView.as_view(), name="card-template-update"),
    path("cards/templates/<int:pk>/delete/", ResultCardTemplateDeleteView.as_view(), name="card-template-delete"),
    path("cards/templates/<int:pk>/toggle/", ToggleTemplateActiveView.as_view(), name="card-template-toggle-active"),

    # Batches
    path("cards/batches/", ResultCardBatchListView.as_view(), name="card-batch-list"),
    path("cards/batches/new/", ResultCardBatchCreateView.as_view(), name="card-batch-create"),
    path("cards/batches/<int:pk>/", ResultCardBatchDetailView.as_view(), name="card-batch-detail"),
    path("cards/batches/<int:pk>/edit/", ResultCardBatchUpdateView.as_view(), name="card-batch-update"),
    path("cards/batches/<int:pk>/delete/", ResultCardBatchDeleteView.as_view(), name="card-batch-delete"),
    path("cards/batches/<int:pk>/generate/", ResultCardBatchGenerateView.as_view(), name="card-batch-generate"),
    path("cards/batches/<int:pk>/infos/", ResultCardBatchInfoStatusView.as_view(), name="card-batch-form-status"),

    # Individual cards
    path("cards/<int:pk>/", ResultCardDetailView.as_view(), name="card-detail"),
    path("cards/<int:pk>/toggle-printed/", ResultCardTogglePrintedView.as_view(), name="card-toggle-printed"),
    path("cards/<int:pk>/pdf/", ResultCardPDFView.as_view(), name="card-pdf"),

    # Batch PDF / special delete
    path("cards/batches/<int:pk>/pdf/", ResultCardBatchPDFView.as_view(), name="card-batch-pdf"),
    path(
        "cards/batches/window/<int:window_id>/delete/",
        ResultCardBatchDeleteForWindowView.as_view(),
        name="card-batch-delete-for-window",
    ),
]