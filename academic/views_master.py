# apps/academic/views_master.py
from __future__ import annotations

# ── Django
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse, reverse_lazy
from django.views import View
from django.views.generic import TemplateView, ListView
from django.views.generic.edit import CreateView, UpdateView, DeleteView

# ── Core models & forms
from apps.corecode.models import (
    AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
)
from apps.corecode.forms import (
    AcademicSessionForm, AcademicTermForm, ExamTypeForm,
    StudentClassForm, SubjectForm, CurrentSessionForm
)

# Optional: Installment may or may not exist in some deployments
try:
    from apps.corecode.models import Installment  # type: ignore
except Exception:
    Installment = None  # type: ignore

# ── Academic master gate (same helper as used in academic/views.py)
try:
    from apps.result.utils import user_is_academic_master
except Exception:
    # Fallback: treat superusers (and staff) as academic master
    def user_is_academic_master(user) -> bool:  # type: ignore
        return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, "is_staff", False)))


# ─────────────────────────────────────────────────────────────
# Helpers / Mixins
# ─────────────────────────────────────────────────────────────
def _safe_reverse(name: str, **kwargs) -> str:
    """Return '' if URL name does not exist instead of raising NoReverseMatch."""
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        try:
            return str(reverse_lazy(name, kwargs=kwargs) if kwargs else reverse_lazy(name))
        except Exception:
            return ""


class AcademicMasterRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Only allow the Academic Master (as defined by user_is_academic_master)."""
    def test_func(self):
        return user_is_academic_master(self.request.user)


class BaseList(AcademicMasterRequiredMixin, ListView):
    """
    Simple list page; template expects:
      - title, add_url, edit_name, delete_name, has_current
    """
    template_name = "academic/mgmt/simple_list.html"
    title = ""
    add_url = ""
    edit_name = ""
    delete_name = ""
    has_current = False

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            title=self.title,
            add_url=self.add_url,
            edit_name=self.edit_name,
            delete_name=self.delete_name,
            has_current=self.has_current,
        )
        return ctx


class BaseForm(AcademicMasterRequiredMixin):
    """
    Common create/update behavior:
      - success flash
      - robust context for the shared form template
    """
    template_name = "academic/mgmt/form.html"
    success_url = None            # subclasses should set or rely on get_success_url
    success_message = "Saved."
    cancel_url = ""               # optional: override per view

    # -------- messages --------
    def form_valid(self, form):
        messages.success(self.request, self.success_message)
        return super().form_valid(form)

    # -------- success url fallback --------
    def get_success_url(self):
        if self.success_url:
            return str(self.success_url)
        # fallback to HTTP_REFERER or home
        return self.request.META.get("HTTP_REFERER") or "/"

    # -------- context helpers for template --------
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        model = getattr(self, "model", None)
        meta = getattr(model, "_meta", None)

        model_verbose = getattr(meta, "verbose_name", getattr(model, "__name__", "item"))
        model_verbose_plural = getattr(meta, "verbose_name_plural", f"{model_verbose}s")

        is_update = bool(getattr(self, "object", None) and getattr(self.object, "pk", None))

        # determine cancel url (do NOT use a variable starting with underscore in template)
        cancel_href = self.cancel_url or self.request.META.get("HTTP_REFERER") or self.get_success_url()

        # title default
        page_title = kwargs.get("title") or ("Edit " if is_update else "New ") + str(model_verbose).title()

        ctx.update({
            "title": page_title,
            "subtitle": kwargs.get("subtitle", ""),
            "model_verbose_name": model_verbose,
            "model_verbose_name_plural": model_verbose_plural,
            "is_update": is_update,
            "cancel_url": cancel_href,
        })
        return ctx


# ─────────────────────────────────────────────────────────────
# Management Home
# ─────────────────────────────────────────────────────────────
class ManagementHomeView(AcademicMasterRequiredMixin, TemplateView):
    """
    Clean management landing page showing current Session/Term/Exam/Installment,
    plus quick KPI counts and safe links.
    """
    template_name = "academic/mgmt/management_home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        cur_session_obj = AcademicSession.objects.filter(current=True).only("name").first()
        cur_term_obj    = AcademicTerm.objects.filter(current=True).only("name").first()
        cur_exam_obj    = ExamType.objects.filter(current=True).only("name").first()
        cur_install_obj = (
            Installment.objects.filter(current=True).only("name").first()
            if Installment else None
        )

        kpi = {
            "sessions": AcademicSession.objects.count(),
            "terms":    AcademicTerm.objects.count(),
            "exams":    ExamType.objects.count(),
            "subjects": Subject.objects.count(),
            "classes":  StudentClass.objects.count(),
        }
        if Installment:
            kpi["installs"] = Installment.objects.count()

        urls = {
            "set_current": _safe_reverse("academic:acad-current"),
            "sessions":    _safe_reverse("academic:acad-sessions"),
            "terms":       _safe_reverse("academic:acad-terms"),
            "exams":       _safe_reverse("academic:acad-exams"),
            "subjects":    _safe_reverse("academic:acad-subjects"),
            "classes":     _safe_reverse("academic:acad-classes"),
            "installs":    _safe_reverse("academic:acad-installs") if Installment else "",
        }

        ctx.update(
            title="Management",
            current_session=(cur_session_obj.name if cur_session_obj else None),
            current_term=(cur_term_obj.name if cur_term_obj else None),
            current_exam=(cur_exam_obj.name if cur_exam_obj else None),
            current_install=(cur_install_obj.name if cur_install_obj else None),
            kpi=kpi,
            urls=urls,
        )
        return ctx


# ─────────────────────────────────────────────────────────────
# Sessions
# ─────────────────────────────────────────────────────────────
class AcadSessionList(BaseList):
    model = AcademicSession
    title = "Academic Sessions"
    add_url = reverse_lazy("academic:acad-session-create")
    edit_name = "academic:acad-session-update"
    delete_name = "academic:acad-session-delete"
    has_current = True

class AcadSessionCreate(BaseForm, CreateView):
    model = AcademicSession
    form_class = AcademicSessionForm
    success_url = reverse_lazy("academic:acad-sessions")
    success_message = "New session added."

class AcadSessionUpdate(BaseForm, UpdateView):
    model = AcademicSession
    form_class = AcademicSessionForm
    success_url = reverse_lazy("academic:acad-sessions")
    success_message = "Session updated."

class AcadSessionDelete(AcademicMasterRequiredMixin, DeleteView):
    model = AcademicSession
    template_name = "academic/mgmt/confirm_delete.html"
    success_url = reverse_lazy("academic:acad-sessions")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.current:
            messages.warning(request, "Cannot delete a session set as current.")
            return redirect("academic:acad-sessions")
        messages.success(request, f"Session {obj.name} deleted.")
        return super().delete(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Terms
# ─────────────────────────────────────────────────────────────
class AcadTermList(BaseList):
    model = AcademicTerm
    title = "Academic Terms"
    add_url = reverse_lazy("academic:acad-term-create")
    edit_name = "academic:acad-term-update"
    delete_name = "academic:acad-term-delete"
    has_current = True

class AcadTermCreate(BaseForm, CreateView):
    model = AcademicTerm
    form_class = AcademicTermForm
    success_url = reverse_lazy("academic:acad-terms")
    success_message = "New term added."

class AcadTermUpdate(BaseForm, UpdateView):
    model = AcademicTerm
    form_class = AcademicTermForm
    success_url = reverse_lazy("academic:acad-terms")
    success_message = "Term updated."

class AcadTermDelete(AcademicMasterRequiredMixin, DeleteView):
    model = AcademicTerm
    template_name = "academic/mgmt/confirm_delete.html"
    success_url = reverse_lazy("academic:acad-terms")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if getattr(obj, "current", False):
            messages.warning(request, "Cannot delete a term set as current.")
            return redirect("academic:acad-terms")
        messages.success(request, f"Term {obj.name} deleted.")
        return super().delete(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Exam Types
# ─────────────────────────────────────────────────────────────
class AcadExamList(BaseList):
    model = ExamType
    title = "Exam Types"
    add_url = reverse_lazy("academic:acad-exam-create")
    edit_name = "academic:acad-exam-update"
    delete_name = "academic:acad-exam-delete"
    has_current = True

class AcadExamCreate(BaseForm, CreateView):
    model = ExamType
    form_class = ExamTypeForm
    success_url = reverse_lazy("academic:acad-exams")
    success_message = "New exam type added."

class AcadExamUpdate(BaseForm, UpdateView):
    model = ExamType
    form_class = ExamTypeForm
    success_url = reverse_lazy("academic:acad-exams")
    success_message = "Exam type updated."

class AcadExamDelete(AcademicMasterRequiredMixin, DeleteView):
    model = ExamType
    template_name = "academic/mgmt/confirm_delete.html"
    success_url = reverse_lazy("academic:acad-exams")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        if getattr(obj, "current", False):
            messages.warning(request, "Cannot delete an exam type set as current.")
            return redirect("academic:acad-exams")
        messages.success(request, f"Exam type {obj.name} deleted.")
        return super().delete(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Classes
# ─────────────────────────────────────────────────────────────
class AcadClassList(BaseList):
    model = StudentClass
    title = "Student Classes"
    add_url = reverse_lazy("academic:acad-class-create")
    edit_name = "academic:acad-class-update"
    delete_name = "academic:acad-class-delete"
    has_current = False

class AcadClassCreate(BaseForm, CreateView):
    model = StudentClass
    form_class = StudentClassForm
    success_url = reverse_lazy("academic:acad-classes")
    success_message = "New class added."

class AcadClassUpdate(BaseForm, UpdateView):
    model = StudentClass
    form_class = StudentClassForm
    success_url = reverse_lazy("academic:acad-classes")
    success_message = "Class updated."

class AcadClassDelete(AcademicMasterRequiredMixin, DeleteView):
    model = StudentClass
    template_name = "academic/mgmt/confirm_delete.html"
    success_url = reverse_lazy("academic:acad-classes")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(request, f"Class {obj.name} deleted.")
        return super().delete(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Subjects
# ─────────────────────────────────────────────────────────────
class AcadSubjectList(BaseList):
    model = Subject
    title = "Subjects"
    add_url = reverse_lazy("academic:acad-subject-create")
    edit_name = "academic:acad-subject-update"
    delete_name = "academic:acad-subject-delete"
    has_current = False

class AcadSubjectCreate(BaseForm, CreateView):
    model = Subject
    form_class = SubjectForm
    success_url = reverse_lazy("academic:acad-subjects")
    success_message = "New subject added."

class AcadSubjectUpdate(BaseForm, UpdateView):
    model = Subject
    form_class = SubjectForm
    success_url = reverse_lazy("academic:acad-subjects")
    success_message = "Subject updated."

class AcadSubjectDelete(AcademicMasterRequiredMixin, DeleteView):
    model = Subject
    template_name = "academic/mgmt/confirm_delete.html"
    success_url = reverse_lazy("academic:acad-subjects")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(request, f"Subject {obj.name} deleted.")
        return super().delete(request, *args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Installments (optional model)
# ─────────────────────────────────────────────────────────────
from django.urls import reverse_lazy
# try to import the real Installment model + form if they exist
try:
    from apps.corecode.models import Installment  # type: ignore
except Exception:
    Installment = None  # type: ignore

try:
    from apps.corecode.forms import InstallmentForm  # type: ignore
except Exception:
    InstallmentForm = None  # type: ignore


# ─────────────────────────────────────────────────────────────
# Installments (optional model)
# ─────────────────────────────────────────────────────────────
if Installment:
    class AcadInstallmentList(BaseList):
        model = Installment
        title = "Installments"
        add_url = reverse_lazy("academic:acad-install-create")
        edit_name = "academic:acad-install-update"
        delete_name = "academic:acad-install-delete"
        has_current = True

    class AcadInstallmentCreate(BaseForm, CreateView):
        model = Installment
        form_class = InstallmentForm if InstallmentForm else None  # falls back to fields=...
        if not form_class:
            fields = ["name", "current"]  # fallback when no form class
        success_url = reverse_lazy("academic:acad-installs")
        success_message = "New installment added."

    class AcadInstallmentUpdate(BaseForm, UpdateView):
        model = Installment
        form_class = InstallmentForm if InstallmentForm else None
        if not form_class:
            fields = ["name", "current"]
        success_url = reverse_lazy("academic:acad-installs")
        success_message = "Installment updated."

    class AcadInstallmentDelete(AcademicMasterRequiredMixin, DeleteView):
        model = Installment
        template_name = "academic/mgmt/confirm_delete.html"
        success_url = reverse_lazy("academic:acad-installs")

        def delete(self, request, *args, **kwargs):
            obj = self.get_object()
            if getattr(obj, "current", False):
                messages.warning(request, "Cannot delete an installment set as current.")
                return redirect("academic:acad-installs")
            messages.success(request, f"Installment {obj.name} deleted.")
            return super().delete(request, *args, **kwargs)
        
        
# ─────────────────────────────────────────────────────────────
# Current Context (Session / Term / Exam / Installment)
# ─────────────────────────────────────────────────────────────
class AcadCurrentContextView(AcademicMasterRequiredMixin, View):
    """
    Lets Academic Master set the single current Session, Term, Exam, and Installment (if present).
    """
    template_name = "academic/mgmt/current.html"

    @staticmethod
    def _current_or_latest(model):
        return model.objects.filter(current=True).first() or model.objects.order_by("-id").first()

    # -------- GET --------
    def get(self, request, *args, **kwargs):
        initial = {
            "current_session": self._current_or_latest(AcademicSession),
            "current_term":    self._current_or_latest(AcademicTerm),
            "current_exam":    self._current_or_latest(ExamType),
        }
        if Installment:
            initial["current_install"] = self._current_or_latest(Installment)

        form = CurrentSessionForm(initial=initial)
        return render(request, self.template_name, {"form": form})

    # -------- POST --------
    def post(self, request, *args, **kwargs):
        # keep defaults so the form can re-render with the current/last-known values
        initial = {
            "current_session": self._current_or_latest(AcademicSession),
            "current_term":    self._current_or_latest(AcademicTerm),
            "current_exam":    self._current_or_latest(ExamType),
        }
        if Installment:
            initial["current_install"] = self._current_or_latest(Installment)

        form = CurrentSessionForm(request.POST, initial=initial)
        if not form.is_valid():
            messages.error(request, "Please correct the errors below.")
            return render(request, self.template_name, {"form": form})

        session = form.cleaned_data["current_session"]
        term    = form.cleaned_data["current_term"]
        exam    = form.cleaned_data["current_exam"]
        install = form.cleaned_data.get("current_install") if Installment else None

        with transaction.atomic():
            AcademicSession.objects.exclude(pk=session.pk).update(current=False)
            AcademicSession.objects.filter(pk=session.pk).update(current=True)

            AcademicTerm.objects.exclude(pk=term.pk).update(current=False)
            AcademicTerm.objects.filter(pk=term.pk).update(current=True)

            ExamType.objects.exclude(pk=exam.pk).update(current=False)
            ExamType.objects.filter(pk=exam.pk).update(current=True)

            if Installment and install:
                Installment.objects.exclude(pk=install.pk).update(current=False)
                Installment.objects.filter(pk=install.pk).update(current=True)

        messages.success(request, "Current Session / Term / Exam / Installment updated.")
        return render(request, self.template_name, {"form": form})
