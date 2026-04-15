# apps/teachers/forms.py
from __future__ import annotations
from typing import List as _List, Dict as _Dict

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.forms import formset_factory

from apps.corecode.models import StudentClass, Subject
from apps.result.models import (
    ExamWindow, WindowStatus, TeachingAssignment, MarkEntry, EntryStatus
)
from apps.result.utils import user_is_academic_master
from apps.students.models import Student
from .models import StudentClosingReport

# Reuse row form + initial builder from result app
from apps.result.forms import MarkEntryRowForm, build_mark_entry_initial as build_initial

# Shared selectors/utilities
from .selectors import (
    resolve_staff_for, rejected_entries_qs, teacher_or_staff_filter_for_markentry,
)

# ─────────────────────────────────────────────────────────────
# Teacher Select Form (Window → Class → Subjects)
# ─────────────────────────────────────────────────────────────

class TeacherMarkEntrySelectForm(forms.Form):
    window = forms.ModelChoiceField(
        queryset=ExamWindow.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )
    student_class = forms.ModelChoiceField(
        queryset=StudentClass.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.none(),
        required=True,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "box-select grid-3"}),
    )
    # Preserve mode from the UI ('' or 'rejected')
    only = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *, user, data=None, **kwargs):
        """
        Dynamic queryset narrowing based on user assignments and selected window/class.
        Keeps behavior identical, just centralizes logic and improves safety.
        """
        super().__init__(data=data, **kwargs)
        self.user = user

        # Assignments (active if available)
        qs = TeachingAssignment.objects
        if hasattr(qs, "active"):
            qs = qs.active()

        flt = Q()
        staff = resolve_staff_for(user)
        if staff is not None:
            flt |= Q(staff=staff)
        try:
            field = TeachingAssignment._meta.get_field("user")
            if getattr(field.remote_field, "model", None) == user.__class__:
                flt |= Q(user=user)
        except Exception:
            pass

        if not flt.children:
            assign_qs = TeachingAssignment.objects.none()
        else:
            assign_qs = qs.filter(flt)

        my_class_ids = list(assign_qs.values_list("student_class_id", flat=True).distinct())

        wins = (ExamWindow.objects
                .filter(status=WindowStatus.OPEN)
                .filter(Q(classes__in=my_class_ids) | Q(classes__isnull=True))
                .distinct()
                .order_by("-open_from", "-created_at"))
        if user_is_academic_master(user):
            wins = ExamWindow.objects.filter(status=WindowStatus.OPEN).order_by("-open_from", "-created_at")
        self.fields["window"].queryset = wins

        sel_win = None
        if data and data.get("window"):
            try:
                sel_win = wins.get(pk=data.get("window"))
            except ExamWindow.DoesNotExist:
                sel_win = None

        cls_qs = StudentClass.objects.filter(id__in=my_class_ids)
        if sel_win and sel_win.classes.exists():
            cls_qs = cls_qs.filter(id__in=sel_win.classes.values_list("id", flat=True))
        self.fields["student_class"].queryset = cls_qs.order_by("name")

        sel_cls = None
        if data and data.get("student_class"):
            try:
                sel_cls = cls_qs.get(pk=data.get("student_class"))
            except StudentClass.DoesNotExist:
                sel_cls = None

        subj_qs = Subject.objects.none()
        if sel_cls is not None:
            subj_ids = assign_qs.filter(student_class=sel_cls).values_list("subject_id", flat=True)
            subj_qs = Subject.objects.filter(id__in=subj_ids)
            if sel_win and sel_win.subjects.exists():
                subj_qs = subj_qs.filter(id__in=sel_win.subjects.values_list("id", flat=True))
        self.fields["subjects"].queryset = subj_qs.order_by("name")

    def clean(self):
        cd = super().clean()
        win = cd.get("window")
        scls = cd.get("student_class")
        subs = list(cd.get("subjects") or [])
        if not (win and scls and subs):
            return cd

        if win.status != WindowStatus.OPEN and not user_is_academic_master(self.user):
            raise ValidationError("This exam window is not open for entry.")
        if not win.covers_class(scls):
            raise ValidationError("Selected class is not covered by this window.")
        miss = [s for s in subs if not win.covers_subject(s)]
        if miss:
            raise ValidationError("Not covered by this window: " + ", ".join(str(s) for s in miss))

        if not user_is_academic_master(self.user):
            # Verify assignment per subject
            qs = TeachingAssignment.objects
            if hasattr(qs, "active"):
                qs = qs.active()
            staff = resolve_staff_for(self.user)
            for s in subs:
                ok = Q(student_class=scls, subject=s)
                if staff: ok &= Q(staff=staff)
                try:
                    field = TeachingAssignment._meta.get_field("user")
                    if getattr(field.remote_field, "model", None) == self.user.__class__:
                        ok |= Q(student_class=scls, subject=s, user=self.user)
                except Exception:
                    pass
                test = qs.filter(ok)
                if hasattr(test, "for_window"):
                    test = test.for_window(win)
                if not test.exists():
                    raise ValidationError(f"You are not assigned to {s} in {scls}.")
        return cd

# ─────────────────────────────────────────────────────────────
# Teacher bulk formset (grid) – save respects Staff/User FK
# ─────────────────────────────────────────────────────────────

class _TeacherBaseFormSet(forms.BaseFormSet):
    def save(self, *, window: ExamWindow, subject: Subject, user):
        if not window or not subject:
            raise ValidationError("Missing window or subject.")
        if window.status != WindowStatus.OPEN and not user_is_academic_master(user):
            raise ValidationError("The exam window is not open.")

        # detect teacher FK type (auth.User vs Staff)
        teacher_value = None
        teacher_field = None
        try:
            teacher_field = MarkEntry._meta.get_field("teacher")
        except Exception:
            teacher_field = None

        if teacher_field is not None:
            remote = getattr(teacher_field.remote_field, "model", None)
            if remote and getattr(remote, "__name__", "").lower() == "staff":
                teacher_value = resolve_staff_for(user)
            else:
                teacher_value = user  # assume auth.User FK

        with transaction.atomic():
            for form in self.forms:
                if not form.cleaned_data:
                    continue
                cd = form.cleaned_data
                student = Student.objects.get(pk=cd["student_id"])

                defaults = {}
                if teacher_field is not None and teacher_value is not None:
                    defaults["teacher"] = teacher_value

                entry, _ = MarkEntry.objects.get_or_create(
                    window=window, student=student, subject=subject,
                    defaults=defaults
                )
                if teacher_field is not None and not getattr(entry, "teacher_id", None) and teacher_value is not None:
                    setattr(entry, "teacher", teacher_value)

                entry.absent = cd.get("absent") or False
                entry.excused = cd.get("excused") or False
                entry.comment = cd.get("comment", "")
                entry.raw_total = None if (entry.absent or entry.excused) else (
                    cd.get("raw_total") if cd.get("raw_total") is not None else entry.raw_total
                )
                entry.status = entry.status or EntryStatus.DRAFT
                entry.save()

TeacherMarkEntryFormSet = formset_factory(
    MarkEntryRowForm,
    formset=_TeacherBaseFormSet,
    extra=0,
    can_delete=False,
)

# Re-export the builder so views can keep using the same name
build_mark_entry_initial = build_initial

# ─────────────────────────────────────────────────────────────
# REJECTED corrections: picker + grid-only-rejected + safe save
# ─────────────────────────────────────────────────────────────

class TeacherRejectedSelectForm(forms.Form):
    """
    Step 1: pick a (window → class → subject) where this teacher has REJECTED entries.
    Each dropdown only shows valid choices derived from current data.
    """
    window = forms.ModelChoiceField(
        queryset=ExamWindow.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )
    student_class = forms.ModelChoiceField(
        queryset=StudentClass.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )
    subject = forms.ModelChoiceField(
        queryset=Subject.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )

    def __init__(self, *, user, data=None, **kwargs):
        super().__init__(data=data, **kwargs)
        self.user = user

        rej_qs = rejected_entries_qs(user).select_related(
            "window", "student__current_class", "subject"
        )

        # Windows with rejected items for me
        win_ids = rej_qs.values_list("window_id", flat=True).distinct()
        self.fields["window"].queryset = ExamWindow.objects.filter(id__in=win_ids).order_by(
            "-open_from", "-created_at"
        )

        sel_win = None
        if data and data.get("window"):
            try:
                sel_win = ExamWindow.objects.get(pk=data["window"])
            except ExamWindow.DoesNotExist:
                sel_win = None

        # Classes within the chosen window having rejected items
        cls_ids = (
            rej_qs.filter(window=sel_win)
            .values_list("student__current_class_id", flat=True)
            .distinct()
            if sel_win else []
        )
        self.fields["student_class"].queryset = StudentClass.objects.filter(id__in=cls_ids).order_by("name")

        sel_cls = None
        if data and data.get("student_class"):
            try:
                sel_cls = StudentClass.objects.get(pk=data["student_class"])
            except StudentClass.DoesNotExist:
                sel_cls = None

        # Subjects within (window,class) having rejected items
        subj_ids = (
            rej_qs.filter(window=sel_win, student__current_class=sel_cls)
            .values_list("subject_id", flat=True)
            .distinct()
            if (sel_win and sel_cls) else []
        )
        self.fields["subject"].queryset = Subject.objects.filter(id__in=subj_ids).order_by("name")

    def clean(self):
        cd = super().clean()
        win = cd.get("window")
        cls = cd.get("student_class")
        sub = cd.get("subject")
        if not (win and cls and sub):
            return cd

        exists = rejected_entries_qs(self.user).filter(
            window=win, student__current_class=cls, subject=sub
        ).exists()
        if not exists:
            raise ValidationError("No rejected entries for the selected combination.")
        return cd


def build_rejected_initial(*, user, window: ExamWindow, student_class: StudentClass, subject: Subject) -> _List[dict]:
    """
    Build initial rows for only the REJECTED students in the selected triplet.
    """
    qs = (
        rejected_entries_qs(user)
        .filter(window=window, subject=subject, student__current_class=student_class)
        .select_related("student")
        .order_by("student__firstname", "student__surname")
    )

    rows: _List[dict] = []
    for me in qs:
        s = me.student
        rows.append({
            "entry_id": me.id,
            "student_id": s.id,
            "student_label": f"{getattr(s,'firstname','')} {getattr(s,'middle_name','') or ''} {getattr(s,'surname','')}".replace("  ", " ").strip(),
            "absent": bool(me.absent),
            "excused": bool(me.excused),
            "raw_total": (None if (me.absent or me.excused) else me.raw_total),
            "comment": me.comment or "",
        })
    return rows


class _TeacherRejectedFormSet(_TeacherBaseFormSet):
    """
    Save for rejected corrections:
    - Updates only currently REJECTED entries owned by this teacher.
    - Resets status to DRAFT (or provided 'reset_to') so that views may re-submit.
    - Allows save regardless of window open/closed (correction loop).
    """
    def save(self, *, window: ExamWindow, subject: Subject, user, reset_to: str = EntryStatus.DRAFT):
        if not window or not subject:
            raise ValidationError("Missing window or subject.")

        eligible = (
            rejected_entries_qs(user)
            .filter(window=window, subject=subject)
            .select_related("student")
        )
        by_student: _Dict[int, MarkEntry] = {e.student_id: e for e in eligible}

        with transaction.atomic():
            for form in self.forms:
                if not form.cleaned_data:
                    continue
                cd = form.cleaned_data
                sid = int(cd["student_id"])
                me = by_student.get(sid)
                if not me:
                    # silently skip rows that aren't REJECTED/eligible
                    continue

                absent = cd.get("absent") or False
                excused = cd.get("excused") or False
                raw = cd.get("raw_total")
                comment = cd.get("comment", "")

                # keep teacher attribution consistent
                try:
                    t_field = MarkEntry._meta.get_field("teacher")
                    remote = getattr(t_field.remote_field, "model", None)
                    if remote == get_user_model():
                        me.teacher = user
                    elif getattr(remote, "__name__", "") == "Staff":
                        me.teacher = resolve_staff_for(user)
                except Exception:
                    pass

                me.absent = absent
                me.excused = excused
                me.comment = comment
                me.raw_total = None if (absent or excused) else (raw if raw is not None else me.raw_total)
                me.status = reset_to or EntryStatus.DRAFT
                me.save()


TeacherRejectedFormSet = formset_factory(
    MarkEntryRowForm,
    formset=_TeacherRejectedFormSet,
    extra=0,
    can_delete=False,
)




# ──────────────────────────────────────────────────────────────
#  CLASS TEACHER • STUDENT CLOSING REPORT FORM
# ──────────────────────────────────────────────────────────────
# apps/teachers/forms.py


from apps.corecode.models import StudentClass
from .models import SchoolTermDates, StudentClosingReport

IOS_INPUT_CLASS = "form-control form-control-lg"
IOS_SELECT_CLASS = "form-select form-select-lg"


class SchoolTermDatesForm(forms.ModelForm):
    class Meta:
        model = SchoolTermDates
        fields = ["closing_date", "reopening_date", "next_term_begins", "note"]
        widgets = {
            "closing_date": forms.DateInput(
                attrs={"type": "date", "class": f"{IOS_INPUT_CLASS} js-date"}
            ),
            "reopening_date": forms.DateInput(
                attrs={"type": "date", "class": f"{IOS_INPUT_CLASS} js-date"}
            ),
            "next_term_begins": forms.DateInput(
                attrs={"type": "date", "class": f"{IOS_INPUT_CLASS} js-date"}
            ),
            "note": forms.Textarea(
                attrs={
                    "rows": 2,
                    "class": IOS_INPUT_CLASS,
                    "placeholder": "Maelezo ya ziada kuhusu kufunga / kufungua shule...",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["closing_date"].label = "School closing date"
        self.fields["reopening_date"].label = "School reopening date"
        self.fields["next_term_begins"].label = "Next term begins"
        self.fields["note"].label = "Note (optional)"


class StudentClosingReportForm(forms.ModelForm):
    class Meta:
        model = StudentClosingReport
        fields = [
            "punctuality",
            "conduct",
            "academic_commitment",
            "cleanliness",
            "participation_in_class",
            "games_and_sports",
            "club_and_service",
            "health_note",
            "class_teacher_remark",
            "parent_guidance",
            "next_term_target",
            "promoted_to",
        ]
        widgets = {
            "punctuality": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "conduct": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "academic_commitment": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "cleanliness": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "participation_in_class": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "games_and_sports": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "club_and_service": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "health_note": forms.Select(attrs={"class": f"{IOS_SELECT_CLASS} text-center"}),
            "class_teacher_remark": forms.Textarea(
                attrs={"rows": 4, "class": IOS_INPUT_CLASS, "placeholder": "Maoni ya mwalimu wa darasa..."}
            ),
            "parent_guidance": forms.Textarea(
                attrs={"rows": 3, "class": IOS_INPUT_CLASS, "placeholder": "Ushauri kwa mzazi / mlezi..."}
            ),
            "next_term_target": forms.Textarea(
                attrs={"rows": 3, "class": IOS_INPUT_CLASS, "placeholder": "Malengo ya muhula ujao..."}
            ),
            "promoted_to": forms.Select(attrs={"class": IOS_SELECT_CLASS}),
        }

    def __init__(self, *args, **kwargs):
        self.student = kwargs.pop("student", None)
        self.student_class = kwargs.pop("student_class", None)
        super().__init__(*args, **kwargs)

        self.fields["punctuality"].label = "Punctuality"
        self.fields["conduct"].label = "Conduct"
        self.fields["academic_commitment"].label = "Academic commitment"
        self.fields["cleanliness"].label = "Cleanliness"
        self.fields["participation_in_class"].label = "Participation in class"
        self.fields["games_and_sports"].label = "Games and sports"
        self.fields["club_and_service"].label = "Club / service / leadership"
        self.fields["health_note"].label = "Health / wellbeing"
        self.fields["class_teacher_remark"].label = "Class teacher remark"
        self.fields["parent_guidance"].label = "Guidance to parent / guardian"
        self.fields["next_term_target"].label = "Next term target"
        self.fields["promoted_to"].label = "Promoted / recommended to"

        if self.student_class:
            self.fields["promoted_to"].queryset = StudentClass.objects.order_by("name")

    
    
# ─────────────────────────────────────────────────────────────
# Profile photo form (auto-detect Staff image field)
# ─────────────────────────────────────────────────────────────
from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.forms.widgets import ClearableFileInput

try:
    from PIL import Image  # Pillow optional; we'll guard its usage
except Exception:  # pragma: no cover
    Image = None

from apps.staffs.models import Staff


def _has_field(model, field_name: str) -> bool:
    try:
        model._meta.get_field(field_name)
        return True
    except Exception:
        return False


def _staff_image_field_name() -> str | None:
    """
    Return the most likely image field on Staff, or None if not present.
    Order matches teachers/views.py so behavior stays consistent.
    """
    for name in ["passport_photo", "profile_picture", "photo", "avatar", "image", "passport", "picture", "pic"]:
        if _has_field(Staff, name):
            return name
    return None


IMAGE_FIELD_NAME = _staff_image_field_name()

# Allow easy tuning via settings; fall back to safe defaults.
MAX_UPLOAD_MB = getattr(settings, "TEACHER_PROFILE_MAX_MB", 3)  # 3 MB
ALLOWED_CONTENT_TYPES = getattr(
    settings,
    "TEACHER_PROFILE_ALLOWED_CONTENT_TYPES",
    ["image/jpeg", "image/png", "image/webp"],
)



class ProfilePhotoForm(forms.ModelForm):
    """
    Minimal, robust ModelForm that exposes only the detected Staff image field.
    - Accepts JPG/PNG/WebP by default (configurable via settings)
    - Limits file size (default 3 MB, configurable)
    - Verifies the file looks like an image (if Pillow available)
    """
    class Meta:
        model = Staff
        # If IMAGE_FIELD_NAME is None, fields=[] yields a no-field form; the view already guards against that.
        fields = [IMAGE_FIELD_NAME] if IMAGE_FIELD_NAME else []
        widgets = (
            {IMAGE_FIELD_NAME: ClearableFileInput(attrs={"class": "form-control", "accept": "image/*"})}
            if IMAGE_FIELD_NAME else {}
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if IMAGE_FIELD_NAME and IMAGE_FIELD_NAME in self.fields:
            f = self.fields[IMAGE_FIELD_NAME]
            f.required = False
            f.help_text = f"JPG/PNG/WebP • up to {MAX_UPLOAD_MB} MB"

    def clean(self):
        cd = super().clean()
        if not IMAGE_FIELD_NAME:
            # Shouldn't happen because the view checks this, but keep it safe.
            raise ValidationError("Profile photo field is not configured on Staff model.")

        uploaded = self.files.get(IMAGE_FIELD_NAME)
        if not uploaded:
            return cd  # allow clearing or keeping current

        # Size check
        if uploaded.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise ValidationError({IMAGE_FIELD_NAME: f"File too large. Max {MAX_UPLOAD_MB} MB."})

        # Content-type check
        ctype = getattr(uploaded, "content_type", "") or ""
        if ALLOWED_CONTENT_TYPES and ctype.lower() not in [ct.lower() for ct in ALLOWED_CONTENT_TYPES]:
            raise ValidationError({IMAGE_FIELD_NAME: "Unsupported image type. Please upload JPG, PNG, or WebP."})

        # Image sanity check (best-effort if Pillow is installed)
        if Image:
            try:
                # Copy a small buffer to avoid resetting the underlying stream
                uploaded.file.seek(0)
                img = Image.open(uploaded.file)
                img.verify()  # type: ignore[attr-defined]
                uploaded.file.seek(0)
            except Exception:
                raise ValidationError({IMAGE_FIELD_NAME: "Upload a valid image file."})

        return cd
