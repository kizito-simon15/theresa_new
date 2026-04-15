# apps/result/models_studentinfo.py

from __future__ import annotations

import logging
from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.students.models import Student
from apps.corecode.models import AcademicSession, AcademicTerm, ExamType

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# Simple form status for StudentInfos
# ─────────────────────────────────────────────────────────────
class StudentInfoStatus(models.TextChoices):
    DRAFT     = "draft", "Draft"          # Mwalimu hajaimaliza / bado anajaza
    SUBMITTED = "submitted", "Submitted"  # Mwalimu amemaliza, inasubiri approval
    APPROVED  = "approved", "Approved"    # Mkuu / admin amekagua na kuidhinisha


class StudentInfos(models.Model):
    """
    One row per student+session+term+exam for behaviour, comments & dates.

    NOTE:
      • This is the SINGLE source of truth for the "Student Infos" form.
      • Result cards simply read from here (no duplication).
    """

    student = models.ForeignKey(
        Student,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="studentinfos",
    )
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE)
    term    = models.ForeignKey(AcademicTerm, on_delete=models.CASCADE)
    exam    = models.ForeignKey(ExamType, on_delete=models.CASCADE)

    # Simple grading choices (A–F)
    GRADE_CHOICES = [
        ("A", "A"),
        ("B", "B"),
        ("C", "C"),
        ("D", "D"),
        ("F", "F"),
    ]

    discipline        = models.CharField(max_length=1, choices=GRADE_CHOICES, default="A")
    sports            = models.CharField(max_length=1, choices=GRADE_CHOICES, default="A")
    care_of_property  = models.CharField(max_length=1, choices=GRADE_CHOICES, default="A")
    collaborations    = models.CharField(max_length=1, choices=GRADE_CHOICES, default="A")

    date_of_closing   = models.DateField(default=timezone.now)
    date_of_opening   = models.DateField(default=timezone.now)

    teacher_comments  = models.TextField(blank=True, null=True, default="")
    head_comments     = models.TextField(blank=True, null=True, default="")
    academic_answers  = models.TextField(blank=True)

    # ───── Form / workflow status ─────
    status = models.CharField(
        max_length=16,
        choices=StudentInfoStatus.choices,
        default=StudentInfoStatus.DRAFT,
        help_text="Workflow status for this Student Infos form.",
    )
    status_updated_at = models.DateTimeField(auto_now=True)
    status_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_studentinfos",
    )

    class Meta:
        ordering = ["-date_of_closing"]
        indexes = [
            models.Index(fields=["student", "session", "term", "exam"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "session", "term", "exam"],
                name="uniq_student_info_session",
            )
        ]

    def __str__(self) -> str:
        return f"{self.student or 'No Student'} - {self.session} - {self.term}"

    # ─────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────
    def is_complete(self) -> bool:
        """
        Basic completeness check – used for UI badges etc.
        Does NOT force status, it's purely data-based.
        """
        try:
            return all(
                [
                    bool(self.discipline),
                    bool(self.sports),
                    bool(self.care_of_property),
                    bool(self.collaborations),
                    self.date_of_closing is not None,
                    self.date_of_opening is not None,
                ]
            ) and (
                self.teacher_comments is not None
                and self.head_comments is not None
            )
        except Exception as e:
            logger.error(f"Error checking StudentInfos completion: {str(e)}")
            return False

    def set_status(self, new_status: str, user=None, save: bool = True) -> None:
        """
        Small helper to move between DRAFT/SUBMITTED/APPROVED
        from your views without repeating logic.
        """
        if new_status not in StudentInfoStatus.values:
            raise ValueError(f"Invalid StudentInfoStatus: {new_status}")
        self.status = new_status
        if user is not None and getattr(user, "is_authenticated", False):
            self.status_updated_by = user
        if save:
            self.save(update_fields=["status", "status_updated_at", "status_updated_by"])
