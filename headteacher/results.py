# apps/headteacher/results.py
"""
HeadTeacher results/assignments wrapper views.

Goals
- Reuse teachers.views logic 1:1 (no copy-paste of business rules)
- Admit HeadTeachers (and superusers / academic master / staff with assignments)
- Keep all links & redirects in the headteacher namespace
- Use separate HT templates for branding/layout
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import redirect, render, get_object_or_404
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import FormView

# ── Reuse teacher logic (mixins/helpers + feature views) ─────────────────────
from teachers.views import (
    # helpers
    _my_assignments_qs,
    _entries_for_user,
    _teacher_assignments_for,
    user_is_academic_master,
    # feature views we subclass and lightly tweak
    MyAssignmentsView as TeacherAssignmentsView,
    TeacherWindowsView,
    TeacherWindowDetailView,
    TeacherClassResultsView,
    TeacherCombinedClassResultsView,
    TeachersResultsIndexView,
    TeacherCombinedResultsIndexView,
    TeacherRejectedListView,
    TeacherMarkEntryGridView,
)

from teachers.forms import (
    TeacherMarkEntrySelectForm as MarkEntrySelectForm,
)

# ── Models we touch when rebuilding links / filtering ────────────────────────
from apps.corecode.models import StudentClass, Subject
from apps.result.models import (
    ExamWindow,
    WindowStatus,
    ResultAggregate,
    EntryStatus,
)

try:
    from accounts.models import TeacherUser, HeadTeacherUser
except Exception:
    TeacherUser = None
    HeadTeacherUser = None


# ─────────────────────────────────────────────────────────────────────────────
# Access helpers + URL reversing
# ─────────────────────────────────────────────────────────────────────────────

def _is_headteacher(u) -> bool:
    if not getattr(u, "is_authenticated", False):
        return False
    if HeadTeacherUser is not None:
        return HeadTeacherUser.objects.filter(pk=getattr(u, "pk", None)).exists()
    return hasattr(u, "headteacheruser")


def _is_teacher(u) -> bool:
    if not getattr(u, "is_authenticated", False):
        return False
    if TeacherUser is not None:
        return TeacherUser.objects.filter(pk=getattr(u, "pk", None)).exists()
    return hasattr(u, "teacheruser")


# Canonical keys → actual headteacher URL names (match headteacher/urls.py)
_NAME_MAP = {
    "assignments":        "headteacher_assignments",
    "windows":            "headteacher_results_windows",
    "window_detail":      "headteacher_results_window_detail",
    "entry_select":       "headteacher_results_entry_select",
    "entry_grid":         "headteacher_results_entry_grid",
    "entry_subjects_api": "headteacher_results_entry_subjects_api",
    "rejected_list":      "headteacher_results_rejected_list",
    "class_results":      "headteacher_results_class",
    "combined_class":     "headteacher_results_combined_class",
    "results_index":      "headteacher_results_index",
    "combined_index":     "headteacher_results_combined_index",
}

def _ht_reverse(key: str, *args, **kwargs) -> str:
    """Prefer headteacher names; fall back to teachers; else '#'. """
    name = _NAME_MAP.get(key)
    if name:
        try:
            return reverse(name, *args, **kwargs)
        except NoReverseMatch:
            pass
    for nm in (f"headteacher:{key}", f"teachers:{key}", key):
        try:
            return reverse(nm, *args, **kwargs)
        except NoReverseMatch:
            continue
    return "#"


class HTAccessPatchMixin:
    """
    First-base mixin for HT views.
    Provides test_func/handle_no_permission so UserPassesTestMixin guards allow:
      - superuser / academic master
      - HeadTeacherUser / TeacherUser
      - anyone with teaching assignments
    """
    def test_func(self):
        u = self.request.user
        if getattr(u, "is_superuser", False) or user_is_academic_master(u):
            return True
        if _is_headteacher(u) or _is_teacher(u):
            return True
        if _my_assignments_qs(u).exists():
            return True
        return False

    def handle_no_permission(self):
        messages.error(self.request, "Access denied: not a Head Teacher.")
        try:
            return redirect(reverse("home-index"))
        except Exception:
            return redirect("/")


# ─────────────────────────────────────────────────────────────────────────────
# Assignments
# ─────────────────────────────────────────────────────────────────────────────

class HTAssignmentsView(HTAccessPatchMixin, TeacherAssignmentsView):
    template_name = "headteacher/assignments.html"


# ─────────────────────────────────────────────────────────────────────────────
# Results overview pages
# ─────────────────────────────────────────────────────────────────────────────

class HTResultsIndexView(HTAccessPatchMixin, TeachersResultsIndexView):
    template_name = "headteacher/results/index.html"


class HTCombinedResultsIndexView(HTAccessPatchMixin, TeacherCombinedResultsIndexView):
    template_name = "headteacher/results/combined_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Repoint per-class links to HT combined view
        for g in ctx.get("groups", []):
            scheme = g.get("scheme")
            for c in g.get("classes", []):
                c["url"] = _ht_reverse(
                    "combined_class",
                    kwargs={"scheme_id": scheme.id, "class_id": c["id"]},
                )
        return ctx


# ─────────────────────────────────────────────────────────────────────────────
# Windows list / detail (fix entry + results links)
# ─────────────────────────────────────────────────────────────────────────────

class HTWindowsView(HTAccessPatchMixin, TeacherWindowsView):
    template_name = "headteacher/results/windows.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        # Rebuild URLs inside rows to point to HT routes
        u = self.request.user
        my_class_ids = list(
            _my_assignments_qs(u).values_list("student_class_id", flat=True).distinct()
        )
        classes_by_id = {c.id: c for c in StudentClass.objects.filter(id__in=my_class_ids)}

        rows = []
        for row in ctx.get("window_rows", []):
            w: ExamWindow = row["w"]

            # classes covered for this teacher
            if w.classes.exists():
                covered_ids = [cid for cid in my_class_ids if w.classes.filter(id=cid).exists()]
            else:
                covered_ids = my_class_ids[:]

            result_links = []
            if w.status == WindowStatus.PUBLISHED and covered_ids:
                with_results = set(
                    ResultAggregate.objects.filter(
                        window=w, student__current_class_id__in=covered_ids
                    ).values_list("student__current_class_id", flat=True)
                )
                for cid in covered_ids:
                    c = classes_by_id.get(cid)
                    if c and cid in with_results:
                        result_links.append({
                            "id": c.id,
                            "name": c.name,
                            "url": _ht_reverse("class_results",
                                               kwargs={"window_id": w.id, "class_id": c.id}),
                        })

            rows.append({
                **row,
                "entry_url": _ht_reverse("entry_select") + f"?window={w.id}",
                "result_links": result_links,
            })

        ctx["window_rows"] = rows
        ctx["has_any_results"] = any(r["result_links"] for r in rows)
        return ctx


class HTWindowDetailView(HTAccessPatchMixin, TeacherWindowDetailView):
    template_name = "headteacher/results/window_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window: ExamWindow = ctx["window"]

        ctx["entry_url"] = _ht_reverse("entry_select") + f"?window={window.id}"
        links = []
        for c in ctx.get("class_result_links", []):
            links.append({
                **c,
                "url": _ht_reverse("class_results",
                                   kwargs={"window_id": window.id, "class_id": c["id"]}),
            })
        ctx["class_result_links"] = links
        ctx["can_results"] = window.status == WindowStatus.PUBLISHED and bool(links)
        return ctx


# ─────────────────────────────────────────────────────────────────────────────
# Published class results (read-only)
# ─────────────────────────────────────────────────────────────────────────────

class HTClassResultsView(HTAccessPatchMixin, TeacherClassResultsView):
    template_name = "headteacher/results/class_results.html"


# ─────────────────────────────────────────────────────────────────────────────
# Cross-window combined broadsheet (read-only)
# ─────────────────────────────────────────────────────────────────────────────

class HTCombinedClassResultsView(HTAccessPatchMixin, TeacherCombinedClassResultsView):
    template_name = "headteacher/results/combined_class.html"


# ─────────────────────────────────────────────────────────────────────────────
# Entry (select → grid)
# ─────────────────────────────────────────────────────────────────────────────

@method_decorator(never_cache, name="dispatch")
class HTEntrySelectView(HTAccessPatchMixin, FormView):
    """
    Head-Teacher entry selector:
    - Renders headteacher template
    - Uses teacher form (assignment-aware choices)
    - Redirects to headteacher grid route
    """
    form_class = MarkEntrySelectForm
    template_name = "headteacher/results/entry_select.html"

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
        ids_param = ",".join(str(s.id) for s in subjects)

        url = (
            reverse(
                "headteacher_results_entry_grid",
                kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": first.id},
            )
            + f"?subjects={ids_param}"
        )

        only = (self.request.POST.get("only") or self.request.GET.get("only") or "").lower()
        if only == "rejected":
            url += "&only=rejected"
        return redirect(url)


@method_decorator(never_cache, name="dispatch")
class HTEntryGridView(HTAccessPatchMixin, TeacherMarkEntryGridView):
    template_name = "headteacher/results/entry_grid.html"

    # Keep subject navbar inside HT namespace
    def _build_nav(self, request, window, sclass, current_subject, *, only_rejected: bool):
        subjects = self._selected_subjects(request, window, sclass) or [current_subject]
        ids_param = ",".join(str(s.id) for s in subjects)

        nav, cur_idx = [], 0
        for i, s in enumerate(subjects):
            url = _ht_reverse(
                "entry_grid",
                kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": s.id},
            ) + f"?subjects={ids_param}"
            if only_rejected:
                url += "&only=rejected"
            nav.append({"id": s.id, "name": s.name, "url": url, "active": s.id == current_subject.id})
            if s.id == current_subject.id:
                cur_idx = i

        prev_url = nav[cur_idx - 1]["url"] if cur_idx > 0 else None
        next_url = nav[cur_idx + 1]["url"] if cur_idx < len(nav) - 1 else None
        return nav, prev_url, next_url, ids_param

    # After POST, redirect back to HT URL (parent redirects to teachers)
    def post(self, request, window_id: int, class_id: int, subject_id: int):
        resp = super().post(request, window_id, class_id, subject_id)
        if hasattr(resp, "url"):  # parent issued a redirect
            only_rejected = request.GET.get("only", "").lower() == "rejected"
            ids_param = (request.GET.get("subjects") or request.POST.get("subjects") or "").strip()
            here = _ht_reverse(
                "entry_grid",
                kwargs={"window_id": window_id, "class_id": class_id, "subject_id": subject_id},
            )
            qs = []
            if ids_param:
                qs.append(f"subjects={ids_param}")
            if only_rejected:
                qs.append("only=rejected")
            if qs:
                here += "?" + "&".join(qs)
            return redirect(here)
        return resp


# ─────────────────────────────────────────────────────────────────────────────
# Subjects API for Entry Select (assignment-only for HT)
# ─────────────────────────────────────────────────────────────────────────────

# apps/headteacher/results.py  (only the two blocks below are new/changed)

from django.http import JsonResponse
from django.template.loader import render_to_string
from django.db.models import Count
from django.views import View

from apps.corecode.models import Subject, StudentClass
from apps.result.models import ExamWindow, EntryStatus

from teachers.views import (
    _my_assignments_qs,
    _entries_for_user,
    user_is_academic_master,
)

# … keep your other imports and code above …

@method_decorator(never_cache, name="dispatch")
class HTEntrySelectView(HTAccessPatchMixin, FormView):
    form_class = MarkEntrySelectForm
    template_name = "headteacher/results/entry_select.html"

    def get(self, request, *args, **kwargs):
        form = self.form_class(user=request.user, data=request.GET or None)
        return render(request, self.template_name, {"form": form})

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["user"] = self.request.user
        return kw

    def form_invalid(self, form):
        messages.error(self.request, "Please fix the errors below.")
        return super().form_invalid(form)

    def form_valid(self, form):
        """
        IMPORTANT: The teacher form may not know HT subjects. So we
        take subjects from POST and validate against THIS user’s
        assignments (intersected with window.subjects if any).
        """
        window = form.cleaned_data["window"]
        sclass = form.cleaned_data["student_class"]

        # IDs coming from the AJAX-generated checklist
        posted_ids = [int(x) for x in self.request.POST.getlist("subjects") if x.isdigit()]

        # Allowed: this user's assignments for this class
        # (unless academic master => see all window-allowed subjects)
        if user_is_academic_master(self.request.user):
            if window.subjects.exists():
                allowed_ids = list(window.subjects.values_list("id", flat=True))
            else:
                allowed_ids = list(Subject.objects.values_list("id", flat=True))
        else:
            assign_qs = _my_assignments_qs(self.request.user).filter(student_class=sclass)
            allowed_ids = list(assign_qs.values_list("subject_id", flat=True))
            if window.subjects.exists():
                allowed_ids = [sid for sid in allowed_ids
                               if sid in window.subjects.values_list("id", flat=True)]

        # Final selection after validation
        chosen_ids = [sid for sid in posted_ids if sid in set(allowed_ids)]

        if not chosen_ids:
            form.add_error("subjects", "Pick at least one subject you are assigned to.")
            return self.form_invalid(form)

        first_id = chosen_ids[0]
        ids_param = ",".join(str(sid) for sid in chosen_ids)

        url = (
            reverse(
                "headteacher_results_entry_grid",
                kwargs={"window_id": window.id, "class_id": sclass.id, "subject_id": first_id},
            )
            + f"?subjects={ids_param}"
        )

        only = (self.request.POST.get("only") or self.request.GET.get("only") or "").lower()
        if only == "rejected":
            url += "&only=rejected"

        return redirect(url)


class HTEntrySubjectsAPIView(HTAccessPatchMixin, View):
    """
    AJAX: return the subject checklist for the given window & class,
    limited strictly to THIS user's assignments (unless academic master).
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

        # Build base allowed IDs
        if user_is_academic_master(request.user):
            # Academic master: all subjects (optionally restricted by window.subjects)
            if window.subjects.exists():
                allowed_ids = list(window.subjects.values_list("id", flat=True))
            else:
                allowed_ids = list(Subject.objects.values_list("id", flat=True))
        else:
            # Head-teacher’s own assignments for this class
            assign_qs = _my_assignments_qs(request.user).filter(student_class=sclass)
            allowed_ids = list(assign_qs.values_list("subject_id", flat=True))
            # intersect with window subjects if defined
            if window.subjects.exists():
                win_ids = set(window.subjects.values_list("id", flat=True))
                allowed_ids = [sid for sid in allowed_ids if sid in win_ids]

        qs = Subject.objects.filter(id__in=allowed_ids).order_by("name")

        # Rejected-only mode: keep only subjects with rejected entries by this user
        if mode == "rejected":
            mine = _entries_for_user(request.user).filter(
                window=window, student__current_class=sclass, status=EntryStatus.REJECTED
            )
            counts = {row["subject_id"]: row["n"] for row in mine.values("subject_id").annotate(n=Count("id"))}
            pairs = [(s, counts.get(s.id, 0)) for s in qs if counts.get(s.id)]
        else:
            pairs = [(s, None) for s in qs]

        html = render_to_string(
            "headteacher/results/_subject_checklist.html",
            {"mode": mode, "subjects_with_counts": pairs},
            request=request,
        )
        return JsonResponse({"ok": True, "html": html, "mode": mode, "count": len(pairs)})


# ─────────────────────────────────────────────────────────────────────────────
# Rejected list → quick link back to HT grid
# ─────────────────────────────────────────────────────────────────────────────

class HTRejectedListView(HTAccessPatchMixin, TeacherRejectedListView):
    # template_name = "headteacher/results/rejected_list.html"
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        groups = []
        for g in ctx.get("groups", []):
            w = g["window"]; c = g["student_class"]; s = g["subject"]
            url = (
                _ht_reverse("entry_grid",
                            kwargs={"window_id": w.id, "class_id": c.id, "subject_id": s.id})
                + f"?only=rejected&subjects={s.id}"
            )
            groups.append({**g, "url": url})
        ctx["groups"] = groups
        return ctx
