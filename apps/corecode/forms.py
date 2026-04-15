from __future__ import annotations

from django import forms
from django.db import transaction
from django.forms import ModelForm, modelformset_factory
from django.utils.safestring import mark_safe
from django.urls import reverse_lazy

from .models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    Installment,
    SiteConfig,
    StudentClass,
    Subject,
    Signature,
)

# ────────────────────────────────────────────────────────
# Site Config Formset
# ────────────────────────────────────────────────────────
SiteConfigForm = modelformset_factory(
    SiteConfig,
    fields=("key", "value"),
    extra=1,          # allow adding new config rows in UI
    can_delete=True,  # allow deleting configs
)

# ────────────────────────────────────────────────────────
# UX helpers
# ────────────────────────────────────────────────────────
class PrettyFormMixin:
    text_cls = "form-control rounded-pill"
    sel_cls = "form-select rounded-pill"
    chk_cls = "form-check-input custom-square"
    chk_style = "width:28px;height:28px;cursor:pointer;"
    big_input = "form-control-lg"

    def _beautify_fields(self):
        for _, field in self.fields.items():
            w = field.widget
            if isinstance(w, (forms.TextInput, forms.NumberInput)):
                w.attrs.setdefault("class", self.text_cls)
                if field.label:
                    w.attrs.setdefault("placeholder", f"Enter {field.label.lower()}")
            elif isinstance(w, forms.Select):
                w.attrs.setdefault("class", self.sel_cls)
            elif isinstance(w, forms.CheckboxInput):
                w.attrs.setdefault("class", self.chk_cls)
                w.attrs.setdefault("style", self.chk_style)

        # autofocus first non-boolean field
        for _, field in self.fields.items():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["autofocus"] = "autofocus"
                break


# ────────────────────────────────────────────────────────
# Master Data Forms (model.save already enforces single-current)
# ────────────────────────────────────────────────────────
class AcademicSessionForm(PrettyFormMixin, ModelForm):
    prefix = "Academic Session"

    class Meta:
        model = AcademicSession
        fields = ["name", "current"]
        labels = {"name": "Session name", "current": "Set as current"}
        help_texts = {"name": "e.g., 2024/2025"}
        widgets = {"name": forms.TextInput(), "current": forms.CheckboxInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., 2024/2025")
        self._beautify_fields()


class AcademicTermForm(PrettyFormMixin, ModelForm):
    prefix = "Academic Term"

    class Meta:
        model = AcademicTerm
        fields = ["name", "current"]
        labels = {"name": "Term name", "current": "Set as current"}
        help_texts = {"name": "e.g., First Term"}
        widgets = {"name": forms.TextInput(), "current": forms.CheckboxInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., First Term")
        self._beautify_fields()


class ExamTypeForm(PrettyFormMixin, ModelForm):
    prefix = "Exam Type"

    class Meta:
        model = ExamType
        fields = ["name", "current"]
        labels = {"name": "Exam type", "current": "Set as current"}
        help_texts = {"name": "e.g., Monthly Test"}
        widgets = {"name": forms.TextInput(), "current": forms.CheckboxInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., Monthly Test")
        self._beautify_fields()


class InstallmentForm(PrettyFormMixin, ModelForm):
    prefix = "Installment"

    class Meta:
        model = Installment
        fields = ["name", "current"]
        labels = {"name": "Installment name", "current": "Set as current"}
        help_texts = {"name": "e.g., First Installment"}
        widgets = {"name": forms.TextInput(), "current": forms.CheckboxInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., First Installment")
        self._beautify_fields()


class SubjectForm(PrettyFormMixin, ModelForm):
    prefix = "Subject"

    class Meta:
        model = Subject
        fields = ["name"]
        labels = {"name": "Subject name"}
        help_texts = {"name": "e.g., Mathematics"}
        widgets = {"name": forms.TextInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., Mathematics")
        self._beautify_fields()


class StudentClassForm(PrettyFormMixin, ModelForm):
    prefix = "Class"

    class Meta:
        model = StudentClass
        fields = ["name"]
        labels = {"name": "Class name"}
        help_texts = {"name": "e.g., Grade 7 A"}
        widgets = {"name": forms.TextInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("placeholder", "e.g., Grade 7 A")
        self._beautify_fields()


# ────────────────────────────────────────────────────────
# Current Context Selector
# ────────────────────────────────────────────────────────
# ADD these imports on top of forms.py
from django.urls import reverse
from django.utils.html import format_html


class CurrentSessionForm(PrettyFormMixin, forms.Form):
    current_session = forms.ModelChoiceField(
        label="Session",
        queryset=AcademicSession.objects.none(),
        empty_label="— Select session —",
        widget=forms.Select(),
        help_text="",  # will be set in __init__
    )
    current_term = forms.ModelChoiceField(
        label="Term",
        queryset=AcademicTerm.objects.none(),
        empty_label="— Select term —",
        widget=forms.Select(),
        help_text="",
    )
    current_exam = forms.ModelChoiceField(
        label="Exam",
        queryset=ExamType.objects.none(),
        empty_label="— Select exam —",
        widget=forms.Select(),
        help_text="",
    )
    current_install = forms.ModelChoiceField(
        label="Installment",
        queryset=Installment.objects.none(),
        empty_label="— Select installment —",
        widget=forms.Select(),
        help_text="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # set querysets (current first)
        self.fields["current_session"].queryset = AcademicSession.objects.all().order_by("-current", "name")
        self.fields["current_term"].queryset = AcademicTerm.objects.all().order_by("-current", "name")
        self.fields["current_exam"].queryset = ExamType.objects.all().order_by("-current", "name")
        self.fields["current_install"].queryset = Installment.objects.all().order_by("-current", "name")

        # styling + required
        for name in ["current_session", "current_term", "current_exam", "current_install"]:
            self.fields[name].widget.attrs.setdefault("class", self.sel_cls)
            self.fields[name].widget.attrs.setdefault("required", "required")

        # help texts (reverse happens at runtime, not import-time)
        self.fields["current_session"].help_text = format_html(
            'Click <a href="{}?next=current-session/">here</a> to add new session',
            reverse("session-create"),
        )
        self.fields["current_term"].help_text = format_html(
            'Click <a href="{}?next=current-session/">here</a> to add new term',
            reverse("term-create"),
        )
        self.fields["current_exam"].help_text = format_html(
            'Click <a href="{}?next=current-session/">here</a> to add new exam',
            reverse("exam-create"),
        )
        self.fields["current_install"].help_text = format_html(
            'Click <a href="{}?next=current-session/">here</a> to add new installment',
            reverse("install-create"),
        )


# ────────────────────────────────────────────────────────
# Signature
# ────────────────────────────────────────────────────────
class SignatureForm(PrettyFormMixin, forms.ModelForm):
    # this comes from JS canvas as base64
    signature_data = forms.CharField(widget=forms.HiddenInput(), required=False)

    class Meta:
        model = Signature
        fields = ["name"]
        widgets = {"name": forms.TextInput(attrs={"placeholder": "Enter your name"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs["class"] = f"{self.text_cls} {self.big_input}"
        self._beautify_fields()
