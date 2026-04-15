# apps/teachers/models.py
from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from apps.result.models import ExamWindow
from apps.staffs.models import ClassTeacherAssignment, Staff
from apps.students.models import Student


class SchoolTermDates(models.Model):
    """
    Tarehe za shule kwa session/term husika.
    Hizi hujazwa mara moja tu, halafu hutumika kwenye PDF zote za class teacher.
    """

    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        related_name="teacher_term_dates",
    )
    academic_term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.CASCADE,
        related_name="teacher_term_dates",
    )

    closing_date = models.DateField(null=True, blank=True)
    reopening_date = models.DateField(null=True, blank=True)
    next_term_begins = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-academic_session_id", "-academic_term_id", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["academic_session", "academic_term"],
                name="uniq_teacher_school_term_dates",
            )
        ]
        indexes = [
            models.Index(fields=["academic_session", "academic_term"]),
            models.Index(fields=["active"]),
        ]

    def __str__(self) -> str:
        return f"{self.academic_session} / {self.academic_term}"

    @property
    def is_complete(self) -> bool:
        return bool(
            self.closing_date
            and self.reopening_date
            and self.next_term_begins
        )


class StudentClosingReport(models.Model):
    """
    Taarifa za mwanafunzi zinazojazwa na class teacher kwa session/term husika.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        LOCKED = "locked", "Locked"

    GRADE_CHOICES = [
        ("A", "A"),
        ("B", "B"),
        ("C", "C"),
        ("D", "D"),
        ("F", "F"),
    ]

    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="closing_reports",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.CASCADE,
        related_name="closing_reports",
    )
    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        related_name="student_closing_reports",
    )
    academic_term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.CASCADE,
        related_name="student_closing_reports",
    )

    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="student_closing_reports",
    )

    class_teacher_assignment = models.ForeignKey(
        ClassTeacherAssignment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="student_reports",
    )
    class_teacher = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="written_student_reports",
        limit_choices_to={"staff_category": "teaching"},
    )

    punctuality = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    conduct = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    academic_commitment = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    cleanliness = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    participation_in_class = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    games_and_sports = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    club_and_service = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)
    health_note = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)

    class_teacher_remark = models.TextField(blank=True)
    parent_guidance = models.TextField(blank=True)
    next_term_target = models.TextField(blank=True)

    promoted_to = models.ForeignKey(
        StudentClass,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promoted_students_reports",
    )

    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [
            "student_class__name",
            "student__surname",
            "student__firstname",
            "student_id",
        ]
        verbose_name = "Student Closing Report"
        verbose_name_plural = "Student Closing Reports"
        constraints = [
            models.UniqueConstraint(
                fields=["student", "academic_session", "academic_term"],
                name="unique_student_closing_report_per_term",
            )
        ]
        indexes = [
            models.Index(fields=["student_class", "academic_session", "academic_term"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self) -> str:
        return f"{self.student} • {self.academic_session} • {self.academic_term}"

    @property
    def is_editable(self) -> bool:
        return self.status != self.Status.LOCKED

    @property
    def is_complete(self) -> bool:
        required_grade_fields = [
            self.punctuality,
            self.conduct,
            self.academic_commitment,
            self.cleanliness,
            self.participation_in_class,
            self.games_and_sports,
            self.club_and_service,
        ]
        required_text_fields = [
            self.class_teacher_remark,
            self.parent_guidance,
            self.next_term_target,
        ]
        return all(required_grade_fields) and all(
            bool(str(v).strip()) for v in required_text_fields
        )

    def clean(self):
        errors = {}

        if self.class_teacher_assignment:
            ass = self.class_teacher_assignment

            if not ass.is_active:
                errors["class_teacher_assignment"] = "Selected class teacher assignment is inactive."

            if self.student_class_id and self.student_class_id != ass.student_class_id:
                errors["student_class"] = "Student class does not match class teacher assignment."

            if self.academic_session_id and self.academic_session_id != ass.academic_session_id:
                errors["academic_session"] = "Academic session does not match assignment."

            if self.academic_term_id and self.academic_term_id != ass.academic_term_id:
                errors["academic_term"] = "Academic term does not match assignment."

            if self.class_teacher_id and self.class_teacher_id != ass.staff_id:
                errors["class_teacher"] = "Class teacher does not match assignment."

        if self.exam_window:
            if self.academic_session_id and self.exam_window.session_id != self.academic_session_id:
                errors["exam_window"] = "Exam window session does not match report session."
            if self.academic_term_id and self.exam_window.term_id != self.academic_term_id:
                errors["exam_window"] = "Exam window term does not match report term."

        if errors:
            raise ValidationError(errors)

        super().clean()

    def save(self, *args, **kwargs):
        if self.class_teacher_assignment:
            self.student_class = self.class_teacher_assignment.student_class
            self.academic_session = self.class_teacher_assignment.academic_session
            self.academic_term = self.class_teacher_assignment.academic_term
            self.class_teacher = self.class_teacher_assignment.staff

        if self.status == self.Status.SUBMITTED and not self.submitted_at:
            self.submitted_at = timezone.now()

        if self.status == self.Status.LOCKED and not self.locked_at:
            self.locked_at = timezone.now()

        self.full_clean()
        super().save(*args, **kwargs)
