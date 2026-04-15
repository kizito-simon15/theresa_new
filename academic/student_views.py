from __future__ import annotations
from django.db import models
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy, NoReverseMatch
from django.views import View
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from apps.finance.models import Invoice
from apps.students.forms import StudentForm
from apps.students.models import Student, StudentTermAssignment
from apps.result.utils import user_is_academic_master


def _acad_url(name: str, fallback: str = "/academic/") -> str:
    try:
        return reverse(f"academic:{name}")
    except NoReverseMatch:
        return fallback


class AcademicRequiredMixin(LoginRequiredMixin):
    """
    Ruhusu access kwa:
    - superuser
    - academic master/headteacher style users
    - group ya Academic / Academic Master
    """
    def dispatch(self, request, *args, **kwargs):
        user = request.user
        ok = (
            getattr(user, "is_superuser", False)
            or user_is_academic_master(user)
            or user.groups.filter(name__in=["Academic", "Academic Master"]).exists()
            or getattr(user, "academicuser", None) is not None
            or getattr(user, "headteacheruser", None) is not None
        )
        if not ok:
            raise PermissionDenied("Only academic users may access this page.")
        return super().dispatch(request, *args, **kwargs)


class AcademicStudentMixin(AcademicRequiredMixin):
    model = Student
    form_class = StudentForm

    def get_success_url(self):
        return _acad_url("student-list", "/academic/students/")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["student_classes"] = StudentClass.objects.all().order_by("name")
        return ctx


from django.views.generic import ListView
from apps.students.models import Student, StudentTermAssignment
from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass

class AcademicStudentListView(AcademicStudentMixin, ListView):
    model = Student
    template_name = "academic/students/student_list.html"
    context_object_name = "students"

    def get_queryset(self):
        return (
            Student.objects
            .filter(completed=False)
            .select_related("current_class")
            .order_by("firstname", "middle_name", "surname")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        students = list(context["students"])
        current_term = AcademicTerm.objects.filter(current=True).first()
        current_session = AcademicSession.objects.filter(current=True).first()

        assigned_map = {}
        assigned_ids = []

        if current_term and current_session:
            assigned_ids = list(
                StudentTermAssignment.objects.filter(
                    academic_term=current_term,
                    academic_session=current_session,
                    student__in=students,
                ).values_list("student_id", flat=True)
            )
            assigned_map = {sid: True for sid in assigned_ids}

        for student in students:
            student.is_assigned_current_term = student.id in assigned_map

        context["students"] = students
        context["student_classes"] = StudentClass.objects.all().order_by("name")
        context["current_term"] = current_term
        context["current_session"] = current_session

        context["total_students"] = len(students)
        context["active_count"] = sum(1 for s in students if s.current_status == "active")
        context["inactive_count"] = sum(1 for s in students if s.current_status == "inactive")
        context["total_male"] = sum(1 for s in students if (s.gender or "").lower() == "male")
        context["total_female"] = sum(1 for s in students if (s.gender or "").lower() == "female")
        context["assigned_count"] = len(assigned_ids)

        return context

class AcademicStudentDetailView(AcademicStudentMixin, DetailView):
    model = Student
    template_name = "academic/students/student_detail.html"
    context_object_name = "student"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        current_session = AcademicSession.objects.filter(current=True).first()
        context["payments"] = Invoice.objects.filter(student=self.object)
        context["term_assignments"] = (
            StudentTermAssignment.objects.filter(
                student=self.object,
                academic_session=current_session
            )
            if current_session else StudentTermAssignment.objects.none()
        )
        return context

class AcademicStudentCreateView(AcademicStudentMixin, CreateView):
    template_name = "academic/students/student_form.html"

    def form_valid(self, form):
        messages.success(self.request, "Student registered successfully.")
        return super().form_valid(form)


class AcademicStudentUpdateView(AcademicStudentMixin, UpdateView):
    template_name = "academic/students/student_form.html"

    def form_valid(self, form):
        messages.success(self.request, "Student updated successfully.")
        return super().form_valid(form)


class AcademicStudentDeleteView(AcademicRequiredMixin, DeleteView):
    model = Student
    template_name = "academic/students/student_confirm_delete.html"

    def get_success_url(self):
        return _acad_url("student-list", "/academic/students/")

    def post(self, request, *args, **kwargs):
        self.get_object().delete()
        messages.success(request, "Student deleted successfully.")
        return HttpResponseRedirect(self.get_success_url())


class AcademicAssignStudentsToTermView(AcademicRequiredMixin, View):
    template_name = "academic/students/assign_term.html"

    def get(self, request, *args, **kwargs):
        current_term = AcademicTerm.objects.filter(current=True).first()
        current_session = AcademicSession.objects.filter(current=True).first()

        if not current_term or not current_session:
            messages.error(request, "No current academic term or session set.")
            return redirect(_acad_url("student-list", "/academic/students/"))

        assigned_student_ids = StudentTermAssignment.objects.filter(
            academic_term=current_term,
            academic_session=current_session
        ).values_list("student_id", flat=True)

        students = Student.objects.filter(
            current_status="active",
            completed=False
        ).exclude(id__in=assigned_student_ids)

        context = {
            "students": students,
            "current_term": current_term,
            "current_session": current_session,
            "student_classes": StudentClass.objects.all().order_by("name"),
        }
        return render(request, self.template_name, context)

    def post(self, request, *args, **kwargs):
        selected_student_ids = request.POST.getlist("students")
        current_term = AcademicTerm.objects.filter(current=True).first()
        current_session = AcademicSession.objects.filter(current=True).first()

        if not current_term or not current_session:
            messages.error(request, "No current academic term or session set.")
            return redirect(_acad_url("student-list", "/academic/students/"))

        if not selected_student_ids:
            messages.error(request, "No students selected.")
            return redirect(_acad_url("student-assign-term", "/academic/students/assign-term/"))

        for student_id in selected_student_ids:
            StudentTermAssignment.objects.get_or_create(
                student_id=student_id,
                academic_term=current_term,
                academic_session=current_session,
            )

        messages.success(
            request,
            f"Assigned {len(selected_student_ids)} students to {current_term} ({current_session})."
        )
        return redirect(_acad_url("student-list", "/academic/students/"))


class AcademicHistoricalTermAssignmentsView(AcademicRequiredMixin, DetailView):
    model = Student
    template_name = "academic/students/historical_term_assignments.html"
    context_object_name = "student"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        session_id = self.request.GET.get("session_id")

        if session_id:
            try:
                session = AcademicSession.objects.get(id=session_id)
                ctx["term_assignments"] = StudentTermAssignment.objects.filter(
                    student=self.object,
                    academic_session=session
                )
                ctx["selected_session"] = session
            except AcademicSession.DoesNotExist:
                ctx["term_assignments"] = StudentTermAssignment.objects.none()
        else:
            ctx["term_assignments"] = StudentTermAssignment.objects.filter(student=self.object)

        ctx["academic_sessions"] = AcademicSession.objects.all().order_by("-name")
        return ctx