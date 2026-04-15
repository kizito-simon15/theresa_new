
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Iterable, List, Optional, Dict

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.forms import (
    BaseFormSet,
    CheckboxSelectMultiple,
    formset_factory,
    inlineformset_factory,
)

from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    StudentClass,
    Subject,
)
from apps.students.models import Student
from apps.staffs.models import Staff

from .models import (
    AssignmentRole,
    CrossWindowComponent,
    CrossWindowScheme,
    ExamWindow,
    ExamWindowScope,
    MarkComponentEntry,
    MarkEntry,
    TeachingAssignment,
    WeightingComponent,
    WeightingScheme,
    WindowStatus,
    EntryStatus,
)
from .utils import (
    get_current_context,
    user_is_academic_master,
    ta_qs_for_user,
    ta_qs_for_user_window,
    user_can_edit_marks,
    students_for_marks_grid,
     PRIMARY_MAX_SCORE,
)

User = get_user_model()


# ─────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────
def _user_for_staff(staff: Optional[Staff]) -> Optional[User]:
    if not staff:
        return None
    try:
        from accounts.models import (
            TeacherUser,
            AcademicUser,
            BursorUser,
            SecretaryUser,
            HeadTeacherUser,
        )
        for model in (
            TeacherUser,
            AcademicUser,
            HeadTeacherUser,
            BursorUser,
            SecretaryUser,
        ):
            u = model.objects.filter(staff=staff).first()
            if u:
                return u
    except Exception:
        pass
    return None


def _prefer_user(explicit_user: Optional[User], staff: Optional[Staff]) -> Optional[User]:
    return explicit_user or _user_for_staff(staff)


def _assigned_classes_for_user(user) -> Iterable[StudentClass]:
    class_ids = (
        ta_qs_for_user(user)
        .values_list("student_class_id", flat=True)
        .distinct()
    )
    return StudentClass.objects.filter(id__in=class_ids).distinct().order_by("name")


def _assigned_subjects_for_user_and_class(
    user,
    student_class: StudentClass,
    window: Optional[ExamWindow] = None,
) -> Iterable[Subject]:
    qs = ta_qs_for_user_window(user, window).filter(student_class=student_class)
    subj_ids = qs.values_list("subject_id", flat=True).distinct()
    return Subject.objects.filter(id__in=subj_ids).order_by("name")

def _clamp_score_to_primary(value: Decimal) -> Decimal:
    if value is None:
        return None
    if not isinstance(value, Decimal):
        value = Decimal(value)

    if value < Decimal("0"):
        value = Decimal("0")

    if value > PRIMARY_MAX_SCORE:
        value = PRIMARY_MAX_SCORE

    return value.quantize(Decimal("0.01"))

# ─────────────────────────────────────────────────────────────
# Exam Window + scoped coverage
# ─────────────────────────────────────────────────────────────
from decimal import Decimal
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.corecode.models import StudentClass, Subject
from .models import ExamWindow, WeightingScheme, WindowStatus
from .utils import user_is_academic_master, PRIMARY_MAX_SCORE


class ExamWindowForm(forms.ModelForm):
    open_from = forms.DateTimeField(
        required=False,
        input_formats=[
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
        ],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local", "class": "form-control"},
        ),
    )
    open_to = forms.DateTimeField(
        required=False,
        input_formats=[
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
        ],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local", "class": "form-control"},
        ),
    )

    class Meta:
        model = ExamWindow
        fields = [
            "name",
            "session",
            "term",
            "exam_type",
            "classes",
            "subjects",
            "weighting",
            "status",
            "open_from",
            "open_to",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. Midterm Window",
                }
            ),
            "session": forms.Select(attrs={"class": "form-select"}),
            "term": forms.Select(attrs={"class": "form-select"}),
            "exam_type": forms.Select(attrs={"class": "form-select"}),
            "classes": forms.CheckboxSelectMultiple(),
            "subjects": forms.CheckboxSelectMultiple(),
            "weighting": forms.Select(attrs={"class": "form-select"}),
            "status": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._actor = user

        self.fields["classes"].queryset = StudentClass.objects.order_by("name")
        self.fields["subjects"].queryset = Subject.objects.order_by("name")

        weighting_qs = WeightingScheme.objects.filter(is_active=True)
        exam_id = None

        data_like = self.data or self.initial

        if data_like.get("exam_type"):
            try:
                exam_id = int(data_like.get("exam_type"))
            except Exception:
                exam_id = None
        elif getattr(self.instance, "pk", None) and getattr(self.instance, "exam_type_id", None):
            exam_id = self.instance.exam_type_id

        if exam_id:
            weighting_qs = weighting_qs.filter(exam_type_id=exam_id)

        self.fields["weighting"].queryset = weighting_qs.order_by("student_class__name", "name")

        if not self.is_bound:
            for field_name in ("open_from", "open_to"):
                value = getattr(self.instance, field_name, None)
                if value:
                    try:
                        if timezone.is_aware(value):
                            value = timezone.localtime(value)
                    except Exception:
                        pass
                    self.initial[field_name] = value.strftime("%Y-%m-%dT%H:%M")

            self.initial.setdefault("status", WindowStatus.DRAFT)

        if not user_is_academic_master(user):
            self.fields["status"].disabled = True

    def clean(self):
        cleaned = super().clean()

        open_from = cleaned.get("open_from")
        open_to = cleaned.get("open_to")
        weighting = cleaned.get("weighting")
        exam_type = cleaned.get("exam_type")
        classes = list(cleaned.get("classes") or [])

        if open_from and open_to and open_from >= open_to:
            raise ValidationError("Open from must be earlier than Open to.")

        if weighting:
            total = sum((c.weight_pct or Decimal("0")) for c in weighting.components.all())
            if total != Decimal("100"):
                raise ValidationError(
                    f"Weighting scheme must sum to 100%. Current total: {total}%."
                )

            if exam_type and weighting.exam_type_id != exam_type.id:
                raise ValidationError(
                    "Selected weighting scheme belongs to a different exam type."
                )

            if weighting.student_class_id:
                class_ids = [c.id for c in classes]
                if class_ids and weighting.student_class_id not in class_ids:
                    raise ValidationError(
                        f"This weighting is scoped to {weighting.student_class}. "
                        f"Include that class in the window or choose a global weighting."
                    )

        return cleaned

class ExamWindowStatusForm(forms.Form):
    ACTIONS = [
        ("open", "Open data entry"),
        ("close", "Close data entry"),
        ("lock", "Lock (freeze edits)"),
        ("publish", "Publish results"),
    ]
    action = forms.ChoiceField(
        choices=ACTIONS,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    note = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 2, "placeholder": "Optional note"}
        ),
    )


class ExamWindowScopeForm(forms.ModelForm):
    class Meta:
        model = ExamWindowScope
        fields = ["student_class", "subject", "teacher"]
        widgets = {
            "student_class": forms.Select(attrs={"class": "form-select", "data-role": "scope-class"}),
            "subject": forms.Select(attrs={"class": "form-select", "data-role": "scope-subject"}),
            "teacher": forms.Select(attrs={"class": "form-select", "data-role": "scope-teacher"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student_class"].queryset = StudentClass.objects.order_by("name")
        self.fields["subject"].queryset = Subject.objects.order_by("name")
        self.fields["teacher"].queryset = Staff.objects.order_by("surname", "firstname")


class _BaseExamWindowScopeFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()

        for form in self.forms:
            if not getattr(form, "cleaned_data", None):
                continue
            if form.cleaned_data.get("DELETE"):
                continue

            sclass = form.cleaned_data.get("student_class")
            subject = form.cleaned_data.get("subject")

            if not sclass and not subject and not form.cleaned_data.get("id"):
                continue

            if not sclass or not subject:
                raise ValidationError("Each scoped row must have both a class and a subject.")

            key = (sclass.pk, subject.pk)
            if key in seen:
                raise ValidationError(
                    f"Class “{sclass}” with subject “{subject}” appears more than once."
                )
            seen.add(key)


ExamWindowScopeFormSet = inlineformset_factory(
    ExamWindow,
    ExamWindowScope,
    form=ExamWindowScopeForm,
    formset=_BaseExamWindowScopeFormSet,
    extra=1,
    can_delete=True,
)


# ─────────────────────────────────────────────────────────────
# WeightingScheme + Components
# ─────────────────────────────────────────────────────────────
class WeightingSchemeForm(forms.ModelForm):
    apply_classes = forms.ModelMultipleChoiceField(
        queryset=StudentClass.objects.all().order_by("name"),
        required=False,
        widget=CheckboxSelectMultiple(attrs={"class": "box-select grid-3"}),
        label="Classes (optional)",
        help_text=(
            "Select none to apply to ALL classes. Select one to save for that class. "
            "Select many to create one scheme per class (same components)."
        ),
    )

    class Meta:
        model = WeightingScheme
        fields = ["name", "exam_type", "student_class", "is_active", "apply_classes"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. CAT40/FINAL60"}),
            "exam_type": forms.Select(attrs={"class": "form-select"}),
            "student_class": forms.HiddenInput(),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and getattr(self.instance, "pk", None) and self.instance.student_class_id:
            self.fields["apply_classes"].initial = [self.instance.student_class_id]

    def selected_classes(self) -> List[StudentClass]:
        return list(self.cleaned_data.get("apply_classes") or [])

    @transaction.atomic
    def save_to_many(self, component_formset) -> List[WeightingScheme]:
        self.full_clean()
        component_formset.full_clean()

        classes = self.selected_classes()
        out: List[WeightingScheme] = []

        rows = []
        for f in component_formset.forms:
            if getattr(f, "cleaned_data", None) and not f.cleaned_data.get("DELETE"):
                rows.append(
                    {
                        "code": (f.cleaned_data.get("code") or "").strip(),
                        "label": (f.cleaned_data.get("label") or "").strip(),
                        "out_of": f.cleaned_data.get("out_of") or 0,
                        "weight_pct": f.cleaned_data.get("weight_pct") or 0,
                    }
                )

        if classes:
            name = self.cleaned_data["name"]
            exam_type = self.cleaned_data["exam_type"]
            is_active = bool(self.cleaned_data["is_active"])

            for sclass in classes:
                ws, _ = WeightingScheme.objects.update_or_create(
                    name=name,
                    exam_type=exam_type,
                    student_class=sclass,
                    defaults={"is_active": is_active},
                )
                ws.components.all().delete()
                WeightingComponent.objects.bulk_create(
                    [WeightingComponent(scheme=ws, **r) for r in rows]
                )
                out.append(ws)
            return out

        instance = super().save(commit=True)
        component_formset.instance = instance
        component_formset.save()
        return [instance]


class _BaseComponentFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        any_rows = False
        total = Decimal("0")

        for f in self.forms:
            if getattr(f, "cleaned_data", None) and not f.cleaned_data.get("DELETE", False):
                any_rows = True
                total += Decimal(f.cleaned_data.get("weight_pct") or 0)

        if any_rows and total != Decimal("100"):
            raise ValidationError(f"Components must add up to 100%. Current total: {total}%.")


WeightingComponentFormSet = inlineformset_factory(
    WeightingScheme,
    WeightingComponent,
    formset=_BaseComponentFormSet,
    fields=["code", "label", "out_of", "weight_pct"],
    extra=1,
    can_delete=True,
    widgets={
        "code": forms.TextInput(attrs={"class": "form-control", "placeholder": "CAT"}),
        "label": forms.TextInput(attrs={"class": "form-control", "placeholder": "Continuous Assessment"}),
        "out_of": forms.NumberInput(attrs={"class": "form-control", "step": "1", "min": "1"}),
        "weight_pct": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0", "max": "100"}),
    },
)


# ─────────────────────────────────────────────────────────────
# Cross-window scheme + components
# ─────────────────────────────────────────────────────────────
class CrossWindowSchemeForm(forms.ModelForm):
    class Meta:
        model = CrossWindowScheme
        fields = [
            "name",
            "target_exam_type",
            "student_class",
            "is_active",
            "require_all_components",
            "prefer_same_term",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Test 40% + Midterm 60%"}),
            "target_exam_type": forms.Select(attrs={"class": "form-select"}),
            "student_class": forms.Select(attrs={"class": "form-select"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "require_all_components": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "prefer_same_term": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()


class _BaseCrossComponentFS(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        any_rows = False
        total = Decimal("0")

        for f in self.forms:
            if getattr(f, "cleaned_data", None) and not f.cleaned_data.get("DELETE", False):
                any_rows = True
                total += Decimal(f.cleaned_data.get("weight_pct") or 0)

        if any_rows and total != Decimal("100"):
            raise ValidationError(f"Components must sum to 100%. Current: {total}%.")


CrossWindowComponentFormSet = inlineformset_factory(
    CrossWindowScheme,
    CrossWindowComponent,
    formset=_BaseCrossComponentFS,
    fields=["source_exam_type", "label", "weight_pct"],
    extra=1,
    can_delete=True,
    widgets={
        "source_exam_type": forms.Select(attrs={"class": "form-select"}),
        "label": forms.TextInput(attrs={"class": "form-control", "placeholder": "TEST / EXAM"}),
        "weight_pct": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0", "max": "100"}),
    },
)


# ─────────────────────────────────────────────────────────────
# Teaching Assignment – single
# ─────────────────────────────────────────────────────────────
class TeachingAssignmentMultiForm(forms.Form):
    staff = forms.ModelChoiceField(
        queryset=Staff.objects.all(),
        widget=forms.Select(attrs={"class": "form-select", "id": "id_staff"}),
    )
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=forms.Select(attrs={"class": "form-select", "id": "id_user"}),
    )
    student_class = forms.ModelChoiceField(
        queryset=StudentClass.objects.all(),
        widget=forms.Select(attrs={"class": "form-select", "id": "id_student_class"}),
    )

    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.all().order_by("name"),
        widget=CheckboxSelectMultiple(attrs={"class": "box-select grid-3"}),
        required=True,
    )
    role = forms.ChoiceField(
        choices=AssignmentRole.choices,
        initial=AssignmentRole.LEAD,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    session = forms.ModelChoiceField(
        queryset=AcademicSession.objects.all(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    term = forms.ModelChoiceField(
        queryset=AcademicTerm.objects.all(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    active = forms.BooleanField(
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    valid_from = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    valid_to = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    note = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional note"}),
    )

    def __init__(self, *args, **kwargs):
        use_select = bool(kwargs.pop("use_select_widget", False))
        super().__init__(*args, **kwargs)

        self.fields["student_class"].empty_label = "— Select class —"
        self.fields["staff"].empty_label = "— Select staff —"

        if use_select:
            self.fields["subjects"].widget = forms.SelectMultiple(
                attrs={"class": "form-select", "size": "12", "style": "min-width:260px"}
            )

        data_like = self.data or self.initial
        class_id = None
        try:
            class_id = int(data_like.get("student_class") or 0)
        except Exception:
            pass

        if class_id:
            sclass = StudentClass.objects.filter(pk=class_id).first()
            if sclass and hasattr(sclass, "subjects") and sclass.subjects.exists():
                self.fields["subjects"].queryset = sclass.subjects.order_by("name")

    def clean(self):
        cd = super().clean()
        vf, vt = cd.get("valid_from"), cd.get("valid_to")
        if vf and vt and vf > vt:
            raise ValidationError("“Valid to” must be on or after “Valid from”.")
        cd["user"] = _prefer_user(cd.get("user"), cd.get("staff"))
        return cd

    def save(self) -> int:
        cd = self.cleaned_data
        created = 0

        for subj in cd["subjects"]:
            _, was_created = TeachingAssignment.objects.update_or_create(
                staff=cd["staff"],
                student_class=cd["student_class"],
                subject=subj,
                session=cd.get("session"),
                term=cd.get("term"),
                role=cd.get("role") or AssignmentRole.LEAD,
                defaults={
                    "user": cd.get("user"),
                    "active": bool(cd.get("active")),
                    "valid_from": cd.get("valid_from"),
                    "valid_to": cd.get("valid_to"),
                    "note": (cd.get("note") or "")[:255],
                },
            )
            created += int(was_created)

        return created


# ─────────────────────────────────────────────────────────────
# Teaching Assignment – bulk
# ─────────────────────────────────────────────────────────────
class BulkTeachingAssignmentRowForm(forms.Form):
    staff = forms.ModelChoiceField(
        queryset=Staff.objects.all(),
        required=True,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    student_class = forms.ModelChoiceField(
        queryset=StudentClass.objects.all(),
        required=True,
        widget=forms.Select(attrs={"class": "form-select", "id": "id_row_student_class"}),
    )
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.all().order_by("name"),
        required=True,
        widget=CheckboxSelectMultiple(attrs={"class": "box-select grid-2"}),
    )
    role = forms.ChoiceField(
        choices=AssignmentRole.choices,
        initial=AssignmentRole.LEAD,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    session = forms.ModelChoiceField(
        queryset=AcademicSession.objects.all(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    term = forms.ModelChoiceField(
        queryset=AcademicTerm.objects.all(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    active = forms.BooleanField(
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    valid_from = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    valid_to = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    note = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional note"}),
    )

    def clean(self):
        cd = super().clean()
        vf, vt = cd.get("valid_from"), cd.get("valid_to")
        if vf and vt and vf > vt:
            raise ValidationError("“Valid to” must be on or after “Valid from”.")
        cd["user"] = _prefer_user(cd.get("user"), cd.get("staff"))
        return cd


BulkTeachingAssignmentFormSet = formset_factory(
    BulkTeachingAssignmentRowForm,
    extra=2,
    can_delete=True,
)


# ─────────────────────────────────────────────────────────────
# Mark-entry selection
# ─────────────────────────────────────────────────────────────
class MarkEntrySelectForm(forms.Form):
    window = forms.ModelChoiceField(
        queryset=ExamWindow.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Window",
    )
    student_class = forms.ModelChoiceField(
        queryset=StudentClass.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Class",
    )
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.none(),
        widget=CheckboxSelectMultiple(attrs={"class": "box-select grid-3"}),
        required=True,
        label="Subjects",
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

        current_session, current_term, current_exam = get_current_context()

        if current_session and current_term and current_exam:
            base_windows = ExamWindow.objects.filter(
                session=current_session,
                term=current_term,
                exam_type=current_exam,
                status=WindowStatus.OPEN,
            ).order_by("-open_from", "-id")
        else:
            base_windows = ExamWindow.objects.none()

        self.fields["window"].queryset = base_windows

        if base_windows.count() == 1 and not self.is_bound:
            self.fields["window"].initial = base_windows.first()

        data = self.data or self.initial
        sel_window: Optional[ExamWindow] = None
        if data.get("window"):
            try:
                sel_window = base_windows.select_related("session", "term", "exam_type").get(
                    pk=int(data.get("window"))
                )
            except Exception:
                sel_window = None
        elif base_windows.count() == 1:
            sel_window = base_windows.first()

        # Classes
        class_qs = StudentClass.objects.none()
        if sel_window:
            covered_ids = [c.id for c in sel_window.student_classes()]
            class_qs = StudentClass.objects.filter(id__in=covered_ids).order_by("name")
        elif user and not user_is_academic_master(user):
            class_qs = _assigned_classes_for_user(user)
        else:
            class_qs = StudentClass.objects.order_by("name")

        if user and not user_is_academic_master(user):
            assigned_ids = _assigned_classes_for_user(user).values_list("id", flat=True)
            class_qs = class_qs.filter(id__in=assigned_ids)

        self.fields["student_class"].queryset = class_qs.distinct().order_by("name")

        # Subjects
        subj_qs = Subject.objects.none()
        selected_class = None

        if data.get("student_class"):
            try:
                selected_class = self.fields["student_class"].queryset.get(
                    pk=int(data.get("student_class"))
                )
            except Exception:
                selected_class = None

        if sel_window and selected_class:
            try:
                subj_qs = sel_window.subjects_for_class(selected_class)
            except Exception:
                subj_qs = Subject.objects.none()

            if user and not user_is_academic_master(user):
                allowed = _assigned_subjects_for_user_and_class(user, selected_class, sel_window)
                subj_qs = subj_qs.filter(id__in=allowed.values_list("id", flat=True))
        elif selected_class and user and not user_is_academic_master(user):
            subj_qs = _assigned_subjects_for_user_and_class(user, selected_class, sel_window)
        elif selected_class:
            subj_qs = Subject.objects.order_by("name")

        self.fields["subjects"].queryset = subj_qs.order_by("name")

    def clean(self):
        cleaned = super().clean()
        window: ExamWindow = cleaned.get("window")
        sclass: StudentClass = cleaned.get("student_class")
        subjects = list(cleaned.get("subjects") or [])

        if not (window and sclass and subjects):
            return cleaned

        current_session, current_term, current_exam = get_current_context()
        if not (current_session and current_term and current_exam):
            raise ValidationError("Set current Session, Term and Exam first.")

        if (
            window.session_id != current_session.id
            or window.term_id != current_term.id
            or window.exam_type_id != current_exam.id
        ):
            raise ValidationError("Only the current active exam window can be used for marks entry.")

        if window.status != WindowStatus.OPEN:
            raise ValidationError("This exam window is not open for data entry.")

        user = getattr(self, "user", None)

        for s in subjects:
            if not window.covers_class_subject(sclass, s):
                raise ValidationError(
                    f"Subject “{s}” is not configured for class “{sclass}” in this exam window."
                )

        if user and not user_is_academic_master(user):
            missing = [
                s for s in subjects
                if not user_can_edit_marks(
                    user,
                    window=window,
                    student_class=sclass,
                    subject=s,
                )
            ]
            if missing:
                raise ValidationError(
                    "You are not assigned to: " + ", ".join(str(s) for s in missing)
                )

        return cleaned


# ─────────────────────────────────────────────────────────────
# Mark-entry quick grid
# ─────────────────────────────────────────────────────────────
class MarkEntryRowForm(forms.Form):
    entry_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    student_id = forms.IntegerField(widget=forms.HiddenInput)

    student_label = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "readonly": True}),
    )

    absent = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    excused = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    # IMPORTANT:
    # Hatuweki max_value/min_value hapa, kwa sababu validation ya score
    # inategemea absent/excused logic. Tukiziacha hapa, Django itatoa
    # field error mapema kabla clean() haijaamua kama raw_total inatakiwa au la.
    raw_total = forms.DecimalField(
        required=False,
        decimal_places=2,
        max_digits=6,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "step": "0.01",
                "min": "0",
                "max": "100",
                "placeholder": "0–100",
            }
        ),
    )

    comment = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Optional comment"}
        ),
    )

    def clean(self):
        cleaned = super().clean()

        absent = bool(cleaned.get("absent"))
        excused = bool(cleaned.get("excused"))
        raw = cleaned.get("raw_total")

        if absent and excused:
            raise ValidationError("A student cannot be both Absent and Excused.")

        # Kama ni absent/excused, score haitakiwi
        if absent or excused:
            cleaned["raw_total"] = None
            return cleaned

        # Kama si absent wala excused, score lazima iwepo
        if raw in (None, ""):
            self.add_error("raw_total", "Provide a score between 0 and 100.")
            return cleaned

        try:
            raw_dec = Decimal(raw)
        except (InvalidOperation, TypeError, ValueError):
            self.add_error("raw_total", "Invalid score value.")
            return cleaned

        if raw_dec < Decimal("0") or raw_dec > PRIMARY_MAX_SCORE:
            self.add_error(
                "raw_total",
                f"Score must be between 0 and {PRIMARY_MAX_SCORE}."
            )
            return cleaned

        cleaned["raw_total"] = _clamp_score_to_primary(raw_dec)
        return cleaned
    
    
    

class _BaseMarkEntryFormSet(BaseFormSet):
    @staticmethod
    def _ensure_user(obj: object) -> Optional[User]:
        if isinstance(obj, Staff):
            return _user_for_staff(obj)
        return obj if isinstance(obj, User) else None

    def save(self, *, window: ExamWindow, subject: Subject, user) -> Dict[str, int]:
        if not window or not subject:
            raise ValidationError("Missing window or subject.")
        if window.status != WindowStatus.OPEN:
            raise ValidationError("The exam window is not open.")

        teacher_user = self._ensure_user(user)
        stats = {"created": 0, "updated": 0}

        with transaction.atomic():
            for form in self.forms:
                if not form.cleaned_data:
                    continue

                cd = form.cleaned_data
                student_id = cd["student_id"]
                absent = bool(cd.get("absent"))
                excused = bool(cd.get("excused"))
                raw = cd.get("raw_total")
                comment = (cd.get("comment") or "")[:255]

                student = Student.objects.get(pk=student_id)

                entry, created = MarkEntry.objects.get_or_create(
                    window=window,
                    student=student,
                    subject=subject,
                    defaults={
                        "teacher": teacher_user,
                        "absent": absent,
                        "excused": excused,
                        "raw_total": (None if (absent or excused) else raw),
                        "comment": comment,
                        "status": EntryStatus.DRAFT,
                    },
                )

                if created:
                    stats["created"] += 1
                    continue

                changed = False

                if teacher_user and not entry.teacher_id:
                    entry.teacher = teacher_user
                    changed = True
                if entry.absent != absent:
                    entry.absent = absent
                    changed = True
                if entry.excused != excused:
                    entry.excused = excused
                    changed = True

                new_raw = None if (absent or excused) else raw
                if entry.raw_total != new_raw:
                    entry.raw_total = new_raw
                    changed = True

                if (entry.comment or "") != comment:
                    entry.comment = comment
                    changed = True

                if not entry.status:
                    entry.status = EntryStatus.DRAFT
                    changed = True

                if changed:
                    entry.save()
                    stats["updated"] += 1

        return stats


MarkEntryFormSet = formset_factory(
    MarkEntryRowForm,
    formset=_BaseMarkEntryFormSet,
    extra=0,
    can_delete=False,
)


def build_mark_entry_initial(
    *,
    window: ExamWindow,
    student_class: StudentClass,
    subject: Subject,
) -> List[dict]:
    try:
        students = list(students_for_marks_grid(window, student_class, subject))
    except Exception:
        students = list(
            Student.objects.filter(current_class=student_class)
            .order_by("firstname", "surname", "id")
        )

    existing = {
        me.student_id: me
        for me in MarkEntry.objects.filter(
            window=window,
            subject=subject,
            student__in=students,
        )
    }

    def _student_label(s: Student) -> str:
        try:
            name = (s.get_full_name() or "").strip()
            if name:
                return name
        except Exception:
            pass

        parts = []
        for f in ("firstname", "middle_name", "surname"):
            if hasattr(s, f):
                val = getattr(s, f) or ""
                if val:
                    parts.append(str(val).strip())
        name = " ".join(p for p in parts if p).strip()
        return name or f"ID {s.id}"

    rows: List[dict] = []
    for s in students:
        me = existing.get(s.id)
        rows.append(
            {
                "entry_id": me.id if me else None,
                "student_id": s.id,
                "student_label": _student_label(s),
                "absent": me.absent if me else False,
                "excused": me.excused if me else False,
                "raw_total": me.raw_total if (me and me.raw_total is not None) else None,
                "comment": me.comment if me else "",
            }
        )
    return rows


# ─────────────────────────────────────────────────────────────
# Optional: Component entry
# ─────────────────────────────────────────────────────────────
class ComponentEntryForm(forms.ModelForm):
    class Meta:
        model = MarkComponentEntry
        fields = ["component_code", "raw", "out_of"]
        widgets = {
            "component_code": forms.TextInput(attrs={"class": "form-control", "readonly": True}),
            "raw": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0"}),
            "out_of": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "1"}),
        }

    def clean(self):
        cleaned = super().clean()
        raw = cleaned.get("raw")
        outof = cleaned.get("out_of")
        if raw is not None and outof is not None and Decimal(raw) > Decimal(outof):
            raise ValidationError("Raw score cannot exceed the 'out of' value.")
        return cleaned


ComponentEntryFormSet = inlineformset_factory(
    MarkEntry,
    MarkComponentEntry,
    form=ComponentEntryForm,
    extra=0,
    can_delete=False,
)