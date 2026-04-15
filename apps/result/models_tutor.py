# apps/result/models_tutor.py
from __future__ import annotations

from typing import Optional, Tuple

from django.conf import settings
from django.db import models, transaction
from django.db.models import Q

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from apps.staffs.models import Staff

__all__ = ["ClassTutor", "ClassTutorQuerySet"]


# ─────────────────────────────────────────────────────────────
# QuerySet
# ─────────────────────────────────────────────────────────────
class ClassTutorQuerySet(models.QuerySet):
    def active(self):
        return self.filter(active=True)

    def for_scope(
        self,
        sclass: StudentClass,
        session: Optional[AcademicSession] = None,
        term: Optional[AcademicTerm] = None,
    ):
        return self.filter(student_class=sclass, session=session, term=term)

    def for_class(self, sclass: StudentClass):
        return self.filter(student_class=sclass)

    def for_session(self, session: Optional[AcademicSession]):
        return self.filter(session=session)

    def for_term(self, term: Optional[AcademicTerm]):
        return self.filter(term=term)

    def for_window(self, window) -> "ClassTutorQuerySet":
        """
        Lazy import to avoid circular imports with ExamWindow.
        """
        return self.filter(session=getattr(window, "session", None), term=getattr(window, "term", None))

    def for_student(self, student) -> "ClassTutorQuerySet":
        return self.filter(student_class=getattr(student, "current_class", None))


# ─────────────────────────────────────────────────────────────
# Model
# ─────────────────────────────────────────────────────────────
class ClassTutor(models.Model):
    """
    Class Tutor (mwalimu wa darasa).

    Exactly ONE *active* tutor per (class, session, term) scope (session/term may be NULL).
    Keep history by setting old records to active=False.

    Tips:
    • Use ClassTutor.resolve_for(sclass, session, term) to fetch the best active tutor.
    • Use ClassTutor.resolve_for_student_window(student, window) for the common case in views.
    """
    student_class = models.ForeignKey(
        StudentClass, on_delete=models.CASCADE, related_name="tutors"
    )
    staff = models.ForeignKey(
        Staff, on_delete=models.PROTECT, related_name="class_tutor_of"
    )
    # Optional convenience link to a login account
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

    session = models.ForeignKey(
        AcademicSession, null=True, blank=True, on_delete=models.SET_NULL
    )
    term = models.ForeignKey(
        AcademicTerm, null=True, blank=True, on_delete=models.SET_NULL
    )

    active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ClassTutorQuerySet.as_manager()

    class Meta:
        ordering = ["student_class__name", "-active", "-updated_at"]
        indexes = [
            models.Index(fields=["student_class", "active"]),
            models.Index(fields=["session", "term"]),
            models.Index(fields=["student_class", "session", "term", "active"]),
        ]
        constraints = [
            # Ensure only one ACTIVE tutor exists for a (class, session, term) scope
            models.UniqueConstraint(
                fields=["student_class", "session", "term"],
                condition=Q(active=True),
                name="uniq_active_tutor_per_class_scope",
            ),
        ]

    # ── display helpers ───────────────────────────────────────
    def __str__(self) -> str:
        scope_parts = []
        if self.session_id:
            scope_parts.append(str(self.session))
        if self.term_id:
            scope_parts.append(str(self.term))
        scope_txt = f" [{', '.join(scope_parts)}]" if scope_parts else ""
        return f"{self.student_class} → {self.staff}{scope_txt}"

    @property
    def scope(self) -> Tuple[int, Optional[int], Optional[int]]:
        """(class_id, session_id, term_id) tuple."""
        return (self.student_class_id, self.session_id, self.term_id)

    @property
    def account_user(self):
        """
        Prefer the explicit .user; otherwise try to infer a linked CustomUser from Staff.
        We avoid hard imports at module import time (lazy inside the method).
        """
        if self.user_id:
            return self.user
        return self._infer_user_from_staff(self.staff)

    # ── save logic (enforce "single active" per scope) ────────
    def save(self, *args, **kwargs):
        """
        On save:
        • If user is empty, try to auto-fill from Staff (best-effort).
        • If saving as active=True, deactivate any other active tutor in the same scope.
        """
        if self.user_id is None and self.staff_id:
            inferred = self._infer_user_from_staff(self.staff)
            if inferred:
                self.user = inferred

        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.active:
                (ClassTutor.objects
                 .filter(student_class=self.student_class,
                         session=self.session,
                         term=self.term,
                         active=True)
                 .exclude(pk=self.pk)
                 .update(active=False))

    # ── resolution helpers (class methods) ────────────────────
    @classmethod
    def resolve_for(
        cls,
        sclass: StudentClass,
        session: Optional[AcademicSession] = None,
        term: Optional[AcademicTerm] = None,
    ) -> Optional["ClassTutor"]:
        """
        Pick the best ACTIVE tutor for a class using fallbacks:
          1) exact (session, term)
          2) exact (session, term=NULL)
          3) global (session=NULL, term=NULL)
        """
        qs = cls.objects.active().filter(student_class=sclass)

        if session and term:
            t = qs.filter(session=session, term=term).select_related("staff").first()
            if t:
                return t

        if session:
            t = qs.filter(session=session, term__isnull=True).select_related("staff").first()
            if t:
                return t

        return qs.filter(session__isnull=True, term__isnull=True).select_related("staff").first()

    @classmethod
    def resolve_for_student_window(cls, student, window) -> Optional["ClassTutor"]:
        """
        Convenience: get the tutor for a (student, window) pair.
        """
        sclass = getattr(student, "current_class", None)
        if not sclass:
            return None
        session = getattr(window, "session", None)
        term = getattr(window, "term", None)
        return cls.resolve_for(sclass, session=session, term=term)

    # ── private helpers ───────────────────────────────────────
    @staticmethod
    def _infer_user_from_staff(staff: Optional[Staff]):
        """
        Best-effort inference of a CustomUser linked to a Staff through any
        staff-based account (TeacherUser, AcademicUser, HeadTeacherUser, etc.).
        Safe if those models don't exist.
        """
        if not staff:
            return None
        # If your Staff has a direct relation to a user, prefer it
        for field in ("user", "account", "auth_user"):
            if hasattr(staff, f"{field}_id") and getattr(staff, f"{field}_id"):
                return getattr(staff, field)

        # Try known child account models (lazy import, each may not exist)
        try:
            from accounts.models import TeacherUser, AcademicUser, HeadTeacherUser, BursorUser, SecretaryUser  # type: ignore
            for Model in (TeacherUser, AcademicUser, HeadTeacherUser, BursorUser, SecretaryUser):
                u = Model.objects.filter(staff=staff).values_list("id", flat=True).first()
                if u:
                    # child instance is a CustomUser (multi-table inheritance)
                    return Model.objects.get(pk=u)
        except Exception:
            pass
        return None
