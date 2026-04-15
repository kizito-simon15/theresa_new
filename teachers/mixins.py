# apps/teachers/mixins.py
from __future__ import annotations

from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.cache import cache
from django.shortcuts import redirect
from django.utils import timezone

from apps.corecode.models import StudentClass

from .selectors import (
    my_assignments_qs,
    resolve_staff_for,
    display_staff_name,
    safe_reverse,
    get_current_session_term,
    user_is_class_teacher,
    class_teacher_classes_for,
    class_teacher_assignments_for,
)


class OnlinePresenceMixin:
    """Lightweight presence ping using cache (per-request)."""

    presence_ttl = 300  # seconds

    def _presence_key(self, user) -> str:
        return f"online:u:{getattr(user, 'pk', 'anon')}"

    def _mark_online(self, user):
        if getattr(user, "is_authenticated", False):
            cache.set(
                self._presence_key(user),
                timezone.now().isoformat(),
                self.presence_ttl,
            )

    def _is_online(self, user) -> bool:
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


class TeacherRequiredMixin(UserPassesTestMixin):
    """Allow superusers or users that actually have at least one assignment."""

    def test_func(self):
        u = self.request.user
        if getattr(u, "is_superuser", False):
            return True
        return my_assignments_qs(u).exists()

    def handle_no_permission(self):
        url = safe_reverse("custom_login")
        if url == "#":
            url = safe_reverse("login")
        return redirect(url)


class TeacherContextMixin(OnlinePresenceMixin):
    """Adds staff object, display name, and class-teacher context."""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        user = self.request.user
        staff = resolve_staff_for(user)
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

        ctx["staff"] = staff
        ctx["teacher_name"] = display_staff_name(staff, user)
        ctx["current_session_obj"] = current_session
        ctx["current_term_obj"] = current_term
        ctx["is_class_teacher"] = bool(class_teacher_assignments)
        ctx["class_teacher_assignments"] = class_teacher_assignments
        ctx["class_teacher_classes"] = class_teacher_classes
        return ctx


class ClassTeacherRequiredMixin(UserPassesTestMixin):
    """
    Allow only users who are active class teachers for the current session/term.
    If class_id is present in URL/GET, it must match one of the teacher's classes.
    """

    def get_target_student_class(self):
        class_id = (
            self.kwargs.get("class_id")
            or self.request.GET.get("class_id")
            or self.request.POST.get("class_id")
        )
        if not class_id:
            return None
        try:
            return StudentClass.objects.filter(pk=class_id).first()
        except Exception:
            return None

    def test_func(self):
        u = self.request.user
        if getattr(u, "is_superuser", False):
            return True

        current_session, current_term = get_current_session_term()
        target_class = self.get_target_student_class()

        return user_is_class_teacher(
            u,
            student_class=target_class,
            session=current_session,
            term=current_term,
        )

    def handle_no_permission(self):
        return redirect(safe_reverse("teachers:teacher_dashboard"))