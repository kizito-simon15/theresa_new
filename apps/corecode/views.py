from __future__ import annotations

import base64
import calendar
import json
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Avg, Count, F, Sum, Value, DecimalField, Q
from django.db.models.functions import Coalesce, ExtractMonth
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import ListView, TemplateView, View
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from .forms import (
    AcademicSessionForm,
    AcademicTermForm,
    ExamTypeForm,
    InstallmentForm,
    CurrentSessionForm,
    SiteConfigForm,
    StudentClassForm,
    SubjectForm,
    SignatureForm,
)
from .models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    SiteConfig,
    StudentClass,
    Subject,
    Installment,
    Signature,
)

# ---------- helpers ----------
DECIMAL = DecimalField(max_digits=16, decimal_places=2)
DEC_ZERO = Value(Decimal("0"), output_field=DECIMAL)
DEC2 = Decimal("0.01")
MONTHS = [calendar.month_abbr[i] for i in range(1, 13)]
THIS_YEAR = timezone.localdate().year


def _r2(x) -> Decimal:
    return Decimal(x or 0).quantize(DEC2, ROUND_HALF_UP)


def get_site_value(key: str, default: str = "") -> str:
    return (
        SiteConfig.objects.filter(key=key)
        .values_list("value", flat=True)
        .first()
        or default
    )


# ────────────────────────────────────────────────────────
# MANAGEMENT HOME
# ────────────────────────────────────────────────────────
class ManagementHomeView(TemplateView):
    template_name = "corecode/management_home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        cur_session_obj = AcademicSession.objects.filter(current=True).only("id", "name").first()
        cur_term_obj = AcademicTerm.objects.filter(current=True).only("id", "name").first()
        cur_exam_obj = ExamType.objects.filter(current=True).only("id", "name").first()
        cur_install_obj = Installment.objects.filter(current=True).only("id", "name").first()

        current_session = cur_session_obj.name if cur_session_obj else None
        current_term = cur_term_obj.name if cur_term_obj else None
        current_exam = cur_exam_obj.name if cur_exam_obj else None
        current_install = cur_install_obj.name if cur_install_obj else None

        kpi = {
            "sessions": AcademicSession.objects.count(),
            "terms": AcademicTerm.objects.count(),
            "exams": ExamType.objects.count(),
            "installs": Installment.objects.count(),
            "subjects": Subject.objects.count(),
            "classes": StudentClass.objects.count(),
        }

        urls = {
            "set_current": reverse_lazy("current-session"),
            "sessions": reverse_lazy("sessions"),
            "terms": reverse_lazy("terms"),
            "exams": reverse_lazy("exams"),
            "installs": reverse_lazy("installs"),
            "subjects": reverse_lazy("subjects"),
            "classes": reverse_lazy("classes"),
        }

        current_badges = {
            "session": current_session or "—",
            "term": current_term or "—",
            "exam": current_exam or "—",
            "install": current_install or "—",
        }

        ctx.update(
            title="Management",
            current_session=current_session,
            current_term=current_term,
            current_exam=current_exam,
            current_install=current_install,
            kpi=kpi,
            urls=urls,
            current_badges=current_badges,
        )
        return ctx



import json
from typing import Any

from django.db.models import Avg, Count
from django.db.models.functions import ExtractMonth
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.generic import TemplateView


class IndexView(TemplateView):
    template_name = "index.html"

    MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

    @staticmethod
    def _safe_url(name: str, **kwargs) -> str:
        try:
            return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
        except NoReverseMatch:
            return ""

    @staticmethod
    def _has_field(model, field_name: str) -> bool:
        try:
            model._meta.get_field(field_name)
            return True
        except Exception:
            return False

    @classmethod
    def _first_existing_field(cls, model, names):
        if not model:
            return None
        for name in names:
            if cls._has_field(model, name):
                return name
        return None

    @staticmethod
    def _status_value(value) -> str:
        if hasattr(value, "value"):
            value = value.value
        return str(value or "").strip().lower()

    @classmethod
    def _monthly_count_qs(cls, qs, date_field: str, year: int) -> list[int]:
        base = [0] * 12
        if qs is None or not date_field:
            return base

        rows = (
            qs.filter(**{f"{date_field}__year": year})
            .annotate(m=ExtractMonth(date_field))
            .values("m")
            .annotate(c=Count("id"))
            .order_by("m")
        )
        for row in rows:
            month_no = row.get("m")
            if month_no:
                base[month_no - 1] = row.get("c", 0)
        return base

    def get_context_data(self, **kwargs: Any):
        ctx = super().get_context_data(**kwargs)
        year = timezone.localdate().year

        # --------------------------------------------------
        # Robust academic imports
        # --------------------------------------------------
        try:
            from apps.corecode.models import AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
        except Exception:
            AcademicSession = AcademicTerm = ExamType = StudentClass = Subject = None

        try:
            from apps.corecode.models import Installment
        except Exception:
            Installment = None

        try:
            from apps.students.models import Student, StudentTermAssignment
        except Exception:
            Student = StudentTermAssignment = None

        try:
            from apps.staffs.models import Staff
        except Exception:
            Staff = None

        try:
            from apps.result.models import ExamWindow, WindowStatus, MarkEntry, ResultAggregate
        except Exception:
            ExamWindow = WindowStatus = MarkEntry = ResultAggregate = None

        try:
            from apps.academic.models import AcademicParentForum, AcademicParentAnnouncement
        except Exception:
            AcademicParentForum = AcademicParentAnnouncement = None

        try:
            from parents.models import ParentForumTopic, ParentForumReply
        except Exception:
            ParentForumTopic = ParentForumReply = None

        # --------------------------------------------------
        # Current academic context
        # --------------------------------------------------
        current_session_obj = AcademicSession.objects.filter(current=True).first() if AcademicSession else None
        current_term_obj = AcademicTerm.objects.filter(current=True).first() if AcademicTerm else None
        current_exam_obj = ExamType.objects.filter(current=True).first() if ExamType else None
        current_install_obj = Installment.objects.filter(current=True).first() if Installment else None

        current_session = getattr(current_session_obj, "name", None) or (str(current_session_obj) if current_session_obj else None)
        current_term = getattr(current_term_obj, "name", None) or (str(current_term_obj) if current_term_obj else None)
        current_exam = getattr(current_exam_obj, "name", None) or (str(current_exam_obj) if current_exam_obj else None)
        current_installment = (
            getattr(current_install_obj, "name", None) or (str(current_install_obj) if current_install_obj else None)
            if Installment else None
        )

        total_sessions = AcademicSession.objects.count() if AcademicSession else 0
        total_terms = AcademicTerm.objects.count() if AcademicTerm else 0
        total_exams = ExamType.objects.count() if ExamType else 0
        total_classes = StudentClass.objects.count() if StudentClass else 0
        total_subjects = Subject.objects.count() if Subject else 0
        total_installments = Installment.objects.count() if Installment else 0

        # --------------------------------------------------
        # Students / staff
        # --------------------------------------------------
        students_qs = Student.objects.all() if Student else None
        if students_qs is not None and self._has_field(Student, "completed"):
            students_qs = students_qs.filter(completed=False)

        total_students = students_qs.count() if students_qs is not None else 0

        active_students = total_students
        if students_qs is not None and self._has_field(Student, "current_status"):
            active_students = students_qs.filter(current_status="active").count()

        assigned_students = 0
        if StudentTermAssignment and current_session_obj and current_term_obj and students_qs is not None:
            assigned_students = StudentTermAssignment.objects.filter(
                academic_session=current_session_obj,
                academic_term=current_term_obj,
                student__in=students_qs,
            ).values("student_id").distinct().count()

        assigned_pct = round((assigned_students / active_students) * 100, 1) if active_students else 0

        total_staff = Staff.objects.count() if Staff else 0

        gender_labels, gender_vals = [], []
        if students_qs is not None and self._has_field(Student, "gender"):
            gender_rows = students_qs.values("gender").annotate(c=Count("id")).order_by()
            gender_labels = [((row["gender"] or "N/A").title()) for row in gender_rows]
            gender_vals = [row["c"] for row in gender_rows]

        class_labels, class_vals = [], []
        if students_qs is not None and self._has_field(Student, "current_class"):
            class_rows = (
                students_qs.values("current_class__name")
                .annotate(c=Count("id"))
                .order_by("-c", "current_class__name")[:10]
            )
            class_labels = [(row["current_class__name"] or "Unassigned") for row in class_rows]
            class_vals = [row["c"] for row in class_rows]

        # --------------------------------------------------
        # Windows / results / moderation
        # --------------------------------------------------
        windows_qs = ExamWindow.objects.all() if ExamWindow else None
        if windows_qs is not None and current_session_obj and self._has_field(ExamWindow, "session"):
            windows_qs = windows_qs.filter(session=current_session_obj)

        open_windows = closed_windows = locked_windows = published_windows = 0
        latest_published = None
        latest_published_avg = None
        recent_windows = []

        if windows_qs is not None and WindowStatus:
            open_windows = windows_qs.filter(status=WindowStatus.OPEN).count()
            closed_windows = windows_qs.filter(status=WindowStatus.CLOSED).count()
            locked_windows = windows_qs.filter(status=WindowStatus.LOCKED).count()
            published_windows = windows_qs.filter(status=WindowStatus.PUBLISHED).count()

            latest_published = windows_qs.filter(status=WindowStatus.PUBLISHED).order_by("-id").first()

            if latest_published and ResultAggregate:
                avg_row = ResultAggregate.objects.filter(window=latest_published).aggregate(avg=Avg("overall_average"))
                latest_published_avg = avg_row.get("avg")

            recent_qs = windows_qs.select_related("session", "term", "exam_type").order_by("-id")[:6]
            for w in recent_qs:
                status_key = self._status_value(getattr(w, "status", ""))
                if status_key == self._status_value(WindowStatus.OPEN):
                    status_class = "b-ok"
                    status_label = "Open"
                elif status_key == self._status_value(WindowStatus.CLOSED):
                    status_class = "b-warn"
                    status_label = "Closed"
                elif status_key == self._status_value(WindowStatus.LOCKED):
                    status_class = "b-bad"
                    status_label = "Locked"
                elif status_key == self._status_value(WindowStatus.PUBLISHED):
                    status_class = "b-info"
                    status_label = "Published"
                else:
                    status_class = "b-violet"
                    status_label = str(getattr(w, "status", "Draft")).title()

                recent_windows.append(
                    {
                        "name": getattr(w, "name", None) or str(w),
                        "exam_type": getattr(getattr(w, "exam_type", None), "name", None) or str(getattr(w, "exam_type", "—")),
                        "session": getattr(getattr(w, "session", None), "name", None) or str(getattr(w, "session", "—")),
                        "term": getattr(getattr(w, "term", None), "name", None) or str(getattr(w, "term", "—")),
                        "status": status_label,
                        "status_class": status_class,
                        "detail_url": self._safe_url("academic:window-detail", pk=w.pk),
                    }
                )

        entries_qs = MarkEntry.objects.all() if MarkEntry else None
        if entries_qs is not None and current_session_obj:
            try:
                entries_qs = entries_qs.filter(window__session=current_session_obj)
            except Exception:
                pass

        draft_entries = submitted_entries = approved_entries = rejected_entries = 0
        if entries_qs is not None:
            status_rows = entries_qs.values("status").annotate(c=Count("id"))
            status_map = {str(row["status"]).lower(): row["c"] for row in status_rows}

            draft_entries = status_map.get("draft", 0)
            submitted_entries = status_map.get("submitted", 0)
            approved_entries = status_map.get("approved", 0)
            rejected_entries = status_map.get("rejected", 0)

        # --------------------------------------------------
        # Parent engagement
        # --------------------------------------------------
        total_forums = AcademicParentForum.objects.count() if AcademicParentForum else 0
        total_announcements = AcademicParentAnnouncement.objects.count() if AcademicParentAnnouncement else 0

        total_topics = 0
        if ParentForumTopic:
            topic_qs = ParentForumTopic.objects.all()
            try:
                topic_qs = topic_qs.filter(is_deleted=False, forum__academic_forum__isnull=False)
            except Exception:
                pass
            total_topics = topic_qs.count()

        total_replies = 0
        if ParentForumReply:
            reply_qs = ParentForumReply.objects.all()
            try:
                reply_qs = reply_qs.filter(is_deleted=False, topic__forum__academic_forum__isnull=False)
            except Exception:
                pass
            total_replies = reply_qs.count()

        # --------------------------------------------------
        # Monthly chart series
        # --------------------------------------------------
        windows_created_field = self._first_existing_field(ExamWindow, ["created_at", "open_from", "updated_at"])
        entry_date_field = self._first_existing_field(MarkEntry, ["created_at", "updated_at", "date"])
        publish_date_field = self._first_existing_field(ExamWindow, ["updated_at", "created_at", "open_from"])

        windows_created_m = self._monthly_count_qs(windows_qs, windows_created_field, year) if windows_qs is not None else [0] * 12

        submitted_qs = None
        if entries_qs is not None:
            try:
                submitted_qs = entries_qs.filter(status="submitted")
            except Exception:
                submitted_qs = entries_qs.none()
        entries_submitted_m = self._monthly_count_qs(submitted_qs, entry_date_field, year) if submitted_qs is not None else [0] * 12

        published_qs = None
        if windows_qs is not None and WindowStatus:
            published_qs = windows_qs.filter(status=WindowStatus.PUBLISHED)
        results_published_m = self._monthly_count_qs(published_qs, publish_date_field, year) if published_qs is not None else [0] * 12

        # --------------------------------------------------
        # URLs
        # --------------------------------------------------
        urls = {
            "students": self._safe_url("academic:student-list"),
            "student_assign_term": self._safe_url("academic:student-assign-term"),
            "windows": self._safe_url("academic:window-list"),
            "entry": self._safe_url("academic:entry-select"),
            "moderation": self._safe_url("academic:moderation-queue"),
            "results": self._safe_url("academic:results-index"),
            "combined": self._safe_url("academic:combined-index"),
            "combine_schemes": self._safe_url("academic:combine-list"),
            "assignments": self._safe_url("academic:assign-list"),
            "class_teacher_reports": self._safe_url("academic:class-teacher-report-overview"),
            "parent_engagement": self._safe_url("academic:parent-engagement-dashboard"),
            "forums": self._safe_url("academic:parent-engagement-forums"),
            "announcements": self._safe_url("academic:parent-engagement-announcements"),
            "manage": self._safe_url("academic:manage-home"),
            "current_context": self._safe_url("academic:acad-current"),
            "sessions": self._safe_url("academic:acad-sessions"),
            "terms": self._safe_url("academic:acad-terms"),
            "exams": self._safe_url("academic:acad-exams"),
            "classes": self._safe_url("academic:acad-classes"),
            "subjects": self._safe_url("academic:acad-subjects"),
        }
        if Installment:
            urls["installments"] = self._safe_url("academic:acad-installs")

        # --------------------------------------------------
        # School name
        # --------------------------------------------------
        try:
            school_name = get_site_value("school_name", default="School")
        except Exception:
            school_name = "School"

        ctx.update(
            school_name=school_name,
            year=year,

            current_session=current_session,
            current_term=current_term,
            current_exam=current_exam,
            current_installment=current_installment,

            total_sessions=total_sessions,
            total_terms=total_terms,
            total_exams=total_exams,
            total_classes=total_classes,
            total_subjects=total_subjects,
            total_installments=total_installments,

            total_students=total_students,
            active_students=active_students,
            assigned_students=assigned_students,
            assigned_pct=assigned_pct,
            total_staff=total_staff,

            open_windows=open_windows,
            closed_windows=closed_windows,
            locked_windows=locked_windows,
            published_windows=published_windows,

            draft_entries=draft_entries,
            submitted_entries=submitted_entries,
            approved_entries=approved_entries,
            rejected_entries=rejected_entries,

            latest_published_window=(str(latest_published) if latest_published else None),
            latest_published_avg=latest_published_avg,

            total_forums=total_forums,
            total_topics=total_topics,
            total_replies=total_replies,
            total_announcements=total_announcements,

            recent_windows=recent_windows,
            urls=urls,

            months=json.dumps(self.MONTHS),
            windows_created_m=json.dumps(windows_created_m),
            entries_submitted_m=json.dumps(entries_submitted_m),
            results_published_m=json.dumps(results_published_m),

            gender_labels=json.dumps(gender_labels),
            gender_vals=json.dumps(gender_vals),
            class_labels=json.dumps(class_labels),
            class_vals=json.dumps(class_vals),
        )
        return ctx

        
# ────────────────────────────────────────────────────────
# SITE CONFIG
# ────────────────────────────────────────────────────────
class SiteConfigView(LoginRequiredMixin, View):
    form_class = SiteConfigForm
    template_name = "corecode/siteconfig.html"

    def get(self, request, *args, **kwargs):
        formset = self.form_class(queryset=SiteConfig.objects.all())
        return render(request, self.template_name, {"formset": formset, "title": "Configuration"})

    def post(self, request, *args, **kwargs):
        formset = self.form_class(request.POST, queryset=SiteConfig.objects.all())
        if formset.is_valid():
            formset.save()
            messages.success(request, "Configurations successfully updated")
            return redirect("configs")
        return render(request, self.template_name, {"formset": formset, "title": "Configuration"})


# ────────────────────────────────────────────────────────
# SESSIONS
# ────────────────────────────────────────────────────────
class SessionListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = AcademicSession
    template_name = "corecode/session_list.html"
    permission_required = "corecode.view_academicsession"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = AcademicSessionForm()
        return ctx


class SessionCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = AcademicSession
    form_class = AcademicSessionForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("sessions")
    permission_required = "corecode.add_academicsession"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["title"] = "Add new session"
        return ctx

    def form_valid(self, form):
        messages.success(self.request, "New session successfully added")
        return super().form_valid(form)


class SessionUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = AcademicSession
    form_class = AcademicSessionForm
    success_url = reverse_lazy("sessions")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_academicsession"

    def form_valid(self, form):
        obj = self.object
        # if user is unsetting current, ensure there remains any current
        if not form.cleaned_data.get("current", False):
            any_current = AcademicSession.objects.filter(current=True).exclude(pk=obj.pk).exists()
            if not any_current:
                messages.warning(self.request, "You must set a session to current.")
                return redirect("sessions")
        messages.success(self.request, "Session successfully updated.")
        return super().form_valid(form)


class SessionDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = AcademicSession
    success_url = reverse_lazy("sessions")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_academicsession"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.current:
            messages.warning(request, "Cannot delete session as it is set to current")
            return redirect("sessions")
        messages.success(self.request, f"The session {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


# ────────────────────────────────────────────────────────
# TERMS
# ────────────────────────────────────────────────────────
class TermListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = AcademicTerm
    template_name = "corecode/term_list.html"
    permission_required = "corecode.view_academicterm"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = AcademicTermForm()
        return ctx


class TermCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = AcademicTerm
    form_class = AcademicTermForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("terms")
    permission_required = "corecode.add_academicterm"

    def form_valid(self, form):
        messages.success(self.request, "New term successfully added")
        return super().form_valid(form)


class TermUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = AcademicTerm
    form_class = AcademicTermForm
    success_url = reverse_lazy("terms")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_academicterm"

    def form_valid(self, form):
        obj = self.object
        if not form.cleaned_data.get("current", False):
            any_current = AcademicTerm.objects.filter(current=True).exclude(pk=obj.pk).exists()
            if not any_current:
                messages.warning(self.request, "You must set a term to current.")
                return redirect("terms")
        messages.success(self.request, "Term successfully updated.")
        return super().form_valid(form)


class TermDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = AcademicTerm
    success_url = reverse_lazy("terms")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_academicterm"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.current:
            messages.warning(request, "Cannot delete term as it is set to current")
            return redirect("terms")
        messages.success(self.request, f"The term {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


# ────────────────────────────────────────────────────────
# EXAM TYPES
# ────────────────────────────────────────────────────────
class ExamListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = ExamType
    template_name = "corecode/exam_list.html"
    permission_required = "corecode.view_examtype"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = ExamTypeForm()
        return ctx


class ExamCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = ExamType
    form_class = ExamTypeForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("exams")
    permission_required = "corecode.add_examtype"

    def form_valid(self, form):
        messages.success(self.request, "New exam type successfully added")
        return super().form_valid(form)


class ExamUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = ExamType
    form_class = ExamTypeForm
    success_url = reverse_lazy("exams")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_examtype"

    def form_valid(self, form):
        obj = self.object
        if not form.cleaned_data.get("current", False):
            any_current = ExamType.objects.filter(current=True).exclude(pk=obj.pk).exists()
            if not any_current:
                messages.warning(self.request, "You must set an exam type to current.")
                return redirect("exams")
        messages.success(self.request, "Exam type successfully updated.")
        return super().form_valid(form)


class ExamDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = ExamType
    success_url = reverse_lazy("exams")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_examtype"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.current:
            messages.warning(request, "Cannot delete exam type as it is set to current")
            return redirect("exams")
        messages.success(self.request, f"The exam type {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


# ────────────────────────────────────────────────────────
# INSTALLMENTS
# ────────────────────────────────────────────────────────
class InstallListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = Installment
    template_name = "corecode/install_list.html"
    permission_required = "corecode.view_installment"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = InstallmentForm()
        return ctx


class InstallCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = Installment
    form_class = InstallmentForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("installs")
    permission_required = "corecode.add_installment"

    def form_valid(self, form):
        messages.success(self.request, "New installment successfully added")
        return super().form_valid(form)


class InstallUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = Installment
    form_class = InstallmentForm
    success_url = reverse_lazy("installs")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_installment"

    def form_valid(self, form):
        obj = self.object
        if not form.cleaned_data.get("current", False):
            any_current = Installment.objects.filter(current=True).exclude(pk=obj.pk).exists()
            if not any_current:
                messages.warning(self.request, "You must set an installment to current.")
                return redirect("installs")
        messages.success(self.request, "Installment successfully updated.")
        return super().form_valid(form)


class InstallDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Installment
    success_url = reverse_lazy("installs")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_installment"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.current:
            messages.warning(request, "Cannot delete installment as it is set to current")
            return redirect("installs")
        messages.success(self.request, f"The installment {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


# ────────────────────────────────────────────────────────
# CLASSES & SUBJECTS
# ────────────────────────────────────────────────────────
class ClassListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = StudentClass
    template_name = "corecode/class_list.html"
    permission_required = "corecode.view_studentclass"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = StudentClassForm()
        return ctx


class ClassCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = StudentClass
    form_class = StudentClassForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("classes")
    permission_required = "corecode.add_studentclass"

    def form_valid(self, form):
        messages.success(self.request, "New class successfully added")
        return super().form_valid(form)


class ClassUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = StudentClass
    form_class = StudentClassForm
    success_url = reverse_lazy("classes")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_studentclass"

    def form_valid(self, form):
        messages.success(self.request, "Class successfully updated.")
        return super().form_valid(form)


class ClassDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = StudentClass
    success_url = reverse_lazy("classes")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_studentclass"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(self.request, f"The class {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


class SubjectListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = Subject
    template_name = "corecode/subject_list.html"
    permission_required = "corecode.view_subject"
    context_object_name = "subjects"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["form"] = SubjectForm()
        return ctx


class SubjectCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = Subject
    form_class = SubjectForm
    template_name = "corecode/mgt_form.html"
    success_url = reverse_lazy("subjects")
    permission_required = "corecode.add_subject"

    def form_valid(self, form):
        messages.success(self.request, "New subject successfully added")
        return super().form_valid(form)


class SubjectUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    model = Subject
    form_class = SubjectForm
    success_url = reverse_lazy("subjects")
    template_name = "corecode/mgt_form.html"
    permission_required = "corecode.change_subject"

    def form_valid(self, form):
        messages.success(self.request, "Subject successfully updated.")
        return super().form_valid(form)


class SubjectDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Subject
    success_url = reverse_lazy("subjects")
    template_name = "corecode/core_confirm_delete.html"
    permission_required = "corecode.delete_subject"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(self.request, f"The subject {obj.name} has been deleted.")
        return super().delete(request, *args, **kwargs)


# ────────────────────────────────────────────────────────
# CURRENT CONTEXT PICKER
# ────────────────────────────────────────────────────────
class CurrentSessionAndTermAndExamTypeView(LoginRequiredMixin, PermissionRequiredMixin, View):
    form_class = CurrentSessionForm
    template_name = "corecode/current_session.html"
    permission_required = (
        "corecode.change_academicsession",
        "corecode.change_academicterm",
        "corecode.change_examtype",
        "corecode.change_installment",
    )

    def _current_or_latest(self, model):
        return model.objects.filter(current=True).first() or model.objects.order_by("-id").first()

    def get(self, request, *args, **kwargs):
        form = self.form_class(
            initial={
                "current_session": self._current_or_latest(AcademicSession),
                "current_term": self._current_or_latest(AcademicTerm),
                "current_exam": self._current_or_latest(ExamType),
                "current_install": self._current_or_latest(Installment),
            }
        )
        return render(request, self.template_name, {"form": form, "title": "Current Setup"})

    def post(self, request, *args, **kwargs):
        form = self.form_class(request.POST)
        if not form.is_valid():
            messages.error(request, "Please correct the errors below.")
            return render(request, self.template_name, {"form": form, "title": "Current Setup"})

        session = form.cleaned_data["current_session"]
        term = form.cleaned_data["current_term"]
        exam = form.cleaned_data["current_exam"]
        install = form.cleaned_data["current_install"]

        with transaction.atomic():
            AcademicSession.objects.update(current=False)
            AcademicSession.objects.filter(pk=session.pk).update(current=True)

            AcademicTerm.objects.update(current=False)
            AcademicTerm.objects.filter(pk=term.pk).update(current=True)

            ExamType.objects.update(current=False)
            ExamType.objects.filter(pk=exam.pk).update(current=True)

            Installment.objects.update(current=False)
            Installment.objects.filter(pk=install.pk).update(current=True)

        messages.success(request, "Current Session/Term/Exam/Installment updated.")
        return redirect("current-session")


# ────────────────────────────────────────────────────────
# SIGNATURES
# ────────────────────────────────────────────────────────
@login_required
def create_signature(request):
    if request.method == "POST":
        form = SignatureForm(request.POST)
        if form.is_valid():
            signature = form.save(commit=False)

            signature_data = form.cleaned_data.get("signature_data") or request.POST.get("signature_data") or ""
            if ";base64," not in signature_data and ";base64;" not in signature_data:
                messages.error(request, "Invalid signature data.")
                return render(request, "corecode/create_signature.html", {"form": form})

            parts = signature_data.split(";base64,", 1) if ";base64," in signature_data else signature_data.split(";base64;", 1)
            fmt, imgstr = parts[0], parts[1]
            ext = fmt.split("/")[-1].lower()

            signature.signature_image = ContentFile(
                base64.b64decode(imgstr),
                name=f"{signature.name.strip().replace(' ', '_')}_signature.{ext}",
            )
            signature.save()
            messages.success(request, "Signature saved.")
            return redirect("signature_list")

        messages.error(request, "Please correct the errors below.")
    else:
        form = SignatureForm()

    return render(request, "corecode/create_signature.html", {"form": form})


@login_required
def signature_list(request):
    signatures = Signature.objects.all()
    return render(request, "corecode/signature_list.html", {"signatures": signatures})


@login_required
def delete_signature(request, pk):
    signature = get_object_or_404(Signature, pk=pk)
    if request.method == "POST":
        signature.delete()
        messages.success(request, "Signature deleted successfully.")
        return redirect("signature_list")
    return render(request, "corecode/delete_signature.html", {"signature": signature})
