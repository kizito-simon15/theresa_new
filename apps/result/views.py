from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Dict, List, Optional, Tuple

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.text import slugify
from django.utils.timesince import timesince
from django.views import View
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    FormView,
    ListView,
    TemplateView,
)

from weasyprint import HTML

from apps.corecode.models import ExamType, StudentClass, Subject
from apps.staffs.models import Staff
from apps.students.models import Student

from .forms import (
    BulkTeachingAssignmentFormSet,
    CrossWindowComponentFormSet,
    CrossWindowSchemeForm,
    ExamWindowForm,
    ExamWindowScopeFormSet,
    ExamWindowStatusForm,
    MarkEntryFormSet,
    MarkEntrySelectForm,
    TeachingAssignmentMultiForm,
    WeightingComponentFormSet,
    WeightingSchemeForm,
    build_mark_entry_initial,
)
from .grading import (
    MAX_SCORE as DISPLAY_MAX_SCORE,
    grade_for_score,
    normalize_score,
)
from .models import (
    AssignmentRole,
    CrossWindowComponent,
    CrossWindowScheme,
    EntryStatus,
    ExamWindow,
    GradeScale,
    MarkComponentEntry,
    MarkEntry,
    ResultActivity,
    ResultAggregate,
    ResultSubjectAggregate,
    TeachingAssignment,
    WeightingComponent,
    WeightingScheme,
    WindowStatus,
    MAX_SCORE as ENTRY_MAX_SCORE,
)
from .utils import (
    class_teacher_staff_for_window_class,
    current_open_window_qs,
    get_current_context,
    get_current_window,
    invalidate_current_window_cache,
    log_activity,
    safe_reverse,
    student_studies_subject,
    students_for_window_and_class,
    subjects_for_student_in_window,
    ta_qs_for_user,
    ta_qs_for_user_window,
    user_is_academic_master,
)

logger = logging.getLogger(__name__)
User = get_user_model()

D = Decimal
QZERO = D("0")
HUND = D("100")


# ----------------------------------------------------------------------
# small numerics / helpers
# ----------------------------------------------------------------------
def q2(x) -> D:
    try:
        return D(x).quantize(D("0.01"))
    except Exception:
        return D("0.00")


def q1(x) -> D:
    try:
        return D(x).quantize(D("0.1"))
    except Exception:
        return D("0.0")


def q0(x) -> D:
    try:
        return D(x).quantize(D("0"), rounding=ROUND_HALF_UP)
    except Exception:
        return D("0")


def has_field(model, name: str) -> bool:
    try:
        model._meta.get_field(name)
        return True
    except FieldDoesNotExist:
        return False


def sex_letter(stu) -> str:
    g = (getattr(stu, "gender", "") or getattr(stu, "sex", "") or "").strip().lower()
    if g.startswith("m"):
        return "M"
    if g.startswith("f"):
        return "F"
    return "—"


def display_score(value: Optional[Decimal], *, input_max: Decimal = ENTRY_MAX_SCORE) -> Optional[D]:
    """
    Convert a stored/raw score to display/grading scale (0–100).
    """
    if value is None:
        return None
    return q2(normalize_score(value, input_max=input_max))


def subjects_for_class(
    sclass: Optional[StudentClass],
    window: Optional[ExamWindow] = None,
):
    """
    Central helper: which subjects belong to this class (and window)?

    Priority:
    0. If a window with a `subjects_for_class()` method exists, use it.
    1. Else if StudentClass has M2M subjects, use that.
    2. Else fall back to all subjects.
    3. If window has explicit subjects, intersect.
    """
    if window is not None and hasattr(window, "subjects_for_class"):
        try:
            return window.subjects_for_class(sclass)
        except Exception:
            pass

    qs = Subject.objects.all()

    if sclass is not None:
        rel = getattr(sclass, "subjects", None)
        if rel is not None and hasattr(rel, "all"):
            try:
                qs = rel.all()
            except Exception:
                qs = Subject.objects.all()

    if window and window.subjects.exists():
        qs = qs.filter(pk__in=window.subjects.values_list("pk", flat=True))

    return qs.distinct().order_by("name")


def result_status_label(letter: str) -> str:
    letter = (letter or "").upper()
    return {
        "A": "Excellent",
        "B": "Very Good",
        "C": "Good",
        "D": "Satisfactory",
        "E": "Weak",
        "F": "Fail",
    }.get(letter, "")


def pass_letters() -> tuple[str, ...]:
    # D and above are treated as pass on the current 100-scale.
    return ("A", "B", "C", "D")


# ======================================================================
# HOME / DASHBOARD
# ======================================================================
class ResultsHomeView(LoginRequiredMixin, TemplateView):
    template_name = "results/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        session, term, exam = get_current_context()
        window = get_current_window(create=False, user=self.request.user)
        is_master = user_is_academic_master(self.request.user)

        ctx["is_master"] = is_master

        pub = (
            ResultAggregate.objects.values(
                "window_id",
                "window__name",
                "window__exam_type__name",
                "window__session__name",
                "window__term__name",
            )
            .annotate(n=Count("id"), avg=Avg("overall_average"))
            .order_by("-window_id")
        )
        published = list(pub)
        ctx["published_windows"] = published
        ctx["published_reports_count"] = len(published)

        by_exam = defaultdict(lambda: {"count": 0, "sum": D("0")})
        for r in published:
            key = r["window__exam_type__name"] or "—"
            by_exam[key]["count"] += 1
            if r["avg"] is not None:
                by_exam[key]["sum"] += D(str(r["avg"]))
        ctx["published_by_exam"] = [
            {
                "exam": k,
                "count": v["count"],
                "avg": float((v["sum"] / D(v["count"])).quantize(D("0.1"))) if v["count"] else 0.0,
            }
            for k, v in sorted(by_exam.items())
        ]

        if window and is_master:
            pending_qs = MarkEntry.objects.filter(window=window)
            ctx["approval_count"] = pending_qs.filter(status=EntryStatus.SUBMITTED).count()
            ctx["rejected_count"] = pending_qs.filter(status=EntryStatus.REJECTED).count()
        else:
            ctx["approval_count"] = 0
            ctx["rejected_count"] = 0

        ctx["assignments_count"] = TeachingAssignment.objects.count()
        ctx["open_subjects_count"] = Subject.objects.count()

        recent = []
        for r in ResultActivity.objects.all().order_by("-created_at")[:4]:
            recent.append(
                {
                    "title": r.title,
                    "meta": r.meta,
                    "time_ago": f"{timesince(r.created_at, timezone.now())} ago",
                }
            )
        ctx["recent_activity"] = recent

        chart_status = {
            "draft": 0,
            "submitted": 0,
            "approved": 0,
            "rejected": 0,
        }
        if window:
            rows = (
                MarkEntry.objects.filter(window=window)
                .values("status")
                .annotate(n=Count("id"))
            )
            for row in rows:
                key = str(row["status"]).lower()
                if key in chart_status:
                    chart_status[key] = row["n"]
        ctx["chart_status"] = chart_status
        ctx["approved_in_window"] = chart_status.get("approved", 0)

        chart_subjects = []
        if window:
            sums, counts = defaultdict(D), defaultdict(int)
            entries = (
                MarkEntry.objects.filter(window=window, status=EntryStatus.APPROVED)
                .values("subject_id", "moderated_total", "raw_total", "absent", "excused")
            )
            for e in entries:
                if e["absent"] or e["excused"]:
                    continue
                val = e["moderated_total"] if e["moderated_total"] is not None else e["raw_total"]
                if val is None:
                    continue
                norm = display_score(D(str(val)))
                if norm is None:
                    continue
                sid = e["subject_id"]
                sums[sid] += norm
                counts[sid] += 1

            if sums:
                name_map = dict(
                    Subject.objects.filter(id__in=sums.keys()).values_list("id", "name")
                )
                for sid, total in sums.items():
                    if counts[sid]:
                        avg = (total / D(counts[sid])).quantize(D("0.1"))
                        chart_subjects.append(
                            {
                                "label": name_map.get(sid, f"Subject {sid}"),
                                "value": float(avg),
                            }
                        )
                chart_subjects.sort(key=lambda x: x["value"], reverse=True)
        ctx["chart_subjects"] = chart_subjects

        cw_active_qs = (
            CrossWindowScheme.objects.filter(is_active=True)
            .select_related("target_exam_type", "student_class")
            .prefetch_related("components")
            .order_by("target_exam_type__name", "student_class__name", "name")
        )
        ctx["cw_schemes"] = list(cw_active_qs[:6])
        ctx["cw_total"] = CrossWindowScheme.objects.count()

        entry_is_open = bool(window and window.is_open_now)
        ctx.update(
            current_session=session,
            current_term=term,
            current_exam=exam,
            exam_window=window,
            entry_is_open=entry_is_open,
            can_publish=bool(
                is_master and window and chart_status.get("approved", 0) and window.status != WindowStatus.PUBLISHED
            ),
            publish_post_url=(safe_reverse("result:window-status", pk=window.id) if window else ""),
            approve_window_url=(safe_reverse("result:results-approve-window", pk=window.id) if window else ""),
            rejected_url=safe_reverse("result:moderation-rejected"),
        )
        return ctx


# ======================================================================
# EXAM WINDOWS
# ======================================================================
class ExamWindowListView(LoginRequiredMixin, ListView):
    model = ExamWindow
    template_name = "results/window_list.html"
    context_object_name = "windows"
    paginate_by = 20

    def get_queryset(self):
        qs = ExamWindow.objects.select_related("session", "term", "exam_type", "weighting")
        status = self.request.GET.get("status")
        if status:
            qs = qs.filter(status=status)
        return qs.order_by("-created_at")


class ExamWindowCreateView(LoginRequiredMixin, UserPassesTestMixin, CreateView):
    model = ExamWindow
    form_class = ExamWindowForm
    template_name = "results/window_form.html"
    success_url = reverse_lazy("result:window-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["user"] = self.request.user
        return kw

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        form = kwargs.get("form", ctx.get("form"))
        if self.request.method == "POST":
            ctx["scope_formset"] = ExamWindowScopeFormSet(
                self.request.POST,
                instance=form.instance,
                prefix="scope",
            )
        else:
            ctx["scope_formset"] = ExamWindowScopeFormSet(instance=None, prefix="scope")
        return ctx

    def form_valid(self, form):
        context = self.get_context_data(form=form)
        scope_formset = context["scope_formset"]

        if not scope_formset.is_valid():
            return self.render_to_response(context)

        with transaction.atomic():
            obj: ExamWindow = form.save(commit=False)
            obj.created_by = self.request.user
            obj.save()
            form.save_m2m()
            scope_formset.instance = obj
            scope_formset.save()

        invalidate_current_window_cache()
        self.object = obj

        messages.success(self.request, "Exam window created.")
        log_activity(
            self.request.user,
            "open" if obj.status == WindowStatus.OPEN else "draft",
            f"Created exam window • {obj.name}",
            meta=f"{obj.session} • {obj.term} • {obj.exam_type}",
        )
        return redirect(self.get_success_url())


class ExamWindowUpdateView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "results/window_form.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_object(self, pk):
        return get_object_or_404(ExamWindow, pk=pk)

    def get(self, request, pk):
        window = self.get_object(pk)
        form = ExamWindowForm(instance=window, user=request.user)
        scope_formset = ExamWindowScopeFormSet(instance=window, prefix="scope")
        return render(
            request,
            self.template_name,
            {
                "object": window,
                "form": form,
                "scope_formset": scope_formset,
            },
        )

    def post(self, request, pk):
        window = self.get_object(pk)
        form = ExamWindowForm(request.POST, instance=window, user=request.user)
        scope_formset = ExamWindowScopeFormSet(request.POST, instance=window, prefix="scope")
        if form.is_valid() and scope_formset.is_valid():
            with transaction.atomic():
                obj = form.save()
                scope_formset.instance = obj
                scope_formset.save()
            invalidate_current_window_cache()
            messages.success(request, "Exam window updated.")
            return redirect("result:window-detail", pk=obj.pk)

        return render(
            request,
            self.template_name,
            {
                "object": window,
                "form": form,
                "scope_formset": scope_formset,
            },
        )


class ExamWindowDetailView(LoginRequiredMixin, DetailView):
    model = ExamWindow
    template_name = "results/window_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window: ExamWindow = self.object

        classes = list(window.student_classes()) or list(StudentClass.objects.all())
        stats = []

        for c in classes:
            class_subjects = list(subjects_for_class(c, window=window))
            if not class_subjects:
                class_subjects = list(window.subjects.all()) or list(Subject.objects.all())

            row = {"class": c, "subjects": []}
            for s in class_subjects:
                if not window.covers_class_subject(c, s):
                    continue

                total_students = students_for_window_and_class(window, c).count()
                entered = MarkEntry.objects.filter(
                    window=window,
                    subject=s,
                    student__current_class=c,
                ).count()
                row["subjects"].append((s, total_students, entered))
            stats.append(row)

        ctx["progress"] = stats
        ctx["can_manage"] = user_is_academic_master(self.request.user)
        return ctx


class ExamWindowStatusView(LoginRequiredMixin, UserPassesTestMixin, FormView):
    form_class = ExamWindowStatusForm
    template_name = "results/window_status.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def dispatch(self, request, *args, **kwargs):
        self.window = get_object_or_404(ExamWindow, pk=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["window"] = self.window
        return ctx

    def form_valid(self, form):
        action = form.cleaned_data["action"]
        w = self.window

        if action == "open":
            w.status = WindowStatus.OPEN
            w.open_from = w.open_from or timezone.now()
            messages.success(self.request, "Window opened for entry.")
            log_activity(
                self.request.user,
                "open",
                f"Opened entry window • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )

        elif action == "close":
            w.status = WindowStatus.CLOSED
            w.open_to = timezone.now()
            w.closed_by = self.request.user
            messages.info(self.request, "Window closed for entry.")
            log_activity(
                self.request.user,
                "close",
                f"Closed entry window • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )

        elif action == "lock":
            w.status = WindowStatus.LOCKED
            messages.warning(self.request, "Window locked.")
            log_activity(self.request.user, "lock", f"Locked window • {w.name}")

        elif action == "publish":
            ok, msg = compute_and_publish(w, self.request.user)
            if not ok:
                messages.error(self.request, f"Publish failed: {msg}")
                return redirect("result:window-detail", pk=w.pk)
            w.status = WindowStatus.PUBLISHED
            w.published_by = self.request.user
            messages.success(self.request, "Results published.")
            log_activity(
                self.request.user,
                "publish",
                f"Published results • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )

        w.save()
        invalidate_current_window_cache()
        return redirect("result:window-detail", pk=w.pk)


class ExamWindowToggleView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request, *args, **kwargs):
        session, term, exam = get_current_context()
        if not (session and term and exam):
            messages.error(request, "Set a current Session, Term and Exam first.")
            return redirect("result:home")

        window = get_current_window(create=True, user=request.user)

        if window.status == WindowStatus.OPEN:
            window.status = WindowStatus.CLOSED
            window.open_to = timezone.now()
            window.closed_by = request.user
            msg = "Entry window closed."
            log_activity(
                request.user,
                "close",
                f"Closed entry window • {window.name}",
                meta=f"{session} • {term} • {exam}",
            )
        else:
            window.status = WindowStatus.OPEN
            window.open_from = timezone.now()
            window.open_to = None
            window.closed_by = None
            msg = "Entry window opened."
            log_activity(
                request.user,
                "open",
                f"Opened entry window • {window.name}",
                meta=f"{session} • {term} • {exam}",
            )

        window.save(update_fields=["status", "open_from", "open_to", "closed_by"])
        invalidate_current_window_cache()
        messages.success(request, msg)
        return redirect("result:home")


class ExamWindowDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = ExamWindow
    template_name = "results/confirm_delete.html"
    success_url = reverse_lazy("result:window-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.status == WindowStatus.PUBLISHED:
            messages.error(self.request, "Cannot delete a published window.")
            return redirect("result:window-detail", pk=obj.pk)
        messages.success(self.request, f"Deleted exam window • {obj.name}.")
        log_activity(request.user, "delete", f"Deleted exam window • {obj.name}")
        return super().delete(request, *args, **kwargs)


# ======================================================================
# WEIGHTING (within-window)
# ======================================================================
class WeightingSchemeListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = WeightingScheme
    template_name = "results/weighting_list.html"
    context_object_name = "schemes"
    paginate_by = 20

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_queryset(self):
        q = (self.request.GET.get("q") or "").strip()
        active = self.request.GET.get("active")
        exam_id = self.request.GET.get("exam")
        cls_id = self.request.GET.get("class")

        qs = (
            WeightingScheme.objects.select_related("exam_type", "student_class")
            .prefetch_related("components")
        )

        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(exam_type__name__icontains=q)
                | Q(student_class__name__icontains=q)
            )
        if active in {"0", "1"}:
            qs = qs.filter(is_active=(active == "1"))
        if exam_id:
            qs = qs.filter(exam_type_id=exam_id)
        if cls_id:
            qs = qs.filter(student_class_id=cls_id)

        return (
            qs.annotate(
                components_count=Count("components", distinct=True),
                total_pct=Coalesce(Sum("components__weight_pct"), Value(0)),
            )
            .order_by("exam_type__name", "student_class__name", "name")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        base = WeightingScheme.objects.all()
        ctx.update(
            {
                "q": self.request.GET.get("q", ""),
                "active": self.request.GET.get("active"),
                "exam": self.request.GET.get("exam"),
                "cls": self.request.GET.get("class"),
                "total_count": base.count(),
                "active_count": base.filter(is_active=True).count(),
                "inactive_count": base.filter(is_active=False).count(),
            }
        )
        return ctx


class WeightingSchemeCreateView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "results/weighting_form.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "form": WeightingSchemeForm(),
                "formset": WeightingComponentFormSet(prefix="comp"),
            },
        )

    def post(self, request):
        form = WeightingSchemeForm(request.POST)
        formset = WeightingComponentFormSet(request.POST, prefix="comp")
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                schemes = form.save_to_many(formset)
            messages.success(request, f"Weighting scheme saved for {len(schemes)} class(es).")
            log_activity(
                request.user,
                "save",
                "Created weighting scheme(s)",
                meta=f"{len(schemes)} schemes",
            )
            return redirect("result:weighting-list")
        return render(request, self.template_name, {"form": form, "formset": formset})


class WeightingSchemeUpdateView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "results/weighting_form.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_object(self, pk):
        return get_object_or_404(WeightingScheme, pk=pk)

    def get(self, request, pk):
        scheme = self.get_object(pk)
        return render(
            request,
            self.template_name,
            {
                "form": WeightingSchemeForm(instance=scheme),
                "formset": WeightingComponentFormSet(instance=scheme, prefix="comp"),
                "scheme": scheme,
            },
        )

    def post(self, request, pk):
        scheme = self.get_object(pk)
        form = WeightingSchemeForm(request.POST, instance=scheme)
        formset = WeightingComponentFormSet(request.POST, instance=scheme, prefix="comp")
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                schemes = form.save_to_many(formset)
            messages.success(request, f"Weighting scheme updated for {len(schemes)} class(es).")
            log_activity(
                request.user,
                "save",
                "Updated weighting scheme(s)",
                meta=f"{len(schemes)} schemes",
            )
            return redirect("result:weighting-list")
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "scheme": scheme},
        )


class WeightingSchemeDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = WeightingScheme
    template_name = "results/confirm_delete.html"
    success_url = reverse_lazy("result:weighting-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(self.request, f"Deleted weighting scheme • {obj.name}.")
        log_activity(request.user, "delete", f"Deleted weighting scheme • {obj.name}")
        return super().delete(request, *args, **kwargs)


# ======================================================================
# ASSIGNMENTS
# ======================================================================
class TeachingAssignmentListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = TeachingAssignment
    template_name = "results/assign_list.html"
    context_object_name = "assignments"
    paginate_by = 30

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_queryset(self):
        qs = TeachingAssignment.objects.select_related(
            "staff", "user", "subject", "student_class", "session", "term"
        ).order_by(
            "student_class__name",
            "subject__name",
            "staff__surname",
            "staff__firstname",
        )

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        staff_id = self.request.GET.get("staff")
        role = self.request.GET.get("role")
        session_id = self.request.GET.get("session")
        term_id = self.request.GET.get("term")
        active = self.request.GET.get("active")
        window_id = self.request.GET.get("window")

        if class_id:
            qs = qs.filter(student_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)
        if staff_id:
            qs = qs.filter(staff_id=staff_id)
        if role:
            qs = qs.filter(role=role)
        if session_id:
            qs = qs.filter(session_id=session_id)
        if term_id:
            qs = qs.filter(term_id=term_id)
        if active in ("true", "false"):
            qs = qs.filter(active=(active == "true"))

        if window_id:
            try:
                win = ExamWindow.objects.get(pk=int(window_id))
                covered_ids = [c.id for c in win.student_classes()]
                if covered_ids:
                    qs = qs.filter(student_class_id__in=covered_ids)

                if getattr(win, "uses_scoped_coverage", False):
                    scoped_subject_ids = win.scope_rows.values_list("subject_id", flat=True).distinct()
                    qs = qs.filter(subject_id__in=scoped_subject_ids)
                elif win.subjects.exists():
                    qs = qs.filter(subject__in=win.subjects.all())
            except (ExamWindow.DoesNotExist, ValueError):
                pass

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(subject__name__icontains=q)
                | Q(student_class__name__icontains=q)
                | Q(staff__firstname__icontains=q)
                | Q(staff__surname__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["classes"] = StudentClass.objects.order_by("name")
        ctx["subjects"] = Subject.objects.order_by("name")
        ctx["staffs"] = Staff.objects.order_by("surname", "firstname")
        ctx["windows"] = ExamWindow.objects.order_by("-open_from", "-created_at")[:20]
        return ctx


class TeachingAssignmentCreateView(LoginRequiredMixin, UserPassesTestMixin, FormView):
    form_class = TeachingAssignmentMultiForm
    template_name = "results/assign_form.html"
    success_url = reverse_lazy("result:assign-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def form_valid(self, form):
        created = form.save()
        staff = form.cleaned_data["staff"]
        sclass = form.cleaned_data["student_class"]
        role = form.cleaned_data.get("role")
        sess = form.cleaned_data.get("session")
        term = form.cleaned_data.get("term")
        messages.success(self.request, f"Saved {created} assignment(s) for {staff} in {sclass}.")
        log_activity(
            self.request.user,
            "draft",
            f"Assigned {staff} → {sclass} ({role})",
            meta=f"Session={sess or '—'} • Term={term or '—'} • Subjects={len(form.cleaned_data['subjects'])}",
        )
        return super().form_valid(form)


class TeachingAssignmentBulkView(LoginRequiredMixin, UserPassesTestMixin, FormView):
    template_name = "results/assign_bulk.html"
    success_url = reverse_lazy("result:assign-list")
    RowFormSet = BulkTeachingAssignmentFormSet

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, {"formset": self.RowFormSet()})

    def post(self, request, *args, **kwargs):
        formset = self.RowFormSet(request.POST)
        if not formset.is_valid():
            return render(request, self.template_name, {"formset": formset})

        created = updated = 0
        with transaction.atomic():
            for form in formset:
                if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                    continue
                cd = form.cleaned_data
                staff = cd["staff"]
                user = cd.get("user") or getattr(staff, "user", None)
                sclass = cd["student_class"]
                subjects = cd["subjects"]
                role = cd.get("role")
                session = cd.get("session")
                term = cd.get("term")
                active = bool(cd.get("active"))
                valid_from = cd.get("valid_from")
                valid_to = cd.get("valid_to")
                note = (cd.get("note") or "")[:255]

                for subj in subjects:
                    _, was_created = TeachingAssignment.objects.update_or_create(
                        staff=staff,
                        student_class=sclass,
                        subject=subj,
                        role=role,
                        session=session,
                        term=term,
                        defaults={
                            "user": user,
                            "active": active,
                            "valid_from": valid_from,
                            "valid_to": valid_to,
                            "note": note,
                        },
                    )
                    if was_created:
                        created += 1
                    else:
                        updated += 1

        messages.success(self.request, f"Bulk saved. New: {created}, Updated: {updated}.")
        log_activity(
            self.request.user,
            "draft",
            "Bulk teacher assignments",
            meta=f"created={created} updated={updated}",
        )
        return redirect(self.success_url)


class TeachingAssignmentDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = TeachingAssignment
    template_name = "results/confirm_delete.html"
    success_url = reverse_lazy("result:assign-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        msg = f"Deleted assignment • {obj.staff} → {obj.subject} @ {obj.student_class}"
        messages.success(self.request, msg)
        log_activity(request.user, "delete", msg)
        return super().delete(request, *args, **kwargs)


# ======================================================================
# AJAX helper: subjects for class
# ======================================================================
class SubjectsForClassView(LoginRequiredMixin, View):
    def get(self, request):
        try:
            class_id = int(request.GET.get("class_id", "0"))
            window_id = int(request.GET.get("window_id", "0"))
        except ValueError:
            return JsonResponse({"results": []})

        sclass = StudentClass.objects.filter(pk=class_id).first()
        window = ExamWindow.objects.filter(pk=window_id).first()
        if not sclass:
            return JsonResponse({"results": []})

        qs = subjects_for_class(sclass, window=window)

        if not user_is_academic_master(request.user):
            ta_qs = ta_qs_for_user_window(request.user, window).filter(student_class=sclass)
            qs = qs.filter(pk__in=ta_qs.values_list("subject_id", flat=True))

        data = [{"id": s.id, "name": s.name} for s in qs.order_by("name")]
        return JsonResponse({"results": data})


# ======================================================================
# MARK ENTRY: select + grid
# ======================================================================
class MarkEntrySelectView(LoginRequiredMixin, FormView):
    form_class = MarkEntrySelectForm
    template_name = "results/entry_select.html"

    def _restrict_subjects_for_window_class(self, form):
        data = form.data or {}

        win_raw = data.get("window") or data.get("window_id") or ""
        cls_raw = data.get("student_class") or data.get("student_class_id") or ""

        try:
            window_id = int(win_raw)
        except (TypeError, ValueError):
            window_id = 0

        try:
            class_id = int(cls_raw)
        except (TypeError, ValueError):
            class_id = 0

        if not class_id or "subjects" not in form.fields:
            return

        sclass = StudentClass.objects.filter(pk=class_id).first()
        if not sclass:
            return

        window = ExamWindow.objects.filter(pk=window_id).first() if window_id else None
        qs = subjects_for_class(sclass, window=window)

        if not user_is_academic_master(self.request.user):
            ta_qs = ta_qs_for_user_window(self.request.user, window).filter(student_class=sclass)
            qs = qs.filter(pk__in=ta_qs.values_list("subject_id", flat=True))

        form.fields["subjects"].queryset = qs.order_by("name")

    def get(self, request, *args, **kwargs):
        form = self.form_class(user=request.user, data=request.GET or None)
        self._restrict_subjects_for_window_class(form)
        return render(request, self.template_name, {"form": form})

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["user"] = self.request.user
        return kw

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.user = self.request.user
        self._restrict_subjects_for_window_class(form)
        return form

    def form_valid(self, form):
        window = form.cleaned_data["window"]
        sclass = form.cleaned_data["student_class"]
        subjects = list(form.cleaned_data["subjects"])

        current_session, current_term, current_exam = get_current_context()
        if not (current_session and current_term and current_exam):
            form.add_error("window", "Set current Session, Term and Exam first.")
            return self.form_invalid(form)

        if (
            window.session_id != current_session.id
            or window.term_id != current_term.id
            or window.exam_type_id != current_exam.id
            or window.status != WindowStatus.OPEN
        ):
            form.add_error("window", "Only the current active/open exam window can be used.")
            return self.form_invalid(form)

        if not subjects:
            form.add_error("subjects", "Pick at least one subject.")
            return self.form_invalid(form)

        first = subjects[0]
        ids = ",".join(str(s.id) for s in subjects)
        url = (
            reverse(
                "result:entry-grid",
                kwargs={
                    "window_id": window.id,
                    "class_id": sclass.id,
                    "subject_id": first.id,
                },
            )
            + f"?subjects={ids}"
        )
        return redirect(url)


class MarkEntryGridView(LoginRequiredMixin, View):
    template_name = "results/entry_grid.html"

    def _student_display_name(self, stu: Student) -> str:
        first = (getattr(stu, "firstname", None) or getattr(stu, "first_name", None) or "") or ""
        middle = getattr(stu, "middle_name", "") or ""
        last = (getattr(stu, "surname", None) or getattr(stu, "last_name", None) or "") or ""
        parts = [p.strip() for p in (first, middle, last) if p and p.strip()]
        return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"

    def _order_fields_for_student(self) -> List[str]:
        candidates = [
            "surname",
            "last_name",
            "lastname",
            "firstname",
            "first_name",
            "middle_name",
        ]
        present = [f for f in candidates if has_field(Student, f)]
        return present or ["id"]

    def _ensure_student_labels(self, rows: List[dict]) -> List[dict]:
        if not rows:
            return rows
        ids: List[int] = []
        for r in rows:
            sid = r.get("student_id") or getattr(r.get("student", None), "id", None)
            if sid and sid not in ids:
                ids.append(sid)
        labels: Dict[int, str] = {}
        if ids:
            for s in Student.objects.filter(id__in=ids):
                labels[s.id] = self._student_display_name(s)
        for r in rows:
            sid = r.get("student_id")
            if not r.get("student_label"):
                r["student_label"] = labels.get(sid, f"Student #{sid or ''}")
        return rows

    def _fallback_mark_entry_initial(
        self,
        *,
        window: ExamWindow,
        sclass: StudentClass,
        subject: Subject,
    ) -> List[dict]:
        students_qs = Student.objects.filter(current_class=sclass, current_status="active")

        for fname in ("subjects", "subject_choices", "optional_subjects", "elective_subjects"):
            rel = getattr(Student, fname, None)
            if rel is not None:
                try:
                    students_qs = students_qs.filter(**{f"{fname}__id": subject.id})
                    break
                except Exception:
                    pass

        students = students_qs.order_by(*self._order_fields_for_student())

        existing = {
            e.student_id: e
            for e in MarkEntry.objects.filter(window=window, subject=subject, student__in=students).only(
                "id", "student_id", "raw_total", "absent", "excused", "status"
            )
        }
        rows: List[dict] = []
        for stu in students:
            e = existing.get(stu.id)
            rows.append(
                {
                    "entry_id": getattr(e, "id", None),
                    "student_id": stu.id,
                    "student_label": self._student_display_name(stu),
                    "raw_total": getattr(e, "raw_total", None),
                    "absent": bool(getattr(e, "absent", False)) if e else False,
                    "excused": bool(getattr(e, "excused", False)) if e else False,
                    "comment": getattr(e, "comment", "") if e else "",
                }
            )
        return rows

    def _initial_rows_safe(
        self,
        *,
        request,
        window: ExamWindow,
        sclass: StudentClass,
        subject: Subject,
    ) -> List[dict]:
        try:
            rows = build_mark_entry_initial(window=window, student_class=sclass, subject=subject)
            return self._ensure_student_labels(rows)
        except TypeError:
            for cname in ("sclass", "klass", "cls"):
                try:
                    rows = build_mark_entry_initial(window=window, **{cname: sclass}, subject=subject)
                    return self._ensure_student_labels(rows)
                except Exception:
                    continue
        except FieldError:
            pass
        except Exception:
            pass

        return self._ensure_student_labels(
            self._fallback_mark_entry_initial(window=window, sclass=sclass, subject=subject)
        )

    def _window_covers(self, window: ExamWindow, sclass: StudentClass, subject: Subject) -> bool:
        if hasattr(window, "covers_class_subject"):
            return window.covers_class_subject(sclass, subject)

        if hasattr(window, "covers_class") and hasattr(window, "covers_subject"):
            return window.covers_class(sclass) and window.covers_subject(subject)

        cls_ok = (not window.classes.exists()) or window.classes.filter(pk=sclass.pk).exists()
        sub_ok = (not window.subjects.exists()) or window.subjects.filter(pk=subject.pk).exists()
        return cls_ok and sub_ok

    def _load_context(self, request, window_id: int, class_id: int, subject_id: int):
        window = get_object_or_404(ExamWindow, pk=window_id)
        sclass = get_object_or_404(StudentClass, pk=class_id)
        subject = get_object_or_404(Subject, pk=subject_id)

        current_session, current_term, current_exam = get_current_context()
        if current_session and current_term and current_exam:
            if (
                window.session_id != current_session.id
                or window.term_id != current_term.id
                or window.exam_type_id != current_exam.id
            ):
                raise Http404("Selected window is not the current active exam window.")

        if not self._window_covers(window, sclass, subject):
            raise Http404("Selected combination is not covered by this window.")

        if window.status != WindowStatus.OPEN and not user_is_academic_master(request.user):
            messages.error(request, "This exam window is not open for entry.")
            raise Http404()

        if not user_is_academic_master(request.user):
            ok = ta_qs_for_user_window(request.user, window).filter(
                student_class=sclass,
                subject=subject,
            ).exists()
            if not ok:
                messages.error(request, "You are not assigned to this class/subject.")
                raise Http404()

        return window, sclass, subject

    def _selected_subjects(self, request, window: ExamWindow, sclass: StudentClass) -> List[Subject]:
        raw = (request.GET.get("subjects") or request.POST.get("subjects") or "").strip()
        ids = [int(x) for x in raw.split(",") if x.isdigit()]
        if not ids:
            return []

        qs = Subject.objects.filter(id__in=ids)

        class_qs = subjects_for_class(sclass, window=window)
        qs = qs.filter(id__in=class_qs.values_list("id", flat=True))

        if not user_is_academic_master(request.user):
            ta_qs = ta_qs_for_user_window(request.user, window).filter(student_class=sclass)
            qs = qs.filter(id__in=ta_qs.values_list("subject_id", flat=True))
        return list(qs.order_by("name"))

    def _build_nav(self, request, window, sclass, current_subject):
        subjects = self._selected_subjects(request, window, sclass) or [current_subject]
        ids_param = ",".join(str(s.id) for s in subjects)

        nav = []
        cur_idx = 0
        for i, s in enumerate(subjects):
            url = reverse(
                "result:entry-grid",
                kwargs={
                    "window_id": window.id,
                    "class_id": sclass.id,
                    "subject_id": s.id,
                },
            )
            if ids_param:
                url += f"?subjects={ids_param}"
            nav.append(
                {
                    "id": s.id,
                    "name": s.name,
                    "url": url,
                    "active": s.id == current_subject.id,
                }
            )
            if s.id == current_subject.id:
                cur_idx = i

        prev_url = nav[cur_idx - 1]["url"] if cur_idx > 0 else None
        next_url = nav[cur_idx + 1]["url"] if cur_idx < len(nav) - 1 else None
        return nav, prev_url, next_url, ids_param

    def _row_meta(
        self,
        *,
        window: ExamWindow,
        sclass: StudentClass,
        subject: Subject,
        student_ids: List[int],
    ):
        existing = MarkEntry.objects.filter(
            window=window,
            subject=subject,
            student_id__in=student_ids,
        ).only("id", "student_id", "status")
        return {
            e.student_id: {
                "entry_id": e.id,
                "status": (e.status or EntryStatus.DRAFT),
                "approved": (e.status == EntryStatus.APPROVED),
            }
            for e in existing
        }

    def get(self, request, window_id: int, class_id: int, subject_id: int):
        window, sclass, subject = self._load_context(request, window_id, class_id, subject_id)
        nav, prev_url, next_url, ids_param = self._build_nav(request, window, sclass, subject)

        initial_rows = self._initial_rows_safe(request=request, window=window, sclass=sclass, subject=subject)
        formset = MarkEntryFormSet(initial=initial_rows)

        row_meta = self._row_meta(
            window=window,
            sclass=sclass,
            subject=subject,
            student_ids=[r["student_id"] for r in initial_rows],
        )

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
            "is_master": user_is_academic_master(self.request.user),
        }
        return render(request, self.template_name, ctx)

    def post(self, request, window_id: int, class_id: int, subject_id: int):
        window, sclass, subject = self._load_context(request, window_id, class_id, subject_id)
        nav, prev_url, next_url, ids_param = self._build_nav(request, window, sclass, subject)

        base_initial = self._initial_rows_safe(request=request, window=window, sclass=sclass, subject=subject)
        formset = MarkEntryFormSet(request.POST, initial=base_initial)

        if not formset.is_valid():
            row_meta = self._row_meta(
                window=window,
                sclass=sclass,
                subject=subject,
                student_ids=[r["student_id"] for r in base_initial],
            )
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
                "is_master": user_is_academic_master(self.request.user),
            }
            return render(request, self.template_name, ctx)

        formset.save(window=window, subject=subject, user=request.user)

        is_submit = ("submit" in request.POST) or ("submit_next" in request.POST)

        if is_submit:
            qs = MarkEntry.objects.filter(
                window=window,
                subject=subject,
                student__current_class=sclass,
            )
            if not user_is_academic_master(request.user):
                try:
                    fld = MarkEntry._meta.get_field("teacher")
                    remote = getattr(fld.remote_field, "model", None)
                    if remote and isinstance(request.user, remote):
                        qs = qs.filter(teacher=request.user)
                except Exception:
                    pass
            with transaction.atomic():
                qs.update(status=EntryStatus.SUBMITTED)
            messages.success(request, "Marks submitted for approval.")
            log_activity(
                request.user,
                "submit",
                f"Submitted marks · {subject.name} · {sclass.name}",
                meta=f"Window: {window.name}",
            )
        else:
            messages.success(request, "Draft saved.")
            log_activity(
                request.user,
                "draft",
                f"Saved draft · {subject.name} · {sclass.name}",
                meta=f"Window: {window.name}",
            )

        if (("save_next" in request.POST) or ("submit_next" in request.POST)) and next_url:
            return redirect(next_url)

        here = reverse(
            "result:entry-grid",
            kwargs={
                "window_id": window.id,
                "class_id": sclass.id,
                "subject_id": subject.id,
            },
        )
        if ids_param:
            here += f"?subjects={ids_param}"
        return redirect(here)


# ======================================================================
# MODERATION
# ======================================================================
class ModerationQueueView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = MarkEntry
    template_name = "results/moderation_queue.html"
    context_object_name = "entries"
    paginate_by = 50

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_queryset(self):
        qs = MarkEntry.objects.filter(status=EntryStatus.SUBMITTED).select_related(
            "window",
            "student",
            "subject",
            "teacher",
        )
        window_id = self.request.GET.get("window")
        current_win = get_current_window(create=False, user=self.request.user)
        if window_id:
            qs = qs.filter(window_id=window_id)
        elif current_win:
            qs = qs.filter(window=current_win)

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        if class_id:
            qs = qs.filter(student__current_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            filters = Q(subject__name__icontains=q) | Q(subject__code__icontains=q)

            if has_field(Student, "first_name"):
                filters |= Q(student__first_name__icontains=q)
            if has_field(Student, "last_name"):
                filters |= Q(student__last_name__icontains=q)
            if has_field(Student, "firstname"):
                filters |= Q(student__firstname__icontains=q)
            if has_field(Student, "surname"):
                filters |= Q(student__surname__icontains=q)
            if has_field(Student, "registration_number"):
                filters |= Q(student__registration_number__icontains=q)

            filters |= (
                Q(teacher__first_name__icontains=q)
                | Q(teacher__last_name__icontains=q)
                | Q(teacher__username__icontains=q)
            )

            qs = qs.filter(filters)

        if hasattr(MarkEntry, "updated_at"):
            qs = qs.order_by("-updated_at", "-id")
        elif hasattr(MarkEntry, "created_at"):
            qs = qs.order_by("-created_at", "-id")
        else:
            qs = qs.order_by("-id")
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_win = get_current_window(create=False, user=self.request.user)
        ctx.update(
            window=current_win,
            windows=ExamWindow.objects.order_by("-open_from", "-id")[:50],
            classes=StudentClass.objects.order_by("name"),
            subjects=Subject.objects.order_by("name"),
            q=(self.request.GET.get("q") or "").strip(),
            selected={
                "window": self.request.GET.get("window") or (current_win.id if current_win else ""),
                "class": self.request.GET.get("class") or "",
                "subject": self.request.GET.get("subject") or "",
            },
        )
        return ctx


class ModerationActionView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request, pk):
        entry = get_object_or_404(
            MarkEntry.objects.select_related("window", "student", "subject"),
            pk=pk,
        )
        action = (request.POST.get("action") or "").lower().strip()
        reason = (request.POST.get("reason") or "").strip()
        moderated_total_raw = (request.POST.get("moderated_total") or "").strip()

        moderated_total: Optional[Decimal] = None
        if moderated_total_raw:
            try:
                moderated_total = D(moderated_total_raw)
                if moderated_total < 0 or moderated_total > ENTRY_MAX_SCORE:
                    raise InvalidOperation()
            except Exception:
                messages.error(
                    request,
                    f"Moderated total must be a number between 0 and {ENTRY_MAX_SCORE}.",
                )
                return redirect(request.META.get("HTTP_REFERER", safe_reverse("result:moderation-queue")))

        with transaction.atomic():
            if action == "approve":
                if moderated_total is not None:
                    entry.moderated_total = moderated_total
                    if reason:
                        entry.moderation_reason = f"Adjusted at approval: {reason}"[:255]
                else:
                    if not reason:
                        entry.moderation_reason = ""
                entry.status = EntryStatus.APPROVED
                entry.approved_by = request.user
                entry.approved_at = timezone.now()
                entry.save(
                    update_fields=[
                        "status",
                        "approved_by",
                        "approved_at",
                        "moderated_total",
                        "moderation_reason",
                    ]
                )
                messages.success(request, "Entry approved.")
                log_activity(
                    request.user,
                    "approve",
                    f"Approved: {entry.student} · {entry.subject}",
                    meta=f"Window: {entry.window.name}",
                )

            elif action == "reject":
                entry.status = EntryStatus.REJECTED
                entry.moderation_reason = (reason or "Rejected by Academic Master")[:255]
                entry.save(update_fields=["status", "moderation_reason"])
                messages.warning(request, "Entry rejected.")
                log_activity(
                    request.user,
                    "reject",
                    f"Rejected: {entry.student} · {entry.subject}",
                    meta=f"Window: {entry.window.name}",
                )
            else:
                messages.error(request, "Unknown action.")
        return redirect(request.META.get("HTTP_REFERER", safe_reverse("result:moderation-queue")))


class ModerationRejectedView(LoginRequiredMixin, ListView):
    template_name = "results/moderation_rejected.html"
    context_object_name = "entries"
    paginate_by = 25

    def get_queryset(self):
        qs = MarkEntry.objects.filter(status=EntryStatus.REJECTED).select_related(
            "window",
            "student",
            "subject",
            "teacher",
        )

        window_id = self.request.GET.get("window")
        current_win = get_current_window(create=False, user=self.request.user)
        if window_id:
            qs = qs.filter(window_id=window_id)
        elif current_win:
            qs = qs.filter(window=current_win)

        if not user_is_academic_master(self.request.user):
            qs = qs.filter(teacher=self.request.user)

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        if class_id:
            qs = qs.filter(student__current_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            filters = Q(subject__name__icontains=q) | Q(subject__code__icontains=q)

            if has_field(Student, "first_name"):
                filters |= Q(student__first_name__icontains=q)
            if has_field(Student, "last_name"):
                filters |= Q(student__last_name__icontains=q)
            if has_field(Student, "firstname"):
                filters |= Q(student__firstname__icontains=q)
            if has_field(Student, "surname"):
                filters |= Q(student__surname__icontains=q)
            if has_field(Student, "registration_number"):
                filters |= Q(student__registration_number__icontains=q)

            filters |= (
                Q(teacher__first_name__icontains=q)
                | Q(teacher__last_name__icontains=q)
                | Q(teacher__username__icontains=q)
            )

            qs = qs.filter(filters)

        if hasattr(MarkEntry, "updated_at"):
            qs = qs.order_by("-updated_at", "-id")
        elif hasattr(MarkEntry, "created_at"):
            qs = qs.order_by("-created_at", "-id")
        else:
            qs = qs.order_by("-id")
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_win = get_current_window(create=False, user=self.request.user)
        qs_count = self.get_queryset().count()
        ctx.update(
            window=current_win,
            is_master=user_is_academic_master(self.request.user),
            q=(self.request.GET.get("q") or "").strip(),
            rejected_count=qs_count,
            windows=ExamWindow.objects.order_by("-open_from", "-id")[:50],
            classes=StudentClass.objects.order_by("name"),
            subjects=Subject.objects.order_by("name"),
            selected={
                "window": self.request.GET.get("window") or (current_win.id if current_win else ""),
                "class": self.request.GET.get("class") or "",
                "subject": self.request.GET.get("subject") or "",
            },
        )
        return ctx


class ModerationApproveWindowView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request):
        window_id = request.POST.get("window") or request.GET.get("window")
        if window_id:
            window = get_object_or_404(ExamWindow, pk=window_id)
        else:
            window = get_current_window(create=False, user=request.user)

        if not window:
            messages.error(request, "No current window found.")
            return redirect(safe_reverse("result:results-home") or "/")

        with transaction.atomic():
            qs = MarkEntry.objects.select_for_update().filter(window=window, status=EntryStatus.SUBMITTED)
            updated = qs.update(
                status=EntryStatus.APPROVED,
                approved_by=request.user,
                approved_at=timezone.now(),
                moderation_reason="",
            )

        log_activity(
            request.user,
            "approve-bulk",
            title="Approved all submissions",
            meta=f"Window: {window.name} • {updated} entries",
        )
        messages.success(
            request,
            f"Approved {updated} submitted entr{'y' if updated == 1 else 'ies'}.",
        )
        return redirect(safe_reverse("result:results-home") or "/")


class ModerationApproveSelectedView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request):
        ids = request.POST.getlist("ids[]") or request.POST.getlist("ids")
        ids = [int(i) for i in ids if str(i).isdigit()]
        if not ids:
            messages.info(request, "No rows selected.")
            return redirect("result:moderation-queue")

        q = MarkEntry.objects.filter(pk__in=ids, status=EntryStatus.SUBMITTED)
        n = q.count()
        if not n:
            messages.info(request, "Selected rows are not in SUBMITTED state.")
            return redirect("result:moderation-queue")

        with transaction.atomic():
            q.update(
                status=EntryStatus.APPROVED,
                approved_by_id=request.user.id,
                approved_at=timezone.now(),
                moderation_reason="",
            )
        messages.success(request, f"Approved {n} selected entries.")
        log_activity(
            request.user,
            "approve-bulk",
            "Approved selected entries",
            meta=f"count={n}",
        )
        return redirect("result:moderation-queue")


class ApproveWindowEntriesView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request, pk):
        window = get_object_or_404(ExamWindow, pk=pk)
        q = MarkEntry.objects.filter(window=window, status=EntryStatus.SUBMITTED)
        n = q.count()
        if not n:
            messages.info(request, "No submitted entries to approve.")
            return redirect("result:results-index")
        with transaction.atomic():
            q.update(
                status=EntryStatus.APPROVED,
                approved_by_id=request.user.id,
                approved_at=timezone.now(),
                moderation_reason="",
            )
        messages.success(request, f"Approved {n} entries for {window.name}.")
        log_activity(
            request.user,
            "approve-bulk",
            f"Approved {n} entries",
            meta=f"Window: {window.name}",
        )
        return redirect("result:results-index")


class ApproveClassEntriesView(LoginRequiredMixin, UserPassesTestMixin, View):
    def test_func(self):
        return user_is_academic_master(self.request.user)

    def post(self, request, window_id, class_id):
        window = get_object_or_404(ExamWindow, pk=window_id)
        q = MarkEntry.objects.filter(
            window=window,
            student__current_class_id=class_id,
            status=EntryStatus.SUBMITTED,
        )
        subject_id = request.POST.get("subject")
        if subject_id and subject_id.isdigit():
            q = q.filter(subject_id=int(subject_id))

        n = q.count()
        if not n:
            messages.info(request, "No submitted entries for that class/subject.")
            return redirect("result:results-index")

        with transaction.atomic():
            q.update(
                status=EntryStatus.APPROVED,
                approved_by_id=request.user.id,
                approved_at=timezone.now(),
                moderation_reason="",
            )
        messages.success(request, f"Approved {n} entries.")
        log_activity(
            request.user,
            "approve-bulk",
            f"Approved {n} entries",
            meta=f"Window: {window.name} • class {class_id}" + (f" • subject {subject_id}" if subject_id else ""),
        )
        return redirect("result:results-index")


# ======================================================================
# PUBLISH (compute aggregates)
# ======================================================================
def compute_and_publish(window: ExamWindow, user: User) -> Tuple[bool, str]:
    """
    Compute ResultAggregate/ResultSubjectAggregate.

    Rules:
    - only subjects the student actually studies are counted
    - subjects not studied are excluded from total/average
    - published totals are stored on 0–100 display scale
    """
    classes = list(window.student_classes()) or list(StudentClass.objects.all())

    scale = (
        GradeScale.objects.filter(
            Q(session=window.session) | Q(session__isnull=True),
            Q(term=window.term) | Q(term__isnull=True),
        )
        .order_by("-is_default")
        .first()
    )

    entries = MarkEntry.objects.filter(window=window).select_related(
        "student",
        "subject",
        "student__current_class",
    )
    by_student_subject: Dict[Tuple[int, int], MarkEntry] = {
        (e.student_id, e.subject_id): e for e in entries
    }

    def combined_total_raw(
        student: Student,
        subject: Subject,
        sclass: StudentClass,
    ) -> Optional[D]:
        scheme = window.cross_scheme_for_class(sclass) if hasattr(window, "cross_scheme_for_class") else None
        if not scheme:
            me = by_student_subject.get((student.id, subject.id))
            return D(me.final_total()) if me and me.final_total() is not None else None

        total = D("0")
        seen = 0
        for comp in scheme.components.all():
            if comp.source_exam_type_id == window.exam_type_id:
                me = by_student_subject.get((student.id, subject.id))
                score = me.final_total() if me else None
            else:
                src = None
                if hasattr(window, "find_source_window"):
                    src = window.find_source_window(
                        source_exam_type=comp.source_exam_type,
                        student_class=sclass,
                        subject=subject,
                        prefer_same_term=scheme.prefer_same_term,
                    )
                else:
                    qs = ExamWindow.objects.filter(
                        session=window.session,
                        exam_type=comp.source_exam_type,
                    )
                    if scheme.prefer_same_term and window.term_id:
                        qs = qs.filter(term=window.term)
                    src = qs.order_by("-open_from", "-id").first()

                if not src:
                    score = None
                else:
                    me2 = MarkEntry.objects.filter(window=src, student=student, subject=subject).first()
                    score = me2.final_total() if me2 else None

            if score is None:
                if scheme.require_all_components:
                    return None
                continue

            seen += 1
            total += D(score) * (D(comp.weight_pct) / HUND)

        return q2(total) if seen else None

    with transaction.atomic():
        ResultSubjectAggregate.objects.filter(aggregate__window=window).delete()
        ResultAggregate.objects.filter(window=window).delete()

        aggs: List[ResultAggregate] = []

        for sclass in classes:
            students_qs = students_for_window_and_class(window, sclass)

            for stu in students_qs:
                studied_subjects = list(
                    subjects_for_student_in_window(
                        window=window,
                        student=stu,
                        student_class=sclass,
                    )
                )

                per_subj = []
                total_points = D("0")
                total_score = D("0")

                for subj in studied_subjects:
                    raw_total = combined_total_raw(stu, subj, sclass)
                    if raw_total is None:
                        continue

                    final_total = display_score(raw_total, input_max=ENTRY_MAX_SCORE)
                    if final_total is None:
                        continue

                    letter, points, _remark = grade_for_score(final_total, scale=scale)
                    per_subj.append((subj, final_total, letter, D(points)))
                    total_points += D(points)
                    total_score += final_total

                subject_count = len(per_subj)
                if subject_count == 0:
                    continue

                overall_avg = q2(total_score / D(subject_count))
                final_letter, _pts, remark = grade_for_score(overall_avg, scale=scale)

                agg = ResultAggregate.objects.create(
                    window=window,
                    student=stu,
                    subject_count=subject_count,
                    total_score=q2(total_score),
                    overall_average=overall_avg,
                    total_points=q2(total_points),
                    final_letter=final_letter,
                    remarks=remark or "",
                )

                for subj, tot, ltr, pts in per_subj:
                    ResultSubjectAggregate.objects.create(
                        aggregate=agg,
                        subject=subj,
                        total=q2(tot),
                        letter=ltr,
                        points=q2(pts),
                    )
                aggs.append(agg)

        for c in classes:
            class_aggs = [a for a in aggs if a.student.current_class_id == c.id]
            class_aggs.sort(
                key=lambda x: (
                    x.overall_average or QZERO,
                    x.total_score or QZERO,
                ),
                reverse=True,
            )
            rank = 0
            last_key = None
            for a in class_aggs:
                key = (a.overall_average, a.total_score)
                if key != last_key:
                    rank += 1
                    last_key = key
                a.position_in_class = rank
                a.save(update_fields=["position_in_class"])

    return True, "OK"


# ======================================================================
# RESULTS INDEX (published)
# ======================================================================
class ResultsIndexView(LoginRequiredMixin, TemplateView):
    template_name = "results/results_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window = get_current_window(create=False, user=self.request.user)
        is_master = user_is_academic_master(self.request.user)

        published = (
            ResultAggregate.objects.select_related(
                "window",
                "student__current_class",
                "window__exam_type",
            )
            .values(
                "window_id",
                "window__name",
                "window__exam_type__name",
                "student__current_class_id",
                "student__current_class__name",
            )
            .annotate(n=Count("id"), avg=Avg("overall_average"))
            .order_by("window__exam_type__name", "student__current_class__name")
        )

        groups: Dict[int, dict] = {}
        for r in published:
            g = groups.setdefault(
                r["window_id"],
                {
                    "window_id": r["window_id"],
                    "window_name": r["window__name"],
                    "exam_type": r["window__exam_type__name"],
                    "classes": [],
                },
            )
            g["classes"].append(
                {
                    "class_id": r["student__current_class_id"],
                    "class_name": r["student__current_class__name"],
                    "count": r["n"],
                    "avg": float(r["avg"] or 0),
                    "view_url": reverse(
                        "result:class-results",
                        kwargs={
                            "window_id": r["window_id"],
                            "class_id": r["student__current_class_id"],
                        },
                    ),
                }
            )

        pending_classes = []
        if window:
            stats = (
                MarkEntry.objects.filter(window=window)
                .values("student__current_class_id", "student__current_class__name")
                .annotate(
                    submitted=Count("id", filter=Q(status=EntryStatus.SUBMITTED)),
                    approved=Count("id", filter=Q(status=EntryStatus.APPROVED)),
                    rejected=Count("id", filter=Q(status=EntryStatus.REJECTED)),
                )
                .order_by("student__current_class__name")
            )
            for s in stats:
                if s["submitted"] > 0 or s["rejected"] > 0:
                    cls_id = s["student__current_class_id"]
                    pending_classes.append(
                        {
                            "class_id": cls_id,
                            "class_name": s["student__current_class__name"],
                            "submitted": s["submitted"],
                            "approved": s["approved"],
                            "rejected": s["rejected"],
                            "approve_url": reverse(
                                "result:results-approve-class",
                                kwargs={"window_id": window.id, "class_id": cls_id},
                            ),
                        }
                    )

        approved_in_window = (
            MarkEntry.objects.filter(window=window, status=EntryStatus.APPROVED).count()
            if window
            else 0
        )

        ctx.update(
            groups=groups,
            exam_window=window,
            is_master=is_master,
            pending_classes=pending_classes,
            approved_in_window=approved_in_window,
            can_publish=bool(
                is_master and window and approved_in_window and window.status != WindowStatus.PUBLISHED
            ),
            publish_post_url=(safe_reverse("result:window-status", pk=window.id) if window else ""),
            approve_window_url=(safe_reverse("result:results-approve-window", pk=window.id) if window else ""),
            moderation_queue_url=safe_reverse("result:moderation-queue"),
            moderation_rejected_url=safe_reverse("result:moderation-rejected"),
        )
        return ctx


# ======================================================================
# CLASS RESULTS (published broadsheet)
# ======================================================================
class ClassResultsView(LoginRequiredMixin, TemplateView):
    template_name = "results/class_results.html"

    def _name_parts(self, stu):
        last = (
            getattr(stu, "surname", None)
            or getattr(stu, "last_name", None)
            or getattr(stu, "lastname", None)
            or ""
        )
        first = (
            getattr(stu, "firstname", None)
            or getattr(stu, "first_name", None)
            or ""
        )
        middle = getattr(stu, "middle_name", None) or ""
        return str(last).strip(), str(first).strip(), str(middle).strip()

    def _full_name(self, stu):
        last, first, middle = self._name_parts(stu)
        parts = [p for p in (last, first, middle) if p]
        return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window = get_object_or_404(ExamWindow, pk=self.kwargs["window_id"])
        sclass = get_object_or_404(StudentClass, pk=self.kwargs["class_id"])

        aggs = (
            ResultAggregate.objects.filter(window=window, student__current_class=sclass)
            .select_related("student")
            .order_by("position_in_class", "student__surname", "student__firstname")
        )

        subjects = list(subjects_for_class(sclass, window=window))
        if not subjects:
            subj_ids = (
                ResultSubjectAggregate.objects.filter(
                    aggregate__window=window,
                    aggregate__student__current_class=sclass,
                )
                .values_list("subject_id", flat=True)
                .distinct()
            )
            subjects = list(Subject.objects.filter(id__in=list(subj_ids)).order_by("name"))

        sa_qs = ResultSubjectAggregate.objects.filter(
            aggregate__window=window,
            aggregate__student__current_class=sclass,
        ).select_related("aggregate", "subject")

        by_student_subject_final = {
            (sa.aggregate.student_id, sa.subject_id): (
                q2(sa.total or 0),
                (sa.letter or "").upper(),
            )
            for sa in sa_qs
        }

        rows = []
        per_subject_sums = defaultdict(lambda: D("0"))
        per_subject_counts = defaultdict(int)
        grade_hist = {"A": 0, "B": 0, "C": 0, "D": 0, "E": 0, "F": 0}
        male = female = 0
        class_total = D("0")

        for a in aggs:
            stu = a.student
            sx = sex_letter(stu)
            if sx == "M":
                male += 1
            elif sx == "F":
                female += 1

            studied_ids = set(
                subjects_for_student_in_window(
                    window=window,
                    student=stu,
                    student_class=sclass,
                ).values_list("id", flat=True)
            )

            last, first, mid = self._name_parts(stu)
            name_full = self._full_name(stu)
            first_display = first or mid or last
            last_display = last or first

            cells = []
            total_sum = q2(a.total_score or 0)

            for s in subjects:
                key = (stu.id, s.id)

                if s.id not in studied_ids:
                    cells.append(
                        {
                            "score": None,
                            "letter": "",
                            "display": "--",
                            "not_taken": True,
                            "missing": False,
                        }
                    )
                    continue

                fin_pair = by_student_subject_final.get(key)
                if not fin_pair:
                    cells.append(
                        {
                            "score": None,
                            "letter": "",
                            "display": "",
                            "not_taken": False,
                            "missing": True,
                        }
                    )
                    continue

                fin_total = fin_pair[0]
                fin_letter = fin_pair[1]

                cells.append(
                    {
                        "score": float(q2(fin_total)),
                        "letter": fin_letter,
                        "display": f"{q2(fin_total)}",
                        "not_taken": False,
                        "missing": False,
                    }
                )

                per_subject_sums[s.id] += fin_total
                per_subject_counts[s.id] += 1

            avg = q2(a.overall_average or 0)
            letter = (a.final_letter or "").upper()
            if letter in grade_hist:
                grade_hist[letter] += 1

            class_total += total_sum

            rows.append(
                {
                    "student": stu,
                    "name_full": name_full,
                    "name_first": first_display,
                    "name_last": last_display,
                    "sex": sx,
                    "scores": cells,
                    "studied_count": int(a.subject_count or len(studied_ids)),
                    "total": float(q2(total_sum)),
                    "average": float(q2(avg)),
                    "letter": letter,
                    "position": a.position_in_class,
                    "status": result_status_label(letter),
                }
            )

        rows.sort(key=lambda r: (r["average"], r["total"]), reverse=True)

        subject_totals = []
        subj_avgs = []
        for s in subjects:
            total = q2(per_subject_sums[s.id])
            n = per_subject_counts[s.id]
            subject_totals.append(float(total))
            subj_avgs.append(
                {
                    "label": s.name,
                    "value": float(q1(total / D(n))) if n else 0.0,
                }
            )

        class_avg = float(
            q1(
                (sum(D(str(r["average"])) for r in rows) / D(len(rows)))
                if rows
                else D("0")
            )
        )

        top_students = sorted(
            [{"label": r["name_full"], "value": r["average"]} for r in rows],
            key=lambda x: x["value"],
            reverse=True,
        )
        top_name = top_students[0]["label"] if top_students else ""
        top_avg = top_students[0]["value"] if top_students else 0.0

        total_students = len(rows) or 1
        passes = sum(1 for r in rows if (r["letter"] in pass_letters()))
        pass_rate = q1((D(passes) / D(total_students) * D("100")) if rows else D("0"))
        fail_rate = q1((D(total_students - passes) / D(total_students) * D("100")) if rows else D("0"))

        med = D("0")
        if rows:
            avs = sorted(D(str(r["average"])) for r in rows)
            m = len(avs) // 2
            med = avs[m] if len(avs) % 2 else (avs[m - 1] + avs[m]) / 2

        a_share = q1(
            (D(grade_hist.get("A", 0)) / D(total_students) * D("100")) if rows else D("0")
        )

        male_pct = q1((D(male) / D(total_students) * D("100")) if rows else D("0"))
        female_pct = q1((D(female) / D(total_students) * D("100")) if rows else D("0"))

        pdf_url = safe_reverse(
            "result:class-results-pdf",
            window_id=window.id,
            class_id=sclass.id,
        )

        class_teacher = class_teacher_staff_for_window_class(
            window=window,
            student_class=sclass,
        )

        ctx.update(
            window=window,
            student_class=sclass,
            class_teacher=class_teacher,
            subjects=subjects,
            rows=rows,
            subject_totals=[float(q2(x)) for x in subject_totals],
            class_total=q2(class_total),
            summary={
                "count": len(rows),
                "subj_avgs": subj_avgs,
                "class_avg": class_avg,
                "top_student_name": top_name,
                "top_avg": top_avg,
                "pass_rate": float(pass_rate),
                "fail_rate": float(fail_rate),
                "median_avg": float(q1(med)),
                "a_share": float(a_share),
                "gender": {
                    "male": male,
                    "female": female,
                    "male_pct": float(male_pct),
                    "female_pct": float(female_pct),
                },
                "grade_hist": grade_hist,
            },
            class_pdf_url=pdf_url,
            can_export_pdf=bool(rows),
        )
        return ctx


# ======================================================================
# COMBINED (cross-window) RESULTS
# ======================================================================
SCHOOL_TITLE = "ELEMENTS LAKEZONE PRE & PRIMARY SCHOOL"


class CombinedResultsIndexView(LoginRequiredMixin, TemplateView):
    template_name = "results/combined_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        session, term, _ = get_current_context()
        is_master = user_is_academic_master(self.request.user)

        schemes = (
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class")
            .filter(is_active=True)
            .order_by("target_exam_type__name", "student_class__name", "name")
        )

        if is_master:
            base_classes = StudentClass.objects.order_by("name")
        else:
            ta_classes = (
                ta_qs_for_user(self.request.user)
                .values_list("student_class_id", flat=True)
                .distinct()
            )
            base_classes = StudentClass.objects.filter(id__in=ta_classes).order_by("name")

        groups = []
        for sch in schemes:
            if sch.student_class:
                classes = [sch.student_class]
                if not is_master and not base_classes.filter(pk=sch.student_class_id).exists():
                    continue
            else:
                classes = list(base_classes)

            exam_type_ids = list(sch.components.values_list("source_exam_type_id", flat=True))
            data_qs = MarkEntry.objects.filter(
                window__session=session,
                window__exam_type_id__in=exam_type_ids,
            )
            if sch.prefer_same_term and term:
                data_qs = data_qs.filter(window__term=term)

            per_class_counts = {
                row["student__current_class_id"]: row["n"]
                for row in data_qs.values("student__current_class_id").annotate(n=Count("id"))
            }

            rows = []
            for c in classes:
                rows.append(
                    {
                        "class_id": c.id,
                        "class_name": c.name,
                        "count": per_class_counts.get(c.id, 0),
                        "view_url": safe_reverse(
                            "result:combine-class",
                            kwargs={"scheme_id": sch.id, "class_id": c.id},
                        ),
                    }
                )

            groups.append(
                {
                    "scheme_id": sch.id,
                    "scheme_name": sch.name,
                    "target_exam_type": sch.target_exam_type.name,
                    "class_rows": rows,
                }
            )

        ctx.update(
            groups=groups,
            schemes=schemes,
            session=session,
            term=term,
            is_master=is_master,
        )
        return ctx


class CombinedClassResultsView(LoginRequiredMixin, View):
    template_name = "results/combined_class.html"

    def _choose_window_for_component(
        self,
        *,
        request,
        comp: CrossWindowComponent,
        sclass: StudentClass,
        session,
        term,
        subjects,
        scheme: CrossWindowScheme,
    ):
        override = request.GET.get(f"win_{comp.id}")
        if override and override.isdigit():
            w = ExamWindow.objects.filter(pk=int(override)).first()
            if w:
                return w

        qs = ExamWindow.objects.filter(
            session=session,
            exam_type=comp.source_exam_type,
        ).order_by("-open_from", "-id")
        qs_same = qs.filter(term=term) if scheme.prefer_same_term and term else qs

        def first_ok(cands):
            for w in cands:
                if not w.covers_class(sclass):
                    continue
                if MarkEntry.objects.filter(
                    window=w,
                    student__current_class=sclass,
                    subject__in=subjects,
                ).exists():
                    return w
            for w in cands:
                if w.covers_class(sclass):
                    return w
            return None

        chosen = first_ok(qs_same)
        if not chosen and qs is not qs_same:
            chosen = first_ok(qs)
        return chosen

    def _show_cell_value(self, e: Optional[MarkEntry]) -> Optional[D]:
        if not e or e.absent or e.excused:
            return None
        val = e.raw_total if e.raw_total is not None else e.final_total()
        if val is None:
            return None
        return display_score(D(val), input_max=ENTRY_MAX_SCORE)

    def _weight_value(self, e: Optional[MarkEntry]) -> Optional[D]:
        if not e or e.absent or e.excused:
            return None
        val = e.final_total()
        if val is None:
            return None
        return display_score(D(val), input_max=ENTRY_MAX_SCORE)

    def get(self, request, scheme_id: int, class_id: int):
        scheme = get_object_or_404(
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class"),
            pk=scheme_id,
            is_active=True,
        )
        sclass = get_object_or_404(StudentClass, pk=class_id)
        session, term, _ = get_current_context()

        components = list(scheme.components.all().order_by("id"))

        name_fields = [
            f
            for f in ("firstname", "middle_name", "surname", "first_name", "last_name")
            if has_field(Student, f)
        ] or ["id"]

        students = list(
            Student.objects.filter(current_class=sclass, current_status="active").order_by(*name_fields)
        )

        base_subjects = list(subjects_for_class(sclass, window=None))
        if base_subjects:
            subjects = base_subjects
        else:
            subj_ids = set(
                Subject.objects.filter(
                    mark_entries__student__current_class=sclass,
                    mark_entries__window__session=session,
                ).values_list("id", flat=True)
            )
            subjects = list(Subject.objects.filter(id__in=subj_ids).order_by("name")) or list(
                Subject.objects.all().order_by("name")
            )

        if not components or not students or not subjects:
            per_subject_cols = (len(components) + 1) if components else 1
            return render(
                request,
                self.template_name,
                {
                    "scheme": scheme,
                    "student_class": sclass,
                    "components": components,
                    "subjects": subjects,
                    "rows": [],
                    "empty_state": (
                        "No combined data yet for this class/scheme."
                        if components
                        else "This scheme has no components yet."
                    ),
                    "per_subject_cols": per_subject_cols,
                    "empty_colspan": 3 + (len(subjects) * per_subject_cols) + 5,
                    "session": session,
                    "term": term,
                    "components_count": len(components),
                    "subjects_count": len(subjects),
                    "students_count": 0,
                    "subject_totals": [D("0.0")] * max(len(subjects), 1),
                    "class_total": D("0.0"),
                    "class_avg": D("0.0"),
                    "class_gpa": D("0.00"),
                    "pass_rate": D("0.0"),
                    "school_title": SCHOOL_TITLE,
                    "exam_heading": f"{sclass.name.upper()} {scheme.target_exam_type.name.upper()} — {timezone.now():%B %Y}",
                    "top_students": [],
                    "summary": {
                        "subj_avgs": [],
                        "grade_hist": {},
                        "gender": {"male": 0, "female": 0},
                        "best_subject": None,
                    },
                },
            )

        comp_windows: Dict[int, Optional[ExamWindow]] = {}
        for comp in components:
            w = self._choose_window_for_component(
                request=request,
                comp=comp,
                sclass=sclass,
                session=session,
                term=term,
                subjects=subjects,
                scheme=scheme,
            )
            comp.resolved_window = w
            comp_windows[comp.id] = w

        window_ids = [w.id for w in comp_windows.values() if w]
        bucket: Dict[Tuple[int, int, int], MarkEntry] = {}
        if window_ids:
            for e in MarkEntry.objects.filter(window_id__in=window_ids).only(
                "id",
                "window_id",
                "student_id",
                "subject_id",
                "status",
                "absent",
                "excused",
                "raw_total",
                "moderated_total",
            ):
                bucket[(e.window_id, e.student_id, e.subject_id)] = e

        scale = (
            GradeScale.objects.filter(
                Q(session=session) | Q(session__isnull=True),
                Q(term=term) | Q(term__isnull=True),
            )
            .order_by("-is_default")
            .first()
        )

        rows = []
        subj_totals: Dict[int, D] = {s.id: D("0") for s in subjects}
        subj_counts: Dict[int, int] = {s.id: 0 for s in subjects}
        class_total = D("0")

        for stu in students:
            per_subj = []
            grand = D("0")
            studied_count = 0

            for subj in subjects:
                studies_this = student_studies_subject(
                    student=stu,
                    session=session,
                    student_class=sclass,
                    subject=subj,
                )

                if not studies_this:
                    per_subj.append(
                        {
                            "subject": subj,
                            "cells": [
                                {
                                    "label": comp.label or comp.source_exam_type.name,
                                    "raw": None,
                                    "show": "--",
                                    "absent": False,
                                    "excused": False,
                                    "not_taken": True,
                                }
                                for comp in components
                            ],
                            "total": None,
                            "display_total": "--",
                            "not_taken": True,
                        }
                    )
                    continue

                studied_count += 1
                cells = []
                weighted = D("0")
                seen = 0
                required_missing = False

                for comp in components:
                    w = comp_windows.get(comp.id)
                    e = bucket.get((w.id, stu.id, subj.id)) if w else None

                    disp = self._show_cell_value(e)
                    if disp is None:
                        cells.append(
                            {
                                "label": comp.label or comp.source_exam_type.name,
                                "raw": None,
                                "show": "",
                                "absent": bool(getattr(e, "absent", False)) if e else False,
                                "excused": bool(getattr(e, "excused", False)) if e else False,
                                "not_taken": False,
                            }
                        )
                    else:
                        cells.append(
                            {
                                "label": comp.label or comp.source_exam_type.name,
                                "raw": disp,
                                "show": disp.quantize(D("0.1"), rounding=ROUND_HALF_UP),
                                "absent": False,
                                "excused": False,
                                "not_taken": False,
                            }
                        )

                    wv = self._weight_value(e)
                    if wv is None:
                        if scheme.require_all_components:
                            required_missing = True
                    else:
                        weighted += wv * ((D(comp.weight_pct) or D("0")) / HUND)
                        seen += 1

                if required_missing or seen == 0:
                    sj_total = D("0.0")
                else:
                    sj_total = weighted.quantize(D("0.1"), rounding=ROUND_HALF_UP)

                per_subj.append(
                    {
                        "subject": subj,
                        "cells": cells,
                        "total": sj_total,
                        "display_total": sj_total,
                        "not_taken": False,
                    }
                )
                subj_totals[subj.id] += sj_total
                subj_counts[subj.id] += 1
                grand += sj_total

            avg = (
                grand / D(studied_count)
            ).quantize(D("0.1"), rounding=ROUND_HALF_UP) if studied_count else D("0.0")

            letter, pts, remark = grade_for_score(avg, scale=scale)
            rows.append(
                {
                    "student": stu,
                    "sex": sex_letter(stu),
                    "subjects": per_subj,
                    "studied_count": studied_count,
                    "total_all": grand.quantize(D("0.1"), rounding=ROUND_HALF_UP),
                    "avg": avg,
                    "grade_letter": (letter or "").upper(),
                    "gpa_points": D(pts),
                    "remark": remark,
                }
            )
            class_total += grand

        rows.sort(key=lambda r: (r["avg"], r["total_all"]), reverse=True)
        for i, r in enumerate(rows, start=1):
            r["position"] = i

        subject_totals = [
            subj_totals[s.id].quantize(D("0.1"), rounding=ROUND_HALF_UP)
            for s in subjects
        ]
        per_subject_cols = len(components) + 1
        empty_colspan = 3 + (len(subjects) * per_subject_cols) + 5

        def _sum(key):
            return sum((r[key] for r in rows), D("0"))

        class_avg = (
            _sum("avg") / D(len(rows))
        ).quantize(D("0.1"), rounding=ROUND_HALF_UP) if rows else D("0.0")
        class_gpa = _sum("gpa_points").quantize(D("0.01")) if rows else D("0.00")

        if rows:
            passes = sum(
                1 for r in rows if (r.get("grade_letter") or "").upper() in pass_letters()
            )
            pass_rate = (
                D(passes) / D(len(rows)) * D("100")
            ).quantize(D("0.1"), rounding=ROUND_HALF_UP)
        else:
            pass_rate = D("0.0")

        exam_raw = (scheme.target_exam_type.name or "").strip()
        exam_clean = re.sub(r"\s+examinations?$", "", exam_raw, flags=re.I).upper()
        exam_heading = f"{sclass.name.upper()} {exam_clean} EXAMINATIONS — {timezone.now():%B %Y}"

        top5 = rows[:5]
        top_students = [
            {
                "name": (
                    f"{getattr(r['student'], 'surname', '')} "
                    f"{getattr(r['student'], 'firstname', getattr(r['student'], 'first_name', ''))}"
                ).strip(),
                "avg": float(r["avg"]),
                "grade": (r.get("grade_letter") or "").upper() or None,
            }
            for r in top5
        ]

        if rows:
            subj_avgs = [
                {
                    "label": s.name,
                    "value": float((subj_totals[s.id] / D(subj_counts[s.id])).quantize(D("0.1")))
                    if subj_counts[s.id]
                    else 0.0,
                }
                for s in subjects
            ]
        else:
            subj_avgs = []

        best_subject = max(subj_avgs, key=lambda x: x["value"]) if subj_avgs else None

        grade_hist = {"A": 0, "B": 0, "C": 0, "D": 0, "E": 0, "F": 0}
        male = female = 0
        for r in rows:
            gl = (r.get("grade_letter") or "").upper()
            if gl in grade_hist:
                grade_hist[gl] += 1
            sx = (r.get("sex") or "")
            if sx == "M":
                male += 1
            elif sx == "F":
                female += 1

        summary = {
            "subj_avgs": subj_avgs,
            "grade_hist": grade_hist,
            "gender": {"male": male, "female": female},
            "best_subject": best_subject,
        }

        return render(
            request,
            self.template_name,
            {
                "scheme": scheme,
                "student_class": sclass,
                "session": session,
                "term": term,
                "components": components,
                "subjects": subjects,
                "rows": rows,
                "subject_totals": subject_totals,
                "class_total": class_total.quantize(D("0.1"), rounding=ROUND_HALF_UP),
                "class_avg": class_avg,
                "class_gpa": class_gpa,
                "pass_rate": pass_rate,
                "per_subject_cols": per_subject_cols,
                "empty_colspan": empty_colspan,
                "components_count": len(components),
                "subjects_count": len(subjects),
                "students_count": len(rows),
                "school_title": SCHOOL_TITLE,
                "exam_heading": exam_heading,
                "top_students": top_students,
                "summary": summary,
            },
        )


# ======================================================================
# CROSS-WINDOW SCHEME CRUD
# ======================================================================
class CrossWindowSchemeListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    model = CrossWindowScheme
    template_name = "results/xscheme_list.html"
    context_object_name = "schemes"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_queryset(self):
        return CrossWindowScheme.objects.select_related(
            "target_exam_type",
            "student_class",
        ).order_by("target_exam_type__name", "student_class__name", "name")


class CrossWindowSchemeCreateView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "results/xscheme_form.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "form": CrossWindowSchemeForm(),
                "formset": CrossWindowComponentFormSet(),
                "mode": "create",
            },
        )

    def post(self, request):
        form = CrossWindowSchemeForm(request.POST)
        formset = CrossWindowComponentFormSet(request.POST)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                scheme = form.save()
                formset.instance = scheme
                formset.save()
            messages.success(request, "Cross-window scheme saved.")
            log_activity(
                request.user,
                "save",
                f"Created combine scheme • {scheme.name}",
                meta=f"Target: {scheme.target_exam_type} • Class: {scheme.student_class or 'All'}",
            )
            return redirect("result:combine-list")
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "mode": "create"},
        )


class CrossWindowSchemeUpdateView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "results/xscheme_form.html"

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def get_object(self, pk):
        return get_object_or_404(CrossWindowScheme, pk=pk)

    def get(self, request, pk):
        scheme = self.get_object(pk)
        return render(
            request,
            self.template_name,
            {
                "form": CrossWindowSchemeForm(instance=scheme),
                "formset": CrossWindowComponentFormSet(instance=scheme),
                "scheme": scheme,
                "mode": "edit",
            },
        )

    def post(self, request, pk):
        scheme = self.get_object(pk)
        form = CrossWindowSchemeForm(request.POST, instance=scheme)
        formset = CrossWindowComponentFormSet(request.POST, instance=scheme)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                scheme = form.save()
                formset.instance = scheme
                formset.save()
            messages.success(request, "Cross-window scheme updated.")
            log_activity(
                request.user,
                "save",
                f"Updated combine scheme • {scheme.name}",
                meta=f"Target: {scheme.target_exam_type} • Class: {scheme.student_class or 'All'}",
            )
            return redirect("result:combine-list")
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "formset": formset,
                "scheme": scheme,
                "mode": "edit",
            },
        )


class CrossWindowSchemeDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = CrossWindowScheme
    template_name = "results/confirm_delete.html"
    success_url = reverse_lazy("result:combine-list")

    def test_func(self):
        return user_is_academic_master(self.request.user)

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(self.request, f"Deleted cross-window scheme • {obj.name}.")
        log_activity(request.user, "delete", f"Deleted combine scheme • {obj.name}")
        return super().delete(request, *args, **kwargs)


# ======================================================================
# CLASS RESULTS PDF EXPORT
# ======================================================================
class ClassResultsPDFView(LoginRequiredMixin, View):
    template_name = "results/class_results_pdf.html"

    def get(self, request, window_id: int, class_id: int):
        base_view = ClassResultsView()
        base_view.request = request
        base_view.kwargs = {"window_id": window_id, "class_id": class_id}
        ctx = base_view.get_context_data()

        if not ctx.get("rows"):
            messages.error(request, "No published results found for this class.")
            raise Http404("No published results for PDF export")

        window = ctx["window"]
        sclass = ctx["student_class"]

        ctx["is_pdf"] = True
        ctx.setdefault("school_title", SCHOOL_TITLE)
        ctx["generated_at"] = timezone.now()
        ctx["generated_by"] = request.user
        ctx["pdf_title"] = f"{sclass.name} • {window.session} • {window.term} • {window.exam_type}"

        html = render_to_string(self.template_name, ctx, request=request)

        try:
            pdf_bytes = HTML(
                string=html,
                base_url=request.build_absolute_uri("/"),
            ).write_pdf()
        except Exception as exc:
            logger.exception("Failed to render class results PDF")
            if settings.DEBUG:
                return HttpResponse(
                    f"WeasyPrint error: {exc}",
                    content_type="text/plain",
                    status=500,
                )
            return HttpResponse(
                "PDF export failed. Please contact the system administrator.",
                content_type="text/plain",
                status=500,
            )

        base_filename = f"{sclass.name}_{window.session}_{window.term}_{window.exam_type}"
        base_filename = slugify(str(base_filename)) or "class_results"
        filename = f"{base_filename}.pdf"

        disposition = "inline"
        dl_param = (request.GET.get("download") or "").lower()
        if dl_param in {"1", "true", "yes", "download"}:
            disposition = "attachment"

        try:
            log_activity(
                request.user,
                "export",
                f"Exported class broadsheet PDF • {sclass.name}",
                meta=f"{window.session} • {window.term} • {window.exam_type}",
            )
        except Exception:
            logger.exception("Failed to log class PDF export")

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        return response
    



class StudentResultDetailView(LoginRequiredMixin, TemplateView):
    template_name = "results/student_result_detail.html"

    def _full_name(self, stu):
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
        parts = [str(p).strip() for p in (first, middle, last) if str(p).strip()]
        return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        window = get_object_or_404(ExamWindow, pk=self.kwargs["window_id"])
        student = get_object_or_404(Student, pk=self.kwargs["student_id"])

        aggregate = get_object_or_404(
            ResultAggregate.objects.select_related(
                "window",
                "student",
                "student__current_class",
            ),
            window=window,
            student=student,
        )

        student_class = (
            getattr(aggregate.student, "current_class", None)
            or getattr(student, "current_class", None)
        )

        subject_rows_qs = (
            ResultSubjectAggregate.objects.filter(aggregate=aggregate)
            .select_related("subject")
            .order_by("subject__name")
        )

        subject_rows = []
        passed_count = 0
        failed_count = 0

        computed_total_score = D("0")
        computed_total_points = D("0")
        counted_subjects = 0

        for row in subject_rows_qs:
            letter = (row.letter or "").upper()
            score = q2(row.total or 0)
            points = q2(row.points or 0)

            counted_subjects += 1
            computed_total_score += score
            computed_total_points += points

            if letter and letter in pass_letters():
                passed_count += 1
            elif letter:
                failed_count += 1

            subject_rows.append(
                {
                    "subject": row.subject,
                    "score": score,
                    "letter": letter,
                    "points": points,
                    "status": result_status_label(letter),
                }
            )

        computed_total_score = q2(computed_total_score)
        computed_total_points = q2(computed_total_points)

        if counted_subjects > 0:
            computed_average = q2(computed_total_score / D(counted_subjects))
        else:
            computed_average = D("0.00")

        agg_total_score = aggregate.total_score
        agg_average = aggregate.overall_average
        agg_total_points = aggregate.total_points
        agg_letter = (aggregate.final_letter or "").upper()
        agg_remark = (aggregate.remarks or "").strip()

        final_total_score = q2(
            agg_total_score if agg_total_score is not None else computed_total_score
        )
        final_average = q2(
            agg_average if agg_average is not None else computed_average
        )
        final_total_points = q2(
            agg_total_points if agg_total_points is not None else computed_total_points
        )

        if not agg_letter and counted_subjects > 0:
            agg_letter, _pts, derived_remark = grade_for_score(final_average)
        else:
            derived_remark = result_status_label(agg_letter)

        final_remark = agg_remark or derived_remark or result_status_label(agg_letter)

        class_size = 0
        top_students = []
        class_teacher = None
        back_url = safe_reverse("result:results-index")

        if student_class:
            class_qs = ResultAggregate.objects.filter(
                window=window,
                student__current_class=student_class,
            ).select_related("student")

            class_size = class_qs.count()

            class_teacher = class_teacher_staff_for_window_class(
                window=window,
                student_class=student_class,
            )

            back_url = safe_reverse(
                "result:class-results",
                window_id=window.id,
                class_id=student_class.id,
            )

            leaders = class_qs.order_by(
                "position_in_class",
                "-overall_average",
                "-total_score",
                "student__surname",
                "student__firstname",
            )[:5]

            for a in leaders:
                leader_avg = q2(
                    a.overall_average if a.overall_average is not None else 0
                )
                top_students.append(
                    {
                        "name": self._full_name(a.student),
                        "position": a.position_in_class,
                        "average": leader_avg,
                        "is_current": a.student_id == student.id,
                    }
                )

        summary = {
            "position": aggregate.position_in_class,
            "class_size": class_size,
            "subject_count": int(aggregate.subject_count or counted_subjects),
            "total_score": final_total_score,
            "average": final_average,
            "total_points": final_total_points,
            "letter": agg_letter,
            "remark": final_remark,
            "passed_count": passed_count,
            "failed_count": failed_count,
        }

        ctx.update(
            window=window,
            student=student,
            student_name=self._full_name(student),
            student_class=student_class,
            aggregate=aggregate,
            summary=summary,
            subject_rows=subject_rows,
            class_teacher=class_teacher,
            top_students=top_students,
            back_url=back_url,
        )
        return ctx