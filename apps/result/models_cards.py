# apps/result/models_cards.py
"""
Result card models – clean but complete.

Layers:
  - ResultCardTemplate: layout & toggles (logo, behaviour, comments, etc.)
  - ResultCardSignatory: optional signers shown on the card (Head, Class teacher…)
  - ResultCardBatch: one run of cards for Session + Term + Class + ExamType
  - ResultCard: single student card linked to marks + StudentInfos
"""

from __future__ import annotations

from decimal import Decimal
from typing import Iterable, Optional, TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.db.models import UniqueConstraint
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass, ExamType
from apps.students.models import Student

if TYPE_CHECKING:
    from apps.result.models import (
        ExamWindow,
        CrossWindowScheme,
        ResultAggregate,
        ResultSubjectAggregate,
    )


# ─────────────────────────────────────────────────────────────
# Choice enums
# ─────────────────────────────────────────────────────────────
class CardKind(models.TextChoices):
    SINGLE = "single", "Single exam"
    COMBINED = "combined", "Combined exams"
    AUTO = "auto", "Auto (prefer combined if available)"


class CardStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    READY = "ready", "Ready"
    PRINTED = "printed", "Printed"
    ARCHIVED = "archived", "Archived"


class PaperSize(models.TextChoices):
    A4 = "A4", "A4"
    A5 = "A5", "A5"


class Orientation(models.TextChoices):
    PORTRAIT = "portrait", "Portrait"
    LANDSCAPE = "landscape", "Landscape"


# ─────────────────────────────────────────────────────────────
# Template & signatories
# ─────────────────────────────────────────────────────────────
class ResultCardTemplate(models.Model):
    """
    Re-usable layout/config for result cards.
    """

    name = models.CharField(max_length=80, unique=True)
    description = models.CharField(max_length=255, blank=True)

    default_kind = models.CharField(
        max_length=16,
        choices=CardKind.choices,
        default=CardKind.AUTO,
        help_text="Default behaviour when a batch does not override kind.",
    )

    paper_size = models.CharField(
        max_length=8,
        choices=PaperSize.choices,
        default=PaperSize.A4,
    )
    orientation = models.CharField(
        max_length=12,
        choices=Orientation.choices,
        default=Orientation.PORTRAIT,
    )

    # Layout toggles
    show_logo = models.BooleanField(default=True)
    show_school_title = models.BooleanField(default=True)
    show_class_teacher = models.BooleanField(default=True)
    show_head_teacher = models.BooleanField(default=True)

    # StudentInfos / behaviour section
    show_behaviour = models.BooleanField(
        default=True,
        help_text="Onyesha sehemu ya tabia (discipline, sports, care, collaborations).",
    )
    show_comments = models.BooleanField(
        default=True,
        help_text="Onyesha maoni ya mwalimu wa darasa na mkuu.",
    )
    show_term_dates = models.BooleanField(
        default=True,
        help_text="Onyesha tarehe za kufunga na kufungua.",
    )

    # Subject-level info
    show_subject_totals = models.BooleanField(
        default=True,
        help_text="Show per-subject totals/grades.",
    )
    show_subject_points = models.BooleanField(
        default=True,
        help_text="Show per-subject points (A:1 … E:5) when available.",
    )
    show_raw_marks = models.BooleanField(
        default=False,
        help_text="Show raw marks alongside final totals.",
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_active", "name"]

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.name


class ResultCardSignatory(models.Model):
    """
    Mtu/jukumu linaloonekana kwenye kadi (Head Teacher, Class Teacher, n.k.).
    """

    template = models.ForeignKey(
        ResultCardTemplate,
        on_delete=models.CASCADE,
        related_name="signatories",
    )
    title = models.CharField(max_length=80)
    staff = models.ForeignKey(
        "staffs.Staff",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="card_signatory_roles",
    )
    display_name = models.CharField(
        max_length=120,
        blank=True,
        help_text="Ukitia hapa, jina hili ndilo litatumika badala ya jina la Staff.",
    )
    order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["template", "order", "title"]
        constraints = [
            UniqueConstraint(
                fields=["template", "title", "staff"],
                name="uniq_template_signatory_title_staff",
            )
        ]

    def __str__(self) -> str:  # pragma: no cover - trivial
        who = self.display_name or (str(self.staff) if self.staff_id else "—")
        return f"{self.template.name}: {self.title} ({who})"

    @property
    def resolved_name(self) -> str:
        if self.display_name:
            return self.display_name
        if self.staff_id:
            return str(self.staff)
        return self.title


# ─────────────────────────────────────────────────────────────
# Batches (Session + Term + Class + ExamType)
# ─────────────────────────────────────────────────────────────
class ResultCardBatch(models.Model):
    """
    Run ya kadi kwa context moja:
        Session + Term + Class + Exam Type (+ Template)

    Mode:
      - SINGLE   → hutumia ExamWindow moja (ResultAggregate).
      - COMBINED → hutumia CrossWindowScheme (multi-window).
      - AUTO     → system inaamua (ikiwepo scheme active → COMBINED; vinginevyo SINGLE).
    """

    template = models.ForeignKey(
        ResultCardTemplate,
        on_delete=models.PROTECT,
        related_name="batches",
    )
    title = models.CharField(
        max_length=120,
        help_text="mf. '2025 Term I Monthly Test Report Cards – Grade 4'",
    )

    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        related_name="card_batches",
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.PROTECT,
        related_name="card_batches",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.PROTECT,
        related_name="card_batches",
    )
    exam_type = models.ForeignKey(
        ExamType,
        on_delete=models.PROTECT,
        related_name="card_batches",
    )

    kind = models.CharField(
        max_length=16,
        choices=CardKind.choices,
        default=CardKind.AUTO,
    )

    # string references to avoid circular imports at import-time
    window = models.ForeignKey(
        "result.ExamWindow",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="card_batches",
        help_text="Kwa SINGLE: exam window yenye aggregates.",
    )
    combined_scheme = models.ForeignKey(
        "result.CrossWindowScheme",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="card_batches",
        help_text="Kwa COMBINED: cross-window scheme ya kutoa matokeo.",
    )

    status = models.CharField(
        max_length=16,
        choices=CardStatus.choices,
        default=CardStatus.DRAFT,
    )
    note = models.CharField(max_length=255, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_card_batches",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    printed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            UniqueConstraint(
                fields=["session", "term", "student_class", "exam_type", "template"],
                name="uniq_card_batch_scope",
            ),
        ]

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.title} [{self.session} • {self.term} • {self.student_class}]"

    # ---------- runtime helpers ----------

    @property
    def effective_kind(self) -> str:
        if self.kind in (CardKind.SINGLE, CardKind.COMBINED):
            return self.kind

        # AUTO → check if kuna scheme active
        from apps.result.models import CrossWindowScheme  # lazy import

        qs = CrossWindowScheme.objects.filter(
            target_exam_type=self.exam_type,
            is_active=True,
        )
        if qs.filter(student_class=self.student_class).exists() or qs.filter(
            student_class__isnull=True
        ).exists():
            return CardKind.COMBINED
        return CardKind.SINGLE

    @property
    def is_single(self) -> bool:
        return self.effective_kind == CardKind.SINGLE

    @property
    def is_combined(self) -> bool:
        return self.effective_kind == CardKind.COMBINED

    def resolve_window(self) -> Optional["ExamWindow"]:
        """
        Tuna-chagua ExamWindow inayofaa kwa SINGLE mode.
        Kipaumbele: PUBLISHED → OPEN → latest.
        """
        from apps.result.models import ExamWindow, WindowStatus  # lazy import

        if self.window_id:
            return self.window

        qs = ExamWindow.objects.filter(
            session=self.session,
            term=self.term,
            exam_type=self.exam_type,
        )
        win = qs.filter(status=WindowStatus.PUBLISHED).order_by("-open_from", "-id").first()
        if win:
            return win
        win = qs.filter(status=WindowStatus.OPEN).order_by("-open_from", "-id").first()
        if win:
            return win
        return qs.order_by("-open_from", "-id").first()

    def resolve_scheme(self) -> Optional["CrossWindowScheme"]:
        if self.effective_kind != CardKind.COMBINED:
            return None

        from apps.result.models import CrossWindowScheme  # lazy import

        if self.combined_scheme_id and self.combined_scheme.is_active:
            return self.combined_scheme
        qs = CrossWindowScheme.objects.filter(
            target_exam_type=self.exam_type,
            is_active=True,
        )
        obj = qs.filter(student_class=self.student_class).first()
        if obj:
            return obj
        return qs.filter(student_class__isnull=True).first()

    def students_qs(self) -> Iterable[Student]:
        """
        Wanafunzi watakaopata kadi katika batch hii.
        """
        if self.is_single:
            win = self.resolve_window()
            if win:
                from apps.result.models import students_for_window_and_class

                return students_for_window_and_class(win, self.student_class)

        return Student.objects.filter(
            current_status="active",
            current_class=self.student_class,
        ).order_by("firstname", "first_name", "surname", "last_name", "id")

    def aggregate_for(self, student: Student) -> Optional["ResultAggregate"]:
        if not self.is_single:
            return None
        win = self.resolve_window()
        if not win:
            return None

        from apps.result.models import ResultAggregate  # lazy import

        return ResultAggregate.objects.filter(window=win, student=student).first()

    def subject_aggregates_for(
        self, aggregate: "ResultAggregate"
    ) -> Iterable["ResultSubjectAggregate"]:
        if not aggregate:
            return []
        return aggregate.subjects.select_related("subject").all()

    def student_info_for(self, student: Student):
        """
        Rudi StudentInfos kwa this batch context; hutumika kwenye kadi.
        """
        from .models_studentinfo import StudentInfos  # local import

        return StudentInfos.objects.filter(
            student=student,
            session=self.session,
            term=self.term,
            exam=self.exam_type,
        ).first()


# ─────────────────────────────────────────────────────────────
# Individual cards
# ─────────────────────────────────────────────────────────────
class ResultCard(models.Model):
    """
    Kadi moja ya mwanafunzi kwa batch.
    """

    batch = models.ForeignKey(
        ResultCardBatch,
        on_delete=models.CASCADE,
        related_name="cards",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="result_cards",
    )

    # Single-exam aggregate snapshot (for SINGLE mode)
    aggregate = models.ForeignKey(
        "result.ResultAggregate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cards",
    )

    # Link ya behaviour/comments
    student_info = models.ForeignKey(
        "result.StudentInfos",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="result_cards",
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
    final_letter = models.CharField(max_length=1, blank=True)
    position_in_class = models.PositiveIntegerField(null=True, blank=True)

    card_number = models.CharField(max_length=32, blank=True)
    printed = models.BooleanField(default=False)
    printed_at = models.DateTimeField(null=True, blank=True)
    printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="printed_cards",
    )

    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["batch_id", "position_in_class", "student__firstname"]
        constraints = [
            UniqueConstraint(
                fields=["batch", "student"],
                name="uniq_card_per_batch_student",
            )
        ]

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"Card: {self.student} @ {self.batch}"

    @property
    def is_combined(self) -> bool:
        return self.batch.is_combined

    @property
    def is_single(self) -> bool:
        return self.batch.is_single

    def ensure_snapshot_from_aggregate(self) -> None:
        agg = self.aggregate
        if not agg:
            return
        self.overall_average = agg.overall_average
        self.total_points = agg.total_points
        self.final_letter = (agg.final_letter or "").upper()
        self.position_in_class = agg.position_in_class

    def mark_printed(self, user=None, commit: bool = True) -> None:
        self.printed = True
        self.printed_at = timezone.now()
        if user is not None and getattr(user, "is_authenticated", False):
            self.printed_by = user
        if commit:
            self.save(update_fields=["printed", "printed_at", "printed_by"])
