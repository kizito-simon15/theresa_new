from django.urls import path
from .views import (
    IndexView,
    SiteConfigView,
    ManagementHomeView,
    CurrentSessionAndTermAndExamTypeView,

    # Sessions
    SessionListView, SessionCreateView, SessionUpdateView, SessionDeleteView,
    # Terms
    TermListView, TermCreateView, TermUpdateView, TermDeleteView,
    # Exams
    ExamListView, ExamCreateView, ExamUpdateView, ExamDeleteView,
    # Installments
    InstallListView, InstallCreateView, InstallUpdateView, InstallDeleteView,
    # Classes
    ClassListView, ClassCreateView, ClassUpdateView, ClassDeleteView,
    # Subjects
    SubjectListView, SubjectCreateView, SubjectUpdateView, SubjectDeleteView,

    # Signatures
    create_signature, signature_list, delete_signature,
)

urlpatterns = [
    # Home/Dashboard
    path("", IndexView.as_view(), name="index-home"),
    path("management/home/", ManagementHomeView.as_view(), name="management_home"),

    # Config + current context
    path("site-config/", SiteConfigView.as_view(), name="configs"),
    path("current-session/", CurrentSessionAndTermAndExamTypeView.as_view(), name="current-session"),

    # ───────── Sessions
    path("session/list/", SessionListView.as_view(), name="sessions"),
    path("session/create/", SessionCreateView.as_view(), name="session-create"),
    path("session/update/<int:pk>/", SessionUpdateView.as_view(), name="session-update"),
    path("session/delete/<int:pk>/", SessionDeleteView.as_view(), name="session-delete"),

    # ───────── Terms
    path("term/list/", TermListView.as_view(), name="terms"),
    path("term/create/", TermCreateView.as_view(), name="term-create"),
    path("term/update/<int:pk>/", TermUpdateView.as_view(), name="term-update"),
    path("term/delete/<int:pk>/", TermDeleteView.as_view(), name="term-delete"),

    # ───────── Exam Types
    path("exam/list/", ExamListView.as_view(), name="exams"),
    path("exam/create/", ExamCreateView.as_view(), name="exam-create"),
    path("exam/update/<int:pk>/", ExamUpdateView.as_view(), name="exam-update"),
    path("exam/delete/<int:pk>/", ExamDeleteView.as_view(), name="exam-delete"),

    # ───────── Installments
    path("install/list/", InstallListView.as_view(), name="installs"),
    path("install/create/", InstallCreateView.as_view(), name="install-create"),
    path("install/update/<int:pk>/", InstallUpdateView.as_view(), name="install-update"),
    path("install/delete/<int:pk>/", InstallDeleteView.as_view(), name="install-delete"),

    # ───────── Classes
    path("class/list/", ClassListView.as_view(), name="classes"),
    path("class/create/", ClassCreateView.as_view(), name="class-create"),
    path("class/update/<int:pk>/", ClassUpdateView.as_view(), name="class-update"),
    path("class/delete/<int:pk>/", ClassDeleteView.as_view(), name="class-delete"),

    # ───────── Subjects
    path("subject/list/", SubjectListView.as_view(), name="subjects"),
    path("subject/create/", SubjectCreateView.as_view(), name="subject-create"),
    path("subject/update/<int:pk>/", SubjectUpdateView.as_view(), name="subject-update"),
    path("subject/delete/<int:pk>/", SubjectDeleteView.as_view(), name="subject-delete"),

    # ───────── Signatures
    path("create-signature/", create_signature, name="create_signature"),
    path("signatures/", signature_list, name="signature_list"),
    path("signature/<int:pk>/delete/", delete_signature, name="delete_signature"),
]
