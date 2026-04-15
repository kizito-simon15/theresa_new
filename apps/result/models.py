# apps/result/models.py
"""
Results app models
Lifecycle: configure → open → capture → moderate → approve → publish.

Depends on:
- apps.corecode: AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
- apps.students: Student, StudentTermAssignment
- apps.staffs:   Staff
- accounts:      settings.AUTH_USER_MODEL
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional, Iterable

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.db.models import Q, UniqueConstraint
from django.utils import timezone

from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    StudentClass,
    Subject,
)
from apps.students.models import Student, StudentTermAssignment
from apps.staffs.models import Staff

from apps.result.grading import POINTS as GRADE_POINTS

MAX_SCORE = Decimal("50")


# ─────────────────────────────────────────────────────────────
# Choice enums
# ─────────────────────────────────────────────────────────────
class WindowStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"
    LOCKED = "locked", "Locked"
    PUBLISHED = "published", "Published"


class EntryStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SUBMITTED = "submitted", "Submitted"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


# ─────────────────────────────────────────────────────────────
# Audit trail
# ─────────────────────────────────────────────────────────────
class ResultActivity(models.Model):
    ACTIONS = [
        ("open", "Open entry window"),
        ("close", "Close entry window"),
        ("approve", "Approve mark"),
        ("reject", "Reject mark"),
        ("submit", "Submit marks"),
        ("draft", "Save draft marks"),
        ("publish", "Publish results"),
        ("approve-bulk", "Approve in bulk"),
        ("lock", "Lock window"),
        ("save", "Save / Update"),
        ("delete", "Delete"),
        ("export", "Export"),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="result_activities",
    )
    action = models.CharField(max_length=16, choices=ACTIONS)
    title = models.CharField(max_length=255)
    meta = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["-created_at", "action"])]

    def __str__(self) -> str:
        return f"{self.title} · {self.created_at:%Y-%m-%d %H:%M}"


# ─────────────────────────────────────────────────────────────
# Weighting (within one window)
# ─────────────────────────────────────────────────────────────
class WeightingScheme(models.Model):
    name = models.CharField(max_length=80)
    exam_type = models.ForeignKey(
        ExamType,
        on_delete=models.CASCADE,
        related_name="weighting_schemes",
    )
    student_class = models.ForeignKey(
        StudentClass,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="weighting_schemes",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["name", "exam_type", "student_class"],
                name="uniq_weighting_name_exam_class",
            )
        ]
        ordering = ["exam_type__name", "student_class__name", "name"]

    def __str__(self) -> str:
        scope = f" / {self.student_class}" if self.student_class else ""
        return f"{self.name} [{self.exam_type}{scope}]"

    def total_weight_pct(self) -> Decimal:
        return self.components.aggregate(
            s=models.Sum("weight_pct")
        )["s"] or Decimal("0")


class WeightingComponent(models.Model):
    scheme = models.ForeignKey(
        WeightingScheme,
        on_delete=models.CASCADE,
        related_name="components",
    )
    code = models.SlugField(
        max_length=20,
        help_text="Short code, e.g. CAT / PRACT / FINAL",
    )
    label = models.CharField(max_length=80)
    out_of = models.PositiveIntegerField(
        default=50,
        validators=[MinValueValidator(1)],
    )
    weight_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("100.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["scheme", "code"],
                name="uniq_scheme_component_code",
            )
        ]
        ordering = ["scheme", "code"]

    def __str__(self) -> str:
        return f"{self.scheme.name}:{self.code} ({self.weight_pct}%)"


# ─────────────────────────────────────────────────────────────
# Cross-window combinations
# ─────────────────────────────────────────────────────────────
class CrossWindowScheme(models.Model):
    name = models.CharField(max_length=80)
    target_exam_type = models.ForeignKey(
        ExamType,
        on_delete=models.CASCADE,
        related_name="cross_schemes",
    )
    student_class = models.ForeignKey(
        StudentClass,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cross_schemes",
    )
    is_active = models.BooleanField(default=True)

    require_all_components = models.BooleanField(
        default=True,
        help_text="If true, skip combined total unless all components exist.",
    )
    prefer_same_term = models.BooleanField(
        default=True,
        help_text="Prefer source windows in the same term; else fallback to earlier ones in session.",
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["target_exam_type", "student_class", "name"],
                name="uniq_cross_scheme_scope",
            )
        ]
        ordering = ["target_exam_type__name", "student_class__name", "name"]

    def __str__(self) -> str:
        scope = f" / {self.student_class}" if self.student_class else " / All classes"
        return f"{self.name} → {self.target_exam_type}{scope}"


class CrossWindowComponent(models.Model):
    scheme = models.ForeignKey(
        CrossWindowScheme,
        on_delete=models.CASCADE,
        related_name="components",
    )
    source_exam_type = models.ForeignKey(
        ExamType,
        on_delete=models.CASCADE,
        related_name="+",
    )
    label = models.CharField(max_length=40, blank=True)
    weight_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("100.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["scheme", "source_exam_type"],
                name="uniq_cross_component_source",
            )
        ]
        ordering = ["scheme_id", "id"]

    def __str__(self) -> str:
        return f"{self.source_exam_type} @ {self.scheme} ({self.weight_pct}%)"


# ─────────────────────────────────────────────────────────────
# Teaching assignment
# ─────────────────────────────────────────────────────────────
class AssignmentRole(models.TextChoices):
    LEAD = "lead", "Lead teacher"
    ASSISTANT = "assistant", "Assistant"
    MODERATOR = "moderator", "Moderator"


class TeachingAssignmentQuerySet(models.QuerySet):
    def active(self, at=None):
        at = (at or timezone.now()).date()
        return (
            self.filter(active=True)
            .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=at))
            .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=at))
        )

    def for_user(self, user):
        if not user:
            return self.none()

        cond = Q(user=user)

        try:
            for attr in (
                "teacheruser",
                "academicuser",
                "bursoruser",
                "secretaryuser",
                "headteacheruser",
            ):
                child = getattr(user, attr, None)
                if child and getattr(child, "staff_id", None):
                    cond |= Q(staff=child.staff)
        except Exception:
            pass

        return self.filter(cond)

    def for_window(self, window: "ExamWindow"):
        if not window:
            return self
        return self.filter(
            Q(session__isnull=True) | Q(session=window.session),
            Q(term__isnull=True) | Q(term=window.term),
        )


class TeachingAssignment(models.Model):
    staff = models.ForeignKey(
        Staff,
        on_delete=models.CASCADE,
        related_name="teaching_assignments",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="teaching_assignments",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.CASCADE,
        related_name="teaching_assignments",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="teaching_assignments",
    )
    role = models.CharField(
        max_length=16,
        choices=AssignmentRole.choices,
        default=AssignmentRole.LEAD,
    )

    session = models.ForeignKey(
        AcademicSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="teaching_assignments",
    )
    term = models.ForeignKey(
        AcademicTerm,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="teaching_assignments",
    )

    active = models.BooleanField(default=True)
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TeachingAssignmentQuerySet.as_manager()

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=[
                    "staff",
                    "student_class",
                    "subject",
                    "session",
                    "term",
                    "role",
                ],
                name="uniq_staff_class_subject_session_term_role",
            ),
            UniqueConstraint(
                fields=["user", "student_class", "subject", "session", "term", "role"],
                condition=Q(user__isnull=False),
                name="uniq_user_class_subject_session_term_role",
            ),
            models.CheckConstraint(
                check=Q(valid_to__isnull=True)
                | Q(valid_from__isnull=True)
                | Q(valid_to__gte=models.F("valid_from")),
                name="assignment_valid_to_after_from",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "active"]),
            models.Index(fields=["student_class", "subject"]),
            models.Index(fields=["session", "term"]),
            models.Index(fields=["role"]),
        ]
        ordering = [
            "student_class__name",
            "subject__name",
            "staff__surname",
            "staff__firstname",
        ]

    def __str__(self) -> str:
        who = self.user or self.staff
        return f"{who} → {self.student_class} / {self.subject} [{self.role}]"


# ─────────────────────────────────────────────────────────────
# Exam window
# ─────────────────────────────────────────────────────────────
class ExamWindow(models.Model):
    name = models.CharField(
        max_length=120,
        help_text="Friendly name, e.g., 2025 Term II Midterm",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        related_name="exam_windows",
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.PROTECT,
        related_name="exam_windows",
    )
    exam_type = models.ForeignKey(
        ExamType,
        on_delete=models.PROTECT,
        related_name="exam_windows",
    )

    classes = models.ManyToManyField(
        StudentClass,
        related_name="exam_windows",
        blank=True,
    )
    subjects = models.ManyToManyField(
        Subject,
        related_name="exam_windows",
        blank=True,
    )

    weighting = models.ForeignKey(
        WeightingScheme,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="exam_windows",
    )

    status = models.CharField(
        max_length=12,
        choices=WindowStatus.choices,
        default=WindowStatus.DRAFT,
    )
    open_from = models.DateTimeField(null=True, blank=True)
    open_to = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_exam_windows",
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="closed_exam_windows",
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_exam_windows",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["session", "term", "exam_type", "status"]),
            models.Index(fields=["status"]),
            models.Index(fields=["open_from", "open_to"]),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} [{self.session} • {self.term} • {self.exam_type}]"

    def clean(self):
        super().clean()

        if self.open_from and self.open_to and self.open_from > self.open_to:
            raise ValidationError({"open_to": "Must be on/after open_from."})

        if self.weighting and self.weighting.exam_type_id != self.exam_type_id:
            raise ValidationError(
                {"weighting": "Selected weighting scheme belongs to a different exam type."}
            )

    @property
    def is_open_now(self) -> bool:
        if self.status != WindowStatus.OPEN:
            return False
        now = timezone.now()
        if self.open_from and now < self.open_from:
            return False
        if self.open_to and now > self.open_to:
            return False
        return True

    @property
    def uses_scoped_coverage(self) -> bool:
        try:
            return self.scope_rows.exists()
        except Exception:
            return False

    def scope_qs(self):
        return self.scope_rows.select_related("student_class", "subject", "teacher")

    def subjects_for_class(self, student_class: StudentClass):
        if self.uses_scoped_coverage:
            ids = (
                self.scope_qs()
                .filter(student_class=student_class)
                .values_list("subject_id", flat=True)
                .distinct()
            )
            return Subject.objects.filter(id__in=ids).order_by("name")

        subs = self.subjects.all()
        if subs.exists():
            return subs.order_by("name")

        return Subject.objects.all().order_by("name")

    def covers_subject(self, subject: Subject) -> bool:
        if self.uses_scoped_coverage:
            return self.scope_qs().filter(subject=subject).exists()
        subs = self.subjects.all()
        return (not subs.exists()) or subs.filter(pk=subject.pk).exists()

    def covers_class(self, student_class: StudentClass) -> bool:
        if self.uses_scoped_coverage:
            return self.scope_qs().filter(student_class=student_class).exists()

        cls_m2m = self.classes.all()
        if not cls_m2m.exists():
            return True

        return cls_m2m.filter(pk=student_class.pk).exists()

    def covers_class_subject(self, student_class: StudentClass, subject: Subject) -> bool:
        if self.uses_scoped_coverage:
            return self.scope_qs().filter(
                student_class=student_class,
                subject=subject,
            ).exists()
        return self.covers_class(student_class) and self.covers_subject(subject)

    def student_classes(self) -> Iterable[StudentClass]:
        if self.uses_scoped_coverage:
            ids = (
                self.scope_qs()
                .values_list("student_class_id", flat=True)
                .distinct()
            )
            for c in StudentClass.objects.filter(id__in=ids).order_by("name"):
                yield c
            return

        qs = self.classes.all()
        if not qs.exists():
            for c in StudentClass.objects.all().order_by("name"):
                yield c
            return

        for c in qs.order_by("name"):
            yield c

    def _dt(self):
        return self.open_from or self.created_at

    def cross_scheme_for_class(
        self,
        student_class: StudentClass,
    ) -> Optional[CrossWindowScheme]:
        qs = CrossWindowScheme.objects.filter(
            target_exam_type=self.exam_type,
            is_active=True,
        )
        obj = qs.filter(student_class=student_class).first()
        if obj:
            return obj
        return qs.filter(student_class__isnull=True).first()

    def find_source_window(
        self,
        *,
        source_exam_type: ExamType,
        student_class: StudentClass,
        subject: Subject,
        prefer_same_term: bool,
    ) -> Optional["ExamWindow"]:
        qs = ExamWindow.objects.filter(
            session=self.session,
            exam_type=source_exam_type,
        ).exclude(pk=self.pk)

        if prefer_same_term:
            qs = qs.filter(term=self.term)

        ref_time = self._dt()
        qs = qs.filter(
            Q(open_from__lt=ref_time)
            | Q(open_from__isnull=True, created_at__lt=ref_time)
        ).order_by("-open_from", "-created_at")

        for w in qs:
            if w.covers_class_subject(student_class, subject):
                return w
        return None


# ─────────────────────────────────────────────────────────────
# Scoped coverage
# ─────────────────────────────────────────────────────────────
class ExamWindowScope(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="scope_rows",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.CASCADE,
        related_name="exam_scopes",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="exam_scopes",
    )
    teacher = models.ForeignKey(
        Staff,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="exam_window_scopes",
        help_text="Optional: teacher responsible for this class & subject in this window.",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student_class", "subject"],
                name="uniq_window_class_subject_scope",
            )
        ]
        ordering = ["window", "student_class__name", "subject__name"]
        indexes = [
            models.Index(fields=["window"]),
            models.Index(fields=["student_class"]),
            models.Index(fields=["subject"]),
        ]

    def __str__(self) -> str:
        return f"{self.window} • {self.student_class} • {self.subject}"


# ─────────────────────────────────────────────────────────────
# Student subject registration
# ─────────────────────────────────────────────────────────────
class StudentSubjectRegistration(models.Model):
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="subject_regs",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="student_regs",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.CASCADE,
        related_name="student_subject_regs",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        related_name="student_subject_regs",
    )
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["student", "subject", "student_class", "session"],
                name="uniq_student_subject_class_session",
            )
        ]
        indexes = [
            models.Index(fields=["student_class", "subject"]),
            models.Index(fields=["session"]),
            models.Index(fields=["active"]),
        ]
        ordering = ["student__firstname", "subject__name"]

    def __str__(self) -> str:
        return f"{self.student} → {self.subject} ({self.session})"


# ─────────────────────────────────────────────────────────────
# Mark entries
# ─────────────────────────────────────────────────────────────
class MarkEntry(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="mark_entries",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="mark_entries",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.PROTECT,
        related_name="mark_entries",
    )

    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entered_mark_entries",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_mark_entries",
    )

    status = models.CharField(
        max_length=12,
        choices=EntryStatus.choices,
        default=EntryStatus.DRAFT,
    )
    absent = models.BooleanField(default=False)
    excused = models.BooleanField(default=False)

    raw_total = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_SCORE)],
    )
    moderated_total = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_SCORE)],
        help_text="If moderation applied, final total after moderation (0–50).",
    )
    moderation_reason = models.CharField(max_length=255, blank=True)
    comment = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student", "subject"],
                name="uniq_window_student_subject",
            ),
            models.CheckConstraint(
                check=~(Q(absent=True) & Q(excused=True)),
                name="entry_not_absent_and_excused",
            ),
        ]
        indexes = [
            models.Index(fields=["window", "subject"]),
            models.Index(fields=["window", "student"]),
            models.Index(fields=["window", "status"]),
            models.Index(fields=["status"]),
        ]
        ordering = ["student__firstname", "subject__name"]

    def __str__(self) -> str:
        return f"{self.student} – {self.subject} @ {self.window}"

    def clean(self):
        super().clean()

        if self.absent and self.excused:
            raise ValidationError("A student cannot be both absent and excused.")

        if (self.absent or self.excused) and (
            self.raw_total is not None or self.moderated_total is not None
        ):
            raise ValidationError(
                "Absent/excused entries should not carry a score."
            )

    def has_components(self) -> bool:
        return self.components.exists()

    def computed_total_from_components(self) -> Optional[Decimal]:
        scheme = self.window.weighting
        if not scheme:
            return None

        comps = list(scheme.components.all())
        if not comps:
            return None

        entered = {c.component_code: c for c in self.components.all()}
        total = Decimal("0")

        for wc in comps:
            row = entered.get(wc.code)
            if not row:
                return None

            frac = (row.raw or Decimal("0")) / Decimal(wc.out_of)
            total += (
                frac
                * (Decimal(wc.weight_pct) / Decimal("100"))
                * MAX_SCORE
            )

        total = max(Decimal("0"), min(total, MAX_SCORE))
        return total.quantize(Decimal("0.01"))

    def final_total(self) -> Optional[Decimal]:
        if self.absent or self.excused:
            return None
        if self.moderated_total is not None:
            return self.moderated_total
        ct = self.computed_total_from_components()
        if ct is not None:
            return ct
        return self.raw_total


class MarkComponentEntry(models.Model):
    entry = models.ForeignKey(
        MarkEntry,
        on_delete=models.CASCADE,
        related_name="components",
    )
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="component_entries",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="component_entries",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.PROTECT,
        related_name="component_entries",
    )

    component_code = models.SlugField(max_length=20)
    raw = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    out_of = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        validators=[MinValueValidator(1)],
    )

    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entered_component_entries",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["entry", "component_code"],
                name="uniq_entry_component",
            ),
            models.CheckConstraint(
                check=Q(raw__lte=models.F("out_of")),
                name="component_raw_lte_out_of",
            ),
        ]
        indexes = [
            models.Index(fields=["window", "subject"]),
            models.Index(fields=["component_code"]),
        ]
        ordering = ["component_code"]

    def __str__(self) -> str:
        return f"{self.entry.student} – {self.subject} [{self.component_code}]"

    def clean(self):
        super().clean()
        if self.raw is not None and self.out_of is not None and self.raw > self.out_of:
            raise ValidationError({"raw": "Raw score cannot exceed out_of."})


# ─────────────────────────────────────────────────────────────
# Grading
# ─────────────────────────────────────────────────────────────
GRADE_LETTERS = (
    ("A", "Excellent"),
    ("B", "Very Good"),
    ("C", "Good"),
    ("D", "Satisfactory"),
    ("E", "Poor"),
)


class GradeScale(models.Model):
    name = models.CharField(max_length=80)
    session = models.ForeignKey(
        AcademicSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="grade_scales",
    )
    term = models.ForeignKey(
        AcademicTerm,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="grade_scales",
    )
    is_default = models.BooleanField(default=False)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["name", "session", "term"],
                name="uniq_grade_scale_scope",
            )
        ]
        ordering = ["-is_default", "name"]

    def __str__(self) -> str:
        scope = f" ({self.session}/{self.term})" if (self.session or self.term) else ""
        return f"{self.name}{scope}"


class GradeBand(models.Model):
    scale = models.ForeignKey(
        GradeScale,
        on_delete=models.CASCADE,
        related_name="bands",
    )
    min_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_SCORE)],
    )
    max_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_SCORE)],
    )
    letter = models.CharField(max_length=1, choices=GRADE_LETTERS)
    points = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    remark = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            UniqueConstraint(fields=["scale", "letter"], name="uniq_scale_letter"),
            models.CheckConstraint(
                check=Q(min_score__lte=models.F("max_score")),
                name="band_min_le_max",
            ),
        ]
        ordering = ["-min_score", "letter"]

    def __str__(self) -> str:
        return f"{self.letter} {self.min_score}–{self.max_score}"

    def save(self, *args, **kwargs):
        self.points = GRADE_POINTS[self.letter]
        super().save(*args, **kwargs)


# ─────────────────────────────────────────────────────────────
# Published aggregates
# ─────────────────────────────────────────────────────────────
class ResultAggregate(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="aggregates",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="aggregates",
    )

    # NEW: helps result list calculate/remember exact scope
    subject_count = models.PositiveIntegerField(default=0)
    total_score = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )

    overall_average = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
    )
    total_points = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        null=True,
        blank=True,
    )
    final_letter = models.CharField(
        max_length=1,
        choices=GRADE_LETTERS,
        blank=True,
    )
    position_in_class = models.PositiveIntegerField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student"],
                name="uniq_aggregate_window_student",
            )
        ]
        indexes = [
            models.Index(fields=["window"]),
            models.Index(fields=["position_in_class"]),
        ]
        ordering = ["position_in_class", "student__firstname"]

    def __str__(self) -> str:
        return f"Aggregate: {self.student} @ {self.window}"


class ResultSubjectAggregate(models.Model):
    aggregate = models.ForeignKey(
        ResultAggregate,
        on_delete=models.CASCADE,
        related_name="subjects",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.PROTECT,
        related_name="subject_aggregates",
    )
    total = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
    )
    letter = models.CharField(max_length=1, choices=GRADE_LETTERS, blank=True)
    points = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["aggregate", "subject"],
                name="uniq_subject_aggregate",
            )
        ]
        ordering = ["subject__name"]

    def __str__(self) -> str:
        return f"{self.aggregate.student} – {self.subject}: {self.total}"


# ─────────────────────────────────────────────────────────────
# Result-card extras
# ─────────────────────────────────────────────────────────────
class ConductAttribute(models.Model):
    code = models.SlugField(max_length=32, unique=True)
    name = models.CharField(max_length=80)
    order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "name"]
        indexes = [models.Index(fields=["active", "order"])]

    def __str__(self) -> str:
        return self.name


class ConductGrade(models.TextChoices):
    A = "A", "Excellent"
    B = "B", "Very Good"
    C = "C", "Good"
    D = "D", "Satisfactory"
    F = "F", "Poor"


class ConductRating(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="conduct_ratings",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="conduct_ratings",
    )
    attribute = models.ForeignKey(
        ConductAttribute,
        on_delete=models.CASCADE,
        related_name="ratings",
    )
    grade = models.CharField(max_length=1, choices=ConductGrade.choices)
    note = models.CharField(max_length=255, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entered_conduct_ratings",
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student", "attribute"],
                name="uniq_conduct_window_student_attr",
            )
        ]
        ordering = ["student__firstname", "attribute__order"]
        indexes = [
            models.Index(fields=["window"]),
            models.Index(fields=["student"]),
        ]

    def __str__(self) -> str:
        return f"{self.student} – {self.attribute} : {self.grade}"


class AttendanceRecord(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    present = models.PositiveIntegerField(default=0)
    absent = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=255, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entered_attendance_records",
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student"],
                name="uniq_attendance_window_student",
            )
        ]
        indexes = [models.Index(fields=["window"])]
        ordering = ["student__firstname"]

    def __str__(self) -> str:
        return f"Attendance: {self.student} @ {self.window}"


class PromotionDecision(models.TextChoices):
    PROMOTE = "promote", "Promote"
    REPEAT = "repeat", "Repeat"
    PENDING = "pending", "Pending"


class PromotionRecord(models.Model):
    window = models.ForeignKey(
        ExamWindow,
        on_delete=models.CASCADE,
        related_name="promotion_records",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="promotion_records",
    )
    decision = models.CharField(
        max_length=16,
        choices=PromotionDecision.choices,
        default=PromotionDecision.PENDING,
    )
    to_class = models.ForeignKey(
        StudentClass,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotion_targets",
    )
    note = models.CharField(max_length=255, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entered_promotion_records",
    )

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["window", "student"],
                name="uniq_promotion_window_student",
            )
        ]
        indexes = [
            models.Index(fields=["window"]),
            models.Index(fields=["decision"]),
        ]
        ordering = ["student__firstname"]

    def __str__(self) -> str:
        return f"Promotion: {self.student} → {self.to_class or '—'} ({self.decision})"


# ─────────────────────────────────────────────────────────────
# Backward-compatible wrappers
# Keep old imports working, but real logic lives in utils.py
# ─────────────────────────────────────────────────────────────
def _has_field(model, name: str) -> bool:
    try:
        model._meta.get_field(name)
        return True
    except Exception:
        return False


def students_for_window_and_class(
    window: ExamWindow,
    student_class: StudentClass,
) -> Iterable[Student]:
    from .utils import students_for_window_and_class as _impl
    return _impl(window, student_class)


def students_for_marks_grid(
    window: ExamWindow,
    student_class: StudentClass,
    subject: Subject,
) -> Iterable[Student]:
    from .utils import students_for_marks_grid as _impl
    return _impl(window, student_class, subject)


def student_studies_subject(
    *,
    student: Student,
    session: AcademicSession,
    student_class: StudentClass,
    subject: Subject,
) -> bool:
    from .utils import student_studies_subject as _impl
    return _impl(
        student=student,
        session=session,
        student_class=student_class,
        subject=subject,
    )