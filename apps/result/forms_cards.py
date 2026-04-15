# apps/result/forms_cards.py
"""
Forms for Result Cards + StudentInfos workflow.

Inashughulika na:
  • ResultCardTemplateForm        – muonekano na toggles za kadi
  • ResultCardSignatoryForm(Set)  – watu wanaosaini kadi (Head, Class Teacher, n.k.)
  • ResultCardBatchForm           – kuunda batch ya kadi (Session + Term + Class + Exam)
  • ResultCardGenerateForm        – options wakati wa kuzalisha kadi za wanafunzi
  • StudentInfoForm(+FormSet)     – tabia, maoni, academic notes za mwanafunzi
  • SchoolTermDatesForm           – tarehe za kufunga na kufungua term
"""

from __future__ import annotations

from typing import Optional

from django import forms
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory, modelformset_factory

from apps.students.models import Student
from apps.result.models import ExamWindow, CrossWindowScheme, WindowStatus

from .models_cards import (
    ResultCardTemplate,
    ResultCardSignatory,
    ResultCardBatch,
    ResultCard,
    CardKind,
)
from .models_studentinfo import StudentInfos
from .models_calendar import SchoolTermDates


# Shared CSS helper classes (you already styled them in card_base.html / result.css)
IOS_INPUT_CLASS = "form-control ios-input"
IOS_SELECT_CLASS = "form-select ios-select"
IOS_SWITCH_CLASS = "form-check-input ios-switch"


# ─────────────────────────────────────────────────────────────
# Template + signatories
# ─────────────────────────────────────────────────────────────
class ResultCardTemplateForm(forms.ModelForm):
    """
    Template ya result cards (layout + flags za nini kionekane).
    """

    class Meta:
        model = ResultCardTemplate
        fields = [
            "name",
            "description",
            "default_kind",
            "paper_size",
            "orientation",
            "show_logo",
            "show_school_title",
            "show_class_teacher",
            "show_head_teacher",
            "show_behaviour",
            "show_comments",
            "show_term_dates",
            "show_subject_totals",
            "show_subject_points",
            "show_raw_marks",
            "is_active",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "placeholder": "mf. Primary A4 portrait template",
                    "class": IOS_INPUT_CLASS,
                }
            ),
            "description": forms.TextInput(
                attrs={
                    "placeholder": "Maelezo mafupi ya template (optional)",
                    "class": IOS_INPUT_CLASS,
                }
            ),
            "default_kind": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "paper_size": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "orientation": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "show_logo": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_school_title": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_class_teacher": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_head_teacher": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_behaviour": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_comments": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_term_dates": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_subject_totals": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_subject_points": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "show_raw_marks": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
            "is_active": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
        }

    def clean_is_active(self):
        """
        Usiruhusu kuzima template ya mwisho pekee iliyo active.
        """
        is_active = self.cleaned_data.get("is_active", True)
        if is_active:
            return is_active

        if not self.instance.pk:
            # Template mpya – haina effect kwa zilizopo
            return is_active

        qs = ResultCardTemplate.objects.exclude(pk=self.instance.pk).filter(is_active=True)
        if not qs.exists():
            raise ValidationError("Angalau template moja ya result card lazima ibaki active.")
        return is_active


class ResultCardSignatoryForm(forms.ModelForm):
    """
    Weka watu / vyeo vitakavyoonekana kama saini kwenye card.
    """

    class Meta:
        model = ResultCardSignatory
        fields = ["title", "staff", "display_name", "order", "active"]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": "mf. Head Teacher, Class Teacher",
                    "class": IOS_INPUT_CLASS,
                }
            ),
            "staff": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "display_name": forms.TextInput(
                attrs={
                    "placeholder": "Override name (optional)",
                    "class": IOS_INPUT_CLASS,
                }
            ),
            "order": forms.NumberInput(
                attrs={
                    "class": IOS_INPUT_CLASS,
                    "min": "0",
                    "step": "1",
                }
            ),
            "active": forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
        }

    def clean(self):
        cleaned = super().clean()
        active = cleaned.get("active", True)

        if not active:
            # Kama ume-disable signatory hii, usiwe mkali sana
            return cleaned

        staff = cleaned.get("staff")
        display_name = (cleaned.get("display_name") or "").strip()

        if not staff and not display_name:
            raise ValidationError(
                "Chagua staff au andika display name kwa huyu signatory."
            )

        cleaned["display_name"] = display_name
        return cleaned


# ⬇⬇⬇ THIS is what views_cards imports
ResultCardSignatoryFormSet = inlineformset_factory(
    parent_model=ResultCardTemplate,
    model=ResultCardSignatory,
    form=ResultCardSignatoryForm,
    extra=1,
    can_delete=True,
)


# ─────────────────────────────────────────────────────────────
# Batch form – context tu; mode inaamuliwa na system
# ─────────────────────────────────────────────────────────────
class ResultCardBatchForm(forms.ModelForm):
    """
    Batch = kikundi cha cards kwa Session/Term/Class/ExamType + Template.

    User ana–chagua context tu. Logic ya SINGLE vs COMBINED (AUTO)
    inafanyika kwenye .save().
    """

    class Meta:
        model = ResultCardBatch
        fields = [
            "template",
            "title",
            "session",
            "term",
            "student_class",
            "exam_type",
            "note",
        ]
        widgets = {
            "template": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "title": forms.TextInput(
                attrs={
                    "placeholder": "mf. 2025 Term I Monthly Test – Grade 4",
                    "class": IOS_INPUT_CLASS,
                }
            ),
            "session": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "term": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "student_class": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "exam_type": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
            "note": forms.TextInput(
                attrs={
                    "placeholder": "Optional note (visible to staff only)",
                    "class": IOS_INPUT_CLASS,
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)

    # ----- uniqueness check -----
    def _validate_uniqueness(self, cleaned):
        session = cleaned.get("session")
        term = cleaned.get("term")
        sclass = cleaned.get("student_class")
        exam_type = cleaned.get("exam_type")
        template = cleaned.get("template")

        if not all([session, term, sclass, exam_type, template]):
            return

        qs = ResultCardBatch.objects.filter(
            session=session,
            term=term,
            student_class=sclass,
            exam_type=exam_type,
            template=template,
        )
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(
                "Batch kwa Session / Term / Class / Exam / Template hii tayari ipo."
            )

    def clean(self):
        cleaned = super().clean()
        self._validate_uniqueness(cleaned)
        return cleaned

    def save(self, commit=True):
        """
        Tunapo-save tunachagua AUTOMATIC mode:

          - Default kind inatoka kwenye template (default_kind).
          - Kama kind == AUTO:
              * kama kuna CrossWindowScheme active → COMBINED
              * la sivyo → SINGLE
          - Kama SINGLE na window haijawekwa → tunachagua window inayofaa.
        """
        instance: ResultCardBatch = super().save(commit=False)

        # Default kind kutoka template (AUTO / SINGLE / COMBINED)
        instance.kind = instance.template.default_kind or CardKind.AUTO

        # AUTO resolution → angalia kama kuna CrossWindowScheme active
        if instance.kind == CardKind.AUTO:
            scheme_qs = CrossWindowScheme.objects.filter(
                target_exam_type=instance.exam_type,
                is_active=True,
            )
            scheme = scheme_qs.filter(student_class=instance.student_class).first()
            if not scheme:
                scheme = scheme_qs.filter(student_class__isnull=True).first()

            if scheme:
                instance.kind = CardKind.COMBINED
                instance.combined_scheme = scheme
            else:
                instance.kind = CardKind.SINGLE
                instance.combined_scheme = None

        # Kama SINGLE na bado hatuja–set window → chagua best window
        if instance.kind == CardKind.SINGLE and not instance.window_id:
            qs = ExamWindow.objects.filter(
                session=instance.session,
                term=instance.term,
                exam_type=instance.exam_type,
            )
            win = (
                qs.filter(status=WindowStatus.PUBLISHED)
                .order_by("-open_from", "-id")
                .first()
            )
            if not win:
                win = (
                    qs.filter(status=WindowStatus.OPEN)
                    .order_by("-open_from", "-id")
                    .first()
                )
            if not win:
                win = qs.order_by("-open_from", "-id").first()
            instance.window = win

        if commit:
            instance.save()
        return instance


# ─────────────────────────────────────────────────────────────
# Card generation options
# ─────────────────────────────────────────────────────────────
# apps/result/forms_cards.py

class ResultCardGenerateForm(forms.Form):
    """
    Options unapogenerate cards kwa batch fulani.
    """

    include_existing = forms.BooleanField(
        required=False,
        initial=False,
        label="Include students with existing cards",
        widget=forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
    )
    include_printed = forms.BooleanField(
        required=False,
        initial=False,
        label="Include already printed cards",
        widget=forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
    )
    overwrite_snapshots = forms.BooleanField(
        required=False,
        initial=True,
        label="Overwrite stored averages/positions",
        widget=forms.CheckboxInput(attrs={"class": IOS_SWITCH_CLASS}),
    )
    only_for_students = forms.ModelMultipleChoiceField(
        label="Limit to specific students (optional)",
        required=False,
        queryset=Student.objects.none(),
        widget=forms.SelectMultiple(
            attrs={
                "size": 12,
                "class": f"{IOS_SELECT_CLASS}",
                "data-enhance": "select2",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        self.batch: Optional[ResultCardBatch] = kwargs.pop("batch", None)
        super().__init__(*args, **kwargs)

        # Default counts
        self.total_students: int = 0
        self.generated_students: int = 0
        self.remaining_students: int = 0

        if self.batch:
            # All students in scope for this batch
            all_students = self.batch.students_qs()
            self.total_students = all_students.count()

            # Students who already have a card in this batch
            existing_cards_qs = ResultCard.objects.filter(batch=self.batch)
            self.generated_students = existing_cards_qs.count()
            existing_ids = existing_cards_qs.values_list("student_id", flat=True)

            # Remaining = no card yet → show only these in the selector
            remaining_qs = all_students.exclude(id__in=existing_ids)
            self.remaining_students = remaining_qs.count()

            # IMPORTANT: only offer *remaining* students in the multi-select.
            # Already-generated ones “disappear” from the list.
            self.fields["only_for_students"].queryset = remaining_qs

    def get_target_students(self):
        """
        If no particular students are selected, run for *all* students in the batch.
        Otherwise, restrict to the selected subset.

        Note: the selector itself only lists students who don't have a card yet,
        but leaving it empty still allows you to regenerate for everyone
        (including existing cards) using the switches.
        """
        if not self.batch:
            return Student.objects.none()

        base = self.batch.students_qs()
        sel = self.cleaned_data.get("only_for_students")

        if not sel or not sel.exists():
            # No explicit subset → work on the full class
            return base

        return base.filter(pk__in=sel.values_list("pk", flat=True))

    def should_include_existing(self) -> bool:
        return bool(self.cleaned_data.get("include_existing"))

    def should_include_printed(self) -> bool:
        return bool(self.cleaned_data.get("include_printed"))

    def should_overwrite_snapshots(self) -> bool:
        return bool(self.cleaned_data.get("overwrite_snapshots"))


# ─────────────────────────────────────────────────────────────
# StudentInfos (behaviour & comments) + Term dates
# ─────────────────────────────────────────────────────────────
# apps/result/forms_cards.py

class StudentInfoForm(forms.ModelForm):
    """
    Form ya info za mwanafunzi mmoja (behaviour, work, comments).
    Hatuonyeshi student / session / term / exam hapa – zinakuja kutoka Batch / context.
    """

    class Meta:
        model = StudentInfos
        fields = [
            "discipline",
            "sports",
            "care_of_property",
            "collaborations",
            "teacher_comments",
            "head_comments",
            "academic_answers",
            "status",  # status ya fomu (draft / submitted / approved)
        ]
        widgets = {
            "discipline": forms.Select(
                attrs={"class": f"{IOS_SELECT_CLASS} text-center"},
            ),
            "sports": forms.Select(
                attrs={"class": f"{IOS_SELECT_CLASS} text-center"},
            ),
            "care_of_property": forms.Select(
                attrs={"class": f"{IOS_SELECT_CLASS} text-center"},
            ),
            "collaborations": forms.Select(
                attrs={"class": f"{IOS_SELECT_CLASS} text-center"},
            ),
            "teacher_comments": forms.Textarea(
                attrs={
                    "rows": 2,
                    "class": IOS_INPUT_CLASS,
                    "placeholder": "Maoni ya mwalimu wa darasa…",
                }
            ),
            "head_comments": forms.Textarea(
                attrs={
                    "rows": 2,
                    "class": IOS_INPUT_CLASS,
                    "placeholder": "Maoni ya mkuu wa shule…",
                }
            ),
            "academic_answers": forms.Textarea(
                attrs={
                    "rows": 2,
                    "class": IOS_INPUT_CLASS,
                    "placeholder": "Maelezo ya kitaaluma (hiari)…",
                }
            ),
            "status": forms.Select(
                attrs={"class": f"{IOS_SELECT_CLASS} text-center"},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["discipline"].label = "Nidhamu"
        self.fields["sports"].label = "Michezo"
        self.fields["care_of_property"].label = "Utunzaji wa mali"
        self.fields["collaborations"].label = "Ushirikiano"
        self.fields["teacher_comments"].label = "Maoni ya mwalimu wa darasa"
        self.fields["head_comments"].label = "Maoni ya mkuu wa shule"
        self.fields["academic_answers"].label = "Maelezo ya kitaaluma"
        self.fields["status"].label = "Hali ya fomu"


# ⬇⬇⬇ used by ResultCardBatchInfoStatusView
StudentInfoFormSet = modelformset_factory(
    StudentInfos,
    form=StudentInfoForm,
    extra=0,
    can_delete=False,
)



class SchoolTermDatesForm(forms.ModelForm):
    """
    Form ya tarehe za kufunga / kufungua term (mojawapo tu kwa Session+Term).
    """

    class Meta:
        model = SchoolTermDates
        fields = ["closing_date", "reopening_date", "next_term_begins", "note"]
        widgets = {
            "closing_date": forms.DateInput(
                attrs={
                    "type": "date",
                    "class": f"{IOS_INPUT_CLASS} js-date",
                }
            ),
            "reopening_date": forms.DateInput(
                attrs={
                    "type": "date",
                    "class": f"{IOS_INPUT_CLASS} js-date",
                }
            ),
            "next_term_begins": forms.DateInput(
                attrs={
                    "type": "date",
                    "class": f"{IOS_INPUT_CLASS} js-date",
                }
            ),
            "note": forms.Textarea(
                attrs={
                    "rows": 2,
                    "class": IOS_INPUT_CLASS,
                    "placeholder": "Mf. ‘Vacation ya wiki mbili, wanafunzi warudi kabla ya saa 2:00 asubuhi’",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["closing_date"].label = "Closing date"
        self.fields["reopening_date"].label = "Re-opening date"
        self.fields["next_term_begins"].label = "Next term begins"
        self.fields["note"].label = "Note (optional)"
