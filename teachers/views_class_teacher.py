from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any, List, Optional

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.staticfiles import finders
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views import View
from django.views.generic import ListView, TemplateView, UpdateView

from apps.corecode.models import StudentClass
from apps.result.models import ResultAggregate
from apps.students.models import Student

from .forms import SchoolTermDatesForm, StudentClosingReportForm
from .models import StudentClosingReport
from .selectors import (
    safe_reverse,
    get_current_session_term,
    class_teacher_assignment_for,
    class_teacher_assignments_for,
    class_teacher_reports_qs,
    students_for_class_teacher,
    current_report_window,
    student_result_snapshot,
)
from .views import TeacherRequiredMixin, TeacherContextMixin

try:
    from .models import SchoolTermDates
except Exception:  # pragma: no cover
    from apps.result.models_calendar import SchoolTermDates  # type: ignore

try:
    from weasyprint import HTML
except Exception:  # pragma: no cover
    HTML = None


# ─────────────────────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────────────────────
def _student_name(student) -> str:
    first = getattr(student, "firstname", None) or getattr(student, "first_name", None) or ""
    middle = getattr(student, "middle_name", None) or ""
    last = getattr(student, "surname", None) or getattr(student, "last_name", None) or ""
    parts = [str(p).strip() for p in (first, middle, last) if str(p).strip()]
    return " ".join(parts) or f"Student #{getattr(student, 'id', '')}"


def _snapshot_get(snapshot: Any, key: str, default=None):
    if isinstance(snapshot, dict):
        return snapshot.get(key, default)
    return getattr(snapshot, key, default)


def _model_has_field(model, field_name: str) -> bool:
    try:
        model._meta.get_field(field_name)
        return True
    except Exception:
        return False


def _term_dates_lookup_kwargs(session, term, *, include_active: bool = True) -> dict:
    """
    Supports both schemas:
      - academic_session / academic_term
      - session / term
    """
    if _model_has_field(SchoolTermDates, "academic_session"):
        data = {
            "academic_session": session,
            "academic_term": term,
        }
    else:
        data = {
            "session": session,
            "term": term,
        }

    if include_active and _model_has_field(SchoolTermDates, "active"):
        data["active"] = True
    return data


def _get_term_dates(session, term) -> Optional[SchoolTermDates]:
    return SchoolTermDates.objects.filter(
        **_term_dates_lookup_kwargs(session, term, include_active=True)
    ).first()


def _assign_term_dates_identity(obj: SchoolTermDates, session, term) -> None:
    if _model_has_field(SchoolTermDates, "academic_session"):
        obj.academic_session = session
        obj.academic_term = term
    else:
        obj.session = session
        obj.term = term

    if _model_has_field(SchoolTermDates, "active"):
        obj.active = True


def _term_dates_ready(term_dates: Optional[SchoolTermDates]) -> bool:
    if not term_dates:
        return False

    is_complete_attr = getattr(term_dates, "is_complete", None)
    if callable(is_complete_attr):
        try:
            return bool(is_complete_attr())
        except Exception:
            pass
    elif is_complete_attr is not None:
        try:
            return bool(is_complete_attr)
        except Exception:
            pass

    return bool(
        getattr(term_dates, "closing_date", None)
        and getattr(term_dates, "reopening_date", None)
        and getattr(term_dates, "next_term_begins", None)
    )


def _report_is_complete(report: Optional[StudentClosingReport]) -> bool:
    if not report:
        return False

    is_complete_attr = getattr(report, "is_complete", None)
    if callable(is_complete_attr):
        try:
            return bool(is_complete_attr())
        except Exception:
            pass
    elif is_complete_attr is not None:
        try:
            return bool(is_complete_attr)
        except Exception:
            pass

    required_fields = [
        "punctuality",
        "conduct",
        "academic_commitment",
        "cleanliness",
        "participation_in_class",
        "games_and_sports",
        "club_and_service",
        "class_teacher_remark",
        "parent_guidance",
        "next_term_target",
    ]

    for field in required_fields:
        value = getattr(report, field, None)
        if value is None or str(value).strip() == "":
            return False

    return True


def _status_meta(status: str) -> dict:
    mapping = {
        "missing": {"label": "Missing", "theme": "danger"},
        "draft": {"label": "Draft", "theme": "warn"},
        "submitted": {"label": "Submitted", "theme": "info"},
        "locked": {"label": "Finalized", "theme": "ok"},
        "approved": {"label": "Finalized", "theme": "ok"},
        "finalized": {"label": "Finalized", "theme": "ok"},
    }
    return mapping.get(
        (status or "").lower(),
        {"label": (status or "Unknown").title(), "theme": "secondary"},
    )


def _file_to_data_uri(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    try:
        p = Path(path)
        if not p.exists():
            return None
        mime, _ = mimetypes.guess_type(str(p))
        mime = mime or "image/png"
        data = base64.b64encode(p.read_bytes()).decode("utf-8")
        return f"data:{mime};base64,{data}"
    except Exception:
        return None


def _school_logo_data_uri() -> Optional[str]:
    candidates = [
        "img/lake.png",
        "images/lake.png",
        "img/logo.png",
        "images/logo.png",
        "img/school-logo.png",
        "images/school-logo.png",
    ]
    for item in candidates:
        found = finders.find(item)
        if found:
            uri = _file_to_data_uri(found)
            if uri:
                return uri
    return None


def _student_photo_data_uri(student) -> Optional[str]:
    for attr in ("passport", "passport_photo", "photo", "image", "avatar", "picture"):
        field = getattr(student, attr, None)
        path = getattr(field, "path", None) if field else None
        if path:
            uri = _file_to_data_uri(path)
            if uri:
                return uri
    return None


def _reverse_candidates(*candidates) -> str:
    """
    candidates:
      - "teachers:name"
      - ("teachers:name", {"class_id": 1})
    """
    for item in candidates:
        try:
            if isinstance(item, tuple):
                name, kwargs = item
                return reverse(name, kwargs=kwargs)
            return reverse(item)
        except NoReverseMatch:
            continue
        except Exception:
            continue
    return "#"


# ─────────────────────────────────────────────────────────────
# Access mixin
# ─────────────────────────────────────────────────────────────
class ClassTeacherRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_superuser:
            return super().dispatch(request, *args, **kwargs)

        current_session, current_term = get_current_session_term()
        class_id = kwargs.get("class_id")

        if class_id:
            student_class = StudentClass.objects.filter(pk=class_id).first()
            if not student_class:
                raise Http404("Class not found.")

            assignment = class_teacher_assignment_for(
                request.user,
                student_class,
                session=current_session,
                term=current_term,
            )
            if not assignment:
                messages.error(request, "You are not assigned as class teacher for this class.")
                return redirect(safe_reverse("teachers:teacher_dashboard"))
        else:
            has_any = class_teacher_assignments_for(
                request.user,
                session=current_session,
                term=current_term,
            ).exists()
            if not has_any:
                messages.error(request, "You are not assigned as a class teacher.")
                return redirect(safe_reverse("teachers:teacher_dashboard"))

        return super().dispatch(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Overview
# ─────────────────────────────────────────────────────────────
class ClassTeacherOverviewView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    template_name = "teachers/class_teacher/overview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        current_session, current_term = get_current_session_term()
        term_dates = _get_term_dates(current_session, current_term)

        assignments = list(
            class_teacher_assignments_for(
                self.request.user,
                session=current_session,
                term=current_term,
            )
        )

        cards: List[dict] = []
        total_students = 0
        total_reports = 0
        total_submitted = 0
        total_finalized = 0

        for ass in assignments:
            klass = ass.student_class

            students_qs = students_for_class_teacher(
                self.request.user,
                student_class=klass,
                session=current_session,
                term=current_term,
            )
            students_count = students_qs.count()

            reports_qs = StudentClosingReport.objects.filter(
                student_class=klass,
                academic_session=current_session,
                academic_term=current_term,
            )
            reports_count = reports_qs.count()
            draft_count = reports_qs.filter(status=StudentClosingReport.Status.DRAFT).count()
            submitted_count = reports_qs.filter(status=StudentClosingReport.Status.SUBMITTED).count()
            final_count = reports_qs.filter(status=StudentClosingReport.Status.LOCKED).count()

            total_students += students_count
            total_reports += reports_count
            total_submitted += submitted_count
            total_finalized += final_count

            completion_pct = 0
            if students_count > 0:
                complete_count = sum(1 for report in reports_qs if _report_is_complete(report))
                completion_pct = round((complete_count / students_count) * 100)

            cards.append(
                {
                    "assignment": ass,
                    "student_class": klass,
                    "students_count": students_count,
                    "reports_count": reports_count,
                    "draft_count": draft_count,
                    "submitted_count": submitted_count,
                    "final_count": final_count,
                    "pending_count": max(students_count - submitted_count - final_count, 0),
                    "completion_pct": completion_pct,
                    "students_url": reverse(
                        "teachers:class_teacher_students",
                        kwargs={"class_id": klass.id},
                    ),
                    "form_status_url": reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": klass.id},
                    ),
                }
            )

        recent_reports = (
            class_teacher_reports_qs(
                self.request.user,
                session=current_session,
                term=current_term,
            )
            .select_related("student", "student_class")
            .order_by("-updated_at")[:8]
        )

        history_rows = []
        for report in recent_reports:
            meta = _status_meta(report.status)
            history_rows.append(
                {
                    "report": report,
                    "student_name": _student_name(report.student),
                    "class_name": getattr(report.student_class, "name", "—"),
                    "status": report.status,
                    "status_label": meta["label"],
                    "status_theme": meta["theme"],
                    "updated_at": report.updated_at,
                    "edit_url": reverse(
                        "teachers:class_teacher_student_information_edit",
                        kwargs={
                            "class_id": report.student_class_id,
                            "student_id": report.student_id,
                        },
                    ),
                }
            )

        ctx.update(
            current_session=current_session,
            current_term=current_term,
            class_cards=cards,
            history_rows=history_rows,
            term_dates=term_dates,
            term_dates_ready=_term_dates_ready(term_dates),
            term_dates_url=_reverse_candidates("teachers:class_teacher_term_dates"),
            totals={
                "classes": len(cards),
                "students": total_students,
                "reports": total_reports,
                "submitted": total_submitted,
                "finalized": total_finalized,
            },
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# Set school term dates once
# ─────────────────────────────────────────────────────────────
class ClassTeacherTermDatesUpdateView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    template_name = "teachers/class_teacher/term_dates_form.html"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = get_current_session_term()
        if not self.current_session or not self.current_term:
            messages.error(request, "Please set current session and current term first.")
            return redirect(safe_reverse("teachers:teacher_dashboard"))
        return super().dispatch(request, *args, **kwargs)

    def get_object(self) -> SchoolTermDates:
        obj, _ = SchoolTermDates.objects.get_or_create(
            **_term_dates_lookup_kwargs(self.current_session, self.current_term, include_active=False)
        )
        _assign_term_dates_identity(obj, self.current_session, self.current_term)
        return obj

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        obj = self.get_object()
        ctx.update(
            current_session=self.current_session,
            current_term=self.current_term,
            term_dates=obj,
            form=kwargs.get("form") or SchoolTermDatesForm(instance=obj),
            back_url=safe_reverse("teachers:class_teacher_overview"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        form = SchoolTermDatesForm(request.POST, instance=obj)

        if form.is_valid():
            item = form.save(commit=False)
            _assign_term_dates_identity(item, self.current_session, self.current_term)
            item.save()
            messages.success(request, "School dates saved successfully.")
            return redirect(safe_reverse("teachers:class_teacher_overview"))

        messages.error(request, "Please correct the errors below.")
        return self.render_to_response(self.get_context_data(form=form))


# ─────────────────────────────────────────────────────────────
# Student list
# ─────────────────────────────────────────────────────────────
class ClassTeacherStudentListView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    ListView,
):
    template_name = "teachers/class_teacher/student_list.html"
    context_object_name = "students"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = get_current_session_term()
        self.student_class = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])
        self.assignment = class_teacher_assignment_for(
            request.user,
            self.student_class,
            session=self.current_session,
            term=self.current_term,
        )
        if not self.assignment and not request.user.is_superuser:
            messages.error(request, "You are not assigned as class teacher for this class.")
            return redirect(safe_reverse("teachers:teacher_dashboard"))
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return students_for_class_teacher(
            self.request.user,
            student_class=self.student_class,
            session=self.current_session,
            term=self.current_term,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        students = list(ctx["students"])
        student_ids = [s.id for s in students]

        reports_qs = StudentClosingReport.objects.filter(
            student_id__in=student_ids,
            academic_session=self.current_session,
            academic_term=self.current_term,
        ).select_related("exam_window")
        report_map = {r.student_id: r for r in reports_qs}

        aggs = (
            ResultAggregate.objects.filter(
                student_id__in=student_ids,
                window__session=self.current_session,
                window__term=self.current_term,
            )
            .select_related("window")
            .order_by("student_id", "-window__open_from", "-window__created_at", "-id")
        )
        agg_map = {}
        for agg in aggs:
            if agg.student_id not in agg_map:
                agg_map[agg.student_id] = agg

        rows = []
        for stu in students:
            report = report_map.get(stu.id)
            agg = agg_map.get(stu.id)

            rows.append(
                {
                    "student": stu,
                    "student_name": _student_name(stu),
                    "report": report,
                    "report_status": (report.status if report else "missing"),
                    "report_updated_at": (report.updated_at if report else None),
                    "result_average": getattr(agg, "overall_average", None),
                    "result_letter": (getattr(agg, "final_letter", "") or "").upper() if agg else "",
                    "position": getattr(agg, "position_in_class", None) if agg else None,
                    "is_complete": _report_is_complete(report),
                    "edit_url": reverse(
                        "teachers:class_teacher_student_information_edit",
                        kwargs={
                            "class_id": self.student_class.id,
                            "student_id": stu.id,
                        },
                    ),
                }
            )

        total_students = len(rows)
        submitted_count = sum(
            1 for row in rows if row["report_status"] == StudentClosingReport.Status.SUBMITTED
        )
        complete_count = sum(1 for row in rows if row["is_complete"])
        pending_count = max(total_students - complete_count, 0)

        term_dates = _get_term_dates(self.current_session, self.current_term)

        ctx.update(
            student_class=self.student_class,
            class_teacher_assignment=self.assignment,
            current_session=self.current_session,
            current_term=self.current_term,
            student_rows=rows,
            total_students=total_students,
            completed_forms_count=complete_count,
            submitted_forms_count=submitted_count,
            pending_forms_count=pending_count,
            term_dates=term_dates,
            term_dates_ready=_term_dates_ready(term_dates),
            form_status_url=reverse(
                "teachers:class_teacher_form_status",
                kwargs={"class_id": self.student_class.id},
            ),
            term_dates_url=_reverse_candidates(
                ("teachers:class_teacher_term_dates", {"class_id": self.student_class.id}),
                "teachers:class_teacher_term_dates",
            ),
            back_url=safe_reverse("teachers:class_teacher_overview"),
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# Student form
# ─────────────────────────────────────────────────────────────
class ClassTeacherStudentInformationUpdateView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    UpdateView,
):
    model = StudentClosingReport
    form_class = StudentClosingReportForm
    template_name = "teachers/class_teacher/student_information_form.html"
    context_object_name = "report"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = get_current_session_term()
        if not self.current_session or not self.current_term:
            messages.error(request, "Please set current academic session and term first.")
            return redirect(safe_reverse("teachers:teacher_dashboard"))

        self.student_class = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])
        self.student = get_object_or_404(
            Student,
            pk=self.kwargs["student_id"],
            current_class=self.student_class,
        )

        self.assignment = class_teacher_assignment_for(
            request.user,
            self.student_class,
            session=self.current_session,
            term=self.current_term,
        )

        if not self.assignment and not request.user.is_superuser:
            messages.error(request, "You are not assigned as class teacher for this class.")
            return redirect(safe_reverse("teachers:teacher_dashboard"))

        return super().dispatch(request, *args, **kwargs)

    def _resolve_exam_window(self):
        return current_report_window(
            session=self.current_session,
            term=self.current_term,
            student_class=self.student_class,
        )

    def get_object(self, queryset=None):
        exam_window = self._resolve_exam_window()

        defaults = {
            "student_class": self.student_class,
            "academic_session": self.current_session,
            "academic_term": self.current_term,
            "exam_window": exam_window,
            "class_teacher_assignment": self.assignment,
            "class_teacher": getattr(self.assignment, "staff", None),
        }

        obj, _ = StudentClosingReport.objects.get_or_create(
            student=self.student,
            academic_session=self.current_session,
            academic_term=self.current_term,
            defaults=defaults,
        )

        changed = False

        if obj.student_class_id != self.student_class.id:
            obj.student_class = self.student_class
            changed = True

        if self.assignment and obj.class_teacher_assignment_id != self.assignment.id:
            obj.class_teacher_assignment = self.assignment
            obj.class_teacher = self.assignment.staff
            changed = True

        if exam_window and obj.exam_window_id != exam_window.id:
            obj.exam_window = exam_window
            changed = True

        if changed:
            obj.save()

        return obj

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["student"] = self.student
        kwargs["student_class"] = self.student_class
        return kwargs

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        obj = self.object
        if obj and obj.status == StudentClosingReport.Status.LOCKED and not self.request.user.is_superuser:
            for field in form.fields.values():
                field.disabled = True
        return form

    def form_valid(self, form):
        obj = form.save(commit=False)

        if obj.status == StudentClosingReport.Status.LOCKED and not self.request.user.is_superuser:
            messages.error(self.request, "This report is locked and can no longer be edited.")
            return redirect(self.get_success_url())

        obj.student = self.student
        obj.student_class = self.student_class
        obj.academic_session = self.current_session
        obj.academic_term = self.current_term
        obj.class_teacher_assignment = self.assignment
        obj.class_teacher = getattr(self.assignment, "staff", None)
        obj.exam_window = self._resolve_exam_window()

        action = (self.request.POST.get("action") or "save").strip().lower()
        if action == "submit":
            obj.status = StudentClosingReport.Status.SUBMITTED
            obj.submitted_at = timezone.now()
            success_msg = "Student information submitted successfully."
        else:
            if obj.status != StudentClosingReport.Status.LOCKED:
                obj.status = StudentClosingReport.Status.DRAFT
            success_msg = "Student information saved successfully."

        obj.save()
        messages.success(self.request, success_msg)
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse(
            "teachers:class_teacher_student_information_edit",
            kwargs={
                "class_id": self.student_class.id,
                "student_id": self.student.id,
            },
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        snapshot = student_result_snapshot(
            self.student,
            session=self.current_session,
            term=self.current_term,
            window=self.object.exam_window,
        )

        term_dates = _get_term_dates(self.current_session, self.current_term)

        ctx.update(
            student=self.student,
            student_name=_student_name(self.student),
            student_class=self.student_class,
            class_teacher_assignment=self.assignment,
            current_session=self.current_session,
            current_term=self.current_term,
            term_dates=term_dates,
            term_dates_ready=_term_dates_ready(term_dates),
            term_dates_url=_reverse_candidates(
                ("teachers:class_teacher_term_dates", {"class_id": self.student_class.id}),
                "teachers:class_teacher_term_dates",
            ),
            form_status_url=reverse(
                "teachers:class_teacher_form_status",
                kwargs={"class_id": self.student_class.id},
            ),
            back_url=reverse(
                "teachers:class_teacher_students",
                kwargs={"class_id": self.student_class.id},
            ),
            result_snapshot=snapshot,
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# Form status page
# ─────────────────────────────────────────────────────────────
class ClassTeacherFormStatusView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    template_name = "teachers/class_teacher/form_status.html"
    paginate_by = 12

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = get_current_session_term()
        self.student_class = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])
        self.assignment = class_teacher_assignment_for(
            request.user,
            self.student_class,
            session=self.current_session,
            term=self.current_term,
        )
        if not self.assignment and not request.user.is_superuser:
            messages.error(request, "You are not assigned as class teacher for this class.")
            return redirect(safe_reverse("teachers:teacher_dashboard"))
        return super().dispatch(request, *args, **kwargs)

    def _all_students(self):
        return list(
            students_for_class_teacher(
                self.request.user,
                student_class=self.student_class,
                session=self.current_session,
                term=self.current_term,
            )
        )

    def _filtered_students(self):
        students = self._all_students()
        q = (self.request.GET.get("q") or "").strip().lower()
        if not q:
            return students

        filtered = []
        for student in students:
            hay = f"{_student_name(student)} {getattr(student, 'registration_number', '')}".lower()
            if q in hay:
                filtered.append(student)
        return filtered

    def _build_rows(self, students: List[Student]):
        student_ids = [s.id for s in students]

        reports = (
            StudentClosingReport.objects.filter(
                student_id__in=student_ids,
                academic_session=self.current_session,
                academic_term=self.current_term,
            )
            .select_related("student", "student_class", "exam_window")
        )
        report_map = {r.student_id: r for r in reports}

        exam_window = current_report_window(
            session=self.current_session,
            term=self.current_term,
            student_class=self.student_class,
        )

        rows = []
        for student in students:
            report = report_map.get(student.id)
            snapshot = student_result_snapshot(
                student,
                session=self.current_session,
                term=self.current_term,
                window=exam_window,
            ) or {}

            rows.append(
                {
                    "student": student,
                    "student_name": _student_name(student),
                    "registration_number": getattr(student, "registration_number", "") or "—",
                    "student_info": report,
                    "report": report,
                    "report_status": report.status if report else "missing",
                    "report_updated_at": report.updated_at if report else None,
                    "result_average": _snapshot_get(snapshot, "average"),
                    "result_letter": _snapshot_get(snapshot, "letter", ""),
                    "position": _snapshot_get(snapshot, "position"),
                    "is_complete": _report_is_complete(report),
                    "edit_url": reverse(
                        "teachers:class_teacher_student_information_edit",
                        kwargs={"class_id": self.student_class.id, "student_id": student.id},
                    ),
                }
            )
        return rows

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        all_students = self._all_students()
        filtered_students = self._filtered_students()

        all_rows = self._build_rows(all_students)
        filtered_rows = self._build_rows(filtered_students)

        total_students = len(all_rows)
        completed_forms_count = sum(1 for row in all_rows if row["is_complete"])
        submitted_forms_count = sum(
            1 for row in all_rows if row["report_status"] == StudentClosingReport.Status.SUBMITTED
        )
        draft_forms_count = sum(
            1 for row in all_rows if row["report_status"] == StudentClosingReport.Status.DRAFT
        )
        locked_forms_count = sum(
            1 for row in all_rows if row["report_status"] == StudentClosingReport.Status.LOCKED
        )

        paginator = Paginator(filtered_rows, self.paginate_by)
        page = self.request.GET.get("page", 1)
        try:
            page_obj = paginator.page(page)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        term_dates = _get_term_dates(self.current_session, self.current_term)
        term_dates_complete = _term_dates_ready(term_dates)

        can_download_all = (
            total_students > 0
            and completed_forms_count == total_students
            and term_dates_complete
        )

        ctx.update(
            student_class=self.student_class,
            class_teacher_assignment=self.assignment,
            current_session=self.current_session,
            current_term=self.current_term,
            student_rows=page_obj.object_list,
            page_obj=page_obj,
            is_paginated=page_obj.has_other_pages(),
            paginator=paginator,
            q=(self.request.GET.get("q") or "").strip(),
            total_active_students=total_students,
            total_students=total_students,
            completed_forms_count=completed_forms_count,
            incomplete_forms_count=max(total_students - completed_forms_count, 0),
            submitted_forms_count=submitted_forms_count,
            draft_forms_count=draft_forms_count,
            locked_forms_count=locked_forms_count,
            no_forms=(total_students == 0),
            term_dates=term_dates,
            term_dates_ready=term_dates_complete,
            dates_url=_reverse_candidates(
                ("teachers:class_teacher_term_dates", {"class_id": self.student_class.id}),
                "teachers:class_teacher_term_dates",
            ),
            back_url=reverse(
                "teachers:class_teacher_students",
                kwargs={"class_id": self.student_class.id},
            ),
            overview_url=safe_reverse("teachers:class_teacher_overview"),
            pdf_url=reverse(
                "teachers:class_teacher_report_pdf",
                kwargs={"class_id": self.student_class.id},
            ),
            can_download_all=can_download_all,
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# PDF report (updated for Kiswahili parent-facing report)
# ─────────────────────────────────────────────────────────────
class ClassTeacherReportPDFView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    ClassTeacherRequiredMixin,
    TeacherContextMixin,
    View,
):
    template_name = "teachers/class_teacher/report_pdf.html"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = get_current_session_term()
        self.student_class = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])

        self.assignment = class_teacher_assignment_for(
            request.user,
            self.student_class,
            session=self.current_session,
            term=self.current_term,
        )

        if not self.assignment and not request.user.is_superuser:
            messages.error(
                request,
                "You are not assigned as class teacher for this class.",
            )
            return redirect(safe_reverse("teachers:teacher_dashboard"))

        return super().dispatch(request, *args, **kwargs)

    def _students(self):
        return list(
            students_for_class_teacher(
                self.request.user,
                student_class=self.student_class,
                session=self.current_session,
                term=self.current_term,
            )
        )

    def _term_dates(self):
        return _get_term_dates(self.current_session, self.current_term)

    def _as_float(self, value):
        try:
            if value in (None, "", "—"):
                return None
            return float(value)
        except Exception:
            return None

    def _grade_letter(self, value: Optional[str]) -> str:
        raw = (value or "").strip()
        up = raw.upper()

        if up in {"A", "B", "C", "D", "E", "F"}:
            return up

        mapping = {
            "excellent": "A",
            "very_good": "B",
            "very good": "B",
            "good": "C",
            "fair": "D",
            "poor": "F",
            "bora sana": "A",
            "vizuri sana": "B",
            "vizuri": "C",
            "wastani": "D",
            "dhaifu": "F",
            "mbaya sana": "F",
        }
        return mapping.get(raw.lower(), "—")

    def _grade_meaning(self, letter: Optional[str]) -> str:
        ltr = (letter or "").strip().upper()
        mapping = {
            "A": "Bora sana",
            "B": "Bora",
            "C": "Wastani",
            "D": "Dhaifu",
            "E": "Dhaifu",
            "F": "Mbaya sana",
        }
        return mapping.get(ltr, "—")

    def _subject_remark(self, letter: Optional[str]) -> str:
        ltr = (letter or "").strip().upper()
        mapping = {
            "A": "Umefanya vizuri sana",
            "B": "Umefanya vizuri",
            "C": "Umejitahidi, ongeza bidii",
            "D": "Jitahidi zaidi",
            "E": "Ongeza juhudi zaidi",
            "F": "Bidii inahitajika sana",
        }
        return mapping.get(ltr, "—")

    def _position_value(self, snapshot: Any):
        return _snapshot_get(snapshot, "position", _snapshot_get(snapshot, "position_in_class", "—"))

    def _build_entries(self, *, student_id: Optional[int] = None) -> List[dict]:
        all_students = self._students()
        total_class_students = len(all_students)

        students = all_students
        if student_id is not None:
            students = [s for s in all_students if s.id == student_id]

        reports = (
            StudentClosingReport.objects.filter(
                student__in=students,
                academic_session=self.current_session,
                academic_term=self.current_term,
            )
            .select_related("student", "student_class")
        )
        report_map = {r.student_id: r for r in reports}

        exam_window = current_report_window(
            session=self.current_session,
            term=self.current_term,
            student_class=self.student_class,
        )

        entries: List[dict] = []

        for student in students:
            report = report_map.get(student.id)
            if not report:
                continue

            snapshot = student_result_snapshot(
                student,
                session=self.current_session,
                term=self.current_term,
                window=exam_window,
            ) or {}

            raw_subjects = _snapshot_get(snapshot, "subjects", []) or []
            subject_rows = []
            total_score = 0.0
            total_count = 0

            for index, row in enumerate(raw_subjects, start=1):
                if isinstance(row, dict):
                    subject_obj = row.get("subject")
                    score = row.get("score")
                    letter = row.get("letter")
                else:
                    subject_obj = getattr(row, "subject", None)
                    score = getattr(row, "score", None)
                    letter = getattr(row, "letter", None)

                subject_name = getattr(subject_obj, "name", None) or str(subject_obj or "—")
                score_num = self._as_float(score)

                if score_num is not None:
                    total_score += score_num
                    total_count += 1

                letter = (letter or "—")
                subject_rows.append(
                    {
                        "no": index,
                        "subject_name": subject_name,
                        "score": score if score not in (None, "") else "—",
                        "letter": letter,
                        "remark": self._subject_remark(letter),
                    }
                )

            overall_average = _snapshot_get(snapshot, "average", _snapshot_get(snapshot, "overall_average", None))
            if overall_average in (None, "") and total_count > 0:
                overall_average = round(total_score / total_count, 2)

            overall_grade = _snapshot_get(snapshot, "letter", _snapshot_get(snapshot, "overall_grade", "—"))
            position_value = self._position_value(snapshot)

            behaviour_rows = [
                {
                    "label": "Uzingatiaji wa muda",
                    "letter": self._grade_letter(getattr(report, "punctuality", "")),
                },
                {
                    "label": "Nidhamu",
                    "letter": self._grade_letter(getattr(report, "conduct", "")),
                },
                {
                    "label": "Bidii ya masomo",
                    "letter": self._grade_letter(getattr(report, "academic_commitment", "")),
                },
                {
                    "label": "Usafi",
                    "letter": self._grade_letter(getattr(report, "cleanliness", "")),
                },
                {
                    "label": "Ushiriki darasani",
                    "letter": self._grade_letter(getattr(report, "participation_in_class", "")),
                },
                {
                    "label": "Michezo",
                    "letter": self._grade_letter(getattr(report, "games_and_sports", "")),
                },
                {
                    "label": "Vilabu / huduma",
                    "letter": self._grade_letter(getattr(report, "club_and_service", "")),
                },
            ]

            for item in behaviour_rows:
                item["meaning"] = self._grade_meaning(item["letter"])

            entries.append(
                {
                    "student": student,
                    "student_name": _student_name(student),
                    "registration_number": getattr(student, "registration_number", "") or "—",
                    "photo_data_uri": _student_photo_data_uri(student),
                    "report": report,
                    "subject_rows": subject_rows,
                    "total_score": round(total_score, 2) if total_count else "—",
                    "overall_average": overall_average if overall_average not in (None, "") else "—",
                    "overall_grade": overall_grade or "—",
                    "position_value": position_value if position_value not in (None, "") else "—",
                    "class_total_students": total_class_students,
                    "behaviour_rows": behaviour_rows,
                    "health_note": getattr(report, "health_note", "") or "",
                    "class_teacher_remark": getattr(report, "class_teacher_remark", "") or "",
                    "parent_guidance": getattr(report, "parent_guidance", "") or "",
                    "next_term_target": getattr(report, "next_term_target", "") or "",
                }
            )

        return entries

    def _render_pdf(
        self,
        request: HttpRequest,
        *,
        entries: List[dict],
        filename: str,
    ) -> HttpResponse:
        if HTML is None:
            messages.error(request, "WeasyPrint is not installed on this server.")
            return redirect(
                reverse(
                    "teachers:class_teacher_form_status",
                    kwargs={"class_id": self.student_class.id},
                )
            )

        print_mode = (request.POST.get("print_mode") or request.GET.get("print_mode") or "color").strip().lower()
        if print_mode not in {"color", "bw"}:
            print_mode = "color"

        html_string = render_to_string(
            self.template_name,
            {
                "school_title": getattr(
                    settings,
                    "SCHOOL_NAME",
                    "ST. THERESIA OF AVILA GIRLS SECONDARY SCHOOL",
                ),
                "school_logo": _school_logo_data_uri(),
                "entries": entries,
                "student_class": self.student_class,
                "current_session": self.current_session,
                "current_term": self.current_term,
                "term_dates": self._term_dates(),
                "generated_at": timezone.localtime(timezone.now()),
                "print_mode": print_mode,
                "school_address_box": getattr(
                    settings,
                    "SCHOOL_ADDRESS_BOX",
                    "SLP 849, Kahama, Shinyanga",
                ),
                "school_whatsapp": getattr(
                    settings,
                    "SCHOOL_WHATSAPP",
                    "+255 754 890 020",
                ),
                "school_phone": getattr(
                    settings,
                    "SCHOOL_PHONE",
                    "0766456872 / 0782456872",
                ),
            },
            request=request,
        )

        try:
            pdf_bytes = HTML(
                string=html_string,
                base_url=request.build_absolute_uri("/"),
            ).write_pdf()
        except TypeError as exc:
            if "PDF.__init__" in str(exc):
                messages.error(
                    request,
                    "PDF engine dependency mismatch detected. Fix by upgrading WeasyPrint and pydyf to compatible versions.",
                )
                return redirect(
                    reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": self.student_class.id},
                    )
                )
            raise

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        action = (request.POST.get("action") or "").strip().lower()
        student_id = request.POST.get("student_id")

        term_dates = self._term_dates()
        if not _term_dates_ready(term_dates):
            messages.error(
                request,
                "Please set closing date, reopening date and next term beginning first.",
            )
            return redirect(
                reverse(
                    "teachers:class_teacher_form_status",
                    kwargs={"class_id": self.student_class.id},
                )
            )

        if action == "print_individual":
            if not student_id or not str(student_id).isdigit():
                messages.error(request, "Invalid student selected.")
                return redirect(
                    reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": self.student_class.id},
                    )
                )

            sid = int(student_id)
            entries = self._build_entries(student_id=sid)

            if not entries:
                messages.error(
                    request,
                    "This student does not have a completed report yet.",
                )
                return redirect(
                    reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": self.student_class.id},
                    )
                )

            report = entries[0]["report"]
            if not _report_is_complete(report):
                messages.error(
                    request,
                    "Complete this student's report first before downloading PDF.",
                )
                return redirect(
                    reverse(
                        "teachers:class_teacher_student_information_edit",
                        kwargs={
                            "class_id": self.student_class.id,
                            "student_id": sid,
                        },
                    )
                )

            filename = f"{self.student_class.name}-student-{sid}.pdf".replace(" ", "_")
            return self._render_pdf(request, entries=entries, filename=filename)

        if action == "print_all":
            all_students = self._students()
            entries = self._build_entries()

            if not entries:
                messages.error(request, "No completed reports found for this class.")
                return redirect(
                    reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": self.student_class.id},
                    )
                )

            incomplete = [e for e in entries if not _report_is_complete(e["report"])]
            if incomplete or len(entries) != len(all_students):
                messages.error(
                    request,
                    "Complete all student forms first before downloading all PDFs.",
                )
                return redirect(
                    reverse(
                        "teachers:class_teacher_form_status",
                        kwargs={"class_id": self.student_class.id},
                    )
                )

            filename = f"{self.student_class.name}-class-teacher-reports.pdf".replace(" ", "_")
            return self._render_pdf(request, entries=entries, filename=filename)

        messages.error(request, "Invalid PDF action.")
        return redirect(
            reverse(
                "teachers:class_teacher_form_status",
                kwargs={"class_id": self.student_class.id},
            )
        )
