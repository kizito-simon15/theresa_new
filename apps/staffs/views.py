from __future__ import annotations

from datetime import time
from typing import Any, Dict

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.db import models, transaction
from django.shortcuts import render, HttpResponseRedirect
from django.urls import reverse_lazy
from django.views.generic import (
    ListView,
    DetailView,
    CreateView,
    UpdateView,
    DeleteView,
)

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from .models import Staff, StaffAttendance, ClassTeacherAssignment
from .forms import (
    StaffForm,
    ClassTeacherAssignmentForm,
)


# ───────────────────────────────────
# helpers / mixins
# ───────────────────────────────────
def _current_object(model):
    """
    Safely get current object across projects that may use:
    - current=True
    - is_current=True
    - active=True
    - is_active=True
    """
    for flag in ("current", "is_current"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except Exception:
            pass

    for flag in ("active", "is_active"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except Exception:
            pass

    return None


class StaffFilterMixin:
    """Add GET-filtering & KPI counters to any Staff ListView."""

    staff_qs_status: str = "active"  # override in subclasses

    def _apply_filters(self, qs):
        get = self.request.GET
        cat = (get.get("category") or "").strip()
        dept = (get.get("department") or "").strip()
        helsb = get.get("helsb") == "1"

        if cat in dict(Staff.STAFF_CATEGORIES):
            qs = qs.filter(staff_category=cat)

        if dept:
            qs = qs.filter(department=dept)

        if helsb:
            qs = qs.filter(has_helsb=True)

        q = (get.get("q") or "").strip()
        if q:
            qs = qs.filter(
                models.Q(firstname__icontains=q)
                | models.Q(middle_name__icontains=q)
                | models.Q(surname__icontains=q)
                | models.Q(staff_id__icontains=q)
                | models.Q(job_title__icontains=q)
                | models.Q(registration_number__icontains=q)
                | models.Q(mobile_number__icontains=q)
                | models.Q(email__icontains=q)
            )

        return qs

    def get_queryset(self):
        qs = Staff.objects.filter(current_status=self.staff_qs_status)
        return self._apply_filters(qs).order_by("surname", "firstname")

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        ctx = super().get_context_data(**kwargs)

        base_qs = Staff.objects.filter(current_status=self.staff_qs_status)
        filtered_qs = self.get_queryset()

        ctx.update(
            total_male=filtered_qs.filter(gender="male").count(),
            total_female=filtered_qs.filter(gender="female").count(),
            overall_total=base_qs.count(),
            filtered_total=filtered_qs.count(),
            categories=Staff.STAFF_CATEGORIES,
            departments=Staff.DEPARTMENT_CHOICES,
            selected_category=self.request.GET.get("category", ""),
            selected_dept=self.request.GET.get("department", ""),
            helsb_filter="1" if self.request.GET.get("helsb") == "1" else "",
            q=self.request.GET.get("q", ""),
        )
        return ctx


# ═══════════════════════════ STAFF LISTS ════════════════════════════
class StaffListView(LoginRequiredMixin, PermissionRequiredMixin, StaffFilterMixin, ListView):
    """Active employees."""
    model = Staff
    template_name = "staffs/staff_list.html"
    context_object_name = "staff_list"
    permission_required = "staffs.view_staff_list"
    permission_denied_message = "Access Denied"


class InactiveStaffListView(
    LoginRequiredMixin, PermissionRequiredMixin, StaffFilterMixin, ListView
):
    """Inactive / resigned employees."""
    staff_qs_status = "inactive"
    model = Staff
    template_name = "staffs/inactive_staff_list.html"
    context_object_name = "staff_list"
    permission_required = "staffs.view_staff_list"
    permission_denied_message = "Access Denied"


# ═══════════════════════════ DETAIL ═══════════════════════════
class StaffDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    """Modern profile card."""
    model = Staff
    template_name = "staffs/staff_detail.html"
    permission_required = "staffs.view_staff_detail"
    permission_denied_message = "Access Denied"

    def get_context_data(self, **kwargs):
        staff = self.object
        ctx = super().get_context_data(**kwargs)

        ctx["bank_details"] = {
            "bank_name": staff.bank_name,
            "account_number": staff.bank_account_number,
            "branch": staff.bank_branch,
        }
        ctx["emergency_contact"] = {
            "name": staff.emergency_contact_name,
            "number": staff.emergency_contact_number,
        }

        if staff.has_helsb:
            pct = staff.helsb_rate
            amt = staff.gross_for_deductions * staff.helsb_rate_as_decimal
            ctx["helsb_display"] = f"{pct:.0f}% ( {amt:,.0f} TZS )"
        else:
            ctx["helsb_display"] = "None"

        ctx["active_class_teacher_roles"] = (
            staff.class_teacher_roles.select_related(
                "student_class",
                "academic_session",
                "academic_term",
            )
            .filter(is_active=True)
            .order_by("-academic_session__id", "academic_term__id", "student_class__name")
        )

        ctx["all_class_teacher_roles"] = (
            staff.class_teacher_roles.select_related(
                "student_class",
                "academic_session",
                "academic_term",
            )
            .order_by("-academic_session__id", "-academic_term__id", "student_class__name")
        )

        return ctx


# ═════════════════ CREATE / UPDATE ════════════════════════════
class StaffCreateView(
    LoginRequiredMixin, PermissionRequiredMixin, SuccessMessageMixin, CreateView
):
    model = Staff
    form_class = StaffForm
    template_name = "staffs/staff_form.html"
    permission_required = "staffs.add_staff"
    success_message = "New staff member added."

    def form_valid(self, form):
        staff = form.save(commit=False)
        if self.request.FILES.get("passport_photo"):
            staff.passport_photo = self.request.FILES["passport_photo"]
        staff.save()
        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse_lazy("staff-list")


class StaffUpdateView(
    LoginRequiredMixin, PermissionRequiredMixin, SuccessMessageMixin, UpdateView
):
    model = Staff
    form_class = StaffForm
    template_name = "staffs/staff_form.html"
    permission_required = "staffs.change_staff"
    success_message = "Record successfully updated."

    def form_valid(self, form):
        staff = form.save(commit=False)
        if self.request.FILES.get("passport_photo"):
            staff.passport_photo = self.request.FILES["passport_photo"]
        staff.save()
        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse_lazy("staff-list")


# ═══════════════════════════ DELETE ════════════════════════════
class StaffDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Staff
    template_name = "staffs/staff_confirm_delete.html"
    success_url = reverse_lazy("staff-list")
    permission_required = "staffs.delete_staff"
    permission_denied_message = "Access Denied"

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(request, f"Staff record for {obj} deleted successfully.")
        return super().delete(request, *args, **kwargs)


# ═══════════════════ Attendance report (function view) ═══════════════════
def staff_attendance_report(request):
    records = (
        StaffAttendance.objects.select_related("user")
        .all()
        .order_by("-date", "time_of_arrival")
    )

    grouped = {}
    for rec in records:
        grouped.setdefault(rec.date, [])
        rec.tick_color = (
            "blue-ticks"
            if rec.time_of_arrival and time(0, 0) <= rec.time_of_arrival < time(7, 30)
            else "red-ticks"
            if rec.time_of_arrival
            else None
        )
        grouped[rec.date].append(rec)

    return render(
        request,
        "staffs/staff_attendance_report.html",
        {"grouped_attendance": grouped},
    )


# ═══════════════════ CLASS TEACHER ASSIGNMENTS ═══════════════════
class ClassTeacherListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    """
    Class-teacher assignments.

    Default behavior:
    - show current session
    - show current term
    - show active only
    """

    model = ClassTeacherAssignment
    template_name = "staffs/class_teacher_list.html"
    context_object_name = "assignments"
    permission_required = "staffs.view_classteacherassignment"
    permission_denied_message = "Access Denied"
    paginate_by = 50

    def _get_current_session(self):
        return _current_object(AcademicSession)

    def _get_current_term(self):
        return _current_object(AcademicTerm)

    def get_queryset(self):
        qs = (
            ClassTeacherAssignment.objects.select_related(
                "staff",
                "student_class",
                "academic_session",
                "academic_term",
            )
            .order_by(
                "-academic_session__id",
                "-academic_term__id",
                "student_class__name",
                "staff__surname",
                "staff__firstname",
            )
        )

        self.current_session_obj = self._get_current_session()
        self.current_term_obj = self._get_current_term()

        get = self.request.GET

        session_raw = (get.get("session") or "").strip()
        term_raw = (get.get("term") or "").strip()
        class_raw = (get.get("class") or "").strip()
        active_raw = (get.get("active") or "").strip().lower()
        q = (get.get("q") or "").strip()

        # default session = current session
        if session_raw.isdigit():
            qs = qs.filter(academic_session_id=int(session_raw))
            self.selected_session = int(session_raw)
        elif self.current_session_obj:
            qs = qs.filter(academic_session=self.current_session_obj)
            self.selected_session = self.current_session_obj.id
        else:
            self.selected_session = ""

        # default term = current term
        if term_raw.isdigit():
            qs = qs.filter(academic_term_id=int(term_raw))
            self.selected_term = int(term_raw)
        elif self.current_term_obj:
            qs = qs.filter(academic_term=self.current_term_obj)
            self.selected_term = self.current_term_obj.id
        else:
            self.selected_term = ""

        # class filter
        if class_raw.isdigit():
            qs = qs.filter(student_class_id=int(class_raw))
            self.selected_class = int(class_raw)
        else:
            self.selected_class = ""

        # active filter: default active only
        if active_raw in {"0", "false", "inactive"}:
            qs = qs.filter(is_active=False)
            self.selected_active = "0"
        elif active_raw in {"all", "any", "*"}:
            self.selected_active = "all"
        else:
            qs = qs.filter(is_active=True)
            self.selected_active = "1"

        if q:
            qs = qs.filter(
                models.Q(student_class__name__icontains=q)
                | models.Q(staff__firstname__icontains=q)
                | models.Q(staff__middle_name__icontains=q)
                | models.Q(staff__surname__icontains=q)
                | models.Q(staff__staff_id__icontains=q)
                | models.Q(staff__job_title__icontains=q)
                | models.Q(academic_session__name__icontains=q)
                | models.Q(academic_term__name__icontains=q)
            )
        self.q = q

        return qs

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        ctx = super().get_context_data(**kwargs)

        base_qs = ClassTeacherAssignment.objects.select_related(
            "staff",
            "student_class",
            "academic_session",
            "academic_term",
        )

        current_qs = base_qs
        if getattr(self, "current_session_obj", None):
            current_qs = current_qs.filter(academic_session=self.current_session_obj)
        if getattr(self, "current_term_obj", None):
            current_qs = current_qs.filter(academic_term=self.current_term_obj)

        active_current_qs = current_qs.filter(is_active=True)

        ctx.update(
            current_session=getattr(self, "current_session_obj", None),
            current_term=getattr(self, "current_term_obj", None),
            sessions=AcademicSession.objects.all().order_by("-id"),
            terms=AcademicTerm.objects.all().order_by("id"),
            classes=StudentClass.objects.all().order_by("name"),
            selected_session=getattr(self, "selected_session", ""),
            selected_term=getattr(self, "selected_term", ""),
            selected_class=getattr(self, "selected_class", ""),
            selected_active=getattr(self, "selected_active", "1"),
            q=getattr(self, "q", ""),
            total_assignments=base_qs.count(),
            current_period_total=current_qs.count(),
            current_period_active_total=active_current_qs.count(),
            current_period_inactive_total=current_qs.filter(is_active=False).count(),
            assigned_classes_count=active_current_qs.values("student_class_id").distinct().count(),
            unassigned_classes_count=max(
                StudentClass.objects.count()
                - active_current_qs.values("student_class_id").distinct().count(),
                0,
            ),
        )
        return ctx


class ClassTeacherCreateView(
    LoginRequiredMixin, PermissionRequiredMixin, SuccessMessageMixin, CreateView
):
    model = ClassTeacherAssignment
    form_class = ClassTeacherAssignmentForm
    template_name = "staffs/class_teacher_form.html"
    permission_required = "staffs.add_classteacherassignment"
    success_message = "Class teacher assignment created."

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()

        messages.success(
            self.request,
            f"{self.object.staff} assigned to {self.object.student_class} "
            f"for {self.object.academic_session} / {self.object.academic_term}.",
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse_lazy("class-teacher-list")


class ClassTeacherUpdateView(
    LoginRequiredMixin, PermissionRequiredMixin, SuccessMessageMixin, UpdateView
):
    model = ClassTeacherAssignment
    form_class = ClassTeacherAssignmentForm
    template_name = "staffs/class_teacher_form.html"
    permission_required = "staffs.change_classteacherassignment"
    success_message = "Class teacher assignment updated."

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()

        messages.success(
            self.request,
            f"Class teacher assignment updated for {self.object.student_class} "
            f"({self.object.academic_session} / {self.object.academic_term}).",
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse_lazy("class-teacher-list")


class ClassTeacherDeleteView(
    LoginRequiredMixin, PermissionRequiredMixin, DeleteView
):
    model = ClassTeacherAssignment
    template_name = "staffs/class_teacher_confirm_delete.html"
    permission_required = "staffs.delete_classteacherassignment"
    success_url = reverse_lazy("class-teacher-list")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(
            request,
            f"Class teacher assignment removed: {obj.student_class} → {obj.staff}.",
        )
        return super().delete(request, *args, **kwargs)