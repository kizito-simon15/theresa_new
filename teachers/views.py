# apps/teachers/views.py
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

# Core data models
from apps.corecode.models import AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
from apps.staffs.models import Staff, ClassTeacherAssignment
from apps.students.models import Student

# Results domain models
from apps.result.models import (
    ExamWindow,
    WindowStatus,
    CrossWindowScheme,
    ResultActivity,
    ResultAggregate,
    ResultSubjectAggregate,
    TeachingAssignment,
    MarkEntry,
    EntryStatus,
    GradeScale,
)
from .models import StudentClosingReport
# Teacher-scoped forms & builders
from .forms import (
    TeacherMarkEntrySelectForm as MarkEntrySelectForm,
    TeacherMarkEntryFormSet as MarkEntryFormSet,
    TeacherRejectedFormSet as RejectedFormSet,
    ProfilePhotoForm,
    build_mark_entry_initial,
    build_rejected_initial,
)

from apps.result.utils import user_is_academic_master, log_activity, get_current_context, grade_for_score

User = get_user_model()

# Optional role model
try:
    from accounts.models import TeacherUser
except Exception:
    TeacherUser = None

# Optional finance (guarded)
try:
    from apps.finance.models import SalaryApproval, SalaryApprovalStatus
except Exception:
    SalaryApproval = None
    SalaryApprovalStatus = None

from .selectors import (
    get_current_session_term,
    class_teacher_assignments_for,
    class_teacher_classes_for,
    class_teacher_reports_qs,
    students_for_class_teacher,
)
# ─────────────────────────────────────────────────────────────
# Numerics & tiny helpers
# ─────────────────────────────────────────────────────────────

QZERO = Decimal("0")
HUND = Decimal("100")
D2 = Decimal("0.01")
D = Decimal

SCHOOL_TITLE = "ST.THERESIA OF AVILA GIRLS SECONDARY SCHOOL"


def _q2(x) -> Decimal:
    try:
        return Decimal(x or 0).quantize(D2)
    except Exception:
        return Decimal("0.00")


def _sex_of(stu: Student) -> str:
    g = (getattr(stu, "gender", "") or "").strip().lower()
    if g.startswith("m"):
        return "M"
    if g.startswith("f"):
        return "F"
    return "—"


def _has_field(model, field_name: str) -> bool:
    try:
        model._meta.get_field(field_name)
        return True
    except Exception:
        return False


def _entry_final_total(e) -> Optional[Decimal]:
    """
    Safely get a MarkEntry final/total numeric value across schema variants.
    Prefer callable final_total(); fall back to attributes.
    """
    try:
        ft_attr = getattr(e, "final_total", None)
        if callable(ft_attr):
            v = ft_attr()
            return None if v is None else Decimal(v)
        if ft_attr is not None:
            return Decimal(ft_attr)
    except Exception:
        pass
    try:
        return Decimal(getattr(e, "total", None) or 0)
    except Exception:
        return None


def _safe_reverse(name: str, *args, **kwargs) -> str:
    """Reverse with forgiving fallback to teachers: namespace if missing."""
    try:
        return reverse(name, *args, **kwargs)
    except NoReverseMatch:
        if ":" not in name:
            try:
                return reverse(f"teachers:{name}", *args, **kwargs)
            except NoReverseMatch:
                pass
    return "#"


# ─────────────────────────────────────────────────────────────
# Current context helpers
# ─────────────────────────────────────────────────────────────

def current_context() -> Tuple[Optional[AcademicSession], Optional[AcademicTerm], Optional[ExamType]]:
    s = AcademicSession.objects.filter(current=True).first()
    t = AcademicTerm.objects.filter(current=True).first()
    e = ExamType.objects.filter(current=True).first()
    return s, t, e


def _current_context_window():
    """
    Return (session, term, exam, chosen_window) preferring an open window.
    Fallback to latest window within current (session, term, exam).
    """
    session = AcademicSession.objects.filter(current=True).first()
    term = AcademicTerm.objects.filter(current=True).first()
    exam = ExamType.objects.filter(current=True).first()

    qs = ExamWindow.objects.all()
    if session:
        qs = qs.filter(session=session)
    if term:
        qs = qs.filter(term=term)
    if exam:
        qs = qs.filter(exam_type=exam)
    qs = qs.order_by("-open_from", "-created_at")

    chosen = next((w for w in qs if getattr(w, "is_open_now", False)), None)
    if not chosen:
        chosen = qs.first()
    return session, term, exam, chosen


# ─────────────────────────────────────────────────────────────
# Staff / assignment helpers
# ─────────────────────────────────────────────────────────────

def _resolve_staff_for(user) -> Optional[Staff]:
    """Return this account's Staff profile across common schemas."""
    if not getattr(user, "is_authenticated", False):
        return None

    # Direct FK on Staff
    try:
        if _has_field(Staff, "user"):
            st = Staff.objects.filter(user=user).first()
            if isinstance(st, Staff):
                return st
    except Exception:
        pass

    # Sometimes User has a .staff property
    direct = getattr(user, "staff", None)
    if isinstance(direct, Staff):
        return direct

    # Indirect profiles that wrap Staff
    for rel in ("teacheruser", "headteacheruser", "academicuser", "bursoruser", "secretaryuser"):
        obj = getattr(user, rel, None)
        if isinstance(obj, Staff):
            return obj
        st = getattr(obj, "staff", None) if obj else None
        if isinstance(st, Staff):
            return st
    return None


def _display_staff_name(staff: Optional[Staff], user: User) -> str:
    """Nicely formatted display name for a teacher."""
    if isinstance(staff, Staff):
        parts = [
            (getattr(staff, "firstname", "") or "").strip(),
            (getattr(staff, "middle_name", "") or "").strip(),
            (getattr(staff, "surname", "") or "").strip(),
        ]
        name = " ".join(p for p in parts if p).strip()
        if name:
            return name
        job = (getattr(staff, "job_title", "") or "").strip()
        if job:
            return job

    for attr in ("full_name", "name", "display_name"):
        v = getattr(user, attr, None)
        if v:
            v = str(v).strip()
            if v:
                return v

    gfn = getattr(user, "get_full_name", None)
    if callable(gfn):
        try:
            v = (gfn() or "").strip()
            if v:
                return v
        except Exception:
            pass

    first = (getattr(user, "first_name", "") or "").strip()
    last = (getattr(user, "last_name", "") or "").strip()
    nm = f"{first} {last}".strip()
    if nm:
        return nm

    ufn = getattr(user, "get_username", None)
    if callable(ufn):
        try:
            v = ufn()
            if v:
                return str(v)
        except Exception:
            pass
    return getattr(user, "username", "") or str(user)


def _teacher_assignments_for(user, *, window: ExamWindow | None = None):
    """Assignments for this teacher, without relying on fragile .for_user()."""
    base_mgr = TeachingAssignment.objects
    qs = base_mgr.active() if hasattr(base_mgr, "active") else base_mgr.all()

    filters = Q()
    # user FK path (only if field exists and points to auth user model)
    try:
        fld = TeachingAssignment._meta.get_field("user")
        if getattr(fld.remote_field, "model", None) == user.__class__:
            filters |= Q(user=user)
    except Exception:
        pass

    staff = _resolve_staff_for(user)
    if isinstance(staff, Staff):
        filters |= Q(staff=staff)

    if not filters.children:
        return TeachingAssignment.objects.none()

    qs = qs.filter(filters)
    if window and hasattr(qs, "for_window"):
        qs = qs.for_window(window)
    return qs.select_related("student_class", "subject")


def _my_assignments_qs(user):
    return _teacher_assignments_for(user).order_by("student_class__name", "subject__name")


def _entries_for_user(user):
    """Return MarkEntry queryset filtered for this teacher regardless of schema."""
    staff = _resolve_staff_for(user)
    qs = MarkEntry.objects.all()
    # Prefer MarkEntry.teacher FK (User or Staff)
    try:
        field = MarkEntry._meta.get_field("teacher")
        remote = getattr(field.remote_field, "model", None)
        if remote == user.__class__:
            return qs.filter(teacher=user)
        if isinstance(staff, Staff) and getattr(remote, "__name__", "") == "Staff":
            return qs.filter(teacher=staff)
    except Exception:
        pass
    # Legacy staff field
    if isinstance(staff, Staff):
        try:
            MarkEntry._meta.get_field("staff")
            return qs.filter(staff=staff)
        except Exception:
            pass
    return qs.none()


def _relevant_published_windows(user):
    """Published windows that intersect the teacher’s classes."""
    my_class_ids = list(
        _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
    )
    if not my_class_ids:
        return ExamWindow.objects.none()
    return (
        ExamWindow.objects.filter(status=WindowStatus.PUBLISHED)
        .filter(Q(classes__in=my_class_ids) | Q(classes__isnull=True))
        .distinct()
        .order_by("-open_from", "-created_at")
    )


# ─────────────────────────────────────────────────────────────
# Online presence (lightweight)
# ─────────────────────────────────────────────────────────────

class OnlinePresenceMixin:
    """Lightweight user online indicator via cache heartbeat."""
    presence_ttl = 300  # seconds

    def _presence_key(self, user: User) -> str:
        return f"online:u:{user.pk}"

    def _mark_online(self, user: User):
        if getattr(user, "is_authenticated", False):
            cache.set(self._presence_key(user), timezone.now().isoformat(), self.presence_ttl)

    def _is_online(self, user: User) -> bool:
        return cache.get(self._presence_key(user)) is not None

    def dispatch(self, request, *args, **kwargs):
        self._mark_online(request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        ctx["is_online"] = self._is_online(u)
        ctx["last_login"] = getattr(u, "last_login", None)
        return ctx


# ─────────────────────────────────────────────────────────────
# Access / Context mixins
# ─────────────────────────────────────────────────────────────

class TeacherRequiredMixin(UserPassesTestMixin):
    """
    Allow superusers, normal teachers with teaching assignments,
    or teachers who are class teachers for the current session/term.
    """
    def test_func(self):
        u = self.request.user
        if getattr(u, "is_superuser", False):
            return True

        if TeacherUser is not None:
            is_teacher = TeacherUser.objects.filter(pk=getattr(u, "pk", None)).exists()
        else:
            is_teacher = hasattr(u, "teacheruser")

        has_assignments = _my_assignments_qs(u).exists()

        current_session, current_term = get_current_session_term()
        is_class_teacher = class_teacher_assignments_for(
            u,
            session=current_session,
            term=current_term,
        ).exists()

        return is_teacher or has_assignments or is_class_teacher

    def handle_no_permission(self):
        messages.error(self.request, "Access denied: this account is not registered as a Teacher.")
        return redirect(_safe_reverse("home-index"))
    
    

class TeacherContextMixin(OnlinePresenceMixin):
    """Provide common teacher context (staff object, display name, class teacher data)."""

    @cached_property
    def staff(self) -> Optional[Staff]:
        return _resolve_staff_for(self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        user = self.request.user
        current_session, current_term = get_current_session_term()

        class_teacher_assignments = list(
            class_teacher_assignments_for(
                user,
                session=current_session,
                term=current_term,
            )
        )
        class_teacher_classes = list(
            class_teacher_classes_for(
                user,
                session=current_session,
                term=current_term,
            )
        )

        ctx.update(
            staff=self.staff,
            teacher_name=_display_staff_name(self.staff, user),
            current_session=current_session,
            current_term=current_term,
            is_class_teacher=bool(class_teacher_assignments),
            class_teacher_assignments=class_teacher_assignments,
            class_teacher_classes=class_teacher_classes,
        )
        return ctx
    
    
    
# ─────────────────────────────────────────────────────────────
# HOME
# ─────────────────────────────────────────────────────────────
class TeachersHomeView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, TemplateView):
    template_name = "teachers/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        now = timezone.now()

        session, term, exam, window = _current_context_window()
        entry_is_open = bool(window and getattr(window, "is_open_now", False))

        assign_qs = _teacher_assignments_for(user, window=window) if window else _my_assignments_qs(user)
        my_classes = assign_qs.values("student_class").distinct().count()
        my_subjects = assign_qs.values("subject").distinct().count()

        status_breakdown = {"draft": 0, "submitted": 0, "approved": 0, "rejected": 0}
        approved_in_window = 0
        pending_entries = 0

        entries = MarkEntry.objects.none()
        if window:
            entries = (
                _entries_for_user(user)
                .filter(window=window)
                .select_related("subject", "window__weighting")
                .prefetch_related("components", "window__weighting__components")
            )
            agg = entries.values("status").annotate(c=Count("id"))
            for row in agg:
                s = row["status"] or EntryStatus.DRAFT
                status_breakdown[s] = row["c"]
            approved_in_window = entries.filter(status=EntryStatus.APPROVED).count()
            pending_entries = entries.filter(status__in=[EntryStatus.DRAFT, EntryStatus.SUBMITTED]).count()

        sub_totals: Dict[str, float] = defaultdict(float)
        sub_counts: Dict[str, int] = defaultdict(int)
        for e in entries:
            ft = _entry_final_total(e)
            if ft is None:
                continue
            key = e.subject.name
            sub_totals[key] += float(ft)
            sub_counts[key] += 1

        subject_averages = [
            {"label": k, "value": round(sub_totals[k] / sub_counts[k], 2)}
            for k in sub_totals
            if sub_counts[k] > 0
        ][:6]

        upcoming = []
        if window and window.open_to and now < window.open_to:
            upcoming.append(
                {
                    "title": "Entry window closes",
                    "time_label": timezone.localtime(window.open_to).strftime("%b %d, %I:%M %p"),
                    "badge": "deadline",
                }
            )

        recent_activity = []
        acts = ResultActivity.objects.filter(actor=user).order_by("-created_at")[:8]
        for a in acts:
            recent_activity.append(
                {
                    "title": a.title,
                    "meta": getattr(a, "get_action_display", lambda: a.action or "")(),
                    "time_ago": timezone.localtime(a.created_at).strftime("%b %d, %H:%M"),
                }
            )

        rejected_count = entries.filter(status=EntryStatus.REJECTED).count() if window else 0

        current_published = []
        my_class_ids = list(
            _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
        )
        classes_by_id = {c.id: c for c in StudentClass.objects.filter(id__in=my_class_ids)}

        if session and term and exam:
            pub_qs = (
                ExamWindow.objects.filter(
                    session=session,
                    term=term,
                    exam_type=exam,
                    status=WindowStatus.PUBLISHED,
                )
                .order_by("-open_from", "-created_at")
            )
            for w in pub_qs:
                covered_ids = (
                    my_class_ids
                    if not w.classes.exists()
                    else [cid for cid in my_class_ids if w.classes.filter(id=cid).exists()]
                )
                with_results = set(
                    ResultAggregate.objects.filter(window=w, student__current_class_id__in=covered_ids)
                    .values_list("student__current_class_id", flat=True)
                    .distinct()
                )
                for cid in with_results:
                    c = classes_by_id.get(cid)
                    if not c:
                        continue
                    current_published.append(
                        {
                            "label": f"{w.name} • {c.name}",
                            "url": _safe_reverse(
                                "teachers:teacher_class_results",
                                kwargs={"window_id": w.id, "class_id": c.id},
                            ),
                        }
                    )

        # ── CLASS TEACHER DATA ─────────────────────────────
        current_session, current_term = get_current_session_term()
        class_teacher_cards = []
        class_teacher_history = []
        class_teacher_total_students = 0
        class_teacher_total_reports = 0
        class_teacher_total_submitted = 0

        ct_assignments = list(
            class_teacher_assignments_for(
                user,
                session=current_session,
                term=current_term,
            )
        )

        for ass in ct_assignments:
            klass = ass.student_class

            students_qs = students_for_class_teacher(
                user,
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
            submitted_count = reports_qs.filter(
                status=StudentClosingReport.Status.SUBMITTED
            ).count()
            draft_count = reports_qs.filter(
                status=StudentClosingReport.Status.DRAFT
            ).count()

            class_teacher_total_students += students_count
            class_teacher_total_reports += reports_count
            class_teacher_total_submitted += submitted_count

            class_teacher_cards.append(
                {
                    "class_id": klass.id,
                    "class_name": klass.name,
                    "students_count": students_count,
                    "reports_count": reports_count,
                    "submitted_count": submitted_count,
                    "draft_count": draft_count,
                    "students_url": _safe_reverse(
                        "teachers:class_teacher_students",
                        kwargs={"class_id": klass.id},
                    ),
                }
            )

        reports_history_qs = (
            class_teacher_reports_qs(
                user,
                session=current_session,
                term=current_term,
            )
            .select_related("student", "student_class")
            .order_by("-updated_at")[:8]
        )

        for report in reports_history_qs:
            student = report.student
            student_name = " ".join(
                [
                    str(getattr(student, "firstname", "") or "").strip(),
                    str(getattr(student, "middle_name", "") or "").strip(),
                    str(getattr(student, "surname", "") or "").strip(),
                ]
            ).strip() or f"Student #{student.id}"

            class_teacher_history.append(
                {
                    "student_name": student_name,
                    "class_name": getattr(report.student_class, "name", "—"),
                    "status": report.status,
                    "updated_at": report.updated_at,
                    "edit_url": _safe_reverse(
                        "teachers:class_teacher_student_information_edit",
                        kwargs={
                            "class_id": report.student_class_id,
                            "student_id": report.student_id,
                        },
                    ),
                }
            )

        ctx.update(
            current_session=session,
            current_term=term,
            current_exam=exam,
            exam_window=window,
            entry_is_open=entry_is_open,
            kpis={
                "my_classes": my_classes,
                "my_subjects": my_subjects,
                "pending_entries": pending_entries,
                "approved_in_window": approved_in_window,
            },
            status_breakdown=status_breakdown,
            subject_averages=subject_averages,
            upcoming=upcoming,
            recent_activity=recent_activity,
            rejected_count=rejected_count,
            current_published=current_published[:12],
            entry_link=_safe_reverse("teachers:entry-select"),

            # class teacher
            class_teacher_overview_url=_safe_reverse("teachers:class_teacher_overview"),
            class_teacher_cards=class_teacher_cards,
            class_teacher_history=class_teacher_history,
            class_teacher_totals={
                "classes": len(class_teacher_cards),
                "students": class_teacher_total_students,
                "reports": class_teacher_total_reports,
                "submitted": class_teacher_total_submitted,
            },
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# DASHBOARD
# ─────────────────────────────────────────────────────────────
class TeacherDashboardView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    template_name = "teachers/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user

        grouped: Dict[StudentClass, List[Subject]] = defaultdict(list)
        for ta in _my_assignments_qs(user):
            grouped[ta.student_class].append(ta.subject)

        assignments = [
            {"class": c, "subjects": subs}
            for c, subs in grouped.items()
        ]

        my_entries = _entries_for_user(user).values("status").annotate(n=Count("id"))
        status_map = {
            row["status"] or EntryStatus.DRAFT: row["n"]
            for row in my_entries
        }

        entry_kpi = {
            "draft": status_map.get(EntryStatus.DRAFT, 0),
            "submitted": status_map.get(EntryStatus.SUBMITTED, 0),
            "approved": status_map.get(EntryStatus.APPROVED, 0),
            "rejected": status_map.get(EntryStatus.REJECTED, 0),
        }

        windows = list(_relevant_published_windows(user)[:12])

        class_teacher_assignments = ctx.get("class_teacher_assignments", [])
        class_teacher_links = [
            {
                "assignment": ass,
                "student_class": ass.student_class,
                "url": _safe_reverse(
                    "teachers:class_teacher_students",
                    kwargs={"class_id": ass.student_class_id},
                ),
            }
            for ass in class_teacher_assignments
        ]

        ctx.update(
            assignments=assignments,
            windows=windows,
            entry_kpi=entry_kpi,
            class_teacher_links=class_teacher_links,
            class_teacher_overview_url=_safe_reverse(
                "teachers:class_teacher_overview"
            ),
            profile_url=_safe_reverse("teachers:teacher_profile"),
            results_url=_safe_reverse(
                "teachers:teacher_class_results",
                kwargs={"window_id": 0, "class_id": 0},
            ),
            assignments_url=_safe_reverse("teachers:teacher_assignments"),
        )
        return ctx

# ─────────────────────────────────────────────────────────────
# ASSIGNMENTS
# ─────────────────────────────────────────────────────────────

class MyAssignmentsView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, ListView):
    """Paginated list of the teacher's current assignments with basic filtering."""
    template_name = "teachers/assignments.html"
    context_object_name = "assignments"
    paginate_by = 40

    def get_queryset(self):
        u = self.request.user
        qs = (
            _my_assignments_qs(u)
            .select_related("staff", "user", "student_class", "subject", "session", "term")
            .order_by("student_class__name", "subject__name", "staff__surname", "staff__firstname")
        )

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        active = self.request.GET.get("active")

        if class_id:
            qs = qs.filter(student_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)
        if active in ("true", "false"):
            qs = qs.filter(active=(active == "true"))

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        base_qs = self.object_list
        class_ids = base_qs.values_list("student_class_id", flat=True).distinct()
        subject_ids = base_qs.values_list("subject_id", flat=True).distinct()
        ctx["classes"] = StudentClass.objects.filter(id__in=class_ids).order_by("name")
        ctx["subjects"] = Subject.objects.filter(id__in=subject_ids).order_by("name")
        return ctx


# ─────────────────────────────────────────────────────────────
# REJECTED LIST
# ─────────────────────────────────────────────────────────────

class TeacherRejectedListView(LoginRequiredMixin, TemplateView):
    template_name = "teachers/rejected_list.html"

    def _teacher_filter_kwargs(self):
        """Return a filter mapping for MarkEntry.teacher (User vs Staff FK)."""
        try:
            tf = MarkEntry._meta.get_field("teacher")
        except Exception:
            tf = None
        if not tf:
            return {}
        remote = getattr(tf.remote_field, "model", None)
        if remote and remote.__name__.lower() == "staff":
            staff = _resolve_staff_for(self.request.user)
            return {"teacher": staff} if staff else {"teacher__isnull": True}
        return {"teacher": self.request.user}

    def get_queryset(self):
        qs = (
            MarkEntry.objects.select_related("window", "subject", "student", "student__current_class")
            .filter(status=EntryStatus.REJECTED)
        )
        if not (self.request.user.is_superuser or user_is_academic_master(self.request.user)):
            qs = qs.filter(window__status__in=[WindowStatus.OPEN, WindowStatus.CLOSED]).filter(
                **self._teacher_filter_kwargs()
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        groups = {}  # key: (window_id, class_id, subject_id)
        for me in self.get_queryset():
            sclass = getattr(me.student, "current_class", None)
            if not sclass:
                continue
            key = (me.window_id, sclass.id, me.subject_id)
            if key not in groups:
                groups[key] = {
                    "window": me.window,
                    "student_class": sclass,
                    "subject": me.subject,
                    "count": 0,
                    "url": reverse("teachers:entry-grid", args=[me.window_id, sclass.id, me.subject_id])
                    + f"?only=rejected&subjects={me.subject_id}",
                }
            groups[key]["count"] += 1
        ctx["groups"] = sorted(
            groups.values(),
            key=lambda x: (
                x["window"].open_from or x["window"].created_at,
                x["student_class"].name,
                x["subject"].name,
            ),
            reverse=True,
        )
        return ctx




# ─────────────────────────────────────────────────────────────
# WINDOWS (list + detail)
# ─────────────────────────────────────────────────────────────

class TeacherWindowsView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, ListView):
    """List of exam windows that intersect this teacher's classes."""
    template_name = "teachers/windows.html"
    context_object_name = "windows"

    def get_queryset(self):
        user = self.request.user
        my_class_ids = list(
            _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
        )
        if not my_class_ids:
            return ExamWindow.objects.none()

        status = self.request.GET.get("status")
        qs = (
            ExamWindow.objects.filter(Q(classes__in=my_class_ids) | Q(classes__isnull=True))
            .distinct()
            .order_by("-open_from", "-created_at")
        )
        if status:
            qs = qs.filter(status=status)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user

        my_class_ids = list(
            _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
        )
        classes_by_id = {c.id: c for c in StudentClass.objects.filter(id__in=my_class_ids)}

        window_rows = []
        for w in ctx["windows"]:
            if w.classes.exists():
                covered_ids = [cid for cid in my_class_ids if w.classes.filter(id=cid).exists()]
            else:
                covered_ids = my_class_ids[:]

            result_links = []
            if w.status == WindowStatus.PUBLISHED and covered_ids:
                with_results = set(
                    ResultAggregate.objects.filter(window=w, student__current_class_id__in=covered_ids)
                    .values_list("student__current_class_id", flat=True)
                    .distinct()
                )
                for cid in covered_ids:
                    if cid in with_results and cid in classes_by_id:
                        c = classes_by_id[cid]
                        result_links.append(
                            {
                                "id": c.id,
                                "name": c.name,
                                "url": _safe_reverse(
                                    "teachers:teacher_class_results",
                                    kwargs={"window_id": w.id, "class_id": c.id},
                                ),
                            }
                        )

            window_rows.append(
                {
                    "w": w,
                    "can_enter": (w.status == WindowStatus.OPEN),
                    "entry_url": _safe_reverse("teachers:entry-select") + f"?window={w.id}",
                    "result_links": result_links,
                }
            )

        ctx["window_rows"] = window_rows
        ctx["has_any_results"] = any(r["result_links"] for r in window_rows)
        return ctx


class TeacherWindowDetailView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, TemplateView):
    """Detail summary and progress for a single window across the teacher's classes."""
    template_name = "teachers/window_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        win_id = self.kwargs.get("pk") or self.kwargs.get("window_id")
        window = get_object_or_404(ExamWindow, pk=win_id)

        my_class_ids = list(
            _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
        )
        if not my_class_ids:
            raise Http404()

        if window.classes.exists():
            class_ids = [cid for cid in my_class_ids if window.classes.filter(id=cid).exists()]
        else:
            class_ids = my_class_ids

        classes = list(StudentClass.objects.filter(id__in=class_ids).order_by("name"))

        entries = _entries_for_user(user).filter(window=window, student__current_class_id__in=class_ids)
        progress = {
            "draft": entries.filter(status=EntryStatus.DRAFT).count(),
            "submitted": entries.filter(status=EntryStatus.SUBMITTED).count(),
            "approved": entries.filter(status=EntryStatus.APPROVED).count(),
            "rejected": entries.filter(status=EntryStatus.REJECTED).count(),
        }

        classes_with_results = set(
            ResultAggregate.objects.filter(window=window, student__current_class_id__in=class_ids)
            .values_list("student__current_class_id", flat=True)
            .distinct()
        )

        class_result_links = [
            {
                "id": c.id,
                "name": c.name,
                "url": _safe_reverse(
                    "teachers:teacher_class_results",
                    kwargs={"window_id": window.id, "class_id": c.id},
                ),
            }
            for c in classes
            if c.id in classes_with_results
        ]

        ctx.update(
            window=window,
            classes=classes,
            progress=progress,
            can_enter=(window.status == WindowStatus.OPEN),
            entry_url=_safe_reverse("teachers:entry-select") + f"?window={window.id}",
            can_results=(window.status == WindowStatus.PUBLISHED and bool(class_result_links)),
            class_result_links=class_result_links,
            classes_with_results_ids=list(classes_with_results),
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# SUBJECTS API (for entry)
# ─────────────────────────────────────────────────────────────

class EntrySubjectsAPIView(LoginRequiredMixin, View):
    """
    Returns HTML for the subjects checklist given:
      - ?window=<id>
      - ?class=<id>  (also accepts ?student_class=<id>)
      - ?mode=regular|rejected
    """
    def get(self, request, *args, **kwargs):
        win_id = request.GET.get("window")
        cls_id = request.GET.get("class") or request.GET.get("student_class")
        mode = (request.GET.get("mode") or "regular").lower()

        if not (win_id and cls_id):
            return JsonResponse({"ok": False, "error": "Missing window/class."}, status=400)

        try:
            window = ExamWindow.objects.get(pk=int(win_id))
            sclass = StudentClass.objects.get(pk=int(cls_id))
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid window/class."}, status=400)

        # Base subjects the user is allowed to see for this class + window
        if user_is_academic_master(request.user):
            base_qs = Subject.objects.all()
            if window.subjects.exists():
                base_qs = base_qs.filter(id__in=window.subjects.values_list("id", flat=True))
        else:
            ta_qs = _teacher_assignments_for(request.user, window=window).filter(student_class=sclass)
            base_ids = ta_qs.values_list("subject_id", flat=True)
            base_qs = Subject.objects.filter(id__in=base_ids)
            if window.subjects.exists():
                base_qs = base_qs.filter(id__in=window.subjects.values_list("id", flat=True))

        base_qs = base_qs.order_by("name")

        # If "rejected" mode, narrow to subjects that actually have rejections
        if mode == "rejected":
            mine = _entries_for_user(request.user).filter(
                window=window, student__current_class=sclass, status__iexact=EntryStatus.REJECTED
            )
            counts = {row["subject_id"]: row["n"] for row in mine.values("subject_id").annotate(n=Count("id"))}
            subj_list = [(s, counts.get(s.id, 0)) for s in base_qs if counts.get(s.id)]
        else:
            subj_list = [(s, None) for s in base_qs]

        html = render_to_string("teachers/_subject_checklist.html", {"mode": mode, "subjects_with_counts": subj_list}, request=request)
        return JsonResponse({"ok": True, "html": html, "mode": mode, "count": len(subj_list)})


# ─────────────────────────────────────────────────────────────
# MARK ENTRY (select → grid) with schema-safe fallbacks
# ─────────────────────────────────────────────────────────────

def _student_name_order_fields() -> List[str]:
    """Return the best set of Student name fields to order by (schema-agnostic)."""
    fields = []
    for f in ("surname", "lastname", "last_name", "firstname", "first_name", "middle_name"):
        if _has_field(Student, f):
            fields.append(f)
    return fields or ["id"]

def _student_display_name(stu: Student) -> str:
    parts = [
        getattr(stu, "surname", getattr(stu, "last_name", "")) or "",
        getattr(stu, "firstname", getattr(stu, "first_name", "")) or "",
        getattr(stu, "middle_name", "") or "",
    ]
    name = " ".join([p for p in parts if p]).strip()
    return name or str(stu)


class TeacherMarkEntrySelectView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, FormView):
    form_class = MarkEntrySelectForm
    template_name = "teachers/entry_select.html"

    def get(self, request, *args, **kwargs):
        form = self.form_class(user=request.user, data=request.GET or None)
        return render(request, self.template_name, {"form": form})

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["user"] = self.request.user
        return kw

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.user = self.request.user
        return form

    def form_invalid(self, form):
        messages.error(self.request, "Please fix the errors below.")
        return super().form_invalid(form)

    def form_valid(self, form):
        window = form.cleaned_data["window"]
        sclass = form.cleaned_data["student_class"]
        subjects = list(form.cleaned_data["subjects"])
        if not subjects:
            form.add_error("subjects", "Pick at least one subject.")
            return self.form_invalid(form)

        first = subjects[0]
        ids = ",".join(str(s.id) for s in subjects)

        url = (
            _safe_reverse("teachers:entry-grid", kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": first.id})
            + f"?subjects={ids}"
        )

        only = (self.request.POST.get("only") or self.request.GET.get("only") or "").lower()
        if only == "rejected":
            url += "&only=rejected"
        return redirect(url)


# ─────────────────────────────────────────────────────────────
# TEACHER MARK ENTRY • GRID (schema-safe, with robust fallbacks)
# ─────────────────────────────────────────────────────────────
from django.core.exceptions import FieldError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib import messages

class TeacherMarkEntryGridView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, View):
    """
    Spreadsheet-like bulk entry grid for a single (window, class, subject).

    Safe across Student schemas: uses firstname/middle_name/surname when present,
    never references first_name/last_name unless your model has them.
    """
    template_name = "teachers/entry_grid.html"

    # ---------- schema-safe student helpers ----------
    def _student_display_name(self, stu: Student) -> str:
        first  = (getattr(stu, "firstname", None) or getattr(stu, "first_name", None) or "") or ""
        middle = (getattr(stu, "middle_name", "") or "")
        last   = (getattr(stu, "surname", None) or getattr(stu, "last_name", None) or "") or ""
        parts = [p.strip() for p in (first, middle, last) if p and p.strip()]
        return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"

    def _order_fields_for_student(self) -> list[str]:
        candidates = ["surname", "last_name", "lastname", "firstname", "first_name", "middle_name"]
        out = [f for f in candidates if _has_field(Student, f)]
        return out or ["id"]

    def _ensure_student_labels(self, rows: list[dict]) -> list[dict]:
        if not rows:
            return rows
        ids = []
        for r in rows:
            sid = r.get("student_id") or (getattr(r.get("student", None), "id", None))
            if sid and sid not in ids:
                ids.append(sid)
        labels = {}
        if ids:
            for s in Student.objects.filter(id__in=ids):
                labels[s.id] = self._student_display_name(s)
        for r in rows:
            sid = r.get("student_id")
            if not r.get("student_label"):
                r["student_label"] = labels.get(sid, f"Student #{sid or ''}")
        return rows

    def _fallback_mark_entry_initial(
        self, *, window: ExamWindow, sclass: StudentClass, subject: Subject, only_rejected: bool = False
    ) -> list[dict]:
        students = (
            Student.objects
            .filter(current_class=sclass, current_status="active")
            .order_by(*self._order_fields_for_student())
        )

        qs = MarkEntry.objects.filter(window=window, subject=subject, student__in=students)
        if only_rejected:
            qs = qs.filter(status=EntryStatus.REJECTED)

        by_sid = {e.student_id: e for e in qs.only("id", "student_id", "raw_total", "absent", "excused", "status")}
        rows = []
        for stu in students:
            e = by_sid.get(stu.id)
            if only_rejected and not e:
                continue
            rows.append({
                "entry_id":      getattr(e, "id", None),
                "student_id":    stu.id,
                "student_label": self._student_display_name(stu),
                "raw_total":     getattr(e, "raw_total", None),
                "absent":        bool(getattr(e, "absent", False)) if e else False,
                "excused":       bool(getattr(e, "excused", False)) if e else False,
            })
        return rows

    def _initial_rows_safe(self, request, *, window, sclass, subject, only_rejected: bool):
        """
        Try the project-specific builders first; fall back to our robust builder
        if they raise FieldError or any other incompatibility.
        """
        try:
            if only_rejected:
                rows = build_rejected_initial(user=request.user, window=window, student_class=sclass, subject=subject)
            else:
                rows = build_mark_entry_initial(window=window, student_class=sclass, subject=subject)
            return self._ensure_student_labels(rows)
        except FieldError:
            return self._fallback_mark_entry_initial(window=window, sclass=sclass, subject=subject, only_rejected=only_rejected)
        except Exception:
            return self._fallback_mark_entry_initial(window=window, sclass=sclass, subject=subject, only_rejected=only_rejected)

    # ---------- guards / helpers ----------
    def _window_covers(self, window: ExamWindow, sclass: StudentClass, subject: Subject) -> bool:
        if hasattr(window, "covers_class") and hasattr(window, "covers_subject"):
            return window.covers_class(sclass) and window.covers_subject(subject)
        cls_ok = (not window.classes.exists()) or window.classes.filter(pk=sclass.pk).exists()
        sub_ok = (not window.subjects.exists()) or window.subjects.filter(pk=subject.pk).exists()
        return cls_ok and sub_ok

    def _load_context(self, request, window_id: int, class_id: int, subject_id: int, *, allow_closed: bool = False):
        window = get_object_or_404(ExamWindow, pk=window_id)
        sclass = get_object_or_404(StudentClass, pk=class_id)
        subject = get_object_or_404(Subject, pk=subject_id)

        if not self._window_covers(window, sclass, subject):
            raise Http404("Selected combination is not covered by this window.")

        if not allow_closed and window.status != WindowStatus.OPEN and not user_is_academic_master(request.user):
            messages.error(request, "This exam window is not open for entry.")
            raise Http404()

        if not user_is_academic_master(request.user):
            ta_qs = _teacher_assignments_for(request.user, window=window)
            ok = ta_qs.filter(student_class=sclass, subject=subject).exists()
            if not ok:
                messages.error(request, "You are not assigned to this class/subject.")
                raise Http404()

        return window, sclass, subject

    def _selected_subjects(self, request, window: ExamWindow, sclass: StudentClass):
        raw = (request.GET.get("subjects") or request.POST.get("subjects") or "").strip()
        ids = [int(x) for x in raw.split(",") if x.isdigit()]
        if not ids:
            return []
        qs = Subject.objects.filter(id__in=ids)
        if window.subjects.exists():
            qs = qs.filter(id__in=window.subjects.values_list("id", flat=True))
        if not user_is_academic_master(request.user):
            ta_qs = _teacher_assignments_for(request.user, window=window)
            qs = qs.filter(id__in=ta_qs.filter(student_class=sclass).values_list("subject_id", flat=True))
        return list(qs.order_by("name"))

    def _build_nav(self, request, window, sclass, current_subject, *, only_rejected: bool):
        subjects = self._selected_subjects(request, window, sclass) or [current_subject]
        ids_param = ",".join(str(s.id) for s in subjects)

        nav = []
        cur_idx = 0
        for i, s in enumerate(subjects):
            url = (
                _safe_reverse("teachers:entry-grid",
                              kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": s.id})
                + f"?subjects={ids_param}"
            )
            if only_rejected:
                url += "&only=rejected"
            nav.append({"id": s.id, "name": s.name, "url": url, "active": s.id == current_subject.id})
            if s.id == current_subject.id:
                cur_idx = i

        prev_url = nav[cur_idx - 1]["url"] if cur_idx > 0 else None
        next_url = nav[cur_idx + 1]["url"] if cur_idx < len(nav) - 1 else None
        return nav, prev_url, next_url, ids_param

    def _row_meta(self, *, window: ExamWindow, sclass: StudentClass, subject: Subject, student_ids: list[int]):
        existing = (
            MarkEntry.objects
            .filter(window=window, subject=subject, student_id__in=student_ids)
            .only("id", "student_id", "status")
        )
        return {
            e.student_id: {
                "entry_id": e.id,
                "status": (e.status or EntryStatus.DRAFT),
                "approved": (e.status == EntryStatus.APPROVED),
            }
            for e in existing
        }

    # ---------- HTTP ----------
    def get(self, request, window_id: int, class_id: int, subject_id: int):
        only_rejected = (request.GET.get("only", "") or "").lower() == "rejected"
        window, sclass, subject = self._load_context(request, window_id, class_id, subject_id, allow_closed=only_rejected)

        nav, prev_url, next_url, ids_param = self._build_nav(request, window, sclass, subject, only_rejected=only_rejected)

        initial_rows = self._initial_rows_safe(request, window=window, sclass=sclass, subject=subject, only_rejected=only_rejected)
        FormSet = RejectedFormSet if only_rejected else MarkEntryFormSet
        formset = FormSet(initial=initial_rows)

        row_meta = self._row_meta(window=window, sclass=sclass, subject=subject,
                                  student_ids=[r["student_id"] for r in initial_rows])

        rejected_count = MarkEntry.objects.filter(
            window=window, subject=subject, student__current_class=sclass, status=EntryStatus.REJECTED
        ).count()

        ctx = {
            "window": window,
            "student_class": sclass,
            "subject": subject,
            "formset": formset,
            "Subject": Subject,
            "subject_nav": nav,
            "prev_url": prev_url,
            "next_url": next_url,
            "subjects_param": ids_param,
            "selected_count": len(nav),
            "row_meta_json": json.dumps(row_meta),
            "rejected_count": rejected_count,
            "only_rejected": only_rejected,
            "is_master": user_is_academic_master(request.user),
        }
        return render(request, self.template_name, ctx)

    def post(self, request, window_id: int, class_id: int, subject_id: int):
        only_rejected = (request.GET.get("only", "") or "").lower() == "rejected"
        window, sclass, subject = self._load_context(request, window_id, class_id, subject_id, allow_closed=only_rejected)

        nav, prev_url, next_url, ids_param = self._build_nav(request, window, sclass, subject, only_rejected=only_rejected)

        # Use safe initial so names stay visible on validation errors
        base_initial = self._initial_rows_safe(request, window=window, sclass=sclass, subject=subject, only_rejected=only_rejected)
        FormSet = RejectedFormSet if only_rejected else MarkEntryFormSet
        formset = FormSet(request.POST, initial=base_initial)

        if not formset.is_valid():
            row_meta = self._row_meta(window=window, sclass=sclass, subject=subject,
                                      student_ids=[r["student_id"] for r in base_initial])
            ctx = {
                "window": window,
                "student_class": sclass,
                "subject": subject,
                "formset": formset,
                "Subject": Subject,
                "subject_nav": nav,
                "prev_url": prev_url,
                "next_url": next_url,
                "subjects_param": ids_param,
                "selected_count": len(nav),
                "row_meta_json": json.dumps(row_meta),
                "only_rejected": only_rejected,
                "is_master": user_is_academic_master(request.user),
            }
            return render(request, self.template_name, ctx)

        # Persist
        if only_rejected:
            formset.save(window=window, subject=subject, user=request.user, reset_to=EntryStatus.DRAFT)
        else:
            formset.save(window=window, subject=subject, user=request.user)

        # Submit vs Save
        is_submit = ("submit" in request.POST) or ("submit_next" in request.POST)
        if is_submit:
            qs = _entries_for_user(request.user).filter(window=window, subject=subject, student__current_class=sclass)
            if only_rejected:
                qs = qs.filter(status__in=[EntryStatus.DRAFT, EntryStatus.REJECTED])
            with transaction.atomic():
                qs.update(status=EntryStatus.SUBMITTED)
            messages.success(request, "Marks submitted for approval.")
            log_activity(request.user, "submit", f"Submitted marks · {subject.name} · {sclass.name}", meta=f"Window: {window.name}")
        else:
            if not only_rejected:
                MarkEntry.objects.filter(
                    window=window, subject=subject, student__current_class=sclass, status=EntryStatus.REJECTED
                ).update(status=EntryStatus.DRAFT)
            messages.success(request, "Draft saved.")
            log_activity(request.user, "draft", f"Saved draft · {subject.name} · {sclass.name}", meta=f"Window: {window.name}")

        if (("save_next" in request.POST) or ("submit_next" in request.POST)) and next_url:
            return redirect(next_url)

        here = (
            _safe_reverse("teachers:entry-grid",
                          kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": subject.id})
            + f"?subjects={ids_param}"
            + ("&only=rejected" if only_rejected else "")
        )
        return redirect(here)


# ─────────────────────────────────────────────────────────────
# PROFILE (photo upload optional, field autodetected)
# ─────────────────────────────────────────────────────────────

def _staff_image_field_name() -> Optional[str]:
    """Return best-guess image field name on Staff, or None if not present."""
    for name in ["passport_photo", "profile_picture", "photo", "avatar", "image", "passport", "picture", "pic"]:
        if _has_field(Staff, name):
            return name
    return None


IMAGE_FIELD_NAME = _staff_image_field_name()


class TeacherProfileView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, TemplateView):
    """Teacher profile with summary stats and optional profile photo upload."""
    template_name = "teachers/teachers_profile.html"

    @cached_property
    def assign_qs(self):
        return _my_assignments_qs(self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user

        staff = self.staff or getattr(self.assign_qs.select_related("staff").first(), "staff", None)

        ctx.update(
            user_obj=user,
            staff=staff,
            class_count=self.assign_qs.values("student_class").distinct().count(),
            subject_count=self.assign_qs.values("subject").distinct().count(),
            recent_windows=list(_relevant_published_windows(user)[:5]),
            photo_field=IMAGE_FIELD_NAME,
            profile_form=(ProfilePhotoForm(instance=staff) if (staff and IMAGE_FIELD_NAME) else None),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        user = request.user
        staff = _resolve_staff_for(user)
        if not staff:
            messages.error(request, "No Staff profile found for this account.")
            return redirect(_safe_reverse("teachers:teacher_profile"))

        if not IMAGE_FIELD_NAME:
            messages.error(request, "Profile photo field is not configured on Staff model.")
            return redirect(_safe_reverse("teachers:teacher_profile"))

        form = ProfilePhotoForm(request.POST, request.FILES, instance=staff)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile photo updated.")
        else:
            messages.error(request, "Please select a valid image file.")
        return redirect(_safe_reverse("teachers:teacher_profile"))






# ─────────────────────────────────────────────────────────────
# Modern results helpers for Teachers app
# ─────────────────────────────────────────────────────────────

def _q1(x) -> Decimal:
    try:
        return Decimal(x or 0).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.0")


def _q0(x) -> Decimal:
    try:
        return Decimal(x or 0).quantize(Decimal("0"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0")


def _student_name_parts(stu: Student) -> tuple[str, str, str]:
    first = (
        getattr(stu, "firstname", None)
        or getattr(stu, "first_name", None)
        or ""
    )
    middle = getattr(stu, "middle_name", None) or ""
    last = (
        getattr(stu, "surname", None)
        or getattr(stu, "last_name", None)
        or ""
    )
    return str(first).strip(), str(middle).strip(), str(last).strip()


def _student_full_name(stu: Student) -> str:
    first, middle, last = _student_name_parts(stu)
    parts = [p for p in (first, middle, last) if p]
    return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"


def _student_order_fields(prefix: str = "") -> list[str]:
    fields = []
    for f in ("surname", "last_name", "firstname", "first_name", "middle_name"):
        if _has_field(Student, f):
            fields.append(f"{prefix}{f}")
    return fields or [f"{prefix}id"]


def _pass_letters() -> tuple[str, ...]:
    return ("A", "B", "C", "D")


def _result_status_label(letter: str) -> str:
    return {
        "A": "Excellent",
        "B": "Very Good",
        "C": "Good",
        "D": "Satisfactory",
        "E": "Weak",
        "F": "Fail",
    }.get((letter or "").upper(), "")


def _teacher_visible_class_ids(user) -> list[int]:
    ids = set(
        _my_assignments_qs(user).values_list("student_class_id", flat=True).distinct()
    )

    try:
        session, term = get_current_session_term()
        ids.update(
            class_teacher_classes_for(
                user,
                session=session,
                term=term,
            ).values_list("id", flat=True)
        )
    except Exception:
        pass

    return sorted(int(x) for x in ids if x)


def _teacher_can_view_class(user, sclass: StudentClass) -> bool:
    if getattr(user, "is_superuser", False) or user_is_academic_master(user):
        return True
    return sclass.id in _teacher_visible_class_ids(user)


def _first_url(*names: str, kwargs: Optional[dict] = None) -> str:
    for name in names:
        url = _safe_reverse(name, kwargs=kwargs or {})
        if url and url != "#":
            return url
    return "#"


TEACHER_CT_ASSIGN_SESSION_FIELD = (
    "academic_session"
    if _has_field(ClassTeacherAssignment, "academic_session")
    else ("session" if _has_field(ClassTeacherAssignment, "session") else None)
)

TEACHER_CT_ASSIGN_TERM_FIELD = (
    "academic_term"
    if _has_field(ClassTeacherAssignment, "academic_term")
    else ("term" if _has_field(ClassTeacherAssignment, "term") else None)
)

TEACHER_CT_ASSIGN_ACTIVE_FIELD = (
    "is_active"
    if _has_field(ClassTeacherAssignment, "is_active")
    else ("active" if _has_field(ClassTeacherAssignment, "active") else None)
)


def _class_teacher_for_window_class(window: ExamWindow, student_class: StudentClass):
    qs = ClassTeacherAssignment.objects.select_related("staff", "student_class")

    if TEACHER_CT_ASSIGN_SESSION_FIELD and getattr(window, "session_id", None):
        qs = qs.filter(**{f"{TEACHER_CT_ASSIGN_SESSION_FIELD}_id": window.session_id})

    if TEACHER_CT_ASSIGN_TERM_FIELD and getattr(window, "term_id", None):
        qs = qs.filter(**{f"{TEACHER_CT_ASSIGN_TERM_FIELD}_id": window.term_id})

    if TEACHER_CT_ASSIGN_ACTIVE_FIELD:
        qs = qs.filter(**{TEACHER_CT_ASSIGN_ACTIVE_FIELD: True})

    return qs.filter(student_class=student_class).first()


def _teacher_results_index_url() -> str:
    return _first_url(
        "teachers:results-index",
        "teachers:teacher_results_index",
        "teachers:results_index",
    )


def _teacher_combined_index_url() -> str:
    return _first_url(
        "teachers:teacher_combined_results",
        "teachers:combined-index",
        "teachers:combined_results_index",
        "teachers:teacher_combined_index",
    )


def _teacher_grade_scale(session=None, term=None):
    qs = GradeScale.objects.all()

    if session and _has_field(GradeScale, "session"):
        qs = qs.filter(Q(session=session) | Q(session__isnull=True))

    if term and _has_field(GradeScale, "term"):
        qs = qs.filter(Q(term=term) | Q(term__isnull=True))

    try:
        return qs.order_by("-is_default", "-id").first()
    except Exception:
        return qs.first()




# ─────────────────────────────────────────────────────────────
# RESULTS INDICES (published + combined) • MODERNIZED
# ─────────────────────────────────────────────────────────────

class TeachersResultsIndexView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    """
    Modern published-results index for teachers.
    Teacher sees only classes they teach or classes they are assigned as class teacher.
    """
    template_name = "teachers/results_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        user = self.request.user
        session, term, exam, current_window = _current_context_window()
        q = (self.request.GET.get("q") or "").strip()
        current_only = (self.request.GET.get("current") or "").strip() == "1"

        visible_class_ids = _teacher_visible_class_ids(user)
        visible_classes = list(
            StudentClass.objects.filter(id__in=visible_class_ids).order_by("name")
        )

        published_qs = (
            ResultAggregate.objects.select_related(
                "window",
                "student__current_class",
                "window__exam_type",
                "window__session",
                "window__term",
            )
            .filter(
                window__status=WindowStatus.PUBLISHED,
                student__current_class_id__in=visible_class_ids,
            )
        )

        if current_only and current_window:
            published_qs = published_qs.filter(window=current_window)

        if q:
            published_qs = published_qs.filter(
                Q(window__name__icontains=q)
                | Q(window__exam_type__name__icontains=q)
                | Q(window__session__name__icontains=q)
                | Q(window__term__name__icontains=q)
                | Q(student__current_class__name__icontains=q)
            )

        published_rows = (
            published_qs.values(
                "window_id",
                "window__name",
                "window__exam_type__name",
                "window__session__name",
                "window__term__name",
                "student__current_class_id",
                "student__current_class__name",
            )
            .annotate(
                n=Count("id"),
                avg=Avg("overall_average"),
            )
            .order_by("-window_id", "student__current_class__name")
        )

        groups_map: Dict[int, dict] = {}
        overall_avg_pool: List[Decimal] = []
        total_result_rows = 0
        total_class_rows = 0

        for row in published_rows:
            group = groups_map.setdefault(
                row["window_id"],
                {
                    "window_id": row["window_id"],
                    "window_name": row["window__name"],
                    "exam_type": row["window__exam_type__name"],
                    "session_name": row["window__session__name"],
                    "term_name": row["window__term__name"],
                    "is_current": bool(
                        current_window and current_window.id == row["window_id"]
                    ),
                    "classes": [],
                    "_avg_pool": [],
                    "results_count": 0,
                },
            )

            class_avg = Decimal(str(row["avg"] or 0))
            group["_avg_pool"].append(class_avg)
            group["results_count"] += row["n"]
            total_result_rows += row["n"]
            total_class_rows += 1
            overall_avg_pool.append(class_avg)

            group["classes"].append(
                {
                    "class_id": row["student__current_class_id"],
                    "class_name": row["student__current_class__name"],
                    "count": row["n"],
                    "avg": float(class_avg),
                    "view_url": _safe_reverse(
                        "teachers:teacher_class_results",
                        kwargs={
                            "window_id": row["window_id"],
                            "class_id": row["student__current_class_id"],
                        },
                    ),
                }
            )

        groups = []
        for group in groups_map.values():
            avg_pool = group.pop("_avg_pool", [])
            group["window_average"] = (
                _q1(sum(avg_pool, Decimal("0")) / Decimal(len(avg_pool)))
                if avg_pool
                else Decimal("0.0")
            )
            groups.append(group)

        pending_classes = []
        approved_in_window = 0
        rejected_in_window = 0
        submitted_in_window = 0

        if current_window:
            current_entries = _entries_for_user(user).filter(
                window=current_window,
                student__current_class_id__in=visible_class_ids,
            )

            approved_in_window = current_entries.filter(
                status=EntryStatus.APPROVED
            ).count()
            rejected_in_window = current_entries.filter(
                status=EntryStatus.REJECTED
            ).count()
            submitted_in_window = current_entries.filter(
                status=EntryStatus.SUBMITTED
            ).count()

            stats = (
                current_entries.values(
                    "student__current_class_id",
                    "student__current_class__name",
                )
                .annotate(
                    submitted=Count("id", filter=Q(status=EntryStatus.SUBMITTED)),
                    approved=Count("id", filter=Q(status=EntryStatus.APPROVED)),
                    rejected=Count("id", filter=Q(status=EntryStatus.REJECTED)),
                    draft=Count("id", filter=Q(status=EntryStatus.DRAFT)),
                )
                .order_by("student__current_class__name")
            )

            for row in stats:
                pending_classes.append(
                    {
                        "class_id": row["student__current_class_id"],
                        "class_name": row["student__current_class__name"],
                        "submitted": row["submitted"],
                        "approved": row["approved"],
                        "rejected": row["rejected"],
                        "draft": row["draft"],
                        "entry_url": _safe_reverse("teachers:entry-select")
                        + f"?window={current_window.id}&student_class={row['student__current_class_id']}",
                    }
                )

        combined_schemes_count = (
            CrossWindowScheme.objects.filter(is_active=True)
            .filter(
                Q(student_class__isnull=True)
                | Q(student_class_id__in=visible_class_ids)
            )
            .count()
        )

        overall_average = (
            _q1(sum(overall_avg_pool, Decimal("0")) / Decimal(len(overall_avg_pool)))
            if overall_avg_pool
            else Decimal("0.0")
        )

        ctx.update(
            groups=groups,
            groups_map=groups_map,
            visible_classes=visible_classes,
            exam_window=current_window,
            current_session=session,
            current_term=term,
            current_exam=exam,
            q=q,
            current_only=current_only,
            pending_classes=pending_classes,
            published_windows_count=len(groups),
            published_class_rows_count=total_class_rows,
            published_results_count=total_result_rows,
            approved_in_window=approved_in_window,
            rejected_in_window=rejected_in_window,
            submitted_in_window=submitted_in_window,
            overall_average=overall_average,
            combined_schemes_count=combined_schemes_count,
            results_home_url=_teacher_results_index_url(),
            combined_index_url=_teacher_combined_index_url(),
        )
        return ctx


class TeacherClassResultsView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    """
    Modern teacher-scoped published class results view.
    Mirrors academic structure but enforces teacher visibility rules.
    """
    template_name = "teachers/class_results.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        request = self.request
        user = request.user
        window = get_object_or_404(
            ExamWindow.objects.select_related("session", "term", "exam_type"),
            pk=self.kwargs["window_id"],
            status=WindowStatus.PUBLISHED,
        )
        student_class = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])

        if not _teacher_can_view_class(user, student_class):
            messages.error(
                request,
                "You are not allowed to view results for that class.",
            )
            raise Http404()

        aggregate_order = []
        if _has_field(ResultAggregate, "position_in_class"):
            aggregate_order.append("position_in_class")
        aggregate_order.extend(_student_order_fields("student__"))
        if "student_id" not in aggregate_order:
            aggregate_order.append("student_id")

        aggregates = list(
            ResultAggregate.objects.filter(
                window=window,
                student__current_class_id=student_class.id,
            )
            .select_related("student")
            .order_by(*aggregate_order)
        )

        subject_rows = list(
            ResultSubjectAggregate.objects.filter(aggregate__in=aggregates)
            .select_related("aggregate", "subject")
            .order_by("subject__name", "aggregate_id")
        )

        subject_ids: list[int] = []
        seen_subject_ids: set[int] = set()

        for row in subject_rows:
            if row.subject_id not in seen_subject_ids:
                seen_subject_ids.add(row.subject_id)
                subject_ids.append(row.subject_id)

        subjects = list(
            Subject.objects.filter(id__in=subject_ids).order_by("name")
        )

        by_aggregate: Dict[int, Dict[int, ResultSubjectAggregate]] = defaultdict(dict)
        for sr in subject_rows:
            by_aggregate[sr.aggregate_id][sr.subject_id] = sr

        rows = []
        subject_totals_map = {s.id: Decimal("0.00") for s in subjects}
        class_total = Decimal("0.00")

        for agg in aggregates:
            score_cells = []
            row_total = Decimal("0.00")
            counted_subjects = 0

            per_subject = by_aggregate.get(agg.id, {})
            first_name, _middle_name, last_name = _student_name_parts(agg.student)
            full_name = _student_full_name(agg.student)

            for subj in subjects:
                sr = per_subject.get(subj.id)
                if sr:
                    score_val = _q2(sr.total or 0)
                    row_total += score_val
                    subject_totals_map[subj.id] += score_val
                    counted_subjects += 1
                    score_cells.append(
                        {
                            "score": score_val,
                            "letter": (sr.letter or "").upper(),
                            "status": _result_status_label(sr.letter or ""),
                        }
                    )
                else:
                    score_cells.append(None)

            avg_val = agg.overall_average
            if avg_val is None:
                avg_val = (
                    _q2(row_total / Decimal(counted_subjects))
                    if counted_subjects
                    else Decimal("0.00")
                )
            else:
                avg_val = _q2(avg_val)

            row_total = _q2(row_total)
            class_total += row_total

            rows.append(
                {
                    "student": agg.student,
                    "student_name": full_name,
                    "name_full": full_name,
                    "name_first": first_name or full_name,
                    "name_last": last_name or first_name or full_name,
                    "sex": _sex_of(agg.student),
                    "scores": score_cells,
                    "total": row_total,
                    "average": avg_val,
                    "letter": (agg.final_letter or "").upper(),
                    "position": agg.position_in_class or "",
                    "remarks": agg.remarks or "",
                    "detail_url": _safe_reverse(
                        "teachers:student_result_detail",
                        kwargs={
                            "window_id": window.id,
                            "student_id": agg.student_id,
                        },
                    ),
                }
            )

        rows.sort(
            key=lambda r: (
                r["position"] if r["position"] not in ("", None) else 999999,
                -(r["average"] or Decimal("0.00")),
                -(r["total"] or Decimal("0.00")),
            )
        )

        student_count = len(rows)
        class_avg = (
            _q2(sum((r["average"] for r in rows), Decimal("0.00")) / Decimal(student_count))
            if student_count
            else Decimal("0.00")
        )

        ranked = sorted(
            rows,
            key=lambda r: (r["average"], r["total"]),
            reverse=True,
        )

        gender_male = sum(1 for r in rows if (r.get("sex") or "").upper() == "M")
        gender_female = sum(1 for r in rows if (r.get("sex") or "").upper() == "F")
        pass_count = sum(1 for r in rows if (r.get("letter") or "").upper() in _pass_letters())
        fail_count = max(student_count - pass_count, 0)
        pass_rate = (
            _q1((Decimal(pass_count) / Decimal(student_count)) * Decimal("100"))
            if student_count
            else Decimal("0.0")
        )

        subject_totals = [_q2(subject_totals_map[s.id]) for s in subjects]
        subject_averages = []
        for subj in subjects:
            total = subject_totals_map[subj.id]
            average = (
                _q1(total / Decimal(student_count))
                if student_count
                else Decimal("0.0")
            )
            subject_averages.append(
                {
                    "label": subj.name,
                    "value": float(average),
                }
            )

        grade_hist = {"A": 0, "B": 0, "C": 0, "D": 0, "E": 0, "F": 0}
        for row in rows:
            letter = (row.get("letter") or "").upper()
            if letter in grade_hist:
                grade_hist[letter] += 1

        top_students = [
            {
                "name": r["student_name"],
                "avg": float(r["average"]),
                "total": float(r["total"]),
                "position": r["position"],
                "letter": r["letter"],
            }
            for r in ranked[:5]
        ]

        bottom_students = [
            {
                "name": r["student_name"],
                "avg": float(r["average"]),
                "total": float(r["total"]),
                "position": r["position"],
                "letter": r["letter"],
            }
            for r in ranked[-5:]
        ]

        class_teacher_assignment = _class_teacher_for_window_class(window, student_class)
        class_teacher_staff = getattr(class_teacher_assignment, "staff", None)

        summary = {
            "count": student_count,
            "class_avg": class_avg,
            "top_student_name": ranked[0]["student_name"] if ranked else "",
            "top_avg": ranked[0]["average"] if ranked else Decimal("0.00"),
            "pass_count": pass_count,
            "fail_count": fail_count,
            "pass_rate": pass_rate,
            "gender": {
                "male": gender_male,
                "female": gender_female,
            },
            "subj_avgs": subject_averages,
            "grade_hist": grade_hist,
        }

        ctx.update(
            window=window,
            student_class=student_class,
            subjects=subjects,
            rows=rows,
            subject_totals=subject_totals,
            class_total=_q2(class_total),
            summary=summary,
            top_students=top_students,
            bottom_students=bottom_students,
            student_count=student_count,
            class_teacher_assignment=class_teacher_assignment,
            class_teacher_staff=class_teacher_staff,
            back_url=_teacher_results_index_url(),
            print_header={
                "school_title": SCHOOL_TITLE,
                "exam_heading": f"{student_class.name.upper()} {str(window.exam_type).upper()} RESULTS",
                "session_term": f"{window.session} • {window.term}",
            },
        )
        return ctx


class TeacherCombinedResultsIndexView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    TeacherContextMixin,
    TemplateView,
):
    """
    Modern combined-results index for teachers.
    Shows only teacher-visible classes and active combine schemes.
    """
    template_name = "teachers/combined_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        user = self.request.user
        session, term, _ = get_current_context()
        q = (self.request.GET.get("q") or "").strip()

        visible_class_ids = _teacher_visible_class_ids(user)
        visible_classes = list(
            StudentClass.objects.filter(id__in=visible_class_ids).order_by("name")
        )

        schemes_qs = (
            CrossWindowScheme.objects.select_related(
                "target_exam_type",
                "student_class",
            )
            .filter(is_active=True)
            .filter(
                Q(student_class__isnull=True)
                | Q(student_class_id__in=visible_class_ids)
            )
            .order_by("target_exam_type__name", "student_class__name", "name")
        )

        if q:
            schemes_qs = schemes_qs.filter(
                Q(name__icontains=q)
                | Q(target_exam_type__name__icontains=q)
                | Q(student_class__name__icontains=q)
            )

        groups = []
        flat_rows = []

        for scheme in schemes_qs:
            if scheme.student_class_id:
                eligible_classes = [c for c in visible_classes if c.id == scheme.student_class_id]
            else:
                eligible_classes = list(visible_classes)

            if not eligible_classes:
                continue

            exam_type_ids = list(
                scheme.components.values_list("source_exam_type_id", flat=True)
            )

            data_qs = MarkEntry.objects.filter(
                student__current_class_id__in=[c.id for c in eligible_classes]
            )

            if session:
                data_qs = data_qs.filter(window__session=session)
            if exam_type_ids:
                data_qs = data_qs.filter(window__exam_type_id__in=exam_type_ids)
            if scheme.prefer_same_term and term:
                data_qs = data_qs.filter(window__term=term)

            class_counts = {
                row["student__current_class_id"]: row["n"]
                for row in data_qs.values("student__current_class_id").annotate(n=Count("id"))
            }

            class_rows = []
            for klass in eligible_classes:
                row = {
                    "class_id": klass.id,
                    "class_name": klass.name,
                    "count": class_counts.get(klass.id, 0),
                    "view_url": _safe_reverse(
                        "teachers:teacher_combined_class",
                        kwargs={"scheme_id": scheme.id, "class_id": klass.id},
                    ),
                }
                class_rows.append(row)

                flat_rows.append(
                    {
                        "scheme_id": scheme.id,
                        "scheme_name": scheme.name,
                        "target_exam_type": (
                            scheme.target_exam_type.name if scheme.target_exam_type else ""
                        ),
                        "class_id": klass.id,
                        "class_name": klass.name,
                        "count": row["count"],
                        "view_url": row["view_url"],
                    }
                )

            groups.append(
                {
                    "scheme": scheme,
                    "class_rows": class_rows,
                    "classes_count": len(class_rows),
                    "records_total": sum(r["count"] for r in class_rows),
                }
            )

        ctx.update(
            rows=flat_rows,
            groups=groups,
            schemes=list(schemes_qs),
            classes=visible_classes,
            session=session,
            term=term,
            q=q,
            total_schemes=len(groups),
            total_rows=len(flat_rows),
            total_classes=len(visible_classes),
            back_url=_teacher_results_index_url(),
        )
        return ctx


class TeacherCombinedClassResultsView(
    LoginRequiredMixin,
    TeacherRequiredMixin,
    TeacherContextMixin,
    View,
):
    """
    Modern combined class result view, aligned closely with academic logic
    but restricted to teacher-visible classes.
    """
    template_name = "teachers/combined_class.html"

    def _pinned_or_latest_window(
        self,
        comp,
        sclass: StudentClass,
        session_id: Optional[int],
        term_id: Optional[int],
    ) -> Optional[ExamWindow]:
        pinned = getattr(comp, "window", None)
        if pinned:
            return pinned

        qs = ExamWindow.objects.filter(
            exam_type=comp.source_exam_type
        ).order_by("-open_from", "-id")

        if session_id:
            qs = qs.filter(Q(session_id=session_id) | Q(session__isnull=True))
        if term_id:
            qs = qs.filter(Q(term_id=term_id) | Q(term__isnull=True))

        for cand in qs:
            try:
                if cand.covers_class(sclass):
                    return cand
            except Exception:
                pass

        return qs.first()

    def _display_value(self, entry: Optional[MarkEntry]):
        if entry is None:
            return (None, False, False, True)

        if getattr(entry, "absent", False):
            return (None, True, False, False)

        if getattr(entry, "excused", False):
            return (None, False, True, False)

        value = (
            getattr(entry, "moderated_total", None)
            if getattr(entry, "moderated_total", None) is not None
            else getattr(entry, "raw_total", None)
        )

        if value is None:
            return (None, False, False, False)

        try:
            return (_q0(Decimal(value)), False, False, False)
        except Exception:
            return (None, False, False, False)

    def _final_numeric(self, entry: Optional[MarkEntry]) -> Optional[Decimal]:
        if entry is None:
            return None
        if getattr(entry, "absent", False) or getattr(entry, "excused", False):
            return None

        try:
            value = entry.final_total()
            return Decimal(value) if value is not None else None
        except Exception:
            return None

    def get(self, request, scheme_id: int, class_id: int):
        scheme = get_object_or_404(
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class"),
            pk=scheme_id,
            is_active=True,
        )
        student_class = get_object_or_404(StudentClass, pk=class_id)

        if not _teacher_can_view_class(request.user, student_class):
            messages.error(
                request,
                "You are not allowed to view combined results for that class.",
            )
            raise Http404()

        if scheme.student_class_id and scheme.student_class_id != student_class.id:
            raise Http404("This scheme is not configured for the selected class.")

        session, term, _ = get_current_context()
        session_id = getattr(session, "id", None)
        term_id = getattr(term, "id", None)

        components = list(scheme.components.all().order_by("id"))
        comp_windows = {
            comp.id: self._pinned_or_latest_window(
                comp,
                student_class,
                session_id,
                term_id,
            )
            for comp in components
        }

        students = list(
            Student.objects.filter(
                current_class=student_class,
                current_status="active",
            ).order_by(*_student_order_fields())
        )

        all_subject_ids: set[int] = set()
        for w in comp_windows.values():
            if not w:
                continue
            all_subject_ids.update(
                MarkEntry.objects.filter(
                    window=w,
                    student__current_class=student_class,
                ).values_list("subject_id", flat=True)
            )

        subjects = list(
            Subject.objects.filter(id__in=all_subject_ids).order_by("name")
        )

        if not subjects:
            assigned_subject_ids = (
                _my_assignments_qs(request.user)
                .filter(student_class=student_class)
                .values_list("subject_id", flat=True)
                .distinct()
            )
            subjects = list(
                Subject.objects.filter(id__in=assigned_subject_ids).order_by("name")
            )

        if not subjects:
            subjects = list(Subject.objects.order_by("name"))

        window_ids = [w.id for w in comp_windows.values() if w]
        bucket: Dict[tuple[int, int, int], MarkEntry] = {}

        if window_ids:
            for entry in MarkEntry.objects.filter(
                window_id__in=window_ids,
                student__in=students,
                subject__in=subjects,
            ).only(
                "window_id",
                "student_id",
                "subject_id",
                "absent",
                "excused",
                "raw_total",
                "moderated_total",
                "status",
            ):
                bucket[(entry.window_id, entry.student_id, entry.subject_id)] = entry

        scale = _teacher_grade_scale(session=session, term=term)

        rows = []
        subject_totals_map = {s.id: Decimal("0") for s in subjects}
        class_total = Decimal("0")

        for stu in students:
            per_subject_rows = []
            grand_total = Decimal("0")
            counted_subjects = 0

            for subj in subjects:
                cells = []
                weighted_total = Decimal("0")
                seen_any = False
                invalid = False

                for comp in components:
                    resolved_window = comp_windows.get(comp.id)
                    entry = (
                        bucket.get((resolved_window.id, stu.id, subj.id))
                        if resolved_window
                        else None
                    )

                    show, absent, excused, missing = self._display_value(entry)
                    cells.append(
                        {
                            "label": comp.label or comp.source_exam_type.name,
                            "show": show,
                            "raw": (
                                Decimal(entry.raw_total)
                                if entry and entry.raw_total is not None
                                else None
                            ),
                            "status": getattr(entry, "status", "") if entry else "",
                            "absent": absent,
                            "excused": excused,
                            "missing": missing,
                            "weight_pct": comp.weight_pct,
                        }
                    )

                    final_value = self._final_numeric(entry)
                    if final_value is None:
                        if scheme.require_all_components:
                            invalid = True
                    else:
                        seen_any = True
                        weighted_total += final_value * (
                            Decimal(comp.weight_pct or 0) / Decimal("100")
                        )

                subject_total = None
                if seen_any and not invalid:
                    subject_total = _q1(weighted_total)

                per_subject_rows.append(
                    {
                        "subject": subj,
                        "cells": cells,
                        "total": subject_total,
                    }
                )

                if subject_total is not None:
                    subject_totals_map[subj.id] += subject_total
                    grand_total += subject_total
                    counted_subjects += 1

            average = (
                _q1(grand_total / Decimal(counted_subjects))
                if counted_subjects
                else Decimal("0.0")
            )

            letter, points, remark = grade_for_score(average, scale=scale)

            rows.append(
                {
                    "student": stu,
                    "student_name": _student_full_name(stu),
                    "sex": _sex_of(stu),
                    "subjects": per_subject_rows,
                    "total_all": _q1(grand_total),
                    "avg": average,
                    "grade_letter": (letter or "").upper(),
                    "gpa_points": Decimal(points or 0),
                    "remark": remark or "",
                }
            )

            class_total += grand_total

        rows.sort(
            key=lambda r: (r["avg"], r["total_all"]),
            reverse=True,
        )

        position = 0
        last_key = None
        for row in rows:
            key = (row["avg"], row["total_all"])
            if key != last_key:
                position += 1
                last_key = key
            row["position"] = position

        subject_totals = [_q1(subject_totals_map[s.id]) for s in subjects]
        per_subject_cols = len(components) + 1
        empty_colspan = 3 + (len(subjects) * per_subject_cols) + 5

        class_avg = (
            _q1(sum((r["avg"] for r in rows), Decimal("0")) / Decimal(len(rows)))
            if rows
            else Decimal("0.0")
        )

        pass_rate = (
            _q1(
                Decimal(
                    sum(
                        1
                        for r in rows
                        if (r["grade_letter"] or "").upper() in _pass_letters()
                    )
                )
                / Decimal(len(rows) or 1)
                * Decimal("100")
            )
            if rows
            else Decimal("0.0")
        )

        top_students = [
            {
                "name": r["student_name"],
                "avg": float(r["avg"]),
                "grade": r["grade_letter"],
                "position": r["position"],
            }
            for r in rows[:5]
        ]

        bottom_students = [
            {
                "name": r["student_name"],
                "avg": float(r["avg"]),
                "grade": r["grade_letter"],
                "position": r["position"],
            }
            for r in rows[-5:]
        ]

        subj_avgs = []
        for subj in subjects:
            avg_value = (
                _q1(subject_totals_map[subj.id] / Decimal(len(rows)))
                if rows
                else Decimal("0.0")
            )
            subj_avgs.append({"label": subj.name, "value": float(avg_value)})

        grade_hist = {"A": 0, "B": 0, "C": 0, "D": 0, "E": 0, "F": 0}
        male = 0
        female = 0

        for row in rows:
            letter = (row.get("grade_letter") or "").upper()
            if letter in grade_hist:
                grade_hist[letter] += 1

            if row.get("sex") == "M":
                male += 1
            elif row.get("sex") == "F":
                female += 1

        exam_name = (
            scheme.target_exam_type.name.upper()
            if scheme.target_exam_type
            else "COMBINED EXAM"
        )

        ctx = {
            "scheme": scheme,
            "student_class": student_class,
            "session": session,
            "term": term,
            "components": components,
            "subjects": subjects,
            "rows": rows,
            "subject_totals": subject_totals,
            "class_total": _q1(class_total),
            "class_avg": class_avg,
            "pass_rate": pass_rate,
            "per_subject_cols": per_subject_cols,
            "empty_colspan": empty_colspan,
            "components_count": len(components),
            "subjects_count": len(subjects),
            "students_count": len(rows),
            "school_title": SCHOOL_TITLE,
            "exam_heading": f"{student_class.name.upper()} {exam_name} EXAMINATIONS — {timezone.now():%B %Y}",
            "top_students": top_students,
            "bottom_students": bottom_students,
            "summary": {
                "subj_avgs": subj_avgs,
                "grade_hist": grade_hist,
                "gender": {
                    "male": male,
                    "female": female,
                },
            },
            "back_url": _teacher_combined_index_url(),
        }
        return render(request, self.template_name, ctx)


# ─────────────────────────────────────────────────────────────
# Salary approvals (optional, guarded)
# ─────────────────────────────────────────────────────────────

if SalaryApproval and SalaryApprovalStatus:
    def _parse_month(val: str | None):
        v = (val or "").strip()
        if not v:
            return None
        try:
            dt = datetime.strptime(v, "%Y-%m")
            return dt.year, dt.month
        except Exception:
            return None

    def _choice_value(name: str, fallback: str) -> str:
        try:
            return getattr(SalaryApprovalStatus, name).value
        except Exception:
            return fallback

    ST_PEND = _choice_value("PENDING", "P")
    ST_APPR = _choice_value("APPROVED", "A")
    ST_REJ  = _choice_value("REJECTED", "R")
    LBL = {ST_PEND: "Pending", ST_APPR: "Approved", ST_REJ: "Rejected"}

    def _initials(person) -> str:
        txt = (f"{getattr(person, 'first_name', '')} {getattr(person, 'last_name', '')}".strip() or str(person))
        parts = [p for p in txt.split() if p][:2]
        return "".join(p[:1].upper() for p in parts) or "ST"

    class TeacherSalaryApprovalListView(LoginRequiredMixin, TeacherRequiredMixin, TeacherContextMixin, TemplateView):
        template_name = "teachers/salary/approvals.html"

        def get_context_data(self, **kwargs):
            ctx = super().get_context_data(**kwargs)
            u = self.request.user

            status = (self.request.GET.get("status") or "").upper()
            month_str = self.request.GET.get("month") or ""
            q = (self.request.GET.get("q") or "").strip()
            approver_param = (self.request.GET.get("approver") or "").strip()

            qs = SalaryApproval.objects.select_related("invoice", "invoice__staff", "approver")

            if approver_param:
                ap = approver_param.lstrip("@").lower()
                if ap in {"me", "self", u.username.lower()}:
                    qs = qs.filter(approver=u)
                else:
                    if ap.isdigit():
                        qs = qs.filter(Q(approver_id=int(ap)) | Q(approver__username__iexact=ap))
                    else:
                        qs = qs.filter(approver__username__iexact=ap)
            else:
                qs = qs.filter(approver=u)

            if status in {"P", "A", "R", "PENDING", "APPROVED", "REJECTED"}:
                status_val = {"P": ST_PEND, "A": ST_APPR, "R": ST_REJ}.get(status, _choice_value(status, status))
                qs = qs.filter(status=status_val)

            ym = _parse_month(month_str)
            if ym:
                y, m = ym
                qs = qs.filter(invoice__issued_date__year=y, invoice__issued_date__month=m)

            if q:
                qn = q.replace(",", "").strip()
                net_filter = Q()
                try:
                    net_filter = Q(invoice__net_salary=Decimal(qn))
                except Exception:
                    pass
                qs = qs.filter(
                    net_filter
                    | Q(comment__icontains=q)
                    | Q(invoice__id__iexact=q)
                    | Q(invoice__staff__first_name__icontains=q)
                    | Q(invoice__staff__last_name__icontains=q)
                    | Q(invoice__staff__staff_code__icontains=q)
                )

            qs = qs.order_by("-invoice__issued_date", "-id")

            base = qs.model.objects.filter(id__in=qs.values("id"))
            counts = {
                "pending":  base.filter(status=ST_PEND).count(),
                "approved": base.filter(status=ST_APPR).count(),
                "rejected": base.filter(status=ST_REJ).count(),
            }
            total = base.count()

            groups_map = defaultdict(lambda: {"month": None, "items": [], "pending": 0, "approved": 0, "rejected": 0, "total_net": 0})
            for a in qs:
                inv = a.invoice
                issued = getattr(inv, "issued_date", None)
                if not issued:
                    continue
                key = issued.replace(day=1)
                g = groups_map[key]
                g["month"] = key

                fp_ok = (not a.slip_fingerprint) or (a.slip_fingerprint == inv.fingerprint())
                can_act = (a.approver_id == u.id) and (a.status in {ST_PEND, "P", "PENDING"}) and fp_ok

                staff = inv.staff
                g["items"].append({
                    "pk": a.pk,
                    "invoice": inv,
                    "status": a.status,
                    "comment": a.comment,
                    "decided_at": a.decided_at,
                    "user_can_act": can_act,
                    "staff_full": str(staff),
                    "staff_code": getattr(staff, "staff_code", None),
                    "staff_initials": _initials(staff),
                })

                if a.status == ST_PEND: g["pending"]  += 1
                if a.status == ST_APPR: g["approved"] += 1
                if a.status == ST_REJ:  g["rejected"] += 1
                try:
                    g["total_net"] += int(getattr(inv, "net_salary", 0) or 0)
                except Exception:
                    pass

            groups = sorted(groups_map.values(), key=lambda x: x["month"], reverse=True)

            ctx.update(groups=groups, counts=counts, total=total, labels=LBL,
                       filters={"status": status, "month": month_str, "q": q, "approver": approver_param})
            return ctx


    class TeacherSalaryApprovalDetailView(LoginRequiredMixin, TeacherRequiredMixin, DetailView):
        """Shows one approval with full slip math and actability checks."""
        model = SalaryApproval
        template_name = "teachers/salary/approval_detail.html"
        context_object_name = "approval"

        def get_queryset(self):
            return (
                SalaryApproval.objects
                .filter(approver=self.request.user)
                .select_related("invoice", "invoice__staff", "approver")
                .prefetch_related("invoice__deductions")
            )

        def get_context_data(self, **kwargs):
            ctx = super().get_context_data(**kwargs)
            a: SalaryApproval = self.object
            inv = a.invoice

            earnings = [
                ("Basic salary",       inv.basic_salary),
                ("Special allowance",  inv.special_allowance),
                ("Other allowance",    inv.allowance),
            ]
            statutory = [
                ("NSSF (10%)", inv.nssf_amount),
                ("WCF (0%)",   getattr(inv, "wcf_amount", 0)),
                ("PAYE",       inv.paye_amount),
                ("HELSB",      inv.helsb_amount),
            ]
            extras_qs = inv.deductions.all()

            extras_total = extras_qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
            stat_total = (inv.nssf_amount or 0) + (inv.wcf_amount or 0) + (inv.paye_amount or 0) + (inv.helsb_amount or 0)
            total_deductions = stat_total + extras_total
            gross = inv.gross_salary
            net = inv.net_salary

            raw = (a.status or "").upper()
            is_pending = raw in {"P", "PENDING", LBL.get("PENDING", "Pending")}
            fp_mismatch = bool(a.slip_fingerprint and a.slip_fingerprint != inv.fingerprint())
            can_act = (a.approver_id == self.request.user.id) and is_pending and not fp_mismatch

            ctx.update(
                earnings=earnings,
                statutory=statutory,
                extras=list(extras_qs),
                gross=gross,
                net=net,
                stat_total=stat_total,
                extras_total=extras_total,
                total_deductions=total_deductions,
                can_act=can_act,
                fp_mismatch=fp_mismatch,
                labels={ST_PEND: "Pending", ST_APPR: "Approved", ST_REJ: "Rejected"},
            )
            return ctx


    class TeacherSalaryApprovalActionView(LoginRequiredMixin, TeacherRequiredMixin, View):
        def post(self, request: HttpRequest, pk: int) -> HttpResponse:
            a = get_object_or_404(SalaryApproval.objects.select_related("invoice", "approver"), pk=pk)
            if a.approver_id != request.user.id:
                if request.headers.get("HX-Request"):
                    return HttpResponseBadRequest("Not yours.")
                messages.error(request, "This slip isn’t assigned to you.")
                return redirect("teachers:salary-approvals")

            if a.slip_fingerprint and a.slip_fingerprint != a.invoice.fingerprint():
                msg = "Figures changed after generation. Please refresh once payroll is finalized."
                if request.headers.get("HX-Request"):
                    return HttpResponseBadRequest(msg)
                return JsonResponse({"ok": False, "message": msg}, status=400)

            action = (request.POST.get("action") or "").lower()
            comment = (request.POST.get("comment") or "").strip()

            if (a.status or "").upper() not in {"P", "PENDING", ST_PEND}:
                note = "Slip already decided."
                if request.headers.get("HX-Request"):
                    html = render_to_string("teachers/salary/_oob_approval_fragments.html", {"approval": a}, request=request)
                    resp = HttpResponse(html)
                    resp["X-Status-Note"] = note
                    return resp
                return JsonResponse({
                    "ok": True,
                    "status": a.status,
                    "decided_at": a.decided_at.isoformat() if a.decided_at else None,
                    "message": note,
                })

            if action == "approve":
                a.status = ST_APPR
                if comment:
                    a.comment = comment
                note = "Slip approved."
            elif action == "reject":
                a.status = ST_REJ
                a.comment = comment or a.comment
                note = "Slip rejected."
            else:
                return HttpResponseBadRequest("Invalid action")

            a.decided_at = timezone.now()
            a.save(update_fields=["status", "comment", "decided_at"])

            if request.headers.get("HX-Request"):
                html = render_to_string("teachers/salary/_oob_approval_fragments.html", {"approval": a}, request=request)
                payload = {
                    "id": a.id,
                    "status": a.status,
                    "decided_at": a.decided_at.isoformat(),
                    "comment": a.comment or "",
                }
                resp = HttpResponse(html)
                resp["X-Status-Note"] = note
                resp["HX-Trigger"] = json.dumps({"approval:updated": payload})
                return resp

            return JsonResponse({
                "ok": True,
                "status": a.status,
                "decided_at": a.decided_at.isoformat(),
                "message": note,
            })


    class TeacherSalaryApprovalRowView(LoginRequiredMixin, TeacherRequiredMixin, TemplateView):
        """HTMX row partial refresh."""
        template_name = "teachers/salary/_approval_row.html"

        def get_context_data(self, **kwargs):
            ctx = super().get_context_data(**kwargs)
            pk = int(self.kwargs["pk"])
            a = get_object_or_404(SalaryApproval.objects.select_related("invoice", "invoice__staff"), pk=pk, approver=self.request.user)
            ctx.update(approval=a, labels={ST_PEND: "Pending", ST_APPR: "Approved", ST_REJ: "Rejected"})
            return ctx

else:
    # Finance app is absent; provide graceful stubs to avoid import-time crashes.
    class TeacherSalaryApprovalListView(LoginRequiredMixin, TeacherRequiredMixin, TemplateView):
        template_name = "teachers/salary/approvals_missing.html"

    class TeacherSalaryApprovalDetailView(LoginRequiredMixin, TeacherRequiredMixin, TemplateView):
        template_name = "teachers/salary/approvals_missing.html"

    class TeacherSalaryApprovalActionView(LoginRequiredMixin, TeacherRequiredMixin, View):
        def post(self, request: HttpRequest, pk: int) -> HttpResponse:
            return HttpResponseBadRequest("Payroll/finance module not available.")

    class TeacherSalaryApprovalRowView(LoginRequiredMixin, TeacherRequiredMixin, TemplateView):
        template_name = "teachers/salary/approvals_missing.html"
